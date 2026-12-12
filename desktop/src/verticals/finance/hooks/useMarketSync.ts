import { useCallback, useEffect, useRef, useState } from "react";
import { backend } from "@/lib/backend";
import type { MarketSyncStatus, SyncScope, SyncStorageMode } from "@/lib/legacyTypes";

export function useMarketSync() {
  const [status, setStatus] = useState<MarketSyncStatus | null>(null);
  const [starting, setStarting] = useState(false);
  const [message, setMessage] = useState("");
  const [revision, setRevision] = useState(0);
  const observed = useRef<string | undefined>(undefined);
  const seq = useRef(0);
  const pending = useRef(false);

  useEffect(() => {
    const ac = new AbortController();
    let timer: ReturnType<typeof setTimeout>;
    const poll = async () => {
      const my = seq.current;
      try {
        const next = await backend.marketSyncStatus(ac.signal);
        if (ac.signal.aborted || my !== seq.current) return;
        setStatus(next);
        const finished = next.tasks.filter(t => t.finished_at).at(-1)?.finished_at ?? "";
        if (finished && observed.current !== undefined && finished !== observed.current) setRevision(n => n + 1);
        observed.current = finished;
        if (!next.running && status?.running) {
          setMessage(next.last_error || "同步完成");
        }
      } catch (error) {
        if (!ac.signal.aborted) setMessage(error instanceof Error ? error.message : "读取同步进度失败");
      } finally {
        if (!ac.signal.aborted && status?.running) timer = setTimeout(poll, 3000);
      }
    };
    void poll();
    return () => { ac.abort(); clearTimeout(timer); };
  }, [status?.running]);

  const start = useCallback(async (
    scope: SyncScope,
    opts?: string | { flowDate?: string; years?: number; storage?: SyncStorageMode },
  ) => {
    if (pending.current || status?.running) return;
    pending.current = true;
    seq.current++;
    setStarting(true);
    setMessage("");
    try {
      const res = await backend.triggerMarketSync(scope, opts);
      setStatus(res.status);
      setMessage(res.message);
    } catch (error) {
      setMessage(error instanceof Error ? error.message : "启动同步失败");
    } finally {
      pending.current = false;
      setStarting(false);
    }
  }, [status?.running]);

  const active = status?.tasks.find(t => t.status === "running");
  const info = status?.running ? `正在同步${active ? " · " + active.label : ""}` : message || status?.last_error;
  return { status, busy: starting || !!status?.running, info, revision, start };
}
