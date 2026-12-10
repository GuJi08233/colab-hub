import React, { useCallback, useEffect, useRef, useState } from "react";
import { Terminal, type ITheme } from "@xterm/xterm";
import { FitAddon } from "@xterm/addon-fit";
import { WebLinksAddon } from "@xterm/addon-web-links";
import { SearchAddon, type ISearchOptions } from "@xterm/addon-search";
import { Unicode11Addon } from "@xterm/addon-unicode11";
import { ClipboardAddon, type IClipboardProvider } from "@xterm/addon-clipboard";
import { WebglAddon } from "@xterm/addon-webgl";
import {
  ArrowDown,
  Check,
  ChevronDown,
  ChevronUp,
  ClipboardCopy,
  ClipboardPaste,
  Download,
  Keyboard,
  Maximize2,
  Minimize2,
  Mouse,
  Plus,
  RefreshCw,
  Search,
  Terminal as TermIcon,
  Trash2,
  X,
  ZoomIn,
  ZoomOut,
} from "lucide-react";
import { buildWsUrl } from "../api/client";
import { useUi } from "../i18n";
import { Badge, Button } from "./UiKit";

type ConnState = "connecting" | "connected" | "reconnecting" | "closed";

interface TerminalTab {
  id: string;
  title: string;
  tmuxSession: string;
}

interface ContextMenuState {
  x: number;
  y: number;
}

const FONT_SIZE_KEY = "ch_term_font_size";
const HEIGHT_KEY = "ch_term_height";
const DEFAULT_FONT_SIZE = 13;
const MIN_FONT_SIZE = 10;
const MAX_FONT_SIZE = 22;
const DEFAULT_HEIGHT = 540;
const MIN_HEIGHT = 300;
const MAX_TABS = 6;
const PING_INTERVAL_MS = 25000;
const PONG_TIMEOUT_MS = 10000;
const MAX_AUTO_RECONNECT = 5;

const TERMINAL_THEME: ITheme = {
  background: "#0b1120",
  foreground: "#e2e8f0",
  cursor: "#818cf8",
  cursorAccent: "#0b1120",
  selectionBackground: "rgba(99, 102, 241, 0.38)",
  selectionForeground: "#f8fafc",
  selectionInactiveBackground: "rgba(99, 102, 241, 0.22)",
  black: "#1e293b",
  red: "#f87171",
  green: "#4ade80",
  yellow: "#facc15",
  blue: "#60a5fa",
  magenta: "#c084fc",
  cyan: "#22d3ee",
  white: "#cbd5e1",
  brightBlack: "#64748b",
  brightRed: "#fca5a5",
  brightGreen: "#86efac",
  brightYellow: "#fde047",
  brightBlue: "#93c5fd",
  brightMagenta: "#d8b4fe",
  brightCyan: "#67e8f9",
  brightWhite: "#f8fafc",
};

const SEARCH_DECORATIONS: NonNullable<ISearchOptions["decorations"]> = {
  matchBackground: "#854d0e",
  matchBorder: "#ca8a04",
  matchOverviewRuler: "#eab308",
  activeMatchBackground: "#6366f1",
  activeMatchBorder: "#a5b4fc",
  activeMatchColorOverviewRuler: "#818cf8",
};

function clampCols(cols: number): number {
  if (!Number.isFinite(cols)) return 120;
  return Math.max(20, Math.min(500, Math.floor(cols)));
}

function clampRows(rows: number): number {
  if (!Number.isFinite(rows)) return 32;
  return Math.max(8, Math.min(200, Math.floor(rows)));
}

function loadStoredNumber(key: string, fallback: number, min: number, max: number): number {
  try {
    const raw = window.localStorage.getItem(key);
    if (!raw) return fallback;
    const parsed = Number(raw);
    if (!Number.isFinite(parsed)) return fallback;
    return Math.max(min, Math.min(max, Math.round(parsed)));
  } catch {
    return fallback;
  }
}

async function copyTextToClipboard(text: string): Promise<boolean> {
  if (!text) return false;
  if (navigator.clipboard?.writeText) {
    try {
      await navigator.clipboard.writeText(text);
      return true;
    } catch {
      // Fallback below for non-HTTPS origins or restricted permissions
    }
  }
  try {
    const ta = document.createElement("textarea");
    ta.value = text;
    ta.setAttribute("readonly", "true");
    ta.style.position = "fixed";
    ta.style.left = "-9999px";
    ta.style.top = "0";
    document.body.appendChild(ta);
    ta.focus();
    ta.select();
    const ok = document.execCommand("copy");
    document.body.removeChild(ta);
    return ok;
  } catch {
    return false;
  }
}

async function readTextFromClipboard(): Promise<string | null> {
  if (!navigator.clipboard?.readText) return null;
  try {
    return await navigator.clipboard.readText();
  } catch {
    return null;
  }
}

interface TerminalPaneProps {
  endpoint: string;
  tab: TerminalTab;
  active: boolean;
  fullscreen: boolean;
  onToggleFullscreen: () => void;
  height: number;
  onHeightChange: (h: number) => void;
  fontSize: number;
  onFontSizeChange: (size: number) => void;
  onStateChange: (tabId: string, state: ConnState) => void;
}

