import type * as echarts from "echarts/core";
import { format } from "echarts/core";
import type { ChartPalette } from "@/lib/backtestView";
import type { MarketTrendsResponse, TrendBar, TrendEventMarker } from "./legacyTypes";

export type TrendChartType = "kline" | "line";
export type McapMode = "total" | "base100" | "corr60";

function eventDetails(days: TrendEventMarker[]) {
  return days.map(day => `<div style="margin-top:4px"><b>${format.encodeHTML(day.reaction_date)} · ${day.count} 条事件</b></div>`
    + day.titles.map(title => `<div>· ${format.encodeHTML(title)}</div>`).join("")).join("");
}

export interface BuildTrendOptionInput {
  data: MarketTrendsResponse;
  palette: ChartPalette;
  chartType: TrendChartType;
  selectedDate: string | null;
  showConnect: boolean;
  showFlow: boolean;
  showMcap: boolean;
  mcapMode: McapMode;
  showEvents: boolean;
}

const fmtNum = (v: number | null | undefined, digits = 2): string =>
  v == null || !Number.isFinite(v) ? "—" : v.toLocaleString("zh-CN", { maximumFractionDigits: digits, minimumFractionDigits: digits });

const fmtPct = (v: number | null | undefined, digits = 2): string =>
  v == null || !Number.isFinite(v) ? "—" : `${v > 0 ? "+" : ""}${v.toFixed(digits)}%`;

const fmtYi = (yuan: number | null | undefined, digits = 1): string => {
  if (yuan == null || !Number.isFinite(yuan)) return "—";
  const yi = yuan / 1e8;
  if (Math.abs(yi) >= 10000) return `${(yi / 10000).toFixed(2)} 万亿`;
  return `${yi.toFixed(digits)} 亿`;
};

const fmtSignedYi = (yuan: number | null | undefined, digits = 1): string => {
  if (yuan == null || !Number.isFinite(yuan)) return "—";
  return `${yuan > 0 ? "+" : ""}${fmtYi(yuan, digits)}`;
};

function alignOverlay(barDates: string[], srcDates: string[], srcValues: (number | null)[]): (number | null)[] {
  const map = new Map<string, number | null>();
  for (let i = 0; i < srcDates.length; i++) {
    map.set(srcDates[i]!, srcValues[i] ?? null);
  }
  return barDates.map((d) => (map.has(d) ? map.get(d)! : null));
}

function findSelectedIndex(bars: TrendBar[], selectedDate: string | null): number {
  if (!selectedDate || bars.length === 0) return -1;
  const exact = bars.findIndex((b) => b.date === selectedDate);
  if (exact >= 0) return exact;
  return bars.findIndex((b) => b.start_date <= selectedDate && selectedDate <= b.end_date);
}

/**
 * 构建大盘多维走势图 ECharts 6 配置：
 * 默认三联（主图 K线/收盘 + 副图1 成交额 + 副图2 上涨占比），按需堆叠互联互通 / 大单资金 / 市值副图。
 */
