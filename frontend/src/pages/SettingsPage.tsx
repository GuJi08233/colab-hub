import React, { useEffect, useState } from "react";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { Copy, Key, Plus, Shield, Trash2, Users } from "lucide-react";
import { apiFetch, User } from "../api/client";
import { Badge, Button, Card, Modal } from "../components/UiKit";

export function SettingsPage({ currentUser }: { currentUser: User }) {
  const qc = useQueryClient();
  const isAdmin = currentUser.role === "admin";
  const [subTab, setSubTab] = useState<"profile" | "users" | "system">("profile");

  // Password form
  const [oldPw, setOldPw] = useState("");
  const [newPw, setNewPw] = useState("");

  // API key form
  const [keyName, setKeyName] = useState("");
  const [createdKey, setCreatedKey] = useState("");
  const { data: apiKeys = [] } = useQuery<any[]>({
    queryKey: ["api-keys"],
    queryFn: () => apiFetch("/api/v1/auth/api-keys"),
  });

  // Users (admin)
  const [userModal, setUserModal] = useState(false);
  const [uName, setUName] = useState("");
  const [uDisplay, setUDisplay] = useState("");
  const [uPass, setUPass] = useState("");
  const [uRole, setURole] = useState<"user" | "admin">("user");
  const { data: users = [] } = useQuery<User[]>({
    queryKey: ["users"],
    queryFn: () => apiFetch("/api/v1/users"),
    enabled: isAdmin && subTab === "users",
  });

  // Global settings (admin)
  const { data: sysSettings } = useQuery<any>({
    queryKey: ["settings"],
    queryFn: () => apiFetch("/api/v1/settings"),
    enabled: subTab === "system",
  });
  const [cfg, setCfg] = useState<any>(null);
  const [ghPat, setGhPat] = useState("");

  useEffect(() => {
    if (sysSettings && !cfg) setCfg(sysSettings);
  }, [sysSettings, cfg]);

  const mcpSnippet = JSON.stringify(
    {
      mcpServers: {
        "colab-hub": {
          type: "streamable-http",
          url: `${window.location.origin}/mcp/`,
          headers: {
            Authorization: `Bearer ${createdKey || "ch_YOUR_API_KEY"}`,
          },
        },
      },
    },
    null,
    2
  );

  return (
    <div className="space-y-5">
      <div>
        <h1 className="text-xl font-bold">系统设置、API Key 与用户管理</h1>
        <p className="text-xs text-slate-500 dark:text-slate-400">
          签发 REST API / MCP 密钥、管理面板用户角色及配置全局默认成本护栏
        </p>
      </div>

      <div className="flex gap-2">
        <Button size="sm" variant={subTab === "profile" ? "primary" : "secondary"} onClick={() => setSubTab("profile")}>
          <Key className="h-3.5 w-3.5" /> 个人安全与 MCP Key
        </Button>
        {isAdmin && (
          <>
            <Button size="sm" variant={subTab === "users" ? "primary" : "secondary"} onClick={() => setSubTab("users")}>
              <Users className="h-3.5 w-3.5" /> 用户管理 (RBAC)
            </Button>
            <Button size="sm" variant={subTab === "system" ? "primary" : "secondary"} onClick={() => setSubTab("system")}>
              <Shield className="h-3.5 w-3.5" /> 全局护栏与 GitHub PAT
            </Button>
          </>
        )}
      </div>

      {/* PROFILE & API KEYS */}
      {subTab === "profile" && (
        <div className="grid gap-4 lg:grid-cols-2">
          <Card className="space-y-3 text-xs">
            <h2 className="text-sm font-semibold">Personal API Keys（REST API 与 MCP 鉴权）</h2>
            <div className="flex gap-2">
              <input
                value={keyName}
                onChange={(e) => setKeyName(e.target.value)}
                placeholder="密钥用途（如 Antigravity / CI）"
                className="flex-1 rounded border border-slate-700 bg-slate-950 px-2.5 py-1.5 text-white"
              />
              <Button
                size="sm"
                onClick={async () => {
                  if (!keyName.trim()) return;
                  const res = await apiFetch<any>("/api/v1/auth/api-keys", {
                    method: "POST",
                    body: JSON.stringify({ name: keyName, scopes: ["read", "write", "mcp"] }),
                  });
                  setCreatedKey(res.raw_key);
                  setKeyName("");
                  qc.invalidateQueries({ queryKey: ["api-keys"] });
                }}
              >
                <Plus className="h-3.5 w-3.5" /> 生成密钥
              </Button>
            </div>

            {createdKey && (
              <div className="rounded-lg border border-emerald-500/40 bg-emerald-500/10 p-3">
                <div className="mb-1 font-semibold text-emerald-300">新密钥仅显示这一次，请立即复制保存：</div>
                <div className="flex items-center justify-between gap-2 font-mono text-emerald-200">
                  <span className="break-all">{createdKey}</span>
                  <Button size="sm" variant="secondary" onClick={() => navigator.clipboard.writeText(createdKey)}>
                    <Copy className="h-3.5 w-3.5" />
                  </Button>
                </div>
              </div>
            )}

            <div className="space-y-2">
              {apiKeys.map((k) => (
                <div
                  key={k.id}
                  className="flex items-center justify-between rounded border border-slate-800 bg-slate-950/60 px-3 py-2"
                >
                  <div>
                    <div className="font-semibold">{k.name}</div>
                    <div className="font-mono text-[11px] text-slate-400">
                      {k.key_prefix}*** · scopes: {(k.scopes || []).join(", ")}
                    </div>
                  </div>
                  <Button
                    size="sm"
                    variant="ghost"
                    onClick={async () => {
                      await apiFetch(`/api/v1/auth/api-keys/${k.id}`, { method: "DELETE" });
                      qc.invalidateQueries({ queryKey: ["api-keys"] });
                    }}
                  >
                    <Trash2 className="h-3.5 w-3.5 text-rose-500" />
                  </Button>
                </div>
              ))}
            </div>
          </Card>

          <div className="space-y-4">
            <Card className="space-y-2 text-xs">
              <div className="flex items-center justify-between">
                <h2 className="text-sm font-semibold">远程 MCP 接入配置（Streamable HTTP）</h2>
                <Button size="sm" variant="secondary" onClick={() => navigator.clipboard.writeText(mcpSnippet)}>
                  <Copy className="h-3.5 w-3.5" /> 复制配置
                </Button>
              </div>
              <pre className="overflow-x-auto rounded-lg bg-slate-950 p-3 font-mono text-[11px] text-indigo-300">
                {mcpSnippet}
              </pre>
              <div className="text-slate-400">
                REST OpenAPI 文档地址：{" "}
                <a href="/api/docs" target="_blank" rel="noreferrer" className="text-indigo-400 underline">
                  {window.location.origin}/api/docs
                </a>
              </div>
            </Card>

            <Card className="space-y-3 text-xs">
              <h2 className="text-sm font-semibold">修改登录密码</h2>
              <div className="grid gap-2 sm:grid-cols-2">
                <input
                  type="password"
                  value={oldPw}
                  onChange={(e) => setOldPw(e.target.value)}
                  placeholder="当前密码"
                  className="rounded border border-slate-700 bg-slate-950 px-2.5 py-1.5 text-white"
                />
                <input
                  type="password"
                  value={newPw}
                  onChange={(e) => setNewPw(e.target.value)}
                  placeholder="新密码（至少 8 位）"
                  className="rounded border border-slate-700 bg-slate-950 px-2.5 py-1.5 text-white"
                />
              </div>
              <Button
                size="sm"
                onClick={async () => {
                  try {
                    await apiFetch("/api/v1/auth/change-password", {
                      method: "POST",
                      body: JSON.stringify({ old_password: oldPw, new_password: newPw }),
                    });
                    setOldPw("");
                    setNewPw("");
                    alert("密码修改成功");
                  } catch (e: any) {
                    alert(e.message);
                  }
                }}
              >
                更新密码
              </Button>
            </Card>
          </div>
        </div>
      )}

      {/* ADMIN USERS */}
      {subTab === "users" && isAdmin && (
        <Card className="space-y-3">
          <div className="flex items-center justify-between">
            <h2 className="text-sm font-semibold">面板用户列表</h2>
            <Button size="sm" onClick={() => setUserModal(true)}>
              <Plus className="h-3.5 w-3.5" /> 新建用户
            </Button>
          </div>
          <table className="w-full text-left text-xs">
            <thead className="border-b border-slate-800 text-slate-400">
              <tr>
                <th className="p-2">用户名</th>
                <th className="p-2">显示名</th>
                <th className="p-2">角色</th>
                <th className="p-2">状态</th>
                <th className="p-2 text-right">操作</th>
              </tr>
            </thead>
            <tbody className="divide-y divide-slate-800/70">
              {users.map((u) => (
                <tr key={u.id}>
                  <td className="p-2 font-mono">{u.username}</td>
                  <td className="p-2">{u.display_name}</td>
                  <td className="p-2">
                    <Badge tone={u.role === "admin" ? "indigo" : "slate"}>{u.role}</Badge>
                  </td>
                  <td className="p-2">
                    <Badge tone={u.is_active ? "emerald" : "rose"}>{u.is_active ? "启用" : "禁用"}</Badge>
                  </td>
                  <td className="p-2 text-right">
                    <div className="inline-flex gap-1">
                      <Button
                        size="sm"
                        variant="secondary"
                        onClick={async () => {
                          await apiFetch(`/api/v1/users/${u.id}`, {
                            method: "PATCH",
                            body: JSON.stringify({ is_active: !u.is_active }),
                          });
                          qc.invalidateQueries({ queryKey: ["users"] });
                        }}
                      >
                        {u.is_active ? "禁用" : "启用"}
                      </Button>
                      {u.id !== currentUser.id && (
                        <Button
                          size="sm"
                          variant="ghost"
                          onClick={async () => {
                            if (!window.confirm(`确认删除用户 ${u.username}？`)) return;
                            await apiFetch(`/api/v1/users/${u.id}`, { method: "DELETE" });
                            qc.invalidateQueries({ queryKey: ["users"] });
                          }}
                        >
                          <Trash2 className="h-3.5 w-3.5 text-rose-500" />
                        </Button>
                      )}
                    </div>
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </Card>
      )}

      {/* SYSTEM GUARDRAILS */}
      {subTab === "system" && isAdmin && cfg && (
        <Card className="max-w-2xl space-y-4 text-xs">
          <div className="grid gap-3 sm:grid-cols-2">
            <div>
              <label className="mb-1 block text-slate-400">活跃期轮询间隔（秒）</label>
              <input
                type="number"
                value={cfg.poll_interval_active_sec}
                onChange={(e) => setCfg({ ...cfg, poll_interval_active_sec: Number(e.target.value) })}
                className="w-full rounded border border-slate-700 bg-slate-950 px-2.5 py-1.5 text-white"
              />
            </div>
            <div>
              <label className="mb-1 block text-slate-400">空闲期轮询间隔（秒）</label>
              <input
                type="number"
                value={cfg.poll_interval_idle_sec}
                onChange={(e) => setCfg({ ...cfg, poll_interval_idle_sec: Number(e.target.value) })}
                className="w-full rounded border border-slate-700 bg-slate-950 px-2.5 py-1.5 text-white"
              />
            </div>
            <div>
              <label className="mb-1 block text-slate-400">默认闲置停机（分钟）</label>
              <input
                type="number"
                value={cfg.default_auto_stop_idle_min}
                onChange={(e) => setCfg({ ...cfg, default_auto_stop_idle_min: Number(e.target.value) })}
                className="w-full rounded border border-slate-700 bg-slate-950 px-2.5 py-1.5 text-white"
              />
            </div>
            <div>
              <label className="mb-1 block text-slate-400">默认最长运行（分钟）</label>
              <input
                type="number"
                value={cfg.default_max_runtime_min}
                onChange={(e) => setCfg({ ...cfg, default_max_runtime_min: Number(e.target.value) })}
                className="w-full rounded border border-slate-700 bg-slate-950 px-2.5 py-1.5 text-white"
              />
            </div>
            <div>
              <label className="mb-1 block text-slate-400">单账号最大并发会话数</label>
              <input
                type="number"
                value={cfg.max_concurrent_sessions_per_account}
                onChange={(e) => setCfg({ ...cfg, max_concurrent_sessions_per_account: Number(e.target.value) })}
                className="w-full rounded border border-slate-700 bg-slate-950 px-2.5 py-1.5 text-white"
              />
            </div>
            <div>
              <label className="mb-1 block text-slate-400">
                GitHub PAT（私有仓库读取，{cfg.github_pat_configured ? "已配置" : "未配置"}）
              </label>
              <input
                type="password"
                value={ghPat}
                onChange={(e) => setGhPat(e.target.value)}
                placeholder="留空保持不变"
                className="w-full rounded border border-slate-700 bg-slate-950 px-2.5 py-1.5 text-white"
              />
            </div>
          </div>

          <label className="flex items-center gap-2 text-slate-300">
            <input
              type="checkbox"
              checked={cfg.inject_vm_watchdog}
              onChange={(e) => setCfg({ ...cfg, inject_vm_watchdog: e.target.checked })}
            />
            新建会话时自动向 Colab VM 注入独立看门狗（VPS 断线时仍能按时自动停机）
          </label>

          <Button
            onClick={async () => {
              const payload = { ...cfg, github_pat: ghPat ? ghPat : null };
              const updated = await apiFetch("/api/v1/settings", {
                method: "PUT",
                body: JSON.stringify(payload),
              });
              setCfg(updated);
              setGhPat("");
              alert("全局配置已保存");
            }}
          >
            保存全局配置
          </Button>
        </Card>
      )}

      {/* Create User Modal */}
      <Modal open={userModal} title="管理员新建用户" onClose={() => setUserModal(false)}>
        <form
          className="space-y-3 text-xs"
          onSubmit={async (e) => {
            e.preventDefault();
            await apiFetch("/api/v1/users", {
              method: "POST",
              body: JSON.stringify({ username: uName, display_name: uDisplay, password: uPass, role: uRole }),
            });
            setUserModal(false);
            setUName("");
            setUDisplay("");
            setUPass("");
            qc.invalidateQueries({ queryKey: ["users"] });
          }}
        >
          <div>
            <label className="mb-1 block text-slate-400">用户名</label>
            <input
              value={uName}
              onChange={(e) => setUName(e.target.value)}
              required
              className="w-full rounded border border-slate-700 bg-slate-950 px-2.5 py-1.5 text-white"
            />
          </div>
          <div>
            <label className="mb-1 block text-slate-400">显示名称</label>
            <input
              value={uDisplay}
              onChange={(e) => setUDisplay(e.target.value)}
              className="w-full rounded border border-slate-700 bg-slate-950 px-2.5 py-1.5 text-white"
            />
          </div>
          <div>
            <label className="mb-1 block text-slate-400">初始密码（至少 8 位）</label>
            <input
              type="password"
              value={uPass}
              onChange={(e) => setUPass(e.target.value)}
              required
              className="w-full rounded border border-slate-700 bg-slate-950 px-2.5 py-1.5 text-white"
            />
          </div>
          <div>
            <label className="mb-1 block text-slate-400">角色</label>
            <select
              value={uRole}
              onChange={(e) => setURole(e.target.value as any)}
              className="w-full rounded border border-slate-700 bg-slate-950 px-2.5 py-1.5 text-white"
            >
              <option value="user">普通用户 (user)</option>
              <option value="admin">管理员 (admin)</option>
            </select>
          </div>
          <div className="flex justify-end gap-2 pt-2">
            <Button type="button" variant="secondary" onClick={() => setUserModal(false)}>
              取消
            </Button>
            <Button type="submit">创建用户</Button>
          </div>
        </form>
      </Modal>
    </div>
  );
}