function TerminalPane({
  endpoint,
  tab,
  active,
  fullscreen,
  onToggleFullscreen,
  height,
  onHeightChange,
  fontSize,
  onFontSizeChange,
  onStateChange,
}: TerminalPaneProps) {
  const { t } = useUi();

  const containerRef = useRef<HTMLDivElement | null>(null);
  const searchInputRef = useRef<HTMLInputElement | null>(null);

  const termRef = useRef<Terminal | null>(null);
  const fitAddonRef = useRef<FitAddon | null>(null);
  const searchAddonRef = useRef<SearchAddon | null>(null);
  const webglAddonRef = useRef<WebglAddon | null>(null);
  const wsRef = useRef<WebSocket | null>(null);

  const lastSentSizeRef = useRef<{ cols: number; rows: number }>({ cols: 0, rows: 0 });
  const resizeTimerRef = useRef<number | null>(null);
  const pingTimerRef = useRef<number | null>(null);
  const pongTimerRef = useRef<number | null>(null);
  const reconnectTimerRef = useRef<number | null>(null);
  const reconnectAttemptRef = useRef(0);
  const manualCloseRef = useRef(false);
  const normalExitRef = useRef(false);
  const disposedRef = useRef(false);
  const scrolledUpRef = useRef(false);
  const toastTimerRef = useRef<number | null>(null);

  const [useTmux, setUseTmux] = useState(true);
  const [tmuxMouse, setTmuxMouse] = useState(true);
  const [autoReconnect, setAutoReconnect] = useState(true);
  const [connState, setConnState] = useState<ConnState>("connecting");
  const [rttMs, setRttMs] = useState<number | null>(null);
  const [scrolledUp, setScrolledUp] = useState(false);
  const [hasUnread, setHasUnread] = useState(false);
  const [inAltBuffer, setInAltBuffer] = useState(false);
  const [toastMsg, setToastMsg] = useState<string | null>(null);
  const [showQuickKeys, setShowQuickKeys] = useState(false);

  // Search state
  const [searchOpen, setSearchOpen] = useState(false);
  const [searchQuery, setSearchQuery] = useState("");
  const [searchCase, setSearchCase] = useState(false);
  const [searchRegex, setSearchRegex] = useState(false);
  const [searchWholeWord, setSearchWholeWord] = useState(false);
  const [searchResult, setSearchResult] = useState<{ index: number; count: number }>({
    index: -1,
    count: 0,
  });

  // Context menu state
  const [ctxMenu, setCtxMenu] = useState<ContextMenuState | null>(null);

  // Refs for latest state inside imperative callbacks/effects
  const useTmuxRef = useRef(useTmux);
  const tmuxMouseRef = useRef(tmuxMouse);
  const autoReconnectRef = useRef(autoReconnect);
  const activeRef = useRef(active);
  const fontSizeRef = useRef(fontSize);
  const tRef = useRef(t);

  useEffect(() => {
    useTmuxRef.current = useTmux;
  }, [useTmux]);
  useEffect(() => {
    tmuxMouseRef.current = tmuxMouse;
  }, [tmuxMouse]);
  useEffect(() => {
    autoReconnectRef.current = autoReconnect;
  }, [autoReconnect]);
  useEffect(() => {
    activeRef.current = active;
  }, [active]);
  useEffect(() => {
    fontSizeRef.current = fontSize;
  }, [fontSize]);
  useEffect(() => {
    tRef.current = t;
  }, [t]);

  useEffect(() => {
    onStateChange(tab.id, connState);
  }, [tab.id, connState, onStateChange]);

  const showToast = useCallback((msg: string) => {
    setToastMsg(msg);
    if (toastTimerRef.current !== null) {
      window.clearTimeout(toastTimerRef.current);
    }
    toastTimerRef.current = window.setTimeout(() => {
      setToastMsg(null);
      toastTimerRef.current = null;
    }, 1800);
  }, []);

  const sendJson = useCallback((payload: Record<string, unknown>) => {
    const ws = wsRef.current;
    if (ws && ws.readyState === WebSocket.OPEN) {
      ws.send(JSON.stringify(payload));
      return true;
    }
    return false;
  }, []);

  const sendInput = useCallback(
    (data: string) => {
      if (!data) return;
      sendJson({ type: "input", data });
    },
    [sendJson]
  );

  const sendResizeIfChanged = useCallback(
    (force = false) => {
      const term = termRef.current;
      if (!term) return;
      const cols = clampCols(term.cols);
      const rows = clampRows(term.rows);
      const last = lastSentSizeRef.current;
      if (!force && last.cols === cols && last.rows === rows) return;
      if (sendJson({ type: "resize", cols, rows })) {
        lastSentSizeRef.current = { cols, rows };
      }
    },
    [sendJson]
  );

  const safeFit = useCallback(
    (forceResize = false) => {
      const el = containerRef.current;
      const fitAddon = fitAddonRef.current;
      if (!el || !fitAddon) return;
      if (el.clientWidth < 40 || el.clientHeight < 40) return;
      try {
        fitAddon.fit();
        sendResizeIfChanged(forceResize);
      } catch {
        // ignore transient layout errors
      }
    },
    [sendResizeIfChanged]
  );

  const syncScrollState = useCallback(() => {
    const term = termRef.current;
    if (!term) return;
    const buf = term.buffer.active;
    const isAlt = buf.type === "alternate";
    setInAltBuffer(isAlt);
    if (isAlt) {
      scrolledUpRef.current = false;
      setScrolledUp(false);
      setHasUnread(false);
      return;
    }
    const isUp = buf.baseY > 0 && buf.viewportY < buf.baseY;
    scrolledUpRef.current = isUp;
    setScrolledUp(isUp);
    if (!isUp) {
      setHasUnread(false);
    }
  }, []);

  const clearTimers = useCallback(() => {
    if (pingTimerRef.current !== null) {
      window.clearInterval(pingTimerRef.current);
      pingTimerRef.current = null;
    }
    if (pongTimerRef.current !== null) {
      window.clearTimeout(pongTimerRef.current);
      pongTimerRef.current = null;
    }
    if (reconnectTimerRef.current !== null) {
      window.clearTimeout(reconnectTimerRef.current);
      reconnectTimerRef.current = null;
    }
  }, []);

  const connectWs = useCallback(
    (manual = false) => {
      const term = termRef.current;
      if (!term || disposedRef.current) return;

      clearTimers();
      manualCloseRef.current = true;
      if (wsRef.current) {
        try {
          wsRef.current.close();
        } catch {
          // ignore
        }
        wsRef.current = null;
      }

      manualCloseRef.current = false;
      normalExitRef.current = false;
      if (manual) {
        reconnectAttemptRef.current = 0;
      }
      lastSentSizeRef.current = { cols: 0, rows: 0 };

      safeFit(false);
      const cols = clampCols(term.cols);
      const rows = clampRows(term.rows);
      const tmux = useTmuxRef.current;
      const mouse = tmuxMouseRef.current;

      setConnState(reconnectAttemptRef.current > 0 ? "reconnecting" : "connecting");
      setRttMs(null);

      const url = buildWsUrl(
        `/ws/terminal/${encodeURIComponent(endpoint)}?cols=${cols}&rows=${rows}&tmux=${tmux}&session=${encodeURIComponent(
          tab.tmuxSession
        )}&tmux_mouse=${mouse}&binary=true`
      );
      const ws = new WebSocket(url);
      ws.binaryType = "arraybuffer";
      wsRef.current = ws;

      ws.onopen = () => {
        if (disposedRef.current || wsRef.current !== ws) return;
        reconnectAttemptRef.current = 0;
        setConnState("connected");
        safeFit(true);
        if (activeRef.current) {
          term.focus();
        }

        pingTimerRef.current = window.setInterval(() => {
          if (ws.readyState !== WebSocket.OPEN) return;
          const now = Date.now();
          ws.send(JSON.stringify({ type: "ping", ts: now }));
          if (pongTimerRef.current !== null) {
            window.clearTimeout(pongTimerRef.current);
          }
          pongTimerRef.current = window.setTimeout(() => {
            if (wsRef.current === ws && ws.readyState === WebSocket.OPEN) {
              try {
                ws.close(4008, "Heartbeat timeout");
              } catch {
                // ignore
              }
            }
          }, PONG_TIMEOUT_MS);
        }, PING_INTERVAL_MS);
      };

      ws.onmessage = (ev) => {
        if (disposedRef.current || wsRef.current !== ws) return;
        if (ev.data instanceof ArrayBuffer) {
          term.write(new Uint8Array(ev.data));
          if (scrolledUpRef.current) setHasUnread(true);
          return;
        }
        if (typeof ev.data === "string") {
          try {
            const msg = JSON.parse(ev.data);
            if (msg.type === "pong") {
              if (pongTimerRef.current !== null) {
                window.clearTimeout(pongTimerRef.current);
                pongTimerRef.current = null;
              }
              if (typeof msg.ts === "number") {
                setRttMs(Math.max(1, Date.now() - msg.ts));
              }
            } else if (msg.type === "output") {
              term.write(msg.data ?? "");
              if (scrolledUpRef.current) setHasUnread(true);
            } else if (msg.type === "error") {
              term.writeln(`\r\n\x1b[1;31m[Error] ${msg.message}\x1b[0m`);
            } else if (msg.type === "exit") {
              const code = msg.code ?? 0;
              if (code === 0) normalExitRef.current = true;
              term.writeln(`\r\n\x1b[33m[Process exited with code ${code}]\x1b[0m`);
            } else if (msg.type === "tmux_state" && typeof msg.mouse === "boolean") {
              setTmuxMouse(msg.mouse);
            }
          } catch {
            term.write(ev.data);
          }
        }
      };

      ws.onclose = (ev) => {
        if (disposedRef.current || wsRef.current !== ws) return;
        wsRef.current = null;
        clearTimers();
        setRttMs(null);

        if (ev.code === 4401) {
          setConnState("closed");
          term.writeln(`\r\n\x1b[1;31m[${tRef.current("termAuthDenied")}]\x1b[0m`);
          return;
        }

        if (manualCloseRef.current || normalExitRef.current) {
          setConnState("closed");
          term.writeln(`\r\n\x1b[33m[${tRef.current("termDisconnected")}]\x1b[0m`);
          return;
        }

        if (autoReconnectRef.current && reconnectAttemptRef.current < MAX_AUTO_RECONNECT) {
          const attempt = reconnectAttemptRef.current + 1;
          reconnectAttemptRef.current = attempt;
          const delayMs = Math.min(12000, 1500 * Math.pow(2, attempt - 1));
          setConnState("reconnecting");
          term.writeln(
            `\r\n\x1b[33m[${tRef.current("termReconnecting")} (${attempt}/${MAX_AUTO_RECONNECT}, ${(
              delayMs / 1000
            ).toFixed(1)}s)...]\x1b[0m`
          );
          reconnectTimerRef.current = window.setTimeout(() => {
            connectWs(false);
          }, delayMs);
        } else {
          setConnState("closed");
          term.writeln(`\r\n\x1b[33m[${tRef.current("termDisconnected")}]\x1b[0m`);
        }
      };
    },
    [endpoint, tab.tmuxSession, clearTimers, safeFit]
  );

  const copySelection = useCallback(async () => {
    const term = termRef.current;
    if (!term) return false;
    const text = term.getSelection();
    if (!text) return false;
    const ok = await copyTextToClipboard(text);
    if (ok) showToast(tRef.current("termCopied"));
    return ok;
  }, [showToast]);

  const pasteFromClipboard = useCallback(async () => {
    const term = termRef.current;
    if (!term) return;
    const text = await readTextFromClipboard();
    if (text == null) {
      showToast(tRef.current("termPasteBlocked"));
      return;
    }
    if (!text) return;
    term.paste(text);
    term.focus();
  }, [showToast]);

  const openSearchBar = useCallback(() => {
    setSearchOpen(true);
    const sel = termRef.current?.getSelection();
    if (sel && !sel.includes("\n") && sel.length <= 120) {
      setSearchQuery(sel);
    }
    window.requestAnimationFrame(() => {
      searchInputRef.current?.focus();
      searchInputRef.current?.select();
    });
  }, []);

  const closeSearchBar = useCallback(() => {
    setSearchOpen(false);
    setSearchResult({ index: -1, count: 0 });
    searchAddonRef.current?.clearDecorations();
    termRef.current?.focus();
  }, []);

  const handleClear = useCallback(() => {
    const term = termRef.current;
    if (!term) return;
    term.clear();
    if (useTmuxRef.current) {
      sendJson({ type: "clear_history" });
    }
    // Send Ctrl+L so remote prompt/screen redraws cleanly
    sendInput("\x0c");
    term.focus();
  }, [sendJson, sendInput]);

  const handleDownloadLog = useCallback(() => {
    const term = termRef.current;
    if (!term) return;
    const buf = term.buffer.active;
    const lines: string[] = [];
    for (let i = 0; i < buf.length; i++) {
      const line = buf.getLine(i);
      if (line) {
        lines.push(line.translateToString(true));
      }
    }
    while (lines.length > 0 && lines[lines.length - 1] === "") {
      lines.pop();
    }
    const content = lines.join("\n") + "\n";
    const blob = new Blob([content], { type: "text/plain;charset=utf-8" });
    const url = URL.createObjectURL(blob);
    const a = document.createElement("a");
    const ts = new Date().toISOString().replace(/[:.]/g, "-").slice(0, 19);
    a.href = url;
    a.download = `terminal-${endpoint}-${tab.tmuxSession}-${ts}.log`;
    document.body.appendChild(a);
    a.click();
    document.body.removeChild(a);
    URL.revokeObjectURL(url);
    showToast(tRef.current("termExported"));
  }, [endpoint, tab.tmuxSession, showToast]);

  const toggleTmuxMouse = useCallback(() => {
    const next = !tmuxMouseRef.current;
    setTmuxMouse(next);
    if (useTmuxRef.current) {
      sendJson({ type: "tmux_mouse", enabled: next });
      showToast(next ? tRef.current("termTmuxMouseOnToast") : tRef.current("termTmuxMouseOffToast"));
    }
    termRef.current?.focus();
  }, [sendJson, showToast]);

  const scrollToBottom = useCallback(() => {
    const term = termRef.current;
    if (!term) return;
    term.scrollToBottom();
    scrolledUpRef.current = false;
    setScrolledUp(false);
    setHasUnread(false);
    term.focus();
  }, []);

  // 1) Create Terminal & Addons ONCE per pane mount
  useEffect(() => {
    const el = containerRef.current;
    if (!el) return;
    disposedRef.current = false;

    const term = new Terminal({
      allowProposedApi: true,
      cursorBlink: true,
      fontSize: fontSizeRef.current,
      fontFamily: '"JetBrains Mono", "Fira Code", Consolas, "PingFang SC", monospace',
      theme: TERMINAL_THEME,
      scrollback: 10000,
      scrollSensitivity: 3,
      fastScrollSensitivity: 8,
      fastScrollModifier: "alt",
      smoothScrollDuration: 100,
      overviewRulerWidth: 8,
      macOptionIsMeta: true,
      rightClickSelectsWord: false,
    });

    const fitAddon = new FitAddon();
    const searchAddon = new SearchAddon({ highlightLimit: 1000 });
    const unicode11Addon = new Unicode11Addon();
    const clipboardProvider: IClipboardProvider = {
      readText: async () => (await readTextFromClipboard()) || "",
      writeText: async (_selection, text) => {
        const ok = await copyTextToClipboard(text);
        if (ok) showToast(tRef.current("termCopied"));
      },
    };
    const clipboardAddon = new ClipboardAddon(clipboardProvider);

    term.loadAddon(fitAddon);
    term.loadAddon(new WebLinksAddon());
    term.loadAddon(searchAddon);
    term.loadAddon(unicode11Addon);
    term.loadAddon(clipboardAddon);
    term.unicode.activeVersion = "11";

    term.open(el);

    // Optional WebGL accelerator with automatic Canvas fallback
    try {
      const webgl = new WebglAddon();
      webgl.onContextLoss(() => {
        try {
          webgl.dispose();
        } catch {
          // ignore
        }
        if (webglAddonRef.current === webgl) {
          webglAddonRef.current = null;
        }
      });
      term.loadAddon(webgl);
      webglAddonRef.current = webgl;
    } catch {
      webglAddonRef.current = null;
    }

    termRef.current = term;
    fitAddonRef.current = fitAddon;
    searchAddonRef.current = searchAddon;

    safeFit(false);
    if (activeRef.current) {
      term.focus();
    }

    // Re-fit after web fonts finish loading so cursor/character metrics stay accurate
    let fontCancelled = false;
    document.fonts?.ready?.then(() => {
      if (!fontCancelled && !disposedRef.current) {
        safeFit(false);
      }
    });

    const dataDisp = term.onData((data) => {
      sendInput(data);
    });

    const scrollDisp = term.onScroll(() => {
      syncScrollState();
    });

    const writeDisp = term.onWriteParsed(() => {
      syncScrollState();
    });

    const searchDisp = searchAddon.onDidChangeResults((res) => {
      setSearchResult({ index: res.resultIndex, count: res.resultCount });
    });

    // Keyboard shortcuts: smart Ctrl+C, Ctrl+Shift+C/V, Ctrl+F, Ctrl+/-/0
    term.attachCustomKeyEventHandler((ev: KeyboardEvent) => {
      if (ev.type !== "keydown") return true;
      const key = ev.key.toLowerCase();
      const mod = ev.ctrlKey || ev.metaKey;

      // Search: Ctrl+F / Cmd+F
      if (mod && !ev.altKey && !ev.shiftKey && key === "f") {
        ev.preventDefault();
        openSearchBar();
        return false;
      }

      // Copy: Ctrl+Shift+C
      if (ev.ctrlKey && ev.shiftKey && !ev.altKey && key === "c") {
        ev.preventDefault();
        void copySelection();
        return false;
      }

      // Smart Ctrl+C (copy if selection exists, otherwise pass SIGINT to PTY)
      if (ev.ctrlKey && !ev.shiftKey && !ev.altKey && !ev.metaKey && key === "c") {
        if (term.hasSelection()) {
          ev.preventDefault();
          void copySelection();
          term.clearSelection();
          return false;
        }
        return true;
      }

      // macOS Cmd+C when selected
      if (ev.metaKey && !ev.ctrlKey && !ev.altKey && key === "c" && term.hasSelection()) {
        ev.preventDefault();
        void copySelection();
        return false;
      }

      // Paste: Ctrl+Shift+V (explicit clipboard API)
      if (ev.ctrlKey && ev.shiftKey && !ev.altKey && key === "v") {
        ev.preventDefault();
        void pasteFromClipboard();
        return false;
      }

      // Paste: Ctrl+V / Cmd+V -> allow browser native paste event (works over HTTP too)
      if (mod && !ev.shiftKey && !ev.altKey && key === "v") {
        return false;
      }

      // Font zoom: Ctrl+= / Ctrl+- / Ctrl+0
      if (mod && !ev.altKey && (ev.key === "=" || ev.key === "+")) {
        ev.preventDefault();
        onFontSizeChange(Math.min(MAX_FONT_SIZE, fontSizeRef.current + 1));
        return false;
      }
      if (mod && !ev.altKey && ev.key === "-") {
        ev.preventDefault();
        onFontSizeChange(Math.max(MIN_FONT_SIZE, fontSizeRef.current - 1));
        return false;
      }
      if (mod && !ev.altKey && ev.key === "0") {
        ev.preventDefault();
        onFontSizeChange(DEFAULT_FONT_SIZE);
        return false;
      }

      return true;
    });

    // Listen to DOM viewport scroll for accurate scrollbar dragging detection
    const viewportEl = el.querySelector<HTMLElement>(".xterm-viewport");
    const onViewportScroll = () => syncScrollState();
    viewportEl?.addEventListener("scroll", onViewportScroll, { passive: true });

    // Touch swipe scrolling for mobile / tablet (works in both normal buffer & tmux mouse mode)
    let touchLastY: number | null = null;
    let touchAcc = 0;
    const onTouchStart = (e: TouchEvent) => {
      if (e.touches.length === 1) {
        touchLastY = e.touches[0].clientY;
        touchAcc = 0;
      }
    };
    const onTouchMove = (e: TouchEvent) => {
      if (e.touches.length !== 1 || touchLastY === null) return;
      const curY = e.touches[0].clientY;
      const dy = touchLastY - curY;
      touchLastY = curY;
      touchAcc += dy;
      const stepPx = 22;
      if (Math.abs(touchAcc) < stepPx) return;
      const lines = Math.trunc(touchAcc / stepPx);
      touchAcc -= lines * stepPx;
      if (lines === 0) return;

      e.preventDefault();
      if (term.buffer.active.type === "alternate") {
        if (useTmuxRef.current && tmuxMouseRef.current) {
          // Send SGR wheel up (64) / down (65) sequences to tmux
          const seq = lines < 0 ? "\x1b[<64;1;1M" : "\x1b[<65;1;1M";
          sendInput(seq.repeat(Math.min(6, Math.abs(lines))));
        }
      } else {
        term.scrollLines(lines);
        syncScrollState();
      }
    };
    const onTouchEnd = () => {
      touchLastY = null;
      touchAcc = 0;
    };
    el.addEventListener("touchstart", onTouchStart, { passive: true });
    el.addEventListener("touchmove", onTouchMove, { passive: false });
    el.addEventListener("touchend", onTouchEnd, { passive: true });

    // Debounced ResizeObserver
    const ro = new ResizeObserver(() => {
      if (resizeTimerRef.current !== null) {
        window.clearTimeout(resizeTimerRef.current);
      }
      resizeTimerRef.current = window.setTimeout(() => {
        resizeTimerRef.current = null;
        safeFit(false);
      }, 80);
    });
    ro.observe(el);

    return () => {
      disposedRef.current = true;
      fontCancelled = true;
      clearTimers();
      if (resizeTimerRef.current !== null) {
        window.clearTimeout(resizeTimerRef.current);
        resizeTimerRef.current = null;
      }
      if (toastTimerRef.current !== null) {
        window.clearTimeout(toastTimerRef.current);
        toastTimerRef.current = null;
      }
      ro.disconnect();
      viewportEl?.removeEventListener("scroll", onViewportScroll);
      el.removeEventListener("touchstart", onTouchStart);
      el.removeEventListener("touchmove", onTouchMove);
      el.removeEventListener("touchend", onTouchEnd);
      dataDisp.dispose();
      scrollDisp.dispose();
      writeDisp.dispose();
      searchDisp.dispose();
      manualCloseRef.current = true;
      try {
        wsRef.current?.close();
      } catch {
        // ignore
      }
      wsRef.current = null;
      try {
        webglAddonRef.current?.dispose();
      } catch {
        // ignore
      }
      webglAddonRef.current = null;
      term.dispose();
      termRef.current = null;
      fitAddonRef.current = null;
      searchAddonRef.current = null;
    };
  }, [
    clearTimers,
    copySelection,
    onFontSizeChange,
    openSearchBar,
    pasteFromClipboard,
    safeFit,
    sendInput,
    showToast,
    syncScrollState,
  ]);

  // 2) Manage WebSocket connection independently of Terminal lifecycle
  useEffect(() => {
    connectWs(true);
    return () => {
      clearTimers();
      manualCloseRef.current = true;
      try {
        wsRef.current?.close();
      } catch {
        // ignore
      }
      wsRef.current = null;
    };
  }, [endpoint, tab.tmuxSession, useTmux, connectWs, clearTimers]);

  // 3) Live-update font size without disconnecting
  useEffect(() => {
    const term = termRef.current;
    if (!term) return;
    if (term.options.fontSize !== fontSize) {
      term.options.fontSize = fontSize;
      try {
        webglAddonRef.current?.clearTextureAtlas();
      } catch {
        // ignore
      }
      safeFit(false);
    }
  }, [fontSize, safeFit]);

  // 4) Re-fit & auto-focus whenever this pane becomes visible or fullscreen toggles
  useEffect(() => {
    if (!active) return;
    const raf = window.requestAnimationFrame(() => {
      safeFit(false);
      termRef.current?.focus();
    });
    return () => window.cancelAnimationFrame(raf);
  }, [active, fullscreen, height, safeFit]);

  // 5) Incremental search execution
  useEffect(() => {
    const sa = searchAddonRef.current;
    if (!sa || !searchOpen) return;
    if (!searchQuery) {
      sa.clearDecorations();
      setSearchResult({ index: -1, count: 0 });
      return;
    }
    sa.findNext(searchQuery, {
      caseSensitive: searchCase,
      regex: searchRegex,
      wholeWord: searchWholeWord,
      incremental: true,
      decorations: SEARCH_DECORATIONS,
    });
  }, [searchOpen, searchQuery, searchCase, searchRegex, searchWholeWord]);

  // Dismiss context menu on global click or escape
  useEffect(() => {
    if (!ctxMenu) return;
    const dismiss = () => setCtxMenu(null);
    const onKey = (e: KeyboardEvent) => {
      if (e.key === "Escape") setCtxMenu(null);
    };
    window.addEventListener("click", dismiss);
    window.addEventListener("keydown", onKey);
    return () => {
      window.removeEventListener("click", dismiss);
      window.removeEventListener("keydown", onKey);
    };
  }, [ctxMenu]);

  const runSearch = (dir: "next" | "prev") => {
    const sa = searchAddonRef.current;
    if (!sa || !searchQuery) return;
    const opts: ISearchOptions = {
      caseSensitive: searchCase,
      regex: searchRegex,
      wholeWord: searchWholeWord,
      decorations: SEARCH_DECORATIONS,
    };
    if (dir === "next") {
      sa.findNext(searchQuery, opts);
    } else {
      sa.findPrevious(searchQuery, opts);
    }
  };

  // Drag-to-resize bottom grip
  const startVerticalDrag = (e: React.MouseEvent) => {
    if (fullscreen) return;
    e.preventDefault();
    const startY = e.clientY;
    const startH = height;
    const maxH = Math.max(480, Math.floor(window.innerHeight * 0.85));

    const onMove = (me: MouseEvent) => {
      const next = Math.max(MIN_HEIGHT, Math.min(maxH, Math.round(startH + (me.clientY - startY))));
      onHeightChange(next);
    };
    const onUp = () => {
      window.removeEventListener("mousemove", onMove);
      window.removeEventListener("mouseup", onUp);
      safeFit(false);
    };
    window.addEventListener("mousemove", onMove);
    window.addEventListener("mouseup", onUp);
  };

  const statusTone =
    connState === "connected" ? "emerald" : connState === "closed" ? "rose" : "amber";
  const statusLabel =
    connState === "connected"
      ? t("termConnected")
      : connState === "reconnecting"
      ? t("termReconnecting")
      : connState === "connecting"
      ? t("termConnecting")
      : t("termClosed");

  const quickKeys: { label: string; seq: string; title?: string }[] = [
    { label: "Esc", seq: "\x1b" },
    { label: "Tab", seq: "\t" },
    { label: "Ctrl+C", seq: "\x03", title: "SIGINT" },
    { label: "Ctrl+D", seq: "\x04", title: "EOF" },
    { label: "Ctrl+Z", seq: "\x1a", title: "SIGTSTP" },
    { label: "Ctrl+L", seq: "\x0c", title: "Clear screen" },
    { label: "↑", seq: "\x1b[A" },
    { label: "↓", seq: "\x1b[B" },
    { label: "←", seq: "\x1b[D" },
    { label: "→", seq: "\x1b[C" },
    { label: "PgUp", seq: "\x1b[5~" },
    { label: "PgDn", seq: "\x1b[6~" },
    ...(useTmux
      ? [
          { label: t("termTmuxScroll"), seq: "\x02[", title: "tmux copy-mode (Ctrl+B [)" },
          { label: t("termTmuxExitScroll"), seq: "q", title: "Exit copy-mode (q)" },
        ]
      : []),
  ];

  return (
    <div className={active ? "flex flex-1 min-h-0 flex-col gap-2" : "hidden"}>
      {/* Toolbar */}
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div className="flex flex-wrap items-center gap-2">
          <Badge tone={statusTone}>
            <span
              className={`h-1.5 w-1.5 rounded-full ${
                connState === "connected"
                  ? "bg-emerald-500"
                  : connState === "closed"
                  ? "bg-rose-500"
                  : "bg-amber-500 animate-pulse"
              }`}
            />
            {statusLabel}
          </Badge>
          {rttMs !== null && connState === "connected" && (
            <span className="font-mono text-[11px] text-slate-500 dark:text-slate-400">
              {rttMs}ms
            </span>
          )}
          <span className="hidden font-mono text-[11px] text-slate-500 dark:text-slate-400 md:inline">
            {useTmux ? `tmux:${tab.tmuxSession}` : "bash"}
          </span>
          {toastMsg && (
            <span className="inline-flex items-center gap-1 rounded-full bg-indigo-500/15 px-2 py-0.5 text-[11px] font-medium text-indigo-300">
              <Check className="h-3 w-3" /> {toastMsg}
            </span>
          )}
        </div>

        <div className="flex flex-wrap items-center gap-1.5">
          {/* tmux toggle */}
          <label
            className="flex cursor-pointer items-center gap-1.5 rounded-lg border border-slate-300 bg-white px-2 py-1 text-xs text-slate-600 dark:border-slate-700 dark:bg-slate-800/80 dark:text-slate-300"
            title={t("termTmuxTip")}
          >
            <input
              type="checkbox"
              checked={useTmux}
              onChange={(e) => setUseTmux(e.target.checked)}
              className="rounded border-slate-600"
            />
            <span>{t("termTmuxKeep")}</span>
          </label>

          {/* tmux mouse wheel / selection toggle (live, no reconnect) */}
          {useTmux && (
            <Button
              size="sm"
              variant={tmuxMouse ? "secondary" : "ghost"}
              onClick={toggleTmuxMouse}
              title={t("termTmuxMouseTip")}
            >
              <Mouse className="h-3.5 w-3.5 text-indigo-400" />
              <span className="hidden sm:inline">
                {tmuxMouse ? t("termMouseWheel") : t("termMouseSelect")}
              </span>
            </Button>
          )}

          {/* Auto-reconnect toggle */}
          <label
            className="hidden cursor-pointer items-center gap-1 rounded-lg border border-slate-300 bg-white px-2 py-1 text-xs text-slate-600 dark:border-slate-700 dark:bg-slate-800/80 dark:text-slate-300 xl:flex"
            title={t("termAutoReconnectTip")}
          >
            <input
              type="checkbox"
              checked={autoReconnect}
              onChange={(e) => setAutoReconnect(e.target.checked)}
              className="rounded border-slate-600"
            />
            <span>{t("termAutoReconnect")}</span>
          </label>

          {/* Font size */}
          <div className="inline-flex items-center rounded-lg border border-slate-300 bg-white dark:border-slate-700 dark:bg-slate-800/80">
            <button
              type="button"
              onClick={() => onFontSizeChange(Math.max(MIN_FONT_SIZE, fontSize - 1))}
              title={t("termZoomOut")}
              className="px-1.5 py-1 text-slate-600 hover:text-indigo-500 dark:text-slate-300 dark:hover:text-indigo-400 cursor-pointer"
            >
              <ZoomOut className="h-3.5 w-3.5" />
            </button>
            <button
              type="button"
              onClick={() => onFontSizeChange(DEFAULT_FONT_SIZE)}
              title={t("termZoomReset")}
              className="px-1 font-mono text-[11px] text-slate-600 dark:text-slate-300 cursor-pointer"
            >
              {fontSize}
            </button>
            <button
              type="button"
              onClick={() => onFontSizeChange(Math.min(MAX_FONT_SIZE, fontSize + 1))}
              title={t("termZoomIn")}
              className="px-1.5 py-1 text-slate-600 hover:text-indigo-500 dark:text-slate-300 dark:hover:text-indigo-400 cursor-pointer"
            >
              <ZoomIn className="h-3.5 w-3.5" />
            </button>
          </div>

          {/* Search */}
          <Button
            size="sm"
            variant={searchOpen ? "primary" : "secondary"}
            onClick={() => (searchOpen ? closeSearchBar() : openSearchBar())}
            title={`${t("termSearch")} (Ctrl+F)`}
          >
            <Search className="h-3.5 w-3.5" />
          </Button>

          {/* Quick keys bar */}
          <Button
            size="sm"
            variant={showQuickKeys ? "primary" : "secondary"}
            onClick={() => setShowQuickKeys((v) => !v)}
            title={t("termQuickKeys")}
          >
            <Keyboard className="h-3.5 w-3.5" />
          </Button>

          {/* Export log */}
          <Button size="sm" variant="secondary" onClick={handleDownloadLog} title={t("termExport")}>
            <Download className="h-3.5 w-3.5" />
          </Button>

          {/* Clear */}
          <Button size="sm" variant="secondary" onClick={handleClear} title={t("termClear")}>
            <Trash2 className="h-3.5 w-3.5" />
            <span className="hidden md:inline">{t("termClear")}</span>
          </Button>

          {/* Reconnect */}
          <Button size="sm" variant="primary" onClick={() => connectWs(true)} title={t("termReconnect")}>
            <RefreshCw className={`h-3.5 w-3.5 ${connState === "connecting" || connState === "reconnecting" ? "animate-spin" : ""}`} />
            <span className="hidden md:inline">{t("termReconnect")}</span>
          </Button>

          {/* Fullscreen */}
          <Button
            size="sm"
            variant="secondary"
            onClick={onToggleFullscreen}
            title={fullscreen ? t("termExitFullscreen") : t("termFullscreen")}
          >
            {fullscreen ? <Minimize2 className="h-3.5 w-3.5" /> : <Maximize2 className="h-3.5 w-3.5" />}
          </Button>
        </div>
      </div>

      {/* Collapsible Quick Keys Bar (mobile / tmux convenience) */}
      {showQuickKeys && (
        <div className="flex flex-wrap items-center gap-1 rounded-lg border border-slate-200 bg-slate-100/80 px-2 py-1.5 dark:border-slate-800 dark:bg-slate-900/90">
          {quickKeys.map((qk) => (
            <button
              key={qk.label}
              type="button"
              title={qk.title}
              onMouseDown={(e) => e.preventDefault()}
              onClick={() => {
                sendInput(qk.seq);
                termRef.current?.focus();
              }}
              className="rounded border border-slate-300 bg-white px-2 py-0.5 font-mono text-[11px] text-slate-700 hover:border-indigo-500 hover:text-indigo-600 dark:border-slate-700 dark:bg-slate-800 dark:text-slate-200 dark:hover:border-indigo-400 dark:hover:text-indigo-300 cursor-pointer"
            >
              {qk.label}
            </button>
          ))}
          <button
            type="button"
            onMouseDown={(e) => e.preventDefault()}
            onClick={() => void pasteFromClipboard()}
            className="ml-auto inline-flex items-center gap-1 rounded border border-slate-300 bg-white px-2 py-0.5 text-[11px] text-slate-700 hover:border-indigo-500 dark:border-slate-700 dark:bg-slate-800 dark:text-slate-200 cursor-pointer"
          >
            <ClipboardPaste className="h-3 w-3" /> {t("termPaste")}
          </button>
        </div>
      )}

      {/* Terminal Frame: outer wrapper owns border/padding; inner containerRef is clean h-full w-full for FitAddon */}
      <div
        className={`relative w-full rounded-xl border border-slate-800 bg-[#0b1120] p-2 ${
          fullscreen ? "flex-1 min-h-0" : ""
        }`}
        style={fullscreen ? undefined : { height: `${height}px` }}
        onContextMenu={(e) => {
          e.preventDefault();
          setCtxMenu({ x: e.clientX, y: e.clientY });
        }}
      >
        {/* Inline Search Overlay */}
        {searchOpen && (
          <div className="absolute right-4 top-3 z-20 flex items-center gap-1 rounded-lg border border-slate-700 bg-slate-900/95 px-2 py-1.5 text-xs text-slate-200 shadow-xl backdrop-blur">
            <Search className="h-3.5 w-3.5 text-slate-400" />
            <input
              ref={searchInputRef}
              value={searchQuery}
              onChange={(e) => setSearchQuery(e.target.value)}
              onKeyDown={(e) => {
                if (e.key === "Enter") {
                  e.preventDefault();
                  runSearch(e.shiftKey ? "prev" : "next");
                } else if (e.key === "Escape") {
                  e.preventDefault();
                  closeSearchBar();
                }
              }}
              placeholder={t("termSearchPlaceholder")}
              className="w-40 bg-transparent text-xs text-white placeholder-slate-500 focus:outline-none sm:w-52"
            />
            <span className="min-w-[44px] text-right font-mono text-[11px] text-slate-400">
              {searchQuery
                ? searchResult.count > 0
                  ? `${searchResult.index >= 0 ? searchResult.index + 1 : 0}/${searchResult.count}`
                  : "0/0"
                : ""}
            </span>
            <button
              type="button"
              onClick={() => setSearchCase((v) => !v)}
              title={t("termMatchCase")}
              className={`rounded px-1.5 py-0.5 font-mono text-[11px] cursor-pointer ${
                searchCase ? "bg-indigo-600 text-white" : "text-slate-400 hover:bg-slate-800"
              }`}
            >
              Aa
            </button>
            <button
              type="button"
              onClick={() => setSearchWholeWord((v) => !v)}
              title={t("termWholeWord")}
              className={`rounded px-1.5 py-0.5 font-mono text-[11px] cursor-pointer ${
                searchWholeWord ? "bg-indigo-600 text-white" : "text-slate-400 hover:bg-slate-800"
              }`}
            >
              \b
            </button>
            <button
              type="button"
              onClick={() => setSearchRegex((v) => !v)}
              title={t("termRegex")}
              className={`rounded px-1.5 py-0.5 font-mono text-[11px] cursor-pointer ${
                searchRegex ? "bg-indigo-600 text-white" : "text-slate-400 hover:bg-slate-800"
              }`}
            >
              .*
            </button>
            <button
              type="button"
              onClick={() => runSearch("prev")}
              title="Shift+Enter"
              className="rounded p-1 text-slate-300 hover:bg-slate-800 cursor-pointer"
            >
              <ChevronUp className="h-3.5 w-3.5" />
            </button>
            <button
              type="button"
              onClick={() => runSearch("next")}
              title="Enter"
              className="rounded p-1 text-slate-300 hover:bg-slate-800 cursor-pointer"
            >
              <ChevronDown className="h-3.5 w-3.5" />
            </button>
            <button
              type="button"
              onClick={closeSearchBar}
              title="Esc"
              className="rounded p-1 text-slate-400 hover:bg-slate-800 hover:text-white cursor-pointer"
            >
              <X className="h-3.5 w-3.5" />
            </button>
          </div>
        )}

        {/* Actual xterm mount target (zero padding/border so FitAddon calculates exact cells) */}
        <div ref={containerRef} className="colab-terminal-host h-full w-full overflow-hidden" />

        {/* Floating Scroll-to-Bottom Button (normal buffer) */}
        {scrolledUp && !inAltBuffer && (
          <button
            type="button"
            onClick={scrollToBottom}
            className="absolute bottom-4 right-5 z-10 inline-flex items-center gap-1.5 rounded-full border border-indigo-500/40 bg-slate-900/90 px-3 py-1.5 text-xs font-medium text-indigo-200 shadow-lg backdrop-blur hover:bg-indigo-600 hover:text-white cursor-pointer"
          >
            {hasUnread && <span className="h-2 w-2 rounded-full bg-emerald-400 animate-pulse" />}
            <ArrowDown className="h-3.5 w-3.5" />
            <span>{hasUnread ? t("termNewOutput") : t("termScrollBottom")}</span>
          </button>
        )}

        {/* Custom Right-Click Context Menu */}
        {ctxMenu && (
          <div
            style={{ left: Math.min(ctxMenu.x, window.innerWidth - 190), top: Math.min(ctxMenu.y, window.innerHeight - 250) }}
            className="fixed z-50 w-44 rounded-lg border border-slate-700 bg-slate-900/95 p-1 text-xs text-slate-200 shadow-2xl backdrop-blur"
            onClick={(e) => e.stopPropagation()}
          >
            <button
              type="button"
              disabled={!termRef.current?.hasSelection()}
              onClick={() => {
                void copySelection();
                setCtxMenu(null);
                termRef.current?.focus();
              }}
              className="flex w-full items-center gap-2 rounded px-2.5 py-1.5 text-left hover:bg-slate-800 disabled:opacity-40 cursor-pointer disabled:cursor-not-allowed"
            >
              <ClipboardCopy className="h-3.5 w-3.5" /> {t("termCopy")}
            </button>
            <button
              type="button"
              onClick={() => {
                void pasteFromClipboard();
                setCtxMenu(null);
              }}
              className="flex w-full items-center gap-2 rounded px-2.5 py-1.5 text-left hover:bg-slate-800 cursor-pointer"
            >
              <ClipboardPaste className="h-3.5 w-3.5" /> {t("termPaste")}
            </button>
            <button
              type="button"
              onClick={() => {
                termRef.current?.selectAll();
                setCtxMenu(null);
                termRef.current?.focus();
              }}
              className="flex w-full items-center gap-2 rounded px-2.5 py-1.5 text-left hover:bg-slate-800 cursor-pointer"
            >
              <TermIcon className="h-3.5 w-3.5" /> {t("termSelectAll")}
            </button>
            <div className="my-1 border-t border-slate-800" />
            <button
              type="button"
              onClick={() => {
                setCtxMenu(null);
                openSearchBar();
              }}
              className="flex w-full items-center gap-2 rounded px-2.5 py-1.5 text-left hover:bg-slate-800 cursor-pointer"
            >
              <Search className="h-3.5 w-3.5" /> {t("termSearch")}
            </button>
            <button
              type="button"
              onClick={() => {
                setCtxMenu(null);
                handleClear();
              }}
              className="flex w-full items-center gap-2 rounded px-2.5 py-1.5 text-left hover:bg-slate-800 cursor-pointer"
            >
              <Trash2 className="h-3.5 w-3.5" /> {t("termClear")}
            </button>
            <button
              type="button"
              onClick={() => {
                setCtxMenu(null);
                handleDownloadLog();
              }}
              className="flex w-full items-center gap-2 rounded px-2.5 py-1.5 text-left hover:bg-slate-800 cursor-pointer"
            >
              <Download className="h-3.5 w-3.5" /> {t("termExport")}
            </button>
            <button
              type="button"
              onClick={() => {
                setCtxMenu(null);
                onToggleFullscreen();
              }}
              className="flex w-full items-center gap-2 rounded px-2.5 py-1.5 text-left hover:bg-slate-800 cursor-pointer"
            >
              {fullscreen ? <Minimize2 className="h-3.5 w-3.5" /> : <Maximize2 className="h-3.5 w-3.5" />}
              {fullscreen ? t("termExitFullscreen") : t("termFullscreen")}
            </button>
          </div>
        )}
      </div>

      {/* Bottom Drag-to-Resize Handle & Shortcut Hint */}
      {!fullscreen && (
        <div className="flex items-center justify-between gap-2 px-1 text-[11px] text-slate-500 dark:text-slate-400">
          <span className="truncate">
            {useTmux && tmuxMouse ? t("termHintTmuxMouse") : t("termHintShortcuts")}
          </span>
          <div
            onMouseDown={startVerticalDrag}
            onDoubleClick={() => onHeightChange(DEFAULT_HEIGHT)}
            title={t("termDragResize")}
            className="flex shrink-0 cursor-ns-resize items-center gap-1.5 rounded px-2 py-0.5 hover:bg-slate-200 dark:hover:bg-slate-800 select-none"
          >
            <span className="h-1 w-8 rounded-full bg-slate-400/60 dark:bg-slate-600" />
            <span className="font-mono">{height}px</span>
          </div>
        </div>
      )}
    </div>
  );
}