export function buildMarketTrendOption(input: BuildTrendOptionInput): { option: echarts.EChartsCoreOption; height: number } {
  const { data, palette, chartType, selectedDate, showConnect, showFlow, showMcap, mcapMode, showEvents } = input;
  const bars = data.bars;
  const dates = bars.map((b) => b.date);
  const selIdx = findSelectedIndex(bars, selectedDate);

  const hasConnect = showConnect && !!data.overlays.connect && data.overlays.connect.dates.length > 0;
  const hasFlow = showFlow && !!data.overlays.flow && data.overlays.flow.dates.length > 0;
  const hasMcap = showMcap && !!data.overlays.mcap && data.overlays.mcap.dates.length > 0;

  type PaneKind = "main" | "turnover" | "breadth" | "connect" | "flow" | "mcap";
  const panes: { kind: PaneKind; height: number; title: string }[] = [
    { kind: "main", height: 225, title: `${data.index.name} (${data.index.code})` },
    { kind: "turnover", height: 96, title: "成交额(亿元)" },
    { kind: "breadth", height: 92, title: "上涨占比(%)" },
  ];
  if (hasConnect) panes.push({ kind: "connect", height: 96, title: "互联互通(北向/南向)" });
  if (hasFlow) panes.push({ kind: "flow", height: 96, title: "全市场资金净流入(亿元)" });
  if (hasMcap) {
    const label = mcapMode === "total" ? "总市值(万亿元)" : mcapMode === "base100" ? "指数与市值(起点=100)" : "60日滚动相关系数";
    panes.push({ kind: "mcap", height: 96, title: label });
  }

  const topPad = 24;
  const gap = 22;
  const sliderArea = 46;
  const grids: Record<string, unknown>[] = [];
  const xAxes: Record<string, unknown>[] = [];
  const yAxes: Record<string, unknown>[] = [];
  const series: Record<string, unknown>[] = [];
  const graphicTitles: Record<string, unknown>[] = [];

  let cursor = topPad;
  const lastPaneIdx = panes.length - 1;

  const eventMap = new Map<string, TrendEventMarker[]>();
  if (showEvents && data.overlays.events) {
    for (const ev of data.overlays.events) {
      const group = eventMap.get(ev.date) ?? [];
      group.push(ev);
      eventMap.set(ev.date, group);
    }
  }

  const selMarkLine = selIdx >= 0
    ? {
        xAxis: selIdx,
        lineStyle: { color: palette.primary, type: "dashed", width: 1.2 },
        label: { show: false },
      }
    : null;

  panes.forEach((pane, idx) => {
    grids.push({
      left: 58,
      right: 16,
      top: cursor,
      height: pane.height,
    });
    xAxes.push({
      type: "category",
      gridIndex: idx,
      data: dates,
      boundaryGap: true,
      axisLine: { lineStyle: { color: palette.axis } },
      axisTick: { show: idx === lastPaneIdx },
      axisLabel: {
        show: idx === lastPaneIdx,
        color: palette.text,
        fontSize: 10,
      },
      splitLine: { show: false },
    });

    graphicTitles.push({
      type: "text",
      left: 64,
      top: cursor - 15,
      silent: true,
      style: {
        text: pane.title,
        fill: palette.text,
        fontSize: 11,
        fontWeight: 600,
      },
    });

    if (pane.kind === "main") {
      yAxes.push({
        type: "value",
        gridIndex: idx,
        scale: true,
        axisLabel: { color: palette.text, fontSize: 10 },
        splitLine: { lineStyle: { color: palette.grid } },
      });

      const eventPoints = showEvents
        ? bars
            .map((b, i) => {
              const ev = eventMap.get(b.date);
              const point = b.high ?? b.close;
              if (!ev || point == null) return null;
              return {
                name: "查看该周期事件",
                eventBar: b.date,
                coord: [i, point],
                value: ev.reduce((count, day) => count + day.count, 0),
                tooltip: { formatter: () => eventDetails(ev) },
                symbol: "diamond",
                symbolSize: 9,
                itemStyle: { color: palette.primary },
                label: { show: false },
              };
            })
            .filter(Boolean)
        : [];

      const mainMarkLine = selMarkLine
        ? { symbol: "none", silent: true, data: [{ ...selMarkLine, label: { show: true, formatter: selectedDate ?? "", color: palette.primary, fontSize: 10, position: "insideEndTop" } }] }
        : undefined;

      if (chartType === "kline") {
        series.push({
          name: data.index.name,
          type: "candlestick",
          xAxisIndex: idx,
          yAxisIndex: idx,
          data: bars.map((b) => [b.open, b.close, b.low, b.high]),
          itemStyle: {
            color: palette.rise,
            color0: palette.fall,
            borderColor: palette.rise,
            borderColor0: palette.fall,
          },
          markLine: mainMarkLine,
          markPoint: eventPoints.length > 0 ? { data: eventPoints } : undefined,
        });
      } else {
        series.push({
          name: data.index.name,
          type: "line",
          xAxisIndex: idx,
          yAxisIndex: idx,
          showSymbol: false,
          data: bars.map((b) => b.close),
          lineStyle: { color: palette.strong, width: 1.8 },
          itemStyle: { color: palette.strong },
          markLine: mainMarkLine,
          markPoint: eventPoints.length > 0 ? { data: eventPoints } : undefined,
        });
      }

      const maDefs: [string, keyof TrendBar, string][] = [
        ["MA5", "ma5", "#f59e0b"],
        ["MA10", "ma10", "#38bdf8"],
        ["MA20", "ma20", "#a855f7"],
        ["MA60", "ma60", "#94a3b8"],
      ];
      for (const [label, key, color] of maDefs) {
        series.push({
          name: label,
          type: "line",
          xAxisIndex: idx,
          yAxisIndex: idx,
          showSymbol: false,
          connectNulls: false,
          data: bars.map((b) => b[key]),
          lineStyle: { color, width: 1 },
          itemStyle: { color },
        });
      }
    } else if (pane.kind === "turnover") {
      yAxes.push({
        type: "value",
        gridIndex: idx,
        axisLabel: { color: palette.text, fontSize: 10, formatter: (v: number) => `${Math.round(v)}` },
        splitLine: { lineStyle: { color: palette.grid } },
      });
      series.push({
        name: "成交额(亿)",
        type: "bar",
        xAxisIndex: idx,
        yAxisIndex: idx,
        data: bars.map((b, i) => ({
          value: b.turnover != null ? Number((b.turnover / 1e8).toFixed(2)) : null,
          itemStyle: {
            color: i === selIdx
              ? palette.primary
              : (b.change_pct ?? 0) >= 0 ? palette.rise : palette.fall,
            opacity: i === selIdx ? 1 : 0.65,
          },
        })),
        markLine: selMarkLine ? { symbol: "none", silent: true, data: [selMarkLine] } : undefined,
      });
      series.push({
        name: "20日均额",
        type: "line",
        xAxisIndex: idx,
        yAxisIndex: idx,
        showSymbol: false,
        data: bars.map((b) => (b.turnover_ma20 != null ? Number((b.turnover_ma20 / 1e8).toFixed(2)) : null)),
        lineStyle: { color: palette.strong, width: 1.2, type: "dashed" },
        itemStyle: { color: palette.strong },
      });
    } else if (pane.kind === "breadth") {
      yAxes.push({
        type: "value",
        gridIndex: idx,
        min: 0,
        max: 100,
        interval: 50,
        axisLabel: { color: palette.text, fontSize: 10, formatter: "{value}%" },
        splitLine: { lineStyle: { color: palette.grid } },
      });
      series.push({
        name: "上涨占比",
        type: "line",
        xAxisIndex: idx,
        yAxisIndex: idx,
        showSymbol: false,
        data: bars.map((b) => (b.up_ratio_pct != null ? Number(b.up_ratio_pct.toFixed(1)) : null)),
        lineStyle: { color: palette.rise, width: 1.3 },
        itemStyle: { color: palette.rise },
        markLine: {
          symbol: "none",
          silent: true,
          data: [
            { yAxis: 50, lineStyle: { color: palette.benchmark, type: "dashed", width: 1 }, label: { show: false } },
            ...(selMarkLine ? [selMarkLine] : []),
          ],
        },
      });
      series.push({
        name: "上涨占比5日均",
        type: "line",
        xAxisIndex: idx,
        yAxisIndex: idx,
        showSymbol: false,
        data: bars.map((b) => (b.up_ratio_ma5 != null ? Number(b.up_ratio_ma5.toFixed(1)) : null)),
        lineStyle: { color: "#38bdf8", width: 1.2 },
        itemStyle: { color: "#38bdf8" },
      });
    } else if (pane.kind === "connect" && data.overlays.connect) {
      const ov = data.overlays.connect;
      const nNet = alignOverlay(dates, ov.dates, ov.north_net).map((v) => (v != null ? Number((v / 1e8).toFixed(2)) : null));
      const sNet = alignOverlay(dates, ov.dates, ov.south_net).map((v) => (v != null ? Number((v / 1e8).toFixed(2)) : null));
      const nTurn = alignOverlay(dates, ov.dates, ov.north_turnover).map((v) => (v != null ? Number((v / 1e8).toFixed(2)) : null));
      const hasNorthNet = nNet.some((v) => v != null);
      yAxes.push({
        type: "value",
        gridIndex: idx,
        axisLabel: { color: palette.text, fontSize: 10, formatter: (v: number) => `${Math.round(v)}亿` },
        splitLine: { lineStyle: { color: palette.grid } },
      });
      if (hasNorthNet) {
        series.push({
          name: "北向净买入(亿元)",
          type: "bar",
          xAxisIndex: idx,
          yAxisIndex: idx,
          data: nNet.map((v) => ({ value: v, itemStyle: { color: (v ?? 0) >= 0 ? palette.rise : palette.fall, opacity: 0.75 } })),
          markLine: selMarkLine ? { symbol: "none", silent: true, data: [selMarkLine] } : undefined,
        });
      } else {
        series.push({
          name: "北向成交额(亿元)",
          type: "line",
          xAxisIndex: idx,
          yAxisIndex: idx,
          showSymbol: false,
          data: nTurn,
          lineStyle: { color: "#f59e0b", width: 1.4 },
          itemStyle: { color: "#f59e0b" },
          markLine: selMarkLine ? { symbol: "none", silent: true, data: [selMarkLine] } : undefined,
        });
      }
      series.push({
        name: "南向净买入(亿港元)",
        type: "line",
        xAxisIndex: idx,
        yAxisIndex: idx,
        showSymbol: false,
        data: sNet,
        lineStyle: { color: "#38bdf8", width: 1.4 },
        itemStyle: { color: "#38bdf8" },
      });
    } else if (pane.kind === "flow" && data.overlays.flow) {
      const ov = data.overlays.flow;
      const large = alignOverlay(dates, ov.dates, ov.large_net).map((v) => (v != null ? Number((v / 1e8).toFixed(2)) : null));
      const total = alignOverlay(dates, ov.dates, ov.total_net).map((v) => (v != null ? Number((v / 1e8).toFixed(2)) : null));
      yAxes.push({
        type: "value",
        gridIndex: idx,
        axisLabel: { color: palette.text, fontSize: 10, formatter: (v: number) => `${Math.round(v)}亿` },
        splitLine: { lineStyle: { color: palette.grid } },
      });
      series.push({
        name: "大单净流入(亿)",
        type: "bar",
        xAxisIndex: idx,
        yAxisIndex: idx,
        data: large.map((v) => ({ value: v, itemStyle: { color: (v ?? 0) >= 0 ? palette.rise : palette.fall, opacity: 0.8 } })),
        markLine: {
          symbol: "none",
          silent: true,
          data: [
            { yAxis: 0, lineStyle: { color: palette.axis, width: 1 }, label: { show: false } },
            ...(selMarkLine ? [selMarkLine] : []),
          ],
        },
      });
      series.push({
        name: "全单净流入(亿)",
        type: "line",
        xAxisIndex: idx,
        yAxisIndex: idx,
        showSymbol: false,
        data: total,
        lineStyle: { color: palette.primary, width: 1.3 },
        itemStyle: { color: palette.primary },
      });
    } else if (pane.kind === "mcap" && data.overlays.mcap) {
      const ov = data.overlays.mcap;
      if (mcapMode === "total") {
        const cap = alignOverlay(dates, ov.dates, ov.total_cap).map((v) => (v != null ? Number((v / 1e12).toFixed(2)) : null));
        yAxes.push({
          type: "value",
          gridIndex: idx,
          scale: true,
          axisLabel: { color: palette.text, fontSize: 10, formatter: (v: number) => `${v}万亿` },
          splitLine: { lineStyle: { color: palette.grid } },
        });
        series.push({
          name: "总市值(万亿)",
          type: "line",
          xAxisIndex: idx,
          yAxisIndex: idx,
          showSymbol: false,
          data: cap,
          lineStyle: { color: "#a855f7", width: 1.5 },
          itemStyle: { color: "#a855f7" },
          markLine: selMarkLine ? { symbol: "none", silent: true, data: [selMarkLine] } : undefined,
        });
      } else if (mcapMode === "base100") {
        const idx100 = alignOverlay(dates, ov.dates, ov.index_base100);
        const cap100 = alignOverlay(dates, ov.dates, ov.mcap_base100);
        yAxes.push({
          type: "value",
          gridIndex: idx,
          scale: true,
          axisLabel: { color: palette.text, fontSize: 10 },
          splitLine: { lineStyle: { color: palette.grid } },
        });
        series.push({
          name: "指数(起点=100)",
          type: "line",
          xAxisIndex: idx,
          yAxisIndex: idx,
          showSymbol: false,
          data: idx100,
          lineStyle: { color: palette.primary, width: 1.4 },
          itemStyle: { color: palette.primary },
          markLine: selMarkLine ? { symbol: "none", silent: true, data: [selMarkLine] } : undefined,
        });
        series.push({
          name: "总市值(起点=100)",
          type: "line",
          xAxisIndex: idx,
          yAxisIndex: idx,
          showSymbol: false,
          data: cap100,
          lineStyle: { color: "#a855f7", width: 1.4 },
          itemStyle: { color: "#a855f7" },
        });
      } else {
        const corr = alignOverlay(dates, ov.dates, ov.corr_60d);
        yAxes.push({
          type: "value",
          gridIndex: idx,
          min: -1,
          max: 1,
          interval: 0.5,
          axisLabel: { color: palette.text, fontSize: 10 },
          splitLine: { lineStyle: { color: palette.grid } },
        });
        series.push({
          name: "60日滚动相关",
          type: "line",
          xAxisIndex: idx,
          yAxisIndex: idx,
          showSymbol: false,
          data: corr,
          lineStyle: { color: "#38bdf8", width: 1.4 },
          itemStyle: { color: "#38bdf8" },
          markLine: {
            symbol: "none",
            silent: true,
            data: [
              { yAxis: 0, lineStyle: { color: palette.benchmark, type: "dashed", width: 1 }, label: { show: false } },
              ...(selMarkLine ? [selMarkLine] : []),
            ],
          },
        });
      }
    }

    cursor += pane.height + gap;
  });

  const totalHeight = cursor + sliderArea - gap + 12;
  const allXIndices = panes.map((_, i) => i);

  // Align overlay maps for tooltip
  const connectMap = new Map<string, { nt: number | null; nn: number | null; sn: number | null }>();
  if (hasConnect && data.overlays.connect) {
    const ov = data.overlays.connect;
    for (let i = 0; i < ov.dates.length; i++) {
      connectMap.set(ov.dates[i]!, {
        nt: ov.north_turnover[i] ?? null,
        nn: ov.north_net[i] ?? null,
        sn: ov.south_net[i] ?? null,
      });
    }
  }
  const flowMap = new Map<string, { large: number | null; total: number | null }>();
  if (hasFlow && data.overlays.flow) {
    const ov = data.overlays.flow;
    for (let i = 0; i < ov.dates.length; i++) {
      flowMap.set(ov.dates[i]!, { large: ov.large_net[i] ?? null, total: ov.total_net[i] ?? null });
    }
  }

  const option: echarts.EChartsCoreOption = {
    animation: false,
    grid: grids,
    xAxis: xAxes,
    yAxis: yAxes,
    series,
    graphic: graphicTitles,
    axisPointer: {
      link: [{ xAxisIndex: "all" }],
      label: { backgroundColor: palette.tooltipBg, color: palette.tooltipText },
    },
    tooltip: {
      trigger: "axis",
      confine: true,
      enterable: true,
      extraCssText: "max-width:min(440px,80vw);max-height:50vh;overflow:auto;white-space:normal;overflow-wrap:anywhere",
      axisPointer: { type: "cross" },
      backgroundColor: palette.tooltipBg,
      borderColor: palette.axis,
      textStyle: { color: palette.tooltipText, fontSize: 11 },
      formatter: (raw: unknown) => {
        const arr = Array.isArray(raw) ? raw : [];
        const first = arr[0] as { dataIndex?: number } | undefined;
        const i = first?.dataIndex ?? -1;
        const bar = bars[i];
        if (!bar) return "";
        const rangeLabel = data.resolved_interval === "day" ? bar.date : `${bar.start_date} ~ ${bar.end_date}`;
        const lines = [
          `<div style="font-weight:600;margin-bottom:3px">${rangeLabel} · ${data.index.name}</div>`,
          `<div>开 ${fmtNum(bar.open)} · 高 ${fmtNum(bar.high)} · 低 ${fmtNum(bar.low)} · 收 <b>${fmtNum(bar.close)}</b> (${fmtPct(bar.change_pct)})</div>`,
          `<div>成交额 ${fmtYi(bar.turnover)} · 20日均 ${fmtYi(bar.turnover_ma20)}</div>`,
          `<div>上涨占比 ${bar.up_ratio_pct != null ? `${bar.up_ratio_pct.toFixed(1)}%` : "—"} · 5日均 ${bar.up_ratio_ma5 != null ? `${bar.up_ratio_ma5.toFixed(1)}%` : "—"}</div>`,
        ];
        if (hasConnect) {
          const c = connectMap.get(bar.date);
          if (c) lines.push(`<div>北向成交 ${fmtYi(c.nt)} · 北向净 ${fmtSignedYi(c.nn)} · 南向净 ${fmtSignedYi(c.sn)}</div>`);
        }
        if (hasFlow) {
          const f = flowMap.get(bar.date);
          if (f) lines.push(`<div>大单净 ${fmtSignedYi(f.large)} · 全单净 ${fmtSignedYi(f.total)}</div>`);
        }
        const ev = eventMap.get(bar.date);
        if (ev) lines.push(eventDetails(ev));
        if (data.resolved_interval !== "day") {
          lines.push(`<div style="opacity:.7;margin-top:2px">点击该柱可下钻至区间日线</div>`);
        } else {
          lines.push(`<div style="opacity:.7;margin-top:2px">点击该柱可切换复盘日期</div>`);
        }
        return lines.join("");
      },
    },
    dataZoom: [
      {
        type: "inside",
        xAxisIndex: allXIndices,
        zoomOnMouseWheel: "ctrl",
        moveOnMouseMove: true,
        moveOnMouseWheel: false,
      },
      {
        type: "slider",
        xAxisIndex: allXIndices,
        bottom: 8,
        height: 24,
        borderColor: palette.axis,
        textStyle: { color: palette.text, fontSize: 10 },
      },
    ],
  };

  return { option, height: totalHeight };
}
