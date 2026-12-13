import { formatStorageBytes, useMarketSync } from "@/hooks/useMarketSync";
import { TradingDatePicker, shanghaiDay, validPickerDate } from "@/components/ui/TradingDatePicker";
import { useState, useEffect, useRef, useMemo, useCallback, type ReactNode } from "react";
import { backend, type PageBlock, type PageResult } from "@/lib/backend";
import { Link, useSearchParams } from "react-router-dom";
import {
  Sparkles, Loader2, AlertCircle, RefreshCw, Gauge, TrendingUp, TrendingDown, Flame, BarChart3,
  Globe, Activity, Landmark, Coins, ChevronLeft, ChevronRight, Database, LineChart, Layers, Link2, ArrowRight,
} from "lucide-react";
import ReactMarkdown from "react-markdown";
import remarkGfm from "remark-gfm";
import { noRemoteImages } from "../../../core/ai/noRemoteImages";
import { PageHeader } from "@/components/ui/PageHeader";
import { useAiPage } from "../../../core/ai/pageContext";
import { GlassCard } from "@/components/ui/GlassCard";
import { Disclaimer } from "@/components/ui/Disclaimer";
import { SegmentedToggle } from "@/components/ui/SegmentedToggle";
import { EChart } from "@/components/ui/EChart";
import { usePalette } from "@/components/ui/chartPalette";
import { api, ApiError, type GlobalIndex } from "@/lib/api";
import { hasLlm, chatStream } from "@/lib/llm";
import { SaveNoteButton } from "@/components/ui/SaveNoteButton";
import { ReviewTiersCard } from "@/components/ReviewTiersCard";
import { TIER_PROMPT_RULES, tiersSummary, type ReviewTiersResult } from "@/lib/reviewTiers";
import { BREADTH_RULE, SPECULATION_RULE, aboveMa, blockOf, parseReview, reviewLines, staleNote, yiText, type ReviewBlockId } from "@/lib/marketReview";
import { MarketTrendChart } from "@/components/legacy/MarketTrendChart";
import { ConnectAndEventsSection, HistoricalFlowSection, HistoricalIndexTrendSection, IntradayStrip, MarketStructureSection } from "@/components/legacy/DailyReviewLegacyBlocks";
import { LegacyInfoTip } from "@/components/legacy/LegacyInfoTip";
import type { DailyReviewLegacyResponse, LegacyIndexSnapshot, MarketFilter } from "@/lib/legacyTypes";
import { cn } from "@/lib/utils";

// A股红涨绿跌。全球市场（美股/港股指数）**也沿用红涨**——与整个看板及东财等中国平台一致，
// 对中国用户最不易看错（Simon 2026-07-05 确认；非国际绿涨惯例，是有意选择，勿改）。
const pctColor = (p: number | null | undefined) =>
  p == null ? "text-muted-foreground/40" : p > 0 ? "text-danger" : p < 0 ? "text-success" : "text-muted-foreground";
const fmt = (v: number | null | undefined, digits = 2) => v == null ? "—" : v.toLocaleString("zh-CN", { maximumFractionDigits: digits });
const pctText = (v: number | null | undefined, digits = 2) => v == null ? "—" : `${v > 0 ? "+" : ""}${v.toFixed(digits)}%`;
const ppText = (v: number | null | undefined, digits = 2) => v == null ? "—" : `${v > 0 ? "+" : ""}${v.toFixed(digits)} pp`;
const shareText = (v: number | null | undefined) => v == null ? "—" : `${(v * 100).toFixed(1)}%`;
const signedYi = (v: number | null | undefined) => v == null ? "—" : `${v > 0 ? "+" : ""}${yiText(v)}`;
const bucketShort = (key: number, label: string) =>
  key === 11 ? "涨停" : key === -11 ? "跌停" : key === 0 ? "平" : key === 10 ? ">9%" : key === -10 ? "<-9%"
    : label.replace(/^涨\s*/, "+").replace(/^跌\s*/, "-");

const METRIC_LABELS: Record<string, string> = {
  balance: "两融余额", financing_balance: "融资余额", securities_balance: "融券余额",
  financing_buy: "融资买入", financing_net_buy: "融资净买入", financing_float_pct: "融资余额占流通市值",
  pe_total: "市盈率", pe_calculation: "市盈率(计算用股本)", dividend_yield_total_percent: "股息率",
  dividend_yield_calculation_percent: "股息率(计算用股本)", treasury_10y_percent: "10 年国债",
};
const retainedText = (items: string[] | undefined, errors: Record<string, string> | undefined) =>
  (items ?? []).map(k => `${METRIC_LABELS[k] ?? k}${errors?.[k] ? `（${errors[k]}）` : ""}`).join("、");

type ViewMode = "live" | "close";

const MARKET_OPTIONS: { key: MarketFilter; label: string }[] = [
  { key: "ALL", label: "全市场" },
  { key: "SSE", label: "沪市" },
  { key: "SZSE", label: "深市" },
  { key: "BSE", label: "北交所" },
];

/** 把不同行情源里的指数代码归一化到 market_trends 接受的代码 */
function normalizeTrendCode(code: string): string {
  const c = code.trim().toUpperCase();
  if (c === "399317" || c === "399317.SZ") return "399317";
  if (c === "000001" || c === "000001.SH" || c === "SH000001") return "000001.SH";
  if (c === "399001" || c === "399001.SZ" || c === "SZ399001") return "399001.SZ";
  if (c === "399106" || c === "399106.SZ" || c === "SZ399106") return "399106.SZ";
  if (c === "899050" || c === "899050.BJ" || c === "BJ899050") return "899050.BJ";
  if (c === "000300" || c === "000300.SH" || c === "SH000300") return "000300";
  if (c === "000905" || c === "000905.SH" || c === "SH000905") return "000905";
  if (c === "000852" || c === "000852.SH" || c === "SH000852") return "000852";
  if (c === "399006" || c === "399006.SZ" || c === "SZ399006") return "399006";
  if (c === "000688" || c === "000688.SH" || c === "SH000688") return "000688";
  return c;
}

function blockWhy(b: PageBlock | undefined): string {
  if (!b) return "这一块没有返回";
  const env = b.envelope as { reason?: unknown; missing?: { reason?: unknown }[] } | undefined;
  const why = b.error ?? (typeof env?.reason === "string" ? env.reason : "") ?? "";
  const miss = Array.isArray(env?.missing) ? String(env!.missing[0]?.reason ?? "") : "";
  return [why || miss || "上游没回数据", b.fallback_error ? `备用来源也没取到:${b.fallback_error}` : ""].filter(Boolean).join(";").slice(0, 200);
}

function Section({ icon: Icon, title, hint, action, children }: { icon: typeof Gauge; title: string; hint?: string; action?: ReactNode; children: ReactNode }) {
  return <section className="mb-8">
    <div className="mb-3 flex flex-wrap items-baseline justify-between gap-x-3 gap-y-1 border-b border-border/60 pb-2">
      <div className="flex flex-wrap items-baseline gap-x-3 gap-y-1">
        <h2 className="flex items-center gap-1.5 text-base font-semibold"><Icon className="h-4 w-4 text-primary" /> {title}</h2>
        {hint && <span className="text-xs text-muted-foreground">{hint}</span>}
      </div>
      {action}
    </div>
    {children}
  </section>;
}

function BlockHead({ title, page, id, date, extra }: { title: string; page: PageResult | null; id: ReviewBlockId; date: string | null; extra?: ReactNode }) {
  const b = blockOf(page, id);
  const stale = staleNote(page, id, date);
  return <div className="mb-2">
    <div className="flex flex-wrap items-baseline gap-x-2 gap-y-0.5">
      <h3 className="text-sm font-semibold">{title}</h3>
      {date && !stale && <span className="text-[11px] text-muted-foreground">{date}</span>}
      {stale && <span className="rounded border border-warning/40 px-1.5 text-[11px] text-warning">{stale}</span>}
      {extra}
    </div>
    {b?.via_fallback && <p className="mt-0.5 text-[11px] text-warning">{b.via_fallback.note}</p>}
  </div>;
}

function Pending({ page, id, done }: { page: PageResult | null; id: ReviewBlockId; done: boolean }) {
  if (!done) return <p className="py-4 text-center text-sm text-muted-foreground/60">加载中…</p>;
  return <p role="status" className="py-4 text-center text-sm text-muted-foreground">这次没取到:{blockWhy(blockOf(page, id))}。不代表没有,可点右上角刷新重试。</p>;
}

function Stat({ k, v, sub, tone, title, tip }: { k: string; v: ReactNode; sub?: ReactNode; tone?: string; title?: string; tip?: string }) {
  return <div className="rounded-lg border border-border/60 bg-muted/20 p-3" title={title}>
    <div className="flex items-center gap-1 text-[11px] text-muted-foreground">
      <span>{k}</span>
      {tip && <LegacyInfoTip title={k} text={tip} />}
    </div>
    <p className={cn("mt-0.5 font-mono text-lg font-bold tabular-nums", tone)}>{v}</p>
    {sub && <p className="mt-0.5 text-[11px] leading-4 text-muted-foreground">{sub}</p>}
  </div>;
}

