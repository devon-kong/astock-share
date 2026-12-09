import { useEffect, useRef, useState } from "react";
import { useAiPage } from "../../../core/ai/pageContext";
import { backend } from "@/lib/backend";
import { shanghaiDay } from "@/components/ui/TradingDatePicker";
import { BoardLadderPanel, ladderSummary } from "./BoardLadderPanel";
import { loadBlocks, LOADING, type Panel } from "./api";
import type { BoardLadderResult } from "./types";
import type { WatchAlert } from "./watchTypes";

export function useCloseLadder(day: string | null, refreshNonce: number) {
  const [result, setResult] = useState<{ day: string; panel: Panel<BoardLadderResult> } | null>(null);
  const previous = useRef(refreshNonce);
  useEffect(() => {
    if (!day) return;
    const date = day;
    let active = true;
    let timer: ReturnType<typeof setTimeout>;
    const load = async (refresh: boolean) => {
      const blocks = await loadBlocks("shortline_ladder", ["ladder"], date, refresh);
      if (!active) return;
      const panel = blocks.ladder as Panel<BoardLadderResult>;
      setResult({ day: date, panel });
      if (date === shanghaiDay() && panel.state === "done" && (!panel.result?.ladder?.available || !panel.settled)) {
        timer = setTimeout(() => { void load(true); }, 60_000);
      }
    };
    void load(previous.current !== refreshNonce);
    previous.current = refreshNonce;
    return () => { active = false; clearTimeout(timer); };
  }, [day, refreshNonce]);
  return result?.day === day ? result.panel : LOADING;
}

export function CloseLadder({ day, panel }: { day: string; panel: Panel<BoardLadderResult> }) {
  const title = `收盘梯队 · ${day}`;
  if (panel.state === "loading") return <p role="status" className="glass p-4 text-sm">{title} · 加载中…</p>;
  if (!panel.result || panel.result.date !== day) return <p role="status" className="glass p-4 text-sm">{title} · {panel.why || "缺少该交易日的梯队记录"}</p>;
  return <BoardLadderPanel showFirstBoards r={panel.result} title={title + (panel.settled === false ? " · 待定稿" : "")} />;
}

export function WatchArchive({ day, refreshNonce }: { day: string; refreshNonce: number }) {
  const panel = useCloseLadder(day, refreshNonce);
  const [alerts, setAlerts] = useState<WatchAlert[] | null>(null);
  const [error, setError] = useState("");
  useEffect(() => {
    const ac = new AbortController();
    setError("");
    backend.shortlineWatchAlerts(day, ac.signal).then(res => {
      if (!ac.signal.aborted) setAlerts(res.alerts);
    }).catch(e => { if (!ac.signal.aborted) setError(String(e)); });
    return () => ac.abort();
  }, [day, refreshNonce]);
  const ladder = panel.state === "done" && panel.result?.date === day ? panel.result : null;
  useAiPage(ladder ? { key: `watch:archive:${day}`, title: `历史盯盘 ${day}`, context: ladderSummary(ladder), suggestions: [] } : null);
  return <div className="space-y-4">
    <CloseLadder day={day} panel={panel} />
    <section className="glass space-y-2 p-4">
      <h3 className="text-sm font-semibold">已记录的盘中异动 · {day}</h3>
      {error ? <p role="alert">{error}</p> : alerts?.length ? <ul className="max-h-80 space-y-1 overflow-y-auto text-xs">
        {alerts.map((a, i) => <li key={i}>{a.ts} · {a.name} {a.code} · {a.kind} · {a.msg}</li>)}
      </ul> : <p className="text-xs text-muted-foreground">{alerts ? "本机没有这一天的异动记录。" : "正在读取异动记录…"}</p>}
    </section>
  </div>;
}
