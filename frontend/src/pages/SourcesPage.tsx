import React, { useEffect, useState } from "react";
import { Link } from "react-router-dom";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { FileCode2, Folder, GitBranch, HardDrive, Link2, Play, RefreshCw } from "lucide-react";
import { apiFetch, GoogleAccount, JobRunItem, SessionItem } from "../api/client";
import { Badge, Button, Card, statusTone } from "../components/UiKit";

export function SourcesPage() {
  const qc = useQueryClient();
  const [mode, setMode] = useState<"github" | "drive_url" | "drive_mount">("drive_mount");

  // GitHub browser state
  const [ghRepo, setGhRepo] = useState("googlecolab/google-colab-cli");
  const [ghPath, setGhPath] = useState("");
  const [ghListing, setGhListing] = useState<any>(null);

  // Direct URL state
  const [directUrl, setDirectUrl] = useState("");

  // Mounted Drive browser state
  const [driveSession, setDriveSession] = useState("");
  const [drivePath, setDrivePath] = useState("content/drive/MyDrive");
  const [driveListing, setDriveListing] = useState<any>(null);

  // Active Preview
  const [preview, setPreview] = useState<any>(null);
  const [previewErr, setPreviewErr] = useState("");
  const [loadingPrev, setLoadingPrev] = useState(false);

  // One-click reuse form
  const [targetMode, setTargetMode] = useState<"existing" | "new">("new");
  const [targetEp, setTargetEp] = useState("");
  const [newAccId, setNewAccId] = useState("");
  const [newGpu, setNewGpu] = useState("T4");
  const [newGroup, setNewGroup] = useState("jobs");
  const [setupRef, setSetupRef] = useState("");
  const [paramsJson, setParamsJson] = useState("{}");
  const [launching, setLaunching] = useState(false);

  const { data: accounts = [] } = useQuery<GoogleAccount[]>({
    queryKey: ["accounts"],
    queryFn: () => apiFetch<GoogleAccount[]>("/api/v1/accounts"),
  });
  const { data: sessions = [] } = useQuery<SessionItem[]>({
    queryKey: ["sessions", "active"],
    queryFn: () => apiFetch<SessionItem[]>("/api/v1/sessions"),
  });
  const { data: jobs = [] } = useQuery<JobRunItem[]>({
    queryKey: ["jobs"],
    queryFn: () => apiFetch<JobRunItem[]>("/api/v1/jobs?limit=20"),
    refetchInterval: 5000,
  });

  useEffect(() => {
    if (!newAccId && accounts.length > 0) setNewAccId(accounts[0].id);
  }, [accounts, newAccId]);

  useEffect(() => {
    if (!driveSession && sessions.length > 0) setDriveSession(sessions[0].endpoint);
    if (!targetEp && sessions.length > 0) setTargetEp(sessions[0].endpoint);
  }, [sessions, driveSession, targetEp]);

  const browseGithub = async (pathOverride?: string) => {
    setPreviewErr("");
    const p = pathOverride !== undefined ? pathOverride : ghPath;
    try {
      const data = await apiFetch(
        `/api/v1/sources/github/browse?repo=${encodeURIComponent(ghRepo)}&path=${encodeURIComponent(p)}`
      );
      setGhPath(p);
      setGhListing(data);
    } catch (e: any) {
      setPreviewErr(e.message);
    }
  };

  const browseDrive = async (pathOverride?: string) => {
    if (!driveSession) return;
    setPreviewErr("");
    const p = pathOverride !== undefined ? pathOverride : drivePath;
    try {
      const data = await apiFetch(
        `/api/v1/sources/drive/browse?endpoint=${encodeURIComponent(driveSession)}&path=${encodeURIComponent(p)}`
      );
      setDrivePath(p);
      setDriveListing(data);
    } catch (e: any) {
      setPreviewErr(e.message);
    }
  };

  const loadPreview = async (sourceType: "github" | "drive_url" | "drive_mount", sourceRef: string, ep?: string) => {
    setLoadingPrev(true);
    setPreviewErr("");
    try {
      const data = await apiFetch("/api/v1/sources/preview", {
        method: "POST",
        body: JSON.stringify({ source_type: sourceType, source_ref: sourceRef, endpoint: ep || null }),
      });
      setPreview(data);
      if (data.notebook?.parameters?.length) {
        const defaults: Record<string, any> = {};
        for (const p of data.notebook.parameters) {
          try {
            defaults[p.name] = JSON.parse(p.default.replace(/'/g, '"'));
          } catch {
            defaults[p.name] = p.default;
          }
        }
        setParamsJson(JSON.stringify(defaults, null, 2));
      } else {
        setParamsJson("{}");
      }
    } catch (e: any) {
      setPreviewErr(e.message);
    } finally {
      setLoadingPrev(false);
    }
  };

  const handleReuseRun = async () => {
    if (!preview) return;
    let parsedParams: Record<string, any> = {};
    try {
      parsedParams = paramsJson.trim() ? JSON.parse(paramsJson) : {};
    } catch {
      alert("参数 JSON 格式不正确");
      return;
    }
    setLaunching(true);
    try {
      await apiFetch("/api/v1/jobs/run", {
        method: "POST",
        body: JSON.stringify({
          source_type: preview.source_type,
          source_ref: preview.source_ref,
          source_endpoint: preview.endpoint || driveSession || null,
          target_endpoint: targetMode === "existing" ? targetEp : null,
          create_session:
            targetMode === "new"
              ? {
                  google_account_id: newAccId,
                  accelerator: newGpu,
                  group_name: newGroup,
                  tags: ["reuse", preview.kind],
                }
              : null,
          setup_script_type: setupRef.trim() ? preview.source_type : null,
          setup_script_ref: setupRef.trim() || null,
          parameters: parsedParams,
        }),
      });
      qc.invalidateQueries({ queryKey: ["jobs"] });
      qc.invalidateQueries({ queryKey: ["sessions"] });
      alert("复用任务已派发执行！");
    } catch (e: any) {
      alert(e.message);
    } finally {
      setLaunching(false);
    }
  };

  return (
    <div className="space-y-5">
      <div>
        <h1 className="text-xl font-bold">模板查看与一键复用（GitHub / Google Drive）</h1>
        <p className="text-xs text-slate-500 dark:text-slate-400">
          不建独立模板库，直接按需读取 GitHub 仓库/直链或 Google Drive 中的 Notebook、脚本和环境安装脚本，一键复用到新会话或现有会话
        </p>
      </div>

      {/* Mode Switcher */}
      <div className="flex flex-wrap gap-2">
        <Button size="sm" variant={mode === "drive_mount" ? "primary" : "secondary"} onClick={() => setMode("drive_mount")}>
          <HardDrive className="h-3.5 w-3.5" /> 已挂载 Google Drive 目录
        </Button>
        <Button size="sm" variant={mode === "github" ? "primary" : "secondary"} onClick={() => setMode("github")}>
          <GitBranch className="h-3.5 w-3.5" /> GitHub 仓库浏览
        </Button>
        <Button size="sm" variant={mode === "drive_url" ? "primary" : "secondary"} onClick={() => setMode("drive_url")}>
          <Link2 className="h-3.5 w-3.5" /> GitHub / Drive 直链粘贴
        </Button>
      </div>

      <div className="grid gap-4 lg:grid-cols-12">
        {/* Left: Source Explorer */}
        <Card className="space-y-3 lg:col-span-4">
          {mode === "github" && (
            <>
              <div className="flex gap-1.5">
                <input
                  value={ghRepo}
                  onChange={(e) => setGhRepo(e.target.value)}
                  placeholder="owner/repo 或 GitHub URL"
                  className="flex-1 rounded border border-slate-700 bg-slate-950 px-2.5 py-1.5 text-xs text-white"
                />
                <Button size="sm" onClick={() => browseGithub("")}>
                  浏览
                </Button>
              </div>
              {ghListing && (
                <div className="space-y-1 text-xs">
                  {ghPath && (
                    <button
                      onClick={() => browseGithub(ghPath.split("/").slice(0, -1).join("/"))}
                      className="text-indigo-400 hover:underline"
                    >
                      ← 返回上级
                    </button>
                  )}
                  <div className="max-h-96 space-y-1 overflow-y-auto">
                    {ghListing.items.map((item: any) => (
                      <div
                        key={item.path}
                        className="flex items-center justify-between rounded px-2 py-1.5 hover:bg-slate-800/60"
                      >
                        {item.type === "directory" ? (
                          <button
                            onClick={() => browseGithub(item.path)}
                            className="flex items-center gap-1.5 text-sky-400 hover:underline cursor-pointer"
                          >
                            <Folder className="h-3.5 w-3.5" /> {item.name}/
                          </button>
                        ) : (
                          <button
                            onClick={() => loadPreview("github", item.download_url || item.html_url)}
                            className="flex items-center gap-1.5 text-left text-slate-200 hover:text-indigo-400 cursor-pointer"
                          >
                            <FileCode2 className="h-3.5 w-3.5 text-slate-400" /> {item.name}
                          </button>
                        )}
                        {item.type === "file" && <Badge>{item.kind}</Badge>}
                      </div>
                    ))}
                  </div>
                </div>
              )}
            </>
          )}

          {mode === "drive_mount" && (
            <>
              <div className="space-y-2 text-xs">
                <select
                  value={driveSession}
                  onChange={(e) => setDriveSession(e.target.value)}
                  className="w-full rounded border border-slate-700 bg-slate-950 px-2.5 py-1.5 text-white"
                >
                  {sessions.map((s) => (
                    <option key={s.endpoint} value={s.endpoint}>
                      {s.alias} ({s.endpoint})
                    </option>
                  ))}
                </select>
                <div className="flex gap-1.5">
                  <input
                    value={drivePath}
                    onChange={(e) => setDrivePath(e.target.value)}
                    className="flex-1 rounded border border-slate-700 bg-slate-950 px-2.5 py-1.5 font-mono text-white"
                  />
                  <Button size="sm" onClick={() => browseDrive()}>
                    读取
                  </Button>
                </div>
              </div>
              {driveListing && (
                <div className="max-h-96 space-y-1 overflow-y-auto text-xs">
                  {drivePath !== "content/drive/MyDrive" && (
                    <button
                      onClick={() => browseDrive(drivePath.split("/").slice(0, -1).join("/") || "content/drive/MyDrive")}
                      className="text-indigo-400 hover:underline"
                    >
                      ← 返回上级
                    </button>
                  )}
                  {driveListing.items.map((item: any) => (
                    <div
                      key={item.path}
                      className="flex items-center justify-between rounded px-2 py-1.5 hover:bg-slate-800/60"
                    >
                      {item.type === "directory" ? (
                        <button
                          onClick={() => browseDrive(item.path)}
                          className="flex items-center gap-1.5 text-sky-400 hover:underline cursor-pointer"
                        >
                          <Folder className="h-3.5 w-3.5" /> {item.name}/
                        </button>
                      ) : (
                        <button
                          onClick={() => loadPreview("drive_mount", item.path, driveSession)}
                          className="flex items-center gap-1.5 text-left text-slate-200 hover:text-indigo-400 cursor-pointer"
                        >
                          <FileCode2 className="h-3.5 w-3.5 text-slate-400" /> {item.name}
                        </button>
                      )}
                      {item.type === "file" && <Badge>{item.kind}</Badge>}
                    </div>
                  ))}
                </div>
              )}
            </>
          )}

          {mode === "drive_url" && (
            <div className="space-y-3 text-xs">
              <label className="block text-slate-400">
                支持 GitHub blob/raw、Colab GitHub、Google Drive 共享链接：
              </label>
              <input
                value={directUrl}
                onChange={(e) => setDirectUrl(e.target.value)}
                placeholder="https://github.com/.../train.ipynb 或 https://colab.research.google.com/drive/..."
                className="w-full rounded border border-slate-700 bg-slate-950 px-2.5 py-2 text-white"
              />
              <Button
                size="sm"
                className="w-full"
                onClick={() =>
                  loadPreview(directUrl.includes("drive.google.com") || directUrl.includes("/drive/") ? "drive_url" : "github", directUrl)
                }
                disabled={!directUrl.trim() || loadingPrev}
              >
                {loadingPrev ? "读取中..." : "即时读取并预览"}
              </Button>
            </div>
          )}

          {previewErr && <div className="rounded bg-rose-500/15 p-2 text-xs text-rose-300">{previewErr}</div>}
        </Card>

        {/* Middle: Live Preview */}
        <Card className="space-y-3 lg:col-span-5">
          <div className="flex items-center justify-between">
            <h2 className="text-sm font-semibold">实时内容预览</h2>
            {preview && (
              <div className="flex gap-1.5">
                <Badge tone="indigo">{preview.kind}</Badge>
                <Badge>{preview.filename}</Badge>
              </div>
            )}
          </div>
          {!preview ? (
            <div className="flex h-80 items-center justify-center text-xs text-slate-500">
              从左侧选择 Notebook / 脚本 / requirements.txt 即时预览
            </div>
          ) : preview.notebook ? (
            <div className="max-h-[460px] space-y-2.5 overflow-y-auto pr-1">
              {preview.notebook.cells.map((c: any) => (
                <div key={c.index} className="rounded-lg border border-slate-800 bg-slate-950 p-2.5">
                  <div className="mb-1 text-[10px] uppercase text-slate-500">
                    Cell #{c.index + 1} · {c.cell_type}
                  </div>
                  <pre className="overflow-x-auto font-mono text-xs text-slate-200 whitespace-pre-wrap">{c.source}</pre>
                </div>
              ))}
            </div>
          ) : (
            <pre className="max-h-[460px] overflow-auto rounded-lg bg-slate-950 p-3 font-mono text-xs text-slate-200 whitespace-pre-wrap">
              {preview.content}
            </pre>
          )}
        </Card>

        {/* Right: One-click Reuse Panel */}
        <Card className="space-y-3 text-xs lg:col-span-3">
          <h2 className="text-sm font-semibold">一键复用到会话</h2>

          <div className="flex gap-1.5">
            <Button size="sm" variant={targetMode === "new" ? "primary" : "secondary"} onClick={() => setTargetMode("new")}>
              新建会话运行
            </Button>
            <Button size="sm" variant={targetMode === "existing" ? "primary" : "secondary"} onClick={() => setTargetMode("existing")}>
              现有会话运行
            </Button>
          </div>

          {targetMode === "new" ? (
            <div className="space-y-2">
              <div>
                <label className="mb-1 block text-slate-400">目标账号</label>
                <select
                  value={newAccId}
                  onChange={(e) => setNewAccId(e.target.value)}
                  className="w-full rounded border border-slate-700 bg-slate-950 px-2 py-1.5 text-white"
                >
                  {accounts.map((a) => (
                    <option key={a.id} value={a.id}>
                      {a.email}
                    </option>
                  ))}
                </select>
              </div>
              <div className="grid grid-cols-2 gap-2">
                <div>
                  <label className="mb-1 block text-slate-400">硬件</label>
                  <select
                    value={newGpu}
                    onChange={(e) => setNewGpu(e.target.value)}
                    className="w-full rounded border border-slate-700 bg-slate-950 px-2 py-1.5 text-white"
                  >
                    <option value="NONE">CPU</option>
                    <option value="T4">T4</option>
                    <option value="L4">L4</option>
                    <option value="A100">A100</option>
                    <option value="H100">H100</option>
                  </select>
                </div>
                <div>
                  <label className="mb-1 block text-slate-400">分组</label>
                  <input
                    value={newGroup}
                    onChange={(e) => setNewGroup(e.target.value)}
                    className="w-full rounded border border-slate-700 bg-slate-950 px-2 py-1.5 text-white"
                  />
                </div>
              </div>
            </div>
          ) : (
            <div>
              <label className="mb-1 block text-slate-400">目标会话</label>
              <select
                value={targetEp}
                onChange={(e) => setTargetEp(e.target.value)}
                className="w-full rounded border border-slate-700 bg-slate-950 px-2 py-1.5 text-white"
              >
                {sessions.map((s) => (
                  <option key={s.endpoint} value={s.endpoint}>
                    {s.alias} ({s.accelerator})
                  </option>
                ))}
              </select>
            </div>
          )}

          <div>
            <label className="mb-1 block text-slate-400">前置环境脚本（可选：requirements.txt / .sh 路径或 URL）</label>
            <input
              value={setupRef}
              onChange={(e) => setSetupRef(e.target.value)}
              placeholder="例如: content/drive/MyDrive/.../setup_env.sh"
              className="w-full rounded border border-slate-700 bg-slate-950 px-2 py-1.5 text-white"
            />
          </div>

          <div>
            <label className="mb-1 block text-slate-400">注入参数 JSON（自动提取 # @param）</label>
            <textarea
              value={paramsJson}
              onChange={(e) => setParamsJson(e.target.value)}
              rows={5}
              className="w-full rounded border border-slate-700 bg-slate-950 p-2 font-mono text-white"
            />
          </div>

          <Button className="w-full" disabled={!preview || launching} onClick={handleReuseRun}>
            <Play className="h-4 w-4" /> {launching ? "派发中..." : "一键复用并运行"}
          </Button>
        </Card>
      </div>

      {/* Recent Reuse Jobs */}
      <Card className="space-y-2">
        <div className="flex items-center justify-between">
          <h2 className="text-sm font-semibold">最近复用执行记录</h2>
          <Button size="sm" variant="ghost" onClick={() => qc.invalidateQueries({ queryKey: ["jobs"] })}>
            <RefreshCw className="h-3.5 w-3.5" />
          </Button>
        </div>
        <div className="overflow-x-auto">
          <table className="w-full text-left text-xs">
            <thead className="border-b border-slate-800 text-slate-400">
              <tr>
                <th className="p-2">来源</th>
                <th className="p-2">目标会话</th>
                <th className="p-2">类型 / 状态</th>
                <th className="p-2">最新指标</th>
                <th className="p-2 text-right">产物 / 日志</th>
              </tr>
            </thead>
            <tbody className="divide-y divide-slate-800/70">
              {jobs.map((j) => (
                <tr key={j.id}>
                  <td className="p-2 max-w-xs truncate font-mono text-[11px]" title={j.source_ref}>
                    <Badge className="mr-1">{j.source_type}</Badge>
                    {j.source_ref}
                  </td>
                  <td className="p-2">
                    {j.endpoint && (
                      <Link
                        to={`/sessions/${encodeURIComponent(j.endpoint)}?tab=logs`}
                        className="text-indigo-400 hover:underline"
                      >
                        {j.endpoint}
                      </Link>
                    )}
                  </td>
                  <td className="p-2">
                    <Badge tone={statusTone(j.status)}>{j.status}</Badge>
                  </td>
                  <td className="p-2 font-mono text-[11px] text-slate-400">
                    {Object.entries(j.latest_metrics || {})
                      .slice(0, 3)
                      .map(([k, v]) => `${k}=${v}`)
                      .join(" ") || "--"}
                  </td>
                  <td className="p-2 text-right">
                    {j.endpoint && j.output_files.length > 0 && (
                      <a
                        href={`/api/v1/sessions/${encodeURIComponent(j.endpoint)}/files/download?path=${encodeURIComponent(
                          j.output_files[j.output_files.length - 1]
                        )}`}
                        className="text-indigo-400 hover:underline"
                      >
                        下载产物 ({j.output_files.length})
                      </a>
                    )}
                  </td>
                </tr>
              ))}
              {jobs.length === 0 && (
                <tr>
                  <td colSpan={5} className="p-4 text-center text-slate-500">
                    暂无复用任务
                  </td>
                </tr>
              )}
            </tbody>
          </table>
        </div>
      </Card>
    </div>
  );
}
