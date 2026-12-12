"""Simulated multi-account Colab backend for demo mode and automated tests."""

from __future__ import annotations

import math
import random
import stat as _stat
import time
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Any


@dataclass
class DemoRuntime:
    endpoint: str
    account_email: str
    accelerator: str
    variant: str
    machine_shape: str
    gpu_name: str | None
    vram_mib: int
    ram_total_gib: float
    disk_total_gib: float
    started_at: datetime
    managed: bool = True
    kernel_busy: bool = False
    files: dict[str, bytes] = field(default_factory=dict)
    file_modes: dict[str, str] = field(default_factory=dict)
    processes: list[dict[str, Any]] = field(default_factory=list)
    listening_ports: list[dict[str, Any]] = field(default_factory=list)
    drive_mounted: bool = False


class DemoColabStore:
    """In-memory multi-account mock Colab cloud for local testing and demo mode."""

    def __init__(self) -> None:
        self.reset()

    def reset(self) -> None:
        now = datetime.now(timezone.utc)
        self._tick = 0
        self.drive_notebooks: dict[str, dict[str, Any]] = {}
        self.assign_failures: dict[tuple[str, str], list[str]] = {}
        self.accounts: dict[str, dict[str, Any]] = {
            "researcher@example.com": {
                "email": "researcher@example.com",
                "balance_cu": 412.65,
                "base_rate": 0.0,
            },
            "gpu-pool@example.com": {
                "email": "gpu-pool@example.com",
                "balance_cu": 14.20,
                "base_rate": 0.0,
            },
        }
        ep1 = "m-s-demo-a100-01"
        ep2 = "m-s-demo-t4-02"
        ep3 = "m-s-demo-orphan-03"
        self.runtimes: dict[str, DemoRuntime] = {
            ep1: DemoRuntime(
                endpoint=ep1,
                account_email="researcher@example.com",
                accelerator="A100",
                variant="GPU",
                machine_shape="HIGH_RAM",
                gpu_name="NVIDIA A100-SXM4-80GB",
                vram_mib=81920,
                ram_total_gib=167.1,
                disk_total_gib=235.7,
                started_at=now - timedelta(minutes=74),
                managed=True,
                kernel_busy=True,
                drive_mounted=True,
                files={
                    "content/train.py": b"import time\nfor step in range(1, 501):\n    print(f'step {step}/500 loss={1.2/(step**0.3):.4f} lr=0.0002')\n",
                    "content/train.log": (
                        "2026-12-10 10:00:01 Loading dataset...\n"
                        "2026-12-10 10:01:15 step 50/500 loss=0.8421 val_loss=0.8910 lr=0.0002\n"
                        "2026-12-10 10:03:20 step 100/500 loss=0.6914 val_loss=0.7342 lr=0.0002\n"
                        "2026-12-10 10:05:45 step 150/500 loss=0.5832 val_loss=0.6205 lr=0.00018\n"
                        "2026-12-10 10:08:12 step 200/500 loss=0.4910 val_loss=0.5411 lr=0.00015\n"
                        " 45%|████▌     | 225/500 [12:34<15:20, 3.12it/s] loss=0.4521 val_loss=0.5102\n"
                    ).encode("utf-8"),
                    "content/requirements.txt": b"torch>=2.4\ntransformers>=4.45\naccelerate\n",
                    "content/drive/MyDrive/colab-templates/finetune_lora.ipynb": (
                        '{"cells":[{"cell_type":"markdown","metadata":{},"source":["# LoRA Fine-Tune Template\\n"]},'
                        '{"cell_type":"code","execution_count":null,"metadata":{},"outputs":[],"source":['
                        '"model_name = \\"Qwen/Qwen2.5-7B\\" # @param {type:\\"string\\"}\\n",'
                        '"epochs = 3 # @param {type:\\"integer\\"}\\n",'
                        '"print(\\"Running LoRA on\\", model_name, \\"for\\", epochs, \\"epochs\\")\\n"]}],'
                        '"metadata":{"kernelspec":{"display_name":"Python 3","language":"python","name":"python3"}},'
                        '"nbformat":4,"nbformat_minor":5}'
                    ).encode("utf-8"),
                    "content/drive/MyDrive/colab-templates/setup_env.sh": (
                        b"#!/bin/bash\nset -e\npip install -q bitsandbytes peft trl\necho 'Environment ready!'\n"
                    ),
                },
                processes=[
                    {"pid": 1421, "user": "root", "cpu_pct": 142.3, "mem_pct": 18.4, "rss_mib": 31200, "vram_mib": 58420, "cmd": "python3 train.py --model llama3-8b", "protected": False},
                    {"pid": 88, "user": "root", "cpu_pct": 0.4, "mem_pct": 0.2, "rss_mib": 320, "vram_mib": 0, "cmd": "jupyter-server --port 8080", "protected": True},
                ],
                listening_ports=[
                    {"port": 8188, "bind_addr": "0.0.0.0", "pid": 2104, "process": "python3", "cmd": "python3 main.py --listen 0.0.0.0 --port 8188", "suggested_label": "ComfyUI", "suggested_slug": "comfyui", "is_reserved": False},
                    {"port": 7860, "bind_addr": "0.0.0.0", "pid": 2210, "process": "python3", "cmd": "python3 app.py --server-port 7860", "suggested_label": "Gradio", "suggested_slug": "gradio", "is_reserved": False},
                    {"port": 8000, "bind_addr": "0.0.0.0", "pid": 2305, "process": "vllm", "cmd": "python3 -m vllm.entrypoints.openai.api_server --port 8000", "suggested_label": "vLLM API", "suggested_slug": "vllm", "is_reserved": False},
                    {"port": 8080, "bind_addr": "127.0.0.1", "pid": 88, "process": "jupyter-server", "cmd": "jupyter-server --port 8080", "suggested_label": "Colab Reserved", "suggested_slug": "colab", "is_reserved": True},
                ],
            ),
            ep2: DemoRuntime(
                endpoint=ep2,
                account_email="researcher@example.com",
                accelerator="T4",
                variant="GPU",
                machine_shape="STANDARD",
                gpu_name="Tesla T4",
                vram_mib=15360,
                ram_total_gib=12.7,
                disk_total_gib=112.6,
                started_at=now - timedelta(minutes=26),
                managed=True,
                kernel_busy=False,
                files={
                    "content/eval.log": b"Evaluating checkpoint...\naccuracy: 0.892 f1: 0.878 loss: 0.312\n",
                },
                processes=[
                    {"pid": 612, "user": "root", "cpu_pct": 1.2, "mem_pct": 4.1, "rss_mib": 540, "vram_mib": 1024, "cmd": "python3 -m ipykernel_launcher", "protected": False},
                    {"pid": 77, "user": "root", "cpu_pct": 0.2, "mem_pct": 0.3, "rss_mib": 210, "vram_mib": 0, "cmd": "jupyter-server --port 8080", "protected": True},
                ],
            ),
            ep3: DemoRuntime(
                endpoint=ep3,
                account_email="gpu-pool@example.com",
                accelerator="L4",
                variant="GPU",
                machine_shape="STANDARD",
                gpu_name="NVIDIA L4",
                vram_mib=23034,
                ram_total_gib=53.0,
                disk_total_gib=112.6,
                started_at=now - timedelta(minutes=48),
                managed=False,  # Simulated external browser runtime -> orphan
                kernel_busy=False,
                files={"content/README.txt": b"Opened in browser.\n"},
                processes=[
                    {"pid": 90, "user": "root", "cpu_pct": 0.1, "mem_pct": 0.2, "rss_mib": 190, "vram_mib": 0, "cmd": "jupyter-server --port 8080", "protected": True},
                ],
            ),
        }

    def _rate_for(self, acc: str, shape: str) -> float:
        table = {
            "NONE": 0.08,
            "T4": 1.96 if shape == "STANDARD" else 2.45,
            "L4": 4.82,
            "G4": 5.20,
            "A100": 11.77 if shape == "HIGH_RAM" else 8.95,
            "H100": 17.65,
            "V5E1": 5.50,
            "V6E1": 8.40,
        }
        return table.get(acc.upper(), 1.50)

    def get_usage(self, email: str) -> dict[str, Any]:
        acc = self.accounts.setdefault(email, {"email": email, "balance_cu": 100.0, "base_rate": 0.0})
        rts = [r for r in self.runtimes.values() if r.account_email == email]
        rate = round(sum(self._rate_for(r.accelerator, r.machine_shape) for r in rts), 2)
        # Slowly deduct tiny CU per poll
        if rate > 0:
            acc["balance_cu"] = max(0.0, round(acc["balance_cu"] - rate / 3600.0 * 15.0, 4))
        return {
            "paid_compute_units_balance": round(acc["balance_cu"], 2),
            "consumption_rate_hourly": rate,
            "assignments_count": len(rts),
        }

    def list_assignments(self, email: str) -> list[dict[str, Any]]:
        now = datetime.now(timezone.utc)
        out = []
        for r in self.runtimes.values():
            if r.account_email != email:
                continue
            out.append(
                {
                    "endpoint": r.endpoint,
                    "accelerator": r.accelerator,
                    "variant": r.variant,
                    "machine_shape": r.machine_shape,
                    "gpu_name": r.gpu_name,
                    "vram_mib": r.vram_mib,
                    "url": f"https://demo-proxy.colab.local/{r.endpoint}",
                    "token": f"demo-token-{r.endpoint}",
                    "token_expires_at": now + timedelta(minutes=55),
                    "started_at": r.started_at,
                }
            )
        return out

    def assign(
        self,
        email: str,
        *,
        accelerator: str = "NONE",
        variant: str = "DEFAULT",
        machine_shape: str = "STANDARD",
    ) -> dict[str, Any]:
        acc_key = accelerator.upper()
        for key in ((email, acc_key), (email, "*")):
            q = self.assign_failures.get(key)
            if q:
                raise RuntimeError(q.pop(0))
        now = datetime.now(timezone.utc)
        ep = f"m-s-demo-{accelerator.lower()}-{uuid.uuid4().hex[:6]}"
        vram_map = {
            "NONE": (None, 0, 12.7),
            "T4": ("Tesla T4", 15360, 12.7 if machine_shape == "STANDARD" else 51.0),
            "L4": ("NVIDIA L4", 23034, 53.0),
            "G4": ("NVIDIA RTX PRO", 24576, 53.0),
            "A100": ("NVIDIA A100-SXM4-80GB", 81920, 83.5 if machine_shape == "STANDARD" else 167.1),
            "H100": ("NVIDIA H100 80GB HBM3", 81920, 167.1),
            "V5E1": ("TPU v5e-1", 16384, 47.0),
            "V6E1": ("TPU v6e-1", 32768, 96.0),
        }
        gpu_name, vram_mib, ram_gib = vram_map.get(accelerator.upper(), ("Tesla T4", 15360, 12.7))
        rt = DemoRuntime(
            endpoint=ep,
            account_email=email,
            accelerator=accelerator.upper(),
            variant=variant.upper(),
            machine_shape=machine_shape.upper(),
            gpu_name=gpu_name,
            vram_mib=vram_mib,
            ram_total_gib=ram_gib,
            disk_total_gib=112.6 if accelerator.upper() in ("NONE", "T4") else 235.7,
            started_at=now,
            managed=True,
            kernel_busy=False,
            files={"content/sample_data.txt": b"Hello from Colab Hub Demo VM\n"},
            processes=[
                {"pid": 100, "user": "root", "cpu_pct": 0.3, "mem_pct": 0.5, "rss_mib": 220, "vram_mib": 0, "cmd": "jupyter-server --port 8080", "protected": True},
            ],
        )
        self.runtimes[ep] = rt
        return {
            "endpoint": ep,
            "accelerator": rt.accelerator,
            "variant": rt.variant,
            "machine_shape": rt.machine_shape,
            "gpu_name": rt.gpu_name,
            "vram_mib": rt.vram_mib,
            "url": f"https://demo-proxy.colab.local/{ep}",
            "token": f"demo-token-{ep}",
            "token_expires_at": now + timedelta(minutes=55),
            "started_at": now,
        }

    def unassign(self, endpoint: str) -> bool:
        return self.runtimes.pop(endpoint, None) is not None

    def get_metrics(self, endpoint: str) -> dict[str, Any] | None:
        rt = self.runtimes.get(endpoint)
        if rt is None:
            return None
        self._tick += 1
        wave = 0.5 + 0.5 * math.sin(self._tick * 0.4 + hash(endpoint) % 7)
        if rt.kernel_busy:
            ram_used = round(rt.ram_total_gib * (0.28 + 0.08 * wave), 2)
            vram_total = round(rt.vram_mib / 1024.0, 2)
            vram_used = round(vram_total * (0.68 + 0.1 * wave), 2) if vram_total > 0 else 0.0
            gpu_util = round(78.0 + 18.0 * wave, 1) if vram_total > 0 else None
        else:
            ram_used = round(rt.ram_total_gib * (0.09 + 0.02 * wave), 2)
            vram_total = round(rt.vram_mib / 1024.0, 2)
            vram_used = round(min(1.2, vram_total * 0.05), 2) if vram_total > 0 else 0.0
            gpu_util = round(1.5 + 1.5 * wave, 1) if vram_total > 0 else None

        disk_used = round(rt.disk_total_gib * 0.24, 2)
        return {
            "ram_used_gib": ram_used,
            "ram_total_gib": rt.ram_total_gib,
            "vram_used_gib": vram_used,
            "vram_total_gib": vram_total,
            "gpu_util_pct": gpu_util,
            "disk_used_gib": disk_used,
            "disk_total_gib": rt.disk_total_gib,
            "proxy_latency_ms": round(28.0 + random.uniform(2.0, 14.0), 1),
            "kernel_busy": rt.kernel_busy,
            "started_at": rt.started_at.isoformat(),
        }

    def list_files(self, endpoint: str, path: str = "content") -> list[dict[str, Any]]:
        rt = self.runtimes.get(endpoint)
        if rt is None:
            raise FileNotFoundError(f"Runtime {endpoint} not found")
        prefix = path.strip("/")
        prefix_slash = f"{prefix}/" if prefix else ""
        dirs: set[str] = set()
        items: list[dict[str, Any]] = []
        now_iso = datetime.now(timezone.utc).isoformat()

        def _fmt_perms(mode_str: str, is_dir: bool) -> str:
            try:
                m = int(mode_str, 8)
            except Exception:
                m = 0o755 if is_dir else 0o644
            flag = _stat.S_IFDIR if is_dir else _stat.S_IFREG
            return _stat.filemode(flag | (m & 0o7777))

        for fpath, raw in rt.files.items():
            clean = fpath.strip("/")
            if prefix_slash and not clean.startswith(prefix_slash):
                continue
            rel = clean[len(prefix_slash):] if prefix_slash else clean
            if not rel:
                continue
            if "/" in rel:
                dname = rel.split("/", 1)[0]
                if dname not in dirs:
                    dirs.add(dname)
                    dpath = f"{prefix_slash}{dname}"
                    dmode = rt.file_modes.get(dpath, "0755")
                    items.append(
                        {
                            "name": dname,
                            "path": dpath,
                            "type": "directory",
                            "size": 0,
                            "mode": dmode,
                            "perms": _fmt_perms(dmode, True),
                            "owner": "root",
                            "group": "root",
                            "last_modified": now_iso,
                        }
                    )
            else:
                default_m = "0755" if rel.endswith(".sh") else "0644"
                fmode = rt.file_modes.get(clean, default_m)
                items.append(
                    {
                        "name": rel,
                        "path": clean,
                        "type": "file",
                        "size": len(raw),
                        "mode": fmode,
                        "perms": _fmt_perms(fmode, False),
                        "owner": "root",
                        "group": "root",
                        "last_modified": now_iso,
                    }
                )
        items.sort(key=lambda x: (x["type"] != "directory", x["name"].lower()))
        return items

    def rename_file(self, endpoint: str, old_path: str, new_path: str) -> None:
        rt = self.runtimes.get(endpoint)
        if rt is None:
            raise FileNotFoundError(f"Runtime {endpoint} not found")
        old_key = old_path.strip("/")
        new_key = new_path.strip("/")
        moved = False
        for k in list(rt.files.keys()):
            if k == old_key:
                rt.files[new_key] = rt.files.pop(k)
                if k in rt.file_modes:
                    rt.file_modes[new_key] = rt.file_modes.pop(k)
                moved = True
            elif k.startswith(old_key + "/"):
                target_k = new_key + k[len(old_key) :]
                rt.files[target_k] = rt.files.pop(k)
                if k in rt.file_modes:
                    rt.file_modes[target_k] = rt.file_modes.pop(k)
                moved = True
        if not moved:
            raise FileNotFoundError(f"Path /{old_key} not found")

    def chmod_file(self, endpoint: str, path: str, mode: str, recursive: bool = False) -> None:
        rt = self.runtimes.get(endpoint)
        if rt is None:
            raise FileNotFoundError(f"Runtime {endpoint} not found")
        key = path.strip("/")
        norm_mode = mode.zfill(4)
        matched = False
        if key in rt.files:
            rt.file_modes[key] = norm_mode
            matched = True
        else:
            prefix = key + "/"
            for k in list(rt.files.keys()):
                if k.startswith(prefix):
                    matched = True
                    if recursive:
                        rt.file_modes[k] = norm_mode
            if matched:
                rt.file_modes[key] = norm_mode
        if not matched:
            raise FileNotFoundError(f"Path /{key} not found")

    def list_listening_ports(self, endpoint: str) -> list[dict[str, Any]]:
        rt = self.runtimes.get(endpoint)
        if rt is None:
            raise FileNotFoundError(f"Runtime {endpoint} not found")
        return list(rt.listening_ports)

    def read_file(self, endpoint: str, path: str) -> bytes:
        rt = self.runtimes.get(endpoint)
        if rt is None:
            raise FileNotFoundError(f"Runtime {endpoint} not found")
        key = path.strip("/")
        if key not in rt.files:
            raise FileNotFoundError(f"File /{key} not found")
        return rt.files[key]

    def write_file(self, endpoint: str, path: str, data: bytes) -> None:
        rt = self.runtimes.get(endpoint)
        if rt is None:
            raise FileNotFoundError(f"Runtime {endpoint} not found")
        rt.files[path.strip("/")] = data

    def delete_file(self, endpoint: str, path: str) -> None:
        rt = self.runtimes.get(endpoint)
        if rt is None:
            raise FileNotFoundError(f"Runtime {endpoint} not found")
        key = path.strip("/")
        removed = False
        for k in list(rt.files.keys()):
            if k == key or k.startswith(key + "/"):
                del rt.files[k]
                removed = True
        if not removed:
            raise FileNotFoundError(f"Path /{key} not found")

    def list_processes(self, endpoint: str) -> list[dict[str, Any]]:
        rt = self.runtimes.get(endpoint)
        if rt is None:
            raise FileNotFoundError(f"Runtime {endpoint} not found")
        return list(rt.processes)

    def kill_process(self, endpoint: str, pid: int, force: bool = False) -> dict[str, Any]:
        rt = self.runtimes.get(endpoint)
        if rt is None:
            raise FileNotFoundError(f"Runtime {endpoint} not found")
        for idx, p in enumerate(rt.processes):
            if p["pid"] == pid:
                if p.get("protected"):
                    raise ValueError(f"Process {pid} is protected")
                rt.processes.pop(idx)
                return {"ok": True, "pid": pid, "signal": "SIGKILL" if force else "SIGTERM"}
        raise FileNotFoundError(f"Process {pid} not found")

    def execute_code(self, endpoint: str, code: str) -> list[dict[str, Any]]:
        rt = self.runtimes.get(endpoint)
        if rt is None:
            raise FileNotFoundError(f"Runtime {endpoint} not found")
        text = f"[demo:{endpoint}] Executed {len(code)} bytes:\n"
        if "nvidia-smi" in code:
            text += f"{rt.gpu_name or 'No GPU'}, {rt.vram_mib}\n"
        else:
            lines = [ln for ln in code.strip().splitlines() if ln.strip()]
            text += f">>> {lines[0] if lines else ''}\nOK ({time.strftime('%H:%M:%S')})\n"
        return [{"output_type": "stream", "name": "stdout", "text": text}]


    def upsert_drive_notebook(
        self,
        email: str,
        *,
        filename: str,
        content: bytes,
        folder_name: str = "Colab Hub",
        existing_file_id: str | None = None,
    ) -> dict[str, Any]:
        now_iso = datetime.now(timezone.utc).isoformat()
        updated = False
        if existing_file_id and existing_file_id in self.drive_notebooks:
            file_id = existing_file_id
            updated = True
        else:
            file_id = f"demo-colab-{uuid.uuid4().hex[:12]}"
        folder_id = f"demo-folder-{abs(hash((email, folder_name))) % 100000:05d}" if folder_name else None
        record = {
            "account_email": email,
            "file_id": file_id,
            "filename": filename,
            "folder_id": folder_id,
            "folder_name": folder_name,
            "size": len(content),
            "content": content,
            "colab_url": f"https://colab.research.google.com/drive/{file_id}",
            "drive_web_url": f"https://drive.google.com/file/d/{file_id}/view",
            "synced_at": now_iso,
            "updated": updated,
        }
        self.drive_notebooks[file_id] = record
        return {k: v for k, v in record.items() if k != "content"}


demo_store = DemoColabStore()
