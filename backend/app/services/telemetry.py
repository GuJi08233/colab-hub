"""Background multi-account telemetry poller, cost attribution, orphan detection, and guardrails."""

from __future__ import annotations

import asyncio
import base64
import json
import logging
import time
from datetime import datetime, timedelta, timezone
from typing import Any, Awaitable, Callable

import requests
from sqlalchemy import delete, desc, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import settings
from app.database import get_session_factory
from app.models import GoogleAccount, MetricSample, SessionMeta, UsageSample, utcnow
from app.security import encrypt_secret
from app.services.colab_manager import PUBLISHED_RATES_CU_H, colab_manager
from app.services.demo_backend import demo_store
from app.services.runtime_exec import runtime_executor
from app.services.settings_service import get_setting
from app.services.ssh_mux import ssh_mux
from app.services.ws_hub import event_hub

logger = logging.getLogger("colab-hub.telemetry")

GIB = 1024 ** 3
STOPPING_GRACE_SEC = 600  # 10 min before a still-running stopped VM is flagged orphan
RETENTION_USAGE_DAYS = 30
RETENTION_METRICS_HOURS = 24
HTTP_RESOURCES_UNSUPPORTED_TTL_SEC = 600.0
SSH_METRICS_RETRY_COOLDOWN_SEC = 45.0
KERNEL_METRICS_THROTTLE_SEC = 60.0

_PROBE_VM_METRICS_PY = r'''
import json, shutil, subprocess

GIB = 1024 ** 3

def _read_int(path):
    try:
        raw = open(path, "r", encoding="utf-8").read().strip()
        if raw.isdigit():
            return int(raw)
    except Exception:
        pass
    return None

def _read_stat_map(path):
    out = {}
    try:
        with open(path, "r", encoding="utf-8") as f:
            for line in f:
                parts = line.split()
                if len(parts) >= 2 and parts[1].isdigit():
                    out[parts[0]] = int(parts[1])
    except Exception:
        pass
    return out

def _read_ram():
    meminfo = {}
    try:
        with open("/proc/meminfo", "r", encoding="utf-8") as f:
            for line in f:
                if ":" not in line:
                    continue
                k, v = line.split(":", 1)
                toks = v.strip().split()
                if toks and toks[0].isdigit():
                    meminfo[k.strip()] = int(toks[0]) * 1024
    except Exception:
        pass

    host_total = meminfo.get("MemTotal", 0)
    host_avail = meminfo.get("MemAvailable")
    if host_avail is None:
        host_avail = meminfo.get("MemFree", 0) + meminfo.get("Buffers", 0) + meminfo.get("Cached", 0)
    host_used = max(0, min(host_total, host_total - host_avail)) if host_total > 0 else 0

    # Prefer container cgroup memory limit when it constrains memory below host MemTotal
    cg2_max = _read_int("/sys/fs/cgroup/memory.max")
    cg2_cur = _read_int("/sys/fs/cgroup/memory.current")
    if cg2_max and cg2_cur is not None and (host_total == 0 or cg2_max < host_total) and cg2_max < (1 << 50):
        st = _read_stat_map("/sys/fs/cgroup/memory.stat")
        reclaimable = st.get("inactive_file", 0)
        cg_used = max(0, min(cg2_max, cg2_cur - reclaimable))
        return round(cg_used / GIB, 2), round(cg2_max / GIB, 2)

    cg1_max = _read_int("/sys/fs/cgroup/memory/memory.limit_in_bytes")
    cg1_cur = _read_int("/sys/fs/cgroup/memory/memory.usage_in_bytes")
    if cg1_max and cg1_cur is not None and (host_total == 0 or cg1_max < host_total) and cg1_max < (1 << 50):
        st = _read_stat_map("/sys/fs/cgroup/memory/memory.stat")
        reclaimable = st.get("total_inactive_file", st.get("inactive_file", st.get("cache", 0)))
        cg_used = max(0, min(cg1_max, cg1_cur - reclaimable))
        return round(cg_used / GIB, 2), round(cg1_max / GIB, 2)

    return round(host_used / GIB, 2), round(host_total / GIB, 2)

def _read_disk():
    for target in ("/content", "/"):
        try:
            du = shutil.disk_usage(target)
            if du.total > 0:
                return round(du.used / GIB, 2), round(du.total / GIB, 2)
        except Exception:
            continue
    return 0.0, 0.0

def _read_gpu():
    try:
        out = subprocess.check_output(
            [
                "nvidia-smi",
                "--query-gpu=name,memory.used,memory.total,utilization.gpu",
                "--format=csv,noheader,nounits",
            ],
            text=True,
            stderr=subprocess.DEVNULL,
            timeout=4,
        )
    except Exception:
        return 0.0, 0.0, None, None, None

    used_mib = 0.0
    total_mib = 0.0
    utils = []
    names = []
    for line in out.splitlines():
        line = line.strip()
        if not line or "," not in line:
            continue
        parts = [p.strip() for p in line.rsplit(",", 3)]
        if len(parts) != 4:
            continue
        name, u_s, t_s, util_s = parts
        if name:
            names.append(name)
        try:
            used_mib += float(u_s)
        except Exception:
            pass
        try:
            total_mib += float(t_s)
        except Exception:
            pass
        try:
            utils.append(float(util_s))
        except Exception:
            pass

    gpu_name = None
    if names:
        gpu_name = names[0] if len(names) == 1 else f"{len(names)}x {names[0]}"
    gpu_util = round(sum(utils) / len(utils), 1) if utils else None
    vram_mib = int(round(total_mib)) if total_mib > 0 else None
    return round(used_mib / 1024.0, 2), round(total_mib / 1024.0, 2), gpu_util, gpu_name, vram_mib

ram_used, ram_total = _read_ram()
disk_used, disk_total = _read_disk()
vram_used, vram_total, gpu_util, gpu_name, vram_mib = _read_gpu()
print("__CH_METRICS__" + json.dumps({
    "ram_used_gib": ram_used,
    "ram_total_gib": ram_total,
    "vram_used_gib": vram_used,
    "vram_total_gib": vram_total,
    "gpu_util_pct": gpu_util,
    "disk_used_gib": disk_used,
    "disk_total_gib": disk_total,
    "gpu_name": gpu_name,
    "vram_mib": vram_mib,
}))
'''

