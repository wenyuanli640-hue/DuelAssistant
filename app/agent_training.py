"""Offline training evidence and portable, non-executable drafts."""
import json, re, sqlite3, subprocess, tempfile, threading, queue
from pathlib import Path
import tkinter as tk
from tkinter import ttk, filedialog, messagebox
import paths
import bot_designer as designer
from bot_profiles import read_ydk, suggested_bot

ROOT=Path(paths.HOME)
LAB=ROOT/'决斗精灵'

def draft(lines,main,extra,name):
    db=sqlite3.connect(Path(paths.cdb_path()).resolve().as_uri()+'?mode=ro',uri=True)
    try:
        names={n:c for c,n in db.execute('select id,name from texts') if c in main+extra and n}
    finally:db.close()
    actions={'特殊召唤':'SpSummon','通常召唤':'Summon','发动':'Activate','连锁发动':'Chain','盖放魔陷':'SetSpell'}
    rules=[]
    for line in lines:
        m=re.match(r'^[\s\d.、）)①-⑳]*(特殊召唤|通常召唤|发动|连锁发动|盖放魔陷)\s*[\[「【《]?(.+)',line)
        if not m:continue
        match=next((n for n in sorted(names,key=len,reverse=True) if m[2].startswith(n)),None)
        if not match:continue
        rule=dict(action=actions[m[1]],card=names[match],when='always' if m[1]=='连锁发动' else 'own_turn')
        if rule not in rules:rules.append(rule)
        if len(rules)==24:break
    return designer.validate(dict(name=name,rules=rules),main,extra)

def run(cmd,cwd):
    p=subprocess.run(cmd,cwd=cwd,capture_output=True,encoding='utf8',errors='replace',
                     creationflags=getattr(subprocess,'CREATE_NO_WINDOW',0))
    if p.returncode:raise RuntimeError((p.stderr or p.stdout)[-600:])
    return p.stdout

def train(deck,sources,opp,count,rule):
    main,extra,_=read_ydk(deck)
    if not main:raise ValueError('请选择有效卡组')
    routes=[]
    notes=[]
    summary=None
    learned=[]
    with tempfile.TemporaryDirectory() as tmp:
        folder=Path(tmp)
        for i,f in enumerate(sources):
            if f.suffix.lower()=='.yrp':
                data=json.loads(run([paths.node_exe() or 'node','replay_check.mjs','--one',str(f)],LAB).strip().splitlines()[-1])
                if not data or not data.get('fullyConsumed') or not data.get('responseCount') or any(data.get(k,1) for k in
                    ('warningCount','skippedResponses','resyncEvents','unmatchedDecisionCount','oversizedDecisionCount','unknownDecisionCount')):
                    notes.append(f'录像 {i+1} 解析不完整，未采纳')
                    continue
                steps=data['allSteps']
                kind='YRP'
            else:
                steps=[l.strip() for l in f.read_text(encoding='utf-8-sig').splitlines() if l.strip()]
                kind='文字'
            if steps:routes.append(dict(source=kind,steps=steps))
        if count:
            other=read_ydk(opp)[0]
            if not other:raise ValueError('请选择有效对手卡组')
            output=folder/'summary.json'
            audit=ROOT/'logs'/'audit'
            before=set(audit.glob('headless_*.jsonl'))
            run([paths.python_exe(),'-X','utf8','headless_duel.py','--deck',str(deck),
                 '--skill',suggested_bot(main),'--opp-deck',str(opp),'--opp-skill',suggested_bot(other),
                 '--mode','single','--games',str(count),'--json',str(output)],ROOT)
            raw=json.loads(output.read_text('utf8'))
            if raw['games']==raw['abort']:
                raise ValueError('对战全部异常，无法评测。'+str(raw['records'][0].get('err','')))
            # Never infer a win from a combined trace of both seats.
            from collections import Counter
            misses=Counter()
            for trace in set(audit.glob('headless_*.jsonl'))-before:
                for line in trace.read_text('utf8').splitlines():
                    try:row=json.loads(line)
                    except ValueError:continue
                    if row.get('bot')!=suggested_bot(main) or row.get('prompt')!='SelectIdleCmd':continue
                    if not row.get('final','').startswith(('Summon ','SpSummon ')):continue
                    for card in ('六武之门','六武众的团结'):
                        if any(a.startswith('Activate '+card+'（') for a in row.get('candidates',[])):
                            misses[card]+=1
            for card,n in misses.items():
                learned.append('发动'+card)
                notes.append(f'{n} 次召唤前可发动{card}，建议审核优先级。镜像对战统计包含双方。')
            summary={k:raw[k] for k in ('games','win','lose','draw','abort','win_rate','skill','opp_skill')}
    if not routes and not summary:raise ValueError('没有可用样本。'+' '.join(notes))
    profile=draft(learned+[s for r in routes for s in r['steps']],main,extra,deck.stem)
    return dict(format='duel-assistant/1',status='unverified',main=main,extra=extra,
                routes=routes,profile=profile,baseline=summary,simulation_rule=rule,notes=notes)

