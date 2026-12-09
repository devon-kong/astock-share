import { useMemo, useState } from "react";
import { Link } from "react-router-dom";
import { ArrowDown, ArrowUp, ArrowUpDown, Layers, Loader2, Search, X } from "lucide-react";
import { GlassCard } from "@/components/ui/GlassCard";
import { EChart } from "@/components/ui/EChart";
import { usePalette } from "@/components/ui/chartPalette";
import { LegacyInfoTip } from "./LegacyInfoTip";
import type { FlowSectorRow, IndustryDrilldown } from "@/lib/legacyTypes";
import { cn } from "@/lib/utils";

const pctColor = (p: number | null | undefined) =>
  p == null ? "text-muted-foreground/50" : p > 0 ? "text-danger" : p < 0 ? "text-success" : "text-muted-foreground";

const pctText = (v: number | null | undefined, digits = 2) =>
  v == null || !Number.isFinite(v) ? "—" : `${v > 0 ? "+" : ""}${v.toFixed(digits)}%`;

const ppText = (v: number | null | undefined, digits = 2) =>
  v == null || !Number.isFinite(v) ? "—" : `${v > 0 ? "+" : ""}${v.toFixed(digits)} pp`;

const fmtYi = (yuan: number | null | undefined, digits = 2): string => {
  if (yuan == null || !Number.isFinite(yuan)) return "—";
  return `${(yuan / 1e8).toFixed(digits)} 亿`;
};

const signedYi = (yuan: number | null | undefined, digits = 2): string => {
  if (yuan == null || !Number.isFinite(yuan)) return "—";
  return `${yuan > 0 ? "+" : ""}${(yuan / 1e8).toFixed(digits)} 亿`;
};

type SortKey =
  | "large_net"
  | "intensity_1d_pct"
  | "intensity_5d_pct"
  | "large_net_5d"
  | "buy_coverage_pct"
  | "top3_share_pct"
  | "excess_5d_pct"
  | "up_ratio_pct";

interface Props {
  boards: FlowSectorRow[];
  industries: FlowSectorRow[];
  selectedIndustry: string | null;
  drilldown: IndustryDrilldown | null;
  drillLoading: boolean;
  showTips: boolean;
  onSelectIndustry: (industry: string | null) => void;
}

