import { z } from 'zod';
import { fetchEndpoint, type ServiceContext } from './service.ts';

/** Shared external public-data contract, independent of owner views and assistant tools. */
export const catalogInput = z.object({
  layer: z.string().optional(), market: z.string().optional(), q: z.string().optional(),
  enabled_only: z.boolean().optional(),
});
export const fetchInput = z.object({
  endpoint: z.string(), symbol: z.string().optional(), args: z.record(z.string(), z.unknown()).optional(),
  session: z.string().optional(),
  consistency: z.enum(['fresh','prefer_cache','cache_only']).optional().describe('fresh=必须真取(默认);prefer_cache=有快照就用;cache_only=只读快照,绝不联网'),
});
export function publicFetch(ctx:ServiceContext, {consistency,...request}:z.infer<typeof fetchInput>, signal?:AbortSignal){
  return fetchEndpoint(ctx,{...request,consistency:{mode:consistency??'fresh'},signal});
}
