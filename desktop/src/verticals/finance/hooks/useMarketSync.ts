import { useCallback, useEffect, useRef, useState } from "react";
import { backend } from "@/lib/backend";
import type { MarketPrunePreview, MarketSyncStatus, SyncScope, SyncStorageMode } from "@/lib/legacyTypes";

export function formatStorageBytes(bytes: number): string {
  if (!Number.isFinite(bytes) || bytes <= 0) return "0 MB";
  const gb = 1024 * 1024 * 1024;
  const mb = 1024 * 1024;
  if (bytes >= gb) return `${(bytes / gb).toFixed(2)} GB`;
  if (bytes >= mb) return `${(bytes / mb).toFixed(1)} MB`;
  return `${Math.max(1, Math.round(bytes / 1024))} KB`;
}

export function useMarketSync() {
  const [status, setStatus] = useState<MarketSyncStatus | null>(null);
  const [starting, setStarting] = useState(false);
  const [pruning, setPruning] = useState(false);
  const [prunePreview, setPrunePreview] = useState<MarketPrunePreview | null>(null);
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
    if (pending.current || status?.running || pruning) return;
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
  }, [status?.running, pruning]);

  const clearPrunePreview = useCallback(() => {
    setPrunePreview(null);
  }, []);

  const previewPrune = useCallback(async (opts: { keepYears?: number; coldStockOnly?: boolean }) => {
    if (pruning) return null;
    setPruning(true);
    setMessage("");
    try {
      const preview = await backend.previewMarketPrune(opts);
      setPrunePreview(preview);
      return preview;
    } catch (error) {
      setPrunePreview(null);
      setMessage(error instanceof Error ? error.message : "预览清理范围失败");
      return null;
    } finally {
      setPruning(false);
    }
  }, [pruning]);

  const applyPrune = useCallback(async (opts: { keepYears?: number; coldStockOnly?: boolean }) => {
    if (pending.current || status?.running || pruning) return null;
    pending.current = true;
    seq.current++;
    setPruning(true);
    setMessage("");
    try {
      const res = await backend.applyMarketPrune({ ...opts, confirm: true });
      setStatus(res.status);
      setRevision(n => n + 1);
      setPrunePreview(null);
      const r = res.result;
      const freed = formatStorageBytes(r.reclaimed_bytes);
      const daysText = r.deleted_days.toLocaleString("zh-CN");
      if (r.mode === "cold_stock_only") {
        setMessage(`已清理 ${daysText} 个冷交易日逐股明细，释放 ${freed}`);
      } else {
        setMessage(`已清理 ${r.cutoff_day ?? ""} 之前共 ${daysText} 个交易日，释放 ${freed}`);
      }
      return res;
    } catch (error) {
      setMessage(error instanceof Error ? error.message : "清理历史数据失败");
      return null;
    } finally {
      pending.current = false;
      setPruning(false);
    }
  }, [status?.running, pruning]);

  const active = status?.tasks.find(t => t.status === "running");
  const info = pruning
    ? "正在处理历史数据清理…"
    : status?.running
      ? `正在同步${active ? " · " + active.label : ""}`
      : message || status?.last_error;

  return {
    status,
    busy: starting || !!status?.running,
    pruning,
    prunePreview,
    info,
    revision,
    start,
    previewPrune,
    applyPrune,
    clearPrunePreview,
  };
}
