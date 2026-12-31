// Local intake diagnostics only. No player names, deck contents or raw decisions exported.
import {readdir,readFile,writeFile} from 'node:fs/promises';
import {resolve} from 'node:path';
import {pathToFileURL} from 'node:url';
import {createHash} from 'node:crypto';
import {spawnSync} from 'node:child_process';
const root=process.env.YGO_AI_HOME || './tools/ygo-ai';
if(process.argv[2]==='--one'){
  const {parseYrpRouteFromFile}=await import(pathToFileURL(resolve(root,'skill/runtime/src/replay/yrp-route-engine.js')));
  const r=await parseYrpRouteFromFile(process.argv[3],{fileName:'sample.yrp'});
  const d=r.data;
  console.log(JSON.stringify(r.ok?{...d.summary,issues:d.warnings.map(w=>[w.details?.responseIndex,w.details?.decisionName,w.details?.responsePlayer]),
    allSteps:d.visibleSteps.map(x=>x.label),
    draft:d.visibleSteps.filter(x=>/^(通常召唤|特殊召唤|发动|连锁发动|结束回合)/.test(x.label)).map(x=>[x.responseIndex,x.label.split('（')[0]])}:null));
  process.exit(0);
}
const dir=resolve(process.argv[2] || './replay');
const rows=[], seen=new Set();
let duplicates=0;
for(const f of (await readdir(dir,{withFileTypes:true})).filter(x=>x.isFile() && /\.yrp$/i.test(x.name))){
  const path=resolve(dir,f.name);
  const id=createHash('sha256').update(await readFile(path)).digest('hex');
  if(seen.has(id)){duplicates++;continue}
  seen.add(id);
  try{
    const proc=spawnSync(process.execPath,[process.argv[1],'--one',path],{encoding:'utf8',timeout:30000});
    if(proc.status!==0)throw Error('worker');
    const s=JSON.parse(proc.stdout.trim().split('\n').at(-1));
    if(!s){rows.push({id,status:'parse_failed'});continue}
    const clean=s.fullyConsumed && s.responseCount>0 && s.visibleStepCount>0 &&
      [s.warningCount,s.skippedResponses,s.resyncEvents,s.unmatchedDecisionCount,s.oversizedDecisionCount,s.unknownDecisionCount].every(x=>x===0);
    rows.push({id,status:clean?'candidate':'review',steps:s.visibleStepCount,trace:s.clientTraceAvailable,
      used:s.consumedResponseCount,total:s.responseCount,warnings:s.warningCount,unmatched:s.unmatchedDecisionCount,
      issues:s.issues, terminal:s.terminal, draft:clean?s.draft:[]});
    console.log(rows.length,rows.at(-1).status);
  }catch{rows.push({id,status:'exception'})}
}
const summary={unique:rows.length,duplicates,trace:rows.filter(x=>x.trace).length};
for(const s of ['candidate','review','parse_failed','exception'])summary[s]=rows.filter(x=>x.status===s).length;
console.log(summary);
if(process.argv[3])await writeFile(process.argv[3],JSON.stringify({summary,rows},null,2),{flag:'wx'});
