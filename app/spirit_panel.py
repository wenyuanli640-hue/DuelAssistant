"""Offline factory window. No bot, socket or client control."""
import os
from pathlib import Path
import subprocess
import sys
import tkinter as tk
from tkinter import filedialog, simpledialog, ttk

BASE = Path(__file__).resolve().parent / '决斗精灵'


def open_factory(root):
    win = getattr(root, '_spirit_window', None)
    if win and win.winfo_exists():
        win.deiconify()
        win.lift()
        return win
    win = root._spirit_window = tk.Toplevel(root)
    win.title('决斗精灵  ·  combo池')
    win.geometry('820x600')
    win.minsize(710, 460)
    return factory_panel(win)


def factory_panel(win):
    owner = win.winfo_toplevel()
    from duel_theme import PALETTES
    palette=PALETTES[getattr(owner.master,'duel_skin','5D’s')]
    win.configure(bg=palette.base)
    def label(text, size, color):
        tk.Label(win, text=text, bg=palette.base, fg=color, font=('Microsoft YaHei UI', size),
                 anchor='w').pack(fill='x', padx=25, pady=3)
    label('路线求解与验证', 20, '#ffffff')
    label('离线实验室    ·    大师规则 5    ·    巳剑教学样表    ·    不连接对战房间', 10, '#91e6d8')
    bar = tk.Frame(win, bg=palette.base)
    bar.pack(fill='x', padx=24, pady=12)
    out = tk.Text(win, bg=palette.input, fg='white', font=('Microsoft YaHei UI', 11),
                  padx=18, pady=15, relief='flat', wrap='word', spacing3=5)
    out.pack(fill='both', expand=True, padx=24)
    state = tk.StringVar(value='就绪   ·   每次运行单独保存结果')
    tk.Label(win, textvariable=state, bg=palette.base, fg=palette.accent,
             anchor='w').pack(fill='x', padx=24, pady=10)
    def show(s):
        out.configure(state='normal')
        out.delete('1.0', 'end')
        out.insert('end', s)
        out.configure(state='disabled')
    show('巳剑   /   天羽羽斩单卡展开\n\n'
         '①  展示天羽羽斩，特召并解放佐士，检索巳剑降临。\n'
         '②  用降临的第二项解放卡组里的麁正和草那艺，仪式召唤天羽羽斩。\n'
         '③  回收降临、拿天丛云。用降临的第一项解放天丛云，仪式召唤布都御魂。\n'
         '④  检索神镜，解放天羽羽斩，从墓地仪式召唤天丛云。\n'
         '⑤  检索大祓，复活天羽羽斩，盖放大祓。\n\n'
         '验证教学    检查三仪式终场，再跑佐士起手的正常、被灰和补救对照。\n'
         '搜索路线    用两组起手搜索天羽羽斩，重新播放候选录像核对终场。\n'
         '导入录像    选择含 .yrp 的文件夹，提取可复核的动作对。不会修改原录像。')
    def recolor(p):
        win.configure(bg=p.base)
        for child in win.winfo_children():
            if isinstance(child,tk.Frame):child.configure(bg=p.base)
            if isinstance(child,tk.Label):
                child.configure(bg=p.base,fg='white' if child.cget('fg')=='#ffffff' else p.accent)
    win.theme_update=recolor
    recolor(palette)
    controls = []
    def start(task):
        args = []
        if task == 'custom':
            path = filedialog.askopenfilename(parent=win,title='选择 YDK 卡组', filetypes=[('YGOPro', '*.ydk')])
            if not path:
                return
            hand = simpledialog.askstring('固定起手', '输入五张主卡的卡号，用空格或逗号分隔', parent=win)
            if not hand:
                return
            target = simpledialog.askstring('目标场面', '输入一张目标怪兽的卡号，搜索预算 15 秒', parent=win)
            if not target:
                return
            args = [path, hand, target]
        if task == 'audit':
            src = filedialog.askdirectory(parent=win, title='选择 YRP 录像目录')
            if not src:
                return
            args.append(src)
        folder = BASE/'runs'
        folder.mkdir(exist_ok=True)
        log = folder/'latest.log'
        exe = Path(sys.executable)
        if exe.name.lower() == 'pythonw.exe':
            exe = exe.with_name('python.exe')
        try:
            with log.open('wb') as stream:
                proc = subprocess.Popen([str(exe), '-X', 'utf8', '-u', 'factory.py', task, *args],
                    cwd=BASE, stdout=stream, stderr=subprocess.STDOUT,
                    creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
        except OSError as exc:
            show(str(exc))
            return
        for b in controls:
            b.configure(state='disabled')
        state.set('运行中   ·   可以隐藏窗口，任务继续执行')
        owner.protocol('WM_DELETE_WINDOW', owner.withdraw)
        def poll():
            rc = proc.poll()
            show(log.read_text(encoding='utf8', errors='replace') or '正在加载本地引擎…')
            if rc is None:
                win.after(500, poll)
                return
            state.set('已完成   ·   详细记录见结果目录' if rc == 0 else '未通过   ·   请查看上方错误记录')
            for b in controls:
                b.configure(state='normal')
            owner.protocol('WM_DELETE_WINDOW', owner.destroy)
        poll()
    for title, name in [('验证教学', 'verify'), ('搜索路线', 'solve'), ('自选卡组', 'custom'), ('导入录像', 'audit')]:
        btn = ttk.Button(bar, text=title, command=lambda n=name: start(n))
        btn.pack(side='left', padx=4)
        controls.append(btn)
    def results():
        (BASE/'runs').mkdir(exist_ok=True)
        os.startfile(BASE/'runs')
    ttk.Button(bar, text='结果目录', command=results).pack(side='right')
    return win