export function DailyReview({ initialLegacy = null }: { initialLegacy?: DailyReviewLegacyResponse | null } = {}) {
  const [searchParams, setSearchParams] = useSearchParams();
  const urlDateRaw = searchParams.get("date");
  const todayShanghai = shanghaiDay();
  const selectedDate = urlDateRaw && validPickerDate(urlDateRaw) ? urlDateRaw : null;
  const invalidDate = urlDateRaw !== null && (!selectedDate || selectedDate > todayShanghai);

  const marketFromUrl = (() => {
    const raw = searchParams.get("market");
    return raw === "SSE" || raw === "SZSE" || raw === "BSE" ? raw : "ALL";
  })();
  const [market, setMarket] = useState<MarketFilter>(marketFromUrl);
  useEffect(() => { if (marketFromUrl !== market) setMarket(marketFromUrl); }, [marketFromUrl, market]);
  const [trendIndex, setTrendIndex] = useState<string>("399317");

  const fetchingRef = useRef(false);
  const [mode, setMode] = useState<ViewMode>("live");
  const [review, setReview] = useState("");
  const [reviewDay, setReviewDay] = useState<string | null>(null);
  const [reviewLoading, setReviewLoading] = useState(false);
  const [reviewErr, setReviewErr] = useState<string | null>(null);
  const [needConfig, setNeedConfig] = useState(false);
  const [globalIdx, setGlobalIdx] = useState<GlobalIndex[]>([]);
  const [globalErr, setGlobalErr] = useState<string | null>(null);
  const [globalDone, setGlobalDone] = useState(false);

  const [pageMeta, setPageMeta] = useState<PageResult | null>(null);
  const [pageErr, setPageErr] = useState<string | null>(null);
  const [ovDone, setOvDone] = useState(false);

  // M1/M2: 历史库视图与同步状态
  const bizDay = pageMeta ? pageMeta.context.review_date ?? pageMeta.context.last_trading_day : null;
  // Same intent as daily_review_legacy: explicit past Shanghai dates are historical.
  // Today's explicit date and the latest entry keep the live page behavior.
  const isHistorical = selectedDate !== null && selectedDate < todayShanghai;
  const legacyRequestDay = selectedDate;
  const [legacyResponse, setLegacy] = useState<DailyReviewLegacyResponse | null>(initialLegacy);
  // 切换日期后，不能在新查询返回前把上一屏的历史库读数挂在新日期下。
  const legacy = !invalidDate && legacyResponse?.meta.requested_date === legacyRequestDay && legacyResponse.market === market && legacyResponse.meta.is_historical === isHistorical ? legacyResponse : null;
  const [legacyLoading, setLegacyLoading] = useState(false);
  const [legacyErr, setLegacyErr] = useState<string | null>(null);
  const legacySeqRef = useRef(0);

  const sync = useMarketSync();
  const syncStatus = sync.status;

  const loadPage = async (refresh = false, view: ViewMode = mode) => {
    if (fetchingRef.current || reviewLoading) return;
    fetchingRef.current = true;
    setOvDone(false); setPageMeta(null); setPageErr(null);
    setGlobalDone(false); setGlobalErr(null); setGlobalIdx([]);
    const globalTask = api.globalIndices(refresh).then(setGlobalIdx)
      .catch((e) => setGlobalErr(e instanceof Error ? e.message : "全球指数获取失败"))
      .finally(() => setGlobalDone(true));
    const pageTask = backend.reviewDashboard({ ...(refresh ? { refresh: true } : {}), ...(view === "live" ? { mode: "live" as const } : {}) })
      .then(setPageMeta)
      .catch((e) => { setPageMeta(null); setPageErr(e instanceof Error ? e.message : String(e)); })
      .finally(() => setOvDone(true));
    await Promise.allSettled([globalTask, pageTask]);
    fetchingRef.current = false;
  };

  useEffect(() => { if (!invalidDate && !isHistorical) void loadPage(); }, [isHistorical, invalidDate]);

  // 加载历史库每日复盘视图（最新态也同时拉取，用于补齐新增指标与区块 3/4）
  const loadLegacy = useCallback(async (dateParam: string | null, mkt: MarketFilter) => {
    const my = ++legacySeqRef.current;
    setLegacyLoading(true);
    setLegacyErr(null);
    try {
      const res = await backend.dailyReviewLegacy({ ...(dateParam ? { date: dateParam } : {}), market: mkt });
      if (my === legacySeqRef.current) setLegacy(res);
    } catch (e) {
      if (my === legacySeqRef.current) {
        setLegacy(null);
        setLegacyErr(e instanceof Error ? e.message : String(e));
      }
    } finally {
      if (my === legacySeqRef.current) setLegacyLoading(false);
    }
  }, []);

  useEffect(() => {
    if (!invalidDate) void loadLegacy(legacyRequestDay, market);
    else { legacySeqRef.current++; setLegacyLoading(false); }
  }, [legacyRequestDay, market, loadLegacy, sync.revision, invalidDate]);

  const handleSelectDate = useCallback(
    (nextDate: string | null) => {
      setSearchParams((prev) => {
        const next = new URLSearchParams(prev);
        if (nextDate && validPickerDate(nextDate, undefined, shanghaiDay())) next.set("date", nextDate);
        else next.delete("date");
        return next;
      });
      setReview("");
    },
    [setSearchParams],
  );

  const handleMarketChange = useCallback((m: MarketFilter) => {
    setMarket(m);
    setSearchParams((prev) => {
      const next = new URLSearchParams(prev);
      if (m === "ALL") next.delete("market"); else next.set("market", m);
      return next;
    }, { replace: true });
  }, [setSearchParams]);

  const switchMode = (m: ViewMode) => {
    if (m === mode || fetchingRef.current || reviewLoading) return;
    setMode(m);
    setReview("");
    void loadPage(false, m);
  };

  const ctx = pageMeta?.context;
  const R = useMemo(() => parseReview(pageMeta), [pageMeta]);
  const palette = usePalette();

  const [syncYears, setSyncYears] = useState<number>(1);
  const [syncStorage, setSyncStorage] = useState<"compact" | "full">("compact");
  const [pruneTarget, setPruneTarget] = useState<string>("5");
  const lastPrefsKey = useRef<string>("");
  useEffect(() => {
    if (syncStatus?.prefs) {
      const key = `${syncStatus.prefs.years}:${syncStatus.prefs.storage}`;
      if (key !== lastPrefsKey.current) {
        setSyncYears(syncStatus.prefs.years);
        setSyncStorage(syncStatus.prefs.storage);
        lastPrefsKey.current = key;
      }
    }
  }, [syncStatus?.prefs]);
  const pruneOptions = useMemo(() => (
    pruneTarget === "cold_stock_only"
      ? { coldStockOnly: true as const }
      : { keepYears: Number(pruneTarget) }
  ), [pruneTarget]);
  const legacyDay = legacy?.meta.resolved_date;
  const bseClosed = market === "BSE" && Boolean(legacyDay) && legacyDay! < "2021-11-15";
  const sh = legacy?.shortline_history;
  const shAll = market === "ALL" && sh?.available ? sh : undefined;
  const pubPools = market === "ALL" ? (legacy?.public_history?.pools ?? []) : [];
  const pubDabanke = pubPools.find(p => p.provider === "Dabanke");
  const pubBaostock = pubPools.find(p => p.provider === "BaoStock");
  const pubLabel = (provider: "BaoStock" | "Dabanke") =>
    provider === "Dabanke" ? "打板客口径 · 非东财原池" : "BaoStock 沪深非ST复算 · 非东财原池";
  const shLimitFallback = !shAll || (shAll.limit_up == null && shAll.limit_down == null)
    ? (pubDabanke ?? pubBaostock ?? null) : null;
  const shBoardFallback = shAll?.highest_board == null
    ? ((pubDabanke?.highest_board != null ? pubDabanke : null)
      ?? (pubBaostock?.highest_board != null ? pubBaostock : null)) : null;
  const shYestFallback = !shAll || (shAll.money_effect_avg_ret == null && shAll.money_effect_median_ret == null)
    ? ((pubDabanke && (pubDabanke.mean_return_pct != null || pubDabanke.median_return_pct != null) ? pubDabanke : null)
      ?? (pubBaostock && (pubBaostock.mean_return_pct != null || pubBaostock.median_return_pct != null) ? pubBaostock : null)) : null;
  const histMargin = legacy?.margin_history;
  const histVal = legacy?.valuation_history;
  const useValPerfFallback = Boolean(isHistorical && histVal && histVal.pe == null && (histVal.pe_fallback != null || histVal.dy_fallback != null));
  const historicalMultiBoardCount = shAll && shAll.limit_up != null &&
    (shAll.boards_complete ?? shAll.boards.reduce((n, b) => n + b.count, 0) === shAll.limit_up)
    ? shAll.boards.filter(b => b.board >= 2).reduce((n, b) => n + b.count, 0)
    : null;
  const histRows = legacy?.trend_indices?.rows ?? [];
  const histAbove = (field: "above_ma20" | "above_ma60" | "above_ma250") => {
    const valid = histRows.filter(r => r[field] !== null);
    return valid.length ? `${valid.filter(r => r[field] === true).length}/${valid.length}` : "—";
  };
  const mixedLegacyDay = !isHistorical && legacyDay && bizDay && legacyDay !== bizDay ? legacyDay : null;
  const legacySuffix = mixedLegacyDay ? ` · ${mixedLegacyDay.slice(5)}` : isHistorical && legacyDay ? ` · ${legacyDay.slice(5)}` : "";
  const activeDay = isHistorical ? (legacy?.meta.resolved_date ?? selectedDate) : (bizDay ?? legacy?.meta.resolved_date ?? null);

  const [tiers, setTiers] = useState<ReviewTiersResult | null>(null);
  const [tiersErr, setTiersErr] = useState("");
  const [tiersLoading, setTiersLoading] = useState(false);
  const [tiersFor, setTiersFor] = useState<string | null>(null);
  const tiersSeq = useRef(0);
  const loadTiers = async (day: string, refresh: boolean) => {
    const my = ++tiersSeq.current;
    setTiersLoading(true);
    setTiersErr("");
    setTiersFor(null);
    try {
      const r = await backend.reviewTiers({ date: day, refresh });
      if (my === tiersSeq.current) setTiers(r);
    } catch (e) {
      if (my === tiersSeq.current) { setTiers(null); setTiersErr(e instanceof Error ? e.message : String(e)); }
    } finally {
      if (my === tiersSeq.current) { setTiersLoading(false); setTiersFor(day); }
    }
  };
  useEffect(() => {
    if (bizDay && !isHistorical && !invalidDate) void loadTiers(bizDay, false);
    else { tiersSeq.current++; setTiersLoading(false); }
  }, [bizDay, isHistorical, invalidDate]);

  const tiersReady = (typeof isHistorical !== "undefined" && isHistorical) ? true : (bizDay ? tiersFor === bizDay : ovDone);
  const dataReady = (typeof invalidDate === "undefined" || !invalidDate) && ((typeof isHistorical !== "undefined" && isHistorical) ? !legacyLoading && Boolean(legacy) : (globalDone && ovDone && tiersReady));

  const runReview = async () => {
    if (!dataReady || fetchingRef.current || reviewLoading) return;
    setReviewErr(null);
    setNeedConfig(false);
    if (!hasLlm()) { setNeedConfig(true); return; }
    setReviewLoading(true);
    setReview("");
    setReviewDay(typeof activeDay !== "undefined" ? activeDay : bizDay);
    const prompt =
      "请根据这一屏的客观数据（含业务日与各块读法护栏）做一次市场复盘。\n" +
      "按这个顺序写：① 市场处在什么状态（涨跌面、成交量与均值比、指数在中长期均线的什么位置）；② 短线情绪（涨停 / 跌停 / 炸板、昨日涨停今日表现、晋级）；" +
      "③ 中长线（各指数 20 / 60 / 250 日涨跌、离一年高点、两融变化、估值和国债收益率的差）；④ 资金去了哪（行业资金、成交额居前、龙虎榜）。\n" +
      "🔴 硬要求：① 标了【缺口】的块**不要就它下任何结论**，如实说这块没取到；" +
      "② 引用数字时带上它的读法护栏（【读法·xx】那几行），不要把口径丢掉；标了「此刻快照」的块和业务日不是同一天，要说明；" +
      "③ 只做客观陈述与多视角分析，不预测涨跌、不推荐任何标的、不构成投资建议；" +
      TIER_PROMPT_RULES;
    try {
      await chatStream([{ role: "user", content: prompt }], `大盘数据：${dataSummary}`, {
        onDelta: (t) => setReview((r) => r + t),
      });
    } catch (e) {
      setReviewErr(e instanceof ApiError ? e.message : "复盘失败");
    } finally {
      setReviewLoading(false);
    }
  };

  /**
   * 喂给 AI 的那份数据：保持与 daily_review_context.test.ts 兼容，并注入新增的全市场结构、风格差、行业等权、大单净流入、互联互通与当日事件。
   */
  const dataSummary = (() => {
    const lines: string[] = [];
    if (typeof invalidDate !== "undefined" && invalidDate) return "【缺口】复盘日期无效或晚于上海今天，未加载数据。";
    const histMode = typeof isHistorical !== "undefined" ? isHistorical : false;
    const leg = typeof legacy !== "undefined" ? legacy : null;
    const metricLabel = (k: string) => ({
      balance: "两融余额", financing_balance: "融资余额", securities_balance: "融券余额",
      financing_buy: "融资买入", financing_net_buy: "融资净买入", financing_float_pct: "融资余额占流通市值",
      pe_total: "市盈率", pe_calculation: "市盈率(计算用股本)", dividend_yield_total_percent: "股息率",
      dividend_yield_calculation_percent: "股息率(计算用股本)", treasury_10y_percent: "10 年国债",
    }[k] ?? k);
    const retainedTextLocal = (items: string[] | undefined, errs: Record<string, string> | undefined) =>
      (items ?? []).map(k => `${metricLabel(k)}${errs?.[k] ? `（${errs[k]}）` : ""}`).join("、");
    if (!dataReady) lines.push("【加载中】本轮数据尚未全部返回。不要据此作整屏复盘，等待加载结束。");
    if (!histMode) {
      if (ovDone && (pageErr || !pageMeta)) lines.push(`【缺口】这一屏没取到${pageErr ? `（${pageErr}）` : ""}，业务日和各块数据都不可用，不要下结论。`);
      if (ctx?.review_date) lines.push(`【业务日】${ctx.review_date}（${ctx.review_reason ?? ctx.session_phase}）`);
      if (pageMeta?.mixed_ages) {
        const stamps = pageMeta.blocks
          .filter((b) => b.fetched_at)
          .map((b) => `${b.title} ${b.fetched_at!.slice(0, 16).replace("T", " ")}`)
          .join("；");
        lines.push(`⚠️ 这一屏的数据来自不同业务日，跨日比较要当心。各块取数时刻：${stamps || "未记录"}`);
      }
      if (pageMeta) lines.push(...reviewLines(pageMeta, R));
      const gi = globalIdx.filter((i) => i.price !== null && i.change_pct !== null);
      lines.push(gi.length
        ? `【海外指数·腾讯快照，非逐笔实时】${gi.map((i) => `${i.name} ${i.price}（${i.change_pct! > 0 ? "+" : ""}${i.change_pct}%）；取数时间 ${i.fetched_at ?? "未知"}；价格证据 ${i.evidence_id ?? "未提供"}${i.note ? `；读法 ${i.note}` : ""}`).join("；")}`
        : `【海外指数】${globalErr ?? (globalDone ? "未取得可用数据" : "仍在加载")}；没有可引用的数据，不就此下结论。`);
      const missingGlobal = globalIdx.filter((i) => i.price === null || i.change_pct === null);
      if (missingGlobal.length) lines.push(`【海外指数缺口】${missingGlobal.map((i) => i.name).join("、")}报价不完整，不据此下结论。`);
      if (bizDay && tiersErr) lines.push(`【缺口·涨停分档】没取到(${tiersErr}),不分档、不据此下结论`);
      lines.push(...tiersSummary(bizDay && tiers?.date === bizDay ? tiers : null));
      for (const b of pageMeta?.blocks ?? []) {
        if (b.note) lines.push(`【读法·${b.title}】${b.note}`);
        if (b.via_fallback) lines.push(`【备用来源·${b.title}】${b.via_fallback.note}`);
        if (b.status === "failed" || b.status === "missing") lines.push(`【缺口】${b.title} 这次没取到，不要就它下结论`);
        else if (b.status === "partial") lines.push(`【不完整】${b.title} 只取到一部分`);
      }
    } else if (leg?.meta.resolved_date) {
      lines.push(`【历史复盘日】${leg.meta.resolved_date}（市场口径 ${leg.market}；纯实时短线情绪/龙虎榜/全球实时快照不适用，未混入今日数据）`);
    } else {
      lines.push("【缺口】所选历史复盘日的归档视图尚未取得。");
    }
    if (leg && leg.meta.available) {
      const k = leg.kpi;
      const toYi = (v: number | null) => (v == null ? "—" : `${(v / 1e8).toFixed(1)}亿`);
      lines.push(
        `【市场结构与风格·${leg.meta.resolved_date ?? ""}】成交额 ${toYi(k.turnover)}（较前日 ${k.turnover_chg == null ? "—" : `${k.turnover_chg > 0 ? "+" : ""}${toYi(k.turnover_chg)}`}，20日均倍数 ${k.turnover_ma20_ratio != null ? `${k.turnover_ma20_ratio.toFixed(2)}x` : "—"}）；` +
        `${leg.market === "ALL" ? "沪深" : leg.market}个股中位数 ${k.median_pct != null ? `${k.median_pct > 0 ? "+" : ""}${k.median_pct.toFixed(2)}%` : "—"}（涨超3% ${k.above3_pct?.toFixed(1) ?? "—"}%，跌超3% ${k.below3_pct?.toFixed(1) ?? "—"}%）；` +
        `大小盘风格差(300−1000) 当日 ${k.style_spread_1d_pp != null ? `${k.style_spread_1d_pp > 0 ? "+" : ""}${k.style_spread_1d_pp.toFixed(2)}pp` : "—"}，近5日 ${k.style_spread_5d_pp != null ? `${k.style_spread_5d_pp > 0 ? "+" : ""}${k.style_spread_5d_pp.toFixed(2)}pp` : "—"}；` +
        `${leg.market === "ALL" ? "全市场" : leg.market}大单净流入 ${toYi(k.large_net)}（占成交额 ${k.large_net_ratio_pct?.toFixed(2) ?? "—"}%），全单净流入 ${toYi(k.total_net)}。`,
      );
      if (leg.industry_perf.day_top.length > 0) {
        lines.push(`【行业等权涨幅居前·沪深A】${leg.industry_perf.day_top.slice(0, 5).map((x) => `${x.industry}(${x.ew_day_pct != null ? `${x.ew_day_pct > 0 ? "+" : ""}${x.ew_day_pct.toFixed(2)}%` : "—"})`).join("、")}`);
      }
      if (leg.industry_perf.day_bottom.length > 0) {
        lines.push(`【行业等权跌幅居前·沪深A】${leg.industry_perf.day_bottom.slice(0, 5).map((x) => `${x.industry}(${x.ew_day_pct != null ? `${x.ew_day_pct > 0 ? "+" : ""}${x.ew_day_pct.toFixed(2)}%` : "—"})`).join("、")}`);
      }
      if (leg.connect.rows.length > 0) {
        lines.push(`【互联互通】${leg.connect.rows.map((r) => `${r.label} 成交 ${toYi(r.turnover)}${r.buy_sell_status === "available" ? ` 净 ${toYi(r.net)}` : "（净额未披露）"}`).join("；")}`);
      }
      if (leg.events.calendar_top3.length > 0) {
        lines.push(`【当日官方大事预览】${leg.events.calendar_top3.map((e) => `${e.country}·${e.title}`).join("；")}`);
      }
      if (histMode && leg.trend_indices?.rows.length) {
        lines.push(`【历史指数中长期位置·归档】${leg.trend_indices.rows.map((r) =>
          `${r.name} 收 ${r.close ?? "—"}，5日 ${r.r5 == null ? "—" : `${r.r5.toFixed(2)}%`}，20日 ${r.r20 == null ? "—" : `${r.r20.toFixed(2)}%`}，60日 ${r.r60 == null ? "—" : `${r.r60.toFixed(2)}%`}，250日 ${r.r250 == null ? "—" : `${r.r250.toFixed(2)}%`}，年初至今 ${r.ytd == null ? "—" : `${r.ytd.toFixed(2)}%`}，离一年高点 ${r.off_high_pct == null ? "—" : `${r.off_high_pct.toFixed(2)}%`}`).join("；")}`);
        if (leg.trend_indices.note) lines.push(`【读法·历史指数】${leg.trend_indices.note}`);
      }
      if (histMode) {
        const m = leg.margin_history;
        if (m) {
          const amount = (v: number | null) => v == null ? "—" : `${(v / 1e8).toFixed(2)} 亿`;
          lines.push(`【历史两融·全市场（沪深京）】${m.as_of ?? m.date ?? "—"} 两融余额 ${amount(m.balance)}；融资余额 ${amount(m.financing)} · 融券余额 ${amount(m.short)}；融资净买入 ${amount(m.net)}；融资买入 ${amount(m.buy)}；融资偿还 ${amount(m.repay)}；近 5 日融资净买入 ${amount(m.netBuy5)}。余额来源 ${m.source_label}；取数 ${m.fetched_at ?? "—"}。${m.note}${m.flow_note && !m.note.includes(m.flow_note) ? ` ${m.flow_note}` : ""}`);
        } else {
          lines.push(`【缺口】历史两融余额未归档：所选日没有融资归档；不显示 0，也不用实时值补。`);
        }
        const v = leg.valuation_history;
        if (v) {
          let line = `【历史沪深300估值·跨沪深两市】${v.as_of ?? v.date ?? "—"} 市盈率 ${v.pe ?? "—"} 倍（总股本口径；计算用股本 ${v.peCalc ?? "—"} 倍），股息率 ${v.dy ?? "—"}%（计算用股本 ${v.dyCalc ?? "—"}%），10 年国债 ${v.y10 ?? "—"}%（${v.y10Date ?? "—"}）；盈利收益率 1÷PE = ${v.ey ?? "—"}%；股息率−国债 ${v.dySpread ?? "—"}pp、盈利收益率−国债 ${v.eySpread ?? "—"}pp。来源 ${v.source_label}；取数 ${v.fetched_at ?? "—"}。${v.note}`;
          if (v.retained_metrics?.length) line += ` 本次采集失败/缺行：${retainedTextLocal(v.retained_metrics, v.errors)}；已保留同一交易日上次成功值，未用其他日或实时值补。`;
          lines.push(line);
        } else {
          lines.push("【缺口】所选日没有估值归档；不显示 0，也不用实时值补。");
        }
      }
      if (histMode && leg.history_flows?.available) {
        const f = leg.history_flows;
        lines.push(`【历史行业资金·金额新浪/涨跌幅东财】净流入居前 ${f.net_inflow.map(x => `${x.industry}(${x.total_net == null ? "—" : `${(x.total_net / 1e8).toFixed(2)}亿`})`).join("、") || "—"}；净流出居前 ${f.net_outflow.map(x => `${x.industry}(${x.total_net == null ? "—" : `${(x.total_net / 1e8).toFixed(2)}亿`})`).join("、") || "—"}`);
        lines.push(`【历史成交额居前·金额新浪/涨跌幅东财】${f.turnover_top.slice(0, 10).map(x => `${x.name ?? x.symbol}(${x.amount == null ? "—" : `${(x.amount / 1e8).toFixed(2)}亿`})`).join("、") || "—"}`);
        if (f.bucket_covered > 0) lines.push(f.bucket_scope === "ALL"
          ? `【历史涨跌幅分档·21档+独立池】样本 ${f.bucket_sample} 只（全A）；涨停/跌停 ${legacy?.shortline_history?.limit_up ?? "—"}/${legacy?.shortline_history?.limit_down ?? "—"} 是独立池计数，不并入 21 档，不宣称互斥。`
          : `【历史涨跌幅分档·仅21档】样本 ${f.bucket_sample} 只（${f.bucket_scope}）；该口径涨停/跌停池未归档，全国池不混入。`);
        else lines.push("【缺口】历史逐股涨跌幅分档缺少同日样本。");
        if (f.note) lines.push(`【读法·历史资金】${f.note}`);
      } else if (histMode) {
        lines.push(`【缺口·历史逐股资金】${leg.history_flows?.note ?? "该日没有该市场逐股资金归档。"}`);
      }
      if (histMode) {
        if (legacy && legacy.shortline_history?.available) {
          const sh = legacy.shortline_history;
          lines.push(`【历史短线事实·按日压缩】涨停 ${sh.limit_up ?? "—"}、跌停 ${sh.limit_down ?? "—"}、炸板 ${sh.broken ?? "—"}、最高 ${sh.highest_board ?? "—"} 板、1进2 ${sh.promotion_promoted ?? "—"}/${sh.promotion_base ?? "—"}、龙虎榜 ${sh.dragon_rows ?? "—"} 条 / ${sh.dragon_stocks ?? "—"} 只；昨日涨停平均 ${sh.money_effect_avg_ret == null ? "—" : `${sh.money_effect_avg_ret.toFixed(2)}%`}、中位 ${sh.money_effect_median_ret == null ? "—" : `${sh.money_effect_median_ret.toFixed(2)}%`}（不可互换，样本 ${sh.money_effect_sample ?? "—"} 只）；连板分布 ${sh.boards.map(x => `${x.board}板${x.count}`).join("、") || "—"}；${sh.dragon_detail_available ? "龙虎榜同日原始明细可按指针读取，不复制进事实行；" : ""}来自同日快照压缩事实，不含全量池。${sh.note ?? ""}`);
        } else {
          lines.push(`【缺口·历史短线】${leg.shortline_history?.note ?? "该日没有该市场短线事实"}`);
        }
        if (leg.shortline_history?.available) lines.push("【缺口】历史逐日池只有按日压缩的可用字段，完整个股榜单未在本页展开；缺字段见各项读数。" );
      }
      if (leg.meta.gaps.length > 0) {
        lines.push(`【读法·历史库缺口】${leg.meta.gaps.join("；")}`);
      }
    }
    return lines.join("\n");
  })();

  useAiPage({
    key: "daily-review",
    title: "每日复盘",
    context: `大盘数据：${dataSummary}`,
    suggestions: ["市场现在处在什么状态", "今天大小盘风格和行业等权分化如何", "大单资金与互联互通有何特点"],
  });

  const { breadth: B, short: S, trend: T, margin: M, valuation: V, flow: F, turnover: TV, dragon: D } = R;
  const idx = T?.indices ?? [];
  const aboveCount = (key: "ma20" | "ma60" | "ma250") => {
    const known = idx.map((i) => aboveMa(i.close, i[key])).filter((x): x is boolean => x !== null);
    return known.length ? `${known.filter(Boolean).length}/${known.length}` : "—";
  };

  // 合并展示主要 A 股指数卡片（保证国证A指 399317 与深证综指 399106 齐备）
  const mergedIndices = useMemo(() => {
    type CardIdx = {
      code: string;
      trendCode: string;
      name: string;
      close: number | null;
      chg: number | null;
      legacyFields: string;
      r20?: number | null;
      r60?: number | null;
    };
    const byCode = new Map<string, CardIdx>();
    // 1. 先放入历史库指数（含国证A指、上证综指、深证成指、深证综指、北证50）
    for (const li of legacy?.indices ?? []) {
      const tc = normalizeTrendCode(li.code);
      byCode.set(tc, {
        code: li.code,
        trendCode: tc,
        name: li.name,
        close: li.close,
        chg: li.change_pct,
        legacyFields: "点位、涨跌",
      });
    }
    // 2. 非历史态时，叠加实时中长线指数（沪深300、中证1000、创业板指、科创50 等，同时补充 20/60日涨跌）
    if (!isHistorical) {
      for (const ti of idx) {
        const tc = normalizeTrendCode(ti.code);
        const existing = byCode.get(tc);
        byCode.set(tc, {
          code: ti.code,
          trendCode: tc,
          name: existing?.name ?? ti.name,
          close: ti.close ?? existing?.close ?? null,
          chg: ti.chg ?? existing?.chg ?? null,
          legacyFields: [ti.close == null && existing?.close != null && "点位", ti.chg == null && existing?.chg != null && "涨跌"].filter(Boolean).join("、"),
          r20: ti.r20,
          r60: ti.r60,
        });
      }
    }
    // 排序：国证A指优先，其余按常见顺序
    const order = ["399317", "000001.SH", "399001.SZ", "399106.SZ", "000300", "000905", "000852", "399006", "000688", "899050.BJ"];
    return [...byCode.values()].sort((a, b) => {
      const ia = order.indexOf(a.trendCode);
      const ib = order.indexOf(b.trendCode);
      return (ia === -1 ? 99 : ia) - (ib === -1 ? 99 : ib);
    });
  }, [legacy?.indices, idx, isHistorical]);

  // 当前选中的日内拆解指数（匹配 trendIndex，否则回退到国证A指或第一个）
  const activeIntradayIndex: LegacyIndexSnapshot | null = useMemo(() => {
    const list = legacy?.indices ?? [];
    if (list.length === 0) return null;
    return list.find((x) => normalizeTrendCode(x.code) === trendIndex)
      ?? list.find((x) => x.code === "399317")
      ?? list[0]!;
  }, [legacy?.indices, trendIndex]);

  const distOption = useMemo(() => !isHistorical && B && B.buckets.length ? {
    grid: { left: 36, right: 8, top: 18, bottom: 24 },
    tooltip: { trigger: "axis", backgroundColor: palette.tooltipBg, textStyle: { color: palette.tooltipText },
      formatter: (ps: { dataIndex: number; value: number }[]) => `${B.buckets[ps[0]!.dataIndex]!.label}:${ps[0]!.value} 只` },
    xAxis: { type: "category", data: B.buckets.map((b) => bucketShort(b.key, b.label)), axisLabel: { color: palette.text, fontSize: 10, interval: 0, hideOverlap: false }, axisLine: { lineStyle: { color: palette.axis } } },
    yAxis: { type: "value", axisLabel: { color: palette.text, fontSize: 10 }, splitLine: { lineStyle: { color: palette.grid } } },
    series: [{ type: "bar", data: B.buckets.map((b) => ({ value: b.count, itemStyle: { color: b.key > 0 ? palette.rise : b.key < 0 ? palette.fall : palette.benchmark } })), label: { show: true, position: "top", fontSize: 9, color: palette.text } }],
  } : null, [isHistorical, B, palette]);

  const marginSeries = isHistorical ? (histMargin?.series ?? []) : (M?.series ?? []);
  const marginOption = useMemo(() => marginSeries.length ? {
    grid: { left: 56, right: 12, top: 16, bottom: 28 },
    tooltip: { trigger: "axis", backgroundColor: palette.tooltipBg, textStyle: { color: palette.tooltipText }, valueFormatter: (v: unknown) => `${fmt(Number(v), 0)} 亿` },
    xAxis: { type: "category", data: marginSeries.map((x) => x.date.slice(5)), axisLabel: { color: palette.text, fontSize: 10 }, axisLine: { lineStyle: { color: palette.axis } } },
    yAxis: { type: "value", scale: true, axisLabel: { color: palette.text, fontSize: 10, formatter: (v: number) => `${fmt(v, 0)}` }, splitLine: { lineStyle: { color: palette.grid } } },
    series: [{ type: "line", name: "两融余额", showSymbol: false, connectNulls: false, data: marginSeries.map((x) => (x.balance === null ? null : Math.round(x.balance / 1e8))), lineStyle: { color: palette.primary, width: 2 }, itemStyle: { color: palette.primary } }],
  } : null, [marginSeries, palette]);

  const flowIn = F ? F.rows.filter((x) => x.net !== null && x.net > 0).slice(0, 8) : [];
  const flowOut = F ? F.rows.filter((x) => x.net !== null && x.net < 0).sort((a, b) => a.net! - b.net!).slice(0, 8) : [];
  const lianban = S ? S.stocks.filter((x) => (x.boards ?? 0) >= 2) : [];
  const hasIndustry = !!TV?.rows.some((r) => r.industry);
  const hasMcap = !!TV?.rows.some((r) => r.mcap !== null);

  const legKpi = legacy?.kpi;
  const liveStyle = useMemo(() => {
    if (isHistorical || !T || !bizDay || T.date !== bizDay) return null;
    const hs300 = T.indices.find((i) => normalizeTrendCode(i.code) === "000300");
    const csi1000 = T.indices.find((i) => normalizeTrendCode(i.code) === "000852");
    if (!hs300 || !csi1000) return null;
    return {
      day: T.date,
      hs300: { day: hs300.chg, cum5: hs300.r5 },
      csi1000: { day: csi1000.chg, cum5: csi1000.r5 },
      d1: hs300.chg != null && csi1000.chg != null ? hs300.chg - csi1000.chg : null,
      d5: hs300.r5 != null && csi1000.r5 != null ? hs300.r5 - csi1000.r5 : null,
    };
  }, [isHistorical, T, bizDay]);
  const style1d = legKpi?.style_spread_1d_pp ?? liveStyle?.d1 ?? null;
  const style5d = legKpi?.style_spread_5d_pp ?? liveStyle?.d5 ?? null;
  const nav = legacy?.calendar_nav;
  const legMarketRow = useMemo(() => {
    if (!legacy || legacy.market_compare.length === 0) return null;
    if (market === "ALL") {
      const applicable = legacy.market_compare.filter(r=>r.market !== "BSE" || (legacy.meta.resolved_date ?? "") >= "2021-11-15");
      const hasUp = applicable.length > 0 && applicable.every((r) => r.up_count != null);
      const hasDown = applicable.length > 0 && applicable.every((r) => r.down_count != null);
      const hasComp = applicable.length > 0 && applicable.every((r) => r.comparable_count != null);
      const up = hasUp ? applicable.reduce((s, r) => s + (r.up_count ?? 0), 0) : null;
      const down = hasDown ? applicable.reduce((s, r) => s + (r.down_count ?? 0), 0) : null;
      const comp = hasComp ? applicable.reduce((s, r) => s + (r.comparable_count ?? 0), 0) : null;
      return { up, down, upRatio: up != null && comp != null && comp > 0 ? (up / comp) * 100 : null };
    }
    const row = legacy.market_compare.find((r) => r.market === market);
    return row ? { up: row.up_count, down: row.down_count, upRatio: row.up_ratio_pct } : null;
  }, [legacy, market]);
  const useLiveBreadth = !isHistorical && market === "ALL" && B?.up != null && B.down != null;
  // 实时 trend 块偶尔只到上一交易日（当天成交额源断连）。同业务日的归档已经
  // 有完整成交额时，宁可用归档并标明日期，也不把上一交易日的量挂到今天。
  const useLegacyTurnover = !isHistorical && !!bizDay && legacy?.meta.resolved_date === bizDay
    && T?.amountDate !== bizDay && legKpi?.turnover != null;
  const useLiveTurnover = !isHistorical && market === "ALL" && T?.lastAmount != null && !useLegacyTurnover;

  if (invalidDate) return <div><PageHeader title="每日复盘" subtitle="日期无效" /><GlassCard>
    <p role="alert" className="text-warning text-sm">日期必须为有效的 YYYY-MM-DD，不能查看未来日期的每日复盘。</p>
    <button className="mt-3 text-primary text-sm" onClick={()=>handleSelectDate(null)}>返回最新</button>
  </GlassCard></div>;

  return (
    <div>
      <PageHeader
        title="每日复盘"
        subtitle={`${activeDay ? `${activeDay}${!isHistorical && ctx?.live ? "（盘中）" : isHistorical ? "（历史回看）" : ""} · ` : ""}${MARKET_OPTIONS.find(m => m.key === market)?.label ?? "全市场"}复盘总览：状态 KPI、大盘多维走势、市场结构与行业、互联互通、短线情绪与资金去向`}
      />

      {/* 顶栏控制区：历史交易日切换 + 市场口径 + 实时/收盘切换 + 同步状态 */}
      <div className="mb-4 flex flex-wrap items-center gap-2.5">
        {/* 历史交易日切换器 */}
        <div className="inline-flex items-center rounded-lg border border-border/60 bg-background/80 p-0.5 text-xs">
          <button
            type="button"
            disabled={!nav?.prev_date || legacyLoading}
            onClick={() => nav?.prev_date && handleSelectDate(nav.prev_date)}
            className="rounded px-1.5 py-1 text-muted-foreground hover:bg-muted hover:text-foreground disabled:opacity-40"
            title={nav?.prev_date ? `上一交易日 ${nav.prev_date}` : "无更早交易日"}
            aria-label="上一交易日"
          >
            <ChevronLeft className="h-3.5 w-3.5" />
          </button>
          <TradingDatePicker label="选择复盘交易日" value={(isHistorical ? legacy?.meta.resolved_date : selectedDate) ?? selectedDate ?? activeDay ?? shanghaiDay()}
            min={nav?.min_date ?? undefined} onChange={handleSelectDate} />
          <button
            type="button"
            disabled={!nav?.next_date || legacyLoading}
            onClick={() => nav?.next_date && handleSelectDate(nav.next_date)}
            className="rounded px-1.5 py-1 text-muted-foreground hover:bg-muted hover:text-foreground disabled:opacity-40"
            title={nav?.next_date ? `下一交易日 ${nav.next_date}` : "已是最新交易日"}
            aria-label="下一交易日"
          >
            <ChevronRight className="h-3.5 w-3.5" />
          </button>
          {isHistorical && (
            <button
              type="button"
              onClick={() => handleSelectDate(null)}
              className="ml-0.5 rounded bg-primary/15 px-2 py-0.5 text-[11px] font-medium text-primary hover:bg-primary/25"
            >
              最新
            </button>
          )}
        </div>

        {/* 市场口径切换 */}
        <SegmentedToggle<MarketFilter>
          label="市场口径"
          value={market}
          onChange={handleMarketChange}
          options={MARKET_OPTIONS}
        />

        {/* 非历史态保留原实时/上一收盘切换 */}
        {!isHistorical && ctx?.live_available && (
          <SegmentedToggle<ViewMode>
            label="看哪一天"
            value={ctx.live ? "live" : "close"}
            disabled={!dataReady || reviewLoading}
            onChange={switchMode}
            options={[{ key: "live", label: "今天 · 盘中" }, { key: "close", label: "上一个交易日 · 完整" }]}
          />
        )}

        <button
          type="button"
          onClick={() => {
            if (!isHistorical) {
              void loadPage(true);
              void sync.start("market_close");
            }
            void loadLegacy(legacyRequestDay, market);
          }}
          disabled={reviewLoading || (!isHistorical && (fetchingRef.current || sync.busy)) || legacyLoading}
          className="inline-flex items-center gap-1.5 rounded-lg border border-border/60 px-2.5 py-1 text-xs text-muted-foreground hover:text-foreground disabled:opacity-50"
          title="不用缓存，重新取这一屏"
        >
          <RefreshCw className={cn("h-3.5 w-3.5", ((!isHistorical && !dataReady) || legacyLoading) && "animate-spin")} /> 刷新
        </button>

        {/* 历史库同步 Split Button：日常增量一键直达 + 历史与存储管理面板 */}
        <div className="ml-auto flex flex-wrap items-center gap-2 text-[11px] text-muted-foreground">
          {syncStatus && (
            <span title={syncStatus.last_ok_at ? `上次成功同步：${syncStatus.last_ok_at}` : "尚未记录同步时间"}>
              指数归档至 {syncStatus.db_latest_day ?? "—"}
              {syncStatus.last_ok_at && ` · 同步于 ${new Date(syncStatus.last_ok_at).toLocaleString("zh-CN", { timeZone: "Asia/Shanghai", hour12: false })}`}
            </span>
          )}
          <div className="inline-flex items-stretch">
            <button
              type="button"
              onClick={() => void sync.start("all")}
              disabled={sync.busy || sync.pruning}
              className="inline-flex items-center gap-1 rounded-l-lg border border-border/60 bg-primary/10 px-2.5 py-1 text-[11px] font-medium text-foreground hover:bg-primary/20 disabled:opacity-50"
              title="一键拉取最新交易日增量数据"
            >
              <Database className={cn("h-3 w-3", sync.busy && "animate-pulse text-primary")} />
              {syncStatus?.running ? "同步中…" : "日常增量同步"}
            </button>
            <details className="relative">
              <summary
                className="inline-flex h-full cursor-pointer list-none items-center gap-1 rounded-r-lg border border-l-0 border-border/60 px-2 py-1 text-[11px] text-muted-foreground hover:text-foreground"
                title="历史回溯补拉与存储空间清理"
              >
                历史与存储 ▾
              </summary>
              <div className="absolute right-0 z-30 mt-1.5 w-80 space-y-3 rounded-xl border border-border bg-card p-3.5 text-xs text-foreground shadow-lg">
                {/* 区块 1：历史回溯补拉 */}
                <div className="space-y-2">
                  <div className="text-[11px] font-semibold text-foreground">历史回溯补拉</div>
                  <div className="space-y-1">
                    <label className="block text-[11px] font-medium text-muted-foreground" htmlFor="daily-review-sync-years">
                      回溯范围
                    </label>
                    <select
                      id="daily-review-sync-years"
                      aria-label="回溯范围"
                      value={syncYears}
                      onChange={(e) => setSyncYears(Number(e.target.value))}
                      disabled={sync.busy || sync.pruning}
                      className="w-full rounded-md border border-border/70 bg-background px-2 py-1 text-xs"
                    >
                      {[1, 2, 3, 4, 5, 6, 7, 8, 9, 10].map((y) => (
                        <option key={y} value={y}>近 {y} 年</option>
                      ))}
                    </select>
                  </div>
                  <div className="space-y-1">
                    <label className="block text-[11px] font-medium text-muted-foreground" htmlFor="daily-review-sync-storage">
                      存储模式
                    </label>
                    <select
                      id="daily-review-sync-storage"
                      aria-label="存储模式"
                      value={syncStorage}
                      onChange={(e) => setSyncStorage(e.target.value === "full" ? "full" : "compact")}
                      disabled={sync.busy || sync.pruning}
                      className="w-full rounded-md border border-border/70 bg-background px-2 py-1 text-xs"
                    >
                      <option value="compact">精简模式（默认，个股按需拉取）</option>
                      <option value="full">完整审计模式</option>
                    </select>
                  </div>
                  <p className="text-[11px] leading-relaxed text-muted-foreground">
                    已有日期不重复拉取，仅补缺失/新增交易日
                  </p>
                  <button
                    type="button"
                    onClick={() => void sync.start("range", { years: syncYears, storage: syncStorage })}
                    disabled={sync.busy || sync.pruning}
                    className="w-full rounded-lg bg-primary px-2.5 py-1.5 text-xs font-medium text-primary-foreground hover:bg-primary/90 disabled:opacity-50"
                  >
                    {syncStatus?.running ? "同步中…" : `按近 ${syncYears} 年增量补拉`}
                  </button>
                </div>

                {/* 分隔线 + 区块 2：历史数据清理 */}
                <div className="space-y-2 border-t border-border/60 pt-3">
                  <div className="text-[11px] font-semibold text-foreground">历史数据清理</div>
                  <div className="space-y-1">
                    <label className="block text-[11px] font-medium text-muted-foreground" htmlFor="daily-review-prune-target">
                      清理策略
                    </label>
                    <select
                      id="daily-review-prune-target"
                      aria-label="清理策略"
                      value={pruneTarget}
                      onChange={(e) => {
                        setPruneTarget(e.target.value);
                        sync.clearPrunePreview();
                      }}
                      disabled={sync.busy || sync.pruning}
                      className="w-full rounded-md border border-border/70 bg-background px-2 py-1 text-xs"
                    >
                      {[1, 2, 3, 4, 5, 6, 7, 8, 9].map((y) => (
                        <option key={y} value={String(y)}>仅保留近 {y} 年</option>
                      ))}
                      <option value="cold_stock_only">仅清理 5 日前逐股明细（保留全周期汇总与榜单）</option>
                    </select>
                  </div>
                  <button
                    type="button"
                    onClick={() => void sync.previewPrune(pruneOptions)}
                    disabled={sync.busy || sync.pruning}
                    className="w-full rounded-lg border border-border/70 px-2.5 py-1.5 text-xs font-medium text-foreground hover:bg-muted/40 disabled:opacity-50"
                  >
                    {sync.pruning ? "计算中…" : "预览清理范围"}
                  </button>

                  {sync.prunePreview && !sync.prunePreview.has_deletable_data && (
                    <p className="rounded-lg border border-border/60 bg-muted/20 p-2 text-[11px] text-muted-foreground">
                      当前策略下没有可清理的历史数据。
                    </p>
                  )}

                  {sync.prunePreview && sync.prunePreview.has_deletable_data && (
                    <div className="space-y-2 rounded-lg border border-danger/30 bg-danger/5 p-2.5 text-[11px]">
                      <div className="space-y-0.5 text-foreground">
                        {sync.prunePreview.mode === "cold_stock_only" ? (
                          <div>保留最近 5 个交易日逐股明细{sync.prunePreview.cutoff_day ? `（自 ${sync.prunePreview.cutoff_day} 起）` : ""}</div>
                        ) : (
                          <div>截止日期：<span className="font-mono font-semibold">{sync.prunePreview.cutoff_day}</span>（删除此前记录，自动保留 260 日均线缓冲）</div>
                        )}
                        <div>预计删除：<span className="font-semibold">{sync.prunePreview.days_to_delete.toLocaleString("zh-CN")}</span> 个交易日（{sync.prunePreview.total_rows_to_delete.toLocaleString("zh-CN")} 行）</div>
                        <div>预计释放空间：<span className="font-semibold">{formatStorageBytes(sync.prunePreview.estimated_reclaim_bytes)}</span></div>
                      </div>
                      <p className="text-[10px] leading-relaxed text-muted-foreground">
                        仅清理公开市场历史库，不影响私人持仓、成交与交易日志
                      </p>
                      <button
                        type="button"
                        onClick={() => void sync.applyPrune(pruneOptions)}
                        disabled={sync.busy || sync.pruning}
                        className="w-full rounded-lg bg-danger px-2.5 py-1.5 text-xs font-medium text-white hover:bg-danger/90 disabled:opacity-50"
                      >
                        {sync.pruning ? "清理中…" : "确认清理并回收空间"}
                      </button>
                    </div>
                  )}
                </div>
              </div>
            </details>
          </div>
        </div>
      </div>

      {sync.info && (
        <p role="status" className="mb-3 rounded-lg border border-border/60 bg-muted/20 px-3 py-1.5 text-xs text-muted-foreground">
          {sync.info}
        </p>
      )}

      {isHistorical && (
        <div className="mb-4 rounded-lg border border-primary/40 bg-primary/5 px-3 py-2 text-xs text-foreground">
          当前处于<strong>历史回看模式</strong>（{legacyDay ? "展示交易日 " : "请求日期，待解析 "} <span className="font-mono font-semibold">{legacyDay ?? selectedDate}</span>，市场口径：{MARKET_OPTIONS.find((m) => m.key === market)?.label}）。
          历史指标按归档覆盖展示。
          {legacy?.meta.gaps && legacy.meta.gaps.length > 0 && (
            <span className="ml-2 text-warning">说明：{legacy.meta.gaps.join("；")}</span>
          )}
        </div>
      )}

      {!isHistorical && legacy?.meta.gaps.length ? <p role="status" className="mb-3 text-xs text-warning">
        {legacy.meta.resolved_date} 归档说明 · {legacy.meta.gaps.join("；")}
      </p> : null}

      {legacyErr && (
        <div className="mb-4 rounded-lg border border-warning/40 bg-warning/10 px-3 py-2 text-xs text-warning">
          历史复盘视图未取到：{legacyErr}
        </div>
      )}

      {!isHistorical && pageErr && (
        <div className="mb-4 rounded-lg border border-destructive/40 bg-destructive/10 px-3 py-2 text-xs text-destructive">
          这一屏没取到：{pageErr}
          <span className="ml-1 text-destructive/80">—— 业务日与缺口提示都不可用。</span>
        </div>
      )}

      {!isHistorical && pageMeta && (
        <div className="mb-5 space-y-1 rounded-lg border border-border/60 bg-muted/20 px-3 py-2 text-xs">
          <div className="flex flex-wrap items-center gap-x-4 gap-y-1">
            <span className="text-muted-foreground">
              业务日 <span className="font-medium text-foreground">{bizDay}</span>
              {ctx?.review_reason && <span className="ml-1 text-muted-foreground/70">（{ctx.review_reason}）</span>}
            </span>
            {pageMeta.close_saved_at && <span>收盘快照 · 北京时间 {new Date(pageMeta.close_saved_at).toLocaleTimeString("zh-CN", { timeZone: "Asia/Shanghai", hour12: false })} 保存</span>}
            {pageMeta.mixed_ages && <span className="text-warning">⚠️ 这一屏的数据来自不同业务日，跨日比较要当心</span>}
            {ctx?.realtime_matches_review_day === false && <span className="text-warning">涨跌分布、板块资金、成交额榜三个源只给当天：现在显示的是今天此刻的快照，和业务日不是同一天</span>}
          </div>
          {pageMeta.blocks.some((b) => b.status !== "ok" || b.via_fallback) && (
            <div className="flex flex-wrap gap-x-4 gap-y-1 text-muted-foreground">
              {pageMeta.blocks.filter((b) => b.status === "failed" || b.status === "missing").map((b) => (
                <span key={b.id}><span className="text-warning">缺</span> {b.title}（{blockWhy(b).slice(0, 40)}）</span>
              ))}
              {pageMeta.blocks.filter((b) => b.status === "partial").map((b) =>
                <span key={b.id} className="break-words">{b.title} 只取到一部分（{blockWhy(b)}）</span>)}
              {pageMeta.blocks.filter((b) => b.via_fallback).map((b) => <span key={b.id}>{b.title} 换了备用来源</span>)}
            </div>
          )}
        </div>
      )}

      {/* 0. 市场状态 KPI（原 8 张卡 + 4 张新增全市场深度卡） */}
      <Section icon={Gauge} title="市场状态" hint="一眼看全：涨跌面 · 量能与均额倍数 · 个股体感中位数 · 大小盘风格 · 大单资金 · 市值换手 · 短线与杠杆">
        <div className="grid grid-cols-2 gap-2 sm:grid-cols-4">
          {/* 1. 涨跌面 */}
          <Stat
            k="涨跌面"
            title={useLiveBreadth ? BREADTH_RULE : "上涨家数 ÷ 可比家数(上涨 + 下跌 + 平盘)；与实时块的涨/(涨+跌)分母不同，标签已分开显示。"}
            v={
              useLiveBreadth ? (
                <><span className="text-danger">{B.up ?? "—"}</span> / <span className="text-success">{B.down ?? "—"}</span></>
              ) : legMarketRow ? (
                <><span className="text-danger">{legMarketRow.up ?? "—"}</span> / <span className="text-success">{legMarketRow.down ?? "—"}</span></>
              ) : "—"
            }
            sub={
              useLiveBreadth ? (
                <>涨/(涨+跌) {shareText(B.upShare)}{B.label && <> · <span className="text-primary">{B.label}</span></>}{staleNote(pageMeta, "breadth", B.date) && " · 此刻快照"}</>
              ) : legMarketRow && (legMarketRow.up != null || legMarketRow.down != null) ? (
                <>上涨占比(含平盘) {legMarketRow.upRatio != null ? `${legMarketRow.upRatio.toFixed(1)}%` : "—"} · {legacyDay} 归档{legacy?.stock_dist.counts_source === "stock_archive" ? " · 家数东财涨跌幅" : ""}</>
              ) : (isHistorical ? "该日分所涨跌家数未归档" : ovDone && !legacyLoading ? "没取到" : "加载中")
            }
          />

          {/* 2. 成交额（补全较昨增减与 20 日均倍数） */}
          <Stat
            k={useLiveTurnover ? `两市成交额${T.amountDate ? ` · ${T.amountDate.slice(5)}` : ""}${T.partial ? " · 盘中累计" : ""}`
              : `${MARKET_OPTIONS.find(m => m.key === market)?.label}成交额${legacyDay ? ` · ${legacyDay.slice(5)}` : ""}`}
            v={useLiveTurnover ? yiText(T.lastAmount) : legKpi?.turnover != null ? yiText(legKpi.turnover) : "—"}
            sub={
              !useLiveTurnover ? (
                legKpi?.turnover != null ? (
                  <>
                    较昨 <span className={pctColor(legKpi.turnover_chg)}>{signedYi(legKpi.turnover_chg)}</span>
                    {legKpi.turnover_ma20_ratio != null && <> · 20日均 <span className="font-mono">{legKpi.turnover_ma20_ratio.toFixed(2)}x</span></>}
                  </>
                ) : bseClosed ? "北交所 2021-11-15 开市，所选日期早于开市"
                  : (legacyLoading ? "加载中" : "没取到")
              ) : T.partial ? <>还没收完 · 上一日 {yiText(T.prevAmount)} · 20日均 {yiText(T.ma20)}</>
                : <>比 20 日均 <span className={pctColor(T.vsMa20)}>{pctText(T.vsMa20, 1)}</span> · 60 日均 <span className={pctColor(T.vsMa60)}>{pctText(T.vsMa60, 1)}</span></>
            }
          />

          {/* 新增卡 A：沪深个股中位数与 ±3% 占比 */}
          <Stat
            k={`${market === "ALL" ? "沪深" : MARKET_OPTIONS.find(m => m.key === market)?.label}个股中位数${legacySuffix}`}
            tip={`所选市场有效个股涨跌幅中位数（全市场按沪深口径），以及涨超 3% / 跌超 3% 的家数占比，反映多数个股的真实体感。${legacy?.stock_dist.source === "stock_archive" ? " 该日官方宽度缺失，涨跌幅来自经核验的同日独立行情，金额来自新浪资金表。" : ""}`}
            v={<span className={pctColor(legKpi?.median_pct)}>{pctText(legKpi?.median_pct)}</span>}
            sub={
              legKpi && (legKpi.above3_pct != null || legKpi.below3_pct != null) ? (
                <>
                  涨&gt;3% <span className="text-danger">{legKpi.above3_pct != null ? `${legKpi.above3_pct.toFixed(1)}%` : "—"}</span> · 跌&gt;3%{" "}
                  <span className="text-success">{legKpi.below3_pct != null ? `${legKpi.below3_pct.toFixed(1)}%` : "—"}</span>
                </>
              ) : legacyLoading ? "加载中" : market === "BSE" ? "北交所个股分布未归档" : "该日所选市场个股分布尚未核齐"
            }
          />

          {/* 新增卡 B：大小盘风格差 300-1000 */}
          <Stat
            k={`大小盘风格差 (300−1000)${legacySuffix}`}
            tip="沪深300 涨跌幅减去中证1000 涨跌幅（百分点）：正值表示大盘相对占优，负值表示中小盘相对占优。"
            v={<span className={pctColor(style1d)}>{ppText(style1d)}</span>}
            sub={
              style5d != null ? (
                <>近 5 日累计差 <span className={pctColor(style5d)}>{ppText(style5d)}</span></>
              ) : legacyLoading ? "加载中" : "近 5 日指数收盘数据尚未核齐"
            }
          />

          {/* 新增卡 C：全市场大单/全单净流入 */}
          <Stat
            k={`大单 / 全单净流入${legacySuffix}`}
            tip={legKpi?.flow_note ?? "大单净流入 = 新浪超大单净流入 + 大单净流入。"}
            v={<span className={pctColor(legKpi?.large_net)}>{signedYi(legKpi?.large_net)}</span>}
            sub={
              legKpi && (legKpi.large_net != null || legKpi.total_net != null) ? (
                <>
                  新浪四档 · 占成交额 {legKpi.large_net_ratio_pct != null ? `${legKpi.large_net_ratio_pct.toFixed(2)}%` : "—"} · 全单{" "}
                  <span className={pctColor(legKpi.total_net)}>{signedYi(legKpi.total_net)}</span>
                </>
              ) : legacyLoading ? "加载中" : "该日新浪分档资金尚未核齐"
            }
          />

          {/* 新增卡 D：总/流通市值与换手率 */}
          <Stat
            k={`总市值 / 换手率${legacySuffix}`}
            tip="全市场（或所选交易所）总市值、流通市值及全市场成交额 ÷ 流通市值换手率。"
            v={legKpi?.total_cap != null ? `${(legKpi.total_cap / 1e12).toFixed(2)} 万亿` : "—"}
            sub={
              legKpi ? (
                <>
                  流通 {legKpi.float_cap != null ? `${(legKpi.float_cap / 1e12).toFixed(2)} 万亿` : "—"} · 换手{" "}
                  {legKpi.turnover_rate_pct != null ? `${legKpi.turnover_rate_pct.toFixed(2)}%` : "—"}
                </>
              ) : legacyLoading ? "加载中" : "没取到"
            }
          />

          {/* 历史态把同一业务日的可用事实接到同名顶卡；没有的字段明确留空，不用实时值或净买入代替；东财原池缺失时仅在全市场历史态显式标注公开复算口径 */}
          <Stat
            k={`涨停 / 跌停${legacySuffix}`}
            v={isHistorical
              ? (shAll && (shAll.limit_up != null || shAll.limit_down != null)
                ? <><span className="text-danger">{shAll.limit_up ?? "—"}</span> / <span className="text-success">{shAll.limit_down ?? "—"}</span></>
                : shLimitFallback
                  ? <><span className="text-danger">{shLimitFallback.limit_up ?? "—"}</span> / <span className="text-success">{shLimitFallback.limit_down ?? "—"}</span></>
                  : "—")
              : S ? <><span className="text-danger">{S.zt ?? "—"}</span> / <span className="text-success">{S.dt ?? "—"}</span></> : "—"}
            sub={isHistorical
              ? (shAll && (shAll.limit_up != null || shAll.limit_down != null || shAll.broken != null || shAll.broken_rate != null)
                ? <>炸板 {shAll.broken ?? "—"} · 封板率 {shAll.broken_rate != null ? `${((1 - shAll.broken_rate) * 100).toFixed(1)}%` : "—"} · 全国池 · {shAll.date ?? legacyDay}</>
                : shLimitFallback
                  ? <>炸板 {shLimitFallback.broken ?? "—"} · 封板率 {shLimitFallback.limit_up + shLimitFallback.broken > 0 ? `${((shLimitFallback.limit_up / (shLimitFallback.limit_up + shLimitFallback.broken)) * 100).toFixed(1)}%` : "—"} · {pubLabel(shLimitFallback.provider)}</>
                  : market === "ALL" ? "该日全国涨停/跌停池未归档" : "该日分所涨停池未归档；全国池不混入")
              : S ? <>炸板 {S.zb ?? "—"} · 封板率 {shareText(S.sealRate)}</> : ovDone ? "没取到" : "加载中"}
          />
          <Stat
            k={`连板高度${legacySuffix}`}
            title={SPECULATION_RULE}
            v={isHistorical
              ? (shAll?.highest_board != null ? `${shAll.highest_board} 板`
                : shBoardFallback?.highest_board != null ? `${shBoardFallback.highest_board} 板` : "—")
              : S?.maxBoards != null ? `${S.maxBoards} 板` : "—"}
            sub={isHistorical
              ? (shAll?.highest_board != null
                ? (historicalMultiBoardCount != null ? <>2 板及以上 {historicalMultiBoardCount} 只 · 日期 {legacyDay}</> : "该日缺少完整连板分布")
                : shBoardFallback
                  ? <>{shBoardFallback.multi_board_count != null ? <>2 板及以上 {shBoardFallback.multi_board_count} 只 · </> : null}{pubLabel(shBoardFallback.provider)}</>
                  : "该日缺少完整连板分布")
              : S ? <>2 板及以上 {S.lianban ?? "—"} 只{S.label && <> · 题材热度 <span className="text-primary">{S.label}</span></>}</> : ovDone ? "没取到" : "加载中"}
          />
          <Stat
            k={`昨日涨停今日${legacySuffix}`}
            v={isHistorical
              ? (shAll && (shAll.money_effect_avg_ret != null || shAll.money_effect_median_ret != null)
                ? <span className={pctColor(shAll.money_effect_avg_ret)}>平均 {pctText(shAll.money_effect_avg_ret)} / 中位 {pctText(shAll.money_effect_median_ret)}</span>
                : shYestFallback
                  ? <span className={pctColor(shYestFallback.mean_return_pct ?? null)}>平均 {pctText(shYestFallback.mean_return_pct ?? null)} / 中位 {pctText(shYestFallback.median_return_pct ?? null)}</span>
                  : "—")
              : <span className={pctColor(S?.yesterday?.avg)}>{pctText(S?.yesterday?.avg)}</span>}
            sub={isHistorical
              ? (shAll && (shAll.money_effect_sample != null || shAll.money_effect_avg_ret != null || shAll.money_effect_median_ret != null || shAll.promotion_rate != null)
                ? <>平均与中位不可互换 · 样本 {shAll.money_effect_sample ?? "—"} 只 · 1进2 {shareText(shAll.promotion_rate)}</>
                : shYestFallback
                  ? <>样本 {shYestFallback.returned_size ?? shYestFallback.yesterday_size ?? "—"} 只 · 1进2 {shareText(shYestFallback.first_base && shYestFallback.first_base > 0 && shYestFallback.first_promoted != null ? shYestFallback.first_promoted / shYestFallback.first_base : null)} · {pubLabel(shYestFallback.provider)}</>
                  : "该日昨日涨停池未归档")
              : S?.yesterday ? <>平均涨跌 · 上涨占比 {shareText(S.yesterday.upShare)} · 晋级 {shareText(S.promotionAll?.rate)}</> : ovDone ? "没取到" : "加载中"}
          />
          <Stat
            k={`站上 20 日线的指数${legacySuffix}`}
            title="收盘价 ≥ 均线的指数个数 / 有效指数个数；只计有均线值的指数"
            v={isHistorical ? histAbove("above_ma20") : aboveCount("ma20")}
            sub={isHistorical
              ? (histRows.some(r=>r.above_ma20 != null || r.above_ma60 != null || r.above_ma250 != null) ? <>站上 60 日线 {histAbove("above_ma60")} · 250 日线 {histAbove("above_ma250")} · 仅计有效指数</> : "该日指数均线缺少可计算的日线窗口")
              : <>站上 60 日线 {aboveCount("ma60")} · 250 日线 {aboveCount("ma250")}</>}
          />
          <Stat
            k={`两融余额${isHistorical ? legacySuffix : !isHistorical && M?.date ? ` · ${M.date.slice(5)}` : ""}${isHistorical ? " · 全市场" : ""}`}
            title="全市场（沪深京）两融余额，单位亿元；余额与融资净买入分开，T 日数据 T+1 披露"
            v={isHistorical ? (histMargin?.balance != null ? yiText(histMargin.balance) : "—") : M?.balance != null ? yiText(M.balance) : "—"}
            sub={isHistorical
              ? (histMargin
                ? <>{histMargin.metric_states?.balance === "retained" ? <span className="text-warning">余额沿用上次 · </span> : null}融资余额 {yiText(histMargin.financing)} · 净买入 <span className={pctColor(histMargin.net)}>{signedYi(histMargin.net)}</span> · 截至 {histMargin.as_of ?? legacyDay} · {histMargin.net_note ?? histMargin.flow_note ?? histMargin.note}</>
                : "历史融资余额未归档")
              : M ? <>比 5 个交易日前 <span className={pctColor(M.chg5)}>{signedYi(M.chg5)}</span></> : ovDone ? "没取到" : "加载中"}
          />
          <Stat
            k={`沪深300${isHistorical ? legacySuffix : !isHistorical && V?.date ? ` · ${V.date.slice(5)}` : ""}${isHistorical ? " · 跨沪深两市" : ""}`}
            title={useValPerfFallback
              ? "当日中证官网 XLS 未覆盖，展示中证历史接口 PE-TTM 与 1 年全收益推导股息率（非官网 XLS 总股本口径）；10 年国债来自中债。"
              : "市盈率、股息率来自中证官网(总股本口径);10 年国债来自中债。只是收益率的差,不是估值判断"}
            v={isHistorical
              ? (histVal?.pe != null ? `${histVal.pe} 倍`
                : useValPerfFallback && histVal?.pe_fallback != null ? `${histVal.pe_fallback} 倍` : "—")
              : V?.pe != null ? `${V.pe} 倍` : "—"}
            sub={isHistorical
              ? (histVal
                ? (useValPerfFallback
                  ? <>股息率 {histVal.dy_fallback != null ? `${histVal.dy_fallback.toFixed(2)}%` : "—"} · 10 年国债 {histVal.y10 ?? "—"}%{histVal.metric_states?.treasury_10y_percent === "retained" ? <span className="text-warning">（沿用上次）</span> : null} · 截至 {histVal.as_of ?? legacyDay} · 中证历史(PE-TTM/全收益股息) · 中债</>
                  : <>股息率 {histVal.dy ?? "—"}% · 10 年国债 {histVal.y10 ?? "—"}%{histVal.metric_states?.treasury_10y_percent === "retained" ? <span className="text-warning">（沿用上次）</span> : null} · 截至 {histVal.as_of ?? legacyDay} · 中证/中债</>)
                : "历史沪深300估值未归档")
              : V ? <>股息率 {V.dy ?? "—"}% · 10 年国债 {V.y10 ?? "—"}%</> : ovDone ? "没取到" : "加载中"}
          />
        </div>
      </Section>

      {/* 1. 主要指数 + 日内拆解 */}
      <Section
        icon={TrendingUp}
        title="主要指数"
        hint={`${activeDay ? `截至 ${activeDay}${!isHistorical && ctx?.live ? "(盘中，收盘前还会变)" : ""} · ` : ""}点击任意 A 股指数卡片可联动下方大盘多维走势图`}
      >
        <div className="mb-3 grid grid-cols-2 gap-2.5 sm:grid-cols-3 lg:grid-cols-5">
          {mergedIndices.length === 0
            ? [1, 2, 3, 4, 5].map((i) => (
                <GlassCard key={i} className="p-3">
                  <p className="text-xs text-muted-foreground">{ovDone && !legacyLoading ? "指数没取到" : "加载中…"}</p>
                  <p className="mt-1 font-mono text-lg font-bold text-muted-foreground/40">—</p>
                </GlassCard>
              ))
            : mergedIndices.map((i) => {
                const selected = trendIndex === i.trendCode;
                return (
                  <button
                    key={i.trendCode}
                    type="button"
                    onClick={() => setTrendIndex(i.trendCode)}
                    className={cn(
                      "rounded-xl border p-3 text-left transition-colors",
                      selected
                        ? "border-primary bg-primary/10 shadow-sm"
                        : "border-border/60 bg-card/70 hover:border-primary/40 hover:bg-muted/30",
                    )}
                  >
                    <div className="flex items-center justify-between gap-1">
                      <p className="truncate text-xs font-medium text-muted-foreground">{i.name}</p>
                      <span className="font-mono text-[10px] text-muted-foreground/60">{i.code}</span>
                    </div>
                    <p className={cn("mt-1 font-mono text-lg font-bold tabular-nums", pctColor(i.chg))}>{fmt(i.close)}</p>
                    <p className={cn("font-mono text-xs tabular-nums", pctColor(i.chg))}>{pctText(i.chg)}</p>
                    {mixedLegacyDay && i.legacyFields && <p className="mt-1 text-[11px] text-muted-foreground">{i.legacyFields} · 历史库 {mixedLegacyDay.slice(5)}</p>}
                    {(i.r20 != null || i.r60 != null) && (
                      <p className="mt-1 text-[11px] text-muted-foreground">
                        20日 <span className={pctColor(i.r20)}>{pctText(i.r20, 1)}</span> · 60日 <span className={pctColor(i.r60)}>{pctText(i.r60, 1)}</span>
                      </p>
                    )}
                  </button>
                );
              })}
        </div>

        {/* 选中指数日内 6 项结构拆解条 */}
        <IntradayStrip index={activeIntradayIndex} legacyDay={mixedLegacyDay} />

        {/* 全球市场快照 */}
        <div className="mb-2 flex items-center gap-2">
          <h3 className="flex items-center gap-1.5 text-sm font-semibold"><Globe className="h-4 w-4 text-muted-foreground" /> 全球市场</h3>
          <span className="text-[11px] text-muted-foreground/70">
            {isHistorical ? "历史日期不适用（仅实时快照，未混入历史日）" : "腾讯行情快照 · 非逐笔实时行情"}
          </span>
        </div>
        {isHistorical ? (
          <p className="rounded-lg border border-dashed border-border/60 px-3 py-2 text-xs text-muted-foreground">
            全球市场指数仅提供当日腾讯快照，历史回看模式下已隔离不展示。
          </p>
        ) : (
          <>
            {globalIdx.length === 0 && <p role="status" className="mb-2 text-sm text-muted-foreground">
              {globalErr ?? (globalDone ? "全球指数未取得可用数据，不代表市场没有变化。" : "全球指数加载中…")}
            </p>}
            <div className="grid grid-cols-2 gap-3 sm:grid-cols-5">
              {globalIdx.map((g) => (
                <GlassCard key={g.key} className="p-3">
                  <p className="truncate text-xs text-muted-foreground">{g.name} <span className="text-muted-foreground/40">{g.region}</span></p>
                  <p title={`取数时间：${g.fetched_at ?? "未知"}；价格证据：${g.evidence_id ?? "未取得"}`} className={cn("mt-1 font-mono text-lg font-bold", g.change_pct == null ? "text-foreground" : pctColor(g.change_pct))}>{g.price ?? "—"}</p>
                  <p className={cn("text-xs", g.change_pct == null ? "text-muted-foreground" : pctColor(g.change_pct))}>
                    {g.change_pct == null ? "—" : `${g.change_pct > 0 ? "+" : ""}${g.change_pct}%`}
                  </p>
                  <p className="mt-1 text-[11px] text-muted-foreground">{g.fetched_at ? `取数：${new Date(g.fetched_at).toLocaleString()}` : "取数时间未知"}</p>
                  {g.note && <p role="status" className="mt-1 text-[11px] text-muted-foreground">{g.note}</p>}
                </GlassCard>
              ))}
            </div>
          </>
        )}
      </Section>

      {/* 2. 大盘多维走势图（ECharts 6） */}
      <Section icon={LineChart} title="大盘多维走势图" hint="默认三联：指数K线/收盘 + 成交额(含20日均) + 上涨占比(50%基准)；支持按需叠加副图与周/月下钻">
        <MarketTrendChart
          selectedDate={activeDay}
          revision={sync.revision}
          market={market}
          indexCode={trendIndex}
          onIndexChange={setTrendIndex}
          onSelectDate={(d) => handleSelectDate(d)}
        />
      </Section>

      {/* 3. 市场结构与行业表现（补全） */}
      <Section icon={Layers} title="市场结构与行业表现" hint="分市场成交与涨跌温度条 · 沪深个股分布 · 大小盘5日风格 · 证监会行业等权涨跌与成交份额">
        <MarketStructureSection legacy={legacy} liveBreadth={!isHistorical ? B : null} liveStyle={!isHistorical ? liveStyle : null} liveDay={!isHistorical ? bizDay : null} />
      </Section>

      {/* 4. 互联互通 & 当日事件 */}
      <Section icon={Link2} title="互联互通与当日事件" hint="北向/南向明细 · 官方大事当日预览 · 按发布时段与最早可反应日 7 分组公告清单">
        <ConnectAndEventsSection legacy={legacy} />
      </Section>

      {/* 5. Agent 一键复盘 */}
      <GlassCard glow className="mb-8">
        <div className="flex items-center justify-between">
          <h3 className="flex items-center gap-1.5 font-semibold"><Sparkles className="h-4 w-4 text-primary" /> Agent 复盘</h3>
          <button onClick={runReview} disabled={reviewLoading || !dataReady}
            className="inline-flex items-center gap-1.5 rounded-lg bg-primary/15 px-4 py-2 text-sm font-medium text-primary hover:bg-primary/25 disabled:opacity-50">
            {reviewLoading ? <Loader2 className="h-4 w-4 animate-spin" /> : <Sparkles className="h-4 w-4" />}
            {!dataReady ? "等待本轮数据…" : review ? "重新复盘" : `让 Agent 复盘${activeDay ? ` ${activeDay}` : ""}`}
          </button>
        </div>
        {needConfig && (
          <div className="mt-3 flex items-center gap-2 rounded-lg border border-warning/30 bg-warning/5 p-3 text-sm text-muted-foreground">
            <AlertCircle className="h-4 w-4 shrink-0 text-warning" />
            Agent 还没有可用模型。<Link to="/settings" className="text-primary">先为 Agent 选择模型</Link>，之后一键出复盘。
          </div>
        )}
        {reviewErr && (
          <div className="mt-3 flex items-center gap-2 rounded-lg border border-destructive/30 bg-destructive/5 p-3 text-sm text-destructive">
            <AlertCircle className="h-4 w-4 shrink-0" /> {reviewErr}
          </div>
        )}
        {review ? (
          <>
            <div className="prose prose-sm dark:prose-invert mt-4 max-w-none text-foreground"><ReactMarkdown remarkPlugins={[remarkGfm]} components={noRemoteImages}>{review}</ReactMarkdown></div>
            {!reviewLoading && reviewDay !== activeDay && (
              <p className="mt-3 text-xs text-warning">这份复盘是按 {reviewDay ?? "业务日未知"} 的数据写的，这一屏已经换成 {activeDay ?? "业务日未知"}；要按现在的数据请点「重新复盘」。</p>
            )}
            {!reviewLoading && <div className="mt-3"><SaveNoteButton kind="复盘" title={`每日复盘 ${reviewDay ?? "（业务日未知）"}`} content={review} /></div>}
          </>
        ) : !needConfig && !reviewErr && !reviewLoading ? (
          <p className="mt-3 text-sm text-muted-foreground">
            快速复盘会把这一屏已经取到的客观数据、缺口与读法护栏交给所选模型整理，不会启动完整研究工具链。
            多阶段研究见<Link to="/research" className="text-primary hover:underline">个股研究</Link>。
          </p>
        ) : null}
      </GlassCard>

      {/* 6. 短线情绪（已删除原涨跌分布柱图下方重复的 5 列三所小表） */}
      <Section icon={Flame} title="短线情绪" hint="涨跌分布 · 赚钱效应 / 亏钱效应 · 晋级 · 连板股 · 涨停分档；客观公开榜单，非推荐">
        {!isHistorical && market !== "ALL" && (
          <p className="mb-3 rounded-lg border border-border/60 bg-muted/20 px-3 py-1.5 text-[11px] text-muted-foreground">
            实时涨跌分布、涨停池、成交额榜与行业资金来自全市场公开源，不随上方交易所口径过滤；上方市场口径用于历史库 KPI/结构与指数趋势图。
          </p>
        )}
        {isHistorical ? (
          <GlassCard className="border-dashed border-border/70 bg-muted/10">
            <div className="p-3">
              {shAll?.available && (
                <div className="mb-3 grid gap-2 sm:grid-cols-2 lg:grid-cols-4">
                  <div className="rounded border border-border/50 bg-background/40 px-2 py-1.5">
                    <div className="text-[10px] text-muted-foreground">涨停 / 跌停（全国池）</div>
                    <div className="font-mono text-sm">{shAll.limit_up ?? "—"} / <span className="text-success">{shAll.limit_down ?? "—"}</span></div>
                  </div>
                  <div className="rounded border border-border/50 bg-background/40 px-2 py-1.5">
                    <div className="text-[10px] text-muted-foreground">炸板 / 封板率</div>
                    <div className="font-mono text-sm">{shAll.broken ?? "—"} / {shAll.broken_rate != null ? `${((1 - shAll.broken_rate) * 100).toFixed(1)}%` : "—"}</div>
                  </div>
                  <div className="rounded border border-border/50 bg-background/40 px-2 py-1.5">
                    <div className="text-[10px] text-muted-foreground">最高板 / 1进2</div>
                    <div className="font-mono text-sm">{shAll.highest_board != null ? `${shAll.highest_board} 板` : "—"} / {shAll.promotion_base != null ? `${shAll.promotion_promoted ?? "—"}/${shAll.promotion_base}` : "—"}</div>
                  </div>
                  <div className="rounded border border-border/50 bg-background/40 px-2 py-1.5">
                    <div className="text-[10px] text-muted-foreground">昨日涨停平均 / 中位（不可互换）</div>
                    <div className="font-mono text-sm">{pctText(shAll.money_effect_avg_ret)} / {pctText(shAll.money_effect_median_ret)}</div>
                  </div>
                </div>
              )}
              <div className="mb-2 flex flex-wrap items-baseline justify-between gap-2">
                <h3 className="text-xs font-semibold">涨跌幅分档 · 21 档（不含涨跌停判定）</h3>
                <span className="text-[11px] text-muted-foreground">
                  {legacy?.history_flows?.bucket_covered
                    ? `${legacy.history_flows.bucket_covered} / ${legacy.history_flows.bucket_sample} 只已核对同日涨跌幅 · ${legacy.history_flows.bucket_scope}`
                    : "没有可用的同日涨跌幅审计"}
                </span>
              </div>
              {legacy?.history_flows?.bucket_covered ? (
                <>
                  <div className="grid grid-cols-4 gap-1 sm:grid-cols-6 lg:grid-cols-8">
                    {legacy.history_flows.buckets.filter(b => b.key !== 11 && b.key !== -11).map(b => (
                      <div key={b.key} className="rounded border border-border/50 bg-background/40 px-1.5 py-1">
                        <div className="truncate text-[10px] text-muted-foreground">{b.label}</div>
                        <div className="font-mono text-xs">{b.count ?? "—"}</div>
                      </div>
                    ))}
                  </div>
                  <p className="mt-2 text-[11px] leading-relaxed text-muted-foreground">
                    {legacy.history_flows.bucket_scope === "ALL"
                      ? `21 档来自同日独立行情，样本 ${legacy.history_flows.bucket_sample} 只；涨停/跌停 ${shAll?.limit_up ?? "—"}/${shAll?.limit_down ?? "—"} 是独立池计数，不并入 21 档、不宣称互斥。`
                      : `仅展示本所 ${legacy.history_flows.bucket_sample} 只的 21 档；本所涨停/跌停池未归档，全国池计数不混入本所。`}
                  </p>
                </>
              ) : (
                <p className="py-2 text-center text-xs text-muted-foreground">
                  所选日期没有可用的同日逐股涨跌幅样本，21 档留空。
                </p>
              )}
              <p className="mt-2 text-[11px] leading-relaxed text-muted-foreground">{shAll?.available
                ? `连板分布${shAll.boards_complete ? "" : "（覆盖不完整）"} ${shAll.boards.map(x => `${x.board}板 ${x.count}`).join(" · ") || "—"}；龙虎榜 ${shAll.dragon_rows ?? "—"} 条 / ${shAll.dragon_stocks ?? "—"} 只${shAll.dragon_detail_available ? "（同日原始明细可按指针读取）" : ""}。${shAll.note}`
                : legacy?.shortline_history?.note ?? "短线归档尚未取得。"}</p>
            </div>
          </GlassCard>
        ) : (
          <>
            <GlassCard className="mb-4">
              <BlockHead title="涨跌分布" page={pageMeta} id="breadth" date={B?.date ?? null}
                extra={B && <span className="text-[11px] text-muted-foreground">上涨 {B.up ?? "—"} · 平盘 {B.flat ?? "—"} · 下跌 {B.down ?? "—"} · 涨 5% 以上 {B.up5 ?? "—"} · 跌 5% 以上 {B.down5 ?? "—"}</span>} />
              {!distOption ? <Pending page={pageMeta} id="breadth" done={ovDone} /> : <EChart option={distOption} height={220} />}
            </GlassCard>

            {!S ? <GlassCard className="mb-4"><Pending page={pageMeta} id="sentiment" done={ovDone} /></GlassCard> : <>
              <div className="mb-4 grid gap-3 md:grid-cols-2">
                <GlassCard className="min-w-0">
                  <BlockHead title="赚钱效应" page={pageMeta} id="yzt" date={S.dates.yzt} />
                  <div className="grid grid-cols-3 gap-2">
                    <Stat k="昨日涨停今日平均" v={<span className={pctColor(S.yesterday?.avg)}>{pctText(S.yesterday?.avg)}</span>} sub={`中位数 ${pctText(S.yesterday?.median)}`} />
                    <Stat k="其中上涨的" v={shareText(S.yesterday?.upShare)} sub={S.yesterday ? `${S.yesterday.up} 涨 / ${S.yesterday.down} 跌` : "没取到"} />
                    <Stat k="晋级(又涨停)" v={shareText(S.promotionAll?.rate)} sub={S.promotionAll ? `${S.promotionAll.promoted} / ${S.promotionAll.base} 只` : S.promotionGap || "—"} />
                  </div>
                  <p className="mt-2 text-[11px] text-muted-foreground">昨天涨停的那批今天逐只算：接力买入的人今天平均赚没赚钱。封板率 {shareText(S.sealRate)}（涨停 ÷（涨停 + 炸板））。</p>
                </GlassCard>
                <GlassCard className="min-w-0">
                  <BlockHead title="亏钱效应" page={pageMeta} id="sentiment" date={S.dates.sentiment} />
                  <div className="grid grid-cols-3 gap-2">
                    <Stat k="跌停" v={<span className="text-success">{S.dt ?? "—"}</span>} />
                    <Stat k="炸板" v={S.zb ?? "—"} sub={`炸板率 ${shareText(S.sealRate === null ? null : 1 - S.sealRate)}`} />
                    <Stat k="昨日涨停今大跌" v={S.yesterday ? `${S.yesterday.loss5} 只` : "—"} sub={S.yesterday ? `跌 5% 以上；其中跌 9% 以上 ${S.yesterday.loss9}` : "没取到"} />
                  </div>
                  <p className="mt-2 text-[11px] text-muted-foreground">炸板 = 盘中摸到涨停又打开；昨日涨停今天大跌 = 接力被套。</p>
                </GlassCard>
              </div>

              <GlassCard className="mb-4">
                <BlockHead title="晋级与连板" page={pageMeta} id="zt_pool" date={S.dates.zt}
                  extra={<span className="text-[11px] text-muted-foreground">今天分层：{S.ladder.map((x) => `${x.boards === 1 ? "首板" : `${x.boards} 板${x.plus ? "及以上" : ""}`} ${x.count}`).join(" · ") || "—"}</span>} />
                {S.promotion ? (
                  <div className="mb-3 grid grid-cols-2 gap-2 sm:grid-cols-4">
                    {S.promotion.map((t) => (
                      <Stat key={t.from} k={t.label} v={shareText(t.rate)} sub={`昨天 ${t.base} 只，今天又涨停 ${t.promoted}`} />
                    ))}
                  </div>
                ) : <p className="mb-3 text-xs text-muted-foreground">{S.promotionGap}</p>}
                <p className="mb-1.5 text-[11px] text-muted-foreground">连板股（2 板以上连续涨停）· 价格与成交额是业务日那天的 · 题材是同花顺的市场叙事，不是核验过的因果 · 非推荐 / 非预测</p>
                {lianban.length === 0 ? <p className="text-xs text-muted-foreground/70">{S.stocks.length ? "这一天没有 2 板以上的个股" : "涨停池没取到"}</p> : (
                  <div className="overflow-x-auto">
                    <table className="w-full text-sm">
                      <thead>
                        <tr className="border-b border-border/50 text-left text-xs text-muted-foreground">
                          {["名称", "连板", "首封", "价格", "成交额", "流通市值", "行业", "同花顺题材"].map((h) => <th key={h} className="whitespace-nowrap px-2 py-2 font-medium">{h}</th>)}
                        </tr>
                      </thead>
                      <tbody>
                        {lianban.slice(0, 40).map((s) => (
                          <tr key={s.code} className="border-b border-border/30">
                            <td className="whitespace-nowrap px-2 py-2"><span className="font-medium">{s.name || s.code}</span> <span className="text-xs text-muted-foreground/60">{s.code}</span></td>
                            <td className="whitespace-nowrap px-2 py-2 font-mono font-bold text-primary">{s.boards} 板</td>
                            <td className="px-2 py-2 font-mono text-xs">{s.firstSeal ?? "—"}</td>
                            <td className="px-2 py-2 font-mono">{fmt(s.price)}</td>
                            <td className="whitespace-nowrap px-2 py-2 font-mono text-muted-foreground">{yiText(s.amount)}</td>
                            <td className="whitespace-nowrap px-2 py-2 font-mono text-muted-foreground">{yiText(s.floatCap)}</td>
                            <td className="whitespace-nowrap px-2 py-2 text-xs text-muted-foreground">{s.industry}</td>
                            <td className="min-w-[10rem] px-2 py-2 text-xs text-muted-foreground">{s.reason || "—"}</td>
                          </tr>
                        ))}
                      </tbody>
                    </table>
                  </div>
                )}
              </GlassCard>
            </>}

            <ReviewTiersCard data={bizDay && tiers?.date === bizDay ? tiers : null} loading={tiersLoading || (!bizDay && !ovDone)} error={tiersErr}
              bizDay={bizDay} onRefresh={() => { if (bizDay) void loadTiers(bizDay, true); }} />
          </>
        )}
      </Section>

      {/* 7. 中长线（已删除重复的「两市成交额(亿元)」60日单独柱图，由上方大盘走势图副图1替代） */}
      <Section icon={Activity} title="中长线" hint="趋势位置 · 两融杠杆 · 沪深300 股债收益率；都是按固定公式算的事实，不是趋势判断">
        {isHistorical ? (
          <>
            <HistoricalIndexTrendSection legacy={legacy} />
            <div className="mt-4 grid gap-3 lg:grid-cols-2">
              <GlassCard className="min-w-0">
                <BlockHead title="两融余额(亿元)" page={null} id="margin" date={histMargin?.as_of ?? null}
                  extra={<span className="text-[11px] text-muted-foreground">全市场 · 东财 · T+1 披露</span>} />
                {!histMargin ? (
                  <p className="py-3 text-xs text-muted-foreground">该日两融余额未归档；不显示 0，也不用净买入或实时值补。</p>
                ) : <>
                  {marginOption && marginSeries.some(x => x.balance !== null) ? <EChart option={marginOption} height={160} /> : null}
                  <div className="mt-2 grid grid-cols-3 gap-2">
                    <Stat k="当日融资买入" v={yiText(histMargin.buy)} />
                    <Stat k="当日融资偿还" v={yiText(histMargin.repay)} />
                    <Stat k="当日融资净买入" v={<span className={pctColor(histMargin.net)}>{signedYi(histMargin.net)}</span>} />
                  </div>
                  <div className="mt-2 grid grid-cols-3 gap-2">
                    <Stat k="比 5 个交易日前" v={<span className={pctColor(histMargin.chg5)}>{signedYi(histMargin.chg5)}</span>} />
                    <Stat k="比 20 个交易日前" v={<span className={pctColor(histMargin.chg20)}>{signedYi(histMargin.chg20)}</span>} />
                    <Stat k="近 5 日融资净买入" v={<span className={pctColor(histMargin.netBuy5)}>{signedYi(histMargin.netBuy5)}</span>}
                      sub={`融资余额占流通市值 ${histMargin.floatPct == null ? "—" : `${histMargin.floatPct.toFixed(2)}%`}`} />
                  </div>
                  {histMargin.retained_metrics?.length ? (
                    <p className="mt-1 text-[11px] text-warning">
                      本次采集失败/缺行：{retainedText(histMargin.retained_metrics, histMargin.errors)}；已保留同一交易日上次成功值，未用其他日或实时值补。
                    </p>
                  ) : null}
                  <p className="mt-2 text-[11px] text-muted-foreground">
                    {histMargin.note} 来源：{histMargin.source_label}；取数 {histMargin.fetched_at?.slice(0, 16).replace("T", " ") ?? "—"}；归档 {histMargin.coverage.archived}/{histMargin.coverage.expected} 个交易日。
                  </p>
                </>}
              </GlassCard>
              <GlassCard className="min-w-0">
                <BlockHead title="沪深300 估值与国债收益率" page={null} id="valuation" date={histVal?.as_of ?? null}
                  extra={<span className="text-[11px] text-muted-foreground">总股本口径 · 中证/中债</span>} />
                {!histVal ? (
                  <p className="py-3 text-xs text-muted-foreground">该日沪深300估值未归档。</p>
                ) : <>
                  <div className="grid grid-cols-2 gap-2">
                    <Stat k="市盈率" v={histVal.pe != null ? `${histVal.pe} 倍` : "—"} sub={`计算用股本口径 ${histVal.peCalc ?? "—"} 倍`} />
                    <Stat k="股息率" v={histVal.dy != null ? `${histVal.dy}%` : "—"} sub={`计算用股本口径 ${histVal.dyCalc ?? "—"}%`} />
                    <Stat k="10 年国债收益率" v={histVal.y10 != null ? `${histVal.y10}%` : "—"} sub={histVal.y10Date ?? undefined} />
                    <Stat k="差值(百分点)" v={histVal.dySpread != null ? `${histVal.dySpread > 0 ? "+" : ""}${histVal.dySpread}` : "—"} sub={`股息率 − 国债；盈利收益率 − 国债 ${histVal.eySpread == null ? "—" : `${histVal.eySpread > 0 ? "+" : ""}${histVal.eySpread}`}`} />
                  </div>
                  {histVal.retained_metrics?.length ? (
                    <p className="mt-1 text-[11px] text-warning">
                      本次采集失败/缺行：{retainedText(histVal.retained_metrics, histVal.errors)}；已保留同一交易日上次成功值，未用其他日或实时值补。
                    </p>
                  ) : null}
                  <p className="mt-2 text-[11px] text-muted-foreground">
                    盈利收益率 = 1 ÷ 市盈率 = {histVal.ey ?? "—"}%。{histVal.note} 取数 {histVal.fetched_at?.slice(0, 16).replace("T", " ") ?? "—"}。
                  </p>
                  <details className="mt-2">
                    <summary className="cursor-pointer text-[11px] text-muted-foreground">归档逐日（最多 10 行）</summary>
                    <div className="mt-1 overflow-x-auto">
                      <table className="w-full text-[11px]">
                        <thead><tr className="border-b border-border/40 text-left text-muted-foreground"><th className="px-1 py-1 font-medium">日期</th><th className="px-1 py-1 text-right font-medium">PE</th><th className="px-1 py-1 text-right font-medium">股息率</th><th className="px-1 py-1 text-right font-medium">10Y</th></tr></thead>
                        <tbody>
                          {histVal.series.filter(x => x.pe != null || x.dy != null || x.y10 != null).slice(-10).map(x => (
                            <tr key={x.date} className="border-b border-border/20 last:border-0">
                              <td className="px-1 py-1 font-mono">{x.date.slice(5)}</td>
                              <td className="px-1 py-1 text-right font-mono">{x.pe ?? "—"}</td>
                              <td className="px-1 py-1 text-right font-mono">{x.dy == null ? "—" : `${x.dy}%`}</td>
                              <td className="px-1 py-1 text-right font-mono">{x.y10 == null ? "—" : `${x.y10}%`}</td>
                            </tr>
                          ))}
                        </tbody>
                      </table>
                    </div>
                  </details>
                </>}
              </GlassCard>
            </div>
          </>
        ) : (
          <>
            <GlassCard className="mb-4">
              <BlockHead title="主要指数的中长期位置" page={pageMeta} id="trend" date={T?.date ?? null} />
              {!T || idx.length === 0 ? <Pending page={pageMeta} id="trend" done={ovDone} /> : (
                <div className="overflow-x-auto">
                  <table className="w-full text-sm">
                    <thead>
                      <tr className="border-b border-border/50 text-left text-xs text-muted-foreground">
                        {["指数", "收盘", "当日", "5 日", "20 日", "60 日", "250 日", "年初至今", "离一年高点", "20 / 60 / 250 日线"].map((h) => <th key={h} className="whitespace-nowrap px-2 py-2 font-medium">{h}</th>)}
                      </tr>
                    </thead>
                    <tbody>
                      {idx.map((i) => (
                        <tr key={i.code} className="border-b border-border/30">
                          <td className="whitespace-nowrap px-2 py-2 font-medium">{i.name}</td>
                          <td className="px-2 py-2 font-mono">{fmt(i.close)}</td>
                          {[i.chg, i.r5, i.r20, i.r60, i.r250, i.ytd].map((v, k) => <td key={k} className={cn("whitespace-nowrap px-2 py-2 font-mono", pctColor(v))}>{pctText(v)}</td>)}
                          <td className={cn("whitespace-nowrap px-2 py-2 font-mono", pctColor(i.offHigh))} title={i.high250Date ? `一年最高收盘 ${fmt(i.high250)}(${i.high250Date})` : undefined}>{pctText(i.offHigh)}</td>
                          <td className="whitespace-nowrap px-2 py-2 text-xs">
                            {([["20", i.ma20], ["60", i.ma60], ["250", i.ma250]] as const).map(([n, ma]) => {
                              const a = aboveMa(i.close, ma);
                              return <span key={n} title={ma == null ? `${n} 日均线没算出来(日线不够)` : `${n} 日均线 ${fmt(ma)}`} className={cn("mr-1.5", a === null ? "text-muted-foreground/50" : a ? "text-danger" : "text-success")}>{a === null ? "—" : a ? "上" : "下"}</span>;
                            })}
                          </td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                  <p className="mt-2 text-[11px] text-muted-foreground">N 日涨跌 = 最新收盘 ÷ N 个交易日前收盘 − 1；离一年高点 = 最新收盘 ÷ 250 日最高收盘 − 1；「上 / 下」= 收盘在均线上方 / 下方。{T.missing.length > 0 && <span className="text-warning"> 缺:{T.missing.join(";")}</span>}</p>
                </div>
              )}
            </GlassCard>

            <div className="mb-4 grid gap-3 lg:grid-cols-2">
              <GlassCard className="min-w-0">
                <BlockHead title="两融余额(亿元)" page={pageMeta} id="margin" date={M?.date ?? null}
                  extra={<span className="text-[11px] text-muted-foreground">T 日数据 T+1 发布</span>} />
                {!marginOption || !M ? <Pending page={pageMeta} id="margin" done={ovDone} /> : <>
                  <EChart option={marginOption} height={160} />
                  <div className="mt-2 grid grid-cols-3 gap-2">
                    <Stat k="比 5 个交易日前" v={<span className={pctColor(M.chg5)}>{signedYi(M.chg5)}</span>} />
                    <Stat k="比 20 个交易日前" v={<span className={pctColor(M.chg20)}>{signedYi(M.chg20)}</span>} />
                    <Stat k="近 5 日融资净买入" v={<span className={pctColor(M.netBuy5)}>{signedYi(M.netBuy5)}</span>} sub={`融资余额占流通市值 ${M.floatPct == null ? "—" : `${M.floatPct.toFixed(2)}%`}`} />
                  </div>
                </>}
              </GlassCard>

              <GlassCard className="min-w-0">
                <BlockHead title="沪深300 估值与国债收益率" page={pageMeta} id="valuation" date={V?.date ?? null} />
                {!V ? <Pending page={pageMeta} id="valuation" done={ovDone} /> : <>
                  <div className="grid grid-cols-2 gap-2">
                    <Stat k="市盈率" v={V.pe != null ? `${V.pe} 倍` : "—"} sub={`计算用股本口径 ${V.peCalc ?? "—"} 倍`} />
                    <Stat k="股息率" v={V.dy != null ? `${V.dy}%` : "—"} sub={`计算用股本口径 ${V.dyCalc ?? "—"}%`} />
                    <Stat k="10 年国债收益率" v={V.y10 != null ? `${V.y10}%` : "—"} sub={V.y10Date ?? undefined} />
                    <Stat k="差值(百分点)" v={V.dySpread != null ? `${V.dySpread > 0 ? "+" : ""}${V.dySpread}` : "—"} sub={`股息率 − 国债；盈利收益率 − 国债 ${V.eySpread == null ? "—" : `${V.eySpread > 0 ? "+" : ""}${V.eySpread}`}`} />
                  </div>
                  <p className="mt-2 text-[11px] text-muted-foreground">盈利收益率 = 1 ÷ 市盈率 = {V.ey ?? "—"}%。市盈率、股息率是中证官网指标文件（总股本口径，不含市净率），国债是中债国债收益率曲线。只是两组收益率的差，不是估值高低的判断。</p>
                </>}
              </GlassCard>
            </div>
          </>
        )}
      </Section>

      {/* 8. 资金去了哪 */}
      <Section
        icon={Coins}
        title="资金去了哪"
        hint="行业资金 · 成交额居前 · 龙虎榜；客观公开榜单，非推荐 / 非预测"
        action={
          <Link
            to={activeDay ? `/money-flow?date=${encodeURIComponent(activeDay)}` : "/money-flow"}
            className="inline-flex items-center gap-1 text-xs font-medium text-primary hover:underline"
          >
            查看完整资金流向分析 <ArrowRight className="h-3.5 w-3.5" />
          </Link>
        }
      >
        {!isHistorical && market !== "ALL" && (
          <p className="mb-3 rounded-lg border border-border/60 bg-muted/20 px-3 py-1.5 text-[11px] text-muted-foreground">
            实时行业资金、成交额榜与龙虎榜来自全市场公开源，不随上方交易所口径过滤；历史逐股资金榜会按所选市场返回。
          </p>
        )}
        {isHistorical ? (
          <HistoricalFlowSection legacy={legacy} />
        ) : (
          <>
            <GlassCard className="mb-4">
              <BlockHead title={`行业资金${F ? `(${F.source}口径)` : ""}`} page={pageMeta} id="board_flow" date={F?.date ?? null} />
              {!F || F.rows.length === 0 ? <Pending page={pageMeta} id="board_flow" done={ovDone} /> : (
                <div className="grid gap-4 md:grid-cols-2">
                  {[
                    { title: "净流入居前", icon: TrendingUp, color: "text-danger", rows: flowIn },
                    { title: "净流出居前", icon: TrendingDown, color: "text-success", rows: flowOut },
                  ].map((col) => (
                    <div key={col.title}>
                      <h4 className={cn("mb-2 flex items-center gap-1.5 text-xs font-semibold", col.color)}><col.icon className="h-3.5 w-3.5" /> {col.title}</h4>
                      {col.rows.length === 0 ? <p className="text-xs text-muted-foreground">没有{col.title.slice(0, 3)}的行业</p> : (
                        <div className="space-y-1.5">
                          {col.rows.map((s, i) => (
                            <div key={s.name} className="flex items-center gap-3 border-b border-border/30 pb-1.5 text-sm last:border-0">
                              <span className="w-5 text-xs text-muted-foreground/50">{i + 1}</span>
                              <span className="flex-1 truncate" title={s.leader ? `领涨 ${s.leader}` : undefined}>{s.name}</span>
                              <span className={cn("font-mono text-xs", pctColor(s.pct))}>{pctText(s.pct)}</span>
                              <span className={cn("w-24 text-right font-mono text-xs", pctColor(s.net))}>{signedYi(s.net)}</span>
                            </div>
                          ))}
                        </div>
                      )}
                    </div>
                  ))}
                </div>
              )}
              {F && <p className="mt-2 text-[11px] text-muted-foreground">{F.source === "新浪" ? "新浪口径：净额 = 流入 − 流出，行业是新浪自己的分类，和东财「主力净额」不是一个算法。" : "东财口径：主力净额（超大单 + 大单），全市场行业板块。"}按净额正负分流入 / 流出。金额是供应商估算，未独立核实；旁列是同一榜单的板块涨幅，不是独立逐股收盘涨跌幅。</p>}
            </GlassCard>

            <GlassCard className="mb-4">
              <BlockHead title="全市场成交额居前 20" page={pageMeta} id="turnover" date={TV?.date ?? null} />
              {!TV || TV.rows.length === 0 ? <Pending page={pageMeta} id="turnover" done={ovDone} /> : (
                <div className="overflow-x-auto">
                  <table className="w-full text-sm">
                    <thead>
                      <tr className="border-b border-border/50 text-left text-xs text-muted-foreground">
                        {["#", "名称", "价格", "涨跌", "成交额", ...(hasMcap ? ["总市值"] : []), ...(hasIndustry ? ["行业"] : [])].map((h) => <th key={h} className="whitespace-nowrap px-2 py-2 font-medium">{h}</th>)}
                      </tr>
                    </thead>
                    <tbody>
                      {TV.rows.map((s, i) => (
                        <tr key={s.code} className="border-b border-border/30">
                          <td className="px-2 py-2 font-mono text-xs text-muted-foreground/50">{i + 1}</td>
                          <td className="whitespace-nowrap px-2 py-2"><span className="font-medium">{s.name || s.code}</span> <span className="text-xs text-muted-foreground/60">{s.code}</span></td>
                          <td className="px-2 py-2 font-mono">{fmt(s.price)}</td>
                          <td className={cn("px-2 py-2 font-mono", pctColor(s.pct))}>{pctText(s.pct)}</td>
                          <td className="whitespace-nowrap px-2 py-2 font-mono">{yiText(s.amount)}</td>
                          {hasMcap && <td className="whitespace-nowrap px-2 py-2 font-mono text-muted-foreground">{yiText(s.mcap)}</td>}
                          {hasIndustry && <td className="whitespace-nowrap px-2 py-2 text-xs text-muted-foreground">{s.industry}</td>}
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </div>
              )}
            </GlassCard>

            <GlassCard>
              <BlockHead title="龙虎榜" page={pageMeta} id="dragon" date={D?.date ?? null}
                extra={D && !(blockOf(pageMeta, "dragon")?.status === "partial" || blockOf(pageMeta, "dragon")?.status === "failed")
                  && <span className="text-[11px] text-muted-foreground">{D.stocks} 只上榜</span>} />
              {!D ? <Pending page={pageMeta} id="dragon" done={ovDone} /> : (D.buy.length + D.sell.length === 0) ? (
                blockOf(pageMeta, "dragon")?.status === "partial" || blockOf(pageMeta, "dragon")?.status === "failed"
                  ? <p className="py-3 text-sm text-muted-foreground" role="status">收盘快照里没有可用榜单：{blockWhy(blockOf(pageMeta, "dragon"))}。这不是「0 只上榜」；龙虎榜常在收盘后更晚发布，可点「刷新」重取。</p>
                  : <p className="py-3 text-sm text-muted-foreground">这一天的榜单为空（已确认取到榜单且无记录）。</p>
              ) : (
                <div className="grid gap-4 md:grid-cols-2">
                  {[
                    { title: "净买入居前", rows: D.buy, color: "text-danger" },
                    { title: "净卖出居前", rows: D.sell, color: "text-success" },
                  ].map((col) => (
                    <div key={col.title}>
                      <h4 className={cn("mb-2 text-xs font-semibold", col.color)}>{col.title}</h4>
                      <div className="space-y-1.5">
                        {col.rows.map((x) => (
                          <div key={x.code} className="border-b border-border/30 pb-1.5 text-sm last:border-0">
                            <div className="flex items-center gap-2">
                              <span className="flex-1 truncate"><span className="font-medium">{x.name || x.code}</span> <span className="text-xs text-muted-foreground/60">{x.code}</span></span>
                              <span className={cn("font-mono text-xs", pctColor(x.pct))}>{pctText(x.pct)}</span>
                              <span className={cn("w-24 text-right font-mono text-xs", pctColor(x.net))}>{signedYi(x.net)}</span>
                            </div>
                            <p className="truncate text-[11px] text-muted-foreground" title={x.reason}>{x.reason}</p>
                          </div>
                        ))}
                      </div>
                    </div>
                  ))}
                </div>
              )}
              <p className="mt-2 text-[11px] text-muted-foreground">同一只可能因几条上榜理由各出现一次（统计区间不同），净额不相加，每只只列一条。</p>
            </GlassCard>
          </>
        )}
      </Section>

      <p className="mb-2 flex items-center gap-1.5 text-[11px] text-muted-foreground"><Landmark className="h-3.5 w-3.5" /> <BarChart3 className="h-3.5 w-3.5" /> 数据来自东财、腾讯、新浪、同花顺、中证指数、中债及历史数据库等公开来源，各块标了自己的数据日与口径。</p>
      <Disclaimer />
    </div>
  );
}
