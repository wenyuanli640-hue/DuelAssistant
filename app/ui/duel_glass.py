"""5D's console. Cache the illustration and glass surfaces across status changes."""
from pathlib import Path
import tkinter as tk
from tkinter import ttk
from tkinter.font import Font
from PIL import Image, ImageDraw, ImageTk, ImageFilter

ASSETS = Path(__file__).resolve().parents[1] / 'ui_assets'
FONT = 'Microsoft YaHei UI'
HEADER_EDGES = (975, 1260, 1438)


class Console(tk.Canvas):
    def __init__(self, app, bots):
        self.art = Image.open(ASSETS / 'duel.png')
        self.cover = Image.open(ASSETS / 'cover.jpg')
        super().__init__(app.root, bg='#145584', highlightthickness=0, takefocus=True)
        self.app, self.bots = app, bots
        self.pending = self.resize_job = self.focus_idx = None
        self.size = None
        self.actions = []
        self.fonts = {}
        self.fields=[tk.Entry(self,textvariable=v,bg='#12385b',fg='white',insertbackground='white',
                              readonlybackground='#12385b',relief='flat',font=('Consolas',11))
                     for v in (app.sp_host,app.sp_port,app.sp_local,app.nickname,app.room_pass)]
        self.fields[-1].configure(show="•")
        for v in (app.sp_edge,app.sp_pin,app.sp_cheer,app.sp_ai,app.auto_join,app.sp_local):
            v.trace_add('write',self.invalidate)
        for var in (app.deck, app.bot, app.env_text, app.check_text, app.host, app.port,
                    app.mode, app.status, app.ai, app.manual, app.room_text, app.local_port):
            var.trace_add('write', self.invalidate)
        self.bind('<Configure>', self.resize)
        self.bind('<Map>', self.invalidate)
        self.bind('<Button-1>', self.click)
        self.bind('<Motion>', self.hover)
        self.bind('<Tab>', lambda e: self.cycle(1))
        self.bind('<Shift-Tab>', lambda e: self.cycle(-1))
        self.bind('<Return>', self.invoke)
        self.bind('<space>', self.invoke)

    def resize(self, event):
        if self.resize_job:
            self.after_cancel(self.resize_job)
        self.resize_job = self.after(55, self.invalidate)

    def invalidate(self, *_):
        if not self.pending:
            self.pending = self.after_idle(self.render)

    def hit(self, event):
        x,y = event.x/self.sx, event.y/self.sy
        for i,(box,_) in enumerate(self.actions):
            l,t,r,b = box
            if l <= x <= r and t <= y <= b:
                return i

    def hover(self, event):
        if self.actions:
            self.configure(cursor='hand2' if self.hit(event) is not None else '')

    def click(self, event):
        if self.actions:
            self.focus_set()
            self.focus_idx = self.hit(event)
            self.invoke(event)
            self.focus_idx = None
            self.invalidate()

    def cycle(self, step):
        if self.actions:
            i = self.focus_idx if self.focus_idx is not None else (-1 if step>0 else 0)
            self.focus_idx = (i+step)%len(self.actions)
            self.invalidate()
        return 'break'

    def invoke(self, event):
        if self.focus_idx is not None and self.focus_idx < len(self.actions):
            self.actions[self.focus_idx][1]()
        return 'break'

    def background(self, w, h):
        # Render just the art viewport of the approved mockup, without its controls.
        img = Image.new('RGB', (1448,1086), '#10456f')
        img.paste(self.art.crop((0,86,632,971)), (0,86))
        d = ImageDraw.Draw(img)
        # A single diffuse reflection map shared by the glass layers.
        reflections = Image.new('RGB', (724,543), '#146298')
        light = ImageDraw.Draw(reflections)
        for x,y,r,col in [(350,60,135,'#76cfff'),(470,230,140,'#033568'),
                          (714,310,84,'#12acdb'),(459,486,108,'#40d6fb'),
                          (92,531,160,'#64bbef'),(683,475,71,'#6ae7fc')]:
            light.ellipse((x-r,y-r,x+r,y+r),fill=col)
        reflections = reflections.filter(ImageFilter.GaussianBlur(58))
        light = ImageDraw.Draw(reflections)
        for x,thickness in [(302,7),(353,25),(611,10),(638,4),(867,34),(938,5)]:
            light.polygon([(x,0),(x+thickness,0),(x-600+thickness,543),(x-600,543)],fill='#a0e5ff')
        reflections = reflections.filter(ImageFilter.GaussianBlur(10)).resize(img.size)
        def panel(box, top, bottom, radius=28, outline='#a8e4ff', shine=30):
            x,y,r,b = box
            width,height = r-x,b-y
            strip = Image.new('RGB',(1,height))
            for j in range(height):
                t = j/height
                edge = shine*((1-t)**11 + t**13)
                strip.putpixel((0,j),tuple(min(255,int(a+(z-a)*t+edge)) for a,z in zip(top,bottom)))
            mask = Image.new('L',(width,height))
            ImageDraw.Draw(mask).rounded_rectangle((0,0,width-1,height-1),radius,fill=255)
            surface = strip.resize((width,height))
            if top[0]>10:
                surface = Image.blend(surface, reflections.crop(box), .49 if shine>=55 else .32)
            # Inner bevel with a narrow white rim fading into the tinted glass.
            inner = Image.new('L',mask.size,0)
            ImageDraw.Draw(inner).rounded_rectangle((4,4,width-5,height-5),max(1,radius-4),fill=255)
            inner = inner.filter(ImageFilter.GaussianBlur(10 if shine>=55 else 5))
            surface = Image.composite(surface,Image.blend(surface,Image.new('RGB',mask.size,'#bcf5ff'),
                                      .58 if shine>=55 else .27),inner)
            img.paste(surface,(x,y),mask)
            d.rounded_rectangle((x,y,r-1,b-1),radius,outline=outline,width=2)
        for box in [(0,0,1448,86),(632,86,1448,971),(0,971,1448,1086)]:
            img.paste(reflections.crop(box),box)
        panel((9,7,1439,84),(43,128,188),(20,77,129),37)
        panel((633,109,1436,946),(47,123,174),(23,82,126),46,shine=55)
        for box in [(670,140,1400,211),(661,232,1412,336),(661,351,1412,414),
                    (661,437,1412,534),(661,684,1412,751)]:
            panel(box,(33,91,143),(27,78,122),min(34,(box[3]-box[1])//2),shine=20)
        panel((1164,454,1393,519),(6,171,182),(0,99,126),32,'#e4ffff',65)
        halo = Image.new('L',img.size,0)
        ImageDraw.Draw(halo).rounded_rectangle((710,787,1374,897),55,fill=155)
        img.paste('#00e9ec',(0,0,1448,1086),halo.filter(ImageFilter.GaussianBlur(20)))
        panel((720,793,1364,891),(4,187,188),(0,101,121),49,'#ecffff',75)
        panel((10,974,1438,1073),(39,118,176),(18,77,124),42)
        # Directional highlights along the polished edges.
        for x,y,length in [(80,9,480),(856,9,410),(761,111,551),(735,439,525),
                           (757,795,563),(98,976,670),(1200,456,150)]:
            for k in range(length):
                t=1-abs(2*k/length-1)
                d.line((x+k,y,x+k,y+1),fill=(int(120+135*t),int(203+52*t),255))
        for x in HEADER_EDGES[:-1]:
            d.line((x,24,x,67),fill='#8bbfdf',width=2)
        d.line((690,613,1385,613),fill='#78adcf',width=2)
        skin=self.app.skin
        from duel_theme import PALETTES
        for entry in self.fields:
            entry.configure(bg=PALETTES[skin].input,readonlybackground=PALETTES[skin].input)
        if skin!='5D’s':
            from PIL import ImageOps
            palette={'DM':('#231008','#995521','#ffdf83'),'GX':('#260516','#aa2031','#ffb298'),
                     'ZEXAL':('#02020c','#252449','#9aaaff'),'VRAINS':('#010724','#072369','#00ebff')}
            dark,mid,bright=palette[skin]
            img=ImageOps.colorize(img.convert('L'),dark,bright,mid,midpoint=110)
            d=ImageDraw.Draw(img)
            if skin=='ZEXAL':
                import random
                rng=random.Random(39)
                for _ in range(460):
                    d.point((rng.randrange(634,1445),rng.randrange(90,970)),fill='#bed2ff')
            if skin=='VRAINS':
                for x in range(648,1430,32):
                    d.line([(x,955),(x,942),(x+12,930),(x+12,921)],fill='#11aee9',width=2)
                    d.ellipse((x+9,916,x+15,922),fill='#72eaff')
            with Image.open(ASSETS/({'VRAINS':'vrains.png','ZEXAL':'zexal.png'}.get(skin,'posters.png'))) as sheet:
                if skin in ('ZEXAL','VRAINS'):poster=sheet
                else:
                    i=('DM','GX','VRAINS').index(skin)
                    w3=sheet.width//3
                    poster=sheet.crop((i*w3+2,0,(i+1)*w3-2,sheet.height))
                poster=poster.copy()
        icon=self.cover.resize((40,59)).convert('RGBA').rotate(-12,resample=Image.Resampling.BICUBIC,expand=True)
        img.paste(icon,(59,12),icon)
        active = img.crop((720,793,1364,891)).convert('RGBA')
        clip = Image.new('L',active.size)
        ImageDraw.Draw(clip).rounded_rectangle((0,0,643,97),49,fill=255)
        active.putalpha(clip)
        self.active = ImageTk.PhotoImage(active.resize((round(236*self.sx),round(63*self.sy)),Image.Resampling.LANCZOS))
        surface=img.resize((w,h),Image.Resampling.LANCZOS)
        if skin!='5D’s':
            top,bottom=round(86*self.sy),round(971*self.sy)
            size=(round(632*self.sx),bottom-top)
            # The expanded posters match the standard frame. On unusually wide
            # or tall windows extend the margins without cutting off the artwork.
            fitted=ImageOps.contain(poster,size,method=Image.Resampling.LANCZOS)
            dx,dy=size[0]-fitted.width,size[1]-fitted.height
            if max(dx,dy)>4:
                backing=ImageOps.fit(poster,size).filter(ImageFilter.GaussianBlur(16))
                backing.paste(fitted,(dx//2,dy//2))
            else:
                backing=ImageOps.fit(poster,size,method=Image.Resampling.LANCZOS,centering=(.5,0))
            surface.paste(backing,(0,top))
        self.photo = ImageTk.PhotoImage(surface)
        self.create_image(0,0,image=self.photo,anchor='nw',tags='bg')

    def text(self,x,y,value,size,width,center=False,color='white',bold=True):
        key = (max(12,round(size*min(self.sx,self.sy))),bold)
        if key not in self.fonts:
            self.fonts[key] = Font(self,family=FONT,size=-key[0],weight='bold' if bold else 'normal')
        font=self.fonts[key]
        value=str(value).replace('\n',' ')
        if font.measure(value)>width*self.sx:
            lo,hi=0,len(value)
            while hi-lo>1:
                k=(lo+hi)//2
                if font.measure(value[:k]+'…') <= width*self.sx:
                    lo=k
                else:
                    hi=k
            value=value[:lo]+'…'
        self.create_text(x*self.sx,y*self.sy,text=value,anchor='center' if center else 'w',
                         fill=color,font=font,tags='ui')

    def pill(self,box,fill):
        l,t,r,b=self.coords_box(box)
        rad=min((b-t)/2,(r-l)/2)
        for x in (l,r-2*rad):
            self.create_oval(x,t,x+rad*2,b,fill=fill,outline='',tags='ui')
        self.create_rectangle(l+rad,t,r-rad,b,fill=fill,outline='',tags='ui')

    def coords_box(self,box):
        l,t,r,b=box
        return l*self.sx,t*self.sy,r*self.sx,b*self.sy

    def render(self):
        self.pending=None
        if not self.winfo_ismapped() or self.winfo_width()<10 or self.winfo_height()<10:
            return
        a=self.app
        w,h=self.winfo_width(),self.winfo_height()
        self.sx,self.sy=w/1448,h/1086
        if self.size!=(w,h):
            self.size=w,h
            self.delete('bg')
            self.fonts.clear()
            self.background(w,h)
        self.delete('ui')
        self.actions=[]
        def button(box,fn):
            self.actions.append((box,fn))
        text=self.text
        text(135,44,'决斗助手',42,245)
        text(398,45,'●  '+a.status.get(),23,375,color='#ceffea')
        entries = [('Agent数据库',a.open_bot_manager),('设置',a.open_settings)]
        for l,r,(label,fn) in zip(HEADER_EDGES,HEADER_EDGES[1:],entries):
            text((l+r)//2,44,label,28,r-l-12,True)
            button((l,9,r-1,83),fn)
        for x,label,mode in [(795,'决斗精灵','spirit'),(1035,'本地代理','proxy'),(1275,'模拟对手','opponent')]:
            if a.mode.get()==mode:
                self.create_image(x*self.sx,175*self.sy,image=self.active,tags='ui')
            text(x,175,label,30,230,True)
            if not a.session and not a.sp_active():
                button((x-119,141,x+119,210),lambda m=mode:self.mode(m))
        note=a.check_text.get()
        for i in range(3):
            x,y=690+i*12,260-i*4
            self.create_rectangle(*self.coords_box((x,y,x+34,y+48)),outline='#dffaff',
                                  fill='#1d507f',width=2,tags='ui')
        text(772,263,Path(a.deck.get()).stem,31,557)
        text(772,305,note,22,602,color='#c1ffe6' if '· 合规' in note else '#ffe7ab',bold=False)
        text(1357,281,'›',42,38,True)
        button((661,232,1412,287),a.pick_deck)
        button((661,288,1412,336),self.details)
        spirit=a.mode.get()=='spirit'
        if spirit:
            text(690,382,'侧栏位置',27,220)
            for x,edge in [(997,'靠左'),(1130,'靠右'),(1265,'自由')]:
                if a.sp_edge.get()==edge:self.pill((x-61,358,x+61,406),'#008880')
                text(x,382,edge,25,110,True)
                button((x-61,358,x+61,406),lambda e=edge:a.sp_edge.set(e))
        else:
            for field in self.fields:field.place_forget()
            text(692,382,'专属 Bot',27,225)
            text(949,382,a.bot.get(),26,420,bold=False)
            text(1370,382,'›',28,32)
            button((661,351,1412,414),self.bot_menu)
        text(697,472,a.env_text.get().split(' · ')[0],28,450)
        text(697,506,' · '.join(a.env_text.get().split(' · ')[1:]),21,451,bold=False,color='#d6edff')
        text(1278,485,'选择环境',27,205,True)
        button((661,437,1412,534),a.open_environment)
        if spirit or a.mode.get()=='proxy':
            variables=(a.sp_host,a.sp_port,a.sp_local) if spirit else (a.host,a.port,a.local_port)
            for x,y,label in [(682,572,'服务器'),(1110,572,'端口'),(1250,572,'本地'),(682,648,'昵称'),(1018,648,'房间密码')]:
                text(x,y,label,23,125)
            for entry,var,(x,y,width) in zip(self.fields,(*variables,a.nickname,a.room_pass),
                    [(787,572,305),(1164,572,82),(1307,572,88),(787,648,213),(1135,648,260)]):
                entry.configure(textvariable=var,state='readonly' if a.sp_active() or a.session else 'normal')
                entry.place(relx=x/1448,rely=(y-23)/1086,relwidth=width/1448,relheight=46/1086)
            options=[(683,'自动入房',a.auto_join,a.refresh_bar)]
            if spirit:
                options.extend([(843,'置顶',a.sp_pin,a.refresh_bar),(944,'陪伴',a.sp_cheer,a.refresh_bar),(1040,'AI 辅助',a.sp_ai,a.set_sp_ai)])
            else:
                options.append((932,'AI 辅助',a.ai,a.set_ai))
                if str(a.manual_btn['state'])=='normal':
                    options.append((1160,'手动接管',a.manual,a.set_manual))
            for x,label,var,fn in options:
                text(x,717,('● ' if var.get() else '○ ')+label,24,195,color='#91ffe9' if var.get() else 'white')
                if var is not a.auto_join or not (a.session or a.sp_active()):
                    button((x,688,x+(95 if len(label)==2 else 155),748),lambda v=var,f=fn:self.toggle(v,f))
        if spirit:
            text(1301,717,'显示侧栏 ›',25,190,True)
            button((1200,685,1400,749),a.sp_preview)
            if a.sp_active():self.pill((726,799,1358,885),'#ae3d54')
            text(1042,840,('显示侧栏' if a.spirit.relay.connected else '停止同步') if a.sp_active() else '▶  开始同步',38,550,True)
            button((720,793,1364,891),(a.sp_preview if a.spirit.relay.connected else a.stop) if a.sp_active() else a.start)
            text(1036,918,f'启动 {a.client_name} 并自动入房' if a.auto_join.get() else '手动连接 127.0.0.1 : '+a.sp_local.get(),23,730,True)
            self.footer(button,text)
            return
        if a.mode.get()=='opponent':
            for y,label,var,fn,enabled in [(575,'AI 辅助',a.ai,a.set_ai,True),
                    (648,'手动接管',a.manual,a.set_manual,str(a.manual_btn['state'])=='normal')]:
                text(690,y,label,29,400,color='white' if enabled else '#bbd6e9')
                self.pill((1295,y-22,1390,y+22),'#15c88c' if var.get() else '#7799b6')
                x=1367 if var.get() else 1318
                self.create_oval(*self.coords_box((x-19,y-19,x+19,y+19)),fill='white',outline='',tags='ui')
                if enabled:
                    button((671,y-32,1400,y+32),lambda v=var,f=fn:self.toggle(v,f))
            text(692,717,'连接设置',27,205)
            text(945,717,f'{a.host.get()}:{a.port.get()}',25,438,bold=False)
            button((661,684,1412,751),self.connection)
        if a.session:
            self.pill((726,799,1358,885),'#ae3d54')
        text(1042,840,'■  停止' if a.session else '▶  '+a.start_btn['text'],40,550,True)
        button((720,793,1364,891),a.stop if a.session else a.start)
        hint=(f'启动 {a.client_name} 并自动入房' if a.auto_join.get() else '手动连接 127.0.0.1 : '+a.local_port.get()) if a.mode.get()=='proxy' else '对手名称 '+a.name.get()
        text(1036,918,a.room_text.get() or hint,21,725,True,'#e2f8ff',False)
        self.footer(button,text)

    def footer(self,button,text):
        a=self.app
        text(50,1022,('⌄' if a.log_open else '›')+'   运行日志',31,345)
        text(411,1009,a.guidance.get(),21,993,bold=False,color='#dcefff')
        button((10,974,1438,1073),a.toggle_log)
        if self.focus_idx is not None and self.focus_idx<len(self.actions):
            self.create_rectangle(*self.coords_box(self.actions[self.focus_idx][0]),outline='#fff09c',tags='ui')

        position = (self.winfo_width() - 24, self.winfo_height() - 15)
        if a.watermark is None:
            from duel_launcher import WATERMARK
            self.create_text(*position, anchor='se', text=WATERMARK, font=(FONT, -13),
                             fill='#dcefff', tags=('ui', 'watermark'))
        else:
            self.create_image(*position, anchor='se', image=a.watermark, tags=('ui', 'watermark'))

    def mode(self,mode):
        self.app.mode.set(mode)
        self.app.layout_mode()

    def toggle(self,var,fn):
        var.set(not var.get())
        fn()

    def bot_menu(self):
        menu=tk.Menu(self,tearoff=False,bg='#164771',fg='white',activebackground='#008e9c')
        for name in self.bots:
            menu.add_radiobutton(label=name,variable=self.app.bot,value=name)
        menu.bind('<Unmap>', lambda e: self.after_idle(menu.destroy))
        menu.tk_popup(self.winfo_rootx()+int(940*self.sx),self.winfo_rooty()+int(414*self.sy))


    def details(self):
        from tkinter import messagebox
        a=self.app
        messagebox.showinfo('卡组合规检查','\n\n'.join([a.deck.get(),a.env_text.get(),a.check_text.get(),
                            a.status.get(),a.room_text.get()]),parent=self)

    def connection(self):
        a=self.app
        win=tk.Toplevel(self)
        win.title('连接设置')
        win.transient(a.root)
        frame=ttk.Frame(win,padding=22)
        frame.pack(fill='both',expand=True)
        frame.columnconfigure(1,weight=1)
        fields=[('游戏服务器',a.host),('端口',a.port)]
        if a.mode.get()=='proxy':
            fields.append(('本地端口',a.local_port))
        else:
            fields.extend([('对手名称',a.name),('房间密码',a.password)])
        drafts=[]
        for i,(label,var) in enumerate(fields):
            draft=tk.StringVar(win,value=var.get())
            drafts.append((var,draft))
            a.field(frame,i,label,draft,show='•' if var is a.password else '')
        def apply():
            for var,draft in drafts:
                var.set(draft.get())
            a.save()
            self.invalidate()
            win.destroy()
        ttk.Label(frame,textvariable=a.guidance,wraplength=370).grid(row=5,columnspan=2,pady=10)
        ttk.Button(frame,text='应用',command=apply).grid(row=6,column=1,sticky='e')
        win.grab_set()
