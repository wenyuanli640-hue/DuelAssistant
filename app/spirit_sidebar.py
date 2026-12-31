"""Compact read-only overlay. Uses window rectangles, never reads game memory."""
import ctypes as ct
from ctypes import wintypes as w
from duel_theme import PALETTES,LINES
import os
import tkinter as tk

BG='#0d1e31'
PANEL='#193650'
WHITE='#eef7ff'
MINT='#68e8cd'
MUTED='#9cbbd4'
WIDTH=226


def dock(rect,work,edge,height,width=WIDTH):
    l,t,r,b=rect
    x0,y0,x1,y1=work
    h=min(height,max(260,b-t),y1-y0)
    right,left=r+4,l-width-4
    order=(right,left) if edge=='靠右' else (left,right)
    fallback=r-width-6 if edge=='靠右' else l+6
    x=next((v for v in order if x0<=v<=x1-width),fallback)
    return max(x0,min(x1-width,x)),max(y0,min(y1-h,t)),h


def game_window(client_pid=None):
    if os.name!='nt':return None
    u,k=ct.windll.user32,ct.windll.kernel32
    k.OpenProcess.restype=w.HANDLE
    u.MonitorFromWindow.restype=w.HANDLE
    found=[]
    class Monitor(ct.Structure):
        _fields_=[('size',w.DWORD),('rect',w.RECT),('work',w.RECT),('flags',w.DWORD)]
    @ct.WINFUNCTYPE(w.BOOL,w.HWND,w.LPARAM)
    def check(hwnd,_):
        hwnd=w.HWND(hwnd)
        if not u.IsWindowVisible(hwnd):return True
        pid=w.DWORD()
        u.GetWindowThreadProcessId(hwnd,ct.byref(pid))
        if pid.value==os.getpid() or (client_pid and pid.value!=client_pid):return True
        proc=k.OpenProcess(0x1000,False,pid.value)
        if not proc:return True
        try:
            size=w.DWORD(1024)
            path=ct.create_unicode_buffer(1024)
            if not k.QueryFullProcessImageNameW(w.HANDLE(proc),0,path,ct.byref(size)):return True
            if os.path.basename(path.value).lower() not in ('ygopro.exe','ygopro_gui.exe','ygopro人工.exe','ygopro2.exe','edopro.exe','mdpro3.exe'):return True
        finally:k.CloseHandle(w.HANDLE(proc))
        if u.IsIconic(hwnd):
            found.append(False)
            return True
        rect=w.RECT()
        if not u.GetWindowRect(hwnd,ct.byref(rect)) or rect.right-rect.left<420:return True
        info=Monitor()
        info.size=ct.sizeof(info)
        if not u.GetMonitorInfoW(w.HANDLE(u.MonitorFromWindow(hwnd,2)),ct.byref(info)):return True
        def coords(v):return (v.left,v.top,v.right,v.bottom)
        found.insert(0,(coords(rect),coords(info.work)))
        return False
    u.EnumWindows(check,0)
    return found[0] if found else None