_PROBE_VM_METRICS_B64 = base64.b64encode(_PROBE_VM_METRICS_PY.encode("utf-8")).decode("ascii")
_PROBE_VM_METRICS_CMD = (
    f"python3 -c \"import base64; exec(base64.b64decode('{_PROBE_VM_METRICS_B64}').decode())\""
)


def compute_spend_since(samples: list[tuple[datetime, float]], since: datetime) -> float | None:
    """Sum balance decreases since `since`, ignoring top-ups (balance increases)."""
    ordered = sorted(samples, key=lambda x: x[0])
    if len(ordered) < 2:
        return None
    before = [s for s in ordered if s[0] < since]
    in_win = [s for s in ordered if s[0] >= since]
    if before and (since - before[-1][0]).total_seconds() <= 3600:
        in_win = [before[-1], *in_win]
    if len(in_win) < 2:
        return 0.0
    total = 0.0
    for (_, b1), (_, b2) in zip(in_win, in_win[1:]):
        if b1 > b2:
            total += b1 - b2
    return round(total, 4)


def estimate_session_rates(
    account_rate: float | None,
    active_sessions: list[SessionMeta],
) -> dict[str, float]:
    """Attribute account hourly rate across active sessions cleanly."""
    if not active_sessions:
        return {}
    if len(active_sessions) == 1 and account_rate is not None and account_rate > 0:
        return {active_sessions[0].endpoint: round(account_rate, 3)}

    pub_weights = [
        PUBLISHED_RATES_CU_H.get((s.accelerator, s.machine_shape), 1.0)
        for s in active_sessions
    ]
    total_w = sum(pub_weights)
    if account_rate is not None and account_rate > 0 and total_w > 0:
        return {
            s.endpoint: round(account_rate * (w / total_w), 3)
            for s, w in zip(active_sessions, pub_weights)
        }
    return {
        s.endpoint: round(w, 3)
        for s, w in zip(active_sessions, pub_weights)
    }


def _decode_colab_json(text: str) -> Any:
    """Parse JSON that may carry Google's XSSI guard prefix `)]}'`."""
    cleaned = (text or "").lstrip()
    if cleaned.startswith(")]}'"):
        cleaned = cleaned[4:].lstrip("\r\n ")
    if not cleaned:
        return None
    return json.loads(cleaned)


def _as_float(value: Any) -> float | None:
    if value is None or isinstance(value, bool):
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _pick_float(mapping: dict[str, Any], *keys: str) -> float | None:
    for k in keys:
        if k in mapping:
            v = _as_float(mapping[k])
            if v is not None:
                return v
    return None


def _extract_gpu_util_pct(gpu_obj: dict[str, Any]) -> float | None:
    """Normalize GPU utilization to 0..100%.

    Google Colab's `/api/colab/resources` reports `gpuUtilization` as a 0.0..1.0 fraction
    (e.g. `1.0` = 100%, `0.19` = 19%), whereas explicit `*Percent`/`*_pct` fields or some
    third-party exporters already use 0..100.
    """
    explicit_pct = _pick_float(
        gpu_obj,
        "gpuUtilizationPercent",
        "gpu_utilization_pct",
        "gpu_util_pct",
        "utilizationPercent",
        "utilization_pct",
    )
    if explicit_pct is not None:
        if explicit_pct < 0:
            return None
        return min(100.0, explicit_pct)

    raw = _pick_float(gpu_obj, "gpuUtilization", "gpu_utilization", "utilization")
    if raw is None or raw < 0:
        return None
    if raw <= 1.0:
        return raw * 100.0
    return min(100.0, raw)


