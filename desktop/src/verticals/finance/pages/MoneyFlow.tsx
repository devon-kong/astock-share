import { useMarketSync } from "@/hooks/useMarketSync";
import { TradingDatePicker, shanghaiDay, validPickerDate } from "@/components/ui/TradingDatePicker";
import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { useSearchParams } from "react-router-dom";
import {
  Activity, AlertCircle, ChevronLeft, ChevronRight, Coins, HelpCircle, Info, Link2, RefreshCw, ScatterChart,
} from "lucide-react";
import { backend } from "@/lib/backend";
import { parseBoardFlow, readableBlockEnvelope, type BoardFlow } from "@/lib/marketReview";
import { PageHeader } from "@/components/ui/PageHeader";
import { GlassCard } from "@/components/ui/GlassCard";
import { SegmentedToggle } from "@/components/ui/SegmentedToggle";
import { Disclaimer } from "@/components/ui/Disclaimer";
import { EChart } from "@/components/ui/EChart";
import { usePalette } from "@/components/ui/chartPalette";
import { LegacyInfoTip } from "@/components/legacy/LegacyInfoTip";
import { MoneyFlowSectorCard } from "@/components/legacy/MoneyFlowSectorCard";
import { useAiPage } from "../../../core/ai/pageContext";
import type { FlowHorizon, FlowSignal, MarketFilter, MoneyFlowResponse } from "@/lib/legacyTypes";
import { cn } from "@/lib/utils";

const MARKET_OPTIONS: { key: MarketFilter; label: string }[] = [
  { key: "ALL", label: "全市场" },
  { key: "SSE", label: "沪市" },
  { key: "SZSE", label: "深市" },
  { key: "BSE", label: "北交所" },
];

const pctColor = (p: number | null | undefined) =>
  p == null ? "text-muted-foreground/50" : p > 0 ? "text-danger" : p < 0 ? "text-success" : "text-muted-foreground";

const pctText = (v: number | null | undefined, digits = 2) =>
  v == null || !Number.isFinite(v) ? "—" : `${v > 0 ? "+" : ""}${v.toFixed(digits)}%`;

const fmtYi = (yuan: number | null | undefined, digits = 2): string => {
  if (yuan == null || !Number.isFinite(yuan)) return "—";
  const yi = yuan / 1e8;
  if (Math.abs(yi) >= 10000) return `${(yi / 10000).toFixed(2)} 万亿`;
  return `${yi.toFixed(digits)} 亿`;
};

const signedYi = (yuan: number | null | undefined, digits = 2): string => {
  if (yuan == null || !Number.isFinite(yuan)) return "—";
  return `${yuan > 0 ? "+" : ""}${fmtYi(yuan, digits)}`;
};

function CloseIndustryFlow({ day }: { day: string }) {
  const [flow, setFlow] = useState<BoardFlow | null>(null);
  useEffect(() => {
    const ac = new AbortController();
    backend.closeIndustryFlow(day, ac.signal).then(block => {
      const rows = parseBoardFlow(readableBlockEnvelope(block));
      if (!ac.signal.aborted && rows?.date === day) setFlow(rows);
    }).catch(() => {});
    return () => ac.abort();
  }, [day]);
  if (!flow?.rows.some(r => r.net != null)) return null;
  const inflows = flow.rows.filter(r => r.net != null && r.net > 0).slice(0, 3);
  const outflows = flow.rows.filter(r => r.net != null && r.net < 0).reverse().slice(0, 3);
  const list = (rows: BoardFlow["rows"]) => rows.map(r => `${r.name} ${signedYi(r.net)}`).join("、") || "无";
  return <GlassCard className="space-y-1 text-xs">
    <h3 className="text-sm font-semibold">当日行业资金 · {flow.date}</h3>
    <p className="text-muted-foreground">每日复盘收盘快照 · {flow.source}行业分类 · {flow.source === "新浪" ? "净额为行业流入减流出" : "主力净额"}。逐股四档资金单独归档。</p>
    <p>净流入居前　{list(inflows)}</p><p>净流出居前　{list(outflows)}</p>
  </GlassCard>;
}

