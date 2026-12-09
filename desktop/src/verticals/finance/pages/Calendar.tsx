import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { Link } from "react-router-dom";
import {
  AlertTriangle, ArrowUpRight, CalendarDays, Clock, History, RefreshCw, SearchX, ShieldCheck,
} from "lucide-react";
import { PageHeader } from "@/components/ui/PageHeader";
import { GlassCard } from "@/components/ui/GlassCard";
import { SegmentedToggle } from "@/components/ui/SegmentedToggle";
import { backend, ApiError } from "@/lib/backend";
import { GROUP_LABEL, KIND_META, aiVisibleEvents, dayLabel, groupByDate, type CalendarEvent, type CalendarResult, type EventGroup } from "@/lib/calendar";
import { PERSONAL_TRADES_TO_AI } from "@/lib/brand";
import { storageGet, storageSet } from "@/lib/storage";
import { shortTime } from "@/lib/chatSources";
import type { VerdictResult } from "@/lib/verdicts";
import { VerdictPanel } from "@/components/ui/VerdictPanel";
import { MonthlyCalendarGrid } from "@/components/legacy/MonthlyCalendarGrid";
import type { MacroCalendarResponse } from "@/lib/legacyTypes";
import { useAiPage } from "../../../core/ai/pageContext";
import { cn } from "@/lib/utils";

const BTN = "inline-flex items-center gap-1.5 rounded-lg border border-border/60 px-3 py-1.5 text-xs text-muted-foreground hover:text-foreground disabled:opacity-50";
const GROUPS: EventGroup[] = ["company", "ledger", "macro"];
const DAY_OPTIONS = [{ key: "7", label: "7 天" }, { key: "30", label: "30 天" }, { key: "90", label: "90 天" }] as const;
type Days = (typeof DAY_OPTIONS)[number]["key"];
type CalendarViewMode = "month" | "timeline";

function readGroups(): Set<EventGroup> {
  const raw = storageGet("vr-calendar-groups");
  const picked = raw ? raw.split(",").filter((g): g is EventGroup => (GROUPS as string[]).includes(g)) : ["company", "ledger"] as EventGroup[];
  return new Set(picked);
}

function EventRow({ e }: { e: CalendarEvent }) {
  const meta = KIND_META[e.kind];
  return <li className="flex flex-col gap-1 rounded-xl border border-border/50 p-3 sm:flex-row sm:items-start sm:gap-3">
    <span className={cn("w-fit shrink-0 rounded-md border px-1.5 py-0.5 text-[11px] leading-4", meta.tone)}>{meta.label}</span>
    <div className="min-w-0 flex-1">
      <p className="text-sm">
        {e.symbol && (
          <Link to={`/research?symbol=${encodeURIComponent(e.symbol)}`} className="mr-1.5 font-medium hover:text-primary hover:underline">
            {e.name || e.symbol}<span className="ml-1 font-mono text-xs text-muted-foreground">{e.name ? e.symbol : ""}</span>
          </Link>
        )}
        {!e.symbol && e.kind === "macro" && e.name && !e.title.startsWith(e.name) && <span className="mr-1.5 text-xs text-muted-foreground">{e.name}</span>}
        <span>{e.title}</span>
        {e.estimated && <span className="ml-1.5 rounded border border-warning/40 px-1 text-[10px] text-warning">预估</span>}
      </p>
      {e.detail.length > 0 && <p className="mt-0.5 text-xs leading-5 text-muted-foreground">{e.detail.join(" · ")}</p>}
    </div>
    <span className="shrink-0 text-[11px] leading-5 text-muted-foreground/70 sm:text-right">{e.source}{e.fetched_at && <span className="block">{shortTime(e.fetched_at)} 取</span>}</span>
  </li>;
}

function todayInBeijing(): string {
  return new Intl.DateTimeFormat("en-CA", {
    timeZone: "Asia/Shanghai",
    year: "numeric",
    month: "2-digit",
    day: "2-digit",
  }).format(new Date());
}

