"""End-to-end verification tests for production SPA serving and WebSockets (terminal, logs, events)."""

from __future__ import annotations

from pathlib import Path

from fastapi.testclient import TestClient

from app.config import settings
from app.main import create_app
from app.services.demo_backend import demo_store


def test_spa_static_serving_and_websockets_e2e(tmp_path: Path):
    demo_store.reset()
    settings.data_dir = str(tmp_path)
    settings.database_url = f"sqlite+aiosqlite:///{(tmp_path / 'e2e.db').as_posix()}"
    settings.secret_key = "e2e-test-super-secret-key-colab-hub-999999"
    settings.demo_mode = True
    settings.frontend_dist_dir = str((Path(__file__).resolve().parents[2] / "frontend" / "dist").resolve())

    app = create_app()
    with TestClient(app) as tc:
        # 1. Production SPA index & client-side route fallback
        r_index = tc.get("/")
        assert r_index.status_code == 200
        assert "text/html" in r_index.headers.get("content-type", "")
        assert "<div id=\"root\">" in r_index.text

        r_spa = tc.get("/sessions/m-s-demo-a100-01")
        assert r_spa.status_code == 200
        assert "<div id=\"root\">" in r_spa.text

        # 2. Setup initial admin -> cookie stored in TestClient
        r_setup = tc.post(
            "/api/v1/auth/setup",
            json={"username": "admin", "password": "AdminPassword123!"},
        )
        assert r_setup.status_code == 201

        # Trigger telemetry poll so demo accounts & sessions exist
        r_ref = tc.post("/api/v1/accounts/refresh")
        assert r_ref.status_code == 200
        assert r_ref.json()["active_sessions"] == 3

        # 3. Live Events WebSocket ping/pong
        with tc.websocket_connect("/ws/events") as ws:
            ws.send_text("ping")
            assert ws.receive_json() == {"type": "pong"}

        # 4. Live Web Terminal WebSocket (demo interactive shell)
        with tc.websocket_connect("/ws/terminal/m-s-demo-a100-01?cols=100&rows=30&tmux=true") as ws:
            banner = ws.receive_json()
            assert banner["type"] == "output"
            assert "Colab Hub Demo Web Terminal" in banner["data"]

            ws.send_json({"type": "input", "data": "nvidia-smi\r"})
            # Receive echoed characters and command output
            collected = ""
            for _ in range(25):
                pkt = ws.receive_json()
                collected += pkt.get("data", "")
                if "NVIDIA A100" in collected:
                    break
            assert "NVIDIA A100" in collected

        # 5. Live Log Tail WebSocket with tqdm + loss parsing
        with tc.websocket_connect("/ws/logs/m-s-demo-a100-01?path=content/train.log&lines=50&interval=1") as ws:
            msg = ws.receive_json()
            assert msg["type"] == "log"
            assert msg["data"]["progress"]["pct"] == 45.0
            assert "loss" in msg["data"]["latest_metrics"]

        # 6. Verify OpenAPI docs work alongside SPA fallback
        r_openapi = tc.get("/api/openapi.json")
        assert r_openapi.status_code == 200
        assert "/api/v1/sessions" in r_openapi.json()["paths"]

        # 7. Upgraded Web Terminal: binary stream, ping/pong heartbeat, tmux mouse toggle, logs/history, bad JSON tolerance
        with tc.websocket_connect(
            "/ws/terminal/m-s-demo-a100-01?cols=120&rows=32&tmux=true&session=colabhub-2&tmux_mouse=true&binary=true"
        ) as ws:
            banner_bytes = ws.receive_bytes()
            banner_text = banner_bytes.decode("utf-8")
            assert "Colab Hub Demo Web Terminal" in banner_text
            assert "tmux:colabhub-2" in banner_text

            # Heartbeat ping/pong
            ws.send_json({"type": "ping", "ts": 123456})
            assert ws.receive_json() == {"type": "pong", "ts": 123456}

            # Malformed JSON must not break connection
            ws.send_text("not-valid-json{")

            # Live tmux mouse toggle
            ws.send_json({"type": "tmux_mouse", "enabled": False})
            assert ws.receive_json() == {
                "type": "tmux_state",
                "mouse": False,
                "session": "colabhub-2",
            }

            # Run multi-line Chinese + tqdm log command in binary mode
            ws.send_json({"type": "input", "data": "logs 30\r"})
            log_out = ws.receive_bytes().decode("utf-8")
            assert "step  30/30" in log_out
            assert "验证集抖动" in log_out
            assert "█" in log_out

            # Arrow Up recalls previous command from history without echoing raw CSI bytes
            ws.send_json({"type": "input", "data": "\x1b[A"})
            recalled = ws.receive_bytes().decode("utf-8")
            assert "logs 30" in recalled

            # Clear history control message
            ws.send_json({"type": "clear_history"})
            cleared = ws.receive_bytes().decode("utf-8")
            assert "\x1b[3J" in cleared

            # Exit cleanly sends logout + exit event
            ws.send_json({"type": "input", "data": "\x15exit\r"})
            logout_bytes = ws.receive_bytes().decode("utf-8")
            assert "logout" in logout_bytes
            assert ws.receive_json() == {"type": "exit", "code": 0}
