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
    termTabLabel: "终端",
    termNewTab: "新建终端",
    termCloseTab: "关闭标签",
    termConnected: "已连接",
    termConnecting: "连接中",
    termReconnecting: "重连中",
    termClosed: "已断开",
    termAuthDenied: "认证或写权限不足，请重新登录后再试",
    termDisconnected: "连接已断开 — 点击“重连”恢复会话",
    termTmuxKeep: "tmux 保持",
    termTmuxTip: "开启后会话运行在远端 tmux 中，断线重连不丢任务",
    termMouseWheel: "滚轮回滚",
    termMouseSelect: "自由选字",
    termTmuxMouseTip: "切换 tmux 鼠标模式：开启时滚轮可直接回看历史（按住 Shift 拖选复制）；关闭时直接拖选文本",
    termTmuxMouseOnToast: "已开启 tmux 滚轮回滚（Shift+拖动可原生选字）",
    termTmuxMouseOffToast: "已切换为自由选字模式（滚屏请用 Ctrl+B [）",
    termAutoReconnect: "自动重连",
    termAutoReconnectTip: "网络波动断线时自动指数退避重连，保留终端历史输出",
    termZoomOut: "缩小字号 (Ctrl+-)",
    termZoomReset: "重置字号 (Ctrl+0)",
    termZoomIn: "放大字号 (Ctrl+=)",
    termSearch: "搜索",
    termSearchPlaceholder: "搜索终端输出...",
    termMatchCase: "区分大小写",
    termWholeWord: "全字匹配",
    termRegex: "正则表达式",
    termQuickKeys: "快捷控制键栏",
    termExport: "导出日志",
    termExported: "已导出终端日志",
    termClear: "清屏",
    termReconnect: "重连",
    termFullscreen: "全屏",
    termExitFullscreen: "退出全屏",
    termCopy: "复制",
    termCopied: "已复制到剪贴板",
    termPaste: "粘贴",
    termPasteBlocked: "浏览器限制读取剪贴板，请直接按 Ctrl+V 粘贴",
    termSelectAll: "全选",
    termScrollBottom: "回到底部",
    termNewOutput: "有新输出 · 回到底部",
    termTmuxScroll: "tmux 滚屏",
    termTmuxExitScroll: "退出滚屏",
    termHintTmuxMouse: "提示：鼠标滚轮可直接回看 tmux 历史，按住 Shift 拖选复制；Ctrl+F 搜索，选中按 Ctrl+C 复制",
    termHintShortcuts: "提示：Ctrl+F 搜索，选中文本按 Ctrl+C 复制 / 未选中发 SIGINT，Ctrl+V 粘贴，Ctrl+± 缩放字号",
    termDragResize: "拖动调整终端高度，双击恢复默认",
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
    termTabLabel: "Shell",
    termNewTab: "New Tab",
    termCloseTab: "Close Tab",
    termConnected: "Connected",
    termConnecting: "Connecting",
    termReconnecting: "Reconnecting",
    termClosed: "Closed",
    termAuthDenied: "Authentication or write permission required",
    termDisconnected: "Disconnected — click Reconnect to resume",
    termTmuxKeep: "tmux keep",
    termTmuxTip: "Run inside remote tmux so processes survive disconnects",
    termMouseWheel: "Wheel Scroll",
    termMouseSelect: "Select Mode",
    termTmuxMouseTip: "Toggle tmux mouse mode: Wheel Scroll enables scrollback (hold Shift to select); Select Mode enables native browser selection",
    termTmuxMouseOnToast: "tmux wheel scroll enabled (hold Shift to select)",
    termTmuxMouseOffToast: "Native selection enabled (use Ctrl+B [ to scroll tmux)",
    termAutoReconnect: "Auto-reconnect",
    termAutoReconnectTip: "Automatically reconnect with backoff while keeping scrollback",
    termZoomOut: "Decrease font size (Ctrl+-)",
    termZoomReset: "Reset font size (Ctrl+0)",
    termZoomIn: "Increase font size (Ctrl+=)",
    termSearch: "Find",
    termSearchPlaceholder: "Find in terminal...",
    termMatchCase: "Match Case",
    termWholeWord: "Whole Word",
    termRegex: "Use Regular Expression",
    termQuickKeys: "Quick keys bar",
    termExport: "Export log",
    termExported: "Terminal log exported",
    termClear: "Clear",
    termReconnect: "Reconnect",
    termFullscreen: "Fullscreen",
    termExitFullscreen: "Exit fullscreen",
    termCopy: "Copy",
    termCopied: "Copied to clipboard",
    termPaste: "Paste",
    termPasteBlocked: "Clipboard read blocked — press Ctrl+V directly",
    termSelectAll: "Select All",
    termScrollBottom: "Scroll to bottom",
    termNewOutput: "New output · Jump to bottom",
    termTmuxScroll: "tmux scroll",
    termTmuxExitScroll: "Exit scroll",
    termHintTmuxMouse: "Tip: Scroll wheel navigates tmux history; hold Shift to select; Ctrl+F find; Ctrl+C copies selection",
    termHintShortcuts: "Tip: Ctrl+F find, Ctrl+C copies selection (or sends SIGINT), Ctrl+V paste, Ctrl+± zoom",
    termDragResize: "Drag to resize terminal height, double-click to reset",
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
