import React, { useState } from "react";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { Bell, Plus, Send, Trash2 } from "lucide-react";
import { apiFetch, WebhookItem } from "../api/client";
import { Badge, Button, Card, Modal } from "../components/UiKit";

export function WebhooksPage() {
  const qc = useQueryClient();
  const [modalOpen, setModalOpen] = useState(false);
  const [name, setName] = useState("");
  const [provider, setProvider] = useState("feishu");
  const [url, setUrl] = useState("");
  const [secret, setSecret] = useState("");
  const [cooldown, setCooldown] = useState(300);
  const [events, setEvents] = useState<string[]>([
    "job.completed",
    "job.failed",
    "account.low_balance",
    "session.anomaly",
    "session.guard_stop",
    "snipe.succeeded",
    "snipe.failed",
  ]);
  const [deliveriesModal, setDeliveriesModal] = useState<{ wh: WebhookItem; items: any[] } | null>(null);

  const { data } = useQuery<{ supported_events: string[]; items: WebhookItem[] }>({
    queryKey: ["webhooks"],
    queryFn: () => apiFetch("/api/v1/webhooks"),
  });

  const supported = data?.supported_events || [
    "job.completed",
    "job.failed",
    "account.low_balance",
    "session.anomaly",
    "session.guard_stop",
    "session.started",
    "session.stopped",
    "snipe.succeeded",
    "snipe.failed",
  ];

  const toggleEvent = (ev: string) =>
    setEvents((prev) => (prev.includes(ev) ? prev.filter((x) => x !== ev) : [...prev, ev]));

  const create = async (e: React.FormEvent) => {
    e.preventDefault();
    await apiFetch("/api/v1/webhooks", {
      method: "POST",
      body: JSON.stringify({ name, provider, url, secret: secret || null, events, cooldown_sec: cooldown }),
    });
    setModalOpen(false);
    setName("");
    setUrl("");
    setSecret("");
    qc.invalidateQueries({ queryKey: ["webhooks"] });
  };

  const openDeliveries = async (wh: WebhookItem) => {
    const items = await apiFetch<any[]>(`/api/v1/webhooks/${wh.id}/deliveries`);
    setDeliveriesModal({ wh, items });
  };

  return (
    <div className="space-y-5">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div>
          <h1 className="text-xl font-bold">Webhook 通知中心</h1>
          <p className="text-xs text-slate-500 dark:text-slate-400">
            任务完成/失败、余额不足、孤儿会话与自动停机告警推送（支持飞书、钉钉、Slack、Discord、Telegram 与通用 JSON）
          </p>
        </div>
        <Button onClick={() => setModalOpen(true)}>
          <Plus className="h-4 w-4" /> 添加 Webhook
        </Button>
      </div>

      <div className="grid gap-4 md:grid-cols-2">
        {(data?.items || []).map((wh) => (
          <Card key={wh.id} className="space-y-3 text-xs">
            <div className="flex items-start justify-between gap-2">
              <div className="flex items-center gap-2.5">
                <div className="flex h-9 w-9 items-center justify-center rounded-lg bg-indigo-500/15 text-indigo-400">
                  <Bell className="h-4 w-4" />
                </div>
                <div>
                  <div className="text-sm font-bold">{wh.name}</div>
                  <div className="max-w-xs truncate font-mono text-[11px] text-slate-400">{wh.url}</div>
                </div>
              </div>
              <div className="flex gap-1">
                <Badge tone="indigo">{wh.provider}</Badge>
                <Badge tone={wh.is_active ? "emerald" : "slate"}>{wh.is_active ? "启用" : "停用"}</Badge>
              </div>
            </div>

            <div className="flex flex-wrap gap-1">
              {wh.events.map((ev) => (
                <Badge key={ev}>{ev}</Badge>
              ))}
            </div>

            <div className="flex items-center justify-between border-t border-slate-800 pt-2.5">
              <span className="text-slate-400">
                冷却 {wh.cooldown_sec}s {wh.has_secret ? "· 已签名" : ""}
              </span>
              <div className="flex gap-1.5">
                <Button size="sm" variant="secondary" onClick={() => openDeliveries(wh)}>
                  投递记录
                </Button>
                <Button
                  size="sm"
                  onClick={async () => {
                    const res = await apiFetch<any>(`/api/v1/webhooks/${wh.id}/test`, { method: "POST" });
                    alert(res.success ? `测试发送成功 (HTTP ${res.status_code})` : `发送失败: ${res.error_message}`);
                  }}
                >
                  <Send className="h-3.5 w-3.5" /> 测试
                </Button>
                <Button
                  size="sm"
                  variant="ghost"
                  onClick={async () => {
                    if (!window.confirm(`删除 Webhook ${wh.name}？`)) return;
                    await apiFetch(`/api/v1/webhooks/${wh.id}`, { method: "DELETE" });
                    qc.invalidateQueries({ queryKey: ["webhooks"] });
                  }}
                >
                  <Trash2 className="h-3.5 w-3.5 text-rose-500" />
                </Button>
              </div>
            </div>
          </Card>
        ))}
      </div>

      <Modal open={modalOpen} title="新增 Webhook 通知" onClose={() => setModalOpen(false)}>
        <form onSubmit={create} className="space-y-3 text-xs">
          <div className="grid gap-3 sm:grid-cols-2">
            <div>
              <label className="mb-1 block text-slate-400">名称</label>
              <input
                value={name}
                onChange={(e) => setName(e.target.value)}
                required
                placeholder="例如：运维告警群"
                className="w-full rounded border border-slate-700 bg-slate-950 px-2.5 py-1.5 text-white"
              />
            </div>
            <div>
              <label className="mb-1 block text-slate-400">平台格式</label>
              <select
                value={provider}
                onChange={(e) => setProvider(e.target.value)}
                className="w-full rounded border border-slate-700 bg-slate-950 px-2.5 py-1.5 text-white"
              >
                <option value="feishu">飞书机器人</option>
                <option value="dingtalk">钉钉机器人</option>
                <option value="slack">Slack</option>
                <option value="discord">Discord</option>
                <option value="telegram">Telegram Bot</option>
                <option value="generic">通用 JSON (HMAC)</option>
              </select>
            </div>
          </div>
          <div>
            <label className="mb-1 block text-slate-400">Webhook URL</label>
            <input
              value={url}
              onChange={(e) => setUrl(e.target.value)}
              required
              placeholder="https://..."
              className="w-full rounded border border-slate-700 bg-slate-950 px-2.5 py-1.5 text-white"
            />
          </div>
          <div className="grid gap-3 sm:grid-cols-2">
            <div>
              <label className="mb-1 block text-slate-400">签名密钥 / Telegram chat_id（可选）</label>
              <input
                type="password"
                value={secret}
                onChange={(e) => setSecret(e.target.value)}
                className="w-full rounded border border-slate-700 bg-slate-950 px-2.5 py-1.5 text-white"
              />
            </div>
            <div>
              <label className="mb-1 block text-slate-400">同事件冷却秒数</label>
              <input
                type="number"
                min={0}
                value={cooldown}
                onChange={(e) => setCooldown(Number(e.target.value))}
                className="w-full rounded border border-slate-700 bg-slate-950 px-2.5 py-1.5 text-white"
              />
            </div>
          </div>
          <div>
            <label className="mb-1.5 block text-slate-400">订阅事件</label>
            <div className="flex flex-wrap gap-2">
              {supported.map((ev) => (
                <label key={ev} className="flex items-center gap-1.5 rounded bg-slate-950 px-2 py-1">
                  <input type="checkbox" checked={events.includes(ev)} onChange={() => toggleEvent(ev)} />
                  <span>{ev}</span>
                </label>
              ))}
            </div>
          </div>
          <div className="flex justify-end gap-2 pt-2">
            <Button type="button" variant="secondary" onClick={() => setModalOpen(false)}>
              取消
            </Button>
            <Button type="submit">保存</Button>
          </div>
        </form>
      </Modal>

      <Modal
        open={!!deliveriesModal}
        title={`投递历史 · ${deliveriesModal?.wh.name || ""}`}
        onClose={() => setDeliveriesModal(null)}
        maxWidth="max-w-2xl"
      >
        <div className="space-y-2 text-xs">
          {(deliveriesModal?.items || []).map((d) => (
            <div key={d.id} className="rounded border border-slate-800 bg-slate-950 p-2.5">
              <div className="flex items-center justify-between">
                <div className="flex items-center gap-2">
                  <Badge tone={d.success ? "emerald" : "rose"}>{d.success ? `OK ${d.status_code}` : "FAILED"}</Badge>
                  <span className="font-mono">{d.event_type}</span>
                </div>
                <span className="text-slate-500">{new Date(d.created_at).toLocaleString()}</span>
              </div>
              {d.error_message && <div className="mt-1 text-rose-400">{d.error_message}</div>}
              {d.payload_preview && <div className="mt-1 text-slate-400">{d.payload_preview}</div>}
            </div>
          ))}
          {(deliveriesModal?.items || []).length === 0 && (
            <div className="py-6 text-center text-slate-500">暂无投递记录</div>
          )}
        </div>
      </Modal>
    </div>
  );
}
