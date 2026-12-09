import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { RotateCcw, Loader2, AlertCircle } from "lucide-react";
import { backend } from "@/lib/backend";
import { EChart } from "@/components/ui/EChart";
import { GlassCard } from "@/components/ui/GlassCard";
import { usePalette } from "@/components/ui/chartPalette";
import { buildMarketTrendOption, type McapMode, type TrendChartType } from "@/lib/marketTrendOption";
import type { MarketFilter, MarketTrendsResponse, TrendInterval, TurnoverScope } from "@/lib/legacyTypes";
import { cn } from "@/lib/utils";

export const TREND_INDEX_OPTIONS: { code: string; label: string }[] = [
  { code: "399317", label: "国证A指 (399317)" },
  { code: "000001.SH", label: "上证综指 (000001)" },
  { code: "399001.SZ", label: "深证成指 (399001)" },
  { code: "399106.SZ", label: "深证综指 (399106)" },
  { code: "899050.BJ", label: "北证50 (899050)" },
  { code: "000300", label: "沪深300 (000300)" },
  { code: "000905", label: "中证500 (000905)" },
  { code: "000852", label: "中证1000 (000852)" },
  { code: "399006", label: "创业板指 (399006)" },
  { code: "000688", label: "科创50 (000688)" },
];

const TURNOVER_SCOPES: { key: TurnoverScope; label: string }[] = [
  { key: "ALL_A", label: "沪深京A" },
  { key: "HS_A", label: "沪深A" },
  { key: "EXCHANGE_TOTAL", label: "交易所股票合计" },
  { key: "EXCHANGE_A", label: "交易所A股" },
];

type RangeKey = "1m" | "3m" | "1y" | "all" | "sel1m" | "custom";

interface ViewSnapshot {
  from?: string;
  to?: string;
  interval: TrendInterval;
  rangeKey: RangeKey;
}

function shiftDays(isoDate: string, days: number): string {
  const d = new Date(`${isoDate}T00:00:00Z`);
  if (Number.isNaN(d.getTime())) return isoDate;
  d.setUTCDate(d.getUTCDate() + days);
  return d.toISOString().slice(0, 10);
}

interface Props {
  revision?: number;
  selectedDate: string | null;
  market: MarketFilter;
  indexCode: string;
  onIndexChange: (code: string) => void;
  onSelectDate: (date: string) => void;
}

const MAX_HISTORY = 30;

