"""ColabRuntime code execution, VM Watchdog, Keep-Alive heartbeat, and interactive DriveMount."""

from __future__ import annotations

import asyncio
import base64
import json
import logging
import threading
import uuid
from dataclasses import dataclass, field
from datetime import timedelta
from typing import Any

from colab_cli.runtime import ColabRuntime
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import settings
from app.models import GoogleAccount, SessionMeta, utcnow
from app.services.colab_manager import colab_manager
from app.services.demo_backend import demo_store

logger = logging.getLogger("colab-hub.runtime")

# Stdlib-only detached VM watchdog (calls $TBE_RUNTIME_ADDR/unassign even if VPS disconnects)
VM_WATCHDOG_SCRIPT = r'''
import json, os, subprocess, sys, time, urllib.request

DIR = "/root/.colab-hub"
CFG_PATH = os.path.join(DIR, "watchdog.json")
HB_PATH = os.path.join(DIR, "heartbeat")
PID_PATH = os.path.join(DIR, "watchdog.pid")
os.makedirs(DIR, exist_ok=True)
with open(PID_PATH, "w") as f:
    f.write(str(os.getpid()))

def find_tbe_addr():
    addr = os.environ.get("TBE_RUNTIME_ADDR")
    if addr:
        return addr
    for pid in os.listdir("/proc"):
        if not pid.isdigit():
            continue
        try:
            raw = open(f"/proc/{pid}/environ", "rb").read()
            for item in raw.split(b"\x00"):
                if item.startswith(b"TBE_RUNTIME_ADDR="):
                    return item.split(b"=", 1)[1].decode("utf-8", errors="ignore")
        except Exception:
            pass
    return None

def gpu_busy():
    try:
        out = subprocess.check_output(
            ["nvidia-smi", "--query-gpu=utilization.gpu", "--format=csv,noheader,nounits"],
            text=True, timeout=5, stderr=subprocess.DEVNULL
        )
        for line in out.splitlines():
            line = line.strip()
            if line and float(line) >= 5.0:
                return True
    except Exception:
        pass
    return False

def unassign_self(addr):
    if not addr:
        return
    url = f"http://{addr}/unassign"
    for _ in range(3):
        try:
            req = urllib.request.Request(url, data=b"{}", method="POST")
            urllib.request.urlopen(req, timeout=10)
            return
        except Exception:
            time.sleep(10)

tbe_addr = find_tbe_addr()
started = time.time()
last_busy = started

while True:
    time.sleep(15)
    try:
        cfg = json.loads(open(CFG_PATH).read())
    except Exception:
        continue
    if cfg.get("cancelled"):
        break
    now = time.time()
    deadline = cfg.get("deadline_epoch")
    idle_s = int(cfg.get("idle_timeout_s") or 0)
    if gpu_busy():
        last_busy = now
    hb_mtime = os.path.getmtime(HB_PATH) if os.path.exists(HB_PATH) else 0.0
    last_active = max(started, last_busy, hb_mtime)
    if deadline and now >= float(deadline):
        unassign_self(tbe_addr)
        break
    if idle_s > 0 and (now - last_active) >= idle_s:
        unassign_self(tbe_addr)
        break
'''


@dataclass
class DriveMountState:
    mount_id: str
    endpoint: str
    account_email: str
    mount_path: str
    status: str = "starting"  # starting | waiting_consent | mounting | completed | failed
    consent_url: str | None = None
    message: str = ""
    confirm_event: threading.Event = field(default_factory=threading.Event)
    cancelled: bool = False