def parse_colab_resources_payload(res_data: Any) -> dict[str, Any] | None:
    """Parse Colab `/api/colab/resources` or jupyter-resource-usage payloads flexibly."""
    if not isinstance(res_data, dict):
        return None

    ram_total = 0.0
    ram_used = 0.0
    mem = res_data.get("memory") or res_data.get("ram") or res_data.get("systemMemory")
    if isinstance(mem, dict):
        total_b = _pick_float(mem, "totalBytes", "total_bytes", "total", "limitBytes", "limit")
        free_b = _pick_float(mem, "freeBytes", "free_bytes", "free", "availableBytes", "available_bytes")
        used_b = _pick_float(mem, "usedBytes", "used_bytes", "used", "usageBytes", "usage")
        if total_b and total_b > 0:
            ram_total = round(total_b / GIB, 2)
            if used_b is not None:
                ram_used = max(0.0, min(ram_total, round(used_b / GIB, 2)))
            elif free_b is not None:
                ram_used = max(0.0, min(ram_total, round((total_b - free_b) / GIB, 2)))
    elif "rss" in res_data:
        # jupyter-resource-usage (/api/metrics/v1)
        rss_b = _as_float(res_data.get("rss"))
        limits = res_data.get("limits") if isinstance(res_data.get("limits"), dict) else {}
        mem_lim = limits.get("memory") if isinstance(limits.get("memory"), dict) else {}
        lim_b = _pick_float(mem_lim, "rss", "limit") if isinstance(mem_lim, dict) else None
        if lim_b and lim_b > 0:
            ram_total = round(lim_b / GIB, 2)
        if rss_b is not None and rss_b >= 0:
            ram_used = round(rss_b / GIB, 2)

    gpus_raw = res_data.get("gpus")
    if gpus_raw is None and isinstance(res_data.get("gpu"), (list, dict)):
        gpus_raw = res_data.get("gpu")
    if isinstance(gpus_raw, dict):
        gpus = [gpus_raw]
    elif isinstance(gpus_raw, list):
        gpus = [g for g in gpus_raw if isinstance(g, dict)]
    else:
        gpus = []

    vram_used = 0.0
    vram_total = 0.0
    gpu_util: float | None = None
    gpu_name: str | None = None
    vram_mib: int | None = None
    if gpus:
        used_sum_b = 0.0
        total_sum_b = 0.0
        utils: list[float] = []
        names: list[str] = []
        for g in gpus:
            n = g.get("name") or g.get("model")
            if isinstance(n, str) and n.strip():
                names.append(n.strip())
            u_b = _pick_float(g, "memoryUsedBytes", "memory_used_bytes", "usedBytes", "used_bytes")
            t_b = _pick_float(g, "memoryTotalBytes", "memory_total_bytes", "totalBytes", "total_bytes")
            if u_b is None:
                u_mib = _pick_float(g, "memoryUsed", "memory_used_mib", "usedMib")
                if u_mib is not None:
                    u_b = u_mib * (1024 ** 2)
            if t_b is None:
                t_mib = _pick_float(g, "memoryTotal", "memory_total_mib", "totalMib")
                if t_mib is not None:
                    t_b = t_mib * (1024 ** 2)
            if u_b is not None:
                used_sum_b += u_b
            if t_b is not None:
                total_sum_b += t_b
            u_pct = _extract_gpu_util_pct(g)
            if u_pct is not None:
                utils.append(u_pct)
        vram_used = round(used_sum_b / GIB, 2)
        vram_total = round(total_sum_b / GIB, 2)
        if total_sum_b > 0:
            vram_mib = int(round(total_sum_b / (1024 ** 2)))
        if utils:
            gpu_util = round(sum(utils) / len(utils), 1)
        if names:
            gpu_name = names[0] if len(names) == 1 else f"{len(names)}x {names[0]}"

    disks_raw = res_data.get("disks")
    if disks_raw is None and isinstance(res_data.get("disk"), (list, dict)):
        disks_raw = res_data.get("disk")
    if isinstance(disks_raw, dict):
        disks = [disks_raw]
    elif isinstance(disks_raw, list):
        disks = [d for d in disks_raw if isinstance(d, dict)]
    else:
        disks = []

    disk_used = 0.0
    disk_total = 0.0
    if disks:
        best_fs: dict[str, Any] | None = None
        best_score = -1.0
        for d in disks:
            fs = d.get("filesystem") if isinstance(d.get("filesystem"), dict) else d
            tot = _pick_float(fs, "totalBytes", "total_bytes", "total") or 0.0
            label = str(fs.get("label") or fs.get("mountPoint") or fs.get("path") or "")
            score = tot
            if label in ("/", "/content"):
                score += 1e18
            if score > best_score:
                best_score = score
                best_fs = fs
        if best_fs is not None:
            tot = _pick_float(best_fs, "totalBytes", "total_bytes", "total") or 0.0
            used = _pick_float(best_fs, "usedBytes", "used_bytes", "used")
            free = _pick_float(best_fs, "freeBytes", "free_bytes", "free")
            if tot > 0:
                disk_total = round(tot / GIB, 2)
                if used is not None:
                    disk_used = max(0.0, min(disk_total, round(used / GIB, 2)))
                elif free is not None:
                    disk_used = max(0.0, min(disk_total, round((tot - free) / GIB, 2)))

    if ram_total <= 0 and disk_total <= 0 and vram_total <= 0:
        return None

    return {
        "ram_used_gib": ram_used,
        "ram_total_gib": ram_total,
        "vram_used_gib": vram_used,
        "vram_total_gib": vram_total,
        "gpu_util_pct": gpu_util,
        "disk_used_gib": disk_used,
        "disk_total_gib": disk_total,
        "gpu_name": gpu_name,
        "vram_mib": vram_mib,
    }


