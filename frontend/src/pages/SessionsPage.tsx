import React, { useEffect, useState } from "react";
import { Link, useSearchParams } from "react-router-dom";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { ExternalLink, Plus, RotateCw, Square, Terminal } from "lucide-react";
import { apiFetch, GoogleAccount, SessionItem } from "../api/client";
import { Badge, Button, Card, formatDuration, Modal, statusTone } from "../components/UiKit";

export function SessionsPage() {
  const qc = useQueryClient();
  const [searchParams, setSearchParams] = useSearchParams();
  const [groupFilter, setGroupFilter] = useState("");
  const [tagFilter, setTagFilter] = useState("");
  const [statusFilter, setStatusFilter] = useState(searchParams.get("status") || "");
  const [includeStopped, setIncludeStopped] = useState(false);
  const [selected, setSelected] = useState<string[]>([]);
  const [modalOpen, setModalOpen] = useState(searchParams.get("new") === "1");

  // Create form
  const [accId, setAccId] = useState("");
  const [alias, setAlias] = useState("");
  const [accelerator, setAccelerator] = useState("T4");
  const [highMem, setHighMem] = useState(false);
  const [minVram, setMinVram] = useState(0);
  const [groupName, setGroupName] = useState("default");
  const [tagsText, setTagsText] = useState("");
  const [keepAlive, setKeepAlive] = useState(false);
  const [idleMin, setIdleMin] = useState(30);
  const [maxRtMin, setMaxRtMin] = useState(180);
  const [spendCap, setSpendCap] = useState("");
  const [creating, setCreating] = useState(false);
  const [createErr, setCreateErr] = useState("");

  const { data: accounts = [] } = useQuery<GoogleAccount[]>({
    queryKey: ["accounts"],
    queryFn: () => apiFetch<GoogleAccount[]>("/api/v1/accounts"),
  });

  useEffect(() => {
    if (!accId && accounts.length > 0) setAccId(accounts[0].id);
  }, [accounts, accId]);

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
    try {
      await apiFetch("/api/v1/sessions", {
        method: "POST",
        body: JSON.stringify({
          google_account_id: accId,
          alias,
          accelerator,
          high_mem: highMem,
          min_vram_gb: Number(minVram) || 0,
          group_name: groupName || "default",
          tags: tagsText
            .split(",")
            .map((t) => t.trim())
            .filter(Boolean),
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
    } catch (err: any) {
      setCreateErr(err.message || "创建失败");
    } finally {
      setCreating(false);
    }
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
        <div className="flex gap-2">
          {selected.length > 0 && (
            <Button variant="danger" onClick={bulkStop}>
              <Square className="h-3.5 w-3.5" /> 批量停机 ({selected.length})
            </Button>
          )}
          <Button onClick={() => setModalOpen(true)}>
            <Plus className="h-4 w-4" /> 新建会话
          </Button>
        </div>
      </div>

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

      {/* New Session Modal */}
      <Modal open={modalOpen} title="新建 Google Colab 会话" onClose={() => setModalOpen(false)}>
        <form onSubmit={handleCreate} className="space-y-4 text-sm">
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

          <div className="grid gap-3 sm:grid-cols-3">
            <div>
              <label className="mb-1 block text-xs text-slate-400">硬件加速器</label>
              <select
                value={accelerator}
                onChange={(e) => setAccelerator(e.target.value)}
                className="w-full rounded-lg border border-slate-700 bg-slate-950 px-3 py-2 text-xs text-white"
              >
                <option value="NONE">CPU</option>
                <option value="T4">GPU · T4</option>
                <option value="L4">GPU · L4</option>
                <option value="G4">GPU · G4</option>
                <option value="A100">GPU · A100</option>
                <option value="H100">GPU · H100</option>
                <option value="V5E1">TPU · v5e-1</option>
                <option value="V6E1">TPU · v6e-1</option>
              </select>
            </div>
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

          {createErr && <div className="rounded-lg bg-rose-500/15 px-3 py-2 text-xs text-rose-300">{createErr}</div>}

          <div className="flex justify-end gap-2 pt-2">
            <Button type="button" variant="secondary" onClick={() => setModalOpen(false)}>
              取消
            </Button>
            <Button type="submit" disabled={creating || !accId}>
              {creating ? "正在申请运行时..." : "创建并启动"}
            </Button>
          </div>
        </form>
      </Modal>
    </div>
  );
}
