import { useMemo, useState } from "react";
import { Link } from "react-router-dom";
import {
  ArrowRight, ArrowUpRight, CalendarDays, ChevronDown, ChevronLeft, ChevronRight, ChevronUp, History, Unlock,
} from "lucide-react";
import { GlassCard } from "@/components/ui/GlassCard";
import { KIND_META, type CalendarEvent } from "@/lib/calendar";
import type { MacroCalendarItem, MacroCalendarResponse } from "@/lib/legacyTypes";
import { cn } from "@/lib/utils";

const WEEKDAYS = ["一", "二", "三", "四", "五", "六", "日"];

function buildMonthCells(month: string): { date: string; inMonth: boolean; dayNum: number }[] {
  const [yStr, mStr] = month.split("-");
  const year = Number(yStr);
  const mon = Number(mStr);
  if (!year || !mon) return [];
  const first = new Date(Date.UTC(year, mon - 1, 1));
  // 周一=0 .. 周日=6
  const startOffset = (first.getUTCDay() + 6) % 7;
  const start = new Date(Date.UTC(year, mon - 1, 1 - startOffset));
  const cells: { date: string; inMonth: boolean; dayNum: number }[] = [];
  for (let i = 0; i < 42; i++) {
    const cur = new Date(start.getTime() + i * 86400_000);
    const iso = cur.toISOString().slice(0, 10);
    cells.push({
      date: iso,
      inMonth: cur.getUTCMonth() === mon - 1,
      dayNum: cur.getUTCDate(),
    });
  }
  return cells;
}

export function shiftMonth(month: string, delta: number): string {
  const [yStr, mStr] = month.split("-");
  const d = new Date(Date.UTC(Number(yStr), Number(mStr) - 1 + delta, 1));
  return `${d.getUTCFullYear()}-${String(d.getUTCMonth() + 1).padStart(2, "0")}`;
}

function MacroItemCard({ item }: { item: MacroCalendarItem }) {
  const [showEn, setShowEn] = useState(false);
  const [showRev, setShowRev] = useState(false);
  const published = item.status.includes("公布") || item.status.includes("发布");

  return (
    <li className="rounded-xl border border-border/60 bg-background/60 p-3 text-xs">
      <div className="flex flex-wrap items-start justify-between gap-2">
        <div className="min-w-0 flex-1">
          <div className="mb-1 flex flex-wrap items-center gap-1.5">
            <span
              className={cn(
                "rounded border px-1.5 py-0.5 text-[10px] font-medium",
                published
                  ? "border-success/50 bg-success/10 text-success"
                  : "border-primary/50 bg-primary/10 text-primary",
              )}
            >
              {item.status || "已排期"}
            </span>
            <span className="rounded border border-border/70 px-1.5 py-0.5 text-[10px] text-muted-foreground">
              {item.country} · {item.topic}
            </span>
            {item.time && <span className="font-mono text-[10px] text-muted-foreground">{item.time}</span>}
          </div>
          <p className="text-sm font-semibold leading-5 text-foreground">{item.title}</p>
          <p className="mt-0.5 text-[11px] text-muted-foreground">
            发布机构：{item.issuer || item.source}
            {item.industries.length > 0 && ` · 行业：${item.industries.join("、")}`}
          </p>
        </div>
        {item.url && (
          <a
            href={item.url}
            target="_blank"
            rel="noopener noreferrer"
            className="inline-flex shrink-0 items-center gap-0.5 rounded border border-border/60 px-2 py-0.5 text-[11px] text-primary hover:bg-primary/10"
          >
            官方原文 <ArrowUpRight className="h-3 w-3" />
          </a>
        )}
      </div>

      {item.facts.length > 0 && (
        <ul className="mt-2 list-disc space-y-0.5 pl-4 text-xs leading-5 text-foreground/90">
          {item.facts.map((f, idx) => (
            <li key={idx}>{f}</li>
          ))}
        </ul>
      )}

      {item.impact && <p className="mt-1.5 text-[11px] text-muted-foreground">影响范围：{item.impact}</p>}
      {item.next && <p className="mt-0.5 text-[11px] text-muted-foreground">后续节点：{item.next}</p>}

      <div className="mt-2 flex flex-wrap items-center gap-2">
        {item.english_notes.length > 0 && (
          <button
            type="button"
            onClick={() => setShowEn((v) => !v)}
            className="inline-flex items-center gap-1 rounded border border-border/60 px-2 py-0.5 text-[11px] text-muted-foreground hover:text-foreground"
          >
            英文原文 ({item.english_notes.length})
            {showEn ? <ChevronUp className="h-3 w-3" /> : <ChevronDown className="h-3 w-3" />}
          </button>
        )}
        {item.revisions.length > 0 && (
          <button
            type="button"
            onClick={() => setShowRev((v) => !v)}
            className="inline-flex items-center gap-1 rounded border border-border/60 px-2 py-0.5 text-[11px] text-muted-foreground hover:text-foreground"
          >
            <History className="h-3 w-3" /> 历史修订 ({item.revisions.length})
            {showRev ? <ChevronUp className="h-3 w-3" /> : <ChevronDown className="h-3 w-3" />}
          </button>
        )}
      </div>

      {showEn && item.english_notes.length > 0 && (
        <div className="mt-2 rounded-lg border border-border/50 bg-muted/30 p-2 font-mono text-[11px] leading-4 text-muted-foreground">
          {item.english_notes.map((n, idx) => (
            <p key={idx} className="mb-1 last:mb-0">
              {n}
            </p>
          ))}
        </div>
      )}

      {showRev && item.revisions.length > 0 && (
        <ol className="mt-2 space-y-1.5 rounded-lg border border-border/50 bg-muted/30 p-2 text-[11px]">
          {item.revisions.map((r, idx) => (
            <li key={idx} className="border-l-2 border-primary/50 pl-2">
              <p className="font-mono text-[10px] text-muted-foreground">
                观测 {r.observed} · 知晓 {r.known_day} · {r.source}
              </p>
              <p className="text-foreground/90">{r.summary}</p>
            </li>
          ))}
        </ol>
      )}
    </li>
  );
}