class Sidebar(tk.Toplevel):
    def __init__(self,app):
        super().__init__(app.master)
        self.app=app
        self.withdraw()
        self.overrideredirect(True)
        self.configure(bg='#42708a',padx=1,pady=1)
        self.attributes('-alpha',.96)
        self.window_bounds=None
        self.client_pid=None
        self.enabled=False
        self.small=False
        self.minimized=False
        self.page=0
        self.height=550
        self.last=None
        self.geometry(f'{WIDTH}x550+{max(0,self.winfo_screenwidth()-WIDTH-14)}+60')
        self.content=tk.Frame(self,bg=BG)
        self.content.pack(fill='both',expand=True)
        def label(color,sz,bold=False):
            x=tk.Label(self.content,bg=BG,fg=color,justify='left',anchor='w',wraplength=WIDTH-22,
                       font=('Microsoft YaHei UI',sz,'bold' if bold else 'normal'),padx=8,pady=4)
            x.pack(fill='x')
            return x
        self.stats=label(MUTED,9)
        row=tk.Frame(self.content,bg=PANEL)
        row.pack(fill='x',pady=(4,1))
        self.tabs={}
        for i,name in [(0,'剩余'),(4,'对手'),(5,'历史')]:
            item=tk.Label(row,text=name,bg=PANEL,fg=MUTED,font=('Microsoft YaHei UI',9),pady=5,cursor='hand2')
            item.pack(side='left',expand=True,fill='x')
            item.bind('<Button-1>',lambda e,n=i:self.switch(n))
            self.tabs[i]=item
        self.stats.bind('<ButtonPress-1>',self.grab_pos)
        self.stats.bind('<B1-Motion>',self.drag)
        self.stats.configure(cursor='fleur')
        self.body=tk.Text(self.content,wrap='char',bg=BG,fg=WHITE,relief='flat',borderwidth=0,
                          font=('Microsoft YaHei UI',9),padx=8,pady=4,spacing3=4,
                          tabs=(WIDTH-32,'right'),cursor='arrow',highlightthickness=0)
        self.body.pack(fill='both',expand=True)
        self.body.tag_configure('next',foreground=MINT)
        self.body.tag_configure('low',foreground='#7693ac')
        self.buddy=Buddy(self)
        self.protocol('WM_DELETE_WINDOW',self.hide)
        self.after(150,self.follow)

    def home(self):
        root=self.app.winfo_toplevel()
        root.deiconify()
        root.lift()
        if getattr(self.app,'homepage',False):return
        self.app.place(x=0,y=0,relwidth=1,relheight=1)
        self.app.lift()

    def switch(self,i):
        if i in (1,2,3):
            self.buddy.select(i)
            return
        self.page=i
        self.body.yview_moveto(0)
        self.refresh()

    def choose_route(self,title):
        game=self.app.game
        if title in game.six.plans and not game.normal and not game.step:
            game.choose(title)
            self.app.render()
            self.switch(1)

    def grab_pos(self,e):
        self.origin=e.x_root-self.winfo_x(),e.y_root-self.winfo_y()

    def drag(self,e):
        self.app.edge.set('自由')
        self.move(e.x_root-self.origin[0],e.y_root-self.origin[1],self.height)

    def move(self,x,y,h):

        if (x,y,h)==self.last:return
        self.last=(x,y,h)
        if os.name=='nt':
            u=ct.windll.user32
            u.GetParent.restype=w.HWND
            hwnd=u.GetParent(w.HWND(self.winfo_id())) or self.winfo_id()
            self.geometry(f'{WIDTH}x{h}')
            self.update_idletasks()
            u.SetWindowPos(w.HWND(hwnd),None,int(x),int(y),WIDTH,int(h),0x14)
        else:self.geometry(f'{WIDTH}x{h}+{x}+{y}')

    def fold(self):
        self.small=not self.small
        self.buddy.tabs[2].configure(text='展开卡表' if self.small else '收起卡表')
        if self.small:self.withdraw()
        else:
            self.deiconify()
            self.refresh()

    def hide(self):
        self.enabled=False
        self.buddy.withdraw()
        self.withdraw()

    def show(self):
        self.enabled=True
        self.minimized=False
        self.last=None
        if not self.small:self.deiconify()
        self.refresh()
        self.buddy.lift()

    def follow(self):
        try:
            if not self.enabled:return
            edge=self.app.edge.get()
            self.minimized=False
            self.window_bounds=None
            if edge=='自由':
                if not self.small and self.state()=='withdrawn':self.deiconify()
                return
            window=game_window(self.client_pid)
            if window is False:
                self.minimized=True
                self.buddy.withdraw()
                self.withdraw()
                self.last=None
                return
            if not self.small and self.state()=='withdrawn':self.deiconify()
            if window:
                self.window_bounds=window
                self.move(*dock(*window,edge,self.height))
        finally:
            self.buddy.position()
            self.after(550,self.follow)

    def refresh(self):
        a=self.app
        g=a.game
        self.attributes('-topmost',a.pin.get())
        total=g.pool.total()-g.unknown
        header='剩余  '+('？' if g.error else str(total))+' 张    ·    数量 / 下抽'
        self.stats.configure(text={4:'对手  ·  本局可见信息',5:'历史  ·  本场对手公开卡'}.get(self.page,header))
        self.buddy.refresh()
        for i,tab in self.tabs.items():
            p=self.buddy.palette
            tab.configure(fg=p.accent if i==self.page else WHITE,bg=p.active if i==self.page else p.panel)
        pos=self.body.yview()[0]
        self.body.configure(state='normal')
        self.body.delete('1.0','end')
        if self.page==0:
            top=g.memory.top.get(0)
            if g.error:self.body.insert('end',g.error)
            else:
                for c,count in sorted(g.pool.items(),key=lambda pair:pair[0]!=top):
                    if not count:continue
                    n=str(count) if not g.unknown else f'{max(0,count-g.unknown)}–{min(total,count)}'
                    chance='—'
                    if top:chance='100%' if c==top else '0%'
                    elif total and not g.unknown:
                        known=list(g.memory.top.values())
                        if len(known)<total:chance=f'{100*(count-known.count(c))/(total-len(known)):.1f}%'
                    self.body.insert('end',f'{a.name(c)}\t{n}  {chance}\n','next' if c==top else ())
        elif self.page==4:
            rows=list(g.memory.lines(a.name))
            if not rows:self.body.insert('end','暂无已确认记录')
            for where,name in rows:
                self.body.insert('end',where+'\n','next')
                self.body.insert('end',name+'\n')
        elif self.page==5:
            if not a.history:self.body.insert('end','第二局起可查看上局公开卡')
            for number,cards in enumerate(a.history,1):
                self.body.insert('end',f'第 {number} 局 · {len(cards)} 种\n','next')
                for name in sorted(map(a.name,cards)):self.body.insert('end',name+'\n')
        self.body.configure(state='disabled')
        self.body.yview_moveto(pos)


