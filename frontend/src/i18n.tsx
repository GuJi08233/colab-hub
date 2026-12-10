import React, { createContext, useContext, useEffect, useState } from "react";

export type Lang = "zh" | "en";
export type Theme = "dark" | "light";

const DICT: Record<Lang, Record<string, string>> = {
  zh: {
    appTitle: "Colab Hub",
    dashboard: "总览监控",
    sessions: "会话中心",
    sources: "模板复用",
    accounts: "Google 账号",
    forwards: "端口转发",
    webhooks: "Webhook 通知",
    audit: "操作审计",
    settings: "系统与用户",
    refresh: "刷新",
    logout: "退出登录",
    newSession: "新建会话",
    stop: "停止",
    stopAll: "批量停止",
    activeSessions: "活跃会话",
    totalBalance: "总算力余额",
    burnRate: "总消耗速率",
    spendSummary: "今日 / 7天 / 30天",
    orphanAlert: "检测到未托管的孤儿/浏览器会话，仍在持续扣费！",
    demoMode: "演示模式",
    wsConnected: "实时连接",
    wsOffline: "重连中",
    terminal: "网页终端",
    execCode: "在线执行",
    files: "远程文件",
    liveLogs: "实时日志",
    processes: "进程管理",
    telemetry: "遥测与护栏",
    save: "保存",
    cancel: "取消",
    create: "创建",
    delete: "删除",
    loading: "加载中...",
    noData: "暂无数据",
  },
  en: {
    appTitle: "Colab Hub",
    dashboard: "Overview",
    sessions: "Sessions",
    sources: "Source Reuse",
    accounts: "Google Accounts",
    forwards: "Port Forwards",
    webhooks: "Webhooks",
    audit: "Audit Logs",
    settings: "Settings & Users",
    refresh: "Refresh",
    logout: "Sign Out",
    newSession: "New Session",
    stop: "Stop",
    stopAll: "Bulk Stop",
    activeSessions: "Active Sessions",
    totalBalance: "Total Balance",
    burnRate: "Burn Rate",
    spendSummary: "Today / 7d / 30d",
    orphanAlert: "Unmanaged / browser-opened runtime detected — still billing!",
    demoMode: "DEMO MODE",
    wsConnected: "Live",
    wsOffline: "Reconnecting",
    terminal: "Web Terminal",
    execCode: "Run Code",
    files: "Files",
    liveLogs: "Live Logs",
    processes: "Processes",
    telemetry: "Telemetry & Guards",
    save: "Save",
    cancel: "Cancel",
    create: "Create",
    delete: "Delete",
    loading: "Loading...",
    noData: "No data",
  },
};

interface UiContextVal {
  lang: Lang;
  setLang: (l: Lang) => void;
  theme: Theme;
  toggleTheme: () => void;
  t: (k: string) => string;
}

const UiContext = createContext<UiContextVal>({
  lang: "zh",
  setLang: () => {},
  theme: "dark",
  toggleTheme: () => {},
  t: (k) => k,
});

export function UiProvider({ children }: { children: React.ReactNode }) {
  const [lang, setLangState] = useState<Lang>(() => (localStorage.getItem("ch_lang") as Lang) || "zh");
  const [theme, setThemeState] = useState<Theme>(() => (localStorage.getItem("ch_theme") as Theme) || "dark");

  useEffect(() => {
    const html = document.documentElement;
    if (theme === "dark") {
      html.classList.add("dark");
    } else {
      html.classList.remove("dark");
    }
    localStorage.setItem("ch_theme", theme);
  }, [theme]);

  const setLang = (l: Lang) => {
    setLangState(l);
    localStorage.setItem("ch_lang", l);
  };

  const toggleTheme = () => setThemeState((prev) => (prev === "dark" ? "light" : "dark"));
  const t = (k: string) => DICT[lang][k] ?? DICT.zh[k] ?? k;

  return <UiContext.Provider value={{ lang, setLang, theme, toggleTheme, t }}>{children}</UiContext.Provider>;
}

export function useUi() {
  return useContext(UiContext);
}
