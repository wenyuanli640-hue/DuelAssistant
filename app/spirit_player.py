"""Duel Spirit player window."""
import json
from pathlib import Path
import queue
import random
import tkinter as tk
from tkinter import ttk, filedialog, messagebox, simpledialog

from bot_profiles import read_ydk
from spirit_game import Game, Relay, swap, FULL, SHORT, H, S, R, M
ROOT=Path(__file__).resolve().parent
BG='#102840'
PANEL='#193957'
INK='#eaf5ff'
MINT='#72e3cc'
SOFT='#b3cee3'


def open_player(root,deck='',host='127.0.0.1',port='7911'):
    previous=getattr(root,'_duel_spirit',None)
    if previous and previous.winfo_exists():
        previous.place(x=0,y=0,relwidth=1,relheight=1)
        previous.lift()
        return previous
    win=root._duel_spirit=Player(root,deck,host,port)
    win.place(x=0,y=0,relwidth=1,relheight=1)
    win.lift()
    return win


class Player(tk.Frame):
    def __init__(self,root,deck,host,port):
        super().__init__(root)
        from paths import load_config
        cfg=load_config().get('spirit_connection',{})
        self.address=tk.StringVar(value=cfg.get('host',host))
        self.remote=tk.StringVar(value=cfg.get('port',port))
        self.local=tk.StringVar(value=cfg.get('local','17913'))
        self.edge=tk.StringVar(value=cfg.get('edge','靠右'))
        self.sidebar=None
        self.inputs=[]
        self.configure(bg=BG)
        self.names=json.loads((ROOT/'environments/card_name_index.json').read_text(encoding='utf8'))['by_id']
        from spirit_advisor import Advisor
        self.advisor=Advisor()
        self.ai_enabled=tk.BooleanVar(value=False)
        self.postbox=queue.Queue()
        self.relay=None
        self.previous=set()
        self.history=[]
        self.game_no=0
        self.host,self.port=host,port
        self.path=Path(deck or '')
        if not self.path.is_file():self.path=ROOT/'决斗精灵/demo.ydk'
        self.original=self.path
        self.label=tk.StringVar()
        self.stat=tk.StringVar()
        self.msg=tk.StringVar()
        self.route=tk.StringVar()
        self.pin=tk.BooleanVar(value=True)
        self.cheer=tk.BooleanVar(value=True)
        self.first=tk.BooleanVar(value=True)
        self.status=tk.StringVar(value='本地练习')
        self.undo=[]

        top=tk.Frame(self,bg=BG)
        top.pack(fill='x',padx=14,pady=8)
        self.back_button=ttk.Button(top,text='‹ 返回',width=7,command=self.close)
        self.back_button.pack(side='left')
        tk.Label(top,text='决斗精灵',font=('Microsoft YaHei UI',15,'bold'),fg=INK,bg=BG).pack(side='left',padx=10)
        ttk.Button(top,text='显示侧栏',command=self.show_bar).pack(side='right')
        pos=ttk.Combobox(top,width=5,values=('靠右','靠左','自由'),textvariable=self.edge,state='readonly')
        pos.pack(side='right',padx=5)
        for txt,var in [('陪伴',self.cheer),('侧栏置顶',self.pin)]:
            tk.Checkbutton(top,text=txt,variable=var,command=self.render,fg=INK,bg=BG,selectcolor=PANEL,
                           activebackground=BG,activeforeground=MINT).pack(side='right',padx=3)
        setup=tk.Frame(self,bg=PANEL,padx=12,pady=7)
        setup.pack(fill='x',padx=14)
        setup.columnconfigure(1,weight=1)
        def caption(text,row,col):
            tk.Label(setup,text=text,bg=PANEL,fg=INK,anchor='w',font=('Microsoft YaHei UI',10)).grid(row=row,column=col,sticky='w',padx=4,pady=3)
        def entry(var,col,width):
            e=tk.Entry(setup,textvariable=var,width=width,bg=BG,fg=INK,insertbackground=INK,relief='flat',font=('Consolas',11))
            e.grid(row=0,column=col,sticky='ew',padx=4,ipady=4)
            self.inputs.append(e)
        caption('①  真实服务器',0,0)
        entry(self.address,1,14)
        caption('端口',0,2)
        entry(self.remote,3,6)
        caption('本地端口',0,4)
        entry(self.local,5,6)
        self.live=ttk.Button(setup,text='开始同步',command=self.connect,style='Action.TButton')
        self.live.grid(row=0,column=6,padx=4)
        caption('②  游戏内填写',1,0)
        line=tk.Frame(setup,bg=PANEL)
        line.grid(row=1,column=1,columnspan=6,sticky='w')
        for text,value in [('服务器地址  127.0.0.1',None),('端口',self.local)]:
            tk.Label(line,text=text,bg=PANEL,fg=MINT,font=('Microsoft YaHei UI',10,'bold')).pack(side='left')
            if value:tk.Label(line,textvariable=value,bg=PANEL,fg=MINT,font=('Consolas',11)).pack(side='left',padx=4)
            ttk.Button(line,text='复制',width=5,command=lambda v=value:self.copy(v.get() if v else '127.0.0.1')).pack(side='left',padx=(5,14))
        self.status.set('先填原服务器并开始同步，再到 YGOPro 联机模式手动加入。房间名和密码照旧，仅限允许辅助的房间。')
        tk.Label(setup,textvariable=self.status,bg=PANEL,fg=SOFT,anchor='w',wraplength=635,justify='left').grid(row=2,column=0,columnspan=7,sticky='ew',padx=4,pady=(4,0))
        tools=tk.Frame(self,bg=BG)
        tools.pack(fill='x',padx=14,pady=6)
        self.manual=[]
        for text,fn in [('更换卡组',self.pick),('抽 5 张',lambda:self.deal(5)),('抽 6 张',lambda:self.deal(6)),('重置',self.reset),('撤销',self.back)]:
            b=ttk.Button(tools,text=text,width=9,command=fn)
            b.pack(side='left',padx=(0,5))
            self.manual.append(b)
        examples=ttk.Menubutton(tools,text='教学示例')
        menu=tk.Menu(examples,tearoff=False)
        examples.configure(menu=menu)
        for mode,title in [('lesson','天羽羽斩单卡展开'),('base','佐士正常展开'),('ash','佐士被灰 · 缺补点'),('rescue','佐士被灰 · 已有降临'),('restore','返回自己的卡组')]:
            menu.add_command(label=title,command=lambda m=mode:self.example(m))
        examples.pack(side='left')
        self.manual.append(examples)
        tk.Label(tools,textvariable=self.label,fg=SOFT,bg=BG,anchor='e').pack(fill='x',expand=True)
        tk.Label(self,textvariable=self.stat,anchor='w',padx=14,pady=10,font=('Microsoft YaHei UI',11,'bold'),
                 bg=PANEL,fg=MINT).pack(fill='x',padx=14,pady=6)
        main=tk.Frame(self,bg=BG)
        main.pack(fill='both',expand=True,padx=14,pady=5)
        left=tk.Frame(main,bg=PANEL)
        left.pack(side='left',fill='y',padx=(0,12))
        tk.Label(left,text='主卡组剩余',bg=PANEL,fg=INK,font=('Microsoft YaHei UI',12,'bold')).pack(anchor='w',padx=12,pady=8)
        self.list=ttk.Treeview(left,columns=('n','p'),height=10,selectmode='browse')
        for key,title,width in [('#0','卡名',180),('n','剩余',48),('p','随机抽取',70)]:
            self.list.heading(key,text=title)
            self.list.column(key,width=width,minwidth=30,anchor='w' if key=='#0' else 'center')
        foot=tk.Frame(left,bg=PANEL)
        foot.pack(side='bottom',pady=8)
        for title,n in [('加入手牌',1),('放回卡组',-1)]:
            b=ttk.Button(foot,text=title,command=lambda delta=n:self.change(delta))
            b.pack(side='left',padx=5)
            self.manual.append(b)
        scroll=ttk.Scrollbar(left,command=self.list.yview)
        self.list.configure(yscrollcommand=scroll.set)
        scroll.pack(side='right',fill='y')
        self.list.pack(fill='both',expand=True)
        self.tabs=ttk.Notebook(main)
        self.tabs.pack(fill='both',expand=True)
        self.boxes=[]
        for i,title in enumerate(['展开指引','交互信息','BO3 换备']):
            panel=tk.Frame(self.tabs,bg=PANEL)
            self.tabs.add(panel,text=title)
            if i==0:
                self.menu=ttk.Combobox(panel,textvariable=self.route,state='readonly')
                self.menu.pack(fill='x',padx=13,pady=10)
                self.menu.bind('<<ComboboxSelected>>',self.select)
                buttons=tk.Frame(panel,bg=PANEL)
                buttons.pack(side='bottom',pady=10)
                self.next=ttk.Button(buttons,text='确认这一步',command=self.advance)
                self.next.pack(side='left',padx=5)
                ttk.Button(buttons,text='重新找路线',command=self.replan).pack(side='left',padx=5)
            if i==2:
                row=tk.Frame(panel,bg=PANEL)
                row.pack(fill='x',padx=12,pady=7)
                for t,v in [('下局先手',True),('下局后手',False)]:
                    tk.Radiobutton(row,variable=self.first,value=v,text=t,command=self.render,
                                   bg=PANEL,fg=INK,selectcolor=BG).pack(side='left')
                self.mark=ttk.Button(row,text='录入上局公开卡',command=self.evidence)
                self.mark.pack(side='right')
                self.manual.append(self.mark)
            box=tk.Text(panel,wrap='word',bg=PANEL,fg=INK,relief='flat',font=('Microsoft YaHei UI',11),
                        spacing3=6,padx=14,pady=10,width=20,height=8)
            box.tag_configure('lead',foreground=MINT,font=('Microsoft YaHei UI',11,'bold'))
            box.pack(fill='both',expand=True)
            self.boxes.append(box)
        tk.Label(self,textvariable=self.msg,fg=MINT,bg=BG,anchor='w',wraplength=640,justify='left',
                 font=('Microsoft YaHei UI',10)).pack(side='bottom',before=main,fill='x',padx=14,pady=(2,6))
        self.reset()
        self.after(25,self.poll)

    def name(self,c):
        return self.names.get(str(c),{}).get('zh') or str(c)

    def reset(self):
        self.history=[]
        self.advisor.clear()
        self.game_no=0
        deck=read_ydk(self.path)
        self.game=Game(deck)
        self.label.set(self.path.stem)
        self.previous=set()
        self.undo=[]
        self.render()

    def pick(self):
        path=filedialog.askopenfilename(parent=self,filetypes=[('YGOPro 卡组','*.ydk')])
        if path:
            if not read_ydk(path)[0]:
                messagebox.showerror('卡组','没有找到主卡组',parent=self)
                return
            self.original=self.path=Path(path)
            self.reset()

    def example(self,mode):
        if mode=='restore':
            self.path=self.original
            self.reset()
            return
        runs=sorted((ROOT/'决斗精灵/runs').glob('*/verified.json'),reverse=True)
        for report in runs:
            rows=json.loads(report.read_text(encoding='utf8'))
            item=next((r for r in rows if r['mode']==mode and r['ok']),None)
            if item:break
        else:
            messagebox.showinfo('暂无教学','请先在Agent数据库 → 自动训练 → 路线求解与验证 中运行验证教学。',parent=self)
            return
        self.path=ROOT/'决斗精灵/demo.ydk'
        self.reset()
        g=self.game
        for c in item['fixedOpening']:g.take(c,True)
        if item['injected']:
            g.hand[S]-=1
            g.public.add(14558127)
            g.normal=g.blocked_search=True
            g.voice='佐士检索被灰流丽无效。'+('手里已有降临，仍可仪式召唤。' if g.hand[R] else '缺少降临，保留泡影，等待下一回合。')
        self.label.set('巳剑教学 · 已验证起手')
        self.render()

    def deal(self,n):
        self.reset()
        for c in random.sample(self.game.deck[0],min(n,len(self.game.deck[0]))):
            self.game.take(c,True)
        self.render()

    def remember(self):
        import copy
        self.undo.append(copy.deepcopy(self.game))

    def back(self):
        if self.undo:
            self.game=self.undo.pop()
            self.render()

    def change(self,n):
        if not self.list.selection():return
        c=int(self.list.selection()[0])
        g=self.game
        if (n==1 and g.pool[c]) or (n==-1 and g.hand[c]):
            self.remember()
            g.hand[c]+=n
            g.pool[c]-=n
            g.route=''
            self.render()

    def advance(self):
        if not self.relay and self.game.route and self.game.step<len(self.game.steps):
            self.remember()
            self.game.step+=1
            self.render()

    def replan(self):
        self.game.route=''
        self.game.pending=False
        self.render()

    def select(self,_):
        if self.route.get() in self.game.choices():
            self.game.choose(self.route.get())
            self.render()

    def evidence(self):
        text=simpledialog.askstring('换备练习','上局公开卡名或卡号，用逗号分隔。留空清除。',parent=self)
        if text is None:return
        lookup={v.get('zh'):int(k) for k,v in self.names.items() if k.isdecimal()}
        cards=set()
        for item in text.replace('，',',').split(','):
            item=item.strip()
            if not item:continue
            c=int(item) if item.isdecimal() else lookup.get(item)
            if not c or str(c) not in self.names:
                messagebox.showwarning('未识别卡名',item,parent=self)
                return
            cards.add(c)
        self.previous=cards
        self.render()

    def render(self):
        g=self.game
        n=g.pool.total()-g.unknown
        available=g.choices()
        if not g.route and available and (not self.relay or g.mine):
            g.choose(next(iter(available)))
        self.stat.set(f'第 {self.game_no or 1} 局     ·     回合 {g.turn}     ·     LP {g.lp}     ·     主卡组 {n if not g.error else "待核对"}     ·     已知手牌 {g.hand.total()}     ·     额外初始 {len(g.deck[1])}     ·     副卡组 {len(g.deck[2])}')
        for row in self.list.get_children():
            if int(row) not in g.pool:self.list.delete(row)
        for c,count in g.pool.items():
            lo,hi=max(0,count-g.unknown),min(count,n)
            amount='?' if g.error else str(lo) if lo==hi else f'{lo}–{hi}'
            p=f'{100*lo/n:.1f}%' if n>0 and not(g.error or g.unknown) else '—'
            values=dict(text=self.name(c),values=(amount,p))
            if self.list.exists(str(c)):self.list.item(str(c),**values)
            else:self.list.insert('','end',iid=str(c),**values)
        self.menu.configure(values=list(available))
        self.route.set(g.route or '等待匹配起手')
        self.next.configure(state='normal' if not self.relay and g.route and g.step<len(g.steps) else 'disabled')
        hand='、'.join(self.name(c) for c in g.hand.elements())
        lines=['已知手牌  '+(hand or '暂无'),'']
        if g.error:lines.append('同步异常，已暂停建议。')
        elif g.done:lines.append('本局已结束，请查看换备页。')
        elif g.route:
            if g.block:lines+=['▶ 有效果被无效，先核对资源，再重新找路线。']
            if g.steps==FULL:lines+=['推荐理由  单卡启动，保留通常召唤。']
            elif g.steps==SHORT:lines+=['推荐理由  佐士检索降临，保留其余手牌。']
            elif g.steps==SHORT[-1:]:lines+=['推荐理由  已有降临，可以跳过佐士检索。']
            else:lines+=['六武众 · 优先积累指示物，抽牌后按实际手牌调整。']
            for i,(title,*_) in enumerate(g.steps):
                lines.append(('✓  ' if i<g.step else '▶  ' if i==g.step else '    ')+str(i+1)+'  '+title)
            if g.step==len(g.steps):lines.append('✓  本路线已完成。')
        elif g.six.enabled and g.six.advice:lines+=['根据当前合法操作给出建议，等待下一次选择。']
        elif not hand and not self.relay:lines+=['▶ 抽取起手，或在左侧选择卡片加入手牌。','可选用「决斗精灵/demo.ydk」练习巳剑。']
        elif g.blocked_search:lines+=['▶ 佐士检索受阻，未找到可验证的续线。','若有无限泡影，可以考虑盖放，保留下一轮的干扰。']
        else:lines+=['暂无匹配的已收录路线。','当前支持巳剑和六武众部分起手，其他卡组可照常记牌。']
        if g.six.enabled:
            counts=g.six.summary(g.seat)
            if counts:lines.insert(1,'武士道指示物  '+counts)
            if g.six.advice and not g.error:lines.insert(0,'▶ Bot 建议  '+g.six.advice)
        info=[g.tip or '当前没有匹配的关键响应窗口。','','对手本局曾公开的卡','、'.join(map(self.name,sorted(g.public))) or '暂未记录']
        if g.public.intersection({63977008,53855409}):info.append('留意墓地苏生，优先判断能否阻断同调素材。')
        if g.public.intersection({S,H,M,R}):info.append('留意仪式展开，若对方已公开降临，单纯阻止检索可能不够。')
        plan=swap(g.deck,self.previous,self.first.get())
        side=['上局公开证据  '+('、'.join(map(self.name,sorted(self.previous))) or '暂无'),'']
        if isinstance(plan,str):side.append(plan)
        else:
            i,o,why=plan
            side += ['▶ 换入  '+self.name(i)+' ×1','换出  '+self.name(o)+' ×1',why,'只作建议，请在客户端手动更换。']
        side+=['','副卡组','、'.join(self.name(c) for c in g.deck[2]) or '无']
        for box,content in zip(self.boxes,(lines,info,side)):
            box.configure(state='normal')
            box.delete('1.0','end')
            for line in content:box.insert('end',line+'\n','lead' if line.startswith(('▶','✓')) else ())
            box.configure(state='disabled')
        self.msg.set(g.error or g.tip or (g.voice if self.cheer.get() else '') or ('练习模式  ·  手动确认仅推进教学步骤，不模拟卡效。' if not self.relay else '只读模式  ·  由玩家在游戏内操作，提示仅供参考。'))

        if self.sidebar and self.sidebar.winfo_exists():
            self.sidebar.refresh()

    def copy(self,value):
        self.clipboard_clear()
        self.clipboard_append(value)
        self.status.set('已复制 '+value+'，请粘贴到游戏的对应输入框。')

    def show_bar(self):
        from spirit_sidebar import Sidebar
        if not self.sidebar or not self.sidebar.winfo_exists():
            self.sidebar=Sidebar(self)
        self.sidebar.show()

    def connect(self):
        if self.relay:
            if self.relay.connected:
                self.status.set('请先在游戏内退出房间，避免中断对局。')
            else:self.relay.sock.close()
            return
        try:
            host=self.address.get().strip()
            port=int(self.local.get())
            target=int(self.remote.get())
            if not host or any(c in host for c in '/: ') or not 0<target<65536 or not 0<port<65536:
                raise ValueError('请填写服务器 IP 或域名，并将两个端口分别填入 1 至 65535 的数字。')
            if port==target and host.lower() in ('127.0.0.1','localhost','0.0.0.0'):
                raise ValueError('本机服务器端口和同步端口不能相同。')
            self.relay=Relay(port,(host,target),lambda *e:self.postbox.put(e))
        except (ValueError,OSError) as e:
            self.status.set('无法开始同步 · '+str(e))
            return
        from paths import set_value
        set_value('spirit_connection',dict(host=host,port=str(target),local=str(port),edge=self.edge.get()))
        for e in self.inputs:e.configure(state='readonly')
        self.show_bar()
        self.sidebar.switch(0)
        self.path=self.original
        self.history=[]
        self.game_no=0
        self.deck=None
        self.reset()
        self.status.set(f'同步就绪 · 本地端口 {port}' if getattr(self,'homepage',False) else f'请在游戏内连接 127.0.0.1:{port}')
        for b in self.manual:b.configure(state='disabled')
        self.live.configure(text='停止同步')

    def poll(self):
        dirty=False
        while not self.postbox.empty():
            kind,data=self.postbox.get()
            if kind!='game' or data[0] not in (1,6):self.advisor.clear()
            dirty=True
            try:
                if kind=='status':
                    self.status.set(data)
                    self.live.configure(text='连接中')
                elif kind=='end':
                    self.game.tip=self.game.analysis=''
                    self.relay=None
                    if not self.status.get().startswith('['):
                        self.status.set('连接结束 · 可重新练习')
                    else:self.status.set(self.status.get())
                    self.live.configure(text='开始同步')
                    for e in self.inputs:e.configure(state='normal')
                    for b in self.manual:b.configure(state='normal')
                elif kind=='deck':
                    from proxy_server import split_client_deck
                    self.deck=None
                    self.deck=split_client_deck(data)
                elif kind=='response':
                    self.game.tip=self.game.analysis=''
                    self.game.six.advice=self.game.six.reason=''
                elif kind=='side':
                    self.previous=set(self.game.public)
                    self.tabs.select(2)
                    if self.sidebar and self.sidebar.winfo_exists():self.sidebar.buddy.select(3)
                elif kind=='game':
                    m,b=data[0],data[1:]
                    if m==4:
                        if self.game_no:self.history.append(set(self.game.public))
                        self.game_no+=1
                        self.game=Game(self.deck or read_ydk(self.path))
                        self.previous=self.history[-1] if self.history else set()
                        self.tabs.select(0)
                        if self.sidebar and self.sidebar.winfo_exists():self.sidebar.page=0
                        self.game.card_name=self.name
                        self.game.start(b)
                        if self.game.error:
                            self.status.set(self.game.error)
                        else:
                            self.label.set('本局实际提交卡组' if self.deck else '使用首页卡组')
                            self.status.set('对局中 · 只读辅助')
                    else:
                        self.game.event(m,b)
                        if self.ai_enabled.get() and m in (11,12,16):
                            from spirit_advisor import snapshot
                            try:self.advisor.submit(snapshot(self.game,m,b,self.name))
                            except Exception:self.advisor.clear()
                        if m==5:self.previous=set(self.game.public)
                        if m in (40,90) and self.game.mine and not self.game.route and self.game.choices():
                            self.game.choose(next(iter(self.game.choices())))
            except Exception:
                self.game.error='无法确认协议或卡组，已暂停建议'
        if self.ai_enabled.get() and self.advisor.poll():dirty=True
        if dirty:self.render()
        self.after(25,self.poll)

    def close(self):
        self.place_forget()
