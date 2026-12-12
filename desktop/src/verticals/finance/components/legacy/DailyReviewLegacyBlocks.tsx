import { useState } from "react";
import { ArrowUpRight, CalendarClock, Layers, Link2 } from "lucide-react";
import { GlassCard } from "@/components/ui/GlassCard";
import { LegacyInfoTip } from "./LegacyInfoTip";
import type { DailyReviewLegacyResponse, IndustryPerfItem, LegacyIndexSnapshot, LegacyIndexTrendRow } from "@/lib/legacyTypes";
import { cn } from "@/lib/utils";

const pctColor = (p: number | null | undefined) =>
  p == null ? "text-muted-foreground/50" : p > 0 ? "text-danger" : p < 0 ? "text-success" : "text-muted-foreground";

const pctText = (v: number | null | undefined, digits = 2) =>
  v == null || !Number.isFinite(v) ? "—" : `${v > 0 ? "+" : ""}${v.toFixed(digits)}%`;

const ppText = (v: number | null | undefined, digits = 2) =>
  v == null || !Number.isFinite(v) ? "—" : `${v > 0 ? "+" : ""}${v.toFixed(digits)} pp`;

const fmtYi = (yuan: number | null | undefined, digits = 1): string => {
  if (yuan == null || !Number.isFinite(yuan)) return "—";
  const yi = yuan / 1e8;
  if (Math.abs(yi) >= 10000) return `${(yi / 10000).toFixed(2)} 万亿`;
  return `${yi.toFixed(digits)} 亿`;
};

const signedYi = (yuan: number | null | undefined, digits = 1): string => {
  if (yuan == null || !Number.isFinite(yuan)) return "—";
  return `${yuan > 0 ? "+" : ""}${fmtYi(yuan, digits)}`;
};

/** 选中指数的日内 6 项结构拆解条 */
export function IntradayStrip({ index, legacyDay }: { index: LegacyIndexSnapshot | null; legacyDay: string | null }) {
  if (!index) return null;
  const d = index.intraday;
  const items: { k: string; v: string; tone?: string; tip: string }[] = [
    { k: "日涨跌", v: pctText(d.day_change_pct), tone: pctColor(d.day_change_pct), tip: "收盘价相对前收盘价涨跌幅。" },
    { k: "隔夜跳空", v: pctText(d.overnight_gap_pct), tone: pctColor(d.overnight_gap_pct), tip: "(开盘价 ÷ 前收盘价 − 1) × 100%。" },
    { k: "开盘至收盘", v: pctText(d.open_to_close_pct), tone: pctColor(d.open_to_close_pct), tip: "(收盘价 ÷ 开盘价 − 1) × 100%，反映盘中实体方向。" },
    { k: "振幅", v: d.amplitude_pct == null ? "—" : `${d.amplitude_pct.toFixed(2)}%`, tip: "(最高价 − 最低价) ÷ 前收盘价 × 100%。" },
    { k: "收盘区间位置", v: d.close_pos_pct == null ? "—" : `${d.close_pos_pct.toFixed(1)}%`, tip: "(收盘价 − 最低价) ÷ (最高价 − 最低价) × 100%，100% 表示收在日内最高。" },
    { k: "距近20日高点回撤", v: pctText(d.drawdown_20d_pct), tone: pctColor(d.drawdown_20d_pct), tip: "(收盘价 ÷ 近20日最高价 − 1) × 100%。" },
  ];
  return (
    <div className="mb-4 rounded-xl border border-border/60 bg-muted/20 p-3">
      <div className="mb-2 flex flex-wrap items-center justify-between gap-2 text-xs">
        <span className="font-semibold text-foreground">
          {index.name}（{index.code}）日内结构拆解{legacyDay && `（${legacyDay} 历史库）`}
        </span>
        <span className="font-mono text-[11px] text-muted-foreground">
          开 {index.open?.toFixed(2) ?? "—"} · 高 {index.high?.toFixed(2) ?? "—"} · 低 {index.low?.toFixed(2) ?? "—"} · 收 {index.close?.toFixed(2) ?? "—"}
        </span>
      </div>
      <div className="grid grid-cols-2 gap-2 sm:grid-cols-3 lg:grid-cols-6">
        {items.map((it) => (
          <div key={it.k} className="rounded-lg border border-border/50 bg-background/60 px-2.5 py-1.5">
            <div className="flex items-center gap-1 text-[11px] text-muted-foreground">
              <span>{it.k}</span>
              <LegacyInfoTip title={it.k} text={it.tip} />
            </div>
            <p className={cn("mt-0.5 font-mono text-sm font-semibold tabular-nums", it.tone)}>{it.v}</p>
          </div>
        ))}
      </div>
    </div>
  );
}

