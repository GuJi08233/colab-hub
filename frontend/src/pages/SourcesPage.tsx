import React, { useEffect, useState } from "react";
import { Link } from "react-router-dom";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import {
  BookmarkPlus,
  BookOpen,
  CloudUpload,
  Copy,
  Download,
  Edit3,
  ExternalLink,
  FileCode2,
  Folder,
  GitBranch,
  HardDrive,
  Link2,
  Play,
  Plus,
  RefreshCw,
  Search,
  Trash2,
  Upload,
  Zap,
} from "lucide-react";
import {
  apiFetch,
  CodeTemplateItem,
  ColabNotebookLink,
  GoogleAccount,
  JobRunItem,
  SessionItem,
} from "../api/client";
import { Badge, Button, Card, Modal, statusTone } from "../components/UiKit";

type SourceMode = "local_template" | "drive_mount" | "github" | "drive_url";
type TemplateKind = "notebook" | "python" | "shell";

interface EditableCell {
  cell_type: "code" | "markdown";
  source: string;
}

export function SourcesPage() {
  const qc = useQueryClient();
  const [mode, setMode] = useState<SourceMode>("local_template");

  // Local template filter & editor modal state
  const [tplSearch, setTplSearch] = useState("");
  const [tplKindFilter, setTplKindFilter] = useState<string>("");
  const [editorOpen, setEditorOpen] = useState(false);
  const [editingId, setEditingId] = useState<string | null>(null);
  const [tplName, setTplName] = useState("");
  const [tplDesc, setTplDesc] = useState("");
  const [tplKind, setTplKind] = useState<TemplateKind>("notebook");
  const [tplFilename, setTplFilename] = useState("");
  const [tplTags, setTplTags] = useState("");
  const [tplSetupRef, setTplSetupRef] = useState("");
  const [tplContent, setTplContent] = useState("");
  const [tplCells, setTplCells] = useState<EditableCell[]>([
    { cell_type: "markdown", source: "# 我的 Colab 模板" },
    { cell_type: "code", source: "import torch\nprint('CUDA:', torch.cuda.is_available())" },
  ]);
  const [savingTpl, setSavingTpl] = useState(false);
  const [savingImport, setSavingImport] = useState(false);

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
  const [targetMode, setTargetMode] = useState<"existing" | "new">("existing");
  const [targetEp, setTargetEp] = useState("");
  const [newAccId, setNewAccId] = useState("");
  const [newGpu, setNewGpu] = useState("T4");
  const [newGroup, setNewGroup] = useState("jobs");
  const [setupRef, setSetupRef] = useState("");
  const [paramsJson, setParamsJson] = useState("{}");
  const [launching, setLaunching] = useState(false);
  const [reuseErr, setReuseErr] = useState("");
  const [reuseNotice, setReuseNotice] = useState("");
  const [reuseAutoSnipe, setReuseAutoSnipe] = useState(false);
  const [reuseSnipeAccIds, setReuseSnipeAccIds] = useState<string[]>([]);
  const [reuseFallbackGpu, setReuseFallbackGpu] = useState("");
  const [reuseIntervalSec, setReuseIntervalSec] = useState(45);
  const [reuseMaxWaitMin, setReuseMaxWaitMin] = useState(120);

  // Publish to Google Colab Notebook modal state
  const [publishOpen, setPublishOpen] = useState(false);
  const [publishTpl, setPublishTpl] = useState<CodeTemplateItem | null>(null);
  const [publishMode, setPublishMode] = useState<"drive_api" | "mounted_drive">("drive_api");
  const [pubAccId, setPubAccId] = useState("");
  const [pubFolder, setPubFolder] = useState("Colab Hub");
  const [pubFilename, setPubFilename] = useState("");
  const [pubForceNew, setPubForceNew] = useState(false);
  const [pubEndpoint, setPubEndpoint] = useState("");
  const [pubMountedDir, setPubMountedDir] = useState("content/drive/MyDrive/Colab Notebooks");
  const [publishing, setPublishing] = useState(false);
  const [publishErr, setPublishErr] = useState("");
  const [publishResult, setPublishResult] = useState<any>(null);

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
  const { data: templates = [], refetch: refetchTemplates } = useQuery<CodeTemplateItem[]>({
    queryKey: ["templates", tplKindFilter, tplSearch],
    queryFn: () => {
      const qs = new URLSearchParams();
      if (tplKindFilter) qs.set("kind", tplKindFilter);
      if (tplSearch.trim()) qs.set("q", tplSearch.trim());
      return apiFetch<CodeTemplateItem[]>(`/api/v1/templates${qs.toString() ? "?" + qs.toString() : ""}`);
    },
  });

  useEffect(() => {
    if (!newAccId && accounts.length > 0) setNewAccId(accounts[0].id);
    if (!pubAccId && accounts.length > 0) setPubAccId(accounts[0].id);
    if (reuseSnipeAccIds.length === 0 && accounts.length > 0) setReuseSnipeAccIds([accounts[0].id]);
  }, [accounts, newAccId, pubAccId, reuseSnipeAccIds.length]);

  useEffect(() => {
    if (!driveSession && sessions.length > 0) setDriveSession(sessions[0].endpoint);
    if (!targetEp && sessions.length > 0) setTargetEp(sessions[0].endpoint);
    if (!pubEndpoint && sessions.length > 0) setPubEndpoint(sessions[0].endpoint);
    if (sessions.length === 0 && targetMode === "existing") setTargetMode("new");
  }, [sessions, driveSession, targetEp, pubEndpoint, targetMode]);

  const applyPreviewParams = (data: any) => {
    if (data.setup_script_ref) {
      setSetupRef(data.setup_script_ref);
    }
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
    } else if (data.default_parameters && Object.keys(data.default_parameters).length > 0) {
      setParamsJson(JSON.stringify(data.default_parameters, null, 2));
    } else {
      setParamsJson("{}");
    }
  };

  const loadLocalTemplatePreview = async (tplId: string) => {
    setLoadingPrev(true);
    setPreviewErr("");
    try {
      const data = await apiFetch("/api/v1/sources/preview", {
        method: "POST",
        body: JSON.stringify({ source_type: "local_template", source_ref: tplId }),
      });
      setPreview(data);
      applyPreviewParams(data);
    } catch (e: any) {
      setPreviewErr(e.message);
    } finally {
      setLoadingPrev(false);
    }
  };

  const openCreateModal = (initialKind: TemplateKind = "notebook") => {
    setEditingId(null);
    setTplName("");
    setTplDesc("");
    setTplKind(initialKind);
    setTplFilename("");
    setTplTags("");
    setTplSetupRef("");
    setTplContent(
      initialKind === "shell"
        ? "#!/bin/bash\nset -e\nnvidia-smi\n"
        : "import torch\nprint('CUDA:', torch.cuda.is_available())\n"
    );
    setTplCells([
      { cell_type: "markdown", source: "# Colab Notebook 模板" },
      { cell_type: "code", source: "model_name = 'Qwen/Qwen2.5-7B' # @param {type:\"string\"}\nprint('Running', model_name)" },
    ]);
    setEditorOpen(true);
  };

  const openEditModal = async (tplId: string) => {
    try {
      const detail = await apiFetch<CodeTemplateItem>(`/api/v1/templates/${encodeURIComponent(tplId)}`);
      setEditingId(detail.id);
      setTplName(detail.name);
      setTplDesc(detail.description || "");
      setTplKind(detail.kind);
      setTplFilename(detail.filename || "");
      setTplTags((detail.tags || []).join(", "));
      setTplSetupRef(detail.setup_script_ref || "");
      setTplContent(detail.content || "");
      if (detail.kind === "notebook" && detail.notebook?.cells?.length) {
        setTplCells(
          detail.notebook.cells.map((c) => ({
            cell_type: c.cell_type === "markdown" ? "markdown" : "code",
            source: c.source || "",
          }))
        );
      } else {
        setTplCells([{ cell_type: "code", source: detail.content || "" }]);
      }
      setEditorOpen(true);
    } catch (e: any) {
      alert(e.message || "加载模板详情失败");
    }
  };

  const saveTemplate = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!tplName.trim()) return;
    setSavingTpl(true);
    try {
      const payload: Record<string, any> = {
        name: tplName.trim(),
        description: tplDesc.trim(),
        kind: tplKind,
        filename: tplFilename.trim() || undefined,
        tags: tplTags
          .split(",")
          .map((x) => x.trim())
          .filter(Boolean),
        setup_script_ref: tplSetupRef.trim() || null,
      };
      if (tplKind === "notebook") {
        payload.cells = tplCells;
      } else {
        payload.content = tplContent;
      }

      const saved = await apiFetch<CodeTemplateItem>(
        editingId ? `/api/v1/templates/${encodeURIComponent(editingId)}` : "/api/v1/templates",
        {
          method: editingId ? "PATCH" : "POST",
          body: JSON.stringify(payload),
        }
      );
      setEditorOpen(false);
      refetchTemplates();
      qc.invalidateQueries({ queryKey: ["templates"] });
      void loadLocalTemplatePreview(saved.id);
    } catch (ex: any) {
      alert(ex.message || "保存模板失败");
    } finally {
      setSavingTpl(false);
    }
  };

  const uploadLocalTemplate = async (files: FileList | null) => {
    if (!files || files.length === 0) return;
    const fd = new FormData();
    fd.append("file", files[0]);
    try {
      const created = await apiFetch<CodeTemplateItem>("/api/v1/templates/upload", {
        method: "POST",
        body: fd,
      });
      refetchTemplates();
      qc.invalidateQueries({ queryKey: ["templates"] });
      void loadLocalTemplatePreview(created.id);
    } catch (ex: any) {
      alert(ex.message || "上传模板失败");
    }
  };

  const saveRemotePreviewToLocal = async () => {
    if (!preview || preview.source_type === "local_template") return;
    setSavingImport(true);
    try {
      const created = await apiFetch<CodeTemplateItem>("/api/v1/templates/import-source", {
        method: "POST",
        body: JSON.stringify({
          source_type: preview.source_type,
          source_ref: preview.source_ref,
          endpoint: preview.endpoint || driveSession || null,
          name: (preview.filename || "imported").replace(/\.[^.]+$/, ""),
        }),
      });
      refetchTemplates();
      qc.invalidateQueries({ queryKey: ["templates"] });
      alert(`已保存到本地模板库：${created.name}`);
    } catch (ex: any) {
      alert(ex.message || "保存失败");
    } finally {
      setSavingImport(false);
    }
  };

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

  const loadPreview = async (
    sourceType: "github" | "drive_url" | "drive_mount",
    sourceRef: string,
    ep?: string
  ) => {
    setLoadingPrev(true);
    setPreviewErr("");
    try {
      const data = await apiFetch("/api/v1/sources/preview", {
        method: "POST",
        body: JSON.stringify({ source_type: sourceType, source_ref: sourceRef, endpoint: ep || null }),
      });
      setPreview(data);
      applyPreviewParams(data);
    } catch (e: any) {
      setPreviewErr(e.message);
    } finally {
      setLoadingPrev(false);
    }
  };

  const openPublishModal = (tpl: CodeTemplateItem) => {
    setPublishTpl(tpl);
    setPublishMode("drive_api");
    setPubFilename(tpl.filename.replace(/\.(py|sh|bash|txt)$/i, ".ipynb"));
    setPubForceNew(false);
    setPublishErr("");
    setPublishResult(null);
    if (!pubAccId && accounts.length > 0) setPubAccId(accounts[0].id);
    if (!pubEndpoint && sessions.length > 0) setPubEndpoint(sessions[0].endpoint);
    setPublishOpen(true);
  };

  const handlePublishColab = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!publishTpl) return;
    setPublishing(true);
    setPublishErr("");
    setPublishResult(null);
    try {
      if (publishMode === "drive_api") {
        const res = await apiFetch(`/api/v1/templates/${encodeURIComponent(publishTpl.id)}/publish-colab`, {
          method: "POST",
          body: JSON.stringify({
            google_account_id: pubAccId,
            folder_name: pubFolder.trim(),
            filename: pubFilename.trim() || null,
            force_new: pubForceNew,
          }),
        });
        setPublishResult({ mode: "drive_api", ...res });
        refetchTemplates();
        qc.invalidateQueries({ queryKey: ["templates"] });
        if (preview?.source_type === "local_template" && preview?.template_id === publishTpl.id) {
          void loadLocalTemplatePreview(publishTpl.id);
        }
        // Keep publishTpl colab_links in sync inside modal
        setPublishTpl((prev) =>
          prev
            ? {
                ...prev,
                colab_links: {
                  ...(prev.colab_links || {}),
                  [res.account_id]: res,
                },
              }
            : prev
        );
      } else {
        const res = await apiFetch(`/api/v1/templates/${encodeURIComponent(publishTpl.id)}/save-mounted-drive`, {
          method: "POST",
          body: JSON.stringify({
            endpoint: pubEndpoint,
            dir_path: pubMountedDir.trim() || "content/drive/MyDrive/Colab Notebooks",
            filename: pubFilename.trim() || null,
          }),
        });
        setPublishResult({ mode: "mounted_drive", ...res });
      }
    } catch (ex: any) {
      setPublishErr(ex.message || "创建 Colab 笔记本失败");
    } finally {
      setPublishing(false);
    }
  };

  const handleReuseRun = async (forceSnipe = false) => {
    if (!preview) return;
    setReuseErr("");
    setReuseNotice("");
    let parsedParams: Record<string, any> = {};
    try {
      parsedParams = paramsJson.trim() ? JSON.parse(paramsJson) : {};
    } catch {
      setReuseErr("参数 JSON 格式不正确");
      return;
    }
    const useSnipe = targetMode === "new" && (forceSnipe || reuseAutoSnipe);
    setLaunching(true);
    try {
      const setupScriptType = setupRef.trim()
        ? setupRef.trim().startsWith("http")
          ? "github"
          : preview.source_type === "local_template"
          ? "drive_mount"
          : preview.source_type
        : null;

      if (useSnipe) {
        const accList = reuseSnipeAccIds.length > 0 ? reuseSnipeAccIds : newAccId ? [newAccId] : [];
        if (accList.length === 0) {
          setReuseErr("请至少选择一个候选 Google 账号");
          return;
        }
        const accelList = [newGpu];
        if (reuseFallbackGpu && reuseFallbackGpu !== newGpu) {
          accelList.push(reuseFallbackGpu);
        }
        const task = await apiFetch("/api/v1/snipe-tasks", {
          method: "POST",
          body: JSON.stringify({
            name: `模板抢卡 · ${preview.name || preview.filename || "job"}`,
            account_ids: accList,
            accelerators: accelList,
            group_name: newGroup || "jobs",
            tags: ["reuse", "snipe", preview.kind],
            interval_sec: Number(reuseIntervalSec) || 45,
            max_wait_min: Number(reuseMaxWaitMin) || 120,
            auto_job: {
              source_type: preview.source_type,
              source_ref: preview.source_ref,
              source_endpoint: preview.endpoint || driveSession || null,
              setup_script_type: setupScriptType,
              setup_script_ref: setupRef.trim() || null,
              parameters: parsedParams,
            },
          }),
        });
        qc.invalidateQueries({ queryKey: ["snipe-tasks"] });
        setReuseNotice(`已加入后台自动抢卡队列（${accelList.join(" → ")}，任务 ${task.id.slice(0, 8)}），抢到后将自动启动并执行模板。`);
      } else {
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
            setup_script_type: setupScriptType,
            setup_script_ref: setupRef.trim() || null,
            parameters: parsedParams,
          }),
        });
        qc.invalidateQueries({ queryKey: ["jobs"] });
        qc.invalidateQueries({ queryKey: ["sessions"] });
        setReuseNotice("模板任务已派发执行！");
      }
    } catch (e: any) {
      setReuseErr(e.message || "派发失败");
    } finally {
      setLaunching(false);
    }
  };

  return (
    <div className="space-y-5">
      <div className="flex flex-wrap items-start justify-between gap-3">
        <div>
          <h1 className="text-xl font-bold">模板库与一键复用（本地 Notebook / GitHub / Drive）</h1>
          <p className="text-xs text-slate-500 dark:text-slate-400">
            支持本机持久化保存 `.ipynb` Notebook、`.py`、`.sh` 模板（可手动编写、上传、从 GitHub/Drive 导入或通过 AI MCP 创建），一键派发到会话运行或在「在线执行」中直接填充
          </p>
        </div>
        <div className="flex flex-wrap gap-2">
          <Button size="sm" onClick={() => openCreateModal("notebook")}>
            <Plus className="h-3.5 w-3.5" /> 新建模板
          </Button>
          <label className="inline-flex cursor-pointer items-center gap-1.5 rounded-lg border border-slate-300 bg-white px-2.5 py-1.5 text-xs font-medium text-slate-700 hover:bg-slate-50 dark:border-slate-700 dark:bg-slate-800 dark:text-slate-200 dark:hover:bg-slate-700">
            <Upload className="h-3.5 w-3.5" /> 上传 .ipynb/.py/.sh
            <input
              type="file"
              accept=".ipynb,.py,.sh,.bash,.txt"
              className="hidden"
              onChange={(e) => {
                void uploadLocalTemplate(e.target.files);
                e.target.value = "";
              }}
            />
          </label>
        </div>
      </div>

      {/* Mode Switcher */}
      <div className="flex flex-wrap gap-2">
        <Button
          size="sm"
          variant={mode === "local_template" ? "primary" : "secondary"}
          onClick={() => setMode("local_template")}
        >
          <BookOpen className="h-3.5 w-3.5" /> 本地模板库 ({templates.length})
        </Button>
        <Button
          size="sm"
          variant={mode === "drive_mount" ? "primary" : "secondary"}
          onClick={() => setMode("drive_mount")}
        >
          <HardDrive className="h-3.5 w-3.5" /> 已挂载 Google Drive 目录
        </Button>
        <Button
          size="sm"
          variant={mode === "github" ? "primary" : "secondary"}
          onClick={() => setMode("github")}
        >
          <GitBranch className="h-3.5 w-3.5" /> GitHub 仓库浏览
        </Button>
        <Button
          size="sm"
          variant={mode === "drive_url" ? "primary" : "secondary"}
          onClick={() => setMode("drive_url")}
        >
          <Link2 className="h-3.5 w-3.5" /> GitHub / Drive 直链粘贴
        </Button>
      </div>

      <div className="grid gap-4 lg:grid-cols-12">
        {/* Left: Source Explorer */}
        <Card className="space-y-3 lg:col-span-4">
          {mode === "local_template" && (
            <>
              <div className="flex gap-1.5">
                <div className="relative flex-1">
                  <Search className="pointer-events-none absolute left-2 top-1/2 h-3.5 w-3.5 -translate-y-1/2 text-slate-400" />
                  <input
                    value={tplSearch}
                    onChange={(e) => setTplSearch(e.target.value)}
                    placeholder="搜索本地模板名称/标签..."
                    className="w-full rounded border border-slate-700 bg-slate-950 py-1.5 pl-7 pr-2 text-xs text-white"
                  />
                </div>
                <select
                  value={tplKindFilter}
                  onChange={(e) => setTplKindFilter(e.target.value)}
                  className="rounded border border-slate-700 bg-slate-950 px-2 py-1.5 text-xs text-white"
                >
                  <option value="">全部</option>
                  <option value="notebook">Notebook</option>
                  <option value="python">Python</option>
                  <option value="shell">Shell</option>
                </select>
              </div>

              <div className="max-h-[420px] space-y-1.5 overflow-y-auto pr-0.5 text-xs">
                {templates.map((tpl) => {
                  const selected = preview?.source_type === "local_template" && preview?.source_ref === tpl.id;
                  return (
                    <div
                      key={tpl.id}
                      onClick={() => void loadLocalTemplatePreview(tpl.id)}
                      className={`group cursor-pointer rounded-lg border p-2.5 transition ${
                        selected
                          ? "border-indigo-500 bg-indigo-500/15"
                          : "border-slate-800 bg-slate-950/60 hover:border-slate-700"
                      }`}
                    >
                      <div className="flex items-start justify-between gap-2">
                        <div className="min-w-0">
                          <div className="flex items-center gap-1.5 font-semibold text-slate-100">
                            <FileCode2 className="h-3.5 w-3.5 shrink-0 text-indigo-400" />
                            <span className="truncate">{tpl.name}</span>
                          </div>
                          <div className="mt-0.5 truncate font-mono text-[10px] text-slate-400">
                            {tpl.filename}
                            {tpl.cell_count ? ` · ${tpl.cell_count} cells` : ""}
                          </div>
                        </div>
                        <div className="flex shrink-0 items-center gap-1">
                          <Badge tone={tpl.kind === "notebook" ? "indigo" : tpl.kind === "shell" ? "amber" : "sky"}>
                            {tpl.kind}
                          </Badge>
                          {tpl.source_origin === "mcp" && <Badge tone="emerald">MCP</Badge>}
                        </div>
                      </div>
                      {tpl.description && (
                        <p className="mt-1 line-clamp-2 text-[11px] text-slate-400">{tpl.description}</p>
                      )}
                      {tpl.colab_links && Object.keys(tpl.colab_links).length > 0 && (
                        <div className="mt-1.5 flex flex-wrap gap-1" onClick={(e) => e.stopPropagation()}>
                          {Object.values(tpl.colab_links).map((link: ColabNotebookLink) => (
                            <a
                              key={link.account_id}
                              href={link.colab_url}
                              target="_blank"
                              rel="noreferrer"
                              title={`打开 Colab 笔记本 (${link.account_email} · ${link.folder_name || "MyDrive"})`}
                              className="inline-flex items-center gap-1 rounded bg-emerald-500/15 px-1.5 py-0.5 text-[10px] font-medium text-emerald-300 hover:bg-emerald-500/25"
                            >
                              <ExternalLink className="h-2.5 w-2.5" />
                              Colab ({link.account_email.split("@")[0]})
                            </a>
                          ))}
                        </div>
                      )}
                      <div className="mt-2 flex items-center justify-between gap-1">
                        <div className="flex flex-wrap gap-1">
                          {(tpl.tags || []).slice(0, 3).map((tg) => (
                            <span key={tg} className="rounded bg-slate-800 px-1.5 py-0.5 text-[10px] text-slate-300">
                              #{tg}
                            </span>
                          ))}
                        </div>
                        <div className="flex gap-1 opacity-80 group-hover:opacity-100" onClick={(e) => e.stopPropagation()}>
                          <button
                            type="button"
                            onClick={() => openPublishModal(tpl)}
                            title="创建/同步到 Google Colab 笔记本"
                            className="rounded p-1 text-slate-400 hover:bg-slate-800 hover:text-emerald-300 cursor-pointer"
                          >
                            <CloudUpload className="h-3.5 w-3.5" />
                          </button>
                          <a
                            href={`/api/v1/templates/${encodeURIComponent(tpl.id)}/download?as_notebook=true`}
                            title="下载为 .ipynb 笔记本"
                            className="rounded p-1 text-slate-400 hover:bg-slate-800 hover:text-sky-300"
                          >
                            <Download className="h-3.5 w-3.5" />
                          </a>
                          <button
                            type="button"
                            onClick={() => void openEditModal(tpl.id)}
                            title="编辑模板"
                            className="rounded p-1 text-slate-400 hover:bg-slate-800 hover:text-indigo-300 cursor-pointer"
                          >
                            <Edit3 className="h-3.5 w-3.5" />
                          </button>
                          <button
                            type="button"
                            onClick={async () => {
                              if (!window.confirm(`确认删除模板 "${tpl.name}"？`)) return;
                              await apiFetch(`/api/v1/templates/${encodeURIComponent(tpl.id)}`, { method: "DELETE" });
                              if (selected) setPreview(null);
                              refetchTemplates();
                              qc.invalidateQueries({ queryKey: ["templates"] });
                            }}
                            title="删除模板"
                            className="rounded p-1 text-slate-400 hover:bg-slate-800 hover:text-rose-400 cursor-pointer"
                          >
                            <Trash2 className="h-3.5 w-3.5" />
                          </button>
                        </div>
                      </div>
                    </div>
                  );
                })}
                {templates.length === 0 && (
                  <div className="rounded-lg border border-dashed border-slate-700 p-6 text-center text-slate-500">
                    暂无本地模板。点击右上角「新建模板」、上传 `.ipynb`/`.py`/`.sh` 文件，或让 AI 通过 MCP `create_template` 自动创建。
                  </div>
                )}
              </div>
            </>
          )}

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
                      onClick={() =>
                        browseDrive(drivePath.split("/").slice(0, -1).join("/") || "content/drive/MyDrive")
                      }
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
                  loadPreview(
                    directUrl.includes("drive.google.com") || directUrl.includes("/drive/") ? "drive_url" : "github",
                    directUrl
                  )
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
          <div className="flex flex-wrap items-center justify-between gap-2">
            <h2 className="text-sm font-semibold">实时内容预览</h2>
            {preview && (
              <div className="flex flex-wrap items-center gap-1.5">
                <Badge tone="indigo">{preview.kind}</Badge>
                <Badge>{preview.filename}</Badge>
                {preview.source_type === "local_template" ? (
                  <>
                    <Button
                      size="sm"
                      onClick={() => {
                        const found = templates.find((t) => t.id === preview.template_id);
                        openPublishModal(
                          found || {
                            id: preview.template_id,
                            name: preview.name || preview.filename,
                            description: preview.description || "",
                            kind: preview.kind,
                            filename: preview.filename,
                            tags: [],
                            default_parameters: preview.default_parameters || {},
                            colab_links: preview.colab_links || {},
                            source_origin: "manual",
                            size: preview.size || 0,
                          }
                        );
                      }}
                    >
                      <CloudUpload className="h-3.5 w-3.5" /> 创建/同步到 Colab
                    </Button>
                    <a
                      href={`/api/v1/templates/${encodeURIComponent(preview.template_id)}/download?as_notebook=true`}
                      className="inline-flex items-center gap-1 rounded-lg border border-slate-300 bg-white px-2.5 py-1.5 text-xs font-medium text-slate-700 hover:bg-slate-50 dark:border-slate-700 dark:bg-slate-800 dark:text-slate-200 dark:hover:bg-slate-700"
                    >
                      <Download className="h-3 w-3" /> 下载 .ipynb
                    </a>
                    <Button size="sm" variant="secondary" onClick={() => void openEditModal(preview.template_id)}>
                      <Edit3 className="h-3 w-3" /> 编辑
                    </Button>
                  </>
                ) : (
                  <Button
                    size="sm"
                    variant="secondary"
                    disabled={savingImport}
                    onClick={saveRemotePreviewToLocal}
                  >
                    <BookmarkPlus className="h-3.5 w-3.5" /> {savingImport ? "保存中..." : "存为本地模板"}
                  </Button>
                )}
              </div>
            )}
          </div>
          {preview?.source_type === "local_template" &&
            preview.colab_links &&
            Object.keys(preview.colab_links).length > 0 && (
              <div className="flex flex-wrap items-center gap-2 rounded-lg border border-emerald-500/30 bg-emerald-500/10 px-3 py-2 text-xs">
                <span className="font-medium text-emerald-300">已创建的 Colab 笔记本：</span>
                {(Object.values(preview.colab_links) as ColabNotebookLink[]).map((link) => (
                  <a
                    key={link.account_id}
                    href={link.colab_url}
                    target="_blank"
                    rel="noreferrer"
                    className="inline-flex items-center gap-1 rounded bg-emerald-600/30 px-2 py-0.5 text-emerald-200 hover:bg-emerald-600/50"
                  >
                    <ExternalLink className="h-3 w-3" />
                    {link.filename} ({link.account_email})
                  </a>
                ))}
              </div>
            )}
          {!preview ? (
            <div className="flex h-80 items-center justify-center text-xs text-slate-500">
              从左侧选择本地模板、Notebook 或外部脚本即时预览
            </div>
          ) : preview.notebook ? (
            <div className="max-h-[460px] space-y-2.5 overflow-y-auto pr-1">
              {preview.notebook.cells.map((c: any) => (
                <div key={c.index} className="rounded-lg border border-slate-800 bg-slate-950 p-2.5">
                  <div className="mb-1 text-[10px] uppercase text-slate-500">
                    Cell #{c.index + 1} · {c.cell_type}
                  </div>
                  <pre className="overflow-x-auto font-mono text-xs text-slate-200 whitespace-pre-wrap">
                    {c.source}
                  </pre>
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
            <Button
              size="sm"
              variant={targetMode === "existing" ? "primary" : "secondary"}
              onClick={() => setTargetMode("existing")}
            >
              现有会话运行
            </Button>
            <Button
              size="sm"
              variant={targetMode === "new" ? "primary" : "secondary"}
              onClick={() => setTargetMode("new")}
            >
              新建会话运行
            </Button>
          </div>

          {targetMode === "new" ? (
            <div className="space-y-2">
              <label className="flex items-center gap-2 rounded-lg border border-indigo-500/30 bg-indigo-500/10 px-2.5 py-2 text-indigo-200 cursor-pointer">
                <input
                  type="checkbox"
                  checked={reuseAutoSnipe}
                  onChange={(e) => setReuseAutoSnipe(e.target.checked)}
                />
                <Zap className="h-3.5 w-3.5 text-amber-400" />
                <span>库存不足自动排队抢卡（抢到后自动跑模板）</span>
              </label>

              {reuseAutoSnipe ? (
                <div className="space-y-2 rounded-lg border border-slate-800 bg-slate-950/60 p-2">
                  <div>
                    <label className="mb-1 block text-[11px] text-slate-400">候选 Google 账号（可多选轮询）</label>
                    <div className="max-h-24 space-y-1 overflow-y-auto">
                      {accounts.map((a) => (
                        <label key={a.id} className="flex items-center gap-1.5 text-[11px] text-slate-200">
                          <input
                            type="checkbox"
                            checked={reuseSnipeAccIds.includes(a.id)}
                            onChange={(e) =>
                              setReuseSnipeAccIds((prev) =>
                                e.target.checked ? [...prev, a.id] : prev.filter((id) => id !== a.id)
                              )
                            }
                          />
                          <span className="truncate">{a.email}</span>
                        </label>
                      ))}
                    </div>
                  </div>
                  <div className="grid grid-cols-2 gap-2">
                    <div>
                      <label className="mb-1 block text-[11px] text-slate-400">首选硬件</label>
                      <select
                        value={newGpu}
                        onChange={(e) => setNewGpu(e.target.value)}
                        className="w-full rounded border border-slate-700 bg-slate-950 px-2 py-1.5 text-white"
                      >
                        <option value="T4">T4</option>
                        <option value="L4">L4</option>
                        <option value="G4">G4</option>
                        <option value="A100">A100</option>
                        <option value="H100">H100</option>
                        <option value="V5E1">TPU v5e-1</option>
                        <option value="NONE">CPU</option>
                      </select>
                    </div>
                    <div>
                      <label className="mb-1 block text-[11px] text-slate-400">备选硬件（可选）</label>
                      <select
                        value={reuseFallbackGpu}
                        onChange={(e) => setReuseFallbackGpu(e.target.value)}
                        className="w-full rounded border border-slate-700 bg-slate-950 px-2 py-1.5 text-white"
                      >
                        <option value="">仅盯首选</option>
                        <option value="T4">T4</option>
                        <option value="L4">L4</option>
                        <option value="G4">G4</option>
                        <option value="A100">A100</option>
                        <option value="V5E1">TPU v5e-1</option>
                      </select>
                    </div>
                  </div>
                  <div className="grid grid-cols-2 gap-2">
                    <div>
                      <label className="mb-1 block text-[11px] text-slate-400">间隔秒数（≥15）</label>
                      <input
                        type="number"
                        min={1}
                        max={3600}
                        value={reuseIntervalSec}
                        onChange={(e) => setReuseIntervalSec(Number(e.target.value))}
                        className="w-full rounded border border-slate-700 bg-slate-950 px-2 py-1 text-white"
                      />
                    </div>
                    <div>
                      <label className="mb-1 block text-[11px] text-slate-400">最长等待（分）</label>
                      <input
                        type="number"
                        min={1}
                        max={1440}
                        value={reuseMaxWaitMin}
                        onChange={(e) => setReuseMaxWaitMin(Number(e.target.value))}
                        className="w-full rounded border border-slate-700 bg-slate-950 px-2 py-1 text-white"
                      />
                    </div>
                  </div>
                </div>
              ) : (
                <>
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
                        <option value="G4">G4</option>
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
                </>
              )}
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

          {reuseErr && (
            <div className="space-y-2 rounded-lg bg-rose-500/15 p-2.5 text-rose-300">
              <div>{reuseErr}</div>
              {targetMode === "new" &&
                !reuseAutoSnipe &&
                /503|outcome=2|out of|429|配额|capacity|restricted/i.test(reuseErr) && (
                  <Button
                    size="sm"
                    variant="secondary"
                    className="w-full"
                    onClick={() => {
                      setReuseAutoSnipe(true);
                      if (newAccId && !reuseSnipeAccIds.includes(newAccId)) {
                        setReuseSnipeAccIds([newAccId]);
                      }
                      void handleReuseRun(true);
                    }}
                  >
                    <Zap className="h-3.5 w-3.5 text-amber-400" /> 转入后台自动抢卡并运行
                  </Button>
                )}
            </div>
          )}

          {reuseNotice && (
            <div className="space-y-1 rounded-lg bg-emerald-500/15 p-2.5 text-emerald-300">
              <div>{reuseNotice}</div>
              {reuseAutoSnipe && (
                <Link to="/sessions" className="inline-block text-indigo-300 underline">
                  前往会话中心查看抢卡进度 →
                </Link>
              )}
            </div>
          )}

          <Button className="w-full" disabled={!preview || launching} onClick={() => void handleReuseRun(false)}>
            {targetMode === "new" && reuseAutoSnipe ? (
              <>
                <Zap className="h-4 w-4" /> {launching ? "提交队列中..." : "加入自动抢卡并运行"}
              </>
            ) : (
              <>
                <Play className="h-4 w-4" /> {launching ? "派发中..." : "一键复用并运行"}
              </>
            )}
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
                  <td className="max-w-xs truncate p-2 font-mono text-[11px]" title={j.source_ref}>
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

      {/* Publish Template to Google Colab Notebook Modal */}
      <Modal
        open={publishOpen}
        title={`创建 / 同步为 Google Colab 笔记本 · ${publishTpl?.name || ""}`}
        onClose={() => setPublishOpen(false)}
        maxWidth="max-w-xl"
      >
        {publishTpl && (
          <form onSubmit={handlePublishColab} className="space-y-4 text-xs">
            <div className="flex flex-wrap gap-2">
              <Button
                type="button"
                size="sm"
                variant={publishMode === "drive_api" ? "primary" : "secondary"}
                onClick={() => {
                  setPublishMode("drive_api");
                  setPublishErr("");
                  setPublishResult(null);
                }}
              >
                <CloudUpload className="h-3.5 w-3.5" /> 直连 Drive API（免开机，推荐）
              </Button>
              <Button
                type="button"
                size="sm"
                variant={publishMode === "mounted_drive" ? "primary" : "secondary"}
                onClick={() => {
                  setPublishMode("mounted_drive");
                  setPublishErr("");
                  setPublishResult(null);
                }}
              >
                <HardDrive className="h-3.5 w-3.5" /> 写入已挂载 Drive 目录
              </Button>
            </div>

            {publishMode === "drive_api" ? (
              <div className="space-y-3">
                <p className="text-slate-400">
                  无需开启 GPU/CPU 实例，直接通过该账号的 Google Drive 权限创建一个原生 Colab 笔记本（.ipynb）。下次在 Colab 官网或本面板点击直链即可直接打开，修改模板后可一键覆盖同步。
                </p>
                <div>
                  <label className="mb-1 block text-slate-400">目标 Google 账号</label>
                  <select
                    value={pubAccId}
                    onChange={(e) => setPubAccId(e.target.value)}
                    required
                    className="w-full rounded border border-slate-700 bg-slate-950 px-2.5 py-2 text-white"
                  >
                    {accounts.map((a) => {
                      const hasLink = Boolean(publishTpl.colab_links?.[a.id]);
                      return (
                        <option key={a.id} value={a.id}>
                          {a.email} {hasLink ? "（已关联 Colab 笔记本，默认覆盖同步）" : ""}
                        </option>
                      );
                    })}
                  </select>
                </div>

                {pubAccId && publishTpl.colab_links?.[pubAccId] && (
                  <div className="flex flex-wrap items-center justify-between gap-2 rounded-lg border border-emerald-500/30 bg-emerald-500/10 p-2.5">
                    <div className="min-w-0">
                      <div className="font-medium text-emerald-300">该账号已有对应 Colab 笔记本</div>
                      <div className="truncate font-mono text-[11px] text-slate-300">
                        {publishTpl.colab_links[pubAccId].filename} · 目录:{" "}
                        {publishTpl.colab_links[pubAccId].folder_name || "MyDrive 根目录"}
                      </div>
                    </div>
                    <a
                      href={publishTpl.colab_links[pubAccId].colab_url}
                      target="_blank"
                      rel="noreferrer"
                      className="inline-flex items-center gap-1 rounded bg-emerald-600 px-2.5 py-1 font-medium text-white hover:bg-emerald-500"
                    >
                      <ExternalLink className="h-3 w-3" /> 打开 Colab
                    </a>
                  </div>
                )}

                <div className="grid gap-3 sm:grid-cols-2">
                  <div>
                    <label className="mb-1 block text-slate-400">Drive 文件夹名（留空=根目录）</label>
                    <input
                      value={pubFolder}
                      onChange={(e) => setPubFolder(e.target.value)}
                      placeholder="Colab Hub"
                      className="w-full rounded border border-slate-700 bg-slate-950 px-2.5 py-1.5 text-white"
                    />
                    <p className="mt-1 text-[10px] text-slate-500">
                      默认使用专属目录 Colab Hub，避免与原有 Colab Notebooks 重名冲突
                    </p>
                  </div>
                  <div>
                    <label className="mb-1 block text-slate-400">笔记本文件名（自动补 .ipynb）</label>
                    <input
                      value={pubFilename}
                      onChange={(e) => setPubFilename(e.target.value)}
                      placeholder="workflow.ipynb"
                      className="w-full rounded border border-slate-700 bg-slate-950 px-2.5 py-1.5 font-mono text-white"
                    />
                  </div>
                </div>

                {pubAccId && publishTpl.colab_links?.[pubAccId] && (
                  <label className="flex items-center gap-2 text-slate-300">
                    <input
                      type="checkbox"
                      checked={pubForceNew}
                      onChange={(e) => setPubForceNew(e.target.checked)}
                    />
                    新建一份独立副本（不勾选则直接更新原 Colab 笔记本内容）
                  </label>
                )}
              </div>
            ) : (
              <div className="space-y-3">
                <p className="text-slate-400">
                  将模板转换成标准 .ipynb 并写入已挂载 Google Drive 的运行中会话目录（默认直接写入原生的 MyDrive/Colab Notebooks）。
                </p>
                <div>
                  <label className="mb-1 block text-slate-400">已挂载 Drive 的活跃会话</label>
                  <select
                    value={pubEndpoint}
                    onChange={(e) => setPubEndpoint(e.target.value)}
                    required
                    className="w-full rounded border border-slate-700 bg-slate-950 px-2.5 py-2 text-white"
                  >
                    {sessions.length === 0 && <option value="">当前无运行中会话</option>}
                    {sessions.map((s) => (
                      <option key={s.endpoint} value={s.endpoint}>
                        {s.alias} ({s.endpoint} · {s.account_email})
                      </option>
                    ))}
                  </select>
                </div>
                <div className="grid gap-3 sm:grid-cols-2">
                  <div>
                    <label className="mb-1 block text-slate-400">Drive 目标目录</label>
                    <input
                      value={pubMountedDir}
                      onChange={(e) => setPubMountedDir(e.target.value)}
                      className="w-full rounded border border-slate-700 bg-slate-950 px-2.5 py-1.5 font-mono text-white"
                    />
                  </div>
                  <div>
                    <label className="mb-1 block text-slate-400">笔记本文件名</label>
                    <input
                      value={pubFilename}
                      onChange={(e) => setPubFilename(e.target.value)}
                      placeholder="workflow.ipynb"
                      className="w-full rounded border border-slate-700 bg-slate-950 px-2.5 py-1.5 font-mono text-white"
                    />
                  </div>
                </div>
              </div>
            )}

            {publishErr && (
              <div className="space-y-2 rounded-lg bg-rose-500/15 p-3 text-rose-300">
                <div>{publishErr}</div>
                <div className="flex flex-wrap gap-2">
                  {publishMode === "drive_api" && sessions.length > 0 && (
                    <Button
                      type="button"
                      size="sm"
                      variant="secondary"
                      onClick={() => {
                        setPublishMode("mounted_drive");
                        setPublishErr("");
                      }}
                    >
                      改用「写入已挂载 Drive」
                    </Button>
                  )}
                  <a
                    href={`/api/v1/templates/${encodeURIComponent(publishTpl.id)}/download?as_notebook=true`}
                    className="inline-flex items-center gap-1 rounded-lg border border-slate-600 bg-slate-800 px-2.5 py-1.5 text-xs text-slate-200 hover:bg-slate-700"
                  >
                    <Download className="h-3.5 w-3.5" /> 下载 .ipynb 手动上传
                  </a>
                </div>
              </div>
            )}

            {publishResult && (
              <div className="space-y-2 rounded-lg border border-emerald-500/30 bg-emerald-500/10 p-3 text-emerald-200">
                {publishResult.mode === "drive_api" ? (
                  <>
                    <div className="font-semibold">
                      {publishResult.updated ? "已同步更新 Colab 笔记本！" : "已成功创建 Google Colab 笔记本！"}
                    </div>
                    <div className="break-all font-mono text-[11px] text-slate-300">{publishResult.colab_url}</div>
                    <div className="flex flex-wrap gap-2 pt-1">
                      <a
                        href={publishResult.colab_url}
                        target="_blank"
                        rel="noreferrer"
                        className="inline-flex items-center gap-1 rounded-lg bg-emerald-600 px-3 py-1.5 font-medium text-white hover:bg-emerald-500"
                      >
                        <ExternalLink className="h-3.5 w-3.5" /> 立即在 Colab 打开
                      </a>
                      <Button
                        type="button"
                        size="sm"
                        variant="secondary"
                        onClick={() => {
                          void navigator.clipboard?.writeText(publishResult.colab_url);
                        }}
                      >
                        <Copy className="h-3.5 w-3.5" /> 复制链接
                      </Button>
                    </div>
                  </>
                ) : (
                  <>
                    <div className="font-semibold">已写入已挂载的 Google Drive！</div>
                    <div className="font-mono text-[11px] text-slate-300">/{publishResult.path}</div>
                    <a
                      href={publishResult.colab_home_url || "https://colab.research.google.com/"}
                      target="_blank"
                      rel="noreferrer"
                      className="inline-flex items-center gap-1 text-emerald-300 underline"
                    >
                      <ExternalLink className="h-3.5 w-3.5" /> 打开 Google Colab 官网查看
                    </a>
                  </>
                )}
              </div>
            )}

            <div className="flex items-center justify-between pt-1">
              <a
                href={`/api/v1/templates/${encodeURIComponent(publishTpl.id)}/download?as_notebook=true`}
                className="inline-flex items-center gap-1 text-sky-400 hover:underline"
              >
                <Download className="h-3.5 w-3.5" /> 仅下载 .ipynb 文件
              </a>
              <div className="flex gap-2">
                <Button type="button" size="sm" variant="secondary" onClick={() => setPublishOpen(false)}>
                  关闭
                </Button>
                <Button
                  type="submit"
                  size="sm"
                  disabled={
                    publishing ||
                    (publishMode === "drive_api" ? !pubAccId : !pubEndpoint)
                  }
                >
                  {publishing
                    ? "处理中..."
                    : publishMode === "drive_api"
                    ? pubAccId && publishTpl.colab_links?.[pubAccId] && !pubForceNew
                      ? "同步更新 Colab 笔记本"
                      : "创建到 Google Colab"
                    : "写入到已挂载 Drive"}
                </Button>
              </div>
            </div>
          </form>
        )}
      </Modal>

      {/* Create / Edit Local Template Modal */}
      <Modal
        open={editorOpen}
        title={editingId ? "编辑本地模板" : "新建本地模板（Notebook / Python / Shell）"}
        onClose={() => setEditorOpen(false)}
        maxWidth="max-w-3xl"
      >
        <form onSubmit={saveTemplate} className="space-y-3 text-xs">
          <div className="grid gap-2 sm:grid-cols-3">
            <div className="sm:col-span-2">
              <label className="mb-1 block text-slate-400">模板名称</label>
              <input
                value={tplName}
                onChange={(e) => setTplName(e.target.value)}
                required
                placeholder="例如：ComfyUI 一键启动 / LoRA 训练"
                className="w-full rounded border border-slate-700 bg-slate-950 px-2.5 py-1.5 text-white"
              />
            </div>
            <div>
              <label className="mb-1 block text-slate-400">模板类型</label>
              <select
                value={tplKind}
                onChange={(e) => setTplKind(e.target.value as TemplateKind)}
                className="w-full rounded border border-slate-700 bg-slate-950 px-2.5 py-1.5 text-white"
              >
                <option value="notebook">Notebook (.ipynb 多 Cell)</option>
                <option value="python">Python 脚本 (.py)</option>
                <option value="shell">Shell 脚本 (.sh)</option>
              </select>
            </div>
          </div>

          <div className="grid gap-2 sm:grid-cols-3">
            <div>
              <label className="mb-1 block text-slate-400">文件名（可选，自动补后缀）</label>
              <input
                value={tplFilename}
                onChange={(e) => setTplFilename(e.target.value)}
                placeholder={tplKind === "notebook" ? "workflow.ipynb" : tplKind === "shell" ? "start.sh" : "run.py"}
                className="w-full rounded border border-slate-700 bg-slate-950 px-2.5 py-1.5 font-mono text-white"
              />
            </div>
            <div>
              <label className="mb-1 block text-slate-400">标签（逗号分隔）</label>
              <input
                value={tplTags}
                onChange={(e) => setTplTags(e.target.value)}
                placeholder="comfyui, gpu, startup"
                className="w-full rounded border border-slate-700 bg-slate-950 px-2.5 py-1.5 text-white"
              />
            </div>
            <div>
              <label className="mb-1 block text-slate-400">说明（可选）</label>
              <input
                value={tplDesc}
                onChange={(e) => setTplDesc(e.target.value)}
                placeholder="简要说明用途"
                className="w-full rounded border border-slate-700 bg-slate-950 px-2.5 py-1.5 text-white"
              />
            </div>
          </div>

          {tplKind === "notebook" ? (
            <div className="space-y-2">
              <div className="flex items-center justify-between">
                <label className="text-slate-400">Notebook Cells（按顺序保存为标准 .ipynb）</label>
                <div className="flex gap-1.5">
                  <Button
                    type="button"
                    size="sm"
                    variant="secondary"
                    onClick={() => setTplCells((prev) => [...prev, { cell_type: "code", source: "" }])}
                  >
                    + Code Cell
                  </Button>
                  <Button
                    type="button"
                    size="sm"
                    variant="secondary"
                    onClick={() => setTplCells((prev) => [...prev, { cell_type: "markdown", source: "" }])}
                  >
                    + Markdown Cell
                  </Button>
                </div>
              </div>
              <div className="max-h-80 space-y-2 overflow-y-auto pr-1">
                {tplCells.map((cell, idx) => (
                  <div key={idx} className="rounded-lg border border-slate-800 bg-slate-950 p-2 space-y-1.5">
                    <div className="flex items-center justify-between">
                      <div className="flex items-center gap-2">
                        <span className="font-mono text-[11px] text-slate-400">Cell #{idx + 1}</span>
                        <select
                          value={cell.cell_type}
                          onChange={(e) => {
                            const val = e.target.value as "code" | "markdown";
                            setTplCells((prev) =>
                              prev.map((c, i) => (i === idx ? { ...c, cell_type: val } : c))
                            );
                          }}
                          className="rounded border border-slate-700 bg-slate-900 px-1.5 py-0.5 text-[11px] text-white"
                        >
                          <option value="code">code</option>
                          <option value="markdown">markdown</option>
                        </select>
                      </div>
                      {tplCells.length > 1 && (
                        <button
                          type="button"
                          onClick={() => setTplCells((prev) => prev.filter((_, i) => i !== idx))}
                          className="text-rose-400 hover:underline cursor-pointer"
                        >
                          删除 Cell
                        </button>
                      )}
                    </div>
                    <textarea
                      value={cell.source}
                      onChange={(e) => {
                        const val = e.target.value;
                        setTplCells((prev) => prev.map((c, i) => (i === idx ? { ...c, source: val } : c)));
                      }}
                      rows={4}
                      placeholder={cell.cell_type === "markdown" ? "# 标题 / 说明" : "print('hello colab')"}
                      className="w-full rounded border border-slate-800 bg-slate-900/70 p-2 font-mono text-xs text-slate-100 focus:border-indigo-500 focus:outline-none"
                    />
                  </div>
                ))}
              </div>
            </div>
          ) : (
            <div>
              <label className="mb-1 block text-slate-400">脚本代码内容</label>
              <textarea
                value={tplContent}
                onChange={(e) => setTplContent(e.target.value)}
                rows={14}
                className="w-full rounded-lg border border-slate-700 bg-slate-950 p-3 font-mono text-xs text-slate-100 focus:border-indigo-500 focus:outline-none"
              />
            </div>
          )}

          <div className="flex justify-end gap-2 pt-1">
            <Button type="button" size="sm" variant="secondary" onClick={() => setEditorOpen(false)}>
              取消
            </Button>
            <Button type="submit" size="sm" disabled={savingTpl || !tplName.trim()}>
              {savingTpl ? "保存中..." : "保存模板"}
            </Button>
          </div>
        </form>
      </Modal>
    </div>
  );
}