interface Props {
  month: string;
  today: string;
  selectedDate: string;
  macroData: MacroCalendarResponse | null;
  macroLoading: boolean;
  showOfficial: boolean;
  personalEventsByDate: Map<string, CalendarEvent[]>;
  onMonthChange: (nextMonth: string) => void;
  onSelectDate: (date: string) => void;
}

export function MonthlyCalendarGrid({
  month,
  today,
  selectedDate,
  macroData,
  macroLoading,
  showOfficial,
  personalEventsByDate,
  onMonthChange,
  onSelectDate,
}: Props) {
  const cells = useMemo(() => buildMonthCells(month), [month]);
  const unlock = macroData?.unlock_banner;

  const selectedOfficial = showOfficial ? (macroData?.month_days[selectedDate] ?? []) : [];
  const selectedPersonal = personalEventsByDate.get(selectedDate) ?? [];

  return (
    <div className="space-y-4">
      {/* 月度全 A 股解禁市值横幅 */}
      {unlock && (
        <div className="flex flex-wrap items-center justify-between gap-2 rounded-xl border border-warning/40 bg-warning/[0.06] px-3.5 py-2.5 text-xs">
          <div className="flex items-center gap-2">
            <Unlock className="h-4 w-4 shrink-0 text-warning" />
            <span className="font-semibold text-foreground">{unlock.month} 全 A 股月度解禁市值：</span>
            <span className="font-mono text-sm font-bold text-warning">
              {unlock.amount_yi != null ? `${unlock.amount_yi.toLocaleString("zh-CN", { maximumFractionDigits: 1 })} 亿元` : "—"}
            </span>
            <span className="rounded border border-warning/40 px-1.5 py-0.5 text-[10px] text-warning">
              {unlock.is_forecast ? "预计" : "实际"}
            </span>
          </div>
          <div className="text-[11px] text-muted-foreground">
            {unlock.snapshot_date && <span>快照日 {unlock.snapshot_date}</span>}
            {unlock.note && <span className="ml-2">{unlock.note}</span>}
          </div>
        </div>
      )}

      {/* 左栏月历网格 + 右栏选中日详情 */}
      <div className="grid gap-4 lg:grid-cols-12">
        {/* 左栏：自然日月历网格 */}
        <GlassCard className="lg:col-span-7">
          <div className="mb-3 flex flex-wrap items-center justify-between gap-2">
            <div className="flex items-center gap-1.5">
              <button
                type="button"
                onClick={() => onMonthChange(shiftMonth(month, -1))}
                className="rounded-md border border-border/60 p-1 text-muted-foreground hover:bg-muted hover:text-foreground"
                aria-label="上一个月"
              >
                <ChevronLeft className="h-4 w-4" />
              </button>
              <span className="min-w-[84px] text-center font-mono text-sm font-semibold">{month}</span>
              <button
                type="button"
                onClick={() => onMonthChange(shiftMonth(month, 1))}
                className="rounded-md border border-border/60 p-1 text-muted-foreground hover:bg-muted hover:text-foreground"
                aria-label="下一个月"
              >
                <ChevronRight className="h-4 w-4" />
              </button>
              {today && month !== today.slice(0, 7) && (
                <button
                  type="button"
                  onClick={() => {
                    onMonthChange(today.slice(0, 7));
                    onSelectDate(today);
                  }}
                  className="ml-1 rounded border border-primary/50 bg-primary/10 px-2 py-0.5 text-[11px] font-medium text-primary hover:bg-primary/20"
                >
                  回到本月
                </button>
              )}
            </div>
            <div className="flex flex-wrap items-center gap-2 text-[10px] text-muted-foreground">
              <span className="inline-flex items-center gap-1"><span className="h-2 w-2 rounded-full bg-primary" />官方大事</span>
              <span className="inline-flex items-center gap-1"><span className="h-2 w-2 rounded-full bg-success" />已公布</span>
              <span className="inline-flex items-center gap-1"><span className="h-2 w-2 rounded-full bg-danger" />自选/台账</span>
              {macroLoading && <span className="text-primary">加载中…</span>}
            </div>
          </div>

          <div className="grid grid-cols-7 gap-1 text-center text-[11px] font-medium text-muted-foreground">
            {WEEKDAYS.map((w) => (
              <div key={w} className="py-1">
                周{w}
              </div>
            ))}
          </div>

          <div className="grid grid-cols-7 gap-1">
            {cells.map((cell) => {
              const off = showOfficial ? (macroData?.month_days[cell.date] ?? []) : [];
              const per = personalEventsByDate.get(cell.date) ?? [];
              const total = off.length + per.length;
              const isToday = cell.date === today;
              const isSelected = cell.date === selectedDate;

              // 最多展示 2 条摘要（优先自选/台账 + 官方大事）
              const chips: { key: string; label: string; tone: string }[] = [];
              for (const p of per) {
                if (chips.length >= 2) break;
                chips.push({
                  key: `p-${p.kind}-${p.symbol ?? ""}-${p.title}`,
                  label: `${p.name || p.symbol || ""}${p.symbol ? " " : ""}${p.title}`,
                  tone: "bg-danger/15 text-danger",
                });
              }
              for (const o of off) {
                if (chips.length >= 2) break;
                const pub = o.status.includes("公布") || o.status.includes("发布");
                chips.push({
                  key: `o-${o.event_key}`,
                  label: o.title,
                  tone: pub ? "bg-success/15 text-success" : "bg-primary/15 text-primary",
                });
              }

              return (
                <button
                  key={cell.date}
                  type="button"
                  onClick={() => onSelectDate(cell.date)}
                  className={cn(
                    "flex min-h-[76px] flex-col rounded-lg border p-1 text-left transition-colors",
                    cell.inMonth ? "bg-background/60" : "bg-muted/15 opacity-55",
                    isSelected
                      ? "border-primary ring-1 ring-primary/60"
                      : isToday
                        ? "border-primary/50 bg-primary/[0.04]"
                        : "border-border/40 hover:border-border",
                  )}
                >
                  <div className="flex items-center justify-between">
                    <span
                      className={cn(
                        "font-mono text-[11px] font-medium",
                        isToday && "rounded bg-primary px-1 text-primary-foreground",
                      )}
                    >
                      {cell.dayNum}
                    </span>
                    {total > 0 && (
                      <span className="font-mono text-[10px] text-muted-foreground">{total}</span>
                    )}
                  </div>
                  <div className="mt-1 space-y-0.5 overflow-hidden">
                    {chips.map((c) => (
                      <div key={c.key} className={cn("truncate rounded px-1 py-0.5 text-[10px] leading-tight", c.tone)}>
                        {c.label}
                      </div>
                    ))}
                    {total > 2 && (
                      <div className="text-[9px] text-muted-foreground">+{total - 2} 项</div>
                    )}
                  </div>
                </button>
              );
            })}
          </div>
        </GlassCard>

        {/* 右栏：选中日期详情面板 */}
        <GlassCard className="flex flex-col lg:col-span-5">
          <div className="mb-3 flex flex-wrap items-center justify-between gap-2 border-b border-border/50 pb-2.5">
            <div className="flex items-center gap-1.5">
              <CalendarDays className="h-4 w-4 text-primary" />
              <h2 className="font-mono text-sm font-semibold">{selectedDate}</h2>
              <span className="text-xs text-muted-foreground">
                共 {selectedOfficial.length + selectedPersonal.length} 项
              </span>
            </div>
            <Link
              to={`/daily-review?date=${encodeURIComponent(selectedDate)}`}
              className="inline-flex items-center gap-1 rounded-md bg-primary/15 px-2.5 py-1 text-xs font-medium text-primary hover:bg-primary/25"
            >
              查看当日每日复盘 <ArrowRight className="h-3.5 w-3.5" />
            </Link>
          </div>

          <div className="max-h-[540px] flex-1 space-y-4 overflow-y-auto pr-1">
            {selectedOfficial.length === 0 && selectedPersonal.length === 0 && (
              <p className="py-10 text-center text-xs text-muted-foreground">
                {selectedDate} 在当前筛选条件下暂无事件。
              </p>
            )}

            {/* 我的自选公司事件 & 台账判据 */}
            {selectedPersonal.length > 0 && (
              <div>
                <h3 className="mb-2 text-xs font-semibold text-foreground">
                  我的自选与台账事件（{selectedPersonal.length}）
                </h3>
                <ul className="space-y-2">
                  {selectedPersonal.map((e, i) => {
                    const meta = KIND_META[e.kind];
                    return (
                      <li key={`${e.kind}-${e.symbol ?? ""}-${i}`} className="rounded-xl border border-border/60 bg-background/60 p-2.5 text-xs">
                        <div className="flex items-start justify-between gap-2">
                          <div className="min-w-0 flex-1">
                            <span className={cn("mr-1.5 rounded border px-1 py-0.5 text-[10px]", meta.tone)}>{meta.label}</span>
                            {e.symbol ? (
                              <Link
                                to={`/research?symbol=${encodeURIComponent(e.symbol)}`}
                                className="mr-1.5 font-semibold text-foreground hover:text-primary hover:underline"
                              >
                                {e.name || e.symbol} <span className="font-mono text-[11px] text-muted-foreground">{e.symbol}</span>
                              </Link>
                            ) : e.name ? (
                              <span className="mr-1.5 font-medium">{e.name}</span>
                            ) : null}
                            <span>{e.title}</span>
                          </div>
                        </div>
                        {e.detail.length > 0 && (
                          <p className="mt-1 text-[11px] text-muted-foreground">{e.detail.join(" · ")}</p>
                        )}
                      </li>
                    );
                  })}
                </ul>
              </div>
            )}

            {/* 全市场官方大事 */}
            {selectedOfficial.length > 0 && (
              <div>
                <h3 className="mb-2 text-xs font-semibold text-foreground">
                  全市场官方大事（{selectedOfficial.length}）
                </h3>
                <ul className="space-y-2">
                  {selectedOfficial.map((item) => (
                    <MacroItemCard key={item.event_key} item={item} />
                  ))}
                </ul>
              </div>
            )}
          </div>
        </GlassCard>
      </div>
    </div>
  );
}
