import React, { useState } from "react";
import { Link } from "react-router-dom";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { AlertTriangle, Cpu, Flame, Plus, Square, Terminal, Wallet } from "lucide-react";
import {
  Area,
  AreaChart,
  CartesianGrid,
  ResponsiveContainer,
  Tooltip,
  XAxis,
  YAxis,
} from "recharts";
import { apiFetch, SessionItem } from "../api/client";
import { Badge, Button, Card, formatDuration, ProgressBar, statusTone } from "../components/UiKit";
import { useUi } from "../i18n";

export function DashboardPage() {
  const { t } = useUi();
  const qc = useQueryClient();
  const [hours, setHours] = useState(24);

  const { data: overview } = useQuery({
    queryKey: ["overview"],
    queryFn: () => apiFetch<any>("/api/v1/analytics/overview"),
    refetchInterval: 15000,
  });

  const { data: usageHist } = useQuery({
    queryKey: ["usage-history", hours],
    queryFn: () => apiFetch<any>(`/api/v1/analytics/usage-history?hours=${hours}`),
    refetchInterval: 30000,
  });

  const { data: sessions = [] } = useQuery<SessionItem[]>({
    queryKey: ["sessions", "active"],
    queryFn: () => apiFetch<SessionItem[]>("/api/v1/sessions"),
    refetchInterval: 15000,
  });

  const stopOne = async (ep: string) => {
    if (!window.confirm(`确认停止并释放运行时 ${ep}？未保存的数据将丢失。`)) return;
    await apiFetch(`/api/v1/sessions/${encodeURIComponent(ep)}/stop`, { method: "POST" });
    qc.invalidateQueries({ queryKey: ["sessions"] });
    qc.invalidateQueries({ queryKey: ["overview"] });
  };

  // Merge first account or aggregate series points for chart
  const chartData = (usageHist?.series?.[0]?.points || []).map((p: any) => ({
    time: new Date(p.t).toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" }),
    balance: p.balance_cu,
    rate: p.rate_cu_per_hour,
  }));

  return (
    <div className="space-y-6">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div>
          <h1 className="text-xl font-bold">{t("dashboard")}</h1>
          <p className="text-xs text-slate-500 dark:text-slate-400">
            多账号算力余额、实时硬件遥测、异常孤儿实例与消费趋势一览
          </p>
        </div>
        <Link to="/sessions?new=1">
          <Button>
            <Plus className="h-4 w-4" /> {t("newSession")}
          </Button>
        </Link>
      </div>

      {/* Orphan / Anomaly Banner */}
      {overview && overview.orphan_sessions_count > 0 && (
        <div className="flex flex-wrap items-center justify-between gap-3 rounded-xl border border-rose-500/40 bg-rose-500/10 px-4 py-3 text-sm text-rose-700 dark:text-rose-200">
          <div className="flex items-center gap-2.5">
            <AlertTriangle className="h-5 w-5 shrink-0 text-rose-500" />
            <span>
              <strong>{overview.orphan_sessions_count}</strong> 个未托管的孤儿/浏览器运行时正在计费！
            </span>
          </div>
          <Link to="/sessions?status=orphan">
            <Button size="sm" variant="danger">
              前往排查并停机
            </Button>
          </Link>
        </div>
      )}

      {/* 4 KPI Cards */}
      <div className="grid gap-4 sm:grid-cols-2 lg:grid-cols-4">
        <Card>
          <div className="flex items-center justify-between text-xs text-slate-500 dark:text-slate-400">
            <span>{t("totalBalance")}</span>
            <Wallet className="h-4 w-4 text-emerald-500" />
          </div>
          <div className="mt-2 text-2xl font-bold">
            {overview ? `${overview.total_balance_cu.toFixed(2)} CU` : "--"}
          </div>
          <div className="mt-1 text-xs text-slate-500 dark:text-slate-400">
            预计可用：
            {overview?.total_runway_hours != null ? `${overview.total_runway_hours.toFixed(1)} 小时` : "无消耗"}
          </div>
        </Card>

        <Card>
          <div className="flex items-center justify-between text-xs text-slate-500 dark:text-slate-400">
            <span>{t("burnRate")}</span>
            <Flame className="h-4 w-4 text-amber-500" />
          </div>
          <div className="mt-2 text-2xl font-bold">
            {overview ? `${overview.total_rate_cu_per_hour.toFixed(2)} CU/h` : "--"}
          </div>
          <div className="mt-1 text-xs text-slate-500 dark:text-slate-400">
            共 {overview?.accounts?.length ?? 0} 个 Google 账号
          </div>
        </Card>

        <Card>
          <div className="flex items-center justify-between text-xs text-slate-500 dark:text-slate-400">
            <span>{t("spendSummary")}</span>
            <span className="text-[11px] font-mono text-indigo-400">CU</span>
          </div>
          <div className="mt-2 text-xl font-bold">
            {overview
              ? `${overview.spend_today_cu.toFixed(2)} / ${overview.spend_7d_cu.toFixed(2)} / ${overview.spend_30d_cu.toFixed(2)}`
              : "--"}
          </div>
          <div className="mt-1 text-xs text-slate-500 dark:text-slate-400">忽略余额充值，仅统计实际支出</div>
        </Card>

        <Card>
          <div className="flex items-center justify-between text-xs text-slate-500 dark:text-slate-400">
            <span>{t("activeSessions")}</span>
            <Cpu className="h-4 w-4 text-indigo-500" />
          </div>
          <div className="mt-2 text-2xl font-bold">{overview?.active_sessions_count ?? sessions.length}</div>
          <div className="mt-1 flex gap-2 text-xs">
            <span className="text-amber-500">闲置 {overview?.idle_sessions_count ?? 0}</span>
            <span className="text-rose-500">孤儿 {overview?.orphan_sessions_count ?? 0}</span>
          </div>
        </Card>
      </div>

      {/* Chart + Accounts Grid */}
      <div className="grid gap-4 lg:grid-cols-3">
        <Card className="lg:col-span-2">
          <div className="mb-3 flex items-center justify-between">
            <h2 className="text-sm font-semibold">算力消耗趋势（余额与速率）</h2>
            <div className="flex gap-1">
              {[1, 24, 168, 720].map((h) => (
                <button
                  key={h}
                  onClick={() => setHours(h)}
                  className={`rounded px-2 py-0.5 text-xs ${
                    hours === h
                      ? "bg-indigo-600 text-white"
                      : "bg-slate-100 text-slate-600 dark:bg-slate-800 dark:text-slate-300"
                  }`}
                >
                  {h === 1 ? "1h" : h === 24 ? "24h" : h === 168 ? "7d" : "30d"}
                </button>
              ))}
            </div>
          </div>
          <div className="h-56 w-full">
            {chartData.length > 0 ? (
              <ResponsiveContainer width="100%" height="100%">
                <AreaChart data={chartData}>
                  <CartesianGrid strokeDasharray="3 3" stroke="#334155" opacity={0.3} />
                  <XAxis dataKey="time" tick={{ fontSize: 11, fill: "#94a3b8" }} />
                  <YAxis tick={{ fontSize: 11, fill: "#94a3b8" }} />
                  <Tooltip
                    contentStyle={{
                      backgroundColor: "#0f172a",
                      border: "1px solid #334155",
                      borderRadius: "8px",
                      fontSize: "12px",
                    }}
                  />
                  <Area type="monotone" dataKey="rate" name="耗速 (CU/h)" stroke="#f59e0b" fill="#f59e0b" fillOpacity={0.18} />
                </AreaChart>
              </ResponsiveContainer>
            ) : (
              <div className="flex h-full items-center justify-center text-xs text-slate-500">
                等待遥测采样数据积累...
              </div>
            )}
          </div>
        </Card>

        <Card>
          <div className="mb-3 flex items-center justify-between">
            <h2 className="text-sm font-semibold">Google 账号余额总览</h2>
            <Link to="/accounts" className="text-xs text-indigo-500 hover:underline">
              管理
            </Link>
          </div>
          <div className="space-y-2.5">
            {(overview?.accounts || []).map((acc: any) => (
              <div
                key={acc.id}
                className="rounded-lg border border-slate-200 p-3 dark:border-slate-800 dark:bg-slate-950/50"
              >
                <div className="flex items-center justify-between gap-2">
                  <span className="truncate text-xs font-semibold">{acc.email}</span>
                  <Badge tone={acc.low_balance_alert ? "rose" : statusTone(acc.status)}>
                    {acc.low_balance_alert ? "余额偏低" : acc.status}
                  </Badge>
                </div>
                <div className="mt-1.5 flex items-center justify-between text-xs text-slate-500 dark:text-slate-400">
                  <span>余额：{acc.balance_cu != null ? `${acc.balance_cu.toFixed(2)} CU` : "--"}</span>
                  <span>
                    {acc.rate_cu_per_hour != null ? `${acc.rate_cu_per_hour.toFixed(2)}/h` : "--"} ·{" "}
                    {acc.assignments_count} 台
                  </span>
                </div>
              </div>
            ))}
            {(overview?.accounts || []).length === 0 && (
              <div className="py-8 text-center text-xs text-slate-500">
                尚未绑定 Google 账号，请前往{" "}
                <Link to="/accounts" className="text-indigo-500 underline">
                  账号管理
                </Link>{" "}
                添加。
              </div>
            )}
          </div>
        </Card>
      </div>

      {/* Active Sessions Quick Cards */}
      <div>
        <div className="mb-3 flex items-center justify-between">
          <h2 className="text-sm font-semibold">活跃会话实时状态</h2>
          <Link to="/sessions" className="text-xs text-indigo-500 hover:underline">
            查看全部 →
          </Link>
        </div>
        <div className="grid gap-4 md:grid-cols-2 xl:grid-cols-3">
          {sessions.map((s) => {
            const m = s.latest_metrics;
            const ramPct = m?.ram_total_gib ? (m.ram_used_gib / m.ram_total_gib) * 100 : 0;
            const vramPct = m?.vram_total_gib ? (m.vram_used_gib / m.vram_total_gib) * 100 : 0;
            return (
              <Card key={s.endpoint} className="flex flex-col justify-between gap-3">
                <div>
                  <div className="flex items-start justify-between gap-2">
                    <div className="min-w-0">
                      <Link
                        to={`/sessions/${encodeURIComponent(s.endpoint)}`}
                        className="block truncate text-sm font-bold text-indigo-500 hover:underline"
                      >
                        {s.alias || s.endpoint}
                      </Link>
                      <div className="truncate text-[11px] text-slate-500 dark:text-slate-400">
                        {s.account_email} · {s.accelerator} ({s.machine_shape})
                      </div>
                    </div>
                    <Badge tone={statusTone(s.status)}>{s.status}</Badge>
                  </div>

                  <div className="mt-2 flex flex-wrap gap-1">
                    <Badge tone="indigo">#{s.group_name}</Badge>
                    {s.tags.map((tag) => (
                      <Badge key={tag} tone="slate">
                        {tag}
                      </Badge>
                    ))}
                    {s.keep_alive_enabled && <Badge tone="sky">💓 保活</Badge>}
                  </div>

                  <div className="mt-3 space-y-2 text-xs">
                    <div>
                      <div className="mb-1 flex justify-between text-slate-500 dark:text-slate-400">
                        <span>RAM</span>
                        <span>
                          {m ? `${m.ram_used_gib}/${m.ram_total_gib} GiB` : "--"}
                        </span>
                      </div>
                      <ProgressBar pct={ramPct} color="bg-sky-500" />
                    </div>
                    {m && m.vram_total_gib > 0 && (
                      <div>
                        <div className="mb-1 flex justify-between text-slate-500 dark:text-slate-400">
                          <span>VRAM / GPU {m.gpu_util_pct != null ? `(${m.gpu_util_pct}%)` : ""}</span>
                          <span>
                            {m.vram_used_gib}/{m.vram_total_gib} GiB
                          </span>
                        </div>
                        <ProgressBar pct={vramPct} color="bg-violet-500" />
                      </div>
                    )}
                  </div>
                </div>

                <div className="flex items-center justify-between border-t border-slate-200 pt-2.5 text-xs dark:border-slate-800">
                  <span className="text-slate-500 dark:text-slate-400">
                    ⏱ {formatDuration(s.uptime_sec)} · ~{s.estimated_rate_cu_h?.toFixed(2) ?? "--"} CU/h
                  </span>
                  <div className="flex gap-1.5">
                    <Link to={`/sessions/${encodeURIComponent(s.endpoint)}?tab=terminal`}>
                      <Button size="sm" variant="secondary">
                        <Terminal className="h-3.5 w-3.5" /> 终端
                      </Button>
                    </Link>
                    <Button size="sm" variant="danger" onClick={() => stopOne(s.endpoint)}>
                      <Square className="h-3 w-3" /> 停机
                    </Button>
                  </div>
                </div>
              </Card>
            );
          })}
        </div>
      </div>
    </div>
  );
}