def parse_vm_metrics_output(raw_out: str) -> dict[str, Any] | None:
    """Extract `__CH_METRICS__<json>` payload from SSH or kernel probe output."""
    for line in (raw_out or "").splitlines():
        if line.startswith("__CH_METRICS__"):
            data = json.loads(line[len("__CH_METRICS__") :])
            if isinstance(data, dict):
                return {
                    "ram_used_gib": float(data.get("ram_used_gib") or 0.0),
                    "ram_total_gib": float(data.get("ram_total_gib") or 0.0),
                    "vram_used_gib": float(data.get("vram_used_gib") or 0.0),
                    "vram_total_gib": float(data.get("vram_total_gib") or 0.0),
                    "gpu_util_pct": _as_float(data.get("gpu_util_pct")),
                    "disk_used_gib": float(data.get("disk_used_gib") or 0.0),
                    "disk_total_gib": float(data.get("disk_total_gib") or 0.0),
                    "gpu_name": data.get("gpu_name"),
                    "vram_mib": int(data["vram_mib"]) if data.get("vram_mib") is not None else None,
                }
    return None


def _fetch_http_proxy_telemetry_sync(
    url: str, token: str, *, skip_resources: bool = False
) -> tuple[dict[str, Any] | None, float | None, bool, bool, bool, str | None]:
    """Probe Colab runtime proxy HTTP endpoints.

    Returns:
        (parsed_metrics, latency_ms, kernel_busy, has_live_kernel, resources_unsupported, err_reason)
    """
    headers = {
        "X-Colab-Runtime-Proxy-Token": token,
        "X-Colab-Client-Agent": "colab-cli",
    }
    params = {"authuser": "0", "colab-runtime-proxy-token": token}
    base = url.rstrip("/")

    parsed_metrics: dict[str, Any] | None = None
    latency_ms: float | None = None
    resources_unsupported = False
    err_reason: str | None = None

    if not skip_resources:
        statuses: list[int] = []
        for path in ("/api/colab/resources", "/colab/resources", "/api/metrics/v1"):
            try:
                t0 = time.perf_counter()
                r = requests.get(f"{base}{path}", headers=headers, params=params, timeout=5.0)
                elapsed = round((time.perf_counter() - t0) * 1000.0, 1)
                if latency_ms is None:
                    latency_ms = elapsed
                statuses.append(r.status_code)
                if r.ok:
                    data = _decode_colab_json(r.text)
                    parsed = parse_colab_resources_payload(data)
                    if parsed is not None:
                        parsed_metrics = parsed
                        err_reason = None
                        break
                    err_reason = f"{path} returned unrecognized payload"
                else:
                    err_reason = f"{path} HTTP {r.status_code}"
            except Exception as exc:
                err_reason = f"{path}: {exc}"
        if parsed_metrics is None and statuses and all(s in (404, 405, 501) for s in statuses):
            resources_unsupported = True

    # Probe standard Jupyter /api/kernels (and fallback /api/sessions) for kernel_busy & proxy latency
    kernel_busy = False
    has_live_kernel = False
    for kpath in ("/api/kernels", "/api/sessions"):
        try:
            t0 = time.perf_counter()
            kr = requests.get(f"{base}{kpath}", headers=headers, params=params, timeout=5.0)
            elapsed = round((time.perf_counter() - t0) * 1000.0, 1)
            if latency_ms is None:
                latency_ms = elapsed
            if kr.ok:
                items = _decode_colab_json(kr.text) or []
                if isinstance(items, list) and items:
                    has_live_kernel = True
                    for item in items:
                        if not isinstance(item, dict):
                            continue
                        k = item.get("kernel") if isinstance(item.get("kernel"), dict) else item
                        if isinstance(k, dict) and k.get("execution_state") == "busy":
                            kernel_busy = True
                            break
                break
        except Exception:
            continue

    return parsed_metrics, latency_ms, kernel_busy, has_live_kernel, resources_unsupported, err_reason


def _fetch_runtime_metrics_sync(url: str, token: str) -> dict[str, Any]:
    """Legacy synchronous HTTP-only helper retained for backward compatibility."""
    parsed, latency_ms, kernel_busy, _, _, err = _fetch_http_proxy_telemetry_sync(url, token)
    if parsed is None:
        raise RuntimeError(err or "Colab runtime HTTP resources endpoint unavailable")
    return {
        **parsed,
        "proxy_latency_ms": latency_ms,
        "kernel_busy": kernel_busy,
        "source": "http",
    }


def _needs_vm_probe(meta: SessionMeta, http_metrics: dict[str, Any] | None) -> bool:
    if http_metrics is None:
        return True
    if (http_metrics.get("ram_total_gib") or 0.0) <= 0 or (http_metrics.get("disk_total_gib") or 0.0) <= 0:
        return True
    is_gpu = (meta.accelerator or "NONE").upper() not in ("NONE", "CPU", "")
    if is_gpu and (
        (http_metrics.get("vram_total_gib") or 0.0) <= 0 or http_metrics.get("gpu_util_pct") is None
    ):
        return True
    return False