export function MarketTrendChart({ selectedDate, market, indexCode, onIndexChange, onSelectDate, revision }: Props) {
  const palette = usePalette();
  const [chartType, setChartType] = useState<TrendChartType>("kline");
  const [interval, setInterval] = useState<TrendInterval>("auto");
  const [rangeKey, setRangeKey] = useState<RangeKey>("3m");
  const [customFrom, setCustomFrom] = useState<string | undefined>(undefined);
  const [customTo, setCustomTo] = useState<string | undefined>(undefined);
  const [history, setHistory] = useState<ViewSnapshot[]>([]);
  const [turnoverScope, setTurnoverScope] = useState<TurnoverScope>("ALL_A");

  const [showConnect, setShowConnect] = useState(false);
  const [showFlow, setShowFlow] = useState(false);
  const [showMcap, setShowMcap] = useState(false);
  const [mcapMode, setMcapMode] = useState<McapMode>("total");
  const [showEvents, setShowEvents] = useState(false);
  const [eventBar, setEventBar] = useState<string | null>(null);

  const [data, setData] = useState<MarketTrendsResponse | null>(null);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const seqRef = useRef(0);

  // 计算实际请求的 from / to
  const { reqFrom, reqTo } = useMemo(() => {
    if (rangeKey === "custom") return { reqFrom: customFrom, reqTo: customTo };
    if (rangeKey === "all") return { reqFrom: undefined, reqTo: undefined };
    const anchor = selectedDate ?? data?.date_bounds.max_date ?? new Date().toISOString().slice(0, 10);
    if (rangeKey === "sel1m") return { reqFrom: shiftDays(anchor, -35), reqTo: anchor };
    const latest = data?.date_bounds.max_date ?? anchor;
    if (rangeKey === "1m") return { reqFrom: shiftDays(latest, -35), reqTo: undefined };
    if (rangeKey === "3m") return { reqFrom: shiftDays(latest, -100), reqTo: undefined };
    return { reqFrom: shiftDays(latest, -370), reqTo: undefined };
  }, [rangeKey, customFrom, customTo, selectedDate, data?.date_bounds.max_date]);

  const overlays = useMemo(() => {
    const list: string[] = [];
    if (showConnect) list.push("connect");
    if (showFlow) list.push("flow");
    if (showMcap) list.push("mcap");
    if (showEvents) list.push("events");
    return list;
  }, [showConnect, showFlow, showMcap, showEvents]);

  useEffect(() => {
    const my = ++seqRef.current;
    const ac = new AbortController();
    setLoading(true);
    setError(null);
    setEventBar(null);
    backend
      .marketTrends(
        {
          index: indexCode,
          market,
          interval,
          range: rangeKey === "all" ? "all" : undefined,
          from: reqFrom,
          to: reqTo,
          turnover_scope: turnoverScope,
          overlays,
        },
        ac.signal,
      )
      .then((res) => {
        if (my === seqRef.current) setData(res);
      })
      .catch((e) => {
        if (ac.signal.aborted) return;
        if (my === seqRef.current) setError(e instanceof Error ? e.message : String(e));
      })
      .finally(() => {
        if (my === seqRef.current) setLoading(false);
      });
    return () => ac.abort();
  }, [indexCode, market, interval, reqFrom, reqTo, rangeKey, turnoverScope, overlays, revision]);

  const pushHistory = useCallback(() => {
    setHistory((prev) => {
      const snap: ViewSnapshot = { from: reqFrom, to: reqTo, interval, rangeKey };
      const next = [...prev, snap];
      return next.length > MAX_HISTORY ? next.slice(next.length - MAX_HISTORY) : next;
    });
  }, [reqFrom, reqTo, interval, rangeKey]);

  const applyRange = (nextRange: RangeKey) => {
    if (nextRange === rangeKey && rangeKey !== "custom") return;
    pushHistory();
    setRangeKey(nextRange);
    if (nextRange !== "custom") {
      setCustomFrom(undefined);
      setCustomTo(undefined);
    }
  };

  const applyInterval = (nextInt: TrendInterval) => {
    if (nextInt === interval) return;
    pushHistory();
    setInterval(nextInt);
  };

  const goBack = () => {
    if (history.length === 0) return;
    const last = history[history.length - 1]!;
    setHistory((prev) => prev.slice(0, -1));
    setInterval(last.interval);
    setRangeKey(last.rangeKey);
    setCustomFrom(last.from);
    setCustomTo(last.to);
  };

  const handleChartClick = useCallback(
    (params: unknown) => {
      const p = params as { componentType?: string; data?: { eventBar?: string }; dataIndex?: number } | null;
      if (p?.componentType === "markPoint" && p.data?.eventBar) {
        setEventBar(p.data.eventBar);
        return;
      }
      if (!data || typeof p?.dataIndex !== "number") return;
      const bar = data.bars[p.dataIndex];
      if (!bar) return;
      if (data.resolved_interval === "day") {
        onSelectDate(bar.date);
      } else {
        pushHistory();
        setCustomFrom(bar.start_date);
        setCustomTo(bar.end_date);
        setRangeKey("custom");
        setInterval("day");
      }
    },
    [data, onSelectDate, pushHistory],
  );

  const built = useMemo(() => {
    if (!data || data.bars.length === 0) return null;
    return buildMarketTrendOption({
      data,
      palette,
      chartType,
      selectedDate,
      showConnect,
      showFlow,
      showMcap,
      mcapMode,
      showEvents,
    });
  }, [data, palette, chartType, selectedDate, showConnect, showFlow, showMcap, mcapMode, showEvents]);

  const pillBtn = (active: boolean) =>
    cn(
      "rounded-md border px-2 py-1 text-[11px] transition-colors",
      active
        ? "border-primary/60 bg-primary/15 font-medium text-primary"
        : "border-border/60 text-muted-foreground hover:bg-muted/50 hover:text-foreground",
    );

  return (
    <GlassCard className="space-y-3">
      {/* 第一行：指数、图形类型、周期、时间范围与返回 */}
      <div className="flex flex-wrap items-center gap-2">
        <select
          aria-label="选择走势图指数"
          value={indexCode}
          onChange={(e) => onIndexChange(e.target.value)}
          className="rounded-md border border-border/70 bg-background px-2 py-1 text-xs font-medium text-foreground focus:outline-none focus:ring-1 focus:ring-primary"
        >
          {TREND_INDEX_OPTIONS.map((o) => (
            <option key={o.code} value={o.code}>
              {o.label}
            </option>
          ))}
        </select>

        <div className="inline-flex items-center gap-1">
          {(["kline", "line"] as const).map((t) => (
            <button key={t} type="button" onClick={() => setChartType(t)} className={pillBtn(chartType === t)}>
              {t === "kline" ? "K线" : "收盘线"}
            </button>
          ))}
        </div>

        <div className="inline-flex items-center gap-1">
          {(
            [
              ["auto", "自动"],
              ["day", "日"],
              ["week", "周"],
              ["month", "月"],
            ] as const
          ).map(([k, lab]) => (
            <button key={k} type="button" onClick={() => applyInterval(k)} className={pillBtn(interval === k)}>
              {lab}
            </button>
          ))}
        </div>

        <div className="inline-flex flex-wrap items-center gap-1">
          {(
            [
              ["1m", "近1月"],
              ["3m", "近3月"],
              ["1y", "近1年"],
              ["all", "全部历史"],
              ["sel1m", "截至选中日近1月"],
            ] as const
          ).map(([k, lab]) => (
            <button key={k} type="button" onClick={() => applyRange(k)} className={pillBtn(rangeKey === k)}>
              {lab}
            </button>
          ))}
        </div>

        <button
          type="button"
          onClick={goBack}
          disabled={history.length === 0}
          className="inline-flex items-center gap-1 rounded-md border border-border/60 px-2 py-1 text-[11px] text-muted-foreground hover:text-foreground disabled:opacity-40"
          title="返回上一个时间范围或周期（最多保留 30 步）"
        >
          <RotateCcw className="h-3 w-3" /> 返回上一视图{history.length > 0 ? ` (${history.length})` : ""}
        </button>

        {loading && <Loader2 className="ml-auto h-3.5 w-3.5 animate-spin text-muted-foreground" />}
      </div>

      {/* 第二行：成交额口径 + 按需叠加副图开关 */}
      <div className="flex flex-wrap items-center gap-x-3 gap-y-1.5 border-t border-border/40 pt-2 text-[11px]">
        <label className="inline-flex items-center gap-1.5 text-muted-foreground">
          <span>成交额口径</span>
          <select
            aria-label="选择成交额口径"
            value={turnoverScope}
            onChange={(e) => setTurnoverScope(e.target.value as TurnoverScope)}
            className="rounded border border-border/60 bg-background px-1.5 py-0.5 text-[11px] text-foreground"
          >
            {TURNOVER_SCOPES.map((s) => (
              <option key={s.key} value={s.key}>
                {s.label}
              </option>
            ))}
          </select>
        </label>

        <span className="text-muted-foreground/60">|</span>
        <span className="text-muted-foreground">叠加副图：</span>
        <button type="button" onClick={() => setShowConnect((v) => !v)} className={pillBtn(showConnect)}>
          互联互通(北向/南向)
        </button>
        <button type="button" onClick={() => setShowFlow((v) => !v)} className={pillBtn(showFlow)}>
          大单净流入
        </button>
        <button type="button" onClick={() => setShowMcap((v) => !v)} className={pillBtn(showMcap)}>
          市值
        </button>
        {showMcap && (
          <span className="inline-flex items-center gap-1 rounded-md bg-muted/40 p-0.5">
            {(
              [
                ["total", "总市值"],
                ["base100", "起点100对比"],
                ["corr60", "60日滚动相关"],
              ] as const
            ).map(([m, lab]) => (
              <button
                key={m}
                type="button"
                onClick={() => setMcapMode(m)}
                className={cn(
                  "rounded px-1.5 py-0.5 text-[10px]",
                  mcapMode === m ? "bg-background font-medium text-foreground shadow-sm" : "text-muted-foreground hover:text-foreground",
                )}
              >
                {lab}
              </button>
            ))}
          </span>
        )}
        <button type="button" onClick={() => setShowEvents((v) => !v)} className={pillBtn(showEvents)}>
          事件标记
        </button>
        {showEvents && !!data?.overlays.events?.length && <select aria-label="查看周期事件"
          className="max-w-full rounded border border-border bg-background p-1" value={eventBar ?? ""}
          onChange={e => setEventBar(e.target.value || null)}>
          <option value="">查看周期事件</option>
          {[...new Set(data.overlays.events.map(ev => ev.date))].reverse().map(date => <option key={date}>{date}</option>)}
        </select>}
      </div>

      {/* 图表本体 */}
      {error ? (
        <div className="flex items-center gap-2 rounded-lg border border-destructive/30 bg-destructive/5 p-3 text-xs text-destructive">
          <AlertCircle className="h-4 w-4 shrink-0" /> 大盘走势图加载失败：{error}
        </div>
      ) : !built ? (
        <p className="py-12 text-center text-xs text-muted-foreground">
          {loading ? "正在加载走势数据…" : "当前区间暂无可用历史数据。"}
        </p>
      ) : (
        <EChart option={built.option} height={built.height} onClick={handleChartClick} />
      )}
      {showEvents && eventBar && <section aria-label="所选周期事件" className="rounded-lg border border-border/60 p-3 text-xs">
        <div className="mb-2 flex items-center justify-between"><strong>{eventBar} 所在周期的事件</strong>
          <button type="button" onClick={() => setEventBar(null)}>收起</button>
        </div>
        {data?.overlays.events?.filter(ev => ev.date === eventBar).map(ev => <div key={ev.reaction_date} className="mb-2">
          <p className="text-muted-foreground">{ev.reaction_date} · {ev.categories.join("、")} · {ev.count} 条</p>
          <ul className="list-disc space-y-1 pl-5">{ev.titles.map((title, i) => <li key={i} className="break-words">{title}</li>)}</ul>
        </div>)}
      </section>}

      {/* 底部提示与缺口 */}
      <div className="flex flex-wrap items-center justify-between gap-2 text-[11px] text-muted-foreground">
        <span>
          交互提示：普通滚轮滚页，按住 <kbd className="rounded border border-border px-1">Ctrl</kbd>+滚轮缩放，拖拽平移；
          {showEvents && "点击菱形可查看该周期的完整事件。"}
          {data?.resolved_interval === "day"
            ? "点击日线柱可切换复盘日期。"
            : "当前为周/月线，点击柱子自动下钻至该区间日线。"}
        </span>
        {data && (
          <span>
            实际周期：{data.resolved_interval === "day" ? "日线" : data.resolved_interval === "week" ? "周线" : "月线"} · 共 {data.bars.length} 根
            {data.date_bounds.min_date && data.date_bounds.max_date ? ` · 历史覆盖 ${data.date_bounds.min_date} ~ ${data.date_bounds.max_date}` : ""}
          </span>
        )}
      </div>
      {data?.meta.gaps && data.meta.gaps.length > 0 && (
        <p className="text-[11px] text-warning">数据说明：{data.meta.gaps.join("；")}</p>
      )}
    </GlassCard>
  );
}
