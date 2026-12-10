import '../local_ops.ts';
import { registerView } from "../../views.ts";
import { marketSyncAct, marketSyncView } from "./sync.ts";
import { dailyReview } from "./review.ts";
import { marketTrends } from "./trends.ts";
import { moneyFlow } from "./money_flow.ts";
import { macroCalendar } from "./calendar.ts";
import { agentSnapshot } from "./agent_snapshot.ts";

registerView({id:"market_sync",label:"历史库同步",run:marketSyncView,act:async(ctx,body)=>marketSyncAct(ctx,body)});
registerView({id:"daily_review_legacy",label:"每日复盘",run:dailyReview});
registerView({id:"market_trends",label:"市场走势",run:marketTrends});
registerView({id:"money_flow",label:"市场资金流",run:moneyFlow});
registerView({id:"macro_calendar",label:"大事日历",run:async(ctx,q)=>macroCalendar(ctx,q)});
registerView({id:"agent_snapshot",label:"本机 Agent 只读快照",localOnly:true,run:agentSnapshot});