def _merge_http_and_vm_metrics(
    http_metrics: dict[str, Any] | None,
    vm_metrics: dict[str, Any] | None,
    *,
    latency_ms: float | None,
    kernel_busy: bool,
    vm_source: str,
) -> dict[str, Any] | None:
    if http_metrics is None and vm_metrics is None:
        return None
    base = dict(vm_metrics or {})
    if http_metrics is not None and vm_metrics is None:
        base = dict(http_metrics)
        source = "http"
    elif http_metrics is not None and vm_metrics is not None:
        # Prefer VM probe for exact GPU util/VRAM & cgroup RAM; backfill any missing fields from HTTP
        if base.get("ram_total_gib", 0.0) <= 0 and http_metrics.get("ram_total_gib", 0.0) > 0:
            base["ram_used_gib"] = http_metrics["ram_used_gib"]
            base["ram_total_gib"] = http_metrics["ram_total_gib"]
        if base.get("disk_total_gib", 0.0) <= 0 and http_metrics.get("disk_total_gib", 0.0) > 0:
            base["disk_used_gib"] = http_metrics["disk_used_gib"]
            base["disk_total_gib"] = http_metrics["disk_total_gib"]
        if base.get("vram_total_gib", 0.0) <= 0 and http_metrics.get("vram_total_gib", 0.0) > 0:
            base["vram_used_gib"] = http_metrics["vram_used_gib"]
            base["vram_total_gib"] = http_metrics["vram_total_gib"]
        if base.get("gpu_util_pct") is None and http_metrics.get("gpu_util_pct") is not None:
            base["gpu_util_pct"] = http_metrics["gpu_util_pct"]
        source = f"http+{vm_source}"
    else:
        source = vm_source

    base["proxy_latency_ms"] = latency_ms
    base["kernel_busy"] = kernel_busy
    base["source"] = source
    return base


