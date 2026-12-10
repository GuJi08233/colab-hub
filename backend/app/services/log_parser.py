"""Training log parser for tqdm progress, ETA, ML loss/metric series, and errors."""

from __future__ import annotations

import re
from typing import Any

_ANSI_RE = re.compile(r"\x1b\[[0-9;?]*[ -/]*[@-~]")
_ERROR_RE = re.compile(
    r"(Traceback \(most recent call last\)|[A-Z][a-zA-Z]+(?:Error|Exception):|"
    r"CUDA out of memory|OutOfMemoryError|RuntimeError:|^\s*(?:ERROR|FATAL|CRITICAL)\b)",
    re.IGNORECASE,
)
_FATAL_RE = re.compile(
    r"(Traceback \(most recent call last\)|[A-Z][a-zA-Z]+(?:Error|Exception):|"
    r"CUDA out of memory|Segmentation fault|\bKilled\b)",
    re.IGNORECASE,
)
_TQDM_RE = re.compile(
    r"(?P<pct>\d{1,3})%\|[^|]*\|\s*(?P<done>\d+)/(?P<total>\d+)\s*"
    r"\[(?P<elapsed>[^<\]]+)<(?P<eta>[^,\]]+)(?:,\s*(?P<speed>[^\]]+))?\]"
)
_STEP_RE = re.compile(r"\b(?:step|iter|iteration|epoch)\s*[:=#]?\s*(\d+)\s*/\s*(\d+)\b", re.IGNORECASE)
_KV_RE = re.compile(
    r"""(?<![\w./])['"]?([a-zA-Z][a-zA-Z0-9_.-]{1,31})['"]?\s*[:=]\s*([-+]?\d+(?:\.\d+)?(?:[eE][-+]?\d+)?)(?![\d.%/A-Za-z]|,\d)"""
)
_KNOWN_METRICS = frozenset(
    {
        "loss",
        "train_loss",
        "val_loss",
        "eval_loss",
        "test_loss",
        "acc",
        "accuracy",
        "val_acc",
        "val_accuracy",
        "f1",
        "auc",
        "bleu",
        "perplexity",
        "ppl",
        "reward",
        "lr",
        "learning_rate",
    }
)
_NOT_METRICS = frozenset(
    {
        "step",
        "epoch",
        "eta",
        "elapsed",
        "it",
        "shard",
        "rows",
        "total",
        "batch",
        "iter",
        "line",
        "pid",
        "port",
        "seed",
        "gpu",
        "cpu",
        "rank",
        "world_size",
    }
)
MAX_SERIES = 8
MAX_POINTS = 200


def clean_log_lines(raw_text: str, max_lines: int = 500) -> list[str]:
    cleaned: list[str] = []
    for raw_line in raw_text.splitlines():
        no_ansi = _ANSI_RE.sub("", raw_line)
        collapsed = no_ansi.rstrip("\r").split("\r")[-1]
        cleaned.append(collapsed[:2000])
    if max_lines > 0 and len(cleaned) > max_lines:
        return cleaned[-max_lines:]
    return cleaned


def parse_log_analysis(raw_text: str, *, max_lines: int = 300) -> dict[str, Any]:
    all_lines = clean_log_lines(raw_text, max_lines=5000)
    tail_lines = all_lines[-max_lines:] if max_lines > 0 else all_lines

    progress: dict[str, Any] | None = None
    for line in reversed(all_lines[-200:]):
        m = _TQDM_RE.search(line)
        if m:
            done = int(m.group("done"))
            total = int(m.group("total"))
            progress = {
                "done": done,
                "total": total,
                "pct": round(float(m.group("pct")), 1),
                "elapsed": m.group("elapsed").strip(),
                "eta": m.group("eta").strip(),
                "speed": (m.group("speed") or "").strip() or None,
            }
            break
        m2 = _STEP_RE.search(line)
        if m2:
            done, total = int(m2.group(1)), int(m2.group(2))
            if total > 0:
                progress = {
                    "done": done,
                    "total": total,
                    "pct": round(min(100.0, done * 100.0 / total), 1),
                    "elapsed": None,
                    "eta": None,
                    "speed": None,
                }
                break

    series_raw: dict[str, list[dict[str, Any]]] = {}
    latest_metrics: dict[str, float] = {}
    error_indices: list[int] = []

    for idx, line in enumerate(all_lines):
        if _ERROR_RE.search(line):
            error_indices.append(idx)
            continue
        step_val: int | None = None
        sm = _STEP_RE.search(line)
        if sm:
            step_val = int(sm.group(1))
        for km in _KV_RE.finditer(line):
            key = km.group(1).lower()
            if key in _NOT_METRICS or len(key) < 2:
                continue
            if key not in _KNOWN_METRICS and not any(
                tok in key for tok in ("loss", "acc", "f1", "auc", "lr", "reward", "ppl", "score", "err", "mse", "mae")
            ):
                continue
            try:
                val = float(km.group(2))
            except ValueError:
                continue
            series_raw.setdefault(key, []).append({"line": idx + 1, "step": step_val, "value": val})
            latest_metrics[key] = val

    # Sort series: loss keys first, then by point count descending
    ranked_keys = sorted(
        [k for k, pts in series_raw.items() if len(pts) >= 2],
        key=lambda k: (0 if "loss" in k else 1, -len(series_raw[k]), k),
    )[:MAX_SERIES]

    metric_series: dict[str, list[dict[str, Any]]] = {}
    for k in ranked_keys:
        pts = series_raw[k]
        if len(pts) > MAX_POINTS:
            step = max(1, len(pts) // MAX_POINTS)
            sampled = pts[::step]
            if sampled[-1] != pts[-1]:
                sampled.append(pts[-1])
            pts = sampled
        metric_series[k] = pts

    # Check if final non-empty line indicates fatal error
    non_empty = [ln for ln in all_lines if ln.strip()]
    ended_fatal = bool(non_empty and any(_FATAL_RE.search(ln) for ln in non_empty[-5:]))

    return {
        "total_lines": len(all_lines),
        "lines": tail_lines,
        "progress": progress,
        "latest_metrics": latest_metrics,
        "metric_series": metric_series,
        "error_count": len(error_indices),
        "last_error_line": all_lines[error_indices[-1]] if error_indices else None,
        "ended_fatal": ended_fatal,
    }