function IndustryTable({ title, rows }: { title: string; rows: IndustryPerfItem[] }) {
  return (
    <div>
      <h4 className="mb-1.5 text-xs font-semibold text-foreground">{title}</h4>
      {rows.length === 0 ? (
        <p className="py-2 text-xs text-muted-foreground">暂无行业数据</p>
      ) : (
        <div className="overflow-x-auto">
          <table className="w-full text-xs">
            <thead>
              <tr className="border-b border-border/50 text-left text-[11px] text-muted-foreground">
                <th className="whitespace-nowrap px-2 py-1.5 font-medium">行业</th>
                <th className="whitespace-nowrap px-2 py-1.5 text-right font-medium">家数</th>
                <th className="whitespace-nowrap px-2 py-1.5 text-right font-medium">当日等权</th>
                <th className="whitespace-nowrap px-2 py-1.5 text-right font-medium">5日等权</th>
                <th className="whitespace-nowrap px-2 py-1.5 text-right font-medium">5日超额</th>
                <th className="whitespace-nowrap px-2 py-1.5 text-right font-medium">成交份额</th>
                <th className="whitespace-nowrap px-2 py-1.5 text-right font-medium">份额变动</th>
              </tr>
            </thead>
            <tbody>
              {rows.map((r) => (
                <tr key={r.industry} className="border-b border-border/30 last:border-0">
                  <td className="whitespace-nowrap px-2 py-1.5 font-medium">{r.industry}</td>
                  <td className="whitespace-nowrap px-2 py-1.5 text-right font-mono tabular-nums text-muted-foreground">{r.stock_count ?? "—"}</td>
                  <td className={cn("whitespace-nowrap px-2 py-1.5 text-right font-mono tabular-nums", pctColor(r.ew_day_pct))}>{pctText(r.ew_day_pct)}</td>
                  <td className={cn("whitespace-nowrap px-2 py-1.5 text-right font-mono tabular-nums", pctColor(r.ew_5d_pct))}>{pctText(r.ew_5d_pct)}</td>
                  <td className={cn("whitespace-nowrap px-2 py-1.5 text-right font-mono tabular-nums", pctColor(r.excess_5d_pct))}>{ppText(r.excess_5d_pct)}</td>
                  <td className="whitespace-nowrap px-2 py-1.5 text-right font-mono tabular-nums">
                    {r.turnover_share_pct == null ? "—" : `${r.turnover_share_pct.toFixed(2)}%`}
                  </td>
                  <td className={cn("whitespace-nowrap px-2 py-1.5 text-right font-mono tabular-nums", pctColor(r.turnover_share_chg_pp))}>
                    {ppText(r.turnover_share_chg_pp)}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
    </div>
  );
}

type LiveBreadthProp = {
  date: string | null;
  up: number | null;
  down: number | null;
  flat: number | null;
  exchanges: { market: "SH" | "SZ" | "BJ"; up: number | null; down: number | null; flat: number | null; amount: number | null }[];
} | null;
type LiveStyleProp = {
  day: string | null;
  hs300: { day: number | null; cum5: number | null };
  csi1000: { day: number | null; cum5: number | null };
  d1: number | null;
  d5: number | null;
} | null;

/** 区块 3：市场结构与行业表现（分市场对照、个股分布、大小盘风格、行业等权表现） */
export function MarketStructureSection({ legacy, liveBreadth, liveStyle, liveDay }: {
  legacy: DailyReviewLegacyResponse | null;
  liveBreadth?: LiveBreadthProp;
  liveStyle?: LiveStyleProp;
  liveDay?: string | null;
}) {
  const [indTab, setIndTab] = useState<"day" | "cum5">("day");

  if (!legacy || !legacy.meta.available) {
    return (
      <GlassCard>
        <p className="py-4 text-center text-xs text-muted-foreground">
          历史市场结构库暂不可用{legacy?.meta.gaps?.length ? `：${legacy.meta.gaps.join("；")}` : "。"}
        </p>
      </GlassCard>
    );
  }

  const topInd = indTab === "day" ? legacy.industry_perf.day_top : legacy.industry_perf.cum5_top;
  const botInd = indTab === "day" ? legacy.industry_perf.day_bottom : legacy.industry_perf.cum5_bottom;
  const topTurn = legacy.industry_perf.top_turnover_industry;
  const live = liveBreadth && liveDay && liveBreadth.date === liveDay ? liveBreadth : null;
  const liveStyleUsed = liveStyle && liveDay && liveStyle.day === liveDay ? liveStyle : null;
  const styleRows = legacy.style_compare.rows.map((r) => {
    if (!liveStyleUsed) return r;
    if (r.key === "HS300") return { ...r, day_pct: liveStyleUsed.hs300.day, cum_5d_pct: liveStyleUsed.hs300.cum5 };
    if (r.key === "CSI1000") return { ...r, day_pct: liveStyleUsed.csi1000.day, cum_5d_pct: liveStyleUsed.csi1000.cum5 };
    return { ...r, day_pct: liveStyleUsed.d1, cum_5d_pct: liveStyleUsed.d5 };
  });

  return (
    <div className="space-y-4">
      {/* 3.1 分市场成交与涨跌对照表 */}
      <GlassCard>
        <div className="mb-2 flex items-center gap-1.5">
          <h3 className="text-sm font-semibold">分市场成交与涨跌对照</h3>
          <LegacyInfoTip
            title="分市场成交与涨跌对照"
            text="按沪市A股、深市A股、北交所分列统计上涨占比（上涨家数÷可比家数）、代表指数涨跌、成交额及较前日变化。"
          />
          {legacy.meta.resolved_date && (
            <span className="ml-auto text-[11px] text-muted-foreground">{legacy.meta.resolved_date}</span>
          )}
        </div>
        {legacy.market_compare.length === 0 ? (
          <p className="py-3 text-xs text-muted-foreground">当日暂无分市场对照数据。</p>
        ) : (
          <div className="overflow-x-auto">
            <table className="w-full text-xs">
              <thead>
                <tr className="border-b border-border/50 text-left text-[11px] text-muted-foreground">
                  <th className="px-2 py-1.5 font-medium">市场</th>
                  <th className="px-2 py-1.5 font-medium">上涨占比温度条（含平盘）</th>
                  <th className="px-2 py-1.5 font-medium">代表指数</th>
                  <th className="px-2 py-1.5 text-right font-medium">成交额</th>
                  <th className="px-2 py-1.5 text-right font-medium">较前日</th>
                  <th className="px-2 py-1.5 text-right font-medium">成交占比</th>
                  <th className="px-2 py-1.5 text-right font-medium">挂牌 / 可比</th>
                  <th className="px-2 py-1.5 text-right font-medium">涨 / 跌 / 平</th>
                </tr>
              </thead>
              <tbody>
                {legacy.market_compare.map((m) => {
                  const ex = liveBreadth && liveDay && liveBreadth.date === liveDay
                    ? liveBreadth.exchanges.find(e => e.market === (m.market === "SSE" ? "SH" : m.market === "SZSE" ? "SZ" : "BJ"))
                    : undefined;
                  const hasLive = ex != null && ex.up != null && ex.down != null && ex.flat != null;
                  const up = hasLive ? ex.up : m.up_count;
                  const down = hasLive ? ex.down : m.down_count;
                  const flat = hasLive ? ex.flat : m.flat_count;
                  const comparable = hasLive ? (up! + down! + flat!) : m.comparable_count;
                  const ratio = up != null && comparable ? Math.max(0, Math.min(100, (up / comparable) * 100)) : m.up_ratio_pct;
                  return (
                    <tr key={m.market} className="border-b border-border/30 last:border-0">
                      <td className="whitespace-nowrap px-2 py-2 font-medium">{m.label}</td>
                      <td className="min-w-[140px] px-2 py-2">
                        <div className="flex items-center gap-2">
                          <div className="h-2 flex-1 overflow-hidden rounded-full bg-success/25">
                            {ratio != null && (
                              <div className="h-full rounded-full bg-danger/80" style={{ width: `${Math.max(0, Math.min(100, ratio))}%` }} />
                            )}
                          </div>
                          <span className="w-11 text-right font-mono tabular-nums">
                            {ratio == null ? "—" : `${ratio.toFixed(1)}%`}
                          </span>
                        </div>
                      </td>
                      <td className="whitespace-nowrap px-2 py-2">
                        <span>{m.rep_index_name}</span>{" "}
                        <span className={cn("font-mono", pctColor(m.rep_index_pct))}>{pctText(m.rep_index_pct)}</span>
                      </td>
                      <td className="whitespace-nowrap px-2 py-2 text-right font-mono">{fmtYi(ex?.amount ?? m.turnover)}</td>
                      <td className={cn("whitespace-nowrap px-2 py-2 text-right font-mono", pctColor(m.turnover_chg))}>
                        {signedYi(m.turnover_chg)}
                        {m.turnover_chg_pct != null && (
                          <span className="ml-1 text-[10px] opacity-80">({pctText(m.turnover_chg_pct, 1)})</span>
                        )}
                      </td>
                      <td className="whitespace-nowrap px-2 py-2 text-right font-mono">
                        {m.turnover_share_pct == null ? "—" : `${m.turnover_share_pct.toFixed(1)}%`}
                      </td>
                      <td className="whitespace-nowrap px-2 py-2 text-right font-mono text-muted-foreground">
                        {m.listed_count ?? "—"} / {comparable ?? "—"}
                      </td>
                      <td className="whitespace-nowrap px-2 py-2 text-right font-mono">
                        <span className="text-danger">{up ?? "—"}</span> /{" "}
                        <span className="text-success">{down ?? "—"}</span> /{" "}
                        <span className="text-muted-foreground">{flat ?? "—"}</span>
                      </td>
                    </tr>
                  );
                })}
              </tbody>
            </table>
          </div>
        )}
        {live && (
          <p className="mt-2 text-[11px] text-muted-foreground">
            {live.exchanges.some(e => e.up != null)
              ? "涨跌家数与成交额取东财当日涨跌分布块；中位数、行业与风格仍按历史归档展示。"
              : `东财分所涨跌家数未取到（部分覆盖）；分所涨跌家数留空，不用当日归档替代。上方东财合计 ${live.up ?? "—"}/${live.down ?? "—"}（平 ${live.flat ?? "—"}）。`}
          </p>
        )}
      </GlassCard>

      {/* 3.2 个股涨跌分布表 & 3.3 大小盘5日风格表 */}
      <div className="grid gap-4 lg:grid-cols-2">
        <GlassCard className="min-w-0">
          <div className="mb-2 flex items-center gap-1.5">
            <h3 className="text-sm font-semibold">沪深个股涨跌分布</h3>
            <LegacyInfoTip
              title="个股涨跌中位数与±3%占比"
              text="中位数反映全市场一半个股的真实体感涨跌，可与指数表现对照；±3%占比刻画显著涨跌面宽度。"
            />
          </div>
          {legacy.stock_dist.rows.length === 0 ? (
            <p className="py-3 text-xs text-muted-foreground">暂无个股分布统计。</p>
          ) : (
            <div className="overflow-x-auto">
              <table className="w-full text-xs">
                <thead>
                  <tr className="border-b border-border/50 text-left text-[11px] text-muted-foreground">
                    <th className="px-2 py-1.5 font-medium">范围</th>
                    <th className="px-2 py-1.5 text-right font-medium">有效个股</th>
                    <th className="px-2 py-1.5 text-right font-medium">中位数</th>
                    <th className="px-2 py-1.5 text-right font-medium">涨超 3%</th>
                    <th className="px-2 py-1.5 text-right font-medium">跌超 3%</th>
                  </tr>
                </thead>
                <tbody>
                  {legacy.stock_dist.rows.map((r) => (
                    <tr key={r.scope} className="border-b border-border/30 last:border-0">
                      <td className="px-2 py-1.5 font-medium">{r.label}</td>
                      <td className="px-2 py-1.5 text-right font-mono text-muted-foreground">{r.covered ?? "—"}</td>
                      <td className={cn("px-2 py-1.5 text-right font-mono font-medium", pctColor(r.median_pct))}>
                        {pctText(r.median_pct)}
                      </td>
                      <td className="px-2 py-1.5 text-right font-mono text-danger">
                        {r.above3_count ?? "—"}
                        {r.above3_pct != null && <span className="ml-1 text-[10px]">({r.above3_pct.toFixed(1)}%)</span>}
                      </td>
                      <td className="px-2 py-1.5 text-right font-mono text-success">
                        {r.below3_count ?? "—"}
                        {r.below3_pct != null && <span className="ml-1 text-[10px]">({r.below3_pct.toFixed(1)}%)</span>}
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          )}
          {legacy.stock_dist.note && <p className="mt-2 text-[11px] text-muted-foreground">{legacy.stock_dist.note}</p>}
        </GlassCard>

        <GlassCard className="min-w-0">
          <div className="mb-2 flex items-center gap-1.5">
            <h3 className="text-sm font-semibold">大小盘 5 日风格对照</h3>
            <LegacyInfoTip
              title="300 减 1000（百分点）"
              text="沪深300 涨跌幅减去中证1000 涨跌幅：正值代表大盘权重相对占优，负值代表中小盘相对占优。"
            />
          </div>
          {legacy.style_compare.rows.length === 0 ? (
            <p className="py-3 text-xs text-muted-foreground">暂无风格对照数据。</p>
          ) : (
            <div className="overflow-x-auto">
              <table className="w-full text-xs">
                <thead>
                  <tr className="border-b border-border/50 text-left text-[11px] text-muted-foreground">
                    <th className="px-2 py-1.5 font-medium">口径</th>
                    <th className="px-2 py-1.5 text-right font-medium">当日涨跌</th>
                    <th className="px-2 py-1.5 text-right font-medium">近 5 日累计</th>
                  </tr>
                </thead>
                <tbody>
                  {styleRows.map((r) => (
                    <tr key={r.key} className={cn("border-b border-border/30 last:border-0", r.key === "SPREAD" && "bg-muted/30 font-semibold")}>
                      <td className="px-2 py-2">{r.label}</td>
                      <td className={cn("px-2 py-2 text-right font-mono", pctColor(r.day_pct))}>
                        {r.key === "SPREAD" ? ppText(r.day_pct) : pctText(r.day_pct)}
                      </td>
                      <td className={cn("px-2 py-2 text-right font-mono", pctColor(r.cum_5d_pct))}>
                        {r.key === "SPREAD" ? ppText(r.cum_5d_pct) : pctText(r.cum_5d_pct)}
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          )}
          {liveStyleUsed
            ? <p className="mt-2 text-[11px] text-muted-foreground">当日风格值取实时趋势块（东财/腾讯指数日线）；历史归档缺失时使用，未用今日快照补历史日。</p>
            : legacy.style_compare.note && <p className="mt-2 text-[11px] text-muted-foreground">{legacy.style_compare.note}</p>}
        </GlassCard>
      </div>

      {/* 3.4 行业表现 · 沪深A股 */}
      <GlassCard>
        <div className="mb-3 flex flex-wrap items-center justify-between gap-2">
          <div className="flex items-center gap-1.5">
            <Layers className="h-4 w-4 text-primary" />
            <h3 className="text-sm font-semibold">行业表现 · 沪深A股（证监会行业等权）</h3>
            <LegacyInfoTip
              title="行业等权涨跌与超额"
              text="行业内全部有效个股等权重计算涨跌幅，避免单只超大权重股扭曲；5日超额 = 行业5日等权 − 国证A指5日涨跌。"
            />
          </div>
          <div className="inline-flex gap-1">
            {(
              [
                ["day", "按当日排行"],
                ["cum5", "按近5日排行"],
              ] as const
            ).map(([k, lab]) => (
              <button
                key={k}
                type="button"
                onClick={() => setIndTab(k)}
                className={cn(
                  "rounded-md border px-2 py-0.5 text-[11px]",
                  indTab === k
                    ? "border-primary/60 bg-primary/15 font-medium text-primary"
                    : "border-border/60 text-muted-foreground hover:text-foreground",
                )}
              >
                {lab}
              </button>
            ))}
          </div>
        </div>
        <div className="space-y-4">
          <IndustryTable title={indTab === "day" ? "当日等权涨幅居前" : "近 5 日等权涨幅居前"} rows={topInd} />
          <IndustryTable title={indTab === "day" ? "当日等权跌幅居前" : "近 5 日等权跌幅居前"} rows={botInd} />
        </div>
        {topTurn && (
          <p className="mt-3 rounded-md bg-muted/30 px-2.5 py-1.5 text-[11px] text-muted-foreground">
            成交份额最高行业：<span className="font-medium text-foreground">{topTurn.industry}</span>（份额{" "}
            <span className="font-mono">{topTurn.turnover_share_pct?.toFixed(2) ?? "—"}%</span>，较前日{" "}
            <span className={cn("font-mono", pctColor(topTurn.turnover_share_chg_pp))}>
              {ppText(topTurn.turnover_share_chg_pp)}
            </span>
            ，当日等权{" "}
            <span className={cn("font-mono", pctColor(topTurn.ew_day_pct))}>{pctText(topTurn.ew_day_pct)}</span>）
          </p>
        )}
        {legacy.industry_perf.note && <p className="mt-1.5 text-[11px] text-muted-foreground">{legacy.industry_perf.note}</p>}
      </GlassCard>
    </div>
  );
}


/** 历史态:SQLite 指数日线归档里的中长线位置(不是实时快照) */
export function HistoricalIndexTrendSection({ legacy }: { legacy: DailyReviewLegacyResponse | null }) {
  const rows = legacy?.trend_indices.rows ?? [];
  const above = (v: boolean | null) => v === null ? <span className="text-muted-foreground/50">—</span>
    : <span className={v ? "text-danger" : "text-success"}>{v ? "上" : "下"}</span>;
  return (
    <GlassCard className="min-w-0">
      <div className="mb-2 flex flex-wrap items-baseline justify-between gap-2">
        <div className="flex items-center gap-1.5">
          <h3 className="text-sm font-semibold">历史指数中长期位置</h3>
          <LegacyInfoTip title="历史指数中长期位置"
            text="收盘、N 日涨跌、年初至今、离一年高点与 20/60/250 日均线全部由 SQLite 指数日线归档按固定公式计算；不是实时快照，也不补未来数据。" />
        </div>
        {legacy?.meta.resolved_date && <span className="text-[11px] text-muted-foreground">{legacy.meta.resolved_date}</span>}
      </div>
      {rows.length === 0 ? (
        <p className="py-3 text-xs text-muted-foreground">{legacy?.trend_indices.note || "所选日期没有可用的指数日线归档。"}</p>
      ) : (
        <div className="overflow-x-auto">
          <table className="w-full text-xs">
            <thead>
              <tr className="border-b border-border/50 text-left text-[11px] text-muted-foreground">
                <th className="whitespace-nowrap px-2 py-1.5 font-medium">指数</th>
                <th className="whitespace-nowrap px-2 py-1.5 text-right font-medium">收盘</th>
                <th className="whitespace-nowrap px-2 py-1.5 text-right font-medium">当日</th>
                <th className="whitespace-nowrap px-2 py-1.5 text-right font-medium">5 日</th>
                <th className="whitespace-nowrap px-2 py-1.5 text-right font-medium">20 日</th>
                <th className="whitespace-nowrap px-2 py-1.5 text-right font-medium">60 日</th>
                <th className="whitespace-nowrap px-2 py-1.5 text-right font-medium">250 日</th>
                <th className="whitespace-nowrap px-2 py-1.5 text-right font-medium">年初至今</th>
                <th className="whitespace-nowrap px-2 py-1.5 text-right font-medium">离一年高点</th>
                <th className="whitespace-nowrap px-2 py-1.5 text-center font-medium">20 / 60 / 250 日线</th>
              </tr>
            </thead>
            <tbody>
              {rows.map((r: LegacyIndexTrendRow) => (
                <tr key={r.code} className="border-b border-border/30 last:border-0">
                  <td className="whitespace-nowrap px-2 py-2 font-medium">{r.name}</td>
                  <td className="px-2 py-2 text-right font-mono">{r.close == null ? "—" : r.close.toLocaleString("zh-CN", { maximumFractionDigits: 2 })}</td>
                  {[r.change_pct, r.r5, r.r20, r.r60, r.r250, r.ytd, r.off_high_pct].map((v, i) => (
                    <td key={i} className={cn("whitespace-nowrap px-2 py-2 text-right font-mono", pctColor(v))}>{pctText(v)}</td>
                  ))}
                  <td className="whitespace-nowrap px-2 py-2 text-center font-mono">
                    {above(r.above_ma20)} / {above(r.above_ma60)} / {above(r.above_ma250)}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
      {legacy?.trend_indices.note && <p className="mt-2 text-[11px] text-muted-foreground">{legacy.trend_indices.note}</p>}
    </GlassCard>
  );
}

/** 历史态:逐股资金归档里的行业净额与成交额榜(不是实时榜单) */
export function HistoricalFlowSection({ legacy }: { legacy: DailyReviewLegacyResponse | null }) {
  const f = legacy?.history_flows;
  const sample = legacy?.public_history?.day === legacy?.meta.resolved_date ? legacy?.public_history : null;
  const coverage = sample?.coverage;
  const sh = legacy?.shortline_history;
  const flowRow = (label: string, value: number | null, pct: number | null) => (
    <div key={label} className="flex items-center gap-3 border-b border-border/30 pb-1.5 text-sm last:border-0">
      <span className="min-w-0 flex-1 truncate" title={label}>{label}</span>
      <span className={cn("font-mono text-xs", pctColor(pct))}>{pctText(pct)}</span>
      <span className={cn("w-24 text-right font-mono text-xs", pctColor(value))}>{signedYi(value)}</span>
    </div>
  );
  return (
    <div className="space-y-4">
      {sample && <GlassCard>
        <div className="flex flex-wrap items-baseline justify-between gap-2">
          <h3 className="text-sm font-semibold">公开来源复盘 · 独立样本</h3>
          <span className="text-[11px] text-muted-foreground">{sample.day}</span>
        </div>
        {sample.pools.map(row => <div key={row.provider} className="mt-3 border-t border-border/40 pt-2 text-xs">
          <div className="font-medium">{row.provider === "BaoStock" ? "BaoStock 日线复算 · 沪深非 ST" : "打板客收盘 · 沪深京非 ST"}</div>
          <div className="mt-1 flex flex-wrap gap-x-4 gap-y-1 font-mono">
            <span>涨停 {row.limit_up}</span><span>炸板 {row.broken}</span>
            <span>{row.provider === "Dabanke" ? "跌停（含 ST）" : "跌停"} {row.limit_down}</span>
            <span>最高板 {row.highest_board ?? "—"}</span>
            <span>1 进 2 {row.first_promoted ?? "—"} / {row.first_base ?? "—"}</span>
          </div>
          {row.provider === "BaoStock" && <p className="mt-1 text-muted-foreground">
            {row.listed_match === 1 ? "两所挂牌数已核对。" : "挂牌数或交易状态未完全核对。"}按普通涨跌幅规则计算，特殊交易日可能有差异。
          </p>}
        </div>)}
        {coverage && <p className="mt-3 text-xs leading-relaxed text-muted-foreground">
          新浪资金与同日收盘价吻合 {coverage.matched} / {coverage.active} 只成交候选。缺行 {coverage.absent} 只，价格不同 {coverage.differences} 只，成交分档全零 {coverage.empty_trades} 只。
        </p>}
        <p className="mt-2 text-[11px] text-muted-foreground">各来源的统计范围不同。短线样本单列，未计入东财原池。资金榜只纳入通过全市场核验的日期。</p>
      </GlassCard>}
      {!f?.available ? <GlassCard><h3 className="text-sm font-semibold">历史行业资金与成交额榜</h3><p className="py-3 text-xs text-muted-foreground">{f?.note || "所选日期没有逐股资金归档。"}</p></GlassCard> : <>
      <GlassCard>
        <div className="mb-2 flex flex-wrap items-baseline justify-between gap-2">
          <div className="flex items-center gap-1.5">
            <h3 className="text-sm font-semibold">历史行业资金 · 逐股归档</h3>
            <LegacyInfoTip title="历史行业资金"
              text="按证监会行业汇总逐股四档净额；净额 = 超大单 + 大单 + 小单 + 散单。旁列是行业内有效个股等权当日涨跌，不是行业指数涨跌。" />
          </div>
          <span className="text-[11px] text-muted-foreground">{legacy?.meta.resolved_date}</span>
        </div>
        <div className="grid gap-4 md:grid-cols-2">
          <div>
            <h4 className="mb-2 text-xs font-semibold text-danger">净流入居前</h4>
            <div className="space-y-1.5">{f.net_inflow.length === 0 ? <p className="text-xs text-muted-foreground">没有可展示的净流入行业（净额缺失或无符合项）</p> : f.net_inflow.map(x => flowRow(x.industry, x.total_net, x.ew_day_pct))}</div>
          </div>
          <div>
            <h4 className="mb-2 text-xs font-semibold text-success">净流出居前</h4>
            <div className="space-y-1.5">{f.net_outflow.length === 0 ? <p className="text-xs text-muted-foreground">没有可展示的净流出行业（净额缺失或无符合项）</p> : f.net_outflow.map(x => flowRow(x.industry, x.total_net, x.ew_day_pct))}</div>
          </div>
        </div>
        <p className="mt-2 text-[11px] text-muted-foreground">{f.note}</p>
      </GlassCard>

      <GlassCard>
        <div className="mb-2 flex flex-wrap items-baseline justify-between gap-2">
          <div className="flex items-center gap-1.5">
            <h3 className="text-sm font-semibold">成交额居前 20 · 逐股归档</h3>
            <LegacyInfoTip title="历史成交额榜"
              text="按逐股四档成交额合计排序；名称来自同交易日归档名录，缺名录时只显示代码。该合计与交易所官方成交额有差异，不是官方排名。" />
          </div>
          <span className="text-[11px] text-muted-foreground">{legacy?.meta.resolved_date}</span>
        </div>
        {f.turnover_top.length === 0 ? <p className="py-3 text-xs text-muted-foreground">没有可排序的逐股成交额。</p> : (
          <div className="overflow-x-auto">
            <table className="w-full text-sm">
              <thead>
                <tr className="border-b border-border/50 text-left text-xs text-muted-foreground">
                  {["#", "名称", "成交额", "涨跌", "行业"].map(h => <th key={h} className="whitespace-nowrap px-2 py-2 font-medium">{h}</th>)}
                </tr>
              </thead>
              <tbody>
                {f.turnover_top.map((s, i) => (
                  <tr key={s.symbol} className="border-b border-border/30 last:border-0">
                    <td className="px-2 py-2 font-mono text-xs text-muted-foreground/50">{i + 1}</td>
                    <td className="whitespace-nowrap px-2 py-2"><span className="font-medium">{s.name || s.symbol}</span> <span className="text-xs text-muted-foreground/60">{s.symbol}</span></td>
                    <td className="whitespace-nowrap px-2 py-2 font-mono">{fmtYi(s.amount)}</td>
                    <td className={cn("px-2 py-2 font-mono", pctColor(s.return_pct))}>{pctText(s.return_pct)}</td>
                    <td className="whitespace-nowrap px-2 py-2 text-xs text-muted-foreground">{s.industry || "未分类"}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </GlassCard></>}
      <GlassCard>
        <h3 className="text-sm font-semibold">历史龙虎榜 · {legacy?.meta.resolved_date}</h3>
        <p className="py-2 text-xs text-muted-foreground">
          {legacy?.market !== "ALL" ? "分所龙虎榜未归档，全国读数不计入所选市场。"
            : sh?.dragon_rows != null || sh?.dragon_stocks != null || sh?.dragon_detail_available
              ? <>披露 {sh.dragon_rows ?? "—"} 条 / {sh.dragon_stocks ?? "—"} 只。{sh.dragon_detail_available ? "同日原始明细有留档。" : "未保留同日明细原件指针。"} </>
              : "该日龙虎榜披露读数未归档，条数及股票数未知。"}
        </p>
      </GlassCard>
    </div>
  );
}

/** 区块 4：互联互通 & 当日事件（并排两卡） */
export function ConnectAndEventsSection({ legacy }: { legacy: DailyReviewLegacyResponse | null }) {
  if (!legacy || !legacy.meta.available) return null;
  const activeSlots = legacy.events.slots.filter((s) => s.items.length > 0);

  return (
    <div className="grid gap-4 lg:grid-cols-[1.15fr_1fr]">
      {/* 互联互通明细 */}
      <GlassCard className="min-w-0">
        <div className="mb-2 flex items-center gap-1.5">
          <Link2 className="h-4 w-4 text-primary" />
          <h3 className="text-sm font-semibold">互联互通（北向 / 南向）</h3>
          <LegacyInfoTip
            title="互联互通披露口径"
            text="自 2024-08-19 起北向资金不再盘后披露单日买卖总额与净买入，仅披露成交额；南向港股通继续完整披露买卖与净买入（单位港元）。"
          />
        </div>
        {legacy.connect.rows.length === 0 ? (
          <p className="py-4 text-xs text-muted-foreground">当日暂无互联互通记录。</p>
        ) : (
          <div className="overflow-x-auto">
            <table className="w-full text-xs">
              <thead>
                <tr className="border-b border-border/50 text-left text-[11px] text-muted-foreground">
                  <th className="whitespace-nowrap px-1.5 py-1.5 font-medium">通道</th>
                  <th className="whitespace-nowrap px-1.5 py-1.5 text-right font-medium">成交额</th>
                  <th className="whitespace-nowrap px-1.5 py-1.5 text-right font-medium">买入</th>
                  <th className="whitespace-nowrap px-1.5 py-1.5 text-right font-medium">卖出</th>
                  <th className="whitespace-nowrap px-1.5 py-1.5 text-right font-medium">净买入</th>
                </tr>
              </thead>
              <tbody>
                {legacy.connect.rows.map((r) => {
                  const fAmt = (v: number | null) => (v == null ? "—" : `${(v / 1e8).toFixed(2)}亿`);
                  const fSigned = (v: number | null) => (v == null ? "—" : `${v > 0 ? "+" : ""}${(v / 1e8).toFixed(2)}亿`);
                  const undisclosed = r.buy_sell_status === "not_disclosed";
                  return (
                    <tr key={r.channel} className="border-b border-border/30 last:border-0">
                      <td className="whitespace-nowrap px-1.5 py-1.5 font-medium">
                        {r.label}
                        <span className="ml-1 text-[10px] font-normal text-muted-foreground">
                          {r.currency === "HKD" ? "(港元)" : "(元)"}
                        </span>
                      </td>
                      <td className="whitespace-nowrap px-1.5 py-1.5 text-right font-mono tabular-nums">{fAmt(r.turnover)}</td>
                      <td className="whitespace-nowrap px-1.5 py-1.5 text-right font-mono tabular-nums text-muted-foreground">
                        {undisclosed ? "未披露" : fAmt(r.buy)}
                      </td>
                      <td className="whitespace-nowrap px-1.5 py-1.5 text-right font-mono tabular-nums text-muted-foreground">
                        {undisclosed ? "未披露" : fAmt(r.sell)}
                      </td>
                      <td className={cn("whitespace-nowrap px-1.5 py-1.5 text-right font-mono font-medium tabular-nums", undisclosed ? "text-muted-foreground" : pctColor(r.net))}>
                        {undisclosed ? "未披露" : fSigned(r.net)}
                      </td>
                    </tr>
                  );
                })}
              </tbody>
            </table>
          </div>
        )}
        {legacy.connect.note && <p className="mt-2 text-[11px] text-muted-foreground">{legacy.connect.note}</p>}
      </GlassCard>

      {/* 当日大事与 7 时段公告清单 */}
      <GlassCard className="min-w-0">
        <div className="mb-2 flex items-center justify-between gap-2">
          <div className="flex items-center gap-1.5">
            <CalendarClock className="h-4 w-4 text-primary" />
            <h3 className="text-sm font-semibold">当日相关事件</h3>
            <span className="rounded-full bg-muted px-1.5 py-0.5 text-[10px] text-muted-foreground">
              日历 {legacy.events.calendar_day_count} 条
            </span>
          </div>
        </div>

        {/* 大事日历 Top3 预览 */}
        {legacy.events.calendar_top3.length > 0 && (
          <div className="mb-3 space-y-1.5 rounded-lg border border-border/50 bg-muted/20 p-2.5">
            <p className="text-[11px] font-medium text-muted-foreground">官方大事日历当日预览</p>
            {legacy.events.calendar_top3.map((ev) => (
              <div key={ev.event_key} className="flex items-start justify-between gap-2 text-xs">
                <div className="min-w-0">
                  <span className="mr-1.5 rounded border border-border/70 px-1 text-[10px] text-muted-foreground">
                    {ev.country} · {ev.topic}
                  </span>
                  <span className="font-medium">{ev.title}</span>
                  {ev.time && <span className="ml-1.5 font-mono text-[10px] text-muted-foreground">{ev.time}</span>}
                </div>
                {ev.url && (
                  <a href={ev.url} target="_blank" rel="noopener noreferrer" className="shrink-0 text-primary hover:underline" title="打开官方原文">
                    <ArrowUpRight className="h-3.5 w-3.5" />
                  </a>
                )}
              </div>
            ))}
          </div>
        )}

        {/* 按 7 时段分组的公告清单 */}
        {activeSlots.length === 0 ? (
          <p className="py-3 text-xs text-muted-foreground">当日暂无分时段政策与公告记录。</p>
        ) : (
          <div className="max-h-72 space-y-2.5 overflow-y-auto pr-1">
            {activeSlots.map((group) => (
              <div key={group.slot}>
                <p className="mb-1 text-[11px] font-semibold text-primary">
                  {group.label}（{group.items.length}）
                </p>
                <ul className="space-y-1.5">
                  {group.items.map((item) => (
                    <li key={item.event_id} className="rounded-lg border border-border/40 bg-background/50 p-2 text-xs">
                      <div className="flex items-start justify-between gap-2">
                        <span className="font-medium leading-4">{item.title}</span>
                        {item.source_url && (
                          <a
                            href={item.source_url}
                            target="_blank"
                            rel="noopener noreferrer"
                            className="inline-flex shrink-0 items-center gap-0.5 text-[11px] text-primary hover:underline"
                          >
                            原文 <ArrowUpRight className="h-3 w-3" />
                          </a>
                        )}
                      </div>
                      <p className="mt-0.5 text-[11px] text-muted-foreground">
                        {item.issuer} · {item.category} · 发布 {item.published_local_date}
                        {item.reaction_date ? ` · 最早反应日 ${item.reaction_date}` : ""}
                      </p>
                      {item.summary && <p className="mt-1 text-[11px] leading-4 text-muted-foreground">{item.summary}</p>}
                    </li>
                  ))}
                </ul>
              </div>
            ))}
          </div>
        )}
      </GlassCard>
    </div>
  );
}