class TelemetryPoller:
    """Periodic poller for multi-account usage, runtime hardware metrics, and guardrails."""

    def __init__(self) -> None:
        self._task: asyncio.Task[None] | None = None
        self._stop_event = asyncio.Event()
        self._latest_metrics: dict[str, dict[str, Any]] = {}
        self._last_metrics_error: dict[str, str] = {}
        self._idle_since: dict[str, datetime] = {}
        self._last_poll_at: datetime | None = None
        self._guardrail_hooks: list[Callable[[AsyncSession, dict[str, Any]], Awaitable[None]]] = []
        self._prune_counter = 0
        # Per-endpoint probe caches & backoff timers (monotonic seconds)
        self._http_unsupported_until: dict[tuple[str, str], float] = {}
        self._ssh_fail_until: dict[str, float] = {}
        self._kernel_probe_until: dict[str, float] = {}

    def register_guardrail_hook(
        self, hook: Callable[[AsyncSession, dict[str, Any]], Awaitable[None]]
    ) -> None:
        self._guardrail_hooks.append(hook)

    def get_latest_metric(self, endpoint: str) -> dict[str, Any] | None:
        return self._latest_metrics.get(endpoint)

    def get_last_error(self, endpoint: str) -> str | None:
        return self._last_metrics_error.get(endpoint)

    def get_idle_seconds(self, endpoint: str) -> int:
        since = self._idle_since.get(endpoint)
        if since is None:
            return 0
        return max(0, int((utcnow() - since).total_seconds()))

    def start(self) -> None:
        if self._task is not None and not self._task.done():
            return
        self._stop_event.clear()
        self._task = asyncio.create_task(self._loop(), name="colab-hub-telemetry")

    async def stop(self) -> None:
        self._stop_event.set()
        if self._task is not None:
            self._task.cancel()
            try:
                await self._task
            except asyncio.CancelledError:
                pass
            self._task = None

    async def _loop(self) -> None:
        while not self._stop_event.is_set():
            interval = settings.poll_interval_active_sec
            try:
                summary = await self.poll_once()
                factory = get_session_factory()
                async with factory() as db:
                    active_count = summary.get("active_sessions", 0)
                    key = "poll_interval_active_sec" if active_count > 0 else "poll_interval_idle_sec"
                    interval = float(await get_setting(db, key, interval))
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                logger.warning("Telemetry poll loop error: %s", exc)
            try:
                await asyncio.wait_for(self._stop_event.wait(), timeout=max(5.0, interval))
            except asyncio.TimeoutError:
                pass

    async def collect_session_metrics(
        self,
        db: AsyncSession,
        meta: SessionMeta,
        *,
        now: datetime | None = None,
        allow_kernel_fallback: bool = False,
        force: bool = False,
    ) -> dict[str, Any] | None:
        """Collect hardware metrics for one session using HTTP -> SSH -> optional Kernel fallback."""
        now = now or utcnow()
        ep = meta.endpoint

        if settings.demo_mode:
            m = demo_store.get_metrics(ep)
            if m is not None:
                m = {**m, "source": "demo"}
                self._record_metric_sample(db, meta, m, now)
            return m

        try:
            url, tok = await colab_manager.ensure_fresh_proxy(db, meta)
        except Exception as exc:
            err_msg = f"Proxy token refresh failed: {exc}"
            self._last_metrics_error[ep] = err_msg
            logger.warning("Metrics proxy lookup failed for %s: %s", ep, exc)
            return None

        mono = time.monotonic()
        skip_http = (not force) and (self._http_unsupported_until.get((ep, url), 0.0) > mono)

        http_metrics: dict[str, Any] | None = None
        latency_ms: float | None = None
        kernel_busy = False
        has_live_kernel = False
        http_err: str | None = None
        try:
            (
                http_metrics,
                latency_ms,
                kernel_busy,
                has_live_kernel,
                resources_unsupported,
                http_err,
            ) = await asyncio.to_thread(_fetch_http_proxy_telemetry_sync, url, tok, skip_resources=skip_http)
            if resources_unsupported:
                self._http_unsupported_until[(ep, url)] = mono + HTTP_RESOURCES_UNSUPPORTED_TTL_SEC
        except Exception as exc:
            http_err = str(exc)

        vm_metrics: dict[str, Any] | None = None
        vm_source = "ssh"
        ssh_err: str | None = None

        if _needs_vm_probe(meta, http_metrics):
            ssh_blocked = (not force) and (self._ssh_fail_until.get(ep, 0.0) > mono)
            if not ssh_blocked:
                try:
                    rc, out, stderr_txt = await ssh_mux.run_command_with_proxy(
                        ep, url, tok, _PROBE_VM_METRICS_CMD, timeout=8.0
                    )
                    if rc == 0:
                        vm_metrics = parse_vm_metrics_output(out)
                        if vm_metrics is None:
                            ssh_err = "SSH probe returned empty metrics payload"
                    else:
                        ssh_err = (stderr_txt or f"SSH probe exited {rc}").strip()[:180]
                except Exception as exc:
                    ssh_err = str(exc)[:180]
                if vm_metrics is not None:
                    self._ssh_fail_until.pop(ep, None)
                else:
                    self._ssh_fail_until[ep] = mono + SSH_METRICS_RETRY_COOLDOWN_SEC
                    logger.warning("SSH telemetry probe failed for %s: %s", ep, ssh_err)

            # Tier 3 fallback: lightweight Jupyter kernel probe when SSH is unavailable and kernel is idle
            if (
                vm_metrics is None
                and http_metrics is None
                and (allow_kernel_fallback or (has_live_kernel and not kernel_busy))
                and (force or self._kernel_probe_until.get(ep, 0.0) <= mono)
            ):
                self._kernel_probe_until[ep] = mono + KERNEL_METRICS_THROTTLE_SEC
                try:
                    outputs = await runtime_executor.execute_code(
                        db, ep, _PROBE_VM_METRICS_PY, kind="python", timeout=15.0
                    )
                    raw_out = "\n".join(o.get("text") or "" for o in outputs)
                    vm_metrics = parse_vm_metrics_output(raw_out)
                    if vm_metrics is not None:
                        vm_source = "kernel"
                except Exception as exc:
                    logger.warning("Kernel telemetry fallback failed for %s: %s", ep, exc)

        merged = _merge_http_and_vm_metrics(
            http_metrics,
            vm_metrics,
            latency_ms=latency_ms,
            kernel_busy=kernel_busy,
            vm_source=vm_source,
        )

        if merged is None:
            reasons = [r for r in (ssh_err, http_err) if r]
            self._last_metrics_error[ep] = " | ".join(reasons) if reasons else "No telemetry source available"
            return None

        self._record_metric_sample(db, meta, merged, now)
        return self._latest_metrics[ep]

    def _record_metric_sample(
        self, db: AsyncSession, meta: SessionMeta, m: dict[str, Any], now: datetime
    ) -> None:
        ep = meta.endpoint
        if m.get("gpu_name") and not meta.gpu_name:
            meta.gpu_name = str(m["gpu_name"])[:128]
        if m.get("vram_mib") and not meta.vram_mib:
            meta.vram_mib = int(m["vram_mib"])

        sample_dict = {
            "sampled_at": now.isoformat(),
            "ram_used_gib": round(float(m.get("ram_used_gib") or 0.0), 2),
            "ram_total_gib": round(float(m.get("ram_total_gib") or 0.0), 2),
            "vram_used_gib": round(float(m.get("vram_used_gib") or 0.0), 2),
            "vram_total_gib": round(float(m.get("vram_total_gib") or 0.0), 2),
            "gpu_util_pct": m.get("gpu_util_pct"),
            "disk_used_gib": round(float(m.get("disk_used_gib") or 0.0), 2),
            "disk_total_gib": round(float(m.get("disk_total_gib") or 0.0), 2),
            "proxy_latency_ms": m.get("proxy_latency_ms"),
            "kernel_busy": bool(m.get("kernel_busy")),
            "source": m.get("source") or "ssh",
        }
        self._latest_metrics[ep] = sample_dict
        self._last_metrics_error.pop(ep, None)

        db.add(
            MetricSample(
                endpoint=ep,
                sampled_at=now,
                ram_used_gib=sample_dict["ram_used_gib"],
                ram_total_gib=sample_dict["ram_total_gib"],
                vram_used_gib=sample_dict["vram_used_gib"],
                vram_total_gib=sample_dict["vram_total_gib"],
                gpu_util_pct=sample_dict["gpu_util_pct"],
                disk_used_gib=sample_dict["disk_used_gib"],
                disk_total_gib=sample_dict["disk_total_gib"],
                proxy_latency_ms=sample_dict["proxy_latency_ms"],
                kernel_busy=sample_dict["kernel_busy"],
            )
        )

        is_busy = sample_dict["kernel_busy"] or (
            sample_dict["gpu_util_pct"] is not None and float(sample_dict["gpu_util_pct"]) >= 5.0
        )
        if is_busy:
            self._idle_since.pop(ep, None)
            meta.last_activity_at = now
            if meta.status == "idle":
                meta.status = "running"
        else:
            self._idle_since.setdefault(ep, now)
            if meta.status == "running" and self.get_idle_seconds(ep) >= 120:
                meta.status = "idle"

    async def poll_once(self) -> dict[str, Any]:
        factory = get_session_factory()
        now = utcnow()
        dt_hours = (
            min(0.25, max(0.0, (now - self._last_poll_at).total_seconds() / 3600.0))
            if self._last_poll_at
            else 0.0
        )
        self._last_poll_at = now

        async with factory() as db:
            if settings.demo_mode:
                await colab_manager.seed_demo_accounts(db)

            acc_res = await db.execute(select(GoogleAccount))
            accounts = list(acc_res.scalars().all())
            active_total = 0
            anomalies: list[dict[str, Any]] = []

            for account in accounts:
                usage: dict[str, Any] | None = None
                usage_err: str | None = None
                try:
                    usage = await colab_manager.fetch_usage(db, account)
                except Exception as exc:
                    usage_err = str(exc)
                    logger.warning(
                        "Usage fetch failed for %s (continuing with assignments & metrics): %s",
                        account.email,
                        exc,
                    )

                try:
                    assignments = await colab_manager.fetch_assignments(db, account)
                except Exception as exc:
                    account.status = "error"
                    account.last_error = str(exc)
                    account.last_polled_at = now
                    await db.commit()
                    # Still poll cached active sessions for this account if proxy token is still valid
                    fallback_res = await db.execute(
                        select(SessionMeta).where(
                            SessionMeta.google_account_id == account.id,
                            SessionMeta.status.in_(("running", "idle", "orphan")),
                        )
                    )
                    for meta in fallback_res.scalars().all():
                        if meta.runtime_url and meta.encrypted_proxy_token:
                            try:
                                await self.collect_session_metrics(db, meta, now=now)
                            except Exception:
                                pass
                    await db.commit()
                    continue

                account.status = "active"
                account.last_error = f"usage: {usage_err}" if usage_err else None
                if usage is not None:
                    account.balance_cu = usage["paid_compute_units_balance"]
                    account.rate_cu_per_hour = usage["consumption_rate_hourly"]
                account.assignments_count = len(assignments)
                account.last_polled_at = now

                if usage is not None:
                    db.add(
                        UsageSample(
                            google_account_id=account.id,
                            sampled_at=now,
                            balance_cu=account.balance_cu or 0.0,
                            rate_cu_per_hour=account.rate_cu_per_hour or 0.0,
                            assignments_count=account.assignments_count,
                        )
                    )

                # Reconcile sessions for this account
                sess_res = await db.execute(
                    select(SessionMeta).where(SessionMeta.google_account_id == account.id)
                )
                existing_map = {s.endpoint: s for s in sess_res.scalars().all()}
                live_endpoints: set[str] = set()
                live_metas: list[SessionMeta] = []

                for item in assignments:
                    ep = item["endpoint"]
                    live_endpoints.add(ep)
                    meta = existing_map.get(ep)
                    if meta is None:
                        # Untracked / browser-opened runtime -> orphan
                        meta = SessionMeta(
                            endpoint=ep,
                            google_account_id=account.id,
                            alias=f"orphan-{ep[-6:]}",
                            group_name="unmanaged",
                            tags=["external"],
                            accelerator=item["accelerator"],
                            variant=item["variant"],
                            machine_shape=item["machine_shape"],
                            gpu_name=item.get("gpu_name"),
                            vram_mib=item.get("vram_mib"),
                            runtime_url=item["url"],
                            encrypted_proxy_token=encrypt_secret(item["token"]),
                            token_expires_at=item["token_expires_at"],
                            status="orphan",
                            managed=False,
                            created_at=item.get("started_at") or now,
                            started_at=item.get("started_at") or now,
                            last_seen_at=now,
                            last_activity_at=now,
                        )
                        db.add(meta)
                        anomalies.append(
                            {
                                "kind": "orphan_detected",
                                "account_email": account.email,
                                "endpoint": ep,
                                "accelerator": item["accelerator"],
                            }
                        )
                    else:
                        meta.runtime_url = item["url"]
                        meta.encrypted_proxy_token = encrypt_secret(item["token"])
                        meta.token_expires_at = item["token_expires_at"]
                        meta.last_seen_at = now
                        if item.get("gpu_name") and not meta.gpu_name:
                            meta.gpu_name = item["gpu_name"]
                        if item.get("vram_mib") and not meta.vram_mib:
                            meta.vram_mib = item["vram_mib"]
                        if meta.status == "stopping":
                            stopped_at = meta.stopped_at
                            if stopped_at and stopped_at.tzinfo is None:
                                stopped_at = stopped_at.replace(tzinfo=timezone.utc)
                            if stopped_at and (now - stopped_at).total_seconds() > STOPPING_GRACE_SEC:
                                meta.status = "orphan"
                                anomalies.append(
                                    {
                                        "kind": "stop_failed_orphan",
                                        "account_email": account.email,
                                        "endpoint": ep,
                                        "accelerator": meta.accelerator,
                                    }
                                )
                        elif meta.status == "stopped":
                            meta.status = "running" if meta.managed else "orphan"
                    live_metas.append(meta)

                # Mark disappeared sessions as stopped
                for ep, meta in existing_map.items():
                    if ep not in live_endpoints and meta.status not in ("stopped",):
                        was_unexpected = meta.status in ("running", "idle")
                        meta.status = "stopped"
                        meta.stopped_at = meta.stopped_at or now
                        meta.keep_alive_enabled = False
                        meta.watchdog_armed = False
                        self._idle_since.pop(ep, None)
                        self._latest_metrics.pop(ep, None)
                        self._last_metrics_error.pop(ep, None)
                        self._ssh_fail_until.pop(ep, None)
                        self._kernel_probe_until.pop(ep, None)
                        if was_unexpected:
                            anomalies.append(
                                {
                                    "kind": "unexpected_reclaim",
                                    "account_email": account.email,
                                    "endpoint": ep,
                                    "alias": meta.alias,
                                }
                            )

                # Estimate rates & accrue spend
                rates = estimate_session_rates(account.rate_cu_per_hour, live_metas)
                for meta in live_metas:
                    est_rate = rates.get(meta.endpoint)
                    meta.estimated_rate_cu_h = est_rate
                    if est_rate and dt_hours > 0:
                        meta.spend_accrued_cu = round((meta.spend_accrued_cu or 0.0) + est_rate * dt_hours, 4)

                    try:
                        await self.collect_session_metrics(db, meta, now=now)
                    except Exception as exc:
                        logger.warning("Metrics collection error for %s: %s", meta.endpoint, exc)

                active_total += len(live_metas)

            await db.commit()

            # Periodic pruning
            self._prune_counter += 1
            if self._prune_counter % 20 == 0:
                usage_cutoff = now - timedelta(days=RETENTION_USAGE_DAYS)
                metric_cutoff = now - timedelta(hours=RETENTION_METRICS_HOURS)
                await db.execute(delete(UsageSample).where(UsageSample.sampled_at < usage_cutoff))
                await db.execute(delete(MetricSample).where(MetricSample.sampled_at < metric_cutoff))
                await db.commit()

            summary = {
                "timestamp": now.isoformat(),
                "accounts_count": len(accounts),
                "active_sessions": active_total,
                "anomalies": anomalies,
            }

            for hook in self._guardrail_hooks:
                try:
                    await hook(db, summary)
                except Exception as exc:
                    logger.warning("Guardrail hook error: %s", exc)

        await event_hub.broadcast("telemetry.update", summary)
        return summary