export function MoneyFlowSectorCard({
  boards,
  industries,
  selectedIndustry,
  drilldown,
  drillLoading,
  showTips,
  onSelectIndustry,
}: Props) {
  const palette = usePalette();
  const [dimension, setDimension] = useState<"industry" | "board">("industry");
  const [chartMetric, setChartMetric] = useState<"large_net" | "intensity_1d_pct">("large_net");
  const [colMode, setColMode] = useState<"compact" | "full">("compact");
  const [query, setQuery] = useState("");
  const [sortKey, setSortKey] = useState<SortKey>("large_net");
  const [sortDesc, setSortDesc] = useState(true);

  const rawRows = dimension === "board" ? boards : industries;

  // Top 5 净流入 vs Top 5 净流出双向柱图
  const topChartData = useMemo(() => {
    const valid = rawRows.filter((r) => r[chartMetric] != null);
    const sorted = [...valid].sort((a, b) => (b[chartMetric] ?? 0) - (a[chartMetric] ?? 0));
    const topIn = sorted.filter((r) => (r[chartMetric] ?? 0) > 0).slice(0, 5);
    const topOut = sorted
      .filter((r) => (r[chartMetric] ?? 0) < 0)
      .slice(-5)
      .reverse();
    // 合并顺序：上面正流入（从高到低），下面负流出（从低到高）
    return [...topIn, ...topOut.reverse()];
  }, [rawRows, chartMetric]);

  const topChartOption = useMemo(() => {
    if (topChartData.length === 0) return null;
    const isNet = chartMetric === "large_net";
    const labels = topChartData.map((r) => r.name);
    const values = topChartData.map((r) => {
      const v = r[chartMetric]!;
      return isNet ? Number((v / 1e8).toFixed(2)) : Number(v.toFixed(2));
    });
    return {
      animation: false,
      grid: { left: 108, right: 32, top: 14, bottom: 24 },
      tooltip: {
        trigger: "axis",
        axisPointer: { type: "shadow" },
        backgroundColor: palette.tooltipBg,
        borderColor: palette.axis,
        textStyle: { color: palette.tooltipText, fontSize: 11 },
        formatter: (raw: unknown) => {
          const arr = Array.isArray(raw) ? raw : [];
          const i = (arr[0] as { dataIndex?: number } | undefined)?.dataIndex ?? -1;
          const row = topChartData[i];
          if (!row) return "";
          return [
            `<b>${row.name}</b>（成交 ${row.traded_count}/${row.stock_count} 只）`,
            `当日大单净额：${signedYi(row.large_net)}`,
            `当日大单强度：${pctText(row.intensity_1d_pct)}`,
            `买盘覆盖率：${row.buy_coverage_pct != null ? `${row.buy_coverage_pct.toFixed(1)}%` : "—"}`,
            dimension === "industry" ? `<span style="opacity:.7">点击柱子展开该行业 5 日下钻</span>` : "",
          ]
            .filter(Boolean)
            .join("<br/>");
        },
      },
      xAxis: {
        type: "value",
        axisLabel: { color: palette.text, fontSize: 10, formatter: (v: number) => (isNet ? `${v}亿` : `${v}%`) },
        splitLine: { lineStyle: { color: palette.grid } },
      },
      yAxis: {
        type: "category",
        inverse: true,
        data: labels,
        axisLabel: { color: palette.text, fontSize: 11 },
        axisLine: { lineStyle: { color: palette.axis } },
      },
      series: [
        {
          type: "bar",
          data: values.map((v, idx) => ({
            value: v,
            itemStyle: {
              color: v >= 0 ? palette.rise : palette.fall,
              borderColor: topChartData[idx]?.name === selectedIndustry ? palette.primary : undefined,
              borderWidth: topChartData[idx]?.name === selectedIndustry ? 2 : 0,
            },
          })),
          label: {
            show: true,
            position: "right",
            fontSize: 10,
            color: palette.text,
            formatter: (p: { value: number }) => (isNet ? `${p.value > 0 ? "+" : ""}${p.value}亿` : `${p.value > 0 ? "+" : ""}${p.value}%`),
          },
        },
      ],
    };
  }, [topChartData, chartMetric, palette, selectedIndustry, dimension]);

  // 过滤 & 排序总表
  const filteredRows = useMemo(() => {
    const q = query.trim().toLowerCase();
    const list = q ? rawRows.filter((r) => r.name.toLowerCase().includes(q)) : rawRows;
    return [...list].sort((a, b) => {
      const av = a[sortKey];
      const bv = b[sortKey];
      if (av == null && bv == null) return 0;
      if (av == null) return 1;
      if (bv == null) return -1;
      return sortDesc ? bv - av : av - bv;
    });
  }, [rawRows, query, sortKey, sortDesc]);

  const toggleSort = (k: SortKey) => {
    if (sortKey === k) setSortDesc((v) => !v);
    else {
      setSortKey(k);
      setSortDesc(true);
    }
  };

  // 5日下钻双联图
  const drillOption = useMemo(() => {
    if (!drilldown || drilldown.series_5d.length === 0) return null;
    const s = drilldown.series_5d;
    return {
      animation: false,
      grid: { left: 52, right: 48, top: 28, bottom: 26 },
      legend: { top: 2, textStyle: { color: palette.text, fontSize: 10 } },
      tooltip: {
        trigger: "axis",
        backgroundColor: palette.tooltipBg,
        borderColor: palette.axis,
        textStyle: { color: palette.tooltipText, fontSize: 11 },
      },
      xAxis: {
        type: "category",
        data: s.map((d) => d.date.slice(5)),
        axisLabel: { color: palette.text, fontSize: 10 },
        axisLine: { lineStyle: { color: palette.axis } },
      },
      yAxis: [
        {
          type: "value",
          name: "大单净额(亿)",
          nameTextStyle: { color: palette.text, fontSize: 10 },
          axisLabel: { color: palette.text, fontSize: 10 },
          splitLine: { lineStyle: { color: palette.grid } },
        },
        {
          type: "value",
          name: "比例(%)",
          min: 0,
          max: 100,
          nameTextStyle: { color: palette.text, fontSize: 10 },
          axisLabel: { color: palette.text, fontSize: 10, formatter: "{value}%" },
          splitLine: { show: false },
        },
      ],
      series: [
        {
          name: "大单净额(亿)",
          type: "bar",
          yAxisIndex: 0,
          data: s.map((d) => {
            const v = d.large_net != null ? Number((d.large_net / 1e8).toFixed(2)) : null;
            return { value: v, itemStyle: { color: (v ?? 0) >= 0 ? palette.rise : palette.fall, opacity: 0.78 } };
          }),
        },
        {
          name: "买盘覆盖率(%)",
          type: "line",
          yAxisIndex: 1,
          data: s.map((d) => (d.buy_coverage_pct != null ? Number(d.buy_coverage_pct.toFixed(1)) : null)),
          lineStyle: { color: palette.primary, width: 2 },
          itemStyle: { color: palette.primary },
        },
        {
          name: "行业上涨占比(%)",
          type: "line",
          yAxisIndex: 1,
          data: s.map((d) => (d.up_ratio_pct != null ? Number(d.up_ratio_pct.toFixed(1)) : null)),
          lineStyle: { color: "#38bdf8", width: 1.5, type: "dashed" },
          itemStyle: { color: "#38bdf8" },
        },
      ],
    };
  }, [drilldown, palette]);

  const sortHeader = (k: SortKey, label: string, tip?: string) => (
    <th className="whitespace-nowrap px-2 py-2 text-right font-medium">
      <span className="inline-flex items-center justify-end gap-1">
        <button
          type="button"
          onClick={() => toggleSort(k)}
          className="inline-flex items-center gap-0.5 hover:text-foreground"
        >
          {label}
          {sortKey === k ? (
            sortDesc ? <ArrowDown className="h-3 w-3 text-primary" /> : <ArrowUp className="h-3 w-3 text-primary" />
          ) : (
            <ArrowUpDown className="h-3 w-3 opacity-40" />
          )}
        </button>
        {tip && <LegacyInfoTip title={label} text={tip} visible={showTips} />}
      </span>
    </th>
  );

  const pill = (active: boolean) =>
    cn(
      "rounded-md border px-2 py-1 text-[11px] transition-colors",
      active
        ? "border-primary/60 bg-primary/15 font-medium text-primary"
        : "border-border/60 text-muted-foreground hover:text-foreground",
    );

  return (
    <GlassCard className="space-y-4">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div className="flex items-center gap-1.5">
          <Layers className="h-4 w-4 text-primary" />
          <h2 className="text-sm font-semibold">板块与证监会行业资金分布</h2>
          <LegacyInfoTip
            title="板块与行业资金口径"
            text="统计上市板块(5)与证监会行业(86)当日及近5日大单资金流向。点击任意证监会行业可展开该行业 5 日趋势及领买/领卖个股。"
            visible={showTips}
          />
        </div>
        <div className="flex flex-wrap items-center gap-2">
          <div className="inline-flex gap-1">
            <button type="button" onClick={() => setDimension("board")} className={pill(dimension === "board")}>
              上市板块 ({boards.length})
            </button>
            <button type="button" onClick={() => setDimension("industry")} className={pill(dimension === "industry")}>
              证监会行业 ({industries.length})
            </button>
          </div>
          <div className="inline-flex gap-1">
            <button type="button" onClick={() => setChartMetric("large_net")} className={pill(chartMetric === "large_net")}>
              按大单净额
            </button>
            <button type="button" onClick={() => setChartMetric("intensity_1d_pct")} className={pill(chartMetric === "intensity_1d_pct")}>
              按大单强度%
            </button>
          </div>
        </div>
      </div>

      {/* Top 5 净流入 vs Top 5 净流出双向柱图 */}
      {topChartOption ? (
        <div>
          <p className="mb-1 text-[11px] text-muted-foreground">
            Top 5 净流入 vs Top 5 净流出（{chartMetric === "large_net" ? "当日大单净额，亿元" : "当日大单强度 = 大单净额 ÷ 成交额"}）
            {dimension === "industry" && " · 点击柱子可下钻 5 日明细"}
          </p>
          <EChart
            option={topChartOption}
            height={Math.max(220, topChartData.length * 26 + 44)}
            onClick={(raw) => {
              if (dimension !== "industry") return;
              const i = (raw as { dataIndex?: number } | null)?.dataIndex;
              if (typeof i === "number" && topChartData[i]) {
                onSelectIndustry(topChartData[i]!.name);
              }
            }}
          />
        </div>
      ) : (
        <p className="py-4 text-center text-xs text-muted-foreground">{rawRows.length ? "该指标没有可绘制的净流入或净流出。" : "所选日期和市场尚无逐股资金明细，可点页面顶部的刷新补取。"}</p>
      )}

      {/* 行业 5 日下钻面板 */}
      {selectedIndustry && (
        <div className="rounded-xl border border-primary/40 bg-primary/[0.04] p-3.5">
          <div className="mb-3 flex items-center justify-between gap-2">
            <div className="flex items-center gap-2">
              <h3 className="text-sm font-semibold text-foreground">行业 5 日下钻：{selectedIndustry}</h3>
              {drillLoading && <Loader2 className="h-3.5 w-3.5 animate-spin text-primary" />}
            </div>
            <button
              type="button"
              onClick={() => onSelectIndustry(null)}
              className="inline-flex items-center gap-1 rounded border border-border/60 px-2 py-0.5 text-[11px] text-muted-foreground hover:text-foreground"
            >
              <X className="h-3 w-3" /> 收起
            </button>
          </div>

          {!drilldown || drilldown.industry !== selectedIndustry ? (
            <p className="py-4 text-center text-xs text-muted-foreground">
              {drillLoading ? "正在加载该行业 5 日下钻数据…" : "暂无该行业的 5 日下钻明细。"}
            </p>
          ) : (
            <div className="space-y-3">
              {/* 4 KPI */}
              <div className="grid grid-cols-2 gap-2 sm:grid-cols-4">
                <div className="rounded-lg border border-border/60 bg-background/70 p-2.5">
                  <p className="text-[11px] text-muted-foreground">近5日大单累计净额</p>
                  <p className={cn("mt-0.5 font-mono text-base font-bold", pctColor(drilldown.kpis.large_net_5d))}>
                    {signedYi(drilldown.kpis.large_net_5d)}
                  </p>
                </div>
                <div className="rounded-lg border border-border/60 bg-background/70 p-2.5">
                  <p className="text-[11px] text-muted-foreground">近5日大单强度</p>
                  <p className={cn("mt-0.5 font-mono text-base font-bold", pctColor(drilldown.kpis.intensity_5d_pct))}>
                    {pctText(drilldown.kpis.intensity_5d_pct)}
                  </p>
                </div>
                <div className="rounded-lg border border-border/60 bg-background/70 p-2.5">
                  <p className="text-[11px] text-muted-foreground">5日均买盘覆盖率</p>
                  <p className="mt-0.5 font-mono text-base font-bold">
                    {drilldown.kpis.avg_buy_coverage_pct != null ? `${drilldown.kpis.avg_buy_coverage_pct.toFixed(1)}%` : "—"}
                  </p>
                </div>
                <div className="rounded-lg border border-border/60 bg-background/70 p-2.5">
                  <p className="text-[11px] text-muted-foreground">近5日较国证A超额</p>
                  <p className={cn("mt-0.5 font-mono text-base font-bold", pctColor(drilldown.kpis.excess_5d_pct))}>
                    {ppText(drilldown.kpis.excess_5d_pct)}
                  </p>
                </div>
              </div>

              {/* 5 日双联图 */}
              {drillOption && <EChart option={drillOption} height={210} />}

              {/* 领买 / 领卖 Top 3 个股 */}
              <div className="grid gap-3 md:grid-cols-2">
                {[
                  { title: "当日大单领买 Top 3", rows: drilldown.top_buy, color: "text-danger" },
                  { title: "当日大单领卖 Top 3", rows: drilldown.top_sell, color: "text-success" },
                ].map((col) => (
                  <div key={col.title} className="rounded-lg border border-border/50 bg-background/60 p-2.5">
                    <h4 className={cn("mb-1.5 text-xs font-semibold", col.color)}>{col.title}</h4>
                    {col.rows.length === 0 ? (
                      <p className="text-xs text-muted-foreground">暂无个股明细</p>
                    ) : (
                      <div className="space-y-1.5">
                        {col.rows.map((s) => (
                          <div key={s.symbol} className="flex items-center justify-between gap-2 text-xs">
                            <Link
                              to={`/research?symbol=${encodeURIComponent(s.symbol)}`}
                              className="truncate font-medium text-foreground hover:text-primary hover:underline"
                            >
                              {s.name ?? s.symbol}{" "}
                              <span className="font-mono text-[11px] text-muted-foreground">{s.symbol}</span>
                            </Link>
                            <div className="flex shrink-0 items-center gap-2 font-mono text-[11px]">
                              <span className={pctColor(s.return_pct)}>{pctText(s.return_pct)}</span>
                              <span className={cn("w-20 text-right font-medium", pctColor(s.large_net))}>
                                {signedYi(s.large_net)}
                              </span>
                            </div>
                          </div>
                        ))}
                      </div>
                    )}
                  </div>
                ))}
              </div>
              <p className="text-[11px] text-muted-foreground">
                客观资金排行，点击个股可进入「个股深挖」查看基本面与历史数据；不构成投资建议。
              </p>
            </div>
          )}
        </div>
      )}

      {/* 可搜索 / 排序总表 */}
      <div className="space-y-2 border-t border-border/50 pt-3">
        <div className="flex flex-wrap items-center justify-between gap-2">
          <div className="relative w-56">
            <Search className="pointer-events-none absolute left-2 top-1/2 h-3.5 w-3.5 -translate-y-1/2 text-muted-foreground" />
            <input
              type="text"
              value={query}
              onChange={(e) => setQuery(e.target.value)}
              placeholder={dimension === "industry" ? `搜索证监会行业（${industries.length}）…` : "搜索上市板块…"}
              className="w-full rounded-md border border-border/70 bg-background py-1 pl-7 pr-2 text-xs text-foreground focus:outline-none focus:ring-1 focus:ring-primary"
            />
          </div>
          <div className="inline-flex items-center gap-1">
            <button type="button" onClick={() => setColMode("compact")} className={pill(colMode === "compact")}>
              精简列
            </button>
            <button type="button" onClick={() => setColMode("full")} className={pill(colMode === "full")}>
              完整列
            </button>
          </div>
        </div>

        <div className="max-h-96 overflow-auto">
          <table className="w-full text-xs">
            <thead className="sticky top-0 z-10 bg-card/95 backdrop-blur">
              <tr className="border-b border-border/50 text-left text-[11px] text-muted-foreground">
                <th className="px-2 py-2 font-medium">{dimension === "industry" ? "行业（点击下钻）" : "板块"}</th>
                <th className="px-2 py-2 text-right font-medium">成交/总数</th>
                {sortHeader("large_net", "当日大单净额", "超大单 + 大单净流入金额（亿元）。")}
                {sortHeader("intensity_1d_pct", "当日大单强度", "当日大单净额 ÷ 当日成交额 × 100%，消除行业体量差异。")}
                {sortHeader("intensity_5d_pct", "5日大单强度", "近 5 个交易日大单累计净额 ÷ 近 5 日成交额 × 100%。")}
                {colMode === "full" && sortHeader("large_net_5d", "5日大单净额", "近 5 个交易日大单累计净流入（亿元）。")}
                {sortHeader("buy_coverage_pct", "买盘覆盖率", "行业内当日大单净流入为正的个股占比，越高说明资金流入越普涨而非单股拉动。")}
                {colMode === "full" && sortHeader("top3_share_pct", "前三集中度", "净流入前 3 只个股占行业净流入绝对值占比，过高说明资金集中在少数权重股。")}
                {sortHeader("excess_5d_pct", "5日超额", "近 5 日行业等权涨跌幅减去国证A指近 5 日涨跌幅（百分点）。")}
                {colMode === "full" && sortHeader("up_ratio_pct", "当日上涨占比", "行业内当日上涨个股占可比个股比例。")}
              </tr>
            </thead>
            <tbody>
              {filteredRows.map((r) => {
                const clickable = dimension === "industry";
                const isSel = clickable && selectedIndustry === r.name;
                return (
                  <tr
                    key={r.name}
                    onClick={() => clickable && onSelectIndustry(isSel ? null : r.name)}
                    className={cn(
                      "border-b border-border/30 last:border-0",
                      clickable && "cursor-pointer hover:bg-muted/40",
                      isSel && "bg-primary/10",
                    )}
                  >
                    <td className="whitespace-nowrap px-2 py-1.5 font-medium">
                      {r.name}
                      {colMode === "full" && r.amount != null && (
                        <span className="ml-1.5 font-mono text-[10px] text-muted-foreground">({fmtYi(r.amount, 0)})</span>
                      )}
                    </td>
                    <td className="whitespace-nowrap px-2 py-1.5 text-right font-mono text-muted-foreground">
                      {r.traded_count}/{r.stock_count}
                    </td>
                    <td className={cn("whitespace-nowrap px-2 py-1.5 text-right font-mono font-medium", pctColor(r.large_net))}>
                      {signedYi(r.large_net)}
                    </td>
                    <td className={cn("whitespace-nowrap px-2 py-1.5 text-right font-mono", pctColor(r.intensity_1d_pct))}>
                      {pctText(r.intensity_1d_pct)}
                    </td>
                    <td className={cn("whitespace-nowrap px-2 py-1.5 text-right font-mono", pctColor(r.intensity_5d_pct))}>
                      {pctText(r.intensity_5d_pct)}
                    </td>
                    {colMode === "full" && (
                      <td className={cn("whitespace-nowrap px-2 py-1.5 text-right font-mono", pctColor(r.large_net_5d))}>
                        {signedYi(r.large_net_5d)}
                      </td>
                    )}
                    <td className="whitespace-nowrap px-2 py-1.5 text-right font-mono">
                      {r.buy_coverage_pct != null ? `${r.buy_coverage_pct.toFixed(1)}%` : "—"}
                    </td>
                    {colMode === "full" && (
                      <td className="whitespace-nowrap px-2 py-1.5 text-right font-mono text-muted-foreground">
                        {r.top3_share_pct != null ? `${r.top3_share_pct.toFixed(1)}%` : "—"}
                      </td>
                    )}
                    <td className={cn("whitespace-nowrap px-2 py-1.5 text-right font-mono", pctColor(r.excess_5d_pct))}>
                      {ppText(r.excess_5d_pct)}
                    </td>
                    {colMode === "full" && (
                      <td className="whitespace-nowrap px-2 py-1.5 text-right font-mono">
                        {r.up_ratio_pct != null ? `${r.up_ratio_pct.toFixed(1)}%` : "—"}
                      </td>
                    )}
                  </tr>
                );
              })}
            </tbody>
          </table>
        </div>
      </div>
    </GlassCard>
  );
}
