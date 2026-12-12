import React, { useEffect, useState } from "react";
import { Link, useSearchParams } from "react-router-dom";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import {
  AlertTriangle,
  Clock,
  ExternalLink,
  Plus,
  RefreshCw,
  RotateCw,
  Square,
  Terminal,
  Trash2,
  XCircle,
  Zap,
} from "lucide-react";
import { apiFetch, GoogleAccount, SessionItem, SnipeTaskItem } from "../api/client";
import { Badge, Button, Card, formatDuration, Modal, statusTone } from "../components/UiKit";

const ACCEL_OPTIONS: { value: string; label: string }[] = [
  { value: "T4", label: "GPU · T4" },
  { value: "L4", label: "GPU · L4" },
  { value: "G4", label: "GPU · G4" },
  { value: "A100", label: "GPU · A100" },
  { value: "H100", label: "GPU · H100" },
  { value: "V5E1", label: "TPU · v5e-1" },
  { value: "V6E1", label: "TPU · v6e-1" },
  { value: "NONE", label: "CPU" },
];

function formatCountdown(iso?: string | null): string {
  if (!iso) return "--";
  const diffSec = Math.round((new Date(iso).getTime() - Date.now()) / 1000);
  if (diffSec <= 0) return "即将尝试";
  return `${formatDuration(diffSec)}后`;
}

