import React, { useEffect, useRef, useState } from "react";
import { Terminal } from "@xterm/xterm";
import { FitAddon } from "@xterm/addon-fit";
import { WebLinksAddon } from "@xterm/addon-web-links";
import { RefreshCw, Trash2, Terminal as TermIcon } from "lucide-react";
import { buildWsUrl } from "../api/client";
import { Badge, Button } from "./UiKit";

export function TerminalView({ endpoint }: { endpoint: string }) {
  const containerRef = useRef<HTMLDivElement | null>(null);
  const termRef = useRef<Terminal | null>(null);
  const wsRef = useRef<WebSocket | null>(null);
  const [useTmux, setUseTmux] = useState(true);
  const [connState, setConnState] = useState<"connecting" | "connected" | "closed">("connecting");
  const [nonce, setNonce] = useState(0);

  useEffect(() => {
    const el = containerRef.current;
    if (!el) return;

    const term = new Terminal({
      cursorBlink: true,
      fontSize: 13,
      fontFamily: '"JetBrains Mono", "Fira Code", Consolas, monospace',
      theme: {
        background: "#0b1120",
        foreground: "#e2e8f0",
        cursor: "#818cf8",
      },
      scrollback: 5000,
    });
    const fitAddon = new FitAddon();
    term.loadAddon(fitAddon);
    term.loadAddon(new WebLinksAddon());
    term.open(el);
    fitAddon.fit();
    termRef.current = term;

    setConnState("connecting");
    const ws = new WebSocket(
      buildWsUrl(`/ws/terminal/${encodeURIComponent(endpoint)}?cols=${term.cols}&rows=${term.rows}&tmux=${useTmux}`)
    );
    wsRef.current = ws;

    ws.onopen = () => {
      setConnState("connected");
      fitAddon.fit();
      ws.send(JSON.stringify({ type: "resize", cols: term.cols, rows: term.rows }));
    };

    ws.onmessage = (ev) => {
      try {
        const msg = JSON.parse(ev.data);
        if (msg.type === "output") {
          term.write(msg.data);
        } else if (msg.type === "error") {
          term.writeln(`\r\n\x1b[1;31m[Error] ${msg.message}\x1b[0m`);
        } else if (msg.type === "exit") {
          term.writeln(`\r\n\x1b[33m[Process exited with code ${msg.code ?? 0}]\x1b[0m`);
        }
      } catch {
        term.write(ev.data);
      }
    };

    ws.onclose = () => {
      setConnState("closed");
      term.writeln("\r\n\x1b[33m[Disconnected — click Reconnect to resume]\x1b[0m");
    };

    const disp = term.onData((data) => {
      if (ws.readyState === WebSocket.OPEN) {
        ws.send(JSON.stringify({ type: "input", data }));
      }
    });

    const ro = new ResizeObserver(() => {
      try {
        fitAddon.fit();
        if (ws.readyState === WebSocket.OPEN) {
          ws.send(JSON.stringify({ type: "resize", cols: term.cols, rows: term.rows }));
        }
      } catch {
        // ignore
      }
    });
    ro.observe(el);

    return () => {
      ro.disconnect();
      disp.dispose();
      ws.close();
      term.dispose();
    };
  }, [endpoint, useTmux, nonce]);

  return (
    <div className="flex flex-col gap-3">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div className="flex items-center gap-2">
          <TermIcon className="h-4 w-4 text-indigo-400" />
          <span className="text-sm font-medium">SSH Multiplexed PTY ({endpoint})</span>
          <Badge tone={connState === "connected" ? "emerald" : connState === "connecting" ? "amber" : "rose"}>
            {connState}
          </Badge>
        </div>
        <div className="flex items-center gap-2">
          <label className="flex items-center gap-1.5 text-xs text-slate-500 dark:text-slate-400">
            <input
              type="checkbox"
              checked={useTmux}
              onChange={(e) => setUseTmux(e.target.checked)}
              className="rounded border-slate-600"
            />
            tmux 断线保持
          </label>
          <Button size="sm" variant="secondary" onClick={() => termRef.current?.clear()}>
            <Trash2 className="h-3.5 w-3.5" /> 清空
          </Button>
          <Button size="sm" variant="primary" onClick={() => setNonce((n) => n + 1)}>
            <RefreshCw className="h-3.5 w-3.5" /> 重连
          </Button>
        </div>
      </div>
      <div
        ref={containerRef}
        className="h-[520px] w-full overflow-hidden rounded-xl border border-slate-800 bg-[#0b1120] p-2"
      />
    </div>
  );
}
