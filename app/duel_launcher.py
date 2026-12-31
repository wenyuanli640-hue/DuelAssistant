# -*- coding: utf-8 -*-
"""Lightweight launcher for the two duel modes."""

import os
from pathlib import Path
import queue
import socket
import subprocess
import tempfile
import threading
import time
import tkinter as tk
from tkinter import filedialog, messagebox, ttk

import paths as P
from bot_profiles import BOT_NAMES, read_ydk, suggested_bot


BASE = Path(P.HOME)
# Keep the GUI startup independent of the decision engine and card library.
BOTS = {label: name for name, label in BOT_NAMES.items()}
WATERMARK = 'DuelAssistant-v1.0.2-Windows    前朝舊夢'
SAMPLE = '1103六武众.ydk'
LOCAL = {'127.0.0.1', 'localhost', '::1'}


class Session:
    def __init__(self, args, host, port, opponent, ai, environment=None):
        self.events = queue.Queue()
        self.cancelled = threading.Event()
        self.processes = []
        self.lock = threading.Lock()
        self.controls = tempfile.TemporaryDirectory(prefix='ygo-bot-')
        self.ai_path = Path(self.controls.name) / 'ai.txt'
        self.ai_path.write_bytes(b'1' if ai else b'0')
        self.environment = environment or {}
        self.join_command = None
        self.started_server = False
        self.manual_path = None
        if not opponent:
            self.manual_path = Path(self.controls.name) / 'manual.txt'
            self.manual_path.write_bytes(b'0')
            args += ['--manual-file', str(self.manual_path)]
        threading.Thread(target=self.run, args=(args, host, port, opponent),
                         daemon=True).start()

    def spawn(self, args, cwd, env, **output):
        with self.lock:
            if self.cancelled.is_set():
                return None
            process = subprocess.Popen(args, cwd=cwd, env=env, stderr=subprocess.STDOUT,
                                       creationflags=subprocess.CREATE_NO_WINDOW, **output)
            self.processes.append(process)
            return process

    @staticmethod
    def listening(host, port):
        try:
            with socket.create_connection((host, port), timeout=0.35):
                return True
        except OSError:
            return False

    def run(self, args, host, port, opponent):
        env = dict(os.environ, PYTHONUTF8='1', YGO_DECK_BOT_AI_FILE=str(self.ai_path))
        env.pop('YGO_SIDE_PLAN_FILE', None)
        env['YGO_ADAPTIVE_SIDE'] = '1'
        pool = self.environment.get('pool')
        if pool and pool.suffix.lower() == '.cdb':
            env['YGO_CDB'] = str(pool)
        try:
            if opponent and host.lower() in LOCAL and not self.listening(host, port):
                exe = P.server_exe()
                if not exe:
                    raise RuntimeError('未找到本地服务端，请检查便携版 app/local_server 目录。')
                host = '127.0.0.1'
                args[args.index('--host') + 1] = host
                log_dir = BASE / 'logs' / 'bot'
                log_dir.mkdir(parents=True, exist_ok=True)
                with (log_dir / 'server.log').open('ab') as log:
                    server = self.spawn([exe, str(port), '-1', '5', '1', 'F', 'F', 'F',
                                         '8000', '5', '1', '0', '0'],
                                        Path(exe).parent, env, stdout=log)
                self.started_server = True
                deadline = time.monotonic() + 12
                while not self.cancelled.is_set():
                    if server is None:
                        return
                    if server.poll() is not None or time.monotonic() >= deadline:
                        raise RuntimeError('本地 AI.Server 启动失败，请查看 logs/bot/server.log。')
                    # Do not open a throwaway player connection to the single room.
                    with socket.socket() as probe:
                        try:
                            probe.bind(('127.0.0.1', port))
                        except OSError:
                            self.cancelled.wait(.15)
                            break
                    self.cancelled.wait(0.1)
            process = self.spawn(args, BASE, env, stdout=subprocess.PIPE,
                                 text=True, encoding='utf-8', errors='replace')
            if process is None:
                return
            with process.stdout:
                for line in process.stdout:
                    line = line.rstrip()
                    self.events.put(('log', line))
                    if '房间规则 MR' in line:
                        room = line.split('房间规则 ', 1)[1]
                        wanted = self.environment.get('rule')
                        if wanted and room.split()[0] != wanted:
                            room += f' · 与所选 {wanted} 不同'
                        self.events.put(('room', room))
                    if ('决策策略=' in line and '监听 127.0.0.1:' in line) or '进房成功' in line:
                        self.events.put(('status', '已进房，等待玩家' if opponent else '代理已监听'))
                code = process.wait()
            if not self.cancelled.is_set():
                self.events.put(('end', f'已结束（退出码 {code}）'))
        except (OSError, RuntimeError) as exc:
            if not self.cancelled.is_set():
                self.events.put(('end', str(exc)))
        finally:
            self.stop()
            try:
                self.controls.cleanup()
            except OSError:
                pass

    def stop(self):
        self.cancelled.set()
        with self.lock:
            for process in reversed(self.processes):
                if process.poll() is None:
                    try:
                        process.terminate()
                    except ProcessLookupError:
                        pass

    def set_control(self, path, enabled):
        if path is None or self.cancelled.is_set():
            return
        with path.open('r+b') as flag:
            flag.write(b'1' if enabled else b'0')