export function SessionsPage() {
  const qc = useQueryClient();
  const [searchParams, setSearchParams] = useSearchParams();
  const [groupFilter, setGroupFilter] = useState("");
  const [tagFilter, setTagFilter] = useState("");
  const [statusFilter, setStatusFilter] = useState(searchParams.get("status") || "");
  const [includeStopped, setIncludeStopped] = useState(false);
  const [selected, setSelected] = useState<string[]>([]);
  const [modalOpen, setModalOpen] = useState(searchParams.get("new") === "1" || searchParams.get("snipe") === "1");
  const [createMode, setCreateMode] = useState<"immediate" | "snipe">(
    searchParams.get("snipe") === "1" ? "snipe" : "immediate"
  );
  const [showFinishedSnipes, setShowFinishedSnipes] = useState(true);

  // Create form
  const [accId, setAccId] = useState("");
  const [snipeAccIds, setSnipeAccIds] = useState<string[]>([]);
  const [alias, setAlias] = useState("");
  const [accelerator, setAccelerator] = useState("T4");
  const [snipeAccels, setSnipeAccels] = useState<string[]>(["T4"]);
  const [highMem, setHighMem] = useState(false);
  const [minVram, setMinVram] = useState(0);
  const [groupName, setGroupName] = useState("default");
  const [tagsText, setTagsText] = useState("");
  const [keepAlive, setKeepAlive] = useState(false);
  const [idleMin, setIdleMin] = useState(30);
  const [maxRtMin, setMaxRtMin] = useState(180);
  const [spendCap, setSpendCap] = useState("");
  const [snipeIntervalSec, setSnipeIntervalSec] = useState(45);
  const [snipeMaxAttempts, setSnipeMaxAttempts] = useState(60);
  const [snipeMaxWaitMin, setSnipeMaxWaitMin] = useState(120);
  const [creating, setCreating] = useState(false);
  const [createErr, setCreateErr] = useState("");

  const { data: accounts = [] } = useQuery<GoogleAccount[]>({
    queryKey: ["accounts"],
    queryFn: () => apiFetch<GoogleAccount[]>("/api/v1/accounts"),
  });

  useEffect(() => {
    if (!accId && accounts.length > 0) setAccId(accounts[0].id);
    if (snipeAccIds.length === 0 && accounts.length > 0) setSnipeAccIds([accounts[0].id]);
  }, [accounts, accId, snipeAccIds.length]);

  const { data: snipeTasks = [], refetch: refetchSnipes } = useQuery<SnipeTaskItem[]>({
    queryKey: ["snipe-tasks", showFinishedSnipes],
    queryFn: () =>
      apiFetch<SnipeTaskItem[]>(
        `/api/v1/snipe-tasks?include_finished=${showFinishedSnipes ? "true" : "false"}&limit=30`
      ),
    refetchInterval: (query) => {
      const list = (query.state.data as SnipeTaskItem[] | undefined) || [];
      return list.some((t) => t.status === "queued" || t.status === "running") ? 4000 : 15000;
    },
  });

  const activeSnipeCount = snipeTasks.filter((t) => t.status === "queued" || t.status === "running").length;

  const toggleSnipeAccel = (val: string) => {
    setSnipeAccels((prev) => {
      if (prev.includes(val)) {
        return prev.length > 1 ? prev.filter((x) => x !== val) : prev;
      }
      return [...prev, val];
    });
  };

  const openModalWithMode = (mode: "immediate" | "snipe") => {
    setCreateMode(mode);
    setCreateErr("");
    setModalOpen(true);
  };

  const { data: taxonomy } = useQuery({
    queryKey: ["taxonomy"],
    queryFn: () => apiFetch<{ groups: { name: string; count: number }[]; tags: { name: string; count: number }[] }>("/api/v1/sessions/taxonomy"),
  });

  const qs = new URLSearchParams();
  if (groupFilter) qs.set("group", groupFilter);
  if (tagFilter) qs.set("tag", tagFilter);
  if (statusFilter) qs.set("status", statusFilter);
  if (includeStopped) qs.set("include_stopped", "true");

  const { data: sessions = [], isLoading } = useQuery<SessionItem[]>({
    queryKey: ["sessions", groupFilter, tagFilter, statusFilter, includeStopped],
    queryFn: () => apiFetch<SessionItem[]>(`/api/v1/sessions?${qs.toString()}`),
    refetchInterval: 15000,
  });

  const handleCreate = async (e: React.FormEvent) => {
    e.preventDefault();
    setCreateErr("");
    setCreating(true);
    const parsedTags = tagsText
      .split(",")
      .map((t) => t.trim())
      .filter(Boolean);
    try {
      if (createMode === "snipe") {
        if (snipeAccIds.length === 0) {
          setCreateErr("请至少选择一个候选 Google 账号");
          return;
        }
        if (snipeAccels.length === 0) {
          setCreateErr("请至少选择一个候选硬件加速器");
          return;
        }
        await apiFetch("/api/v1/snipe-tasks", {
          method: "POST",
          body: JSON.stringify({
            name: alias.trim() || `抢卡 ${snipeAccels.join("/")}`,
            account_ids: snipeAccIds,
            accelerators: snipeAccels,
            alias,
            high_mem: highMem,
            min_vram_gb: Number(minVram) || 0,
            group_name: groupName || "default",
            tags: parsedTags,
            keep_alive_enabled: keepAlive,
            auto_stop_idle_min: keepAlive ? 0 : Number(idleMin) || 0,
            max_runtime_min: Number(maxRtMin) || 0,
            spend_cap_cu: spendCap ? Number(spendCap) : null,
            interval_sec: Number(snipeIntervalSec) || 45,
            max_attempts: Number(snipeMaxAttempts) || 60,
            max_wait_min: Number(snipeMaxWaitMin) || 120,
          }),
        });
        setModalOpen(false);
        setSearchParams({});
        setAlias("");
        qc.invalidateQueries({ queryKey: ["snipe-tasks"] });
        qc.invalidateQueries({ queryKey: ["sessions"] });
      } else {
        await apiFetch("/api/v1/sessions", {
          method: "POST",
          body: JSON.stringify({
            google_account_id: accId,
            alias,
            accelerator,
            high_mem: highMem,
            min_vram_gb: Number(minVram) || 0,
            group_name: groupName || "default",
            tags: parsedTags,
            keep_alive_enabled: keepAlive,
            auto_stop_idle_min: keepAlive ? 0 : Number(idleMin) || 0,
            max_runtime_min: Number(maxRtMin) || 0,
            spend_cap_cu: spendCap ? Number(spendCap) : null,
          }),
        });
        setModalOpen(false);
        setSearchParams({});
        setAlias("");
        qc.invalidateQueries({ queryKey: ["sessions"] });
        qc.invalidateQueries({ queryKey: ["taxonomy"] });
        qc.invalidateQueries({ queryKey: ["overview"] });
      }
    } catch (err: any) {
      setCreateErr(err.message || "创建失败");
    } finally {
      setCreating(false);
    }
  };

  const cancelSnipe = async (taskId: string) => {
    await apiFetch(`/api/v1/snipe-tasks/${encodeURIComponent(taskId)}/cancel`, { method: "POST" });
    qc.invalidateQueries({ queryKey: ["snipe-tasks"] });
  };

  const deleteSnipe = async (taskId: string) => {
    await apiFetch(`/api/v1/snipe-tasks/${encodeURIComponent(taskId)}`, { method: "DELETE" });
    qc.invalidateQueries({ queryKey: ["snipe-tasks"] });
  };

  const stopOne = async (ep: string) => {
    if (!window.confirm(`确认停止并释放会话 ${ep}？`)) return;
    await apiFetch(`/api/v1/sessions/${encodeURIComponent(ep)}/stop`, { method: "POST" });
    qc.invalidateQueries({ queryKey: ["sessions"] });
  };

  const bulkStop = async () => {
    if (selected.length === 0) return;
    if (!window.confirm(`确认批量停止选中的 ${selected.length} 个会话？`)) return;
    await apiFetch("/api/v1/sessions/bulk-stop", {
      method: "POST",
      body: JSON.stringify({ endpoints: selected }),
    });
    setSelected([]);
    qc.invalidateQueries({ queryKey: ["sessions"] });
  };

  const restartOne = async (ep: string) => {
    await apiFetch(`/api/v1/sessions/${encodeURIComponent(ep)}/restart-kernel`, { method: "POST" });
    alert("内核已重启");
  };

  return (
    <div className="space-y-5">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div>
          <h1 className="text-xl font-bold">会话中心</h1>
          <p className="text-xs text-slate-500 dark:text-slate-400">
            按分组/标签/账号筛选，支持多卡申请、最低显存重试、护栏控制与批量停机
          </p>
        </div>
        <div className="flex flex-wrap gap-2">
          {selected.length > 0 && (
            <Button variant="danger" onClick={bulkStop}>
              <Square className="h-3.5 w-3.5" /> 批量停机 ({selected.length})
            </Button>
          )}
          <Button variant="secondary" onClick={() => openModalWithMode("snipe")}>
            <Zap className="h-4 w-4 text-amber-400" />
            后台自动抢卡{activeSnipeCount > 0 ? ` (${activeSnipeCount})` : ""}
          </Button>
          <Button onClick={() => openModalWithMode("immediate")}>
            <Plus className="h-4 w-4" /> 新建会话
          </Button>
        </div>
      </div>

      {/* Auto-Snipe Queue Panel */}
      {snipeTasks.length > 0 && (
        <Card className="space-y-3 border-indigo-500/30">
          <div className="flex flex-wrap items-center justify-between gap-2">
            <div className="flex items-center gap-2">
              <Zap className="h-4 w-4 text-amber-400" />
              <h2 className="text-sm font-semibold">自动抢卡队列</h2>
              {activeSnipeCount > 0 && <Badge tone="amber">{activeSnipeCount} 进行中</Badge>}
            </div>
            <div className="flex items-center gap-2 text-xs">
              <label className="flex items-center gap-1.5 text-slate-400">
                <input
                  type="checkbox"
                  checked={showFinishedSnipes}
                  onChange={(e) => setShowFinishedSnipes(e.target.checked)}
                />
                显示已完成/取消
              </label>
              <Button size="sm" variant="ghost" onClick={() => refetchSnipes()}>
                <RefreshCw className="h-3.5 w-3.5" />
              </Button>
            </div>
          </div>

          <div className="space-y-2 text-xs">
            {snipeTasks.map((t) => {
              const isActive = t.status === "queued" || t.status === "running";
              const skippedCount = t.skipped_account_ids.length;
              return (
                <div
                  key={t.id}
                  className="flex flex-wrap items-center justify-between gap-3 rounded-lg border border-slate-200 bg-slate-50/70 p-3 dark:border-slate-800 dark:bg-slate-950/70"
                >
                  <div className="min-w-0 flex-1 space-y-1">
                    <div className="flex flex-wrap items-center gap-1.5">
                      <span className="font-semibold">{t.name}</span>
                      <Badge tone={statusTone(t.status)}>{t.status}</Badge>
                      <Badge tone="indigo">{t.accelerators.join(" → ")}</Badge>
                      {t.high_mem && <Badge tone="sky">High-RAM</Badge>}
                      {t.min_vram_gb > 0 && <Badge tone="sky">≥{t.min_vram_gb}GB</Badge>}
                      {t.auto_job_config && <Badge tone="emerald">抢到自动跑模板</Badge>}
                    </div>
                    <div className="flex flex-wrap items-center gap-x-3 gap-y-1 text-[11px] text-slate-500 dark:text-slate-400">
                      <span>账号: {t.account_emails.join(", ")}</span>
                      <span>
                        已尝试 {t.attempts_made} / {t.max_attempts} 次（间隔 {t.interval_sec}s）
                      </span>
                      {isActive && t.next_attempt_at && (
                        <span className="inline-flex items-center gap-1 text-amber-400">
                          <Clock className="h-3 w-3" /> 下次尝试: {formatCountdown(t.next_attempt_at)}
                        </span>
                      )}
                      {skippedCount > 0 && (
                        <span
                          className="inline-flex items-center gap-1 text-rose-400"
                          title={Object.values(t.skipped_reasons || {}).join("\n")}
                        >
                          <AlertTriangle className="h-3 w-3" /> 已熔断跳过 {skippedCount} 个账号
                        </span>
                      )}
                    </div>
                    {t.last_error && t.status !== "succeeded" && (
                      <div className="truncate text-[11px] text-rose-400/90" title={t.last_error}>
                        最近反馈: {t.last_error}
                      </div>
                    )}
                    {t.status === "succeeded" && t.acquired_endpoint && (
                      <div className="text-[11px] text-emerald-400">
                        已抢到 {t.acquired_accelerator} ({t.acquired_account_email}) · 端点{" "}
                        <span className="font-mono">{t.acquired_endpoint}</span>
                        {t.triggered_job_id && ` · 已自动启动模板任务 ${t.triggered_job_id.slice(0, 8)}`}
                      </div>
                    )}
                  </div>

                  <div className="flex shrink-0 items-center gap-1.5">
                    {isActive ? (
                      <Button size="sm" variant="danger" onClick={() => void cancelSnipe(t.id)}>
                        <XCircle className="h-3.5 w-3.5" /> 取消排队
                      </Button>
                    ) : (
                      <>
                        {t.status === "succeeded" && t.acquired_endpoint && (
                          <>
                            <Link to={`/sessions/${encodeURIComponent(t.acquired_endpoint)}`}>
                              <Button size="sm" variant="primary">
                                进入会话
                              </Button>
                            </Link>
                            {t.acquired_colab_url && (
                              <a href={t.acquired_colab_url} target="_blank" rel="noreferrer">
                                <Button size="sm" variant="secondary" title="在 Colab 网页打开">
                                  <ExternalLink className="h-3.5 w-3.5" />
                                </Button>
                              </a>
                            )}
                          </>
                        )}
                        <Button size="sm" variant="ghost" onClick={() => void deleteSnipe(t.id)} title="移除记录">
                          <Trash2 className="h-3.5 w-3.5 text-slate-400 hover:text-rose-400" />
                        </Button>
                      </>
                    )}
                  </div>
                </div>
              );
            })}
          </div>
        </Card>
      )}

      {/* Filter Bar */}
      <Card className="flex flex-wrap items-center gap-3">
        <select
          value={groupFilter}
          onChange={(e) => setGroupFilter(e.target.value)}
          className="rounded-lg border border-slate-300 bg-white px-2.5 py-1.5 text-xs dark:border-slate-700 dark:bg-slate-950"
        >
          <option value="">全部分组</option>
          {(taxonomy?.groups || []).map((g) => (
            <option key={g.name} value={g.name}>
              #{g.name} ({g.count})
            </option>
          ))}
        </select>

        <select
          value={tagFilter}
          onChange={(e) => setTagFilter(e.target.value)}
          className="rounded-lg border border-slate-300 bg-white px-2.5 py-1.5 text-xs dark:border-slate-700 dark:bg-slate-950"
        >
          <option value="">全部标签</option>
          {(taxonomy?.tags || []).map((tg) => (
            <option key={tg.name} value={tg.name}>
              {tg.name} ({tg.count})
            </option>
          ))}
        </select>

        <select
          value={statusFilter}
          onChange={(e) => setStatusFilter(e.target.value)}
          className="rounded-lg border border-slate-300 bg-white px-2.5 py-1.5 text-xs dark:border-slate-700 dark:bg-slate-950"
        >
          <option value="">全部活跃状态</option>
          <option value="running">running</option>
          <option value="idle">idle</option>
          <option value="orphan">orphan (孤儿机)</option>
          <option value="stopped">stopped</option>
        </select>

        <label className="flex items-center gap-1.5 text-xs text-slate-500 dark:text-slate-400">
          <input
            type="checkbox"
            checked={includeStopped}
            onChange={(e) => setIncludeStopped(e.target.checked)}
          />
          显示已停止
        </label>
      </Card>

      {/* Sessions Table */}
      <Card className="overflow-x-auto p-0">
        <table className="w-full text-left text-xs">
          <thead className="border-b border-slate-200 bg-slate-50 text-slate-500 dark:border-slate-800 dark:bg-slate-900 dark:text-slate-400">
            <tr>
              <th className="p-3 w-8">
                <input
                  type="checkbox"
                  checked={selected.length > 0 && selected.length === sessions.length}
                  onChange={(e) => setSelected(e.target.checked ? sessions.map((s) => s.endpoint) : [])}
                />
              </th>
              <th className="p-3">会话 / 端点</th>
              <th className="p-3">硬件 / 账号</th>
              <th className="p-3">分组与标签</th>
              <th className="p-3">状态 / 护栏</th>
              <th className="p-3">时长 / 估算消耗</th>
              <th className="p-3 text-right">操作</th>
            </tr>
          </thead>
          <tbody className="divide-y divide-slate-200 dark:divide-slate-800">
            {sessions.map((s) => (
              <tr key={s.endpoint} className="hover:bg-slate-50/70 dark:hover:bg-slate-800/40">
                <td className="p-3">
                  <input
                    type="checkbox"
                    checked={selected.includes(s.endpoint)}
                    onChange={(e) =>
                      setSelected((prev) =>
                        e.target.checked ? [...prev, s.endpoint] : prev.filter((x) => x !== s.endpoint)
                      )
                    }
                  />
                </td>
                <td className="p-3">
                  <Link
                    to={`/sessions/${encodeURIComponent(s.endpoint)}`}
                    className="font-semibold text-indigo-500 hover:underline"
                  >
                    {s.alias || s.endpoint}
                  </Link>
                  <div className="font-mono text-[11px] text-slate-400">{s.endpoint}</div>
                </td>
                <td className="p-3">
                  <div className="font-medium">
                    {s.accelerator} · {s.machine_shape}
                    {s.vram_mib ? ` (${Math.round(s.vram_mib / 1024)}GB)` : ""}
                  </div>
                  <div className="text-[11px] text-slate-400">{s.account_email}</div>
                </td>
                <td className="p-3">
                  <div className="flex flex-wrap gap-1">
                    <Badge tone="indigo">#{s.group_name}</Badge>
                    {s.tags.map((tg) => (
                      <Badge key={tg}>{tg}</Badge>
                    ))}
                  </div>
                </td>
                <td className="p-3">
                  <div className="flex flex-wrap items-center gap-1">
                    <Badge tone={statusTone(s.status)}>{s.status}</Badge>
                    {s.keep_alive_enabled && <Badge tone="sky">保活</Badge>}
                    {s.watchdog_armed && <Badge tone="emerald">Watchdog</Badge>}
                  </div>
                </td>
                <td className="p-3">
                  <div>⏱ {formatDuration(s.uptime_sec)}</div>
                  <div className="text-[11px] text-slate-400">
                    ~{s.estimated_rate_cu_h?.toFixed(2) ?? "--"} CU/h · 已耗 {s.spend_accrued_cu.toFixed(2)} CU
                  </div>
                </td>
                <td className="p-3 text-right">
                  <div className="inline-flex items-center gap-1.5">
                    <Link to={`/sessions/${encodeURIComponent(s.endpoint)}?tab=terminal`}>
                      <Button size="sm" variant="secondary" title="打开网页终端">
                        <Terminal className="h-3.5 w-3.5" />
                      </Button>
                    </Link>
                    <a href={s.colab_url} target="_blank" rel="noreferrer">
                      <Button size="sm" variant="ghost" title="在 Colab 网页打开">
                        <ExternalLink className="h-3.5 w-3.5" />
                      </Button>
                    </a>
                    {s.status !== "stopped" && (
                      <>
                        <Button size="sm" variant="ghost" onClick={() => restartOne(s.endpoint)} title="重启内核">
                          <RotateCw className="h-3.5 w-3.5" />
                        </Button>
                        <Button size="sm" variant="danger" onClick={() => stopOne(s.endpoint)}>
                          停机
                        </Button>
                      </>
                    )}
                  </div>
                </td>
              </tr>
            ))}
            {!isLoading && sessions.length === 0 && (
              <tr>
                <td colSpan={7} className="p-8 text-center text-slate-500">
                  当前条件下无会话
                </td>
              </tr>
            )}
          </tbody>
        </table>
      </Card>

      {/* New Session / Auto-Snipe Modal */}
      <Modal
        open={modalOpen}
        title={createMode === "snipe" ? "后台安全自动抢卡（多账号/防风控排队）" : "新建 Google Colab 会话"}
        onClose={() => setModalOpen(false)}
        maxWidth="max-w-2xl"
      >
        <form onSubmit={handleCreate} className="space-y-4 text-sm">
          <div className="flex gap-2">
            <Button
              type="button"
              size="sm"
              variant={createMode === "immediate" ? "primary" : "secondary"}
              onClick={() => {
                setCreateMode("immediate");
                setCreateErr("");
              }}
            >
              <Plus className="h-3.5 w-3.5" /> 立即申请
            </Button>
            <Button
              type="button"
              size="sm"
              variant={createMode === "snipe" ? "primary" : "secondary"}
              onClick={() => {
                setCreateMode("snipe");
                setCreateErr("");
                if (accId && !snipeAccIds.includes(accId)) {
                  setSnipeAccIds([accId]);
                }
                if (accelerator && !snipeAccels.includes(accelerator)) {
                  setSnipeAccels([accelerator]);
                }
              }}
            >
              <Zap className="h-3.5 w-3.5 text-amber-400" /> 后台自动抢卡（遇 503 自动重试）
            </Button>
          </div>

          {createMode === "snipe" ? (
            <div className="space-y-3 rounded-lg border border-indigo-500/30 bg-indigo-500/5 p-3 text-xs">
              <div>
                <div className="mb-1 flex items-center justify-between">
                  <label className="font-medium text-slate-300">候选 Google 账号（可多选，按顺序轮询）</label>
                  {accounts.length > 1 && (
                    <button
                      type="button"
                      className="text-indigo-400 hover:underline cursor-pointer"
                      onClick={() =>
                        setSnipeAccIds(
                          snipeAccIds.length === accounts.length ? [accounts[0].id] : accounts.map((a) => a.id)
                        )
                      }
                    >
                      {snipeAccIds.length === accounts.length ? "仅选首个" : "全选账号"}
                    </button>
                  )}
                </div>
                <div className="grid max-h-28 gap-1.5 overflow-y-auto sm:grid-cols-2">
                  {accounts.map((a) => (
                    <label
                      key={a.id}
                      className="flex items-center gap-2 rounded border border-slate-800 bg-slate-950 px-2.5 py-1.5 text-slate-200 cursor-pointer"
                    >
                      <input
                        type="checkbox"
                        checked={snipeAccIds.includes(a.id)}
                        onChange={(e) =>
                          setSnipeAccIds((prev) =>
                            e.target.checked ? [...prev, a.id] : prev.filter((id) => id !== a.id)
                          )
                        }
                      />
                      <span className="truncate">{a.email}</span>
                      <span className="ml-auto shrink-0 text-[10px] text-slate-400">
                        {a.balance_cu != null ? `${a.balance_cu.toFixed(1)} CU` : "--"}
                      </span>
                    </label>
                  ))}
                </div>
              </div>

              <div>
                <label className="mb-1 block font-medium text-slate-300">
                  候选硬件顺位（点击增删，当前优先顺序：{snipeAccels.join(" → ")}）
                </label>
                <div className="flex flex-wrap gap-1.5">
                  {ACCEL_OPTIONS.map((opt) => {
                    const orderIdx = snipeAccels.indexOf(opt.value);
                    const picked = orderIdx >= 0;
                    return (
                      <button
                        key={opt.value}
                        type="button"
                        onClick={() => toggleSnipeAccel(opt.value)}
                        className={`rounded-lg border px-2.5 py-1 text-xs font-medium transition cursor-pointer ${
                          picked
                            ? "border-indigo-500 bg-indigo-600/30 text-indigo-200"
                            : "border-slate-700 bg-slate-950 text-slate-400 hover:border-slate-600"
                        }`}
                      >
                        {picked ? `${orderIdx + 1}. ` : "+ "}
                        {opt.label}
                      </button>
                    );
                  })}
                </div>
              </div>

              <div className="grid gap-2.5 sm:grid-cols-3">
                <div>
                  <label className="mb-1 block text-[11px] text-slate-400">重试间隔（秒，建议 30-60）</label>
                  <input
                    type="number"
                    min={1}
                    max={3600}
                    value={snipeIntervalSec}
                    onChange={(e) => setSnipeIntervalSec(Number(e.target.value))}
                    className="w-full rounded border border-slate-700 bg-slate-950 px-2.5 py-1.5 text-white"
                  />
                </div>
                <div>
                  <label className="mb-1 block text-[11px] text-slate-400">最大尝试次数</label>
                  <input
                    type="number"
                    min={1}
                    max={500}
                    value={snipeMaxAttempts}
                    onChange={(e) => setSnipeMaxAttempts(Number(e.target.value))}
                    className="w-full rounded border border-slate-700 bg-slate-950 px-2.5 py-1.5 text-white"
                  />
                </div>
                <div>
                  <label className="mb-1 block text-[11px] text-slate-400">最长等待（分钟）</label>
                  <input
                    type="number"
                    min={1}
                    max={1440}
                    value={snipeMaxWaitMin}
                    onChange={(e) => setSnipeMaxWaitMin(Number(e.target.value))}
                    className="w-full rounded border border-slate-700 bg-slate-950 px-2.5 py-1.5 text-white"
                  />
                </div>
              </div>
              <div className="text-[11px] text-slate-400">
                防风控保护：带随机抖动间隔；遇 429 自动指数降速；遇 outcome=5 风控/412 满载/400 无权限/402 余额不足自动熔断跳过；抢到后立刻触发 Webhook 通知并套用下方护栏。
              </div>
            </div>
          ) : (
            <div className="grid gap-3 sm:grid-cols-2">
              <div>
                <label className="mb-1 block text-xs text-slate-400">Google 账号</label>
                <select
                  value={accId}
                  onChange={(e) => setAccId(e.target.value)}
                  required
                  className="w-full rounded-lg border border-slate-700 bg-slate-950 px-3 py-2 text-xs text-white"
                >
                  {accounts.map((a) => (
                    <option key={a.id} value={a.id}>
                      {a.email} ({a.balance_cu != null ? `${a.balance_cu.toFixed(1)} CU` : "--"})
                    </option>
                  ))}
                </select>
              </div>
              <div>
                <label className="mb-1 block text-xs text-slate-400">会话别名</label>
                <input
                  value={alias}
                  onChange={(e) => setAlias(e.target.value)}
                  placeholder="例如: llama3-train"
                  className="w-full rounded-lg border border-slate-700 bg-slate-950 px-3 py-2 text-xs text-white"
                />
              </div>
            </div>
          )}

          <div className="grid gap-3 sm:grid-cols-3">
            {createMode === "immediate" ? (
              <div>
                <label className="mb-1 block text-xs text-slate-400">硬件加速器</label>
                <select
                  value={accelerator}
                  onChange={(e) => setAccelerator(e.target.value)}
                  className="w-full rounded-lg border border-slate-700 bg-slate-950 px-3 py-2 text-xs text-white"
                >
                  {ACCEL_OPTIONS.map((opt) => (
                    <option key={opt.value} value={opt.value}>
                      {opt.label}
                    </option>
                  ))}
                </select>
              </div>
            ) : (
              <div>
                <label className="mb-1 block text-xs text-slate-400">会话别名（可选）</label>
                <input
                  value={alias}
                  onChange={(e) => setAlias(e.target.value)}
                  placeholder="例如: auto-t4-worker"
                  className="w-full rounded-lg border border-slate-700 bg-slate-950 px-3 py-2 text-xs text-white"
                />
              </div>
            )}
            <div>
              <label className="mb-1 block text-xs text-slate-400">最低显存 GB（0=不限）</label>
              <input
                type="number"
                min={0}
                max={128}
                value={minVram}
                onChange={(e) => setMinVram(Number(e.target.value))}
                className="w-full rounded-lg border border-slate-700 bg-slate-950 px-3 py-2 text-xs text-white"
              />
            </div>
            <div className="flex items-end pb-2">
              <label className="flex items-center gap-2 text-xs text-slate-300">
                <input type="checkbox" checked={highMem} onChange={(e) => setHighMem(e.target.checked)} />
                高内存（High-RAM）
              </label>
            </div>
          </div>

          <div className="grid gap-3 sm:grid-cols-2">
            <div>
              <label className="mb-1 block text-xs text-slate-400">分组（Group）</label>
              <input
                value={groupName}
                onChange={(e) => setGroupName(e.target.value)}
                className="w-full rounded-lg border border-slate-700 bg-slate-950 px-3 py-2 text-xs text-white"
              />
            </div>
            <div>
              <label className="mb-1 block text-xs text-slate-400">标签（逗号分隔）</label>
              <input
                value={tagsText}
                onChange={(e) => setTagsText(e.target.value)}
                placeholder="lora, prod, vllm"
                className="w-full rounded-lg border border-slate-700 bg-slate-950 px-3 py-2 text-xs text-white"
              />
            </div>
          </div>

          <div className="rounded-lg border border-slate-800 bg-slate-950/60 p-3">
            <div className="mb-2 text-xs font-semibold text-slate-300">成本护栏与保活策略</div>
            <div className="grid gap-3 sm:grid-cols-3">
              <div>
                <label className="mb-1 block text-[11px] text-slate-400">闲置自动停（分钟，0=关）</label>
                <input
                  type="number"
                  min={0}
                  disabled={keepAlive}
                  value={keepAlive ? 0 : idleMin}
                  onChange={(e) => setIdleMin(Number(e.target.value))}
                  className="w-full rounded border border-slate-700 bg-slate-900 px-2 py-1.5 text-xs text-white disabled:opacity-40"
                />
              </div>
              <div>
                <label className="mb-1 block text-[11px] text-slate-400">最长运行（分钟，0=无限）</label>
                <input
                  type="number"
                  min={0}
                  value={maxRtMin}
                  onChange={(e) => setMaxRtMin(Number(e.target.value))}
                  className="w-full rounded border border-slate-700 bg-slate-900 px-2 py-1.5 text-xs text-white"
                />
              </div>
              <div>
                <label className="mb-1 block text-[11px] text-slate-400">消费上限（CU，空=不限）</label>
                <input
                  type="number"
                  step="0.5"
                  min={0}
                  value={spendCap}
                  onChange={(e) => setSpendCap(e.target.value)}
                  className="w-full rounded border border-slate-700 bg-slate-900 px-2 py-1.5 text-xs text-white"
                />
              </div>
            </div>
            <label className="mt-2.5 flex items-center gap-2 text-xs text-sky-300">
              <input type="checkbox" checked={keepAlive} onChange={(e) => setKeepAlive(e.target.checked)} />
              启用会话保活心跳（自动关闭闲置自动停机，但仍遵守最长运行与消费上限）
            </label>
          </div>

          {createErr && (
            <div className="space-y-2 rounded-lg bg-rose-500/15 px-3 py-2 text-xs text-rose-300">
              <div>{createErr}</div>
              {createMode === "immediate" &&
                /503|outcome=2|out of|429|配额|capacity|restricted/i.test(createErr) && (
                  <Button
                    type="button"
                    size="sm"
                    variant="secondary"
                    onClick={() => {
                      setCreateMode("snipe");
                      setCreateErr("");
                      if (accId && !snipeAccIds.includes(accId)) setSnipeAccIds([accId]);
                      if (accelerator) setSnipeAccels([accelerator]);
                    }}
                  >
                    <Zap className="h-3.5 w-3.5 text-amber-400" /> 一键转入后台自动抢卡 →
                  </Button>
                )}
            </div>
          )}

          <div className="flex justify-end gap-2 pt-2">
            <Button type="button" variant="secondary" onClick={() => setModalOpen(false)}>
              取消
            </Button>
            <Button
              type="submit"
              disabled={creating || (createMode === "immediate" ? !accId : snipeAccIds.length === 0 || snipeAccels.length === 0)}
            >
              {creating
                ? createMode === "snipe"
                  ? "正在提交抢卡队列..."
                  : "正在申请运行时..."
                : createMode === "snipe"
                ? "开始后台自动抢卡"
                : "创建并启动"}
            </Button>
          </div>
        </form>
      </Modal>
    </div>
  );
}
