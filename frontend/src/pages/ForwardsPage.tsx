import React, { useEffect, useState } from "react";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { ExternalLink, Network, Plus, Trash2 } from "lucide-react";
import { apiFetch, PortForwardItem, SessionItem } from "../api/client";
import { Badge, Button, Card, statusTone } from "../components/UiKit";

export function ForwardsPage() {
  const qc = useQueryClient();
  const [endpoint, setEndpoint] = useState("");
  const [remotePort, setRemotePort] = useState(7860);
  const [slug, setSlug] = useState("");
  const [label, setLabel] = useState("Gradio / vLLM");
  const [protocol, setProtocol] = useState<"http" | "tcp">("http");
  const [err, setErr] = useState("");

  const { data: sessions = [] } = useQuery<SessionItem[]>({
    queryKey: ["sessions", "active"],
    queryFn: () => apiFetch<SessionItem[]>("/api/v1/sessions"),
  });
  const { data: forwards = [] } = useQuery<PortForwardItem[]>({
    queryKey: ["forwards"],
    queryFn: () => apiFetch<PortForwardItem[]>("/api/v1/forwards"),
  });

  useEffect(() => {
    if (!endpoint && sessions.length > 0) setEndpoint(sessions[0].endpoint);
  }, [sessions, endpoint]);

  const create = async (e: React.FormEvent) => {
    e.preventDefault();
    setErr("");
    try {
      await apiFetch("/api/v1/forwards", {
        method: "POST",
        body: JSON.stringify({
          endpoint,
          remote_port: remotePort,
          slug: slug.trim() || null,
          label,
          protocol,
        }),
      });
      setSlug("");
      qc.invalidateQueries({ queryKey: ["forwards"] });
    } catch (ex: any) {
      setErr(ex.message || "创建失败");
    }
  };

  return (
    <div className="space-y-5">
      <div>
        <h1 className="text-xl font-bold">端口转发与域名路径代理</h1>
        <p className="text-xs text-slate-500 dark:text-slate-400">
          Colab 端口通过复用 SSH 仅监听在 VPS 本机 127.0.0.1；HTTP/WebSocket 服务默认映射为{" "}
          <code className="text-indigo-400">{window.location.origin}/p/路径名/</code>（自动重写子路径静态资源与 API 请求），配置{" "}
          <code className="text-indigo-400">COLAB_HUB_PROXY_BASE_DOMAIN</code> 后同时提供独立子域名根路径访问，统一强制面板 Cookie 或 API Key 鉴权
        </p>
      </div>

      <Card>
        <form onSubmit={create} className="flex flex-wrap items-end gap-3 text-xs">
          <div>
            <label className="mb-1 block text-slate-400">目标会话</label>
            <select
              value={endpoint}
              onChange={(e) => setEndpoint(e.target.value)}
              required
              className="rounded border border-slate-700 bg-slate-950 px-2.5 py-1.5 text-white"
            >
              {sessions.map((s) => (
                <option key={s.endpoint} value={s.endpoint}>
                  {s.alias} ({s.endpoint})
                </option>
              ))}
            </select>
          </div>
          <div>
            <label className="mb-1 block text-slate-400">VM 端口</label>
            <input
              type="number"
              value={remotePort}
              onChange={(e) => setRemotePort(Number(e.target.value))}
              className="w-24 rounded border border-slate-700 bg-slate-950 px-2.5 py-1.5 text-white"
            />
          </div>
          <div>
            <label className="mb-1 block text-slate-400">路径 / 子域名标识（可选，如 astrbot / gradio）</label>
            <input
              value={slug}
              onChange={(e) => setSlug(e.target.value)}
              placeholder="小写字母/数字/-，留空自动生成"
              className="w-48 rounded border border-slate-700 bg-slate-950 px-2.5 py-1.5 font-mono text-white"
            />
          </div>
          <div>
            <label className="mb-1 block text-slate-400">备注</label>
            <input
              value={label}
              onChange={(e) => setLabel(e.target.value)}
              className="w-36 rounded border border-slate-700 bg-slate-950 px-2.5 py-1.5 text-white"
            />
          </div>
          <div>
            <label className="mb-1 block text-slate-400">协议</label>
            <select
              value={protocol}
              onChange={(e) => setProtocol(e.target.value as any)}
              className="rounded border border-slate-700 bg-slate-950 px-2.5 py-1.5 text-white"
            >
              <option value="http">HTTP / WS 域名路径代理</option>
              <option value="tcp">仅 VPS 本地 TCP</option>
            </select>
          </div>
          <Button type="submit" size="sm" disabled={!endpoint}>
            <Plus className="h-3.5 w-3.5" /> 创建转发
          </Button>
        </form>
        {err && <div className="mt-2 rounded bg-rose-500/15 px-3 py-1.5 text-xs text-rose-300">{err}</div>}
      </Card>

      <div className="grid gap-3 md:grid-cols-2">
        {forwards.map((f) => (
          <Card key={f.id} className="flex items-center justify-between gap-3 text-xs">
            <div className="flex items-center gap-3 min-w-0">
              <div className="flex h-9 w-9 shrink-0 items-center justify-center rounded-lg bg-indigo-500/15 text-indigo-400">
                <Network className="h-4 w-4" />
              </div>
              <div className="min-w-0">
                <div className="font-semibold">
                  {f.label} <Badge tone={statusTone(f.status)}>{f.status}</Badge>
                </div>
                <div className="truncate font-mono text-[11px] text-slate-400">
                  {f.endpoint} · {f.local_host}:{f.local_port} → :{f.remote_port}
                </div>
                {f.subdomain_url && (
                  <div className="mt-0.5 truncate font-mono text-[11px] text-emerald-400" title={f.subdomain_url}>
                    {f.subdomain_url}
                  </div>
                )}
                {f.proxy_url && (
                  <div className="mt-0.5 truncate font-mono text-[11px] text-indigo-400">
                    {window.location.origin}{f.proxy_url}
                  </div>
                )}
              </div>
            </div>
            <div className="flex shrink-0 gap-1.5">
              {f.subdomain_url && (
                <a href={f.subdomain_url} target="_blank" rel="noreferrer">
                  <Button size="sm">
                    <ExternalLink className="h-3.5 w-3.5" /> 子域名访问
                  </Button>
                </a>
              )}
              {f.proxy_url && (
                <a href={f.proxy_url} target="_blank" rel="noreferrer">
                  <Button size="sm" variant={f.subdomain_url ? "secondary" : "primary"}>
                    <ExternalLink className="h-3.5 w-3.5" /> {f.subdomain_url ? "子路径" : "访问"}
                  </Button>
                </a>
              )}
              <Button
                size="sm"
                variant="ghost"
                onClick={async () => {
                  await apiFetch(`/api/v1/forwards/${f.id}`, { method: "DELETE" });
                  qc.invalidateQueries({ queryKey: ["forwards"] });
                }}
              >
                <Trash2 className="h-3.5 w-3.5 text-rose-500" />
              </Button>
            </div>
          </Card>
        ))}
        {forwards.length === 0 && (
          <Card className="col-span-full py-8 text-center text-xs text-slate-500">暂无端口转发规则</Card>
        )}
      </div>
    </div>
  );
}