export function TerminalView({
  endpoint,
  visible = true,
}: {
  endpoint: string;
  visible?: boolean;
}) {
  const { t } = useUi();

  const [tabs, setTabs] = useState<TerminalTab[]>([
    { id: "tab-1", title: "#1", tmuxSession: "colabhub" },
  ]);
  const [activeTabId, setActiveTabId] = useState("tab-1");
  const [tabStates, setTabStates] = useState<Record<string, ConnState>>({});
  const nextTabNumRef = useRef(2);

  const [fullscreen, setFullscreen] = useState(false);
  useEffect(() => {
    if (!visible && fullscreen) {
      setFullscreen(false);
    }
  }, [visible, fullscreen]);
  const [fontSize, setFontSizeState] = useState(() =>
    loadStoredNumber(FONT_SIZE_KEY, DEFAULT_FONT_SIZE, MIN_FONT_SIZE, MAX_FONT_SIZE)
  );
  const [height, setHeightState] = useState(() =>
    loadStoredNumber(HEIGHT_KEY, DEFAULT_HEIGHT, MIN_HEIGHT, 1200)
  );

  const setFontSize = useCallback((size: number) => {
    const clamped = Math.max(MIN_FONT_SIZE, Math.min(MAX_FONT_SIZE, Math.round(size)));
    setFontSizeState(clamped);
    try {
      window.localStorage.setItem(FONT_SIZE_KEY, String(clamped));
    } catch {
      // ignore
    }
  }, []);

  const setHeight = useCallback((h: number) => {
    const clamped = Math.max(MIN_HEIGHT, Math.min(1200, Math.round(h)));
    setHeightState(clamped);
    try {
      window.localStorage.setItem(HEIGHT_KEY, String(clamped));
    } catch {
      // ignore
    }
  }, []);

  const handleStateChange = useCallback((tabId: string, state: ConnState) => {
    setTabStates((prev) => (prev[tabId] === state ? prev : { ...prev, [tabId]: state }));
  }, []);

  const addTab = () => {
    if (tabs.length >= MAX_TABS) return;
    const n = nextTabNumRef.current++;
    const newTab: TerminalTab = {
      id: `tab-${n}`,
      title: `#${n}`,
      tmuxSession: `colabhub-${n}`,
    };
    setTabs((prev) => [...prev, newTab]);
    setActiveTabId(newTab.id);
  };

  const closeTab = (id: string) => {
    if (tabs.length <= 1) return;
    setTabs((prev) => {
      const idx = prev.findIndex((item) => item.id === id);
      const next = prev.filter((item) => item.id !== id);
      if (activeTabId === id && next.length > 0) {
        const fallback = next[Math.max(0, idx - 1)] || next[0];
        setActiveTabId(fallback.id);
      }
      return next;
    });
    setTabStates((prev) => {
      const copy = { ...prev };
      delete copy[id];
      return copy;
    });
  };

  return (
    <div
      className={
        fullscreen
          ? "fixed inset-0 z-50 flex flex-col gap-2 bg-slate-50 p-3 dark:bg-slate-950"
          : "flex flex-col gap-2"
      }
    >
      {/* Multi-terminal Tab Strip */}
      <div className="flex flex-wrap items-center justify-between gap-2 border-b border-slate-200 pb-2 dark:border-slate-800">
        <div className="flex flex-wrap items-center gap-1.5">
          <TermIcon className="h-4 w-4 text-indigo-400" />
          <span className="mr-1 text-xs font-semibold text-slate-700 dark:text-slate-200">
            SSH PTY ({endpoint})
          </span>
          {tabs.map((item) => {
            const isActive = item.id === activeTabId;
            const st = tabStates[item.id] || "connecting";
            return (
              <div
                key={item.id}
                onClick={() => setActiveTabId(item.id)}
                className={`inline-flex cursor-pointer items-center gap-1.5 rounded-lg px-2.5 py-1 text-xs font-medium transition ${
                  isActive
                    ? "bg-indigo-600 text-white shadow-sm"
                    : "bg-slate-200/70 text-slate-700 hover:bg-slate-300/80 dark:bg-slate-800 dark:text-slate-300 dark:hover:bg-slate-700"
                }`}
              >
                <span
                  className={`h-1.5 w-1.5 rounded-full ${
                    st === "connected"
                      ? "bg-emerald-400"
                      : st === "closed"
                      ? "bg-rose-400"
                      : "bg-amber-400"
                  }`}
                />
                <span>
                  {t("termTabLabel")} {item.title}
                </span>
                {tabs.length > 1 && (
                  <button
                    type="button"
                    onClick={(e) => {
                      e.stopPropagation();
                      closeTab(item.id);
                    }}
                    title={t("termCloseTab")}
                    className="ml-0.5 rounded p-0.5 hover:bg-black/20 cursor-pointer"
                  >
                    <X className="h-3 w-3" />
                  </button>
                )}
              </div>
            );
          })}
          {tabs.length < MAX_TABS && (
            <button
              type="button"
              onClick={addTab}
              title={t("termNewTab")}
              className="inline-flex items-center gap-1 rounded-lg border border-dashed border-slate-400 px-2 py-1 text-xs text-slate-600 hover:border-indigo-500 hover:text-indigo-500 dark:border-slate-700 dark:text-slate-400 dark:hover:border-indigo-400 dark:hover:text-indigo-300 cursor-pointer"
            >
              <Plus className="h-3.5 w-3.5" />
              <span className="hidden sm:inline">{t("termNewTab")}</span>
            </button>
          )}
        </div>
      </div>

      {/* Render all opened terminal tabs; keep inactive tabs mounted (CSS hidden) to preserve sessions */}
      {tabs.map((item) => (
        <TerminalPane
          key={item.id}
          endpoint={endpoint}
          tab={item}
          active={visible && item.id === activeTabId}
          fullscreen={fullscreen}
          onToggleFullscreen={() => setFullscreen((v) => !v)}
          height={height}
          onHeightChange={setHeight}
          fontSize={fontSize}
          onFontSizeChange={setFontSize}
          onStateChange={handleStateChange}
        />
      ))}
    </div>
  );
}