export function MoneyFlow() {
  const palette = usePalette();
  const [searchParams, setSearchParams] = useSearchParams();
  const urlDateRaw = searchParams.get("date");
  const selectedDate = urlDateRaw && validPickerDate(urlDateRaw, undefined, shanghaiDay()) ? urlDateRaw : null;

  const [market, setMarket] = useState<MarketFilter>("ALL");
  const [showTips, setShowTips] = useState(true);
  const [trendMetric, setTrendMetric] = useState<"large_net" | "total_net">("large_net");
  const [connectWindow, setConnectWindow] = useState<20 | 60>(20);
  const [selectedIndustry, setSelectedIndustry] = useState<string | null>(null);
  const [signal, setSignal] = useState<FlowSignal>("net");
  const [horizon, setHorizon] = useState<FlowHorizon>("same_day");

  const sync = useMarketSync();
  const [response, setData] = useState<MoneyFlowResponse | null>(null);
  const data = response?.meta.requested_date === selectedDate && response.market === market ? response : null;
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const seqRef = useRef(0);

  const load = useCallback(async () => {
    const my = ++seqRef.current;
    setLoading(true);
    setError(null);
    try {
      const res = await backend.moneyFlow({
        ...(selectedDate ? { date: selectedDate } : {}),
        market,
        ...(selectedIndustry ? { industry: selectedIndustry } : {}),
        signal,
        horizon,
      });
      if (my === seqRef.current) setData(res);
    } catch (e) {
      if (my === seqRef.current) {
        setError(e instanceof Error ? e.message : String(e));
      }
    } finally {
      if (my === seqRef.current) setLoading(false);
    }
  }, [selectedDate, market, selectedIndustry, signal, horizon]);

  useEffect(() => {
    void load();
  }, [load, sync.revision]);

  const handleSelectDate = useCallback(
    (nextDate: string | null) => {
      setSearchParams((prev) => {
        const next = new URLSearchParams(prev);
        if (nextDate && validPickerDate(nextDate, undefined, shanghaiDay())) next.set("date", nextDate);
        else next.delete("date");
        return next;
      });
    },
    [setSearchParams],
  );

  const activeDay = data?.meta.resolved_date ?? selectedDate;
  const nav = data?.calendar_nav;
  const otherGaps = data?.meta.gaps.filter((gap) => gap !== data.plain_summary.source_note) ?? [];

  // AI Dock 上下文
  const aiContext = useMemo(() => {
    if (!data || !data.meta.available) return "资金流向：数据尚未就绪。";
    const k = data.kpis;
    const topIn = [...data.industries]
      .filter((r) => r.large_net != null)
      .sort((a, b) => b.large_net! - a.large_net!)
      .slice(0, 5)
      .map((r) => `${r.name}(${signedYi(r.large_net)}, 强度${pctText(r.intensity_1d_pct)})`)
      .join("、");
    const topOut = [...data.industries]
      .filter((r) => r.large_net != null)
      .sort((a, b) => a.large_net! - b.large_net!)
      .slice(0, 5)
      .map((r) => `${r.name}(${signedYi(r.large_net)})`)
      .join("、");
    return [
      `【资金流向 · ${activeDay ?? ""} · 口径 ${market}】`,
      `客观摘要：${data.plain_summary.headline}`,
      ...data.plain_summary.bullets.map((b) => `- ${b}`),
      k.large_net == null ? `当日四档资金尚无可核验的净额，最近归档 ${data.latest_flow_date ?? "缺失"}。` :
        `大单净流入 ${signedYi(k.large_net)}，占成交额 ${k.large_ratio_pct?.toFixed(2) ?? "—"}%，连续同向 ${Math.abs(k.streak_days)} 日。全单净流入 ${signedYi(k.total_net)}。`,
      `融资净买入 ${signedYi(k.margin_net)}（披露日 ${k.margin_date ?? "—"}），${k.index_name} ${pctText(k.index_pct)}。`,
      topIn ? `行业大单净流入前5：${topIn}` : "",
      topOut ? `行业大单净流出前5：${topOut}` : "",
      `相关性(${data.correlation.signal}/${data.correlation.horizon})：${data.correlation.benchmarks.map((b) => `${b.name} r=${b.pearson_r?.toFixed(3) ?? "—"}(n=${b.n})`).join("；")}`,
      data.meta.gaps.length ? `数据说明：${data.meta.gaps.join("；")}` : "",
    ]
      .filter(Boolean)
      .join("\n");
  }, [data, activeDay, market]);

  useAiPage({
    key: "money-flow",
    title: "资金流向",
    context: aiContext,
    suggestions: ["今天大单资金主要流入了哪些行业", "大单净流入和指数涨跌的历史相关性如何", "帮我用白话解释买盘覆盖率和前三集中度"],
  });

  // 卡片 1：近 20 日资金趋势柱图
  const trend20Option = useMemo(() => {
    if (!data || data.trend_20d.length === 0) return null;
    const rows = data.trend_20d;
    return {
      animation: false,
      grid: { left: 54, right: 16, top: 20, bottom: 26 },
      tooltip: {
        trigger: "axis",
        backgroundColor: palette.tooltipBg,
        borderColor: palette.axis,
        textStyle: { color: palette.tooltipText, fontSize: 11 },
        formatter: (raw: unknown) => {
          const arr = Array.isArray(raw) ? raw : [];
          const i = (arr[0] as { dataIndex?: number } | undefined)?.dataIndex ?? -1;
          const r = rows[i];
          if (!r) return "";
          return [
            `<b>${r.date}</b>`,
            `大单净额：${signedYi(r.large_net)}`,
            `全单净额：${signedYi(r.total_net)}`,
            `指数涨跌：${pctText(r.index_pct)}`,
            `<span style="opacity:.7">点击柱子可切换到该交易日</span>`,
          ].join("<br/>");
        },
      },
      xAxis: {
        type: "category",
        data: rows.map((r) => r.date.slice(5)),
        axisLabel: { color: palette.text, fontSize: 10 },
        axisLine: { lineStyle: { color: palette.axis } },
      },
      yAxis: {
        type: "value",
        axisLabel: { color: palette.text, fontSize: 10, formatter: (v: number) => `${v}亿` },
        splitLine: { lineStyle: { color: palette.grid } },
      },
      series: [
        {
          type: "bar",
          data: rows.map((r) => {
            const rawVal = trendMetric === "large_net" ? r.large_net : r.total_net;
            const v = rawVal != null ? Number((rawVal / 1e8).toFixed(2)) : null;
            const isSel = r.date === activeDay;
            return {
              value: v,
              itemStyle: {
                color: isSel ? palette.primary : (v ?? 0) >= 0 ? palette.rise : palette.fall,
                opacity: isSel ? 1 : 0.78,
              },
            };
          }),
        },
      ],
    };
  }, [data, trendMetric, activeDay, palette]);

  // 卡片 2：北向 / 南向互联互通近 20 / 60 日趋势图
  const connectOption = useMemo(() => {
    if (!data || data.connect_trend.dates.length === 0) return null;
    const ct = data.connect_trend;
    const sliceStart = Math.max(0, ct.dates.length - connectWindow);
    const dates = ct.dates.slice(sliceStart);
    const nTurn = ct.north_turnover.slice(sliceStart).map((v) => (v != null ? Number((v / 1e8).toFixed(2)) : null));
    const nNet = ct.north_net.slice(sliceStart).map((v) => (v != null ? Number((v / 1e8).toFixed(2)) : null));
    const sNet = ct.south_net.slice(sliceStart).map((v) => (v != null ? Number((v / 1e8).toFixed(2)) : null));
    const hasNorthNet = nNet.some((v) => v != null);

    return {
      animation: false,
      grid: { left: 56, right: 56, top: 28, bottom: 26 },
      legend: { top: 2, textStyle: { color: palette.text, fontSize: 10 } },
      tooltip: {
        trigger: "axis",
        backgroundColor: palette.tooltipBg,
        borderColor: palette.axis,
        textStyle: { color: palette.tooltipText, fontSize: 11 },
      },
      xAxis: {
        type: "category",
        data: dates.map((d) => d.slice(5)),
        axisLabel: { color: palette.text, fontSize: 10 },
        axisLine: { lineStyle: { color: palette.axis } },
      },
      yAxis: [
        {
          type: "value",
          name: "净买入(亿)",
          nameTextStyle: { color: palette.text, fontSize: 10 },
          axisLabel: { color: palette.text, fontSize: 10 },
          splitLine: { lineStyle: { color: palette.grid } },
        },
        {
          type: "value",
          name: "北向成交(亿)",
          nameTextStyle: { color: palette.text, fontSize: 10 },
          axisLabel: { color: palette.text, fontSize: 10 },
          splitLine: { show: false },
        },
      ],
      series: [
        {
          name: "南向净买入(亿港元)",
          type: "bar",
          yAxisIndex: 0,
          data: sNet.map((v) => ({ value: v, itemStyle: { color: (v ?? 0) >= 0 ? palette.rise : palette.fall, opacity: 0.72 } })),
        },
        ...(hasNorthNet
          ? [
              {
                name: "北向净买入(亿元)",
                type: "line",
                yAxisIndex: 0,
                showSymbol: false,
                data: nNet,
                lineStyle: { color: palette.primary, width: 1.8 },
                itemStyle: { color: palette.primary },
              },
            ]
          : []),
        {
          name: "北向成交额(亿元)",
          type: "line",
          yAxisIndex: 1,
          showSymbol: false,
          data: nTurn,
          lineStyle: { color: "#38bdf8", width: 1.6, type: "dashed" },
          itemStyle: { color: "#38bdf8" },
        },
      ],
    };
  }, [data, connectWindow, palette]);

  // 卡片 4：资金与指数相关性散点图
  const scatterOption = useMemo(() => {
    if (!data || data.correlation.points.length === 0) return null;
    const pts = data.correlation.points;
    const normalPts = pts.filter((p) => !p.is_selected).map((p) => [p.x_yi, p.y_pct, p.date]);
    const selectedPts = pts.filter((p) => p.is_selected).map((p) => [p.x_yi, p.y_pct, p.date]);
    return {
      animation: false,
      grid: { left: 54, right: 20, top: 20, bottom: 34 },
      tooltip: {
        trigger: "item",
        backgroundColor: palette.tooltipBg,
        borderColor: palette.axis,
        textStyle: { color: palette.tooltipText, fontSize: 11 },
        formatter: (raw: unknown) => {
          const v = (raw as { value?: [number, number, string] } | null)?.value;
          if (!v) return "";
          return `<b>${v[2]}</b><br/>资金信号：${v[0] > 0 ? "+" : ""}${v[0].toFixed(1)} 亿<br/>${data.correlation.scatter_benchmark.name}：${v[1] > 0 ? "+" : ""}${v[1].toFixed(2)}%`;
        },
      },
      xAxis: {
        type: "value",
        name: "资金信号(亿元)",
        nameLocation: "middle",
        nameGap: 22,
        nameTextStyle: { color: palette.text, fontSize: 10 },
        axisLabel: { color: palette.text, fontSize: 10 },
        splitLine: { lineStyle: { color: palette.grid } },
      },
      yAxis: {
        type: "value",
        name: `${data.correlation.scatter_benchmark.name} 涨跌(%)`,
        nameTextStyle: { color: palette.text, fontSize: 10 },
        axisLabel: { color: palette.text, fontSize: 10, formatter: "{value}%" },
        splitLine: { lineStyle: { color: palette.grid } },
      },
      series: [
        {
          name: "历史样本",
          type: "scatter",
          symbolSize: 6,
          data: normalPts,
          itemStyle: { color: palette.benchmark, opacity: 0.65 },
        },
        ...(selectedPts.length > 0
          ? [
              {
                name: "当前选中日",
                type: "scatter",
                symbolSize: 12,
                data: selectedPts,
                itemStyle: { color: palette.primary, borderColor: palette.strong, borderWidth: 1.5 },
              },
            ]
          : []),
      ],
    };
  }, [data, palette]);

  const pill = (active: boolean) =>
    cn(
      "rounded-md border px-2 py-1 text-[11px] transition-colors",
      active
        ? "border-primary/60 bg-primary/15 font-medium text-primary"
        : "border-border/60 text-muted-foreground hover:text-foreground",
    );

  return (
    <div className="space-y-5">
      <PageHeader
        title="资金流向"
        subtitle={`${activeDay ? `${activeDay} · ` : ""}全市场四档资金拆解、四市场两融、北向/南向互联互通、86个证监会行业排行与5日下钻、资金与指数相关性`}
      />

      {/* 顶栏控制区 */}
      <div className="flex flex-wrap items-center gap-2.5">
        <div className="inline-flex items-center rounded-lg border border-border/60 bg-background/80 p-0.5 text-xs">
          <button
            type="button"
            disabled={!nav?.prev_date || loading}
            onClick={() => nav?.prev_date && handleSelectDate(nav.prev_date)}
            className="rounded px-1.5 py-1 text-muted-foreground hover:bg-muted hover:text-foreground disabled:opacity-40"
            aria-label="上一交易日"
          >
            <ChevronLeft className="h-3.5 w-3.5" />
          </button>
          <TradingDatePicker label="选择资金流向交易日" value={selectedDate ?? activeDay ?? shanghaiDay()}
            min={nav?.min_date ?? undefined} onChange={handleSelectDate} />
          <button
            type="button"
            disabled={!nav?.next_date || loading}
            onClick={() => nav?.next_date && handleSelectDate(nav.next_date)}
            className="rounded px-1.5 py-1 text-muted-foreground hover:bg-muted hover:text-foreground disabled:opacity-40"
            aria-label="下一交易日"
          >
            <ChevronRight className="h-3.5 w-3.5" />
          </button>
          {selectedDate !== null && (
            <button
              type="button"
              onClick={() => handleSelectDate(null)}
              className="ml-0.5 rounded bg-primary/15 px-2 py-0.5 text-[11px] font-medium text-primary hover:bg-primary/25"
            >
              最新
            </button>
          )}
        </div>

        <SegmentedToggle<MarketFilter> label="市场口径" value={market} onChange={setMarket} options={MARKET_OPTIONS} />

        <button
          type="button"
          aria-pressed={showTips}
          onClick={() => setShowTips((v) => !v)}
          className={cn(
            "inline-flex items-center gap-1.5 rounded-lg border px-2.5 py-1 text-xs transition-colors",
            showTips
              ? "border-primary/50 bg-primary/10 text-primary"
              : "border-border/60 text-muted-foreground hover:text-foreground",
          )}
        >
          <HelpCircle className="h-3.5 w-3.5" /> 小白读法提示：{showTips ? "开" : "关"}
        </button>

        <button
          type="button"
          onClick={() => {
            void load();
            void sync.start("market_close", selectedDate && selectedDate !== shanghaiDay() ? selectedDate : undefined);
          }}
          disabled={loading || sync.busy}
          className="ml-auto inline-flex items-center gap-1.5 rounded-lg border border-border/60 px-2.5 py-1 text-xs text-muted-foreground hover:text-foreground disabled:opacity-50"
        >
          <RefreshCw className={cn("h-3.5 w-3.5", loading && "animate-spin")} /> 刷新
        </button>
      </div>

      {sync.info && <p role="status" className="text-xs text-muted-foreground">{sync.info}</p>}
      {data?.meta.resolved_date && <p className="text-xs text-muted-foreground">
        收盘交易日 {data.meta.resolved_date} · 四档资金最近归档 {data.latest_flow_date ?? "尚无记录"} · 融资最近披露 {data.kpis.margin_date ?? "尚无记录"}
        {data.latest_detail_date && data.latest_detail_date < data.meta.resolved_date &&
          <button type="button" className="ml-2 text-primary underline" onClick={() => handleSelectDate(data.latest_detail_date!)}>查看 {data.latest_detail_date} 行业明细</button>}
      </p>}
      {market === "ALL" && data?.meta.resolved_date === shanghaiDay() && !data.industries.length &&
        <CloseIndustryFlow key={data.meta.resolved_date} day={data.meta.resolved_date} />}

      {error && (
        <div role="alert" className="flex items-center gap-2 rounded-lg border border-destructive/40 bg-destructive/10 px-3 py-2 text-xs text-destructive">
          <AlertCircle className="h-4 w-4 shrink-0" /> 资金流向视图加载失败：{error}
        </div>
      )}

      {!data && !error && (
        <p role="status" className="py-10 text-center text-sm text-muted-foreground">正在加载资金流向数据…</p>
      )}

      {data && !data.meta.available && (
        <GlassCard>
          <p className="py-6 text-center text-sm text-muted-foreground">
            历史资金流数据库暂不可用{data.meta.gaps.length ? `：${data.meta.gaps.join("；")}` : "。"}
          </p>
        </GlassCard>
      )}

      {data && data.meta.available && (
        <>
          {/* 顶部客观摘要卡 */}
          <GlassCard className="border-primary/30 bg-primary/[0.03]">
            <div className="flex items-start gap-2">
              <Info className="mt-0.5 h-4 w-4 shrink-0 text-primary" />
              <div className="min-w-0 flex-1 space-y-1.5">
                <p className="text-sm font-semibold text-foreground">{data.plain_summary.headline}</p>
                {data.plain_summary.bullets.length > 0 && (
                  <ul className="list-disc space-y-0.5 pl-4 text-xs text-muted-foreground">
                    {data.plain_summary.bullets.map((b, i) => (
                      <li key={i}>{b}</li>
                    ))}
                  </ul>
                )}
                {data.plain_summary.source_note && <p className="text-xs text-muted-foreground">{data.plain_summary.source_note}</p>}
                <p className="text-[11px] text-muted-foreground/80">{data.plain_summary.caliber_note}</p>
              </div>
            </div>
          </GlassCard>

          {/* 卡片 1：收盘资金流向与四档拆解 */}
          <GlassCard className="space-y-4">
            <div className="flex items-center gap-1.5">
              <Coins className="h-4 w-4 text-primary" />
              <h2 className="text-sm font-semibold">收盘资金流向与四档拆解</h2>
              <span className="ml-auto text-[11px] text-muted-foreground">{activeDay}</span>
            </div>

            {/* 4 核心 KPI */}
            <div className="grid grid-cols-2 gap-2.5 sm:grid-cols-4">
              <div className="rounded-lg border border-border/60 bg-muted/20 p-3">
                <div className="flex items-center gap-1 text-[11px] text-muted-foreground">
                  <span>大单净流入</span>
                  <LegacyInfoTip
                    title="大单净流入"
                    text="超大单净流入 + 大单净流入（新浪四档资金口径），反映大额成交的净方向。"
                    visible={showTips}
                  />
                </div>
                <p className={cn("mt-0.5 font-mono text-lg font-bold tabular-nums", pctColor(data.kpis.large_net))}>
                  {signedYi(data.kpis.large_net)}
                </p>
                <p className="mt-0.5 text-[11px] text-muted-foreground">
                  占成交额 {data.kpis.large_ratio_pct != null ? `${data.kpis.large_ratio_pct.toFixed(2)}%` : "—"} ·{" "}
                  {data.kpis.large_net == null ? "当日资金尚未归档" : data.kpis.streak_days > 0
                    ? `连续净流入 ${data.kpis.streak_days} 日`
                    : data.kpis.streak_days < 0
                      ? `连续净流出 ${Math.abs(data.kpis.streak_days)} 日`
                      : "连续 0 日"}
                </p>
              </div>

              <div className="rounded-lg border border-border/60 bg-muted/20 p-3">
                <div className="flex items-center gap-1 text-[11px] text-muted-foreground">
                  <span>全单净流入</span>
                  <LegacyInfoTip
                    title="全单净流入"
                    text="超大单、大单、小单、散单四档净额之和，反映主买与主卖口径下的全市场净方向。"
                    visible={showTips}
                  />
                </div>
                <p className={cn("mt-0.5 font-mono text-lg font-bold tabular-nums", pctColor(data.kpis.total_net))}>
                  {signedYi(data.kpis.total_net)}
                </p>
                <p className="mt-0.5 text-[11px] text-muted-foreground">四档全口径汇总</p>
              </div>

              <div className="rounded-lg border border-border/60 bg-muted/20 p-3">
                <div className="flex items-center gap-1 text-[11px] text-muted-foreground">
                  <span>融资净买入</span>
                  <LegacyInfoTip
                    title="融资净买入"
                    text="当日融资买入额减去融资偿还额（交易所 T+1 披露），反映杠杆资金增减方向。"
                    visible={showTips}
                  />
                </div>
                <p className={cn("mt-0.5 font-mono text-lg font-bold tabular-nums", pctColor(data.kpis.margin_net))}>
                  {signedYi(data.kpis.margin_net)}
                </p>
                <p className="mt-0.5 text-[11px] text-muted-foreground">最新披露日 {data.kpis.margin_date ?? "—"}</p>
              </div>

              <div className="rounded-lg border border-border/60 bg-muted/20 p-3">
                <div className="flex items-center gap-1 text-[11px] text-muted-foreground">
                  <span>{data.kpis.index_name}</span>
                  <LegacyInfoTip
                    title="对应代表指数"
                    text="与当前市场口径对应的基准指数当日涨跌幅，用于对照资金流方向与价格表现。"
                    visible={showTips}
                  />
                </div>
                <p className={cn("mt-0.5 font-mono text-lg font-bold tabular-nums", pctColor(data.kpis.index_pct))}>
                  {pctText(data.kpis.index_pct)}
                </p>
                <p className="mt-0.5 text-[11px] text-muted-foreground">市场口径：{MARKET_OPTIONS.find((m) => m.key === market)?.label}</p>
              </div>
            </div>

            {/* 近 20 日资金趋势柱图 */}
            <div>
              <div className="mb-1.5 flex flex-wrap items-center justify-between gap-2">
                <span className="text-xs font-medium text-muted-foreground">近 20 个交易日资金趋势（点击柱子切换日期）</span>
                <div className="inline-flex gap-1">
                  <button type="button" onClick={() => setTrendMetric("large_net")} className={pill(trendMetric === "large_net")}>
                    大单净额
                  </button>
                  <button type="button" onClick={() => setTrendMetric("total_net")} className={pill(trendMetric === "total_net")}>
                    全单净额
                  </button>
                </div>
              </div>
              {trend20Option ? (
                <EChart
                  option={trend20Option}
                  height={210}
                  onClick={(raw) => {
                    const i = (raw as { dataIndex?: number } | null)?.dataIndex;
                    if (typeof i === "number" && data.trend_20d[i]) {
                      handleSelectDate(data.trend_20d[i]!.date);
                    }
                  }}
                />
              ) : (
                <p className="py-6 text-center text-xs text-muted-foreground">暂无近 20 日资金趋势。</p>
              )}
            </div>

            {/* 四档拆解表 + 四市场对照表 */}
            <div className="grid gap-4 lg:grid-cols-2">
              <div className="min-w-0">
                <div className="mb-1.5 flex items-center gap-1.5">
                  <h3 className="text-xs font-semibold">成交单四档拆解</h3>
                  <LegacyInfoTip
                    title="四档划分口径"
                    text="按单笔成交额大小分为超大单、大单、小单、散单四档；单边流入/流出未全覆盖时显示 —。"
                    visible={showTips}
                  />
                </div>
                <div className="overflow-x-auto">
                  <table className="w-full text-xs">
                    <thead>
                      <tr className="border-b border-border/50 text-left text-[11px] text-muted-foreground">
                        <th className="px-2 py-1.5 font-medium">档位</th>
                        <th className="px-2 py-1.5 text-right font-medium">净流入</th>
                        <th className="px-2 py-1.5 text-right font-medium">单边流入</th>
                        <th className="px-2 py-1.5 text-right font-medium">单边流出</th>
                        <th className="px-2 py-1.5 text-right font-medium">成交额</th>
                      </tr>
                    </thead>
                    <tbody>
                      {data.tiers.rows.map((r) => (
                        <tr key={r.tier} className="border-b border-border/30 last:border-0">
                          <td className="px-2 py-1.5 font-medium">{r.label}</td>
                          <td className={cn("px-2 py-1.5 text-right font-mono font-medium", pctColor(r.net))}>{signedYi(r.net)}</td>
                          <td className="px-2 py-1.5 text-right font-mono text-muted-foreground">{fmtYi(r.inflow)}</td>
                          <td className="px-2 py-1.5 text-right font-mono text-muted-foreground">{fmtYi(r.outflow)}</td>
                          <td className="px-2 py-1.5 text-right font-mono">{fmtYi(r.amount)}</td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </div>
                {data.tiers.gross_coverage_note && (
                  <p className="mt-1.5 text-[11px] text-muted-foreground">{data.tiers.gross_coverage_note}</p>
                )}
              </div>

              <div className="min-w-0">
                <div className="mb-1.5 flex items-center gap-1.5">
                  <h3 className="text-xs font-semibold">四市场资金与两融对照</h3>
                  <LegacyInfoTip
                    title="四市场与两融"
                    text="对比全市场、沪市、深市、北交所的大单/全单净额、代表指数涨跌以及交易所披露的融资买入与融资净买入。"
                    visible={showTips}
                  />
                </div>
                <div className="overflow-x-auto">
                  <table className="w-full text-xs">
                    <thead>
                      <tr className="border-b border-border/50 text-left text-[11px] text-muted-foreground">
                        <th className="px-2 py-1.5 font-medium">市场</th>
                        <th className="px-2 py-1.5 text-right font-medium">大单净额</th>
                        <th className="px-2 py-1.5 text-right font-medium">指数涨跌</th>
                        <th className="px-2 py-1.5 text-right font-medium">融资买入</th>
                        <th className="px-2 py-1.5 text-right font-medium">融资净买</th>
                        <th className="px-2 py-1.5 text-right font-medium">两融日</th>
                      </tr>
                    </thead>
                    <tbody>
                      {data.markets.map((m) => (
                        <tr key={m.market} className={cn("border-b border-border/30 last:border-0", m.market === market && "bg-primary/5")}>
                          <td className="whitespace-nowrap px-2 py-1.5 font-medium">{m.label}</td>
                          <td className={cn("whitespace-nowrap px-2 py-1.5 text-right font-mono", pctColor(m.large_net))}>{signedYi(m.large_net)}</td>
                          <td className={cn("whitespace-nowrap px-2 py-1.5 text-right font-mono", pctColor(m.index_pct))}>{pctText(m.index_pct)}</td>
                          <td className="whitespace-nowrap px-2 py-1.5 text-right font-mono text-muted-foreground">{fmtYi(m.margin_buy)}</td>
                          <td className={cn("whitespace-nowrap px-2 py-1.5 text-right font-mono", pctColor(m.margin_net))}>{signedYi(m.margin_net)}</td>
                          <td className="whitespace-nowrap px-2 py-1.5 text-right font-mono text-[10px] text-muted-foreground">{m.margin_date?.slice(5) ?? "—"}</td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </div>
              </div>
            </div>
          </GlassCard>

          {/* 卡片 3：上市板块 (5) / 证监会行业 (86) + 5日下钻 */}
          <MoneyFlowSectorCard
            boards={data.boards}
            industries={data.industries}
            selectedIndustry={selectedIndustry}
            drilldown={data.drilldown}
            drillLoading={loading && selectedIndustry !== null}
            showTips={showTips}
            onSelectIndustry={setSelectedIndustry}
          />

          {/* 卡片 2：北向 & 南向互联互通趋势 */}
          <GlassCard className="space-y-3">
            <div className="flex flex-wrap items-center justify-between gap-2">
              <div className="flex items-center gap-1.5">
                <Link2 className="h-4 w-4 text-primary" />
                <h2 className="text-sm font-semibold">北向 & 南向互联互通趋势</h2>
                <LegacyInfoTip
                  title="北向 / 南向资金"
                  text="北向指外资经沪深股通买卖A股（2024-08-19起仅披露成交额）；南向指内地资金经港股通买卖港股（单位港元，完整披露净买入）。"
                  visible={showTips}
                />
              </div>
              <div className="inline-flex gap-1">
                <button type="button" onClick={() => setConnectWindow(20)} className={pill(connectWindow === 20)}>
                  近 20 日
                </button>
                <button type="button" onClick={() => setConnectWindow(60)} className={pill(connectWindow === 60)}>
                  近 60 日
                </button>
              </div>
            </div>

            {connectOption ? (
              <EChart option={connectOption} height={220} />
            ) : (
              <p className="py-4 text-center text-xs text-muted-foreground">暂无互联互通历史序列。</p>
            )}

            {data.connect_trend.latest_rows.length > 0 && (
              <div className="overflow-x-auto">
                <table className="w-full text-xs">
                  <thead>
                    <tr className="border-b border-border/50 text-left text-[11px] text-muted-foreground">
                      <th className="px-2 py-1.5 font-medium">通道</th>
                      <th className="px-2 py-1.5 text-right font-medium">成交额</th>
                      <th className="px-2 py-1.5 text-right font-medium">买入</th>
                      <th className="px-2 py-1.5 text-right font-medium">卖出</th>
                      <th className="px-2 py-1.5 text-right font-medium">净买入</th>
                    </tr>
                  </thead>
                  <tbody>
                    {data.connect_trend.latest_rows.map((r) => {
                      const unit = r.currency === "HKD" ? " 亿港元" : " 亿元";
                      const fmtC = (v: number | null) => (v == null ? "—" : `${(v / 1e8).toFixed(2)}${unit}`);
                      const fmtS = (v: number | null) => (v == null ? "—" : `${v > 0 ? "+" : ""}${(v / 1e8).toFixed(2)}${unit}`);
                      const undisc = r.buy_sell_status === "not_disclosed";
                      return (
                        <tr key={r.channel} className="border-b border-border/30 last:border-0">
                          <td className="px-2 py-1.5 font-medium">{r.label}</td>
                          <td className="px-2 py-1.5 text-right font-mono">{fmtC(r.turnover)}</td>
                          <td className="px-2 py-1.5 text-right font-mono text-muted-foreground">{undisc ? "未披露" : fmtC(r.buy)}</td>
                          <td className="px-2 py-1.5 text-right font-mono text-muted-foreground">{undisc ? "未披露" : fmtC(r.sell)}</td>
                          <td className={cn("px-2 py-1.5 text-right font-mono font-medium", undisc ? "text-muted-foreground" : pctColor(r.net))}>
                            {undisc ? "未披露" : fmtS(r.net)}
                          </td>
                        </tr>
                      );
                    })}
                  </tbody>
                </table>
              </div>
            )}
            {data.connect_trend.live_supplement_note && (
              <p className="text-[11px] text-muted-foreground">{data.connect_trend.live_supplement_note}</p>
            )}
          </GlassCard>

          {/* 卡片 4：资金与指数涨跌相关性验证 */}
          <GlassCard className="space-y-3">
            <div className="flex flex-wrap items-center justify-between gap-2">
              <div className="flex items-center gap-1.5">
                <ScatterChart className="h-4 w-4 text-primary" />
                <h2 className="text-sm font-semibold">资金与指数涨跌相关性验证</h2>
                <LegacyInfoTip
                  title="Pearson 相关系数 r"
                  text="衡量资金信号与对应基准指数涨跌幅的线性相关程度（-1 到 +1，越接近 0 相关性越弱）。对比「当日」与「次日」可观察同步性与领先性，仅为历史统计事实，不构成预测。"
                  visible={showTips}
                />
              </div>
              <div className="flex flex-wrap items-center gap-2">
                <div className="inline-flex gap-1">
                  {(
                    [
                      ["net", "全单净流入"],
                      ["gross_in", "单边流入"],
                      ["margin_buy", "融资买入"],
                    ] as const
                  ).map(([k, lab]) => (
                    <button key={k} type="button" onClick={() => setSignal(k)} className={pill(signal === k)}>
                      {lab}
                    </button>
                  ))}
                </div>
                <div className="inline-flex gap-1">
                  {(
                    [
                      ["same_day", "当日涨跌"],
                      ["next_day", "次日涨跌"],
                    ] as const
                  ).map(([k, lab]) => (
                    <button key={k} type="button" onClick={() => setHorizon(k)} className={pill(horizon === k)}>
                      {lab}
                    </button>
                  ))}
                </div>
              </div>
            </div>

            <div className="grid grid-cols-2 gap-2 sm:grid-cols-3 lg:grid-cols-5">
              {data.correlation.benchmarks.map((b) => (
                <div key={b.code} className="rounded-lg border border-border/60 bg-muted/20 p-2.5">
                  <p className="text-[11px] text-muted-foreground">{b.name} ({b.code})</p>
                  <p className={cn("mt-0.5 font-mono text-base font-bold tabular-nums", pctColor(b.pearson_r))}>
                    r = {b.pearson_r != null ? b.pearson_r.toFixed(3) : "—"}
                  </p>
                  <p className="text-[10px] text-muted-foreground">样本数 n = {b.n}</p>
                </div>
              ))}
            </div>

            {scatterOption ? (
              <EChart option={scatterOption} height={260} />
            ) : (
              <p className="py-6 text-center text-xs text-muted-foreground">当前组合暂无足够样本绘制散点图。</p>
            )}
          </GlassCard>

          {otherGaps.length > 0 && (
            <p className="flex items-center gap-1.5 text-[11px] text-warning">
              <Activity className="h-3.5 w-3.5 shrink-0" /> 数据缺口说明：{otherGaps.join("；")}
            </p>
          )}
        </>
      )}

      <Disclaimer />
    </div>
  );
}
