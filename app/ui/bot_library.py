"""Single-file exchange and installed Bot inventory."""
import ast
import json
import os
import re
from pathlib import Path
import shutil
import tempfile
import tkinter as tk
from tkinter import ttk, messagebox, filedialog
from uuid import uuid4

import bot_designer as designer
import bot_profiles as registry


def inventory():
    for meta in registry.REGISTRY.values():
        yield meta['name'], '专属策略', meta['path'], meta['plan']
    yield '通用 Bot', '公共基础', registry.BOT_DIR / registry.GENERIC, '处理未覆盖的决策。所有专属 Bot 共用，不能移除。'
    for folder in (registry.BOT_DIR/'custom', registry.BOT_DIR.parent/'bot_profiles'):
        for path in sorted(folder.glob('*.json')):
            try:
                data = json.loads(path.read_text(encoding='utf-8-sig'))
                name = data['name']
                if not isinstance(name,str):
                    raise ValueError('名称无效')
                deck = data.get('deck')
                if deck:
                    main,extra = binding(deck)
                    designer.validate(data,main,extra)
                    if designer.path_for(main,extra) != path:
                        raise ValueError('卡组标识不匹配')
                elif not re.fullmatch('[0-9a-f]{64}', path.stem):
                    raise ValueError('缺少卡表绑定')
                yield name, '卡组规则', path, f"共 {len(data['rules'])} 条规则，按主卡和额外卡组自动加载。"
            except (OSError, ValueError, KeyError, TypeError) as exc:
                yield path.stem[:10], '读取失败', path, str(exc)
    for name,error in registry.ERRORS.items():
        yield name, '读取失败', registry.BOT_DIR/name, error


def binding(deck):
    if not isinstance(deck,dict):
        raise ValueError('缺少卡组信息')
    m,e=deck.get('main'),deck.get('extra')
    if (not isinstance(m,list) or not isinstance(e,list) or not 1<=len(m)<=60 or len(e)>15
            or not all(type(i) is int and 0<i<=2147483647 for i in m+e)):
        raise ValueError('无效的主卡或额外卡组')
    return m,e


def archive(path, remove=False):
    if path.is_symlink() or path.parent.resolve() not in (
            registry.BOT_DIR.resolve(), (registry.BOT_DIR/'custom').resolve(),
            (registry.BOT_DIR.parent/'bot_profiles').resolve()) or path.name in (registry.GENERIC,'__init__.py'):
        raise ValueError('不能移动此文件')
    backup = registry.BOT_DIR/'备份'/uuid4().hex[:12]/path.name
    backup.parent.mkdir(parents=True)
    if remove:
        path.rename(backup)
    else:
        shutil.copyfile(path,backup)
    return backup


def install(source, current, confirm):
    if source.name == registry.GENERIC and source.suffix.lower()=='.py':
        raise ValueError('通用 Bot 随程序升级，无需单独安装。')
    if source.stat().st_size > 2_000_000:
        raise ValueError('文件过大')
    data = source.read_bytes()
    if source.suffix.lower()=='.py':
        meta = registry.metadata(data)
        old = registry.REGISTRY.get(meta['id'])
        if any(m['name']==meta['name'] and m['id']!=meta['id'] for m in registry.REGISTRY.values()):
            raise ValueError('已有同名 Bot，请使用不同名称。')
        dest = old['path'] if old else registry.BOT_DIR/(meta['id']+'.py')
        if not old and dest.exists():
            raise ValueError('目标文件已存在，请先检查 Bot 目录。')
        if not confirm(f"安装「{meta['name']}」？Python 策略可以执行本机代码，请只安装可信来源的文件。"
                       + ('现有版本将先备份再更新。' if old else '')):
            return
        if old:
            archive(dest)
        with tempfile.NamedTemporaryFile(dir=dest.parent,delete=False) as f:
            f.write(data)
        Path(f.name).replace(dest)
        return dest
    if source.suffix.lower()!='.json':
        raise ValueError('仅支持 .py 策略或 .json 规则文件')
    profile=json.loads(data.decode('utf-8-sig'))
    if not isinstance(profile,dict):
        raise ValueError('无效的规则文件')
    bundled = 'deck' in profile
    main,extra = binding(profile.get('deck',dict(main=current[0],extra=current[1])))
    profile=designer.validate(profile,main,extra)
    dest=designer.path_for(main,extra)
    if not confirm(f"导入「{profile['name']}」？" +
                   ('绑定文件内附的卡表。' if bundled else '绑定编辑页当前卡组。') +
                   ('现有规则将备份后更新。' if dest.exists() else '')):
        return
    if dest.exists():
        archive(dest)
    filename = source.name if bundled and not dest.exists() and not re.fullmatch('[0-9a-f]{64}', source.stem) else None
    return designer.save(profile,main,extra,filename)


