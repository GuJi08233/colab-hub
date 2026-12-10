import React, { useState } from "react";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { Cloud, ExternalLink, Plus, RefreshCw, Trash2 } from "lucide-react";
import { apiFetch, GoogleAccount } from "../api/client";
import { Badge, Button, Card, Modal, statusTone } from "../components/UiKit";

export function AccountsPage() {
  const qc = useQueryClient();
  const [oauthModal, setOauthModal] = useState(false);
  const [flowId, setFlowId] = useState("");
  const [authUrl, setAuthUrl] = useState("");
  const [instructions, setInstructions] = useState("");
  const [code, setCode] = useState("");
  const [label, setLabel] = useState("");
  const [err, setErr] = useState("");
  const [submitting, setSubmitting] = useState(false);

  const [editAcc, setEditAcc] = useState<GoogleAccount | null>(null);
  const [editLabel, setEditLabel] = useState("");
  const [editLow, setEditLow] = useState("");
  const [editFloor, setEditFloor] = useState("");

  const { data: accounts = [] } = useQuery<GoogleAccount[]>({
    queryKey: ["accounts"],
    queryFn: () => apiFetch<GoogleAccount[]>("/api/v1/accounts"),
  });

  const startAdd = async () => {
    setErr("");
    setCode("");
    setLabel("");
    const res = await apiFetch<{ flow_id: string; auth_url: string; instructions: string }>(
      "/api/v1/accounts/oauth/start",
      { method: "POST" }
    );
    setFlowId(res.flow_id);
    setAuthUrl(res.auth_url);
    setInstructions(res.instructions);
    setOauthModal(true);
  };

  const finishAdd = async (e: React.FormEvent) => {
    e.preventDefault();
    setErr("");
    setSubmitting(true);
    try {
      await apiFetch("/api/v1/accounts/oauth/exchange", {
        method: "POST",
        body: JSON.stringify({ flow_id: flowId, code, label }),
      });
      setOauthModal(false);
      qc.invalidateQueries({ queryKey: ["accounts"] });
      qc.invalidateQueries({ queryKey: ["overview"] });
    } catch (ex: any) {
      setErr(ex.message || "授权失败");
    } finally {
      setSubmitting(false);
    }
  };

  const saveEdit = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!editAcc) return;
    await apiFetch(`/api/v1/accounts/${editAcc.id}`, {
      method: "PATCH",
      body: JSON.stringify({
        label: editLabel,
        low_balance_threshold_cu: editLow ? Number(editLow) : 0,
        balance_floor_cu: editFloor ? Number(editFloor) : 0,
      }),
    });
    setEditAcc(null);
    qc.invalidateQueries({ queryKey: ["accounts"] });
  };

  const removeAcc = async (acc: GoogleAccount) => {
    if (!window.confirm(`确认从面板移除账号 ${acc.email}？（不会吊销 Google 端授权，正在运行的 Colab 机不会自动停机）`))
      return;
    await apiFetch(`/api/v1/accounts/${acc.id}`, { method: "DELETE" });
    qc.invalidateQueries({ queryKey: ["accounts"] });
  };

  return (
    <div className="space-y-5">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div>
          <h1 className="text-xl font-bold">Google 账号池管理</h1>
          <p className="text-xs text-slate-500 dark:text-slate-400">
            多账号并发独立会话与 OAuth 加密托管，无头 VPS 浏览器两步授权
          </p>
        </div>
        <div className="flex gap-2">
          <Button
            variant="secondary"
            onClick={async () => {
              await apiFetch("/api/v1/accounts/refresh", { method: "POST" });
              qc.invalidateQueries({ queryKey: ["accounts"] });
            }}
          >
            <RefreshCw className="h-4 w-4" /> 立即同步余额
          </Button>
          <Button onClick={startAdd}>
            <Plus className="h-4 w-4" /> 绑定 Google 账号
          </Button>
        </div>
      </div>

      <div className="grid gap-4 md:grid-cols-2">
        {accounts.map((acc) => (
          <Card key={acc.id} className="space-y-3">
            <div className="flex items-start justify-between gap-2">
              <div className="flex items-center gap-2.5">
                <div className="flex h-10 w-10 items-center justify-center rounded-xl bg-indigo-500/15 text-indigo-400">
                  <Cloud className="h-5 w-5" />
                </div>
                <div>
                  <div className="text-sm font-bold">{acc.label || acc.email}</div>
                  <div className="text-xs text-slate-500 dark:text-slate-400">{acc.email}</div>
                </div>
              </div>
              <Badge tone={statusTone(acc.status)}>{acc.status}</Badge>
            </div>

            <div className="grid grid-cols-3 gap-2 rounded-lg bg-slate-100 p-3 text-xs dark:bg-slate-950/60">
              <div>
                <div className="text-slate-500">余额</div>
                <div className="mt-0.5 text-sm font-bold">
                  {acc.balance_cu != null ? `${acc.balance_cu.toFixed(2)} CU` : "--"}
                </div>
              </div>
              <div>
                <div className="text-slate-500">消耗速率</div>
                <div className="mt-0.5 text-sm font-bold">
                  {acc.rate_cu_per_hour != null ? `${acc.rate_cu_per_hour.toFixed(2)}/h` : "--"}
                </div>
              </div>
              <div>
                <div className="text-slate-500">活跃实例</div>
                <div className="mt-0.5 text-sm font-bold">{acc.assignments_count} 台</div>
              </div>
            </div>

            <div className="flex flex-wrap items-center justify-between gap-2 text-xs text-slate-500 dark:text-slate-400">
              <span>
                低余额告警: {acc.low_balance_threshold_cu ?? 0} CU · 强制止损下限: {acc.balance_floor_cu ?? 0} CU
              </span>
              <div className="flex gap-1.5">
                <Button
                  size="sm"
                  variant="secondary"
                  onClick={() => {
                    setEditAcc(acc);
                    setEditLabel(acc.label);
                    setEditLow(String(acc.low_balance_threshold_cu ?? 20));
                    setEditFloor(String(acc.balance_floor_cu ?? 5));
                  }}
                >
                  设置阈值
                </Button>
                <Button size="sm" variant="ghost" onClick={() => removeAcc(acc)}>
                  <Trash2 className="h-3.5 w-3.5 text-rose-500" />
                </Button>
              </div>
            </div>
            {acc.last_error && (
              <div className="rounded bg-rose-500/10 p-2 text-xs text-rose-400">{acc.last_error}</div>
            )}
          </Card>
        ))}
      </div>

      {/* OAuth Add Modal */}
      <Modal open={oauthModal} title="无头两步授权添加 Google 账号" onClose={() => setOauthModal(false)}>
        <form onSubmit={finishAdd} className="space-y-4 text-xs">
          <div className="rounded-lg border border-indigo-500/30 bg-indigo-500/10 p-3 text-indigo-200">
            {instructions}
          </div>
          <div>
            <div className="mb-1.5 font-medium text-slate-300">第 1 步：在浏览器中打开 Google 授权链接</div>
            <a
              href={authUrl}
              target="_blank"
              rel="noreferrer"
              className="inline-flex items-center gap-1.5 rounded-lg bg-indigo-600 px-3 py-2 font-medium text-white hover:bg-indigo-500"
            >
              <ExternalLink className="h-3.5 w-3.5" /> 打开 Google OAuth 授权页
            </a>
          </div>
          <div>
            <label className="mb-1 block font-medium text-slate-300">第 2 步：粘贴 Google 返回的授权码</label>
            <input
              value={code}
              onChange={(e) => setCode(e.target.value)}
              required
              placeholder="粘贴 4/0A... 授权码（Demo 模式直接输入任意邮箱）"
              className="w-full rounded-lg border border-slate-700 bg-slate-950 px-3 py-2 text-sm text-white"
            />
          </div>
          <div>
            <label className="mb-1 block font-medium text-slate-300">备注名称（可选）</label>
            <input
              value={label}
              onChange={(e) => setLabel(e.target.value)}
              placeholder="例如：主账号 Pro+"
              className="w-full rounded-lg border border-slate-700 bg-slate-950 px-3 py-2 text-sm text-white"
            />
          </div>
          {err && <div className="rounded bg-rose-500/15 p-2 text-rose-300">{err}</div>}
          <div className="flex justify-end gap-2">
            <Button type="button" variant="secondary" onClick={() => setOauthModal(false)}>
              取消
            </Button>
            <Button type="submit" disabled={submitting}>
              {submitting ? "验证中..." : "完成绑定"}
            </Button>
          </div>
        </form>
      </Modal>

      {/* Threshold Edit Modal */}
      <Modal open={!!editAcc} title={`配置账号阈值 · ${editAcc?.email}`} onClose={() => setEditAcc(null)}>
        <form onSubmit={saveEdit} className="space-y-3 text-xs">
          <div>
            <label className="mb-1 block text-slate-400">备注名</label>
            <input
              value={editLabel}
              onChange={(e) => setEditLabel(e.target.value)}
              className="w-full rounded-lg border border-slate-700 bg-slate-950 px-3 py-2 text-sm text-white"
            />
          </div>
          <div>
            <label className="mb-1 block text-slate-400">低余额 Webhook 告警阈值（CU）</label>
            <input
              type="number"
              step="0.5"
              value={editLow}
              onChange={(e) => setEditLow(e.target.value)}
              className="w-full rounded-lg border border-slate-700 bg-slate-950 px-3 py-2 text-sm text-white"
            />
          </div>
          <div>
            <label className="mb-1 block text-slate-400">余额止损自动停机下限（CU，0=禁用）</label>
            <input
              type="number"
              step="0.5"
              value={editFloor}
              onChange={(e) => setEditFloor(e.target.value)}
              className="w-full rounded-lg border border-slate-700 bg-slate-950 px-3 py-2 text-sm text-white"
            />
          </div>
          <div className="flex justify-end gap-2 pt-2">
            <Button type="button" variant="secondary" onClick={() => setEditAcc(null)}>
              取消
            </Button>
            <Button type="submit">保存</Button>
          </div>
        </form>
      </Modal>
    </div>
  );
}
