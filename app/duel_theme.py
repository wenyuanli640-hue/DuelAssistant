"""Launcher and companion share one palette per series."""
import tkinter as tk
from tkinter import ttk
from collections import namedtuple

Colors=namedtuple('Colors','base panel active input accent paper ink lead')
PALETTES={
 '5D’s':Colors('#12395c','#22547b','#086d85','#0d233b','#68e8cd','#eff8ff','#193650','#006b70'),
 'DM':Colors('#422613','#724422','#915a16','#271609','#ffcf65','#fff2cf','#482808','#8c4700'),
 'GX':Colors('#491522','#812837','#b32e38','#2c0f18','#ffb69e','#fff0ec','#521622','#a42034'),
 'ZEXAL':Colors('#101024','#29274b','#514189','#09091a','#c0b6ff','#f1efff','#241944','#5e38a2'),
 'VRAINS':Colors('#081739','#10376a','#04569b','#040e28','#42ebff','#defaff','#092c59','#005d95')
}

# Greeting, breakthrough, low LP, win, draw, loss, completed route, tactical cue.
LINES={
'DM':('搭档，来吧。让我看看你选的第一手。','就是这张！搭档，新的道路打开了。','只要还有生命值，胜负就没有定。留好下一手。','漂亮，搭档！这一胜，是你亲手赢来的。','不分胜负。真是一场令人难忘的决斗。','抬起头，搭档。下一局，我依然与你并肩。','布局已成。接下来，看对手如何应战。','搭档，我会选择'),
'GX':('你笑着抽牌的样子，我最喜欢了。开始吧。','呵，这张牌果然没让你白等。','别急着拼尽一切。你还有我，先护住自己。','看吧，我就知道你能赢。再让我看看你的笑容。','平局也好，能陪你再打一场了。','不甘心就靠过来吧。我会陪你找到下一手。','漂亮。你想要的场面，终于完成了。','听我一句，试试'),
'5D’s':('搭档，等起手抽齐，我来帮你看展开。','启动件到位！这下整套展开都能跑起来了。','先稳住！留一点资源，下一回合还有机会。','配合得真顺！搭档，刚才那手太漂亮了！','平局啊。趁现在检查一下刚才的路线吧。','别泄气，我陪你把卡住的那一步找出来。','展开完成！这套配合运转得很顺。','我建议你'),
'ZEXAL':('观察开始。和你一起决斗，我竟然很期待。','这张牌使新的路线成立了。真有趣。','生命值很低，但仍有胜机。先确认防守手段。','我们赢了。原来共同得胜，是这样的喜悦。','平局。看来双方都还有值得观察的地方。','这场败北让我学到了新的东西。下次一起试试。','预定的展开已经完成。和你的配合又进步了。','根据我的观察，可以'),
'VRAINS':('搭档上线！今天也让本天才当你的外援吧！','哇，来得正好！这张牌简直听见我许愿了！','血条快见底啦！先别逞强，给咱俩留个后手。','赢啦！刚才那手我能吹一整天！','平局？那就加赛，天才还没过瘾呢！','这局先记在小本本上。下回咱们扳回来！','搞定！帅吧？好好好，主要是你帅。','听本天才的，试试')
}

def windows(root,skin,glass=True):
    p=PALETTES[skin]
    bg,button,active,field,fg=(p.base,p.panel,p.active,p.input,'#fafaff') if glass else ('#f1f4f8','#dce6ef','#c8dbef','white','#20324a')
    style=ttk.Style(root)
    root.option_add('*Toplevel.background',bg)
    for kind in ('TFrame','TLabel','TNotebook','TLabelframe','TLabelframe.Label','TPanedwindow'):
        style.configure(kind,background=bg,foreground=fg)
    for kind in ('TButton','TNotebook.Tab','TRadiobutton','TCheckbutton','Treeview.Heading','Action.TButton'):
        normal=bg if kind in ('TRadiobutton','TCheckbutton') else button
        style.configure(kind,background=normal,foreground=fg,bordercolor=normal)
        style.map(kind,background=[('active',active),('selected',active)],foreground=[('active',fg),('selected',fg)])
    for kind in ('TEntry','TCombobox','TSpinbox','Treeview'):
        style.configure(kind,fieldbackground=field,foreground=fg,background=button,insertcolor=fg,arrowcolor=fg)
        style.map(kind,fieldbackground=[('readonly',field)],foreground=[('readonly',fg),('selected',fg)],background=[('selected',active)])
    for kind in ('Text','Listbox','Entry'):
        for key,col in [('background',field),('foreground',fg),('insertBackground',fg),('selectBackground',active)]:
            root.option_add('*'+kind+'.'+key,col)
    def visit(widget):
        if hasattr(widget,"theme_update"):widget.theme_update(p)
        if isinstance(widget,tk.Toplevel):
            if widget.overrideredirect():return
            widget.configure(bg=bg)
        if not isinstance(widget,ttk.Widget) and isinstance(widget,(tk.Text,tk.Listbox,tk.Entry)):
            widget.configure(bg=field,fg=fg,selectbackground=active)
            if not isinstance(widget,tk.Listbox):widget.configure(insertbackground=fg)
            if isinstance(widget,tk.Entry):widget.configure(readonlybackground=field)
        for child in widget.winfo_children():visit(child)
    visit(root)