def rename_bot(source, name, filename, current):
    if source.name in (registry.GENERIC, '__init__.py'):
        raise ValueError('此文件由程序保留。')
    name = name.strip()
    if not name or len(name) > 80:
        raise ValueError('请输入 1 至 80 个字符的 Bot 名称。')
    filename = designer.filename_for(filename, source.suffix)
    if source.suffix == '.json':
        data = json.loads(source.read_text('utf-8-sig'))
        main, extra = binding(data['deck']) if 'deck' in data else current
        if designer.path_for(main, extra) != source:
            raise ValueError('请先选择该规则绑定的卡组。')
        data['name'] = name
        return designer.save(data, main, extra, filename)

    raw = source.read_bytes()
    meta = registry.metadata(raw)
    if any(other['name'] == name and other['id'] != meta['id'] for other in registry.REGISTRY.values()):
        raise ValueError('已有同名专属 Bot。')
    target = source.with_name(filename)
    if target.name in (registry.GENERIC, '__init__.py'):
        raise ValueError('此文件名由程序保留。')
    # AST offsets are UTF-8 byte offsets. Only replace the name literal.
    code = raw.decode('utf-8-sig').encode('utf8')
    tree = ast.parse(code)
    config = next(n.value for n in tree.body if isinstance(n, ast.Assign)
                  and any(isinstance(t, ast.Name) and t.id == 'BOT' for t in n.targets))
    value = next(v for k,v in zip(config.keys, config.values) if ast.literal_eval(k) == 'name')
    lines = code.splitlines(keepends=True)
    start = sum(map(len, lines[:value.lineno-1])) + value.col_offset
    end = sum(map(len, lines[:value.end_lineno-1])) + value.end_col_offset
    updated = code[:start] + repr(name).encode('utf8') + code[end:]
    if raw.startswith(b'\xef\xbb\xbf'):
        updated = raw[:3] + updated
    if registry.metadata(updated) != dict(meta, name=name):
        raise ValueError('无法安全修改此策略的名称。')
    def write(dest):
        with tempfile.NamedTemporaryFile(dir=dest.parent, delete=False) as temp:
            temp.write(updated)
        pending = Path(temp.name)
        try:
            pending.replace(dest)
        finally:
            pending.unlink(missing_ok=True)
    designer.replace_file(source, target, write)
    return target


