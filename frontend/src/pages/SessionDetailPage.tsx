import React, { useEffect, useRef, useState } from "react";
import { Link, useNavigate, useParams, useSearchParams } from "react-router-dom";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import {
  Activity,
  ArrowLeft,
  Code2,
  Download,
  ExternalLink,
  FileText,
  Folder,
  FolderPlus,
  HardDrive,
  HeartPulse,
  Network,
  Pin,
  Play,
  RefreshCw,
  RotateCw,
  Shield,
  Skull,
  Square,
  Terminal as TermIcon,
  Trash2,
  Upload,
} from "lucide-react";
import {
  CartesianGrid,
  Line,
  LineChart,
  ResponsiveContainer,
  Tooltip,
  XAxis,
  YAxis,
} from "recharts";
import { apiFetch, buildWsUrl, PortForwardItem, SessionItem } from "../api/client";
import { TerminalView } from "../components/TerminalView";
import { Badge, Button, Card, formatBytes, formatDuration, Modal, ProgressBar, statusTone } from "../components/UiKit";

type TabKey = "telemetry" | "terminal" | "exec" | "files" | "logs" | "processes" | "forwards";

export function SessionDetailPage() {
  const { endpoint = "" } = useParams();
  const [searchParams, setSearchParams] = useSearchParams();
  const navigate = useNavigate();
  const qc = useQueryClient();

  const tab = (searchParams.get("tab") as TabKey) || "telemetry";
  const setTab = (t: TabKey) => setSearchParams({ tab: t });

  const { data: session, refetch } = useQuery<SessionItem>({
    queryKey: ["session", endpoint],
    queryFn: () => apiFetch<SessionItem>(`/api/v1/sessions/${encodeURIComponent(endpoint)}`),
    refetchInterval: 10000,
    enabled: !!endpoint,
  });

  // Meta / guardrail form state
  const [alias, setAlias] = useState("");
  const [groupName, setGroupName] = useState("default");
  const [tagsStr, setTagsStr] = useState("");
  const [idleMin, setIdleMin] = useState(30);
  const [maxRtMin, setMaxRtMin] = useState(180);
  const [spendCap, setSpendCap] = useState("");
  const [metaInit, setMetaInit] = useState(false);

  useEffect(() => {
    if (session && !metaInit) {
      setAlias(session.alias);
      setGroupName(session.group_name);
      setTagsStr(session.tags.join(", "));
      setIdleMin(session.auto_stop_idle_min ?? 0);
      setMaxRtMin(session.max_runtime_min ?? 0);
      setSpendCap(session.spend_cap_cu != null ? String(session.spend_cap_cu) : "");
      setMetaInit(true);
    }
  }, [session, metaInit]);

  // DriveMount modal state & polling refs
  const [driveModal, setDriveModal] = useState<any>(null);
  const [driveStarting, setDriveStarting] = useState(false);
  const [driveConfirming, setDriveConfirming] = useState(false);
  const drivePollTimerRef = useRef<number | null>(null);
  const drivePollAbortRef = useRef<AbortController | null>(null);
  const drivePollSessionRef = useRef<number>(0);

  const stopDrivePolling = () => {
    drivePollSessionRef.current += 1;
    if (drivePollTimerRef.current !== null) {
      window.clearTimeout(drivePollTimerRef.current);
      drivePollTimerRef.current = null;
    }
    if (drivePollAbortRef.current) {
      drivePollAbortRef.current.abort();
      drivePollAbortRef.current = null;
    }
  };

  useEffect(() => {
    stopDrivePolling();
    setDriveModal(null);
    setDriveStarting(false);
    setDriveConfirming(false);
    return () => {
      stopDrivePolling();
    };
  }, [endpoint]);

  // Code Exec state
  const [execKind, setExecKind] = useState<"python" | "shell">("python");
  const [execCode, setExecCode] = useState("import torch\nprint('CUDA:', torch.cuda.is_available())");
  const [execOutputs, setExecOutputs] = useState<any[]>([]);
  const [execRunning, setExecRunning] = useState(false);

  // Files state
  const [filePath, setFilePath] = useState("content");
  const [previewFile, setPreviewFile] = useState<any>(null);
  const [newFolder, setNewFolder] = useState("");
  const { data: filesData, refetch: refetchFiles } = useQuery({
    queryKey: ["files", endpoint, filePath],
    queryFn: () =>
      apiFetch<{ items: any[] }>(
        `/api/v1/sessions/${encodeURIComponent(endpoint)}/files?path=${encodeURIComponent(filePath)}`
      ),
    enabled: tab === "files" && !!endpoint,
  });

  // Live logs state
  const [logPath, setLogPath] = useState("content/train.log");
  const [logData, setLogData] = useState<any>(null);
  const [logErr, setLogErr] = useState("");

  useEffect(() => {
    if (tab !== "logs" || !endpoint || !logPath) return;
    setLogErr("");
    const ws = new WebSocket(
      buildWsUrl(`/ws/logs/${encodeURIComponent(endpoint)}?path=${encodeURIComponent(logPath)}&lines=200&interval=3`)
    );
    ws.onmessage = (ev) => {
      try {
        const msg = JSON.parse(ev.data);
        if (msg.type === "log") {
          setLogData(msg.data);
          setLogErr("");
        } else if (msg.type === "error") {
          setLogErr(msg.message);
        }
      } catch {
        // ignore
      }
    };
    return () => ws.close();
  }, [tab, endpoint, logPath]);

  // Processes state
  const { data: procData, refetch: refetchProcs } = useQuery({
    queryKey: ["processes", endpoint],
    queryFn: () =>
      apiFetch<{ method: string; processes: any[] }>(`/api/v1/sessions/${encodeURIComponent(endpoint)}/processes`),
    enabled: tab === "processes" && !!endpoint,
    refetchInterval: 8000,
  });

  // Forwards state
  const [fwdPort, setFwdPort] = useState(7860);
  const [fwdSlug, setFwdSlug] = useState("");
  const [fwdLabel, setFwdLabel] = useState("Web UI");
  const [fwdProto, setFwdProto] = useState<"http" | "tcp">("http");
  const { data: forwards = [], refetch: refetchForwards } = useQuery<PortForwardItem[]>({
    queryKey: ["forwards", endpoint],
    queryFn: () => apiFetch<PortForwardItem[]>(`/api/v1/forwards?endpoint=${encodeURIComponent(endpoint)}`),
    enabled: tab === "forwards" && !!endpoint,
  });

  const saveMeta = async () => {
    await apiFetch(`/api/v1/sessions/${encodeURIComponent(endpoint)}`, {
      method: "PATCH",
      body: JSON.stringify({
        alias,
        group_name: groupName,
        tags: tagsStr
          .split(",")
          .map((x) => x.trim())
          .filter(Boolean),
        auto_stop_idle_min: Number(idleMin) || 0,
        max_runtime_min: Number(maxRtMin) || 0,
        spend_cap_cu: spendCap ? Number(spendCap) : 0,
      }),
    });
    refetch();
    alert("已保存会话分组、标签与护栏设置");
  };

  const toggleKeepAlive = async () => {
    if (!session) return;
    await apiFetch(`/api/v1/sessions/${encodeURIComponent(endpoint)}`, {
      method: "PATCH",
      body: JSON.stringify({ keep_alive_enabled: !session.keep_alive_enabled }),
    });
    refetch();
  };

  const armWatchdog = async () => {
    await apiFetch(`/api/v1/sessions/${encodeURIComponent(endpoint)}/watchdog/arm`, {
      method: "POST",
      body: JSON.stringify({
        max_runtime_min: Number(maxRtMin) || 0,
        auto_stop_idle_min: Number(idleMin) || 0,
      }),
    });
    refetch();
  };

  const cancelWatchdog = async () => {
    await apiFetch(`/api/v1/sessions/${encodeURIComponent(endpoint)}/watchdog/cancel`, { method: "POST" });
    refetch();
  };

  const closeDriveModal = (cancelBackend = false) => {
    const current = driveModal;
    stopDrivePolling();
    setDriveModal(null);
    setDriveConfirming(false);

    const shouldCancel =
      cancelBackend ||
      current?.status === "starting" ||
      current?.status === "waiting_consent";

    if (shouldCancel && current?.mount_id && endpoint) {
      apiFetch(
        `/api/v1/sessions/${encodeURIComponent(endpoint)}/drivemount/${current.mount_id}/confirm`,
        {
          method: "POST",
          body: JSON.stringify({ cancel: true }),
        }
      ).catch(() => {
        // ignore cancellation errors after modal is dismissed
      });
    }
  };

  const confirmDriveConsent = async () => {
    if (!driveModal?.mount_id || driveConfirming) return;
    setDriveConfirming(true);
    try {
      const st = await apiFetch<any>(
        `/api/v1/sessions/${encodeURIComponent(endpoint)}/drivemount/${driveModal.mount_id}/confirm`,
        {
          method: "POST",
          body: JSON.stringify({ cancel: false }),
        }
      );
      setDriveModal((prev: any) => (prev && prev.mount_id === st.mount_id ? st : prev));
    } catch (err: any) {
      setDriveModal((prev: any) =>
        prev ? { ...prev, status: "failed", message: err?.message || "确认授权失败" } : prev
      );
    } finally {
      setDriveConfirming(false);
    }
  };

  const triggerDriveMount = async () => {
    if (driveStarting) return;
    stopDrivePolling();
    const sessionToken = drivePollSessionRef.current;
    const ep = endpoint;
    setDriveStarting(true);
    try {
      const res = await apiFetch<any>(`/api/v1/sessions/${encodeURIComponent(ep)}/drivemount`, {
        method: "POST",
        body: JSON.stringify({ mount_path: "/content/drive" }),
      });
      if (drivePollSessionRef.current !== sessionToken) return;
      setDriveModal(res);

      const isActiveStatus = (status?: string) =>
        status === "starting" || status === "waiting_consent" || status === "mounting";

      if (isActiveStatus(res.status) && res.mount_id) {
        const schedulePoll = () => {
          drivePollTimerRef.current = window.setTimeout(async () => {
            drivePollTimerRef.current = null;
            if (drivePollSessionRef.current !== sessionToken) return;
            const ctrl = new AbortController();
            drivePollAbortRef.current = ctrl;
            try {
              const st = await apiFetch<any>(
                `/api/v1/sessions/${encodeURIComponent(ep)}/drivemount/${res.mount_id}`,
                { signal: ctrl.signal }
              );
              if (drivePollSessionRef.current !== sessionToken) return;
              setDriveModal(st);
              if (isActiveStatus(st.status)) {
                schedulePoll();
              } else {
                drivePollAbortRef.current = null;
              }
            } catch {
              if (drivePollSessionRef.current !== sessionToken) return;
              drivePollAbortRef.current = null;
            }
          }, 2000);
        };
        schedulePoll();
      }
    } catch (err: any) {
      if (drivePollSessionRef.current !== sessionToken) return;
      setDriveModal({
        status: "failed",
        message: err?.message || "启动 Google Drive 挂载失败",
      });
    } finally {
      setDriveStarting(false);
    }
  };

  const runStreamExec = async () => {
    setExecRunning(true);
    setExecOutputs([]);
    try {
      const resp = await fetch(`/api/v1/sessions/${encodeURIComponent(endpoint)}/exec/stream`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        credentials: "include",
        body: JSON.stringify({ code: execCode, kind: execKind, timeout_sec: 300 }),
      });
      const reader = resp.body?.getReader();
      const decoder = new TextDecoder();
      let buf = "";
      while (reader) {
        const { value, done } = await reader.read();
        if (done) break;
        buf += decoder.decode(value, { stream: true });
        const parts = buf.split("\n\n");
        buf = parts.pop() || "";
        for (const chunk of parts) {
          const line = chunk.split("\n").find((l) => l.startsWith("data: "));
          if (line) {
            try {
              const obj = JSON.parse(line.slice(6));
              if (obj && Object.keys(obj).length > 0) {
                setExecOutputs((prev) => [...prev, obj]);
              }
            } catch {
              // ignore
            }
          }
        }
      }
    } finally {
      setExecRunning(false);
    }
  };

  const handleUpload = async (files: FileList | null) => {
    if (!files || files.length === 0) return;
    const fd = new FormData();
    fd.append("dir_path", filePath);
    fd.append("file", files[0]);
    await apiFetch(`/api/v1/sessions/${encodeURIComponent(endpoint)}/files/upload`, {
      method: "POST",
      body: fd,
    });
    refetchFiles();
  };

  const pinLog = async (path: string) => {
    if (!session) return;
    const next = Array.from(new Set([...(session.pinned_logs || []), path]));
    await apiFetch(`/api/v1/sessions/${encodeURIComponent(endpoint)}`, {
      method: "PATCH",
      body: JSON.stringify({ pinned_logs: next }),
    });
    setLogPath(path);
    setTab("logs");
    refetch();
  };

  const chartPoints = (session?.metrics_history || []).map((m) => ({
    t: m.sampled_at ? new Date(m.sampled_at).toLocaleTimeString([], { hour: "2-digit", minute: "2-digit", second: "2-digit" }) : "",
    ram: m.ram_used_gib,
    vram: m.vram_used_gib,
    gpu: m.gpu_util_pct ?? 0,
    disk: m.disk_used_gib,
  }));

  const lossSeriesKeys = Object.keys(logData?.metric_series || {});
  const lossMerged = (() => {
    if (!lossSeriesKeys.length) return [];
    const first = logData.metric_series[lossSeriesKeys[0]] || [];
    return first.map((pt: any, idx: number) => {
      const row: Record<string, any> = { step: pt.step ?? pt.line };
      for (const k of lossSeriesKeys) {
        const arr = logData.metric_series[k] || [];
        if (arr[idx]) row[k] = arr[idx].value;
      }
      return row;
    });
  })();

  const tabs: { key: TabKey; label: string; icon: any }[] = [
    { key: "telemetry", label: "遥测与护栏", icon: Activity },
    { key: "terminal", label: "网页终端", icon: TermIcon },
    { key: "exec", label: "在线执行", icon: Code2 },
    { key: "files", label: "远程文件", icon: Folder },
    { key: "logs", label: "实时日志", icon: FileText },
    { key: "processes", label: "进程管理", icon: Skull },
    { key: "forwards", label: "端口转发", icon: Network },
  ];

  return (
    <div className="space-y-4">
      {/* Header */}
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div className="flex items-center gap-3">
          <Link to="/sessions">
            <Button size="sm" variant="ghost">
              <ArrowLeft className="h-4 w-4" />
            </Button>
          </Link>
          <div>
            <div className="flex items-center gap-2">
              <h1 className="text-lg font-bold">{session?.alias || endpoint}</h1>
              {session && <Badge tone={statusTone(session.status)}>{session.status}</Badge>}
              {session && <Badge tone="indigo">#{session.group_name}</Badge>}
            </div>
            <div className="text-xs text-slate-500 dark:text-slate-400">
              <span className="font-mono">{endpoint}</span> · {session?.account_email} · {session?.accelerator} (
              {session?.machine_shape}) · ⏱ {formatDuration(session?.uptime_sec || 0)}
            </div>
          </div>
        </div>

        <div className="flex flex-wrap gap-1.5">
          <Button size="sm" variant="secondary" onClick={triggerDriveMount} disabled={driveStarting}>
            <HardDrive className="h-3.5 w-3.5" /> 挂载 Drive
          </Button>
          <Button
            size="sm"
            variant="secondary"
            onClick={async () => {
              await apiFetch(`/api/v1/sessions/${encodeURIComponent(endpoint)}/ssh/reset`, { method: "POST" });
              alert("已清理僵尸 SSH 连接（用于恢复 HTTP 429）");
            }}
          >
            重置 SSH
          </Button>
          <Button
            size="sm"
            variant="secondary"
            onClick={async () => {
              await apiFetch(`/api/v1/sessions/${encodeURIComponent(endpoint)}/restart-kernel`, { method: "POST" });
              alert("内核已重启");
            }}
          >
            <RotateCw className="h-3.5 w-3.5" /> 重启内核
          </Button>
          {session && (
            <a href={session.colab_url} target="_blank" rel="noreferrer">
              <Button size="sm" variant="secondary">
                <ExternalLink className="h-3.5 w-3.5" /> Colab 网页
              </Button>
            </a>
          )}
          <Button
            size="sm"
            variant="danger"
            onClick={async () => {
              if (!window.confirm(`确认停止并销毁会话 ${endpoint}？`)) return;
              await apiFetch(`/api/v1/sessions/${encodeURIComponent(endpoint)}/stop`, { method: "POST" });
              qc.invalidateQueries({ queryKey: ["sessions"] });
              navigate("/sessions");
            }}
          >
            <Square className="h-3.5 w-3.5" /> 停止并释放
          </Button>
        </div>
      </div>

      {/* Tab Navigation */}
      <div className="flex flex-wrap gap-1 border-b border-slate-200 pb-2 dark:border-slate-800">
        {tabs.map((t) => {
          const Icon = t.icon;
          const active = tab === t.key;
          return (
            <button
              key={t.key}
              onClick={() => setTab(t.key)}
              className={`inline-flex items-center gap-1.5 rounded-lg px-3 py-1.5 text-xs font-medium transition cursor-pointer ${
                active
                  ? "bg-indigo-600 text-white"
                  : "text-slate-600 hover:bg-slate-200/70 dark:text-slate-300 dark:hover:bg-slate-800"
              }`}
            >
              <Icon className="h-3.5 w-3.5" />
              {t.label}
            </button>
          );
        })}
      </div>

      {/* TAB 1: TELEMETRY & GUARDRAILS */}
      {tab === "telemetry" && (
        <div className="space-y-4">
          <div className="grid gap-4 md:grid-cols-2">
            {[
              { title: "系统内存 RAM (GiB)", key: "ram", color: "#38bdf8", cur: session?.latest_metrics ? `${session.latest_metrics.ram_used_gib} / ${session.latest_metrics.ram_total_gib} GiB` : "--" },
              { title: "显存 GPU VRAM (GiB)", key: "vram", color: "#a78bfa", cur: session?.latest_metrics ? `${session.latest_metrics.vram_used_gib} / ${session.latest_metrics.vram_total_gib} GiB` : "--" },
              { title: "GPU 算力利用率 (%)", key: "gpu", color: "#34d399", cur: session?.latest_metrics?.gpu_util_pct != null ? `${session.latest_metrics.gpu_util_pct}%` : "--" },
              { title: "磁盘占用 Disk (GiB)", key: "disk", color: "#f59e0b", cur: session?.latest_metrics ? `${session.latest_metrics.disk_used_gib} / ${session.latest_metrics.disk_total_gib} GiB` : "--" },
            ].map((c) => (
              <Card key={c.key}>
                <div className="mb-2 flex items-center justify-between text-xs">
                  <span className="font-semibold">{c.title}</span>
                  <span className="font-mono text-slate-400">{c.cur}</span>
                </div>
                <div className="h-44 w-full">
                  <ResponsiveContainer width="100%" height="100%">
                    <LineChart data={chartPoints}>
                      <CartesianGrid strokeDasharray="3 3" stroke="#334155" opacity={0.3} />
                      <XAxis dataKey="t" tick={{ fontSize: 10, fill: "#94a3b8" }} />
                      <YAxis tick={{ fontSize: 10, fill: "#94a3b8" }} />
                      <Tooltip contentStyle={{ backgroundColor: "#0f172a", border: "1px solid #334155", fontSize: 11 }} />
                      <Line type="monotone" dataKey={c.key} stroke={c.color} strokeWidth={2} dot={false} />
                    </LineChart>
                  </ResponsiveContainer>
                </div>
              </Card>
            ))}
          </div>

          <div className="grid gap-4 lg:grid-cols-2">
            <Card className="space-y-3">
              <div className="flex items-center justify-between">
                <h3 className="text-sm font-semibold">会话保活与 VM Watchdog 看门狗</h3>
                <div className="flex gap-2">
                  <Button size="sm" variant={session?.keep_alive_enabled ? "primary" : "secondary"} onClick={toggleKeepAlive}>
                    <HeartPulse className="h-3.5 w-3.5" />
                    {session?.keep_alive_enabled ? "保活已开启" : "开启保活"}
                  </Button>
                </div>
              </div>
              <p className="text-xs text-slate-500 dark:text-slate-400">
                VM Watchdog 在 Colab 运行时内部独立运行，即使 VPS 离线也会在到达最大运行时长或闲置阈值时自动自毁停机，防止计费失控。
              </p>
              <div className="flex flex-wrap items-center gap-2 text-xs">
                <Badge tone={session?.watchdog_armed ? "emerald" : "slate"}>
                  <Shield className="h-3 w-3" /> {session?.watchdog_armed ? "Watchdog 已布防" : "Watchdog 未布防"}
                </Badge>
                {session?.watchdog_deadline_at && (
                  <span className="text-slate-400">
                    截止：{new Date(session.watchdog_deadline_at).toLocaleString()}
                  </span>
                )}
              </div>
              <div className="flex gap-2">
                <Button size="sm" onClick={armWatchdog}>
                  布防 / 延期 Watchdog
                </Button>
                <Button size="sm" variant="secondary" onClick={cancelWatchdog}>
                  取消 Watchdog
                </Button>
              </div>
            </Card>

            <Card className="space-y-3 text-xs">
              <h3 className="text-sm font-semibold">分组、标签与护栏阈值</h3>
              <div className="grid gap-2 sm:grid-cols-3">
                <div>
                  <label className="mb-1 block text-slate-400">别名</label>
                  <input
                    value={alias}
                    onChange={(e) => setAlias(e.target.value)}
                    className="w-full rounded border border-slate-700 bg-slate-950 px-2 py-1.5 text-white"
                  />
                </div>
                <div>
                  <label className="mb-1 block text-slate-400">分组</label>
                  <input
                    value={groupName}
                    onChange={(e) => setGroupName(e.target.value)}
                    className="w-full rounded border border-slate-700 bg-slate-950 px-2 py-1.5 text-white"
                  />
                </div>
                <div>
                  <label className="mb-1 block text-slate-400">标签（逗号分隔）</label>
                  <input
                    value={tagsStr}
                    onChange={(e) => setTagsStr(e.target.value)}
                    className="w-full rounded border border-slate-700 bg-slate-950 px-2 py-1.5 text-white"
                  />
                </div>
              </div>
              <div className="grid gap-2 sm:grid-cols-3">
                <div>
                  <label className="mb-1 block text-slate-400">闲置停机(分)</label>
                  <input
                    type="number"
                    min={0}
                    value={idleMin}
                    onChange={(e) => setIdleMin(Number(e.target.value))}
                    className="w-full rounded border border-slate-700 bg-slate-950 px-2 py-1.5 text-white"
                  />
                </div>
                <div>
                  <label className="mb-1 block text-slate-400">最长运行(分)</label>
                  <input
                    type="number"
                    min={0}
                    value={maxRtMin}
                    onChange={(e) => setMaxRtMin(Number(e.target.value))}
                    className="w-full rounded border border-slate-700 bg-slate-950 px-2 py-1.5 text-white"
                  />
                </div>
                <div>
                  <label className="mb-1 block text-slate-400">消费上限(CU)</label>
                  <input
                    type="number"
                    step="0.5"
                    min={0}
                    value={spendCap}
                    onChange={(e) => setSpendCap(e.target.value)}
                    className="w-full rounded border border-slate-700 bg-slate-950 px-2 py-1.5 text-white"
                  />
                </div>
              </div>
              <div className="flex justify-end">
                <Button size="sm" onClick={saveMeta}>
                  保存配置
                </Button>
              </div>
            </Card>
          </div>
        </div>
      )}

      {/* TAB 2: WEB TERMINAL */}
      {tab === "terminal" && <TerminalView endpoint={endpoint} />}

      {/* TAB 3: ONLINE CODE EXEC */}
      {tab === "exec" && (
        <div className="grid gap-4 lg:grid-cols-2">
          <Card className="space-y-3">
            <div className="flex items-center justify-between">
              <div className="flex gap-1.5">
                <Button size="sm" variant={execKind === "python" ? "primary" : "secondary"} onClick={() => setExecKind("python")}>
                  Python (Jupyter Kernel)
                </Button>
                <Button size="sm" variant={execKind === "shell" ? "primary" : "secondary"} onClick={() => setExecKind("shell")}>
                  Shell (Bash)
                </Button>
              </div>
              <Button size="sm" onClick={runStreamExec} disabled={execRunning}>
                <Play className="h-3.5 w-3.5" /> {execRunning ? "执行中..." : "流式运行"}
              </Button>
            </div>
            <textarea
              value={execCode}
              onChange={(e) => setExecCode(e.target.value)}
              rows={14}
              className="w-full rounded-lg border border-slate-700 bg-slate-950 p-3 font-mono text-xs text-slate-100 focus:border-indigo-500 focus:outline-none"
            />
          </Card>

          <Card className="space-y-2">
            <div className="text-xs font-semibold text-slate-400">实时流式输出</div>
            <div className="h-[340px] overflow-y-auto rounded-lg bg-slate-950 p-3 font-mono text-xs text-slate-200">
              {execOutputs.length === 0 && <div className="text-slate-500">运行结果将在此实时流式展示...</div>}
              {execOutputs.map((out, idx) => (
                <div key={idx} className="mb-2">
                  {out.output_type === "stream" && (
                    <pre className={out.name === "stderr" ? "text-amber-400 whitespace-pre-wrap" : "whitespace-pre-wrap"}>
                      {out.text}
                    </pre>
                  )}
                  {out.output_type === "error" && (
                    <pre className="text-rose-400 whitespace-pre-wrap">
                      {out.ename}: {out.evalue}
                      {"\n"}
                      {(out.traceback || []).join("\n")}
                    </pre>
                  )}
                  {(out.output_type === "execute_result" || out.output_type === "display_data") && (
                    <div>
                      {out.data?.["image/png"] && (
                        <img
                          src={`data:image/png;base64,${out.data["image/png"]}`}
                          alt="output"
                          className="my-2 max-h-64 rounded border border-slate-800"
                        />
                      )}
                      {out.data?.["text/plain"] && (
                        <pre className="whitespace-pre-wrap text-emerald-300">{out.data["text/plain"]}</pre>
                      )}
                    </div>
                  )}
                </div>
              ))}
            </div>
          </Card>
        </div>
      )}

      {/* TAB 4: REMOTE FILES */}
      {tab === "files" && (
        <Card className="space-y-3">
          <div className="flex flex-wrap items-center justify-between gap-2">
            <div className="flex items-center gap-1.5 text-xs">
              <Button
                size="sm"
                variant="secondary"
                onClick={() => {
                  const parts = filePath.split("/").filter(Boolean);
                  parts.pop();
                  setFilePath(parts.join("/") || "content");
                }}
              >
                上级目录
              </Button>
              <span className="rounded bg-slate-900 px-2.5 py-1 font-mono text-indigo-300">/{filePath}</span>
            </div>
            <div className="flex flex-wrap items-center gap-2">
              <input
                value={newFolder}
                onChange={(e) => setNewFolder(e.target.value)}
                placeholder="新文件夹名"
                className="w-32 rounded border border-slate-700 bg-slate-950 px-2 py-1 text-xs text-white"
              />
              <Button
                size="sm"
                variant="secondary"
                onClick={async () => {
                  if (!newFolder.trim()) return;
                  await apiFetch(`/api/v1/sessions/${encodeURIComponent(endpoint)}/files/mkdir`, {
                    method: "POST",
                    body: JSON.stringify({ dir_path: filePath, folder_name: newFolder }),
                  });
                  setNewFolder("");
                  refetchFiles();
                }}
              >
                <FolderPlus className="h-3.5 w-3.5" /> 新建
              </Button>
              <label className="inline-flex cursor-pointer items-center gap-1.5 rounded-lg bg-indigo-600 px-3 py-1.5 text-xs font-medium text-white hover:bg-indigo-500">
                <Upload className="h-3.5 w-3.5" /> 上传文件
                <input type="file" className="hidden" onChange={(e) => handleUpload(e.target.files)} />
              </label>
              <Button size="sm" variant="ghost" onClick={() => refetchFiles()}>
                <RefreshCw className="h-3.5 w-3.5" />
              </Button>
            </div>
          </div>

          <div className="overflow-x-auto">
            <table className="w-full text-left text-xs">
              <thead className="border-b border-slate-800 text-slate-400">
                <tr>
                  <th className="p-2">名称</th>
                  <th className="p-2">大小</th>
                  <th className="p-2 text-right">操作</th>
                </tr>
              </thead>
              <tbody className="divide-y divide-slate-800/70">
                {(filesData?.items || []).map((f) => (
                  <tr key={f.path} className="hover:bg-slate-800/40">
                    <td className="p-2">
                      {f.type === "directory" ? (
                        <button
                          onClick={() => setFilePath(f.path)}
                          className="flex items-center gap-1.5 font-medium text-sky-400 hover:underline cursor-pointer"
                        >
                          <Folder className="h-4 w-4" /> {f.name}/
                        </button>
                      ) : (
                        <button
                          onClick={async () => {
                            const data = await apiFetch(
                              `/api/v1/sessions/${encodeURIComponent(endpoint)}/files/preview?path=${encodeURIComponent(f.path)}`
                            );
                            setPreviewFile(data);
                          }}
                          className="flex items-center gap-1.5 text-slate-200 hover:text-indigo-400 cursor-pointer"
                        >
                          <FileText className="h-4 w-4 text-slate-400" /> {f.name}
                        </button>
                      )}
                    </td>
                    <td className="p-2 text-slate-400">{f.type === "directory" ? "-" : formatBytes(f.size)}</td>
                    <td className="p-2 text-right">
                      <div className="inline-flex gap-1">
                        {f.type === "file" && (
                          <>
                            <Button size="sm" variant="ghost" onClick={() => pinLog(f.path)} title="钉选到实时日志">
                              <Pin className="h-3.5 w-3.5 text-amber-400" />
                            </Button>
                            <a
                              href={`/api/v1/sessions/${encodeURIComponent(endpoint)}/files/download?path=${encodeURIComponent(f.path)}`}
                            >
                              <Button size="sm" variant="ghost" title="下载">
                                <Download className="h-3.5 w-3.5" />
                              </Button>
                            </a>
                          </>
                        )}
                        <Button
                          size="sm"
                          variant="ghost"
                          onClick={async () => {
                            if (!window.confirm(`确认删除 /${f.path}？`)) return;
                            await apiFetch(
                              `/api/v1/sessions/${encodeURIComponent(endpoint)}/files?path=${encodeURIComponent(f.path)}`,
                              { method: "DELETE" }
                            );
                            refetchFiles();
                          }}
                        >
                          <Trash2 className="h-3.5 w-3.5 text-rose-500" />
                        </Button>
                      </div>
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </Card>
      )}

      {/* TAB 5: LIVE LOGS + LOSS CHART */}
      {tab === "logs" && (
        <div className="space-y-4">
          <Card className="flex flex-wrap items-center gap-2">
            <span className="text-xs text-slate-400">日志路径：</span>
            <input
              value={logPath}
              onChange={(e) => setLogPath(e.target.value)}
              className="min-w-[260px] flex-1 rounded-lg border border-slate-700 bg-slate-950 px-3 py-1.5 font-mono text-xs text-white"
            />
            {(session?.pinned_logs || []).map((pl) => (
              <button
                key={pl}
                onClick={() => setLogPath(pl)}
                className="rounded-full bg-indigo-500/15 px-2.5 py-1 text-xs text-indigo-300 hover:bg-indigo-500/30"
              >
                📌 {pl}
              </button>
            ))}
          </Card>

          {logErr && <div className="rounded-lg bg-rose-500/15 p-3 text-xs text-rose-300">{logErr}</div>}

          {logData?.progress && (
            <Card className="space-y-2">
              <div className="flex items-center justify-between text-xs">
                <span className="font-semibold">
                  进度：{logData.progress.done} / {logData.progress.total} ({logData.progress.pct}%)
                </span>
                <span className="text-slate-400">
                  {logData.progress.speed || ""} · ETA {logData.progress.eta || "--"}
                </span>
              </div>
              <ProgressBar pct={logData.progress.pct} color="bg-emerald-500" />
            </Card>
          )}

          {lossMerged.length > 0 && (
            <Card>
              <div className="mb-2 flex flex-wrap items-center justify-between gap-2 text-xs">
                <span className="font-semibold">训练指标曲线（自动从日志提取）</span>
                <div className="flex flex-wrap gap-2">
                  {Object.entries(logData?.latest_metrics || {}).map(([k, v]: any) => (
                    <Badge key={k} tone="indigo">
                      {k}: {Number(v).toFixed(4)}
                    </Badge>
                  ))}
                </div>
              </div>
              <div className="h-52 w-full">
                <ResponsiveContainer width="100%" height="100%">
                  <LineChart data={lossMerged}>
                    <CartesianGrid strokeDasharray="3 3" stroke="#334155" opacity={0.3} />
                    <XAxis dataKey="step" tick={{ fontSize: 10, fill: "#94a3b8" }} />
                    <YAxis tick={{ fontSize: 10, fill: "#94a3b8" }} />
                    <Tooltip contentStyle={{ backgroundColor: "#0f172a", border: "1px solid #334155", fontSize: 11 }} />
                    {lossSeriesKeys.map((k, idx) => (
                      <Line
                        key={k}
                        type="monotone"
                        dataKey={k}
                        stroke={["#818cf8", "#34d399", "#f59e0b", "#f43f5e"][idx % 4]}
                        strokeWidth={2}
                        dot={false}
                      />
                    ))}
                  </LineChart>
                </ResponsiveContainer>
              </div>
            </Card>
          )}

          <Card>
            <div className="mb-2 flex items-center justify-between text-xs">
              <span className="font-semibold">实时流式日志（每 3 秒自动推送）</span>
              {logData && (
                <div className="flex gap-2">
                  <Badge tone={logData.ended_fatal ? "rose" : "emerald"}>
                    {logData.ended_fatal ? "检测到致命报错" : `错误行: ${logData.error_count}`}
                  </Badge>
                </div>
              )}
            </div>
            <pre className="h-80 overflow-y-auto rounded-lg bg-slate-950 p-3 font-mono text-xs text-slate-200 whitespace-pre-wrap">
              {(logData?.lines || []).join("\n") || "等待日志流..."}
            </pre>
          </Card>
        </div>
      )}

      {/* TAB 6: PROCESSES */}
      {tab === "processes" && (
        <Card className="space-y-3">
          <div className="flex items-center justify-between">
            <div className="text-xs text-slate-400">采集通道：{procData?.method || "--"}</div>
            <Button size="sm" variant="secondary" onClick={() => refetchProcs()}>
              <RefreshCw className="h-3.5 w-3.5" /> 刷新进程
            </Button>
          </div>
          <div className="overflow-x-auto">
            <table className="w-full text-left text-xs">
              <thead className="border-b border-slate-800 text-slate-400">
                <tr>
                  <th className="p-2">PID</th>
                  <th className="p-2">CPU%</th>
                  <th className="p-2">RAM</th>
                  <th className="p-2">VRAM</th>
                  <th className="p-2">命令</th>
                  <th className="p-2 text-right">操作</th>
                </tr>
              </thead>
              <tbody className="divide-y divide-slate-800/70">
                {(procData?.processes || []).map((p) => (
                  <tr key={p.pid} className="hover:bg-slate-800/40">
                    <td className="p-2 font-mono">{p.pid}</td>
                    <td className="p-2">{p.cpu_pct}%</td>
                    <td className="p-2">{p.rss_mib} MiB</td>
                    <td className="p-2 font-semibold text-violet-400">{p.vram_mib} MiB</td>
                    <td className="p-2 max-w-md truncate font-mono text-[11px]" title={p.cmd}>
                      {p.protected && <Badge tone="amber" className="mr-1.5">受保护</Badge>}
                      {p.cmd}
                    </td>
                    <td className="p-2 text-right">
                      {!p.protected && (
                        <div className="inline-flex gap-1">
                          <Button
                            size="sm"
                            variant="secondary"
                            onClick={async () => {
                              await apiFetch(`/api/v1/sessions/${encodeURIComponent(endpoint)}/processes/kill`, {
                                method: "POST",
                                body: JSON.stringify({ pid: p.pid, force: false }),
                              });
                              refetchProcs();
                            }}
                          >
                            TERM
                          </Button>
                          <Button
                            size="sm"
                            variant="danger"
                            onClick={async () => {
                              await apiFetch(`/api/v1/sessions/${encodeURIComponent(endpoint)}/processes/kill`, {
                                method: "POST",
                                body: JSON.stringify({ pid: p.pid, force: true }),
                              });
                              refetchProcs();
                            }}
                          >
                            KILL -9
                          </Button>
                        </div>
                      )}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </Card>
      )}

      {/* TAB 7: PORT FORWARDS */}
      {tab === "forwards" && (
        <div className="space-y-4">
          <Card>
            <div className="flex flex-wrap items-end gap-3 text-xs">
              <div>
                <label className="mb-1 block text-slate-400">Colab VM 端口（禁止 8080）</label>
                <input
                  type="number"
                  value={fwdPort}
                  onChange={(e) => setFwdPort(Number(e.target.value))}
                  className="w-36 rounded border border-slate-700 bg-slate-950 px-2.5 py-1.5 text-white"
                />
              </div>
              <div>
                <label className="mb-1 block text-slate-400">域名路径名（可选，/p/路径名/）</label>
                <input
                  value={fwdSlug}
                  onChange={(e) => setFwdSlug(e.target.value)}
                  placeholder="如 gradio / vllm"
                  className="w-40 rounded border border-slate-700 bg-slate-950 px-2.5 py-1.5 font-mono text-white"
                />
              </div>
              <div>
                <label className="mb-1 block text-slate-400">名称</label>
                <input
                  value={fwdLabel}
                  onChange={(e) => setFwdLabel(e.target.value)}
                  className="w-36 rounded border border-slate-700 bg-slate-950 px-2.5 py-1.5 text-white"
                />
              </div>
              <div>
                <label className="mb-1 block text-slate-400">协议</label>
                <select
                  value={fwdProto}
                  onChange={(e) => setFwdProto(e.target.value as any)}
                  className="rounded border border-slate-700 bg-slate-950 px-2.5 py-1.5 text-white"
                >
                  <option value="http">HTTP / WS（生成域名路径代理）</option>
                  <option value="tcp">仅 VPS 本地 TCP</option>
                </select>
              </div>
              <Button
                size="sm"
                onClick={async () => {
                  await apiFetch("/api/v1/forwards", {
                    method: "POST",
                    body: JSON.stringify({
                      endpoint,
                      remote_port: fwdPort,
                      slug: fwdSlug.trim() || null,
                      label: fwdLabel,
                      protocol: fwdProto,
                    }),
                  });
                  setFwdSlug("");
                  refetchForwards();
                }}
              >
                创建转发
              </Button>
            </div>
          </Card>

          <div className="grid gap-3 md:grid-cols-2">
            {forwards.map((f) => (
              <Card key={f.id} className="flex items-center justify-between gap-2 text-xs">
                <div className="min-w-0">
                  <div className="font-semibold">
                    {f.label} <Badge tone={statusTone(f.status)}>{f.status}</Badge>
                  </div>
                  <div className="mt-1 font-mono text-slate-400">
                    VPS {f.local_host}:{f.local_port} → VM :{f.remote_port}
                  </div>
                  {f.subdomain_url && (
                    <div className="mt-0.5 truncate font-mono text-[11px] text-emerald-400" title={f.subdomain_url}>
                      {f.subdomain_url}
                    </div>
                  )}
                </div>
                <div className="flex shrink-0 gap-1.5">
                  {f.subdomain_url && (
                    <a href={f.subdomain_url} target="_blank" rel="noreferrer">
                      <Button size="sm">
                        <ExternalLink className="h-3.5 w-3.5" /> 子域名打开
                      </Button>
                    </a>
                  )}
                  {f.proxy_url && (
                    <a href={f.proxy_url} target="_blank" rel="noreferrer">
                      <Button size="sm" variant={f.subdomain_url ? "secondary" : "primary"}>
                        <ExternalLink className="h-3.5 w-3.5" /> {f.subdomain_url ? "子路径" : "打开代理页"}
                      </Button>
                    </a>
                  )}
                  <Button
                    size="sm"
                    variant="danger"
                    onClick={async () => {
                      await apiFetch(`/api/v1/forwards/${f.id}`, { method: "DELETE" });
                      refetchForwards();
                    }}
                  >
                    关闭
                  </Button>
                </div>
              </Card>
            ))}
          </div>
        </div>
      )}

      {/* File Preview Modal */}
      <Modal
        open={!!previewFile}
        title={`文件预览 · /${previewFile?.path || ""}`}
        onClose={() => setPreviewFile(null)}
        maxWidth="max-w-3xl"
      >
        <pre className="max-h-[65vh] overflow-auto rounded-lg bg-slate-950 p-3 font-mono text-xs text-slate-200 whitespace-pre-wrap">
          {previewFile?.content}
        </pre>
      </Modal>

      {/* DriveMount Interactive Modal */}
      <Modal open={!!driveModal} title="Google Drive 挂载向导" onClose={() => closeDriveModal()}>
        <div className="space-y-3 text-xs">
          <div className="flex items-center gap-2">
            <span>状态：</span>
            <Badge tone={statusTone(driveModal?.status || "")}>{driveModal?.status}</Badge>
          </div>
          <p className="text-slate-600 dark:text-slate-300">{driveModal?.message}</p>
          {driveModal?.status === "waiting_consent" && driveModal?.consent_url && (
            <div className="space-y-2 rounded-lg border border-amber-500/40 bg-amber-500/10 p-3">
              <div className="text-amber-700 dark:text-amber-200">
                请务必使用账号 <strong>{driveModal.account_email}</strong> 打开下方链接并授权：
              </div>
              <a
                href={driveModal.consent_url}
                target="_blank"
                rel="noreferrer"
                className="inline-flex items-center gap-1 rounded bg-indigo-600 px-3 py-1.5 font-medium text-white"
              >
                <ExternalLink className="h-3.5 w-3.5" /> 打开 Google Drive 授权页
              </a>
              <div className="pt-2 flex gap-2">
                <Button size="sm" onClick={confirmDriveConsent} disabled={driveConfirming}>
                  我已完成授权，继续挂载
                </Button>
                <Button
                  size="sm"
                  variant="secondary"
                  onClick={() => closeDriveModal(true)}
                >
                  取消
                </Button>
              </div>
            </div>
          )}
          {driveModal?.status !== "waiting_consent" && (
            <div className="flex justify-end pt-1">
              <Button size="sm" variant="secondary" onClick={() => closeDriveModal()}>
                {driveModal?.status === "starting" ? "取消" : "关闭"}
              </Button>
            </div>
          )}
        </div>
      </Modal>
    </div>
  );
}