async def build_analytics_overview(db: AsyncSession) -> dict[str, Any]:
    now = utcnow()
    today_start = now.replace(hour=0, minute=0, second=0, microsecond=0)
    d7_start = now - timedelta(days=7)
    d30_start = now - timedelta(days=30)

    accounts = list((await db.execute(select(GoogleAccount).order_by(GoogleAccount.created_at.asc()))).scalars().all())
    sessions = list((await db.execute(select(SessionMeta).order_by(desc(SessionMeta.created_at)))).scalars().all())

    samples_res = await db.execute(
        select(UsageSample).where(UsageSample.sampled_at >= d30_start - timedelta(hours=1))
    )
    by_acc: dict[str, list[tuple[datetime, float]]] = {}
    for row in samples_res.scalars().all():
        ts = row.sampled_at
        if ts.tzinfo is None:
            ts = ts.replace(tzinfo=timezone.utc)
        by_acc.setdefault(row.google_account_id, []).append((ts, row.balance_cu))

    total_balance = 0.0
    total_rate = 0.0
    spend_today = 0.0
    spend_7d = 0.0
    spend_30d = 0.0
    account_cards: list[dict[str, Any]] = []

    for acc in accounts:
        bal = float(acc.balance_cu or 0.0)
        rate = float(acc.rate_cu_per_hour or 0.0)
        total_balance += bal
        total_rate += rate
        acc_samples = by_acc.get(acc.id, [])
        st = compute_spend_since(acc_samples, today_start) or 0.0
        s7 = compute_spend_since(acc_samples, d7_start) or 0.0
        s30 = compute_spend_since(acc_samples, d30_start) or 0.0
        spend_today += st
        spend_7d += s7
        spend_30d += s30
        runway_hours = round(bal / rate, 2) if rate > 0 else None
        low_alert = (
            acc.low_balance_threshold_cu is not None
            and acc.balance_cu is not None
            and acc.balance_cu <= acc.low_balance_threshold_cu
        )
        account_cards.append(
            {
                "id": acc.id,
                "email": acc.email,
                "label": acc.label,
                "status": acc.status,
                "balance_cu": acc.balance_cu,
                "rate_cu_per_hour": acc.rate_cu_per_hour,
                "assignments_count": acc.assignments_count,
                "runway_hours": runway_hours,
                "low_balance_alert": low_alert,
                "spend_today_cu": round(st, 3),
                "spend_7d_cu": round(s7, 3),
                "spend_30d_cu": round(s30, 3),
            }
        )

    active_sessions = [s for s in sessions if s.status in ("running", "idle", "orphan", "stopping")]
    orphan_sessions = [s for s in active_sessions if s.status == "orphan"]
    idle_sessions = [s for s in active_sessions if s.status == "idle"]

    return {
        "timestamp": now.isoformat(),
        "total_balance_cu": round(total_balance, 2),
        "total_rate_cu_per_hour": round(total_rate, 2),
        "total_runway_hours": round(total_balance / total_rate, 2) if total_rate > 0 else None,
        "spend_today_cu": round(spend_today, 3),
        "spend_7d_cu": round(spend_7d, 3),
        "spend_30d_cu": round(spend_30d, 3),
        "active_sessions_count": len(active_sessions),
        "orphan_sessions_count": len(orphan_sessions),
        "idle_sessions_count": len(idle_sessions),
        "accounts": account_cards,
    }


telemetry_poller = TelemetryPoller()
