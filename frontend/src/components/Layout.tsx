import React, { useEffect, useState } from "react";
import { NavLink, Outlet, useNavigate } from "react-router-dom";
import {
  Activity,
  Bell,
  Cloud,
  Cpu,
  FileCode2,
  Globe,
  LayoutDashboard,
  LogOut,
  Menu,
  Moon,
  Network,
  RefreshCw,
  ScrollText,
  Settings,
  Sun,
  X,
} from "lucide-react";
import { useQueryClient } from "@tanstack/react-query";
import { apiFetch, buildWsUrl, User } from "../api/client";
import { useUi } from "../i18n";
import { Badge, Button } from "./UiKit";

export function Layout({
  user,
  demoMode,
  onLogout,
}: {
  user: User;
  demoMode: boolean;
  onLogout: () => void;
}) {
  const { lang, setLang, theme, toggleTheme, t } = useUi();
  const qc = useQueryClient();
  const navigate = useNavigate();
  const [wsLive, setWsLive] = useState(false);
  const [mobileOpen, setMobileOpen] = useState(false);
  const [refreshing, setRefreshing] = useState(false);

  useEffect(() => {
    let ws: WebSocket | null = null;
    let timer: number | undefined;
    let alive = true;

    const connect = () => {
      if (!alive) return;
      ws = new WebSocket(buildWsUrl("/ws/events"));
      ws.onopen = () => setWsLive(true);
      ws.onmessage = (ev) => {
        try {
          const msg = JSON.parse(ev.data);
          if (msg.type === "telemetry.update") {
            qc.invalidateQueries({ queryKey: ["overview"] });
            qc.invalidateQueries({ queryKey: ["sessions"] });
            qc.invalidateQueries({ queryKey: ["accounts"] });
          } else if (msg.type === "job.update") {
            qc.invalidateQueries({ queryKey: ["jobs"] });
          } else if (msg.type === "snipe.update") {
            qc.invalidateQueries({ queryKey: ["snipe-tasks"] });
            qc.invalidateQueries({ queryKey: ["sessions"] });
            qc.invalidateQueries({ queryKey: ["jobs"] });
            qc.invalidateQueries({ queryKey: ["overview"] });
          }
        } catch {
          // ignore
        }
      };
      ws.onclose = () => {
        setWsLive(false);
        if (alive) {
          timer = window.setTimeout(connect, 4000);
        }
      };
    };

    connect();
    return () => {
      alive = false;
      if (timer) window.clearTimeout(timer);
      ws?.close();
    };
  }, [qc]);

  const handleGlobalRefresh = async () => {
    setRefreshing(true);
    try {
      await apiFetch("/api/v1/accounts/refresh", { method: "POST" });
      await qc.invalidateQueries();
    } finally {
      setRefreshing(false);
    }
  };

  const handleLogout = async () => {
    await apiFetch("/api/v1/auth/logout", { method: "POST" }).catch(() => {});
    onLogout();
    navigate("/login");
  };

  const navItems = [
    { to: "/", label: t("dashboard"), icon: LayoutDashboard, end: true },
    { to: "/sessions", label: t("sessions"), icon: Cpu },
    { to: "/sources", label: t("sources"), icon: FileCode2 },
    { to: "/accounts", label: t("accounts"), icon: Cloud },
    { to: "/forwards", label: t("forwards"), icon: Network },
    { to: "/webhooks", label: t("webhooks"), icon: Bell },
    { to: "/audit", label: t("audit"), icon: ScrollText },
    { to: "/settings", label: t("settings"), icon: Settings },
  ];

  const SidebarContent = (
    <div className="flex h-full flex-col">
      <div className="flex items-center gap-2.5 border-b border-slate-200 px-4 py-4 dark:border-slate-800">
        <div className="flex h-9 w-9 items-center justify-center rounded-xl bg-gradient-to-br from-indigo-500 to-violet-600 text-white shadow-md">
          <Activity className="h-5 w-5" />
        </div>
        <div>
          <div className="text-sm font-bold tracking-tight text-slate-900 dark:text-white">Colab Hub</div>
          <div className="text-[11px] text-slate-500 dark:text-slate-400">VPS Control Plane</div>
        </div>
      </div>

      <nav className="flex-1 space-y-1 overflow-y-auto p-3">
        {navItems.map((item) => {
          const Icon = item.icon;
          return (
            <NavLink
              key={item.to}
              to={item.to}
              end={item.end}
              onClick={() => setMobileOpen(false)}
              className={({ isActive }) =>
                `flex items-center gap-2.5 rounded-lg px-3 py-2 text-sm font-medium transition ${
                  isActive
                    ? "bg-indigo-600 text-white shadow-sm"
                    : "text-slate-600 hover:bg-slate-100 hover:text-slate-900 dark:text-slate-300 dark:hover:bg-slate-800 dark:hover:text-white"
                }`
              }
            >
              <Icon className="h-4 w-4 shrink-0" />
              <span>{item.label}</span>
            </NavLink>
          );
        })}
      </nav>

      <div className="border-t border-slate-200 p-3 dark:border-slate-800">
        <div className="flex items-center justify-between rounded-lg bg-slate-100 px-3 py-2 dark:bg-slate-800/70">
          <div className="min-w-0">
            <div className="truncate text-xs font-semibold text-slate-900 dark:text-white">
              {user.display_name || user.username}
            </div>
            <div className="text-[11px] text-slate-500 dark:text-slate-400">
              {user.role === "admin" ? "Administrator" : "User"}
            </div>
          </div>
          <button
            onClick={handleLogout}
            title={t("logout")}
            className="rounded-md p-1.5 text-slate-500 hover:bg-slate-200 hover:text-rose-600 dark:text-slate-400 dark:hover:bg-slate-700 dark:hover:text-rose-400"
          >
            <LogOut className="h-4 w-4" />
          </button>
        </div>
      </div>
    </div>
  );

  return (
    <div className="flex min-h-screen bg-slate-50 text-slate-900 dark:bg-slate-950 dark:text-slate-100">
      {/* Desktop Sidebar */}
      <aside className="hidden w-60 shrink-0 border-r border-slate-200 bg-white dark:border-slate-800 dark:bg-slate-900 lg:block">
        {SidebarContent}
      </aside>

      {/* Mobile Drawer */}
      {mobileOpen && (
        <div className="fixed inset-0 z-50 flex lg:hidden">
          <div className="w-64 bg-white shadow-2xl dark:bg-slate-900">{SidebarContent}</div>
          <div className="flex-1 bg-black/50" onClick={() => setMobileOpen(false)} />
        </div>
      )}

      {/* Main Content */}
      <div className="flex min-w-0 flex-1 flex-col">
        <header className="sticky top-0 z-30 flex h-14 items-center justify-between border-b border-slate-200 bg-white/90 px-4 backdrop-blur-md dark:border-slate-800 dark:bg-slate-950/85">
          <div className="flex items-center gap-2.5">
            <button
              onClick={() => setMobileOpen((v) => !v)}
              className="rounded-lg p-1.5 text-slate-500 hover:bg-slate-100 dark:hover:bg-slate-800 lg:hidden"
            >
              {mobileOpen ? <X className="h-5 w-5" /> : <Menu className="h-5 w-5" />}
            </button>
            <Badge tone={wsLive ? "emerald" : "amber"}>
              <span className={`h-1.5 w-1.5 rounded-full ${wsLive ? "bg-emerald-500" : "bg-amber-500"}`} />
              {wsLive ? t("wsConnected") : t("wsOffline")}
            </Badge>
            {demoMode && <Badge tone="indigo">{t("demoMode")}</Badge>}
          </div>

          <div className="flex items-center gap-2">
            <Button size="sm" variant="secondary" onClick={handleGlobalRefresh} disabled={refreshing}>
              <RefreshCw className={`h-3.5 w-3.5 ${refreshing ? "animate-spin" : ""}`} />
              <span className="hidden sm:inline">{t("refresh")}</span>
            </Button>
            <Button
              size="sm"
              variant="ghost"
              onClick={() => setLang(lang === "zh" ? "en" : "zh")}
              title="Switch Language"
            >
              <Globe className="h-4 w-4" />
              <span>{lang === "zh" ? "中" : "EN"}</span>
            </Button>
            <Button size="sm" variant="ghost" onClick={toggleTheme} title="Toggle Theme">
              {theme === "dark" ? <Sun className="h-4 w-4" /> : <Moon className="h-4 w-4" />}
            </Button>
          </div>
        </header>

        <main className="mx-auto w-full max-w-7xl flex-1 p-4 sm:p-6">
          <Outlet />
        </main>
      </div>
    </div>
  );
}