export function Calendar() {
  const localToday = todayInBeijing();
  const [viewMode, setViewMode] = useState<CalendarViewMode>("month");
  const [days, setDays] = useState<Days>(() => (DAY_OPTIONS.some((o) => o.key === storageGet("vr-calendar-days")) ? storageGet("vr-calendar-days") as Days : "30"));
  const [groups, setGroups] = useState<Set<EventGroup>>(readGroups);

  // 月历专属状态
  const [month, setMonth] = useState<string>(() => localToday.slice(0, 7));
  const [selectedDate, setSelectedDate] = useState<string>(() => localToday);
  const [showOfficial, setShowOfficial] = useState(true);
  const [country, setCountry] = useState("");
  const [topic, setTopic] = useState("");
  const [industry, setIndustry] = useState("");
  const [pitEnabled, setPitEnabled] = useState(false);
  const [pitDay, setPitDay] = useState<string>(() => localToday);
  const [upcomingTab, setUpcomingTab] = useState<"7d" | "30d">("7d");

  const [data, setData] = useState<CalendarResult | null>(null);
  const [error, setError] = useState("");
  const [loading, setLoading] = useState(false);
  const seq = useRef(0);

  const [macroData, setMacroData] = useState<MacroCalendarResponse | null>(null);
  const [macroErr, setMacroErr] = useState("");
  const [macroLoading, setMacroLoading] = useState(false);
  const macroSeq = useRef(0);

  const [verdicts, setVerdicts] = useState<VerdictResult | null>(null);
  const [vErr, setVErr] = useState("");
  const vSeq = useRef(0);

  const loadVerdicts = useCallback(async (refresh: boolean) => {
    const my = ++vSeq.current;
    try {
      const r = await backend.verdicts({ refresh });
      if (my === vSeq.current) { setVerdicts(r); setVErr(""); }
    } catch (e) {
      if (my === vSeq.current) setVErr(e instanceof ApiError || e instanceof Error ? e.message : String(e));
    }
  }, []);
  useEffect(() => { void loadVerdicts(false); }, [loadVerdicts]);

  const load = useCallback(async (refresh: boolean) => {
    const my = ++seq.current;
    setLoading(true);
    try {
      const r = await backend.calendar({ days: viewMode === "month" ? 90 : Number(days), refresh });
      if (my === seq.current) { setData(r); setError(""); }
    } catch (e) {
      if (my === seq.current) setError(e instanceof ApiError || e instanceof Error ? e.message : String(e));
    } finally {
      if (my === seq.current) setLoading(false);
    }
  }, [days, viewMode]);
  useEffect(() => { void load(false); }, [load]);

  const loadMacro = useCallback(async () => {
    const my = ++macroSeq.current;
    setMacroLoading(true);
    try {
      const r = await backend.macroCalendar({
        month,
        ...(country ? { country } : {}),
        ...(topic ? { topic } : {}),
        ...(industry ? { industry } : {}),
        ...(pitEnabled && pitDay ? { pit_day: pitDay } : {}),
        mode: "month",
      });
      if (my === macroSeq.current) {
        setMacroData(r);
        setMacroErr("");
      }
    } catch (e) {
      if (my === macroSeq.current) {
        setMacroErr(e instanceof ApiError || e instanceof Error ? e.message : String(e));
      }
    } finally {
      if (my === macroSeq.current) setMacroLoading(false);
    }
  }, [month, country, topic, industry, pitEnabled, pitDay]);
  useEffect(() => { void loadMacro(); }, [loadMacro]);

  const toggleGroup = (g: EventGroup) => setGroups((prev) => {
    const next = new Set(prev);
    if (next.has(g)) next.delete(g); else next.add(g);
    storageSet("vr-calendar-groups", [...next].join(","));
    return next;
  });

  const afterVerdict = useCallback(() => { void loadVerdicts(false); void load(false); }, [loadVerdicts, load]);
  const overdueOther = useMemo(() => (data?.overdue ?? []).filter((e) => e.kind !== "criterion"), [data]);

  const shown = useMemo(() => (data?.events ?? []).filter((e) => groups.has(KIND_META[e.kind].group)), [data, groups]);
  const counts = useMemo(() => Object.fromEntries(GROUPS.map((g) => [g, (data?.events ?? []).filter((e) => KIND_META[e.kind].group === g).length])) as Record<EventGroup, number>, [data]);
  const byDate = useMemo(() => groupByDate(shown), [shown]);

  // 月历视图叠加的自选公司事件与台账判据（按日期聚合）
  const personalEventsByDate = useMemo(() => {
    const map = new Map<string, CalendarEvent[]>();
    for (const e of data?.events ?? []) {
      const grp = KIND_META[e.kind].group;
      if (grp === "macro") continue;
      if (!groups.has(grp)) continue;
      const list = map.get(e.date) ?? [];
      list.push(e);
      map.set(e.date, list);
    }
    return map;
  }, [data, groups]);

  const today = data?.window.from ?? localToday;

  // 更新 AI 上下文：同时感知官方大事与自选/台账事件（遵循 PERSONAL_TRADES_TO_AI 隐私边界）
  const aiContext = useMemo(() => {
    const lines: string[] = [];
    if (macroData && macroData.meta.available) {
      const u = macroData.unlock_banner;
      lines.push(`【官方大事日历 · ${macroData.month}${macroData.pit_day ? ` (历史回放至 ${macroData.pit_day})` : ""}】`);
      if (u.amount_yi != null) {
        lines.push(`当月全A解禁市值：${u.amount_yi.toFixed(1)} 亿元（${u.is_forecast ? "预计" : "实际"}，快照 ${u.snapshot_date ?? "—"}）`);
      }
      if (macroData.upcoming_7d.length > 0) {
        lines.push("未来7天官方大事：" + macroData.upcoming_7d.slice(0, 15).map((x) => `${x.date ?? "待定"} ${x.country}·${x.title}`).join("；"));
      }
      const selItems = macroData.month_days[selectedDate] ?? [];
      if (selItems.length > 0) {
        lines.push(`选中日(${selectedDate})官方大事：` + selItems.slice(0, 10).map((x) => `${x.country}·${x.title}(${x.status})`).join("；"));
      }
    }
    if (data) {
      lines.push(`事件日历 ${data.window.from} 到 ${data.window.to}(北京时间):`);
      lines.push(
        ...(verdicts?.due ?? []).map((v) => `到期判据(${v.due},${v.type === "falsifier" ? "证伪条件" : "裁决点"}) ${v.name || ""}${v.symbol ? `(${v.symbol})` : ""}:${v.statement}\n  ${v.since} 以来公告:${v.facts.length ? `共 ${v.facts_total} 条,最近的:${v.facts.map((f) => `${f.date} ${f.title}`).join(";")}${v.facts_note ? `(${v.facts_note})` : ""}` : v.facts_note || "无"}`),
        ...aiVisibleEvents(data, overdueOther, PERSONAL_TRADES_TO_AI).map((e) => `已过期未处理 ${e.date} ${e.name || e.symbol || ""} ${e.title} ${e.detail.join(";")}`),
        ...aiVisibleEvents(data, data.events, PERSONAL_TRADES_TO_AI).filter((e) => e.kind !== "macro").slice(0, 60).map((e) => `${e.date} ${e.name || ""}${e.symbol ? `(${e.symbol})` : ""} ${e.title} ${e.detail.join(";")} [${e.source}]`),
      );
      if (data.gaps.length) lines.push(`没取到:${data.gaps.join(";")}`);
    }
    return lines.length > 0 ? lines.join("\n") : "事件日历:还没取到。";
  }, [macroData, data, verdicts, overdueOther, selectedDate]);

  useAiPage({
    key: "calendar",
    title: "事件与大事日历",
    context: aiContext,
    suggestions: ["未来一周有哪些重要的中美官方大事", "未来两周我要回来看哪几件事", "对照公告，把到期判据的相关事实列给我"],
  });

  const noSymbols = data && data.symbols.length === 0;
  const upcomingList = upcomingTab === "7d" ? (macroData?.upcoming_7d ?? []) : (macroData?.upcoming_30d ?? []);

  return <div className="space-y-5">
    <PageHeader
      title="事件与大事日历"
      subtitle="全市场中美官方大事、月度全 A 股解禁市值，叠加自选公司事件与台账判据；只列公开来源日期，不打分、不给买卖建议。"
      actions={<>
        <SegmentedToggle<CalendarViewMode>
          label="视图切换"
          value={viewMode}
          onChange={setViewMode}
          options={[{ key: "month", label: "月历网格" }, { key: "timeline", label: "7/30/90 天时间轴" }]}
        />
        {viewMode === "timeline" && (
          <SegmentedToggle label="看多少天" value={days} options={[...DAY_OPTIONS]} onChange={(v) => { setDays(v); storageSet("vr-calendar-days", v); }} disabled={loading} />
        )}
        <button type="button" onClick={() => { void load(true); void loadVerdicts(true); void loadMacro(); }} disabled={loading || macroLoading} className={BTN}>
          <RefreshCw className={cn("h-3.5 w-3.5", (loading || macroLoading) && "animate-spin")} />
          {loading || macroLoading ? "取数中…" : "重新取数"}
        </button>
      </>}
    />

    {/* 叠加筛选胶囊 + 国家/主题/行业下拉 + 历史时间点回放开关 */}
    <div className="space-y-2.5">
      <div className="flex flex-wrap items-center gap-2 text-xs">
        <span className="text-muted-foreground">叠加图层：</span>
        {viewMode === "month" && (
          <button
            type="button"
            aria-pressed={showOfficial}
            onClick={() => setShowOfficial((v) => !v)}
            className={cn(
              "rounded-full border px-3 py-1",
              showOfficial ? "border-primary/50 bg-primary/10 text-primary" : "border-border/60 text-muted-foreground hover:text-foreground",
            )}
          >
            全市场官方大事
          </button>
        )}
        {(viewMode === "month" ? (["company", "ledger"] as EventGroup[]) : GROUPS).map((g) => (
          <button
            key={g}
            type="button"
            aria-pressed={groups.has(g)}
            onClick={() => toggleGroup(g)}
            className={cn(
              "rounded-full border px-3 py-1",
              groups.has(g) ? "border-primary/50 bg-primary/10 text-primary" : "border-border/60 text-muted-foreground hover:text-foreground",
            )}
          >
            {g === "company" ? "我的自选公司事件" : g === "ledger" ? "我的台账/判据" : GROUP_LABEL[g]}
            {data ? ` ${counts[g]}` : ""}
          </button>
        ))}

        {data && (
          <span className="ml-auto text-muted-foreground/80">
            自选和持仓共 {data.symbols.length} 只
            {macroData?.calendar_meta.as_of && ` · 官方日历截至 ${macroData.calendar_meta.as_of}`}
          </span>
        )}
      </div>

      {/* 官方大事进阶筛选（仅月历视图展示） */}
      {viewMode === "month" && (
        <div className="flex flex-wrap items-center gap-2 text-xs">
          <select
            aria-label="按国家筛选"
            value={country}
            onChange={(e) => setCountry(e.target.value)}
            className="rounded-md border border-border/70 bg-background px-2 py-1 text-xs text-foreground"
          >
            <option value="">全部国家</option>
            {(macroData?.filters.countries ?? []).map((c) => (
              <option key={c} value={c}>{c}</option>
            ))}
          </select>

          <select
            aria-label="按主题筛选"
            value={topic}
            onChange={(e) => setTopic(e.target.value)}
            className="rounded-md border border-border/70 bg-background px-2 py-1 text-xs text-foreground"
          >
            <option value="">全部主题</option>
            {(macroData?.filters.topics ?? []).map((t) => (
              <option key={t} value={t}>{t}</option>
            ))}
          </select>

          <select
            aria-label="按行业筛选"
            value={industry}
            onChange={(e) => setIndustry(e.target.value)}
            className="rounded-md border border-border/70 bg-background px-2 py-1 text-xs text-foreground"
          >
            <option value="">全部行业</option>
            {(macroData?.filters.industries ?? []).map((ind) => (
              <option key={ind} value={ind}>{ind}</option>
            ))}
          </select>

          <button
            type="button"
            aria-pressed={pitEnabled}
            onClick={() => setPitEnabled((v) => !v)}
            className={cn(
              "inline-flex items-center gap-1 rounded-md border px-2.5 py-1 text-xs",
              pitEnabled
                ? "border-warning/60 bg-warning/10 font-medium text-warning"
                : "border-border/60 text-muted-foreground hover:text-foreground",
            )}
            title="开启后仅显示截至所选时间点已公开的信息与历史解禁快照"
          >
            <History className="h-3.5 w-3.5" /> 历史时间点回放：{pitEnabled ? "开" : "关"}
          </button>

          {pitEnabled && (
            <input
              type="date"
              aria-label="回放时间点"
              value={pitDay}
              onChange={(e) => setPitDay(e.target.value)}
              className="rounded-md border border-warning/60 bg-background px-2 py-1 font-mono text-xs text-foreground"
            />
          )}
        </div>
      )}
    </div>

    {error && <p role="alert" className="rounded-lg border border-destructive/30 bg-destructive/[0.06] px-3 py-2 text-xs text-destructive">{error}</p>}
    {macroErr && viewMode === "month" && (
      <p role="alert" className="rounded-lg border border-warning/40 bg-warning/10 px-3 py-2 text-xs text-warning">
        官方大事日历未取到：{macroErr}
      </p>
    )}

    {/* 主视图区：月历网格 vs 7/30/90 天时间轴 */}
    {viewMode === "month" ? (
      <MonthlyCalendarGrid
        month={month}
        today={today}
        selectedDate={selectedDate}
        macroData={macroData}
        macroLoading={macroLoading}
        showOfficial={showOfficial}
        personalEventsByDate={personalEventsByDate}
        onMonthChange={(m) => {
          setMonth(m);
          if (!selectedDate.startsWith(m)) setSelectedDate(`${m}-01`);
        }}
        onSelectDate={setSelectedDate}
      />
    ) : (
      <>
        {!data && !error && <p role="status" className="text-sm text-muted-foreground">正在取数…第一次要逐只查，自选多时需要十几秒到半分钟。</p>}
        {data && (
          <>
            {noSymbols && <GlassCard><p className="text-sm text-muted-foreground">自选和持仓都是空的，只能显示台账里的日子{groups.has("macro") ? "和宏观日历" : ""}。可以先去 <Link to="/my-stocks?tab=watch" className="text-primary hover:underline">自选股</Link> 加几只。</p></GlassCard>}
            <GlassCard>
              <h2 className="mb-4 flex items-center gap-2 text-sm font-semibold"><CalendarDays className="h-4 w-4 text-primary" />时间轴</h2>
              {byDate.length === 0
                ? <p className="py-6 text-center text-sm text-muted-foreground">{groups.size === 0 ? "上面一类都没选。" : `这 ${data.window.days} 天里，选中的几类没有查到事件。`}{data.gaps.length > 0 ? "下面有没取到的来源，不代表那几只没有事件。" : ""}</p>
                : <ol className="space-y-5">{byDate.map((d) => {
                  const lab = dayLabel(d.date, today);
                  return <li key={d.date}>
                    <p className="mb-2 flex items-baseline gap-2 text-sm"><span className="font-medium">{lab.main}</span><span className={cn("text-xs", lab.rel === "今天" || lab.rel === "明天" ? "text-primary" : "text-muted-foreground")}>{lab.rel}</span></p>
                    <ul className="space-y-2">{d.items.map((e, i) => <EventRow key={`${e.kind}-${e.symbol}-${e.ref ?? ""}-${i}`} e={e} />)}</ul>
                  </li>;
                })}</ol>}
            </GlassCard>
          </>
        )}
      </>
    )}

    {/* 底部保留：到期判据 VerdictPanel */}
    <VerdictPanel data={verdicts} error={vErr} onChanged={afterVerdict} />

    {/* 底部保留：已过期未处理提醒 */}
    {overdueOther.length > 0 && <GlassCard className="border-warning/40">
      <h2 className="mb-3 flex items-center gap-2 text-sm font-semibold"><AlertTriangle className="h-4 w-4 text-warning" />已经过了日子、还没处理({overdueOther.length})</h2>
      <ul className="space-y-2">{overdueOther.map((e, i) => <li key={`${e.ref ?? e.symbol}-${i}`} className="flex flex-wrap items-baseline gap-x-3 gap-y-1 text-sm">
        <span className="font-mono text-xs text-warning">{e.date}</span>
        <span className="w-full sm:w-auto sm:flex-1"><EventInline e={e} /></span>
      </li>)}</ul>
      <p className="mt-3 text-[11px] text-muted-foreground">论点原文在个股研究页可以看到；过了预约日的定期报告以公司公告为准。</p>
    </GlassCard>}

    {/* 底部新增：未来 7/30 天官方大事预告 + 日期待定列表 */}
    {macroData && macroData.meta.available && (
      <div className="grid gap-4 lg:grid-cols-2">
        <GlassCard className="min-w-0">
          <div className="mb-3 flex items-center justify-between gap-2">
            <h2 className="flex items-center gap-1.5 text-sm font-semibold">
              <Clock className="h-4 w-4 text-primary" /> 未来官方大事预告
            </h2>
            <div className="inline-flex gap-1">
              <button
                type="button"
                onClick={() => setUpcomingTab("7d")}
                className={cn("rounded border px-2 py-0.5 text-[11px]", upcomingTab === "7d" ? "border-primary/60 bg-primary/15 text-primary" : "border-border/60 text-muted-foreground")}
              >
                未来 7 天 ({macroData.upcoming_7d.length})
              </button>
              <button
                type="button"
                onClick={() => setUpcomingTab("30d")}
                className={cn("rounded border px-2 py-0.5 text-[11px]", upcomingTab === "30d" ? "border-primary/60 bg-primary/15 text-primary" : "border-border/60 text-muted-foreground")}
              >
                未来 30 天 ({macroData.upcoming_30d.length})
              </button>
            </div>
          </div>
          {upcomingList.length === 0 ? (
            <p className="py-4 text-xs text-muted-foreground">当前筛选条件下暂无未来日程。</p>
          ) : (
            <ul className="max-h-72 space-y-2 overflow-y-auto pr-1 text-xs">
              {upcomingList.map((item) => (
                <li key={item.event_key} className="flex items-start justify-between gap-2 border-b border-border/30 pb-2 last:border-0">
                  <div className="min-w-0">
                    <span className="mr-1.5 font-mono text-[11px] text-primary">{item.date ?? "待定"}</span>
                    <span className="mr-1.5 rounded border border-border/60 px-1 text-[10px] text-muted-foreground">{item.country}</span>
                    <span className="font-medium">{item.title}</span>
                  </div>
                  {item.url && (
                    <a href={item.url} target="_blank" rel="noopener noreferrer" className="shrink-0 text-primary hover:underline">
                      <ArrowUpRight className="h-3.5 w-3.5" />
                    </a>
                  )}
                </li>
              ))}
            </ul>
          )}
        </GlassCard>

        <GlassCard className="min-w-0">
          <h2 className="mb-3 flex items-center gap-1.5 text-sm font-semibold">
            <CalendarDays className="h-4 w-4 text-muted-foreground" /> 日期待定事项 ({macroData.tbd_items.length})
          </h2>
          {macroData.tbd_items.length === 0 ? (
            <p className="py-4 text-xs text-muted-foreground">当前筛选条件下无日期待定事项。</p>
          ) : (
            <ul className="max-h-72 space-y-2 overflow-y-auto pr-1 text-xs">
              {macroData.tbd_items.map((item) => (
                <li key={item.event_key} className="border-b border-border/30 pb-2 last:border-0">
                  <div className="flex items-start justify-between gap-2">
                    <div>
                      <span className="mr-1.5 rounded border border-border/60 px-1 text-[10px] text-muted-foreground">{item.country} · {item.topic}</span>
                      <span className="font-medium">{item.title}</span>
                    </div>
                    {item.url && (
                      <a href={item.url} target="_blank" rel="noopener noreferrer" className="shrink-0 text-primary hover:underline">
                        <ArrowUpRight className="h-3.5 w-3.5" />
                      </a>
                    )}
                  </div>
                  {item.next && <p className="mt-0.5 text-[11px] text-muted-foreground">{item.next}</p>}
                </li>
              ))}
            </ul>
          )}
        </GlassCard>
      </div>
    )}

    {/* 底部：来源覆盖审计摘要 & 没查到的来源 */}
    {macroData && macroData.coverage.length > 0 && (
      <GlassCard>
        <h2 className="mb-2 flex items-center gap-1.5 text-sm font-semibold">
          <ShieldCheck className="h-4 w-4 text-muted-foreground" /> 官方来源覆盖审计摘要（{macroData.coverage.length} 个来源）
        </h2>
        <div className="overflow-x-auto">
          <table className="w-full text-xs">
            <thead>
              <tr className="border-b border-border/50 text-left text-[11px] text-muted-foreground">
                <th className="px-2 py-1.5 font-medium">来源</th>
                <th className="px-2 py-1.5 text-right font-medium">条目数</th>
                <th className="px-2 py-1.5 font-medium">最近核查</th>
                <th className="px-2 py-1.5 font-medium">说明</th>
              </tr>
            </thead>
            <tbody>
              {macroData.coverage.map((c) => (
                <tr key={c.source} className="border-b border-border/30 last:border-0">
                  <td className="whitespace-nowrap px-2 py-1.5 font-medium">{c.source}</td>
                  <td className="px-2 py-1.5 text-right font-mono">{c.count}</td>
                  <td className="whitespace-nowrap px-2 py-1.5 font-mono text-muted-foreground">{c.checked ?? "—"}</td>
                  <td className="px-2 py-1.5 text-muted-foreground">{c.note}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      </GlassCard>
    )}

    {data && data.gaps.length > 0 && <GlassCard>
      <h2 className="mb-2 flex items-center gap-2 text-sm font-semibold"><SearchX className="h-4 w-4 text-muted-foreground" />没查到的({data.gaps.length})</h2>
      <p className="mb-2 text-[11px] text-muted-foreground">这些来源这次没取到或没有来源，时间轴上没有它们的事件不代表真的没有。</p>
      <ul className="space-y-1 text-xs text-muted-foreground">{data.gaps.map((g) => <li key={g}>{g}</li>)}</ul>
    </GlassCard>}
  </div>;
}

function EventInline({ e }: { e: CalendarEvent }) {
  return <>
    <span className={cn("mr-1.5 rounded border px-1 text-[10px]", KIND_META[e.kind].tone)}>{KIND_META[e.kind].label}</span>
    {e.symbol && <span className="mr-1 font-medium">{e.name || e.symbol}</span>}
    <span>{e.title}</span>
    {e.detail[0] && <span className="ml-1.5 text-xs text-muted-foreground">{e.detail.join(" · ")}</span>}
    {e.fetched_at && <span className="ml-1.5 text-[11px] text-muted-foreground/70">{e.source} · {shortTime(e.fetched_at)} 取</span>}
  </>;
}
