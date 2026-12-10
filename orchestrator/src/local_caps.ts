import fs from 'node:fs';
import path from 'node:path';
import {createHash} from 'node:crypto';
import type {ServiceContext} from './service.ts';

// Independent of the full-service bearer and of the embedded tool registries.
type Run=(ctx:ServiceContext,body:Record<string,unknown>,signal:AbortSignal)=>Promise<unknown>;
const ops=new Map<string,{scope:string,run:Run}>();
export function registerLocalOp(name:string,scope:string,run:Run){
  if(ops.has(name)) throw new Error('duplicate local operation');
  ops.set(name,{scope,run});
}
export function authorizeLocalOp(root:string,auth:string|undefined,name:string){
  if(!auth || !/^Bearer [0-9a-f]{64}$/.test(auth)) return null;
  const digest=createHash('sha256').update(auth.slice(7)).digest('hex');
  const op=ops.get(name);
  if(!op) return null;
  try { const grant=JSON.parse(fs.readFileSync(path.join(root,'agent-grants',digest+'.json'),'utf8'));
    return grant.scope===op.scope ? op.run : null;
  } catch {return null;}
}