class RuntimeExecutor:
    """Serialized ColabRuntime execution, watchdog, keep-alive, and DriveMount manager."""

    def __init__(self) -> None:
        self._exec_locks: dict[str, asyncio.Lock] = {}
        self._keep_alive_kernels: dict[str, str] = {}
        self._drive_mounts: dict[str, DriveMountState] = {}

    def _lock_for(self, endpoint: str) -> asyncio.Lock:
        lock = self._exec_locks.get(endpoint)
        if lock is None:
            lock = asyncio.Lock()
            self._exec_locks[endpoint] = lock
        return lock

    async def execute_code(
        self,
        db: AsyncSession,
        endpoint: str,
        code: str,
        *,
        kind: str = "python",
        timeout: float | None = 120.0,
        output_queue: asyncio.Queue[dict[str, Any] | None] | None = None,
    ) -> list[dict[str, Any]]:
        if kind == "shell":
            b64 = base64.b64encode(code.encode("utf-8")).decode("ascii")
            code = (
                "import base64, subprocess, sys\n"
                f"_cmd = base64.b64decode('{b64}').decode('utf-8')\n"
                "_p = subprocess.Popen(['/bin/bash', '-lc', _cmd], cwd='/content', "
                "stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, bufsize=1)\n"
                "for _line in _p.stdout:\n"
                "    sys.stdout.write(_line)\n"
                "    sys.stdout.flush()\n"
                "_rc = _p.wait()\n"
                "if _rc != 0:\n"
                "    raise RuntimeError(f'Shell command exited with code {_rc}')\n"
            )

        async with self._lock_for(endpoint):
            res = await db.execute(select(SessionMeta).where(SessionMeta.endpoint == endpoint))
            meta = res.scalar_one_or_none()
            if meta is None or meta.status == "stopped":
                raise ValueError(f"Active session {endpoint} not found")

            if settings.demo_mode:
                outputs = demo_store.execute_code(endpoint, code)
                if output_queue is not None:
                    for item in outputs:
                        await output_queue.put(item)
                    await output_queue.put(None)
                meta.last_activity_at = utcnow()
                await db.commit()
                return outputs

            url, token = await colab_manager.ensure_fresh_proxy(db, meta)
            loop = asyncio.get_running_loop()
            captured_ids: dict[str, str] = {}

            def _run_sync() -> list[dict[str, Any]]:
                rt = ColabRuntime(
                    url,
                    token,
                    session_name=meta.alias or endpoint,
                    kernel_id=meta.kernel_id,
                    session_id=meta.session_id,
                    on_kernel_started=lambda kid: captured_ids.__setitem__("kernel_id", kid),
                    on_session_started=lambda sid: captured_ids.__setitem__("session_id", sid),
                )

                def _hook(item: dict[str, Any]) -> None:
                    if output_queue is not None:
                        loop.call_soon_threadsafe(output_queue.put_nowait, item)

                try:
                    return rt.execute_code(
                        code,
                        allow_stdin=False,
                        output_hook=_hook if output_queue is not None else None,
                        timeout=timeout,
                    )
                finally:
                    try:
                        rt.stop(shutdown_kernel=False)
                    except Exception:
                        pass

            try:
                outputs = await asyncio.to_thread(_run_sync)
            finally:
                if output_queue is not None:
                    await output_queue.put(None)

            if captured_ids.get("kernel_id"):
                meta.kernel_id = captured_ids["kernel_id"]
            if captured_ids.get("session_id"):
                meta.session_id = captured_ids["session_id"]
            meta.last_activity_at = utcnow()
            await db.commit()
            return outputs

    async def arm_vm_watchdog(
        self,
        db: AsyncSession,
        endpoint: str,
        *,
        max_runtime_min: int | None = None,
        auto_stop_idle_min: int | None = None,
    ) -> dict[str, Any]:
        res = await db.execute(select(SessionMeta).where(SessionMeta.endpoint == endpoint))
        meta = res.scalar_one_or_none()
        if meta is None or meta.status == "stopped":
            raise ValueError(f"Active session {endpoint} not found")

        max_min = meta.max_runtime_min if max_runtime_min is None else max_runtime_min
        idle_min = meta.auto_stop_idle_min if auto_stop_idle_min is None else auto_stop_idle_min
        if meta.keep_alive_enabled:
            idle_min = 0

        deadline_s = int(max_min * 60) if max_min and max_min > 0 else 0
        idle_s = int(idle_min * 60) if idle_min and idle_min > 0 else 0

        if deadline_s == 0 and idle_s == 0:
            return await self.cancel_vm_watchdog(db, endpoint)

        now = utcnow()
        if not settings.demo_mode:
            script_b64 = base64.b64encode(VM_WATCHDOG_SCRIPT.encode("utf-8")).decode("ascii")
            launch_code = (
                "import base64, json, os, subprocess, sys, time\n"
                "d = '/root/.colab-hub'\n"
                "os.makedirs(d, exist_ok=True)\n"
                f"open(os.path.join(d, 'watchdog.py'), 'wb').write(base64.b64decode('{script_b64}'))\n"
                "now = time.time()\n"
                f"dl = (now + {deadline_s}) if {deadline_s} > 0 else None\n"
                f"cfg = {{'deadline_epoch': dl, 'idle_timeout_s': {idle_s}, 'cancelled': False}}\n"
                "tmp = os.path.join(d, 'watchdog.json.tmp')\n"
                "open(tmp, 'w').write(json.dumps(cfg))\n"
                "os.replace(tmp, os.path.join(d, 'watchdog.json'))\n"
                "pid_path = os.path.join(d, 'watchdog.pid')\n"
                "alive = False\n"
                "if os.path.exists(pid_path):\n"
                "    try:\n"
                "        pid = int(open(pid_path).read().strip())\n"
                "        os.kill(pid, 0)\n"
                "        alive = True\n"
                "    except Exception:\n"
                "        alive = False\n"
                "if not alive:\n"
                "    subprocess.Popen([sys.executable, os.path.join(d, 'watchdog.py')], "
                "start_new_session=True, close_fds=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)\n"
                "print('WATCHDOG_ARMED')\n"
            )
            await self.execute_code(db, endpoint, launch_code, timeout=30.0)

        meta.watchdog_armed = True
        meta.watchdog_deadline_at = (now + timedelta(seconds=deadline_s)) if deadline_s > 0 else None
        meta.max_runtime_min = max_min
        meta.auto_stop_idle_min = idle_min
        await db.commit()
        return {
            "armed": True,
            "deadline_at": meta.watchdog_deadline_at.isoformat() if meta.watchdog_deadline_at else None,
            "idle_timeout_min": idle_min,
        }

    async def cancel_vm_watchdog(self, db: AsyncSession, endpoint: str) -> dict[str, Any]:
        res = await db.execute(select(SessionMeta).where(SessionMeta.endpoint == endpoint))
        meta = res.scalar_one_or_none()
        if meta is None:
            raise ValueError(f"Session {endpoint} not found")
        if not settings.demo_mode and meta.status != "stopped":
            code = (
                "import json, os\n"
                "p = '/root/.colab-hub/watchdog.json'\n"
                "if os.path.exists(p):\n"
                "    open(p, 'w').write(json.dumps({'cancelled': True}))\n"
            )
            try:
                await self.execute_code(db, endpoint, code, timeout=15.0)
            except Exception:
                pass
        meta.watchdog_armed = False
        meta.watchdog_deadline_at = None
        await db.commit()
        return {"armed": False}

    async def send_keep_alive_heartbeat(self, db: AsyncSession, meta: SessionMeta) -> bool:
        if settings.demo_mode:
            return meta.endpoint in demo_store.runtimes
        try:
            url, token = await colab_manager.ensure_fresh_proxy(db, meta)
            kid = self._keep_alive_kernels.get(meta.endpoint) or meta.kernel_id

            def _ping_sync() -> str | None:
                rt = ColabRuntime(url, token, kernel_id=kid)
                try:
                    rt.execute_code("pass", timeout=15.0)
                    return rt.kernel_id
                finally:
                    try:
                        rt.stop(shutdown_kernel=False)
                    except Exception:
                        pass

            new_kid = await asyncio.to_thread(_ping_sync)
            if new_kid:
                self._keep_alive_kernels[meta.endpoint] = new_kid
            return True
        except Exception as exc:
            logger.debug("Keep-alive heartbeat failed for %s: %s", meta.endpoint, exc)
            return False

    async def kill_stale_sshd(self, db: AsyncSession, endpoint: str) -> dict[str, Any]:
        if settings.demo_mode:
            return {"ok": True, "message": "Demo mode: SSH slots cleared."}
        await self.execute_code(
            db,
            endpoint,
            "import os; os.system('pkill -P $(pgrep -o -x sshd) 2>/dev/null || true')",
            timeout=20.0,
        )
        return {"ok": True, "message": "Cleared stale SSH child sessions."}

    # ---- Interactive DriveMount ----
    def get_drivemount(self, mount_id: str) -> dict[str, Any] | None:
        st = self._drive_mounts.get(mount_id)
        if st is None:
            return None
        return {
            "mount_id": st.mount_id,
            "endpoint": st.endpoint,
            "account_email": st.account_email,
            "mount_path": st.mount_path,
            "status": st.status,
            "consent_url": st.consent_url,
            "message": st.message,
        }

    def confirm_drivemount(self, mount_id: str, cancel: bool = False) -> dict[str, Any]:
        st = self._drive_mounts.get(mount_id)
        if st is None:
            raise ValueError("Drive mount task not found")
        if cancel:
            st.cancelled = True
            if st.status not in ("completed", "failed"):
                st.status = "failed"
                st.consent_url = None
                st.message = "用户取消了 Drive 挂载。"
        elif st.status == "waiting_consent":
            st.status = "mounting"
            st.consent_url = None
            st.message = "正在向 Colab 运行时传播 Drive 凭据..."
        st.confirm_event.set()
        return self.get_drivemount(mount_id) or {}

    async def start_drivemount(
        self,
        db: AsyncSession,
        endpoint: str,
        mount_path: str = "/content/drive",
    ) -> dict[str, Any]:
        res = await db.execute(select(SessionMeta).where(SessionMeta.endpoint == endpoint))
        meta = res.scalar_one_or_none()
        if meta is None or meta.status == "stopped":
            raise ValueError(f"Active session {endpoint} not found")
        account = await db.get(GoogleAccount, meta.google_account_id)
        if account is None:
            raise ValueError("Associated Google account not found")

        account_email = account.email
        kernel_id = meta.kernel_id
        session_id = meta.session_id

        mount_id = uuid.uuid4().hex[:12]
        st = DriveMountState(
            mount_id=mount_id,
            endpoint=endpoint,
            account_email=account_email,
            mount_path=mount_path,
            status="starting",
            message="正在初始化 Google Drive 挂载...",
        )
        self._drive_mounts[mount_id] = st

        if settings.demo_mode:
            rt = demo_store.runtimes.get(endpoint)
            if rt:
                rt.drive_mounted = True
                rt.files.setdefault(
                    "content/drive/MyDrive/README.txt",
                    b"Demo Google Drive Mounted!\n",
                )
            st.status = "completed"
            st.message = f"Demo 模式：已挂载到 {mount_path}"
            return self.get_drivemount(mount_id) or {}

        url, proxy_token = await colab_manager.ensure_fresh_proxy(db, meta)
        _, auth_session, _ = await colab_manager.get_account_client(db, account)

        def _mount_worker() -> None:
            if st.cancelled:
                return
            rt = ColabRuntime(url, proxy_token, kernel_id=kernel_id, session_id=session_id)

            def _parse_prop(resp_text: str) -> dict[str, Any]:
                txt = resp_text
                if txt.startswith(")]}'\n"):
                    txt = txt[5:]
                elif txt.startswith(")]}'"):
                    txt = txt[4:].lstrip("\r\n")
                try:
                    return json.loads(txt) if txt.strip() else {}
                except Exception:
                    return {}

            def _send_reply(wsclient: Any, orig_msg: dict[str, Any], msg_id: Any) -> None:
                reply = wsclient.session.msg(
                    "input_reply",
                    {"value": {"type": "colab_reply", "colab_msg_id": msg_id}},
                )
                if "header" in orig_msg:
                    reply["parent_header"] = orig_msg["header"]
                wsclient.stdin_channel.send(reply)

            def _drive_hook(msg: dict[str, Any], wsclient: Any) -> bool:
                content = msg.get("content") or {}
                req_obj = content.get("request") or {}
                if req_obj.get("authType") != "dfs_ephemeral":
                    return False
                msg_id = (msg.get("metadata") or {}).get("colab_msg_id")
                prop_url = f"https://colab.research.google.com/tun/m/credentials-propagation/{endpoint}"
                params = {
                    "authuser": "0",
                    "authtype": "dfs_ephemeral",
                    "version": "2",
                    "dryrun": "true",
                    "propagate": "true",
                    "record": "false",
                }
                try:
                    if st.cancelled:
                        st.status = "failed"
                        st.consent_url = None
                        st.message = "用户取消了 Drive 挂载。"
                        return True
                    r_get = auth_session.get(prop_url, params=params, timeout=30)
                    r_get.raise_for_status()
                    xsrf = _parse_prop(r_get.text).get("token", "")
                    headers = {"x-goog-colab-token": xsrf, "X-Colab-Client-Agent": "colab-cli"}
                    r_dry = auth_session.post(
                        prop_url,
                        params=params,
                        headers=headers,
                        files={"file_id": (None, "empty.ipynb")},
                        timeout=30,
                    )
                    dry_data = _parse_prop(r_dry.text)
                    if not dry_data.get("success"):
                        uri = dry_data.get("unauthorized_redirect_uri")
                        if not uri:
                            detail = dry_data.get("error") or dry_data.get("message") or f"HTTP {r_dry.status_code}"
                            st.status = "failed"
                            st.consent_url = None
                            st.message = f"Drive 凭据预检失败 ({detail})，请检查账号 {account_email} 的授权状态。"
                            return True
                        if st.cancelled:
                            st.status = "failed"
                            st.consent_url = None
                            st.message = "用户取消了 Drive 挂载。"
                            return True
                        st.status = "waiting_consent"
                        st.consent_url = uri
                        st.message = f"请使用 {account_email} 在浏览器中打开授权链接并确认后点击继续。"
                        confirmed = st.confirm_event.wait(timeout=540)
                        if st.cancelled or not confirmed:
                            st.status = "failed"
                            st.consent_url = None
                            st.message = "用户取消了 Drive 挂载。" if st.cancelled else "等待 Drive 授权超时。"
                            return True
                    if st.cancelled:
                        st.status = "failed"
                        st.consent_url = None
                        st.message = "用户取消了 Drive 挂载。"
                        return True
                    st.status = "mounting"
                    st.consent_url = None
                    st.message = "正在向 Colab 运行时传播 Drive 凭据..."
                    params["dryrun"] = "false"
                    r_prop = auth_session.post(
                        prop_url,
                        params=params,
                        headers=headers,
                        files={"file_id": (None, "empty.ipynb")},
                        timeout=30,
                    )
                    if not r_prop.ok:
                        st.status = "failed"
                        st.message = (
                            f"凭据传播失败 (HTTP {r_prop.status_code})，请确认浏览器授权时选择了账号 {account_email}。"
                        )
                except Exception as exc:
                    st.status = "failed"
                    st.consent_url = None
                    st.message = f"Drive 挂载出错: {exc}"
                finally:
                    try:
                        _send_reply(wsclient, msg, msg_id)
                    except Exception:
                        pass
                return True

            def _stdin_hook(_msg: Any) -> str:
                try:
                    if rt._kernel_client is not None:
                        rt._kernel_client._manager.client.input("")
                except Exception:
                    pass
                return ""

            rt.colab_request_hook = _drive_hook
            try:
                outputs = rt.execute_code(
                    f"from google.colab import drive\ndrive.mount({mount_path!r})",
                    allow_stdin=True,
                    stdin_hook=_stdin_hook,
                    timeout=600,
                )
                err_item = next((o for o in (outputs or []) if o.get("output_type") == "error"), None)
                if err_item is not None and st.status != "failed" and not st.cancelled:
                    ename = err_item.get("ename") or "Error"
                    evalue = err_item.get("evalue") or ""
                    st.status = "failed"
                    st.consent_url = None
                    st.message = f"{ename}: {evalue}".strip(": ")
                elif st.status != "failed" and not st.cancelled:
                    st.status = "completed"
                    st.consent_url = None
                    st.message = f"Google Drive 已成功挂载到 {mount_path}"
            except Exception as exc:
                if st.status != "failed" and not st.cancelled:
                    st.status = "failed"
                    st.consent_url = None
                    st.message = str(exc)
            finally:
                try:
                    rt.stop(shutdown_kernel=False)
                except Exception:
                    pass

        threading.Thread(target=_mount_worker, daemon=True, name=f"drivemount-{mount_id}").start()
        return self.get_drivemount(mount_id) or {}


runtime_executor = RuntimeExecutor()
