// Owner-only provisioning. Never prints the bearer; a capability authorizes only one operation family.
import fs from 'node:fs';import path from 'node:path';import {randomBytes,createHash} from 'node:crypto';
import {serviceContext} from '../orchestrator/src/service.ts';
const [scope,name,...extra]=process.argv.slice(2);
if(!['market','brief','holdings','trade','revoke'].includes(scope??'')||!name||!/^[a-zA-Z0-9_-]{1,64}$/.test(name)||extra.length){console.error('agent-grant.mts market|brief|holdings|trade|revoke NAME');process.exit(2);}
const root=serviceContext().dataRoot,grants=path.join(root,'agent-grants'),clients=path.join(root,'agent-clients');
for(const dir of [grants,clients])fs.mkdirSync(dir,{mode:0o700,recursive:true});
const file=path.join(clients,name+'.token'),digest=(s:string)=>createHash('sha256').update(s).digest('hex');
if(scope==='revoke'){
  const key=fs.readFileSync(file,'utf8');if(!/^[0-9a-f]{64}$/.test(key))throw Error('invalid credential');
  // Both names are confined to owner-managed directories by the slug and digest above.
  fs.rmSync(path.join(grants,digest(key)+'.json'),{force:true});fs.unlinkSync(file);console.log('revoked');
}else{
  const key=randomBytes(32).toString('hex');fs.writeFileSync(file,key,{flag:'wx',mode:0o600});
  fs.writeFileSync(path.join(grants,digest(key)+'.json'),JSON.stringify({scope}),{flag:'wx',mode:0o600});console.log(`Granted ${scope}. Pass only agent-clients/${name}.token to the authorized client.`);
}
