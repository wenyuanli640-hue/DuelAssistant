import {readFileSync} from 'node:fs';
import {pathToFileURL} from 'node:url';
process.env.YGO_DUEL_RULE='5';
const {createModelToolHost}=await import(pathToFileURL((process.env.YGO_AI_HOME||'./tools/ygo-ai')+'/skill/backend/model-tool-host.mjs'));
const host=createModelToolHost();
async function call(name,input){
 const r=await host.execute({name,input});
 if(!r.ok)throw Error(JSON.stringify(r.result).slice(0,600));
 return r.result.data;
}
const deck={main:[],extra:[],side:[]};
let part='main';
for(let l of readFileSync(new URL('demo.ydk',import.meta.url),'utf8').split(/\r?\n/)){
 if(l=='#extra')part='extra';if(l=='!side')part='side';if(/^\d+$/.test(l))deck[part].push(+l);
}
const [mode='lesson',seed='123',file='lesson.txt']=process.argv.slice(2);
const full=mode==='lesson', fire=['ash','rescue'].includes(mode);
const fixedOpening=full?[13332685,97268402,14558127,10045474,94145022]:
 [18176525,19899073,mode==='rescue'?81560239:97268402,10045474,94145022];
await call('resetGame',{duelBackend:'embedded',seed:Number(seed),drawCount:5,playerDeck:deck,
 opponentDeck:{main:Array(40).fill(fire?14558127:89631139),extra:[],side:[]},fixedOpening});
const runner=host.ensureSession().runner;
if(!full)runner.tryAutoRespondDecisionMessage=()=>null;
const trace=[];
let injected=false;
async function step(wanted){
 const {actions}=await call('observeDuel',{action:'actions',limit:200});
 const seat=runner.currentDecision.message.responsePlayer();
 if(!full&&seat===1){
   const ash=actions.find(x=>x.label.startsWith('连锁发动[灰流丽]'));
   wanted=fire&&!injected&&ash?'连锁发动[灰流丽]':'不连锁';
   if(wanted!=='不连锁')injected=true;
 }
 const a=actions.find(x=>x.label.split('（')[0]===wanted);
 if(!a)throw Error('无法匹配 '+wanted+'，候选 '+actions.map(x=>x.label.split('（')[0]).join('|'));
 trace.push([seat,wanted]);
 await call('executeAction',{actionIndex:a.index});
}
if(full){
 for(const label of readFileSync(new URL(file,import.meta.url),'utf8').trim().split(/\r?\n/))await step(label);
}else{
 const sequence=['通常召唤[巳剑之尊 佐士]','选择区域[P0 主怪兽区0 seq=0]','不连锁','发动[巳剑之尊 佐士]','不连锁',
 ...(fire?[]:['选择卡片[巳剑降临]']),'不连锁',
 ...(mode==='ash'?[]:['发动效果[巳剑降临]','选择区域[P0 魔法陷阱区0 seq=0]','选择选项#1','不连锁','选择卡片[天羽羽斩之巳剑]','选择卡片[天丛云之巳剑]','选择区域[P0 主怪兽区1 seq=1]','选择表示形式(1)'])];
 while(sequence.length&&trace.length<45)await step(runner.currentDecision.message.responsePlayer()===1?null:sequence.shift());
 if(sequence.length)throw Error('未完成');
}
const snap=await call('observeDuel',{action:'state'}),{player:p,opponent:o}=snap.state??snap;
const goal=p.monsters.includes('天羽羽斩之巳剑');
const ok=full?goal&&p.monsters.includes('天丛云之巳剑')&&p.monsters.includes('布都御魂之巳剑')&&p.spellsTraps.includes('巳剑大祓')&&p.handCount===4:
 injected===fire&&(!fire||o.graveyard.includes('灰流丽'))&&p.monsters.includes('巳剑之尊 佐士')&&(mode==='ash'?!goal&&!p.hand.includes('巳剑降临'):goal&&p.graveyard.includes('巳剑降临'));
console.log(JSON.stringify({mode,seed,fixedOpening,ok,injected,goal,trace,board:p.monsters,back:p.spellsTraps,remaining:p.handCount}));
process.exit(ok?0:1);
