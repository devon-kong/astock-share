import fs from 'node:fs';
import {API_PORT} from '../orchestrator/src/brand.ts';
const [op,arg,...extra]=process.argv.slice(2);
if(!['market','catalog','fetch','holdings','trade','brief','interpret'].includes(op??'')||extra.length||arg && arg!=='--stdin'){
  console.error('agent.mts market|catalog|fetch|holdings|trade|brief|interpret [--stdin]  (VRA_AGENT_TOKEN_FILE; JSON on stdin)');process.exit(2);
}
try {
  const file=process.env.VRA_AGENT_TOKEN_FILE;if(!file)throw Error('Missing VRA_AGENT_TOKEN_FILE');
  const port=Number(process.env.VRA_API_PORT??API_PORT);if(!Number.isInteger(port)||port<1||port>65535)throw Error('Invalid port');
  const key=fs.readFileSync(file,'utf8').trim();if(!/^[0-9a-f]{64}$/.test(key)) throw Error('Invalid scoped credential');
  const body=arg==='--stdin'?fs.readFileSync(0,'utf8'):'{}';JSON.parse(body);
  const resp=await fetch(`http://127.0.0.1:${port}/local-op/${op}`,{method:'POST',redirect:'error',headers:{authorization:`Bearer ${key}`,'content-type':'application/json'},body,signal:AbortSignal.timeout(op==='fetch'?195000:90000)});
  if(!resp.ok)throw Error(`HTTP ${resp.status}`);console.log(JSON.stringify(await resp.json()));
}catch(e){console.error(e instanceof Error && /^HTTP \d{3}$/.test(e.message)?e.message:'Local operation failed: check service, scope, input and port.');process.exitCode=1;}