def watermark_image(root):
    from PIL import Image, ImageDraw, ImageFont, ImageTk
    font_path = Path(os.environ.get('WINDIR', r'C:\Windows')) / 'Fonts' / 'msyh.ttc'
    try:
        font = ImageFont.truetype(str(font_path), 13)
    except OSError:
        # Let Tk substitute a system font when the Chinese font pack is missing.
        return None
    left, top, right, bottom = font.getbbox(WATERMARK)
    image = Image.new('RGBA', (right - left + 2, bottom - top + 2))
    ImageDraw.Draw(image).text((1 - left, 1 - top), WATERMARK, font=font, fill=(255, 255, 255, 168))
    return ImageTk.PhotoImage(image, master=root)


class Launcher:
    def __init__(self, root):
        self.root = root
        self.session = None
        self.settings = None
        self.cfg = P.load_config().get('duel_launcher') or {}
        self.custom_environments = self.cfg.get('custom_environments') or {}
        self.check_events = queue.Queue()
        self.check_sequence = 0
        root.title('决斗助手')
        self.skin=P.load_config().get('duel_skin','5D’s')
        root.duel_skin=self.skin
        root.geometry('790x735')
        root.minsize(660, 570)
        root.configure(background='#f1f4f8')
        style = ttk.Style(root)
        style.theme_use('clam')
        style.configure('.', font=('Microsoft YaHei UI', 10))
        style.configure('TFrame', background='#f1f4f8')
        style.configure('TLabel', background='#f1f4f8', foreground='#20324a')
        style.configure('Title.TLabel', font=('Microsoft YaHei UI', 21, 'bold'))
        style.configure('Hint.TLabel', foreground='#465b72')
        style.configure('TCheckbutton', background='#f1f4f8')
        style.configure('TRadiobutton', background='#f1f4f8')
        style.configure('Action.TButton', padding=(20, 8), background='#164d90', foreground='white')
        style.map('Action.TButton', background=[('active', '#1d60ab'), ('disabled', '#d2deeb')],
                  foreground=[('disabled', '#465b72')])

        self.mode = tk.StringVar(value='spirit')
        self.nickname = tk.StringVar(value=self.cfg.get('nickname','决斗者'))
        self.room_pass = tk.StringVar()
        self.auto_join = tk.BooleanVar(value=True)
        self.spirit = None
        settings = P.load_config().get('spirit_connection', {})
        self.sp_host = tk.StringVar(value=settings.get('host',self.cfg.get('host','127.0.0.1')))
        self.sp_port = tk.StringVar(value=settings.get('port',self.cfg.get('port','27911')))
        self.sp_local = tk.StringVar(value=settings.get('local','17913'))
        self.sp_edge = tk.StringVar(value=settings.get('edge','靠右'))
        self.sp_pin = tk.BooleanVar(value=True)
        self.sp_ai=tk.BooleanVar(value=False)
        self.sp_cheer = tk.BooleanVar(value=True)
        self.client_name = self.detect_client()
        game_decks = P.client_deck_dir()
        default_deck = Path(game_decks) / SAMPLE if game_decks else BASE / 'duel_decks' / SAMPLE
        if not default_deck.is_file():
            default_deck = BASE / 'duel_decks' / SAMPLE
        saved_deck = Path(self.cfg.get('deck') or default_deck)
        if game_decks and saved_deck.parent == BASE / 'duel_decks':
            in_game = Path(game_decks) / saved_deck.name
            if in_game.is_file():
                saved_deck = in_game
        self.deck = tk.StringVar(value=str(saved_deck))
        self.env_spec = self.cfg.get('environment') or (
            {'mode': 'historical', 'region': 'OCG', 'code': '201103'}
            if Path(self.deck.get()).name.startswith('1103') else {'mode': 'current', 'region': 'OCG'})
        self.env_text = tk.StringVar(value='读取环境…')
        self.check_text = tk.StringVar()
        self.room_text = tk.StringVar()
        try:
            main, _, _ = read_ydk(self.deck.get())
        except OSError:
            main = []
        self.bot = tk.StringVar(value=BOT_NAMES[suggested_bot(main)])
        self.host = tk.StringVar(value=self.cfg.get('host', '127.0.0.1'))
        self.port = tk.StringVar(value=self.cfg.get('port', '27911'))
        self.local_port = tk.StringVar(value=self.cfg.get('local_port', '23999'))
        self.name = tk.StringVar(value=self.cfg.get('name', '六武众陪练'))
        self.password = tk.StringVar()
        self.ai = tk.BooleanVar(value=self.cfg.get('ai', False))
        self.manual = tk.BooleanVar(value=False)
        self.status = tk.StringVar(value='未启动')
        self.guidance = tk.StringVar()

        self.page = page = ttk.Frame(root, padding=(28, 23, 28, 12))
        page.pack(fill='both', expand=True)
        page.columnconfigure(1, weight=1)
        page.rowconfigure(14, weight=1)
        ttk.Label(page, text='决斗助手', style='Title.TLabel').grid(row=0, column=0, columnspan=2, sticky='w')
        nav=ttk.Frame(page)
        nav.grid(row=0,column=2,sticky='e')
        for text,fn in [('Agent数据库',self.open_bot_manager),('设置',self.open_settings)]:
            ttk.Button(nav,text=text,width=8,command=fn).pack(side='left',padx=2)
        modes = ttk.Frame(page)
        modes.grid(row=1, column=0, columnspan=3, sticky='w', pady=(12, 13))
        self.mode_buttons=[]
        for label, value in (('决斗精灵','spirit'),('本地代理', 'proxy'), ('模拟对手', 'opponent')):
            radio=ttk.Radiobutton(modes, text=label, value=value, variable=self.mode,command=self.layout_mode)
            radio.pack(side='left', padx=(0, 24))
            self.mode_buttons.append(radio)

        self.field(page, 2, '卡组', self.deck, True)
        ttk.Button(page, text='选择卡组', command=self.pick_deck).grid(row=2, column=2, padx=(8, 0))
        ttk.Label(page, text='专属 Bot').grid(row=3, column=0, sticky='w', pady=4)
        self.bot_select = ttk.Combobox(page, textvariable=self.bot, values=list(BOTS), state='readonly')
        self.bot_select.grid(
            row=3, column=1, columnspan=2, sticky='ew', pady=4)
        ttk.Label(page, textvariable=self.check_text, wraplength=660, style='Hint.TLabel').grid(
            row=4, column=0, columnspan=3, sticky='w', pady=(3, 5))
        ttk.Label(page, textvariable=self.env_text, wraplength=555).grid(row=5, column=0, columnspan=2, sticky='w')
        ttk.Button(page, text='选择环境', command=self.open_environment).grid(row=5, column=2, sticky='e')
        server = ttk.Frame(page)
        server.grid(row=6, column=1, columnspan=2, sticky='ew', pady=4)
        ttk.Label(page, text='游戏服务器').grid(row=6, column=0, sticky='w')
        ttk.Entry(server, textvariable=self.host).pack(side='left', fill='x', expand=True)
        ttk.Label(server, text='端口', padding=(10, 0)).pack(side='left')
        ttk.Entry(server, textvariable=self.port, width=8).pack(side='left')

        self.proxy_opts = ttk.Frame(page)
        self.proxy_opts.grid(row=7, column=0, columnspan=3, sticky='ew', pady=4)
        ttk.Label(self.proxy_opts, text='本地端口', width=13).pack(side='left')
        ttk.Entry(self.proxy_opts, textvariable=self.local_port, width=9).pack(side='left')
        self.bot_opts = ttk.Frame(page)
        self.bot_opts.grid(row=7, column=0, columnspan=3, sticky='ew', pady=4)
        ttk.Label(self.bot_opts, text='对手名称', width=13).pack(side='left')
        ttk.Entry(self.bot_opts, textvariable=self.name, width=15).pack(side='left', fill='x', expand=True)
        ttk.Label(self.bot_opts, text='房间密码', padding=(10, 0)).pack(side='left')
        ttk.Entry(self.bot_opts, textvariable=self.password, show='•', width=13).pack(side='left')

        ttk.Checkbutton(page, text='AI 辅助优先决策', variable=self.ai, command=self.set_ai).grid(
            row=8, column=0, columnspan=2, sticky='w', pady=(12, 4))
        ttk.Label(page, textvariable=self.guidance, style='Hint.TLabel', wraplength=550).grid(
            row=9, column=0, columnspan=3, sticky='w')
        ttk.Label(page, textvariable=self.room_text, style='Hint.TLabel').grid(
            row=10, column=0, columnspan=3, sticky='w')
        buttons = ttk.Frame(page)
        buttons.grid(row=11, column=0, columnspan=3, sticky='ew', pady=(12, 6))
        self.start_btn = ttk.Button(buttons, text='启动', style='Action.TButton', command=self.start)
        self.start_btn.pack(side='left')
        self.stop_btn = ttk.Button(buttons, text='停止', command=self.stop, state='disabled')
        self.stop_btn.pack(side='left', padx=8)
        self.manual_btn = ttk.Checkbutton(buttons, text='手动接管', variable=self.manual,
                                          command=self.set_manual, state='disabled')
        self.manual_btn.pack(side='left', padx=6)
        ttk.Label(buttons, textvariable=self.status).pack(side='right')
        self.watermark = watermark_image(root)
        footer = tk.Label(page, image=self.watermark, text=WATERMARK, font=('Microsoft YaHei UI', -13),
                          fg='#b9c2cb', bg='#334d67', anchor='e', padx=10, pady=5)
        footer.grid(row=15, column=0, columnspan=3, sticky='ew', pady=(8, 0))
        self.log_open = False
        self.log_button = ttk.Button(page, text='▸  运行日志', command=self.toggle_log)
        self.log_button.grid(row=13, column=0, columnspan=3, sticky='sew')
        self.logs = logs = ttk.Frame(root)
        self.output = tk.Text(logs, height=7, background='#ffffff', foreground='#20324a',
                              relief='flat', padx=10, pady=6, state='disabled', wrap='word')
        scroll = ttk.Scrollbar(logs, orient='vertical', command=self.output.yview)
        self.output.configure(yscrollcommand=scroll.set)
        scroll.pack(side='right', fill='y')
        self.output.pack(side='left', fill='both', expand=True)
        self.sp_rows=[widget for widget in page.grid_slaves() if int(widget.grid_info()['row']) in (3,6,8)]
        self.sp_controls=[]
        for row in (3,6,7):
            strip=ttk.Frame(page)
            strip.grid(row=row,column=0,columnspan=3,sticky='ew',pady=5)
            self.sp_controls.append(strip)
        opts,server,local=self.sp_controls
        ttk.Button(opts,text='显示侧栏',command=self.sp_preview).pack(side='left')
        ttk.Combobox(opts,textvariable=self.sp_edge,values=('靠右','靠左','自由'),width=6,state='readonly').pack(side='left',padx=8)
        for title,var in [('侧栏置顶',self.sp_pin),('陪伴',self.sp_cheer)]:
            ttk.Checkbutton(opts,text=title,variable=var,command=self.refresh_bar).pack(side='left',padx=6)
        ttk.Checkbutton(opts,text='AI 辅助',variable=self.sp_ai,command=self.set_sp_ai).pack(side='left')
        self.sp_entries=[]
        for frame,title,var,width in [(server,'真实服务器',self.sp_host,24),(server,'端口',self.sp_port,7),(local,'本地端口',self.sp_local,7)]:
            ttk.Label(frame,text=title,padding=(5,0)).pack(side='left')
            field=ttk.Entry(frame,textvariable=var,width=width)
            field.pack(side='left')
            self.sp_entries.append(field)
        for strip in (local,self.proxy_opts):
            ttk.Label(strip,text='  昵称 ').pack(side='left')
            ttk.Entry(strip,textvariable=self.nickname,width=12).pack(side='left')
            ttk.Label(strip,text='  房间密码 ').pack(side='left')
            ttk.Entry(strip,textvariable=self.room_pass,width=12,show='•').pack(side='left')
            ttk.Checkbutton(strip,text='自动入房',variable=self.auto_join).pack(side='left')
        self.layout_mode()
        self.glass = None
        self.show_ui(self.cfg.get('ui', 'initial'))
        self.refresh_check()
        root.protocol('WM_DELETE_WINDOW', self.close)
        root.after(80, self.poll)

    def show_ui(self, ui):
        if ui=='glass' and not (Path(__file__).parent/'ui_assets/duel.png').is_file():
            messagebox.showinfo('主题资源','请先安装独立皮肤包，按说明解压至启动器目录。',parent=self.root)
            ui='initial'
        if ui == 'glass' and self.glass is None:
            try:
                from duel_glass import Console
                self.glass = Console(self, BOTS)
            except (ImportError, OSError) as exc:
                self.append_log(f'玻璃界面加载失败，已使用初始 UI：{exc}')
                ui = 'initial'
        self.ui = ui
        self.root.plain_ui=ui!='glass'
        if self.spirit and self.spirit.sidebar:
            self.spirit.sidebar.buddy.load_art()
            self.spirit.render()
        glass = ui == 'glass'
        style = ttk.Style(self.root)
        from duel_theme import windows
        windows(self.root,self.skin,glass)
        style.configure('TNotebook.Tab',padding=(18,7))
        self.page.pack_forget()
        self.logs.place_forget()
        self.logs.grid_forget()
        self.log_open = False
        self.log_button.configure(text='▸  运行日志')
        if self.glass:
            self.glass.pack_forget()
        if ui == 'glass':
            self.root.minsize(820, 590)
            h = min(840, max(590, self.root.winfo_screenheight()-105))
            self.root.geometry(f'{min(round(h*4/3),self.root.winfo_screenwidth()-40)}x{h}')
            self.glass.pack(fill='both', expand=True)
            self.glass.invalidate()
        else:
            self.root.minsize(700, 600)
            self.root.geometry('790x680')
            self.page.pack(fill='both', expand=True)


    def toggle_log(self):
        self.log_open = not self.log_open
        self.log_button.configure(text=('▾' if self.log_open else '▸') + '  运行日志')
        if self.ui == 'glass':
            self.glass.invalidate()
        if self.log_open:
            if self.ui == 'glass':
                self.logs.place(relx=.012, rely=.535, relwidth=.412, relheight=.35)
            else:
                self.logs.grid(in_=self.page, row=14, columnspan=3, sticky="nsew")
            self.logs.lift()
            self.output.see('end')
        else:
            self.logs.place_forget()
            self.logs.grid_forget()

    @staticmethod
    def field(parent, row, label, variable, readonly=False, span=1, show=''):
        ttk.Label(parent, text=label, width=13).grid(row=row, column=0, sticky='w', pady=4)
        ttk.Entry(parent, textvariable=variable, show=show,
                  state='readonly' if readonly else 'normal').grid(
            row=row, column=1, columnspan=span, sticky='ew', pady=4)

    def sp_active(self):
        return bool(self.spirit and self.spirit.relay)

    def sp_preview(self):
        from spirit_player import Player
        if not self.spirit:
            p=self.spirit=self.root._duel_spirit=Player(self.root,self.deck.get(),self.sp_host.get(),self.sp_port.get())
            p.address,p.remote,p.local=self.sp_host,self.sp_port,self.sp_local
            p.ai_enabled=self.sp_ai
            p.pin,p.cheer,p.edge=self.sp_pin,self.sp_cheer,self.sp_edge
            p.status.trace_add('write',self.sp_update)
            p.homepage=True
        p=self.spirit
        if not p.relay:
            p.original=p.path=Path(self.deck.get())
            p.reset()
        p.show_bar()

    def set_sp_ai(self):
        from combo_skills import llm_advisor as llm
        if self.sp_ai.get():
            cfg=llm.load()
            if llm.mode() not in ('ollama','openai') or not cfg.get('endpoint'):
                self.sp_ai.set(False)
                messagebox.showinfo('AI 辅助','请先在设置中配置 Ollama 或 OpenAI 兼容接口并保存。',parent=self.root)
                self.open_settings()
            elif not messagebox.askyesno('AI 辅助','将向设置中的模型发送己方手牌、公开信息和可选动作，可能产生费用。仅在允许辅助的对局使用。开启本次分析？',parent=self.root):
                self.sp_ai.set(False)
        if self.spirit:self.spirit.advisor.clear()
        self.refresh_bar()

    def refresh_bar(self):
        if self.spirit:self.spirit.render()

    def sp_update(self,*_):
        if self.mode.get()!='spirit':return
        active=self.sp_active()
        self.status.set(self.spirit.status.get())
        self.append_log(self.status.get())
        for entry in self.sp_entries:entry.configure(state='readonly' if active else 'normal')
        for button in self.mode_buttons:button.configure(state='disabled' if active else 'normal')
        self.start_btn.configure(state='disabled' if active else 'normal')
        self.stop_btn.configure(text='停止同步',state='normal' if active else 'disabled')

    def layout_mode(self):
        spirit=self.mode.get()=='spirit'
        for widget in self.sp_rows:
            widget.grid_remove() if spirit else widget.grid()
        for widget in self.sp_controls:
            widget.grid() if spirit else widget.grid_remove()
        start_labels = {'spirit': '开始同步', 'proxy': '开始托管', 'opponent': '开始陪练'}
        self.start_btn.configure(text=start_labels[self.mode.get()])
        self.stop_btn.configure(text='停止同步' if spirit else '停止')
        if not self.session and not self.sp_active():
            self.status.set('未启动')
            self.room_text.set('')
        if spirit:
            self.manual_btn.pack_forget()
            self.bot_opts.grid_remove()
            self.proxy_opts.grid_remove()
            self.guidance.set('仅限允许辅助的练习房。自动入房后由你操作。关闭自动入房可手动连接本地端口。')
            return
        if not self.manual_btn.winfo_manager():self.manual_btn.pack(side='left',padx=6)
        if self.spirit and self.spirit.sidebar:self.spirit.sidebar.hide()
        if self.mode.get() == 'proxy':
            self.bot_opts.grid_remove()
            self.proxy_opts.grid()
            self.guidance.set(f'开启自动入房将启动 {self.client_name}。进房后自动提交所选卡组并准备。')
        else:
            self.proxy_opts.grid_remove()
            self.bot_opts.grid()
            self.guidance.set('本机陪练会自动开房。MDPro3 进房后请选择自己的卡组并准备。')

    def pick_deck(self):
        if self.sp_active():return
        path = filedialog.askopenfilename(parent=self.root, initialdir=str(P.client_deck_dir() or BASE / 'duel_decks'),
                                          filetypes=[('游戏王卡组', '*.ydk')])
        if path:
            try:
                main, _, _ = read_ydk(path)
            except OSError as exc:
                messagebox.showerror('读取卡组失败', str(exc), parent=self.root)
                return
            self.deck.set(path)
            self.bot.set(BOT_NAMES[suggested_bot(main)])
            self.refresh_check()
            if self.mode.get()=='spirit' and self.spirit:self.sp_preview()

    def deck_key(self):
        return str(Path(self.deck.get()).resolve())

    def refresh_check(self):
        import sqlite3
        from duel_formats import inspect_deck, resolve
        self.check_sequence += 1
        seq, spec, path = self.check_sequence, dict(self.env_spec), self.deck.get()
        self.check_text.set('正在校验卡组…')
        def check():
            try:
                env = resolve(spec)
                label = ' · '.join(filter(None, (env['name'], env['rule'], env['cutoff'])))
                try:
                    note = inspect_deck(path, env)
                    from bot_designer import load_profile
                    profile = load_profile(*read_ydk(path)[:2])
                    if profile:
                        note += ' · 自定义 Bot ' + profile['name']
                except (ValueError, OSError, sqlite3.Error) as exc:
                    note = f'卡组待核验 · {exc}'
            except (ValueError, OSError, sqlite3.Error) as exc:
                label, note = '环境资料待补充', str(exc)
            self.check_events.put((seq, label, note))

        threading.Thread(target=check, daemon=True).start()

    def open_environment(self):
        from duel_tools_ui import environment_menu
        from duel_formats import save_custom

        def apply(spec):
            if spec['mode'] == 'custom':
                spec = save_custom(spec)
                self.custom_environments[spec['name']] = spec
            self.env_spec = spec
            self.save()
            self.refresh_check()

        environment_menu(self.root, self.env_spec, self.custom_environments, apply)

    def open_bot_manager(self):
        from duel_tools_ui import bot_management
        try:
            def use_deck(path):
                self.deck.set(str(path))
                self.bot.set(BOT_NAMES[suggested_bot(read_ydk(path)[0])])
                self.refresh_check()
            def rescan():
                BOTS.clear()
                BOTS.update({label: key for key,label in BOT_NAMES.items()})
                self.bot_select.configure(values=list(BOTS))
                if not self.session or self.bot.get() not in BOTS:
                    try:
                        self.bot.set(BOT_NAMES[suggested_bot(read_ydk(self.deck_key())[0])])
                    except OSError:
                        self.bot.set(BOT_NAMES['bot_generic'])
                self.refresh_check()
                if self.glass:
                    self.glass.invalidate()
            existing = getattr(self, 'agent_window', None)
            if existing and existing.winfo_exists():
                existing.deiconify()
                existing.lift()
                return
            self.agent_window = bot_management(self.root, self.deck_key(), use_deck, rescan)
        except OSError as exc:
            messagebox.showerror('无法打开 Agent数据库', str(exc), parent=self.root)

    def open_review(self):
        from duel_tools_ui import review_menu
        try:
            review_menu(self.root, BASE / 'logs' / 'audit')
        except OSError as exc:
            messagebox.showerror('无法读取复盘', str(exc), parent=self.root)

    @staticmethod
    def port_number(raw):
        number = int(raw)
        if not 1 <= number <= 65535:
            raise ValueError
        return number

    @staticmethod
    def detect_client():
        exe = P.client_exe()
        return 'MDPro3' if exe and Path(exe).name.lower() == 'mdpro3.exe' else 'YGOPro'

    def join_command(self, local):
        if not self.auto_join.get():
            return
        name, password = self.nickname.get().strip(), self.room_pass.get()
        if not name or any(len(v.encode('utf-16le')) > 38 for v in (name,password)):
            raise ValueError('请填写昵称，昵称和房间密码各限 19 个 UTF-16 字符。')
        executable = P.client_exe()
        if not executable:
            raise ValueError('未找到 YGOPro 或 MDPro3，请设置游戏目录或关闭自动入房。')
        exe = Path(executable)
        command = [str(exe), '-h', '127.0.0.1', '-p', local.strip(), '-w', password, '-n', name]
        deck = Path(self.deck.get())
        if deck.parent.resolve() == (exe.parent / 'Deck').resolve():
            command.extend(['-d', deck.stem])
        return command + ['-j']

    def launch_game(self, command):
        if not command:
            return
        try:
            proc = subprocess.Popen(command, cwd=str(Path(command[0]).parent))
            if self.mode.get() == 'spirit':
                self.spirit.sidebar.client_pid = proc.pid
            self.status.set(f'已启动 {self.client_name}，正在连接')
        except OSError:
            messagebox.showerror('启动失败', '请手动连接 127.0.0.1 端口 '+command[4], parent=self.root)

    def start(self):
        if self.session or self.sp_active():
            return
        mode = self.mode.get()
        try:
            command = None if mode=='opponent' else self.join_command(
                self.sp_local.get() if mode=='spirit' else self.local_port.get())
        except (ValueError,OSError) as exc:
            messagebox.showerror('无法入房',str(exc),parent=self.root)
            return
        if self.mode.get()=='spirit':
            if not self.sp_active():
                if not Path(self.deck.get()).is_file():
                    self.status.set('请先选择卡组')
                    return
                self.sp_preview()
                self.spirit.connect()
                if self.sp_active():
                    self.save()
                    self.spirit.sidebar.client_pid = None
                    self.launch_game(command)
            return
        try:
            port = self.port_number(self.port.get())
            local_port = self.port_number(self.local_port.get()) if self.mode.get() == 'proxy' else None
        except ValueError:
            messagebox.showerror('无法启动', '端口必须是 1 到 65535 之间的数字。', parent=self.root)
            return
        deck = Path(self.deck.get())
        if not deck.is_file() or deck.suffix.lower() != '.ydk':
            messagebox.showerror('无法启动', '请选择有效的 .ydk 卡组。', parent=self.root)
            return
        opponent = self.mode.get() == 'opponent'
        host = self.host.get().strip() or '127.0.0.1'
        skill = BOTS.get(self.bot.get(), 'bot_generic')
        try:
            main, _, _ = read_ydk(deck)
        except OSError as exc:
            messagebox.showerror('读取卡组失败', str(exc), parent=self.root)
            return
        if len(main) < 40:
            messagebox.showerror('无法启动', '主卡组至少需要 40 张卡。', parent=self.root)
            return
        mismatch = skill != 'bot_generic' and suggested_bot(main) != skill
        from duel_formats import resolve
        import sqlite3
        try:
            env = resolve(self.env_spec)
        except (OSError, ValueError, sqlite3.Error):
            env = {}
        common = ['--skill', skill, '--verbose']
        if opponent:
            args = [str(BASE / 'bot_client.py'), '--host', host, '--port', str(port),
                    '--deck', str(deck), '--name', self.name.get().strip() or '陪练',
                    '--mode', '1', '--games', '0', '--pace', '0.35', *common]
            if self.password.get():
                args += ['--password', self.password.get()]
        else:
            if host.lower() in LOCAL and port == local_port:
                messagebox.showerror('无法启动', '游戏服务器端口必须与本地代理端口不同。', parent=self.root)
                return
            args = [str(BASE / 'proxy_server.py'), '--listen-port', str(local_port),
                    '--real-host', host, '--real-port', str(port), '--my-deck', str(deck),
                    '--auto-ready', *common]
        self.save()
        self.status.set('正在启动…')
        self.room_text.set('')
        self.append_log(f'{self.bot.get()} · AI 辅助{"开" if self.ai.get() else "关"}')
        if mismatch:
            self.append_log('当前卡表与所选 Bot 的核心不匹配，本盘将使用通用 Bot。')
        self.start_btn.configure(state='disabled')
        self.stop_btn.configure(state='normal')
        try:
            self.session = Session([P.python_exe(), '-u', *args], host, port, opponent, self.ai.get(), env)
        except OSError as exc:
            self.stop(f'启动失败：{exc}')
            return
        if opponent and host.lower() in LOCAL and self.client_name == 'MDPro3' and self.auto_join.get():
            # MDPro3 requires a nonempty room field for its command-line join.
            # The standalone AI.Server room accepts any ordinary room name.
            self.session.join_command = [P.client_exe(), '-h', '127.0.0.1', '-p', str(port),
                                         '-w', self.password.get() or 'local', '-n',
                                         self.nickname.get().strip() or '决斗者', '-j']
        if not opponent:
            self.session.join_command = command
            self.manual_btn.configure(state='normal')

    def set_manual(self):
        if self.session:
            try:
                self.session.set_control(self.session.manual_path, self.manual.get())
            except OSError as exc:
                self.append_log(f'切换手动接管失败：{exc}')

    def set_ai(self):
        if self.session:
            try:
                self.session.set_control(self.session.ai_path, self.ai.get())
            except OSError as exc:
                self.append_log(f'切换 AI 辅助失败：{exc}')

    def append_log(self, text):
        self.output.configure(state='normal')
        self.output.insert('end', text + '\n')
        if int(self.output.index('end-1c').split('.')[0]) > 1500:
            self.output.delete('1.0', '201.0')
        self.output.see('end')
        self.output.configure(state='disabled')

    def poll(self):
        while True:
            try:
                seq, env, note = self.check_events.get_nowait()
            except queue.Empty:
                break
            if seq == self.check_sequence:
                self.env_text.set(env)
                self.check_text.set(note)
        session = self.session
        if session:
            for _ in range(100):
                try:
                    kind, value = session.events.get_nowait()
                except queue.Empty:
                    break
                if kind == 'log':
                    self.append_log(value)
                elif kind == 'status':
                    self.status.set(value)
                    if value == '代理已监听' or (value == '已进房，等待玩家' and session.started_server):
                        command, session.join_command = session.join_command, None
                        self.launch_game(command)
                elif kind == 'room':
                    self.room_text.set(value)
                elif kind == 'end':
                    self.append_log(value)
                    self.stop(value)
                    break
        self.root.after(80, self.poll)

    def save(self):
        values = {key: getattr(self, key).get()
                  for key in ('mode', 'deck', 'host', 'port', 'local_port', 'name', 'ai', 'nickname')}
        values.update(ui=self.ui, environment=self.env_spec, custom_environments=self.custom_environments)
        P.set_value('duel_launcher', values)

    def stop(self, status='已停止'):
        if self.sp_active():
            self.spirit.connect()
            return
        if self.session:
            self.session.stop()
            self.session = None
        self.start_btn.configure(state='normal')
        self.stop_btn.configure(state='disabled')
        self.manual_btn.configure(state='disabled')
        self.manual.set(False)
        self.status.set(status)

    def close(self):
        spirit = getattr(self.root, '_duel_spirit', None)
        if spirit and spirit.relay and spirit.relay.connected:
            messagebox.showinfo('练习房连接中','请先在游戏内退出房间，以免关闭启动器中断对局。', parent=self.root)
            return
        self.stop()
        self.root.destroy()

    def open_pool(self):
        from spirit_panel import open_factory
        open_factory(self.root)

    def open_settings(self):
        if self.settings and self.settings.winfo_exists():
            self.settings.lift()
            return
        from combo_skills import llm_advisor
        window = self.settings = tk.Toplevel(self.root)
        window.title('决斗设置')
        window.transient(self.root)
        window.geometry('650x398')
        pane = ttk.Frame(window, padding=18)
        pane.pack(fill='both', expand=True)
        pane.columnconfigure(1, weight=1)
        cfg = llm_advisor.load()
        directories = [path for path in P.scan_client_dirs() if P.game_executable(path)]
        selected = P.client_dir(auto_save=False)
        client = tk.StringVar(value=selected or '')
        backend = tk.StringVar(value=llm_advisor.mode())
        endpoint = tk.StringVar(value=cfg.get('endpoint') or '')
        model = tk.StringVar(value=cfg.get('model') or '')
        key = tk.StringVar(value=cfg.get('api_key') or '')
        ttk.Label(pane, text='游戏目录').grid(row=0, column=0, sticky='w')
        ttk.Combobox(pane, textvariable=client, values=directories).grid(row=0, column=1, sticky='ew')

        def browse():
            path = filedialog.askdirectory(parent=window, initialdir=client.get() or None)
            if path:
                client.set(path)

        ttk.Button(pane, text='选择目录', command=browse).grid(row=0, column=2, padx=(8, 0))
        ttk.Label(pane, text='AI 后端').grid(row=1, column=0, sticky='w')
        ttk.Combobox(pane, textvariable=backend, values=('openai', 'ollama', 'mock'),
                     state='readonly').grid(row=1, column=1, sticky='ew')
        self.field(pane, 2, 'API 地址', endpoint, span=2)
        self.field(pane, 3, '模型', model, span=2)
        self.field(pane, 4, 'API 密钥', key, span=2, show='•')


        def save():
            directory = client.get().strip().strip('"')
            if directory and not P.game_executable(directory):
                messagebox.showerror('游戏目录', '请选择包含 ygopro.exe 或 MDPro3.exe 的游戏目录。', parent=window)
                return
            if not P.set_client_directory(directory):
                messagebox.showerror('游戏目录', '无法保存游戏目录，请检查配置文件写入权限。', parent=window)
                return
            from combo_skills.board import reset_card_database
            reset_card_database()
            self.client_name = self.detect_client()
            if self.mode.get() == 'proxy':
                self.guidance.set(f'开启自动入房将启动 {self.client_name}。进房后自动提交所选卡组并准备。')
            self.refresh_check()
            if self.glass:
                self.glass.invalidate()
            self.sp_ai.set(False)
            self.set_sp_ai()
            llm_advisor.save({'mode': backend.get(), 'endpoint': endpoint.get(),
                              'model': model.get(), 'api_key': key.get()})
            window.destroy()

        ttk.Button(pane, text='保存', command=save).grid(row=5, column=2, sticky='e', pady=10)
        def change_ui():
            self.show_ui('initial' if self.ui == 'glass' else 'glass')
            stored = P.load_config().get('duel_launcher') or {}
            P.set_value('duel_launcher', dict(stored, ui=self.ui))
            switch.configure(text='恢复初始 UI' if self.ui == 'glass' else '使用主题 UI')

        switch = ttk.Button(pane, command=change_ui,
                            text='恢复初始 UI' if self.ui == 'glass' else '使用主题 UI')
        skins=('5D’s','DM','GX','ZEXAL','VRAINS')
        choice=ttk.Combobox(pane,values=skins,state='readonly')
        choice.set(self.skin)
        choice.grid(row=6,column=1,sticky='ew')
        ttk.Label(pane,text='主题皮肤').grid(row=6,column=0,sticky='w')
        def apply_skin():
            if not (BASE/'ui_assets/duel.png').is_file():
                messagebox.showinfo('主题资源','请先安装独立皮肤包，按说明解压至启动器目录。',parent=window)
                return
            self.skin=self.root.duel_skin=choice.get()
            P.set_value('duel_skin',self.skin)
            if self.ui!='glass':self.show_ui('glass')
            P.set_value('duel_launcher',dict(P.load_config().get('duel_launcher') or {},ui=self.ui))
            switch.configure(text='恢复初始 UI' if self.ui=='glass' else '使用主题 UI')
            from duel_theme import windows
            windows(self.root,self.skin)
            if self.glass:
                self.glass.size=None
                self.glass.invalidate()
            if self.spirit and self.spirit.sidebar:
                bar=self.spirit.sidebar
                bar.buddy.load_art()
                bar.refresh()
        ttk.Button(pane,text='更换皮肤',command=apply_skin).grid(row=6,column=2,padx=(8,0))
        switch.grid(row=5, column=1, sticky='w', pady=10)


def main():
    root = tk.Tk()
    Launcher(root)
    root.mainloop()
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
