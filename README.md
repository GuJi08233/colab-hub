# Colab Hub

面向 **无头 Linux VPS + 域名反代公网访问** 的一体化 Google Colab 可视化控制面板与 MCP Server。

## 核心功能

- **多用户认证与 RBAC**：首次访问自动进入初始化向导创建管理员，后续支持管理员新建/禁用/删除普通用户；HttpOnly + Secure + SameSite Cookie JWT 会话，内置反代 `X-Forwarded-Proto` / `X-Forwarded-For` 与 CSRF 防护；支持个人 API Key (`ch_...`) 鉴权。
- **多 Google 账号池（真正并发，无桌面 Keyring 依赖）**：在浏览器内通过两步式无头 OAuth 绑定多个 Google 账号，凭据使用 Fernet 加密存入 SQLite；支持总余额、消耗速率、预计剩余时长及今日/7天/30天实际开销统计（忽略充值）。
- **会话生命周期与分组标签**：按需申请 CPU / T4 / L4 / G4 / A100 / H100 / TPU，支持最低显存筛选重试、会话分组/标签过滤、批量停机、一键打开 Colab 网页端与孤儿/浏览器未托管会话检测。
- **单通道复用 AsyncSSH**：每个 Colab VM 仅建立 1 条 `/colab/ssh` 连接（规避 HTTP 429 限制），在其上复用：
  - **网页终端（`xterm.js`）**：自动接入 `tmux` 断线不丢任务，支持窗口自适应缩放；
  - **端口转发 + 鉴权域名路径 / 独立子域名代理（HTTP / SSE / WebSocket）**：Colab 端口仅通过复用 SSH 监听在 VPS 本机 `127.0.0.1`，不对外裸露；HTTP/WS 服务默认映射为 `https://<你的域名>/p/<自定义路径或ID>/`（内置 HTML/CSS/静态导入路径重写与运行时 `fetch`/`XHR`/`EventSource`/`WebSocket` 代理 shim，兼容 AstrBot 等根路径 Vite/Vue/React 面板），配置 `COLAB_HUB_PROXY_BASE_DOMAIN` 后还可自动映射为 `https://<slug>.<域名>/` 独立子域名根路径；强制复用面板登录 Cookie JWT（支持跨子域自动共享，不冲突上游自带 `Authorization: Bearer` 令牌）或 `Authorization: Bearer ch_...` API Key 鉴权，直接支持 AstrBot / Gradio / Streamlit / ComfyUI / TensorBoard / vLLM / llama.cpp 流式接口；
  - **远程文件与进程管理**：SFTP 优先（降级 Contents API）的文件预览/上传/下载/新建/删除，以及 GPU (`nvidia-smi`) 与系统进程扫描/强杀。
- **在线执行、实时日志与 Drive 挂载**：基于 `ColabRuntime` 流式执行 Python/Shell（支持内联图表输出）；WebSocket 实时 `tail` 日志并自动解析 `tqdm` 进度条与 `loss`/`val_loss`/`lr` 曲线；内置网页交互式 `drivemount` 授权向导。
- **双层成本护栏与保活**：VM 端独立 `watchdog.py`（VPS 离线时也能自毁停机）+ 服务端闲置自动停、最长运行时长、消费上限、账号余额止损与可选 Keep-Alive 心跳。
- **GitHub / Google Drive 即时模板复用（不建独立模板库）**：实时浏览 GitHub 仓库/直链或已挂载 Google Drive 目录中的 `.ipynb` / `.py` / `.sh` / `requirements.txt`，预览单元格并自动提取 `# @param` 参数，一键复用到新会话或现有会话并下载执行产物。
- **Webhook 通知与操作审计**：支持飞书、钉钉、Slack、Discord、Telegram 与通用 HMAC JSON 通知（含冷却去重与投递记录）；全量记录 Web / API / MCP / 护栏操作审计日志并支持 CSV/JSON 导出。
- **MCP Server + REST API**：内置 Streamable HTTP `/mcp/` 端点（Bearer API Key 鉴权）与本地 `stdio` 入口，以及 OpenAPI 文档 `/api/docs`。

---

## 本地快速体验（演示模式，不消耗算力）

```bash
# 1. 构建前端
cd frontend
npm install && npm run build

# 2. 启动后端（单端口同时托管前端 SPA + API + WS + MCP）
cd ../backend
uv sync --dev
COLAB_HUB_DEMO_MODE=true uv run colab-hub --host 127.0.0.1 --port 8000
```

浏览器打开 `http://127.0.0.1:8000`，创建首个管理员账号即可体验完整功能。

---

## VPS 生产部署

### 方式一：Docker Compose（推荐，免源码编译）

仓库提供 **简化版** 与 **完整版** 两套编排文件按需选择：

- **简化版（零 `.env` 开箱即用，适合 VPS 已有 Nginx / 宝塔 / 1Panel）**：
  ```bash
  mkdir -p ~/colab-hub/data && cd ~/colab-hub
  curl -fsSLO https://raw.githubusercontent.com/GuJi08233/colab-hub/main/deploy/docker-compose.yml
  docker compose pull && docker compose up -d
  ```
  然后将宿主机反代指向 `http://127.0.0.1:8000` 并开启 WebSocket（参考 [deploy/nginx.conf](deploy/nginx.conf)）。

- **完整版（全参数中文注释 + 日志轮转 + 可选内置 Caddy 一键自动 HTTPS）**：
  ```bash
  mkdir -p ~/colab-hub/data && cd ~/colab-hub
  curl -fsSLO https://raw.githubusercontent.com/GuJi08233/colab-hub/main/deploy/docker-compose.full.yml
  curl -fsSLO https://raw.githubusercontent.com/GuJi08233/colab-hub/main/deploy/Caddyfile
  curl -fsSLO https://raw.githubusercontent.com/GuJi08233/colab-hub/main/.env.example
  cp .env.example .env
  # 按需修改 .env 中的 COLAB_HUB_DOMAIN 等参数
  docker compose -f docker-compose.full.yml --profile caddy pull
  docker compose -f docker-compose.full.yml --profile caddy up -d
  ```

如需从本地源码构建镜像，可叠加 [deploy/docker-compose.build.yml](deploy/docker-compose.build.yml)：
```bash
docker compose -f deploy/docker-compose.yml -f deploy/docker-compose.build.yml up -d --build
```

### 方式二：原生 Linux `systemd`

1. 在 VPS 上完成 `frontend` 构建（`npm run build`）和 `backend` 安装（`uv sync --no-dev`）。
2. 将 [deploy/colab-hub.service](deploy/colab-hub.service) 复制到 `/etc/systemd/system/colab-hub.service` 并按实际路径调整后启用：
   ```bash
   sudo systemctl daemon-reload
   sudo systemctl enable --now colab-hub
   ```
3. 配置 Caddy 或 Nginx 反向代理即可通过域名公网安全访问。

---

## 远程 MCP Agent 接入

在面板「系统与用户 → 个人安全与 MCP Key」中生成带 `mcp` 权限的 API Key，在 Antigravity / Claude Code / Cursor 中配置：

```json
{
  "mcpServers": {
    "colab-hub": {
      "type": "streamable-http",
      "url": "https://colab.example.com/mcp/",
      "headers": {
        "Authorization": "Bearer ch_YOUR_API_KEY"
      }
    }
  }
}
```
