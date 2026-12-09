import { ledgerList, reportsList, type ServiceContext } from "../../service.ts";
import { notifyOverview } from "../../notify.ts";
import { holdingsView } from "../holdings_view.ts";
import { journalView } from "../journal/view.ts";
import { choice } from "./db.ts";
import { marketSyncStatus } from "./sync.ts";
import { dailyReview } from "./review.ts";
import { marketTrends } from "./trends.ts";
import { moneyFlow } from "./money_flow.ts";
import { macroCalendar } from "./calendar.ts";

async function portfolio(ctx:ServiceContext,signal:AbortSignal) {
  const gaps:string[]=[];
  const local=async<T>(label:string,load:()=>T|Promise<T>,fallback:T)=>{
    try { return await load(); } catch { gaps.push(`${label}不可读取`); return fallback; }
  };
  const [watchlist,notes,holdings,journal,reports,inbox]=await Promise.all([
    local("自选",()=>ledgerList(ctx,"watch").watch ?? [],[]),
    local("笔记",()=>ledgerList(ctx,"note").note ?? [],[]),
    local("持仓",()=>holdingsView(ctx,{},signal),null),
    local("交易日志",()=>journalView(ctx,{},signal),null),
    local("研报索引",()=>reportsList(ctx),[]),
    local("收件箱",()=>notifyOverview(ctx).inbox,null),
  ]);
  if(journal && !journal.available) gaps.push("交易日志未生成：请检查本机交易日志设置");
  return {watchlist,holdings,journal,notes,reports,inbox,gaps:gaps.sort()};
}

/** Local external clients only; deliberately not exposed as a tool or a write action. */
export async function agentSnapshot(ctx: ServiceContext,q: Record<string,string>,signal:AbortSignal) {
  signal.throwIfAborted();
  const scope=choice(q.scope,["all","daily_review","trends","money_flow","calendar","portfolio","sync"] as const,"all");
  const doScope=(s:string)=>scope === "all" || scope === s;
  const [sync,daily_review,trends,money_flow,calendar,positions]=await Promise.all([
    doScope("sync") ? marketSyncStatus(ctx) : undefined,
    doScope("daily_review") ? dailyReview(ctx,q,signal) : undefined,
    doScope("trends") ? marketTrends(ctx,{...q,to:q.date ?? q.to ?? ""},signal) : undefined,
    doScope("money_flow") ? moneyFlow(ctx,q,signal) : undefined,
    doScope("calendar") ? macroCalendar(ctx,{...q,pit_day:q.date ?? q.pit_day ?? ""}) : undefined,
    doScope("portfolio") ? portfolio(ctx,signal) : undefined,
  ]);
  return {schema_version:1 as const,generated_at:new Date().toISOString(),read_only:true as const,scope,
    ...(sync ? {sync}:{}),...(daily_review ? {daily_review}:{}),...(trends ? {trends}:{}),...(money_flow ? {money_flow}:{}),...(calendar ? {calendar}:{}),...(positions ? {portfolio:positions}:{})};
}