def panel(parent,current,edit):
    pane=ttk.Frame(parent,padding=12)
    parent.add(pane,text='训练任务')
    sources=[]
    opponent=tk.StringVar()
    games=tk.StringVar(value='0')
    rule=tk.StringVar(value='5')
    title=tk.StringVar()
    state=tk.StringVar(value='本地解析 · 不上传资料 · 不修改已安装 Bot')
    result=None
    def current_deck():
        return Path(current()).resolve()
    pane.bind('<Map>',lambda e:title.set('训练卡组    '+current_deck().stem))
    ttk.Label(pane,textvariable=title,font=('Microsoft YaHei UI',12,'bold')).pack(anchor='w')
    bar=ttk.Frame(pane)
    bar.pack(fill='x',pady=8)
    files=tk.Listbox(pane,height=4)
    files.pack(fill='x')
    def add():
        for path in filedialog.askopenfilenames(parent=pane,filetypes=[('文字教程或真人录像','*.txt *.md *.yrp')]):
            f=Path(path)
            if f not in sources:
                sources.append(f)
                files.insert('end',f.name)
    def choose():
        path=filedialog.askopenfilename(parent=pane,filetypes=[('对手卡组','*.ydk')])
        if path:opponent.set(path)
    ttk.Button(bar,text='添加文字 / YRP',command=add).pack(side='left')
    ttk.Button(bar,text='清空',command=lambda:(sources.clear(),files.delete(0,'end'))).pack(side='left')
    ttk.Label(bar,text='  UTF-8 每行一步，支持百步以上教程').pack(side='left')
    row=ttk.Frame(pane)
    row.pack(fill='x',pady=10)
    ttk.Label(row,text='自动对战局数').pack(side='left')
    ttk.Spinbox(row,from_=0,to=1000,textvariable=games,width=6).pack(side='left',padx=6)
    ttk.Label(row,text='MR').pack(side='left')
    ttk.Combobox(row,values=('5',),textvariable=rule,state='readonly',width=3).pack(side='left')
    ttk.Button(row,text='选择对手',command=choose).pack(side='left',padx=8)
    ttk.Entry(row,textvariable=opponent,state='readonly').pack(side='left',fill='x',expand=True)
    ttk.Label(pane,text='0 局仅解析资料。对战评测当前 Bot，不套用候选规则。MR5 不模拟历史卡池。').pack(anchor='w')
    buttons=ttk.Frame(pane)
    buttons.pack(fill='x',pady=10)
    ttk.Label(pane,textvariable=state).pack(anchor='w')
    out=tk.Text(pane,wrap='word',height=9)
    out.pack(fill='both',expand=True)
    def display(data):
        nonlocal result
        profile=designer.validate(data['profile'],data['main'],data['extra'])
        lines=['长路线按原文逐步执行，独立于下列最多 24 条优先规则。录像包含双方动作。',*data['notes']]
        if data['baseline']:
            s=data['baseline']
            lines.append(f"MR{data['simulation_rule']}  {s['win']} 胜  {s['lose']} 负  {s['draw']} 平  {s['abort']} 异常")
        lines.extend(str(r) for r in profile['rules'])
        for r in data['routes']:
            lines.append(f"\n{r['source']}  ·  {len(r['steps'])} 行")
            lines.extend(r['steps'])
        out.configure(state='normal')
        out.delete('1.0','end')
        out.insert('end','\n'.join(lines))
        out.configure(state='disabled')
        result=data
        state.set(f"已完成   {len(data['routes'])} 条路线   {len(profile['rules'])} 条候选规则   ·   未启用")
    def start():
        nonlocal result
        try:
            n=int(games.get())
            if not 0<=n<=1000 or not(n or sources) or n and not opponent.get():raise ValueError()
        except ValueError:
            state.set('请添加资料，或选择对手并设置 1 到 1000 局')
            return
        result=None
        args=(current_deck(),list(sources),Path(opponent.get()),n,rule.get())
        q=queue.Queue()
        def worker():
            try:q.put(train(*args))
            except Exception as e:q.put(e)
        def poll():
            if q.empty():pane.after(150,poll);return
            for b in buttons.winfo_children():b.configure(state='normal')
            owner.protocol('WM_DELETE_WINDOW',owner.destroy)
            data=q.get()
            if isinstance(data,Exception):messagebox.showerror('训练失败',str(data),parent=pane);state.set('训练失败')
            else:display(data)
        owner=pane.winfo_toplevel()
        owner.protocol('WM_DELETE_WINDOW',owner.withdraw)
        for b in buttons.winfo_children():b.configure(state='disabled')
        state.set('正在处理本次提交的资料和对战，请稍候…')
        threading.Thread(target=worker,daemon=True).start()
        poll()
    def save():
        if not result:state.set('请先完成训练');return
        path=filedialog.asksaveasfilename(parent=pane,defaultextension='.agent',filetypes=[('候选更新包','*.agent')])
        if path:Path(path).write_text(json.dumps(result,ensure_ascii=False,indent=2),'utf8')
    def load():
        path=filedialog.askopenfilename(parent=pane,filetypes=[('候选更新包','*.agent')])
        if not path:return
        try:
            data=json.loads(Path(path).read_text('utf8'))
            if data['format']!='duel-assistant/1':raise ValueError('版本不匹配')
            display(data)
        except (ValueError,TypeError,KeyError,OSError,AttributeError) as e:
            messagebox.showerror('无法导入',str(e),parent=pane)
    def install():
        from engine.long_route import compile_steps,path
        from match_tools import write_json
        from tkinter import simpledialog
        try:
            m,e,_=read_ydk(current_deck())
            if not result or sorted(m)!=sorted(result['main']) or sorted(e)!=sorted(result['extra']):
                raise ValueError('请先解析或载入对应卡组的文字路线。')
            routes=[r for r in result['routes'] if r['source']=='文字']
            if not routes:raise ValueError('录像含双方动作，请先整理为己方逐行指令。')
            idx=1 if len(routes)==1 else simpledialog.askinteger('选择路线','按导入顺序选择第几份文字教程',parent=pane,minvalue=1,maxvalue=len(routes))
            if not idx:return
            lines=routes[idx-1]['steps']
            steps=compile_steps(lines,m,e)
            if messagebox.askyesno('启用长路线',f'共 {len(steps)} 步，尚未验证实战。替换此卡组的路线？下次启动 Bot 生效。',parent=pane):
                write_json(path(m,e),lines)
                state.set(f'已绑定 {len(steps)} 步。首个主要阶段操作不匹配则回退。')
        except (OSError,TypeError,ValueError,KeyError,AttributeError) as exc:
            messagebox.showerror('长路线',str(exc),parent=pane)
    def disable():
        from engine.long_route import path
        from match_tools import write_json
        m,e,_=read_ydk(current_deck())
        write_json(path(m,e),[])
        state.set('已停用当前卡组路线，下次启动 Bot 生效。')
    def help_route():
        messagebox.showinfo('长路线指令',
            '导入 UTF-8 文字，每行一条己方指令。先点开始训练，再启用长路线。\n\n'
            '发动 六武之门\n通常召唤 真六武众-阴鬼\n接受 2511717\n选择 1498130\n特殊召唤 29981921\n\n'
            '也支持盖放魔陷、盖放怪兽、改变表示、连锁发动、拒绝、选项、表示。'
            '用卡号或完整卡名，发动可加 @效果描述编号，多选用逗号分隔。选项填描述编号，表示填姿势位值。'
            '单回合执行，未指定的辅助选择交给 Bot；遇到对手连锁、歧义或未匹配步骤即停止。',parent=pane)
    ttk.Button(bar,text='指令说明',command=help_route).pack(side='right')
    def review():
        if not result or not result['profile']['rules']:state.set('没有可审核的动作规则');return
        m,e,_=read_ydk(current_deck())
        if sorted(m)!=sorted(result['main']) or sorted(e)!=sorted(result['extra']):
            state.set('请先切换至更新包对应卡组');return
        edit(designer.validate(result['profile'],m,e))
    for label,fn in [('开始训练',start),('审核规则',review),('导出候选更新包',save),('载入更新包',load),('启用长路线',install),('停用路线',disable)]:
        ttk.Button(buttons,text=label,command=fn).pack(side='left',padx=4)

