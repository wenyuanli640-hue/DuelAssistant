"""Offline lesson validation, replay triage and solver cross-checks."""
import collections, datetime, json, re, shutil, subprocess, sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent
NODE = shutil.which('node') or 'node'
SOLVER = [str(ROOT/'bin/combosolver.exe')]
ASSETS = ['--workdir','tools/BabelCDB-master','--scriptdir','tools/CardScripts-master']
names = {'lesson':'天羽羽斩单卡 → 三仪式＋大祓','base':'佐士检索 → 天羽羽斩',
         'ash':'佐士被灰流丽无效，缺仪式魔法','rescue':'佐士被无效，手中已有降临 → 天羽羽斩'}

def run(args, timeout=100):
    p=subprocess.run(args,cwd=ROOT,capture_output=True,timeout=timeout,creationflags=getattr(subprocess,'CREATE_NO_WINDOW',0))
    output=p.stdout.decode('utf8','replace')
    if p.returncode:
        raise RuntimeError((p.stderr.decode('utf8','replace') or output)[-1200:])
    return output

def save(path, data):
    path.write_text(json.dumps(data,ensure_ascii=False,indent=2),encoding='utf8')

def verify(folder):
    results=[]
    for mode,title in names.items():
        for seed in (123,508,901):
            row=json.loads(run([NODE,'engine.mjs',mode,str(seed)]).splitlines()[-1])
            if not row['ok']: raise RuntimeError(title)
            results.append(row)
            print(f'通过  {title}   ·   种子 {seed}   ·   {len(row["trace"])} 次操作',flush=True)
            save(folder/'verified.json',results)
    print('通过 12 组场景断言。被断对照组预期不能完成指定路线。')

def solve(folder,custom=None):
    import struct
    def pack(*v):return struct.pack('<'+'I'*len(v),*v)
    body=bytes(80)+pack(8000,5,1,0x2e800)+pack(40,*([89631139]*40),0)*2+b'\0'
    template=folder/'template.yrp'
    template.write_bytes(pack(0x31707279,0x1350,512,0,len(body),0,0,0,1,0,1,2,3,4,5,6,7,8)+body)
    cases=[(tag,starter+'|19899073|97268402|10045474|94145022','13332685','demo.ydk')
           for tag,starter in [('saji','18176525'),('ritual','81560239')]]
    if custom:
        import sqlite3
        path,opening,target=custom
        ids=opening.replace('，',' ').replace(',',' ').split()
        target=target.strip()
        lines=[s.strip() for s in Path(path).read_text(encoding='utf-8-sig').splitlines()]
        main=lines[lines.index('#main')+1:lines.index('#extra')]
        extra=lines[lines.index('#extra')+1:lines.index('!side') if '!side' in lines else None]
        main,extra=([str(int(x)) for x in rows if x.isascii() and x.isdigit()] for rows in (main,extra))
        if not 40<=len(main)<=60 or len(extra)>15 or len(ids)!=5 or collections.Counter(ids)-collections.Counter(main):
            raise ValueError('检查 YDK 的主额数量与五张起手的卡号、份数。')
        if target not in main+extra:raise ValueError('目标卡不在主卡组或额外卡组中。')
        with sqlite3.connect((ROOT/'tools/BabelCDB-master/cards.cdb').as_uri()+'?mode=ro',uri=True) as db:
            types=dict(db.execute('select id,type from datas'))
        if any(int(x) not in types for x in main+extra) or not types[int(target)]&1:
            raise ValueError('存在 EDOPro 库未收录的卡，或目标不是怪兽。')
        deck=folder/'input.ydk'
        deck.write_text('\n'.join(['#main',*main,'#extra',*extra,'!side','']),encoding='ascii')
        cases=[('custom','|'.join(ids),target,str(deck.relative_to(ROOT)))]
    for tag,hand,target,ydk in cases:
        out=folder/tag
        out.mkdir()
        print('搜索起手',hand,flush=True)
        cmd=SOLVER+[str(template.relative_to(ROOT))]+ASSETS+['--no-ref','--deck',ydk,'--hand',hand,'--target',target+'@mzone','--threads','1','--seed','888','--max-decisions','90' if custom else '45','--solve-ms','15000' if custom else '3500','--outdir',str(out.relative_to(ROOT))]
        (out/'search.log').write_text(run(cmd),encoding='utf8')
        files=sorted(out.glob('solution*.yrp'))
        passed=[]
        for path in files:
            log=run(SOLVER+[str(path.relative_to(ROOT))]+ASSETS)
            path.with_suffix('.log').write_text(log,encoding='utf8')
            if (re.search(r'answers consumed\s*:\s*([1-9]\d*) / \1\b',log)
                and re.search(r'MSG_RETRY\s*:\s*0\b',log)
                and re.search(r'MZONE\[\d+\]\s+'+target+r'\b',log)
                and re.search(r'self-checks\s*:\s*pass',log)):
                passed.append(path.name)
        save(out/'passed.json',passed)
        print(f'独立重放确认 {target} 在场  {len(passed)} / {len(files)}，仅计候选文件，未按路线去重。',flush=True)
        if not passed:raise RuntimeError('预算内未找到可重放的路线，查看 search.log')

def audit(folder,src):
    report=folder/'audit.json'
    run([NODE,'replay_check.mjs',str(src),str(report)],timeout=3600)
    extract(folder,report)

def extract(folder,report):
    data=json.loads(report.read_text(encoding='utf8'))
    counts=data['summary']
    print(f"去重后 {counts['unique']} 份，初筛通过 {counts['candidate']}，待复核 {counts['review']}，解析异常 {counts['exception']+counts['parse_failed']}。")
    issues=collections.Counter(r['issues'][0][1] for r in data['rows'] if r.get('issues'))
    print("首次错位",dict(issues))
    drafts=collections.defaultdict(set)
    for r in data['rows']:
        seq=[label for _,label in r.get('draft',[])]
        for a,b in zip(seq,seq[1:]):
            if '结束回合' not in (a,b):drafts[a+' → '+b].add(r['id'])
    ordered=sorted(drafts.items(),key=lambda kv:-len(kv[1]))
    save(folder/'drafts.json',[dict(pair=k,count=len(v),evidence=sorted(v),status='unverified') for k,v in ordered])
    for pair,ids in ordered[:6]:
        print(f'{len(ids)} 份   {pair}')
    print('已生成候选动作对，仅供复核，不能直接当作推荐。')

if __name__=='__main__':
    folder=ROOT/'runs'/datetime.datetime.now().strftime('%Y%m%d_%H%M%S_%f')
    folder.mkdir(parents=True)
    print(folder,flush=True)
    task=sys.argv[1]
    if task=='audit':audit(folder,Path(sys.argv[2]).resolve())
    elif task=='extract':extract(folder,ROOT/'audit.json')
    elif task=='solve':solve(folder)
    elif task=='custom':solve(folder,sys.argv[2:])
    elif task=='verify':verify(folder)
    else:raise ValueError(task)