class Buddy(tk.Toplevel):
    def __init__(self,bar):
        from pathlib import Path
        super().__init__(bar)
        self.withdraw()
        self.bar=bar
        self.free=False
        self.page=1
        self.previous=None
        self.overrideredirect(True)
        key='#010203'
        self.configure(bg=key)
        if os.name=='nt':self.attributes('-transparentcolor',key)
        self.geometry('294x388')
        canvas=tk.Canvas(self,bg=key,highlightthickness=0)
        canvas.pack(fill='both',expand=True)
        paper='#eff8ff'
        self.canvas=canvas
        self.right=False
        from PIL import Image,ImageTk
        self.sprite=canvas.create_image(0,196,anchor='sw')
        # One continuous bubble boundary, including the pointer.
        self.bubble=canvas.create_polygon(0,0,1,1,2,2,fill=paper,outline='#52c9dc',width=2)
        canvas.bind('<ButtonPress-1>',self.grab)
        canvas.bind('<B1-Motion>',self.drag)
        head=tk.Frame(canvas,bg=paper)
        head.place(x=12,y=202,width=270,height=27)
        name=tk.Label(head,text='布鲁诺',font=('Microsoft YaHei UI',10,'bold'),fg='#1659a7',bg=paper,cursor='fleur')
        name.pack(side='left')
        name.bind('<ButtonPress-1>',self.grab)
        name.bind('<B1-Motion>',self.drag)
        self.tabs={}
        self.align=tk.Label(head,bg='#d2ebff',fg='#12578b',font=('Microsoft YaHei UI',9),cursor='hand2')
        self.align.pack(side='left',padx=2)
        self.align.bind('<Button-1>',self.align_art)
        self.name_label=name
        for n,title in [(1,'展开'),(2,'收起卡表'),(3,'换备'),(0,'×')]:
            tab=tk.Label(head,text=title,font=('Microsoft YaHei UI',9),fg=PANEL,bg=paper,cursor='hand2',padx=2)
            tab.pack(side='left',expand=True)
            tab.bind('<Button-1>',lambda e,i=n:bar.fold() if i==2 else self.select(i) if i else bar.hide())
            self.tabs[n]=tab
        self.menu=tk.Menubutton(canvas,bg='#d2ebff',fg='#12578b',relief='flat',anchor='w',font=('Microsoft YaHei UI',9))
        self.routes=tk.Menu(self.menu,tearoff=False)
        self.menu.configure(menu=self.routes)
        self.body=tk.Text(canvas,bg=paper,fg=PANEL,wrap='char',borderwidth=0,highlightthickness=0,
                          font=('Microsoft YaHei UI',10),spacing3=4,cursor='arrow')
        self.body.tag_configure('lead',foreground='#006b70',font=('Microsoft YaHei UI',10,'bold'))
        self.load_art()

    def load_art(self):
        from pathlib import Path
        from PIL import Image,ImageTk
        skin=getattr(self.bar.app.winfo_toplevel(),'duel_skin','5D’s')
        base=Path(__file__).parent
        self.plain=getattr(self.bar.app.winfo_toplevel(),'plain_ui',False)
        self.height=194 if self.plain else 388
        self.geometry(f'294x{self.height}')
        self.name_label.master.place_configure(y=8 if self.plain else 202)
        self.canvas.itemconfigure(self.sprite,state='hidden' if self.plain else 'normal')
        if self.plain:
            name='决斗助手'
            self.align.pack_forget()
        else:
            if not self.align.winfo_manager():self.align.pack(side='left',before=self.tabs[1])
            if skin=='5D’s':
                name='布鲁诺'
                with Image.open(base/'ui/bruno.png') as source:
                    im=source.convert('RGBA').crop((0,0,source.width,round(source.height*.79)))
            else:
                i=('DM','GX','ZEXAL','VRAINS').index(skin)
                name=('阿图姆','尤贝尔','星光体','AI酱')[i]
                sheet='spirits_original.png' if skin in ('GX','ZEXAL') else 'spirits.png'
                with Image.open(base/'ui_assets'/sheet) as source:
                    w,h=source.width//2,source.height//2
                    x,y=i%2*w,i//2*h
                    im=source.convert('RGBA').crop((x,y,x+w,y+h-9))
            im.thumbnail((180,196),Image.Resampling.LANCZOS)
            mask=im.getchannel('A').point(lambda a:255 if a>=135 else 0)
            im.putalpha(mask)
            self.art=ImageTk.PhotoImage(im.crop(mask.getbbox()),master=self)
            self.canvas.itemconfigure(self.sprite,image=self.art)
        self.lines=LINES[skin]
        p=self.palette=PALETTES[skin]
        self.canvas.itemconfigure(self.bubble,fill=p.paper,outline=p.accent)
        self.name_label.master.configure(bg=p.paper)
        self.name_label.configure(text=name,bg=p.paper,fg=p.lead)
        self.align.configure(bg=p.panel,fg=WHITE)
        self.menu.configure(bg=p.panel,fg=WHITE,activebackground=p.active,activeforeground=WHITE)
        self.routes.configure(bg=p.panel,fg=WHITE,activebackground=p.active,activeforeground=WHITE)
        self.body.configure(bg=p.paper,fg=p.ink)
        self.body.tag_configure('lead',foreground=p.lead)
        self.body.tag_configure('voice',foreground=p.lead)
        bar=self.bar
        bar.configure(bg=p.active)
        bar.content.configure(bg=p.base)
        bar.body.configure(bg=p.input,fg=WHITE)
        bar.stats.configure(bg=p.base,fg=p.accent)
        bar.body.tag_configure('next',foreground=p.accent)
        self.previous=None
        if self.plain:
            self.canvas.coords(self.bubble,1,1,293,1,293,193,1,193)
        else:self.align_art()

    def align_art(self,event=None):
        if event is not None:self.right=not self.right
        x=294-self.art.width() if self.right else 0
        self.canvas.coords(self.sprite,x,196)
        mid=x+self.art.width()//2
        self.canvas.coords(self.bubble,1,206,4,199,10,196,mid-12,196,mid,184,mid+12,196,
                           284,196,290,199,293,206,293,377,290,384,284,387,
                           10,387,4,384,1,377)
        self.align.configure(text='右齐 ⇄' if self.right else '左齐 ⇄')

    def grab(self,e):
        self.offset=e.x_root-self.winfo_x(),e.y_root-self.winfo_y()

    def drag(self,e):
        self.free=True
        self.geometry(f'+{e.x_root-self.offset[0]}+{e.y_root-self.offset[1]}')

    def position(self):
        b=self.bar
        if not b.enabled or b.minimized:
            self.withdraw()
            return
        if not self.free:
            x,y=(b.last[:2] if b.last else (b.winfo_x(),b.winfo_y()))
            target=x-302 if x>=302 else x+WIDTH+8
            top,bottom=0,b.winfo_screenheight()
            if b.window_bounds:
                (left,_,right,_),(start,top,end,bottom)=b.window_bounds
                # Prefer a free margin on either side of the client.
                for candidate in (x+WIDTH+8,x-302,left-302,right+8):
                    if (start<=candidate<=end-294
                            and (candidate+294<=left or candidate>=right)
                            and (candidate+294<=x or candidate>=x+WIDTH)):
                        target=candidate
                        break
                else:
                    target=x-302 if x>=right else x+WIDTH+8
                target=max(start,min(end-294,target))
            y=max(top,min(bottom-self.height,y+b.winfo_height()-self.height))
            self.geometry(f'+{target}+{y}')
        if self.state()=='withdrawn':self.deiconify()

    def select(self,page):
        self.page=page
        self.previous=None
        self.refresh()

    def refresh(self):
        a=self.bar.app
        g=a.game
        self.attributes('-topmost',a.pin.get())
        self.position()
        voice=self.lines[g.voice_id] if getattr(g,'voice_id',None) else g.voice
        event=(g.done,g.tip,voice if not self.plain and a.cheer.get() and not g.tip else '')
        if getattr(self,'event',None)!=event:
            self.event=event
            self.page=3 if g.done else 1
        if g.tip:self.page=1
        self.tabs[1].configure(text='响应' if g.tip else '展开')
        for n,t in self.tabs.items():
            t.configure(bg=self.palette.active if n==self.page else self.palette.paper,fg=WHITE if n==self.page else self.palette.ink)
        choose=not g.tip and self.page==1 and g.six_route and len(g.six.plans)>1 and not (g.step or g.normal or g.done)
        if choose:
            self.menu.configure(text=g.route+'  ▾')
            self.routes.delete(0,'end')
            for title in g.six.plans:
                self.routes.add_command(label=title,command=lambda t=title:self.bar.choose_route(t))
            self.menu.place(x=14,y=38 if self.plain else 232,width=265,height=24)
        else:self.menu.place_forget()
        top=66 if choose else 41
        self.body.place(x=15,y=top if self.plain else 194+top,width=264,height=181-top)
        details=a.boxes[self.page-1].get('1.0','end-1c').strip()
        lead=g.error or g.tip or ('受到干扰，先核对资源。' if g.block else '')
        if not lead and self.page==1:
            if g.six.advice and not g.done:
                lead=('建议：' if self.plain else self.lines[7])+g.six.advice
                if g.six.reason:lead+='\n'+g.six.reason
            elif g.route and g.step<len(g.steps):
                lead=f'{g.step+1}/{len(g.steps)}  '+g.steps[g.step][0]
            elif g.route:lead='✓  路线完成' if self.plain else '✓  '+self.lines[6]
            elif not g.hand.total():
                lead='等待起手' if self.plain else self.lines[0]
                if not a.relay:details='在启动器选好卡组，点击「开始同步」就能出发。'
        if g.tip:details=g.analysis
        if self.page==1 and a.advisor.text and a.ai_enabled.get():
            details=a.advisor.text+'\n'+details
        if g.error:details=''
        if lead and details.startswith(lead):details=details[len(lead):].lstrip()
        value=(self.page,event[2],lead,details)
        if value==self.previous:return
        self.previous=value
        self.body.configure(state='normal')
        self.body.delete('1.0','end')
        for line,style in [(event[2],'voice'),(lead,'lead'),(details,'')]:
            if line:self.body.insert('end',line+'\n',style)
        self.body.configure(state='disabled')
        self.body.yview_moveto(0)