def library(parent, current, changed, create):
    rows=[]
    pane=ttk.Frame(parent,padding=14)
    pane.pack(fill='both',expand=True)
    buttons=ttk.Frame(pane)
    buttons.pack(fill='x',pady=(0,10))
    tree=ttk.Treeview(pane,columns=('name','type','file'),show='headings',selectmode='browse')
    for col,label,width in [('name','Bot 名称',250),('type','类型',115),('file','文件',285)]:
        tree.heading(col,text=label)
        tree.column(col,width=width)
    scroll=ttk.Scrollbar(pane,command=tree.yview)
    tree.configure(yscrollcommand=scroll.set)
    info=tk.StringVar()
    note=tk.StringVar()
    ttk.Label(pane,textvariable=note,wraplength=690).pack(side='bottom',fill='x',pady=6)
    ttk.Label(pane,textvariable=info,wraplength=690).pack(side='bottom',fill='x',pady=6)
    scroll.pack(side='right',fill='y')
    tree.pack(fill='both',expand=True)

    def selected():
        return rows[int(tree.selection()[0])] if tree.selection() else None

    def show(*_):
        item=selected()
        info.set(item[3] if item else '')
        rename_btn.configure(state='normal' if item and item[1] in ('卡组规则','专属策略') else 'disabled')
        remove_btn.configure(state='normal' if item and item[1]!='公共基础' else 'disabled')

    def refresh(path=None):
        registry.refresh()
        rows[:]=inventory()
        tree.delete(*tree.get_children())
        index=0
        for i,(name,kind,file,detail) in enumerate(rows):
            tree.insert('','end',iid=str(i),values=(name,kind,file.name))
            if file==path:
                index=i
        tree.selection_set(str(index))
        tree.see(str(index))
        show()
        note.set('卡组规则自动绑定卡表。导入和移除将在下一次启动决斗时生效。')
        if changed:
            changed()

    def confirm(text):
        return messagebox.askyesno('Agent数据库',text,parent=pane,default='no')

    def add():
        file=filedialog.askopenfilename(parent=pane,title='导入或更新 Bot',filetypes=[('Bot 文件','*.json *.py')])
        if file:
            dest=install(Path(file),current(),confirm)
            if dest:
                refresh(dest)
                note.set('已安装。专属策略按卡组核心匹配，卡组规则按卡表匹配。')

    def export():
        item=selected()
        if not item:
            return
        name,kind,src,_=item
        if kind == '公共基础':
            raise ValueError('通用 Bot 随程序分发。')
        filename=src.name
        file=filedialog.asksaveasfilename(parent=pane,initialfile=filename,defaultextension=src.suffix,
                                          filetypes=[('Bot','*'+src.suffix)])
        if file:
            if registry.BOT_DIR.resolve() in Path(file).resolve().parents:
                raise ValueError('请选择 bots 目录以外的分享位置。')
            shutil.copyfile(src,file)
            note.set('已导出 '+file)

    def edit():
        row=selected()
        if row and row[1]!='读取失败':
            create(row[2])

    def rename():
        name, kind, source, _ = selected()
        dialog = tk.Toplevel(pane)
        dialog.title('修改 Bot 名称和文件名')
        dialog.transient(pane.winfo_toplevel())
        dialog.grab_set()
        form = ttk.Frame(dialog, padding=16)
        form.pack(fill='both', expand=True)
        fields = []
        for row, (label, initial) in enumerate([('Bot 名称', name), ('文件名', source.name)]):
            ttk.Label(form, text=label).grid(row=row, column=0, padx=6, pady=6)
            entry = ttk.Entry(form, width=42)
            entry.insert(0, initial)
            entry.grid(row=row, column=1, sticky='ew')
            fields.append(entry)
        def apply():
            try:
                dest = rename_bot(source, fields[0].get(), fields[1].get(), current())
            except (OSError, ValueError, TypeError, KeyError, SyntaxError, StopIteration) as exc:
                messagebox.showerror('修改失败', str(exc), parent=dialog)
                return
            dialog.destroy()
            refresh(dest)
            note.set('已保存名称和文件名。下次启动决斗生效。')
        ttk.Button(form, text='保存', command=apply).grid(row=2, column=1, sticky='e', pady=6)
        fields[0].focus_set()

    def remove():
        item=selected()
        if item and item[1]!='公共基础' and confirm('移除「'+item[0]+'」？文件将移入 bots/备份，可通过导入恢复。'):
            path=archive(item[2],True)
            refresh()
            note.set('已移至 '+str(path))

    def guard(fn):
        def run():
            try:
                fn()
            except (ValueError,TypeError,KeyError,SyntaxError,OSError,RecursionError) as exc:
                messagebox.showerror('Agent数据库',str(exc),parent=pane)
        return run

    tree.bind('<<TreeviewSelect>>',show)
    tree.bind('<Double-1>',lambda _: guard(edit)())
    for title,fn in [('新建 Bot',create),('重命名',rename),('导入 / 更新',add),('导出',export),('刷新',refresh),
                     ('打开目录',lambda:os.startfile(registry.BOT_DIR)),('移除',remove)]:
        btn=ttk.Button(buttons,text=title,command=guard(fn),width=10 if title=='导入 / 更新' else 8)
        btn.pack(side='left',padx=3)
        if fn is rename:rename_btn=btn
    remove_btn=btn
    refresh()
    return refresh
