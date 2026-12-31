"""Dialogs kept outside the launcher's main window."""

from pathlib import Path
import sqlite3
import tkinter as tk
from tkinter import filedialog, messagebox, simpledialog, ttk

import duel_formats as formats
from bot_profiles import read_ydk
from match_tools import SIDE_GUIDES, mark_decision, recent_decisions, suggested_swaps, swap_plan


def environment_menu(root, selected, saved, apply):
    window = tk.Toplevel(root)
    window.title('选择环境')
    window.geometry('720x540')
    window.minsize(650, 490)
    window.transient(root)
    book = ttk.Notebook(window)
    book.pack(fill='both', expand=True, padx=16, pady=(14, 4))
    current, history, custom = [ttk.Frame(book, padding=16) for _ in range(3)]
    for page, label in zip((current, history, custom), ('当下', '历史', '自定义')):
        book.add(page, text=label)
    mode_page = {'current': current, 'historical': history, 'custom': custom}
    book.select(mode_page.get(selected.get('mode'), current))
    status = tk.StringVar()
    ttk.Label(window, textvariable=status, wraplength=590).pack(fill='x', padx=18)

    current_region = tk.StringVar(value=selected.get('region') or 'OCG')
    region = tk.StringVar(value=selected.get('region') or 'OCG')
    for pane, variable in ((current, current_region), (history, region)):
        line = ttk.Frame(pane)
        line.pack(fill='x')
        for name in ('OCG', 'TCG'):
            ttk.Radiobutton(line, text=name, value=name, variable=variable).pack(side='left', padx=(0, 18))
    current_text = tk.StringVar()
    ttk.Label(current, textvariable=current_text, wraplength=550).pack(anchor='w', pady=16)
    january = tk.BooleanVar(value=bool(selected.get('preview_202701')))
    preview_box = ttk.Checkbutton(current, text='按 2027 年 1 月 1 日 OCG 表及当日卡池校验',
                                  variable=january, command=lambda: update_current())
    preview_box.pack(anchor='w')
    tcg_import = ttk.Frame(current)
    tcg_import.pack(fill='x')

    search = tk.StringVar()
    ttk.Entry(line, textvariable=search, width=18).pack(side='right')
    ttk.Label(line, text='搜索 1103 / 201103  ').pack(side='right')
    years_bar = ttk.Frame(history)
    years_bar.pack(fill='x', pady=14)
    cards = ttk.Frame(history)
    cards.pack(fill='both', expand=True)
    selected_code = tk.StringVar()
    year = ''
    catalog = {}

    name = tk.StringVar()
    pool = tk.StringVar()
    limits = tk.StringVar()
    rule = tk.StringVar(value='MR5')
    section = tk.StringVar()
    custom.columnconfigure(1, weight=1)
    def saved_environments():
        picker = tk.Toplevel(window)
        picker.title('已保存的自定义环境')
        picker.transient(window)
        query = tk.StringVar()
        entry = ttk.Entry(picker, textvariable=query)
        entry.pack(fill='x', padx=12, pady=8)
        items = tk.Listbox(picker, width=48, height=10, exportselection=False)
        items.pack(fill='both', expand=True, padx=12)
        def refresh(*_):
            items.delete(0, 'end')
            for key in sorted(saved):
                if query.get().casefold() in key.casefold():
                    items.insert('end', key)
            items.selection_set(0)
        def choose_saved(*_):
            if items.curselection():
                key = items.get(items.curselection()[0])
                fill_custom(saved[key])
                picker.destroy()
                preview()
        query.trace_add('write', refresh)
        items.bind('<Double-1>', choose_saved)
        picker.bind('<Return>', choose_saved)
        ttk.Button(picker, text='载入', command=choose_saved).pack(pady=8)
        refresh()
        entry.focus_set()

    ttk.Button(custom, text='查找已保存的环境', command=saved_environments,
               state='normal' if saved else 'disabled').grid(row=0,column=1,sticky='w',pady=5)
    for row, label, var, types in (
        (1, '环境名称', name, None),
        (2, '卡池文件', pool, [('卡池', '*.cdb *.txt *.csv'), ('全部文件', '*')]),
        (3, '禁限表', limits, [('YGOPRO 禁限表', '*.conf *.txt'), ('全部文件', '*')]),
    ):
        ttk.Label(custom, text=label).grid(row=row, column=0, sticky='w', padx=(0, 10))
        ttk.Entry(custom, textvariable=var, state='readonly' if types else 'normal').grid(
            row=row, column=1, sticky='ew', pady=5)
        if types:
            def browse(target=var, filetypes=types):
                selected_path = filedialog.askopenfilename(parent=window, filetypes=filetypes)
                if selected_path:
                    target.set(selected_path)
                    refill_sections()
            ttk.Button(custom, text='导入', command=browse).grid(row=row, column=2, padx=(8, 0))
    ttk.Label(custom, text='表内段落').grid(row=4, column=0, sticky='w')
    sections = ttk.Combobox(custom, textvariable=section, state='readonly')
    sections.grid(row=4, column=1, sticky='ew', pady=5)
    ttk.Label(custom, text='大师规则').grid(row=5, column=0, sticky='w')
    ttk.Combobox(custom, values=['MR1', 'MR2', 'MR3', 'MR4', 'MR5'], state='readonly',
                 textvariable=rule, width=8).grid(row=5, column=1, sticky='w', pady=5)

    def refill_sections():
        if not limits.get():
            return
        try:
            values = list(formats.read_limits(limits.get()))
        except (OSError, ValueError) as exc:
            values = []
            status.set(str(exc))
        sections.configure(values=values)
        if section.get() not in values:
            section.set(values[0] if len(values) == 1 else '')

    def fill_custom(spec):
        for variable, key in ((name, 'name'), (pool, 'pool'), (limits, 'limits'),
                              (rule, 'rule'), (section, 'section')):
            variable.set(spec.get(key) or ('MR5' if key == 'rule' else ''))
        refill_sections()

    if selected.get('mode') == 'custom':
        fill_custom(selected)

    def get_catalog():
        key = region.get()
        if key not in catalog:
            catalog[key] = formats.historical_catalog(key)
        return catalog[key]

    def display_year(value, code=None):
        nonlocal year
        year = value
        for pane in (years_bar, cards):
            for child in pane.winfo_children():
                child.destroy()
        years = sorted({e[0][:4] for e in get_catalog()})
        if not years:
            selected_code.set('')
            preview()
            return
        i = years.index(year)
        start = max(0, min(i-2, len(years)-5))

        def goto(y):
            search.set('')
            display_year(y)

        def year_button(label, y, enabled=True):
            ttk.Button(years_bar, text=label, width=7,
                       style='Action.TButton' if label == year else 'TButton',
                       state='normal' if enabled else 'disabled',
                       command=lambda: goto(y)).pack(side='left', expand=True, fill='x', padx=2)

        year_button('‹', years[max(i-1,0)], i>0)
        for y in years[start:start+5]:
            year_button(y, y)
        year_button('›', years[min(i+1,len(years)-1)], i+1<len(years))
        rows = [e for e in get_catalog() if e[0][:4] == year]
        selected_code.set(code if code in [e[1] for e in rows] else rows[0][1])
        for j,item in enumerate(rows):
            day, key = item[:2]
            active = selected_code.get() == key
            cards.columnconfigure(j%2, weight=1, uniform='period')
            label = ('✓  ' if active else '') + day.replace('-', '.') + '    ' + key
            ttk.Button(cards, text=label, command=lambda k=key: display_year(year,k),
                       style='Action.TButton' if active else 'TButton').grid(
                       row=j//2, column=j%2, sticky='nsew', padx=4, pady=3)
            cards.rowconfigure(j//2, weight=1)
        preview()

    def update_years(*_):
        entries = get_catalog()
        previous = next((e for e in entries if e[1] == selected.get('code')), entries[-1] if entries else None)
        search.set('')
        display_year(previous[0][:4] if previous else '', selected.get('code'))

    def find_period(*_):
        query = search.get().strip().replace('-', '').replace('.', '')
        if not query:
            if year and year in {e[0][:4] for e in get_catalog()}:
                display_year(year, selected_code.get())
            return
        for item in get_catalog():
            date = item[0].replace('-', '')
            if query in (date, date[:6], date[2:6]):
                display_year(date[:4], item[1])
                return
        if query in {e[0][:4] for e in get_catalog()}:
            display_year(query)
            return
        for child in cards.winfo_children():
            child.destroy()
        selected_code.set('')
        ttk.Label(cards, text='没有匹配的环境，请输入年份或表期。').grid()
        preview()

    def choice():
        page = book.select()
        if page == str(current):
            return {'mode': 'current', 'region': current_region.get(), 'preview_202701': january.get() and current_region.get() == 'OCG'}
        if page == str(history):
            if not selected_code.get():
                raise ValueError('该地区目前没有可核验的历史条目。')
            return {'mode': 'historical', 'region': region.get(),
                    'code': selected_code.get()}
        if not all(v.get().strip() for v in (name, pool, limits, rule)):
            raise ValueError('请填写名称、导入卡池和禁限表，并选择规则。')
        return dict(mode='custom', name=name.get().strip(), pool=pool.get(),
                    limits=limits.get(), rule=rule.get(), section=section.get() or None)

    def brief(spec):
        e = formats.resolve(spec)
        return ' · '.join([e['name'], e['rule'] or '规则待核验',
                           (f"卡池截至 {e['cutoff']}" if e['cutoff'] else '使用导入卡池'),
                           *e['notes']])

    def preview(*_):
        try:
            status.set(brief(choice()))
        except (ValueError, OSError, sqlite3.Error) as exc:
            status.set(str(exc))

    def update_current(*_):
        preview_box.configure(state='normal' if current_region.get() == 'OCG' else 'disabled')
        for widget in tcg_import.winfo_children():
            widget.configure(state='normal' if current_region.get() == 'TCG' else 'disabled')
        try:
            current_text.set(brief({'mode': 'current', 'region': current_region.get(), 'preview_202701': january.get()}))
        except (OSError, ValueError) as exc:
            current_text.set(str(exc))
        preview()

    def import_limits():
        file = filedialog.askopenfilename(parent=window, filetypes=[('禁限表', '*.conf *.txt')])
        if not file:
            return
        effective = simpledialog.askstring('导入 TCG 禁限表', '生效日期（YYYY-MM-DD）', parent=window)
        if not effective:
            return
        try:
            names = list(formats.read_limits(file))
            section = None
            if len(names) > 1:
                section = simpledialog.askstring('选择禁限表段落',
                    '输入 TCG 段落名称，例如 ' + '、'.join(names[:3]), parent=window)
                if not section:
                    return
            formats.import_tcg_limits(file, effective, section)
            catalog.pop('TCG', None)
            update_years()
            update_current()
        except (OSError, ValueError) as exc:
            messagebox.showerror('无法导入禁限表', str(exc), parent=window)

    def import_dates():
        file = filedialog.askopenfilename(parent=window, filetypes=[('卡号与发售日期', '*.json')])
        if file:
            try:
                formats.import_tcg_dates(file)
            except (OSError, ValueError) as exc:
                messagebox.showerror('无法导入发售日期', str(exc), parent=window)
            else:
                messagebox.showinfo('发售日期已导入', '重新应用环境后会更新卡组检查。', parent=window)

    ttk.Button(tcg_import, text='导入 TCG 禁限表', command=import_limits).pack(side='left')
    ttk.Button(tcg_import, text='导入 TCG 发售日期', command=import_dates).pack(side='left', padx=8)

    def confirm():
        preview()
        try:
            spec = choice()
            formats.resolve(spec)
            apply(spec)
        except (OSError, ValueError, sqlite3.Error) as exc:
            messagebox.showerror('无法应用环境', str(exc), parent=window)
            return
        window.destroy()

    region.trace_add('write', update_years)
    current_region.trace_add('write', update_current)
    search.trace_add('write', find_period)
    book.bind('<<NotebookTabChanged>>', preview)
    ttk.Button(window, text='应用环境', command=confirm).pack(anchor='e', padx=16, pady=10)
    update_years()
    update_current()
    return window


def plan_menu(root, deck, existing, apply):
    from combo_skills.board import name as card_name
    base = read_ydk(deck)
    window = tk.Toplevel(root)
    window.title('BO3 盘间备牌计划')
    window.geometry('850x550')
    window.transient(root)
    pane = ttk.Frame(window, padding=16)
    pane.pack(fill='both', expand=True)
    for col in range(3):
        pane.columnconfigure(col, weight=1, uniform='cards')
    pane.rowconfigure(2, weight=1)
    title = tk.StringVar(value=(existing or {}).get('name', '默认换备'))
    enabled = tk.BooleanVar(value=bool((existing or {}).get('enabled')))
    ttk.Entry(pane, textvariable=title).grid(row=0, column=0, sticky='ew', pady=(0, 10))
    ttk.Checkbutton(pane, text='本次启动启用该计划', variable=enabled).grid(
        row=0, column=1, columnspan=2, sticky='w', padx=14)
    boxes = []
    keys = ('out_main', 'out_extra', 'incoming')
    for col, (label, cards, key) in enumerate(zip(('主卡组换出', '额外卡组换出', '副卡组换入'), base, keys)):
        ttk.Label(pane, text=label).grid(row=1, column=col, sticky='w', padx=3)
        frame = ttk.Frame(pane)
        frame.grid(row=2, column=col, sticky='nsew', padx=3)
        box = tk.Listbox(frame, selectmode='multiple', exportselection=False)
        scroll = ttk.Scrollbar(frame, command=box.yview)
        box.configure(yscrollcommand=scroll.set)
        scroll.pack(side='right', fill='y')
        box.pack(side='left', fill='both', expand=True)
        preselected = list((existing or {}).get(key, []))
        for i, cid in enumerate(cards):
            box.insert('end', card_name(cid))
            if cid in preselected:
                box.selection_set(i)
                preselected.remove(cid)
        boxes.append(box)
    summary = tk.StringVar()
    ttk.Label(pane, textvariable=summary, wraplength=785).grid(
        row=3, column=0, columnspan=3, sticky='w', pady=(12, 8))

    def plan():
        return dict(name=title.get().strip() or '默认换备', enabled=enabled.get(),
                    **{key: [cards[i] for i in box.curselection()]
                       for key, cards, box in zip(keys, base, boxes)})

    def preview(*_):
        try:
            current = plan()
            swap_plan(base, current)
            summary.set(f'换入 {len(current["incoming"])} 张。确认后仅在服务器要求换备时执行，第三盘沿用这份计划。')
        except ValueError as exc:
            summary.set(str(exc))

    def save():
        try:
            current = plan()
            swap_plan(base, current)
            if current['enabled'] and not current['incoming']:
                raise ValueError('启用换备计划前，请先选择要换入和换出的卡。')
            apply(current)
        except (OSError, ValueError) as exc:
            messagebox.showerror('计划未保存', str(exc), parent=window)
            return
        window.destroy()

    for box in boxes:
        box.bind('<<ListboxSelect>>', preview)
    guide = tk.StringVar(value=next(iter(SIDE_GUIDES)))
    ttk.Combobox(pane, values=list(SIDE_GUIDES), textvariable=guide, state='readonly',
                 width=14).grid(row=4, column=0, sticky='w')

    def fill_suggestions():
        recommendation = suggested_swaps(base, guide.get())
        if not recommendation['incoming']:
            summary.set('现有副卡组没有这类对局的推荐交换，可以手动选牌。')
            return
        for key, cards, box in zip(keys, base, boxes):
            box.selection_clear(0, 'end')
            pending = list(recommendation[key])
            for i, cid in enumerate(cards):
                if cid in pending:
                    box.selection_set(i)
                    pending.remove(cid)
        title.set('对阵' + guide.get())
        preview()

    ttk.Button(pane, text='填入建议', command=fill_suggestions).grid(row=4, column=1, sticky='w')
    ttk.Button(pane, text='确认并保存计划', command=save).grid(row=4, column=2, sticky='e')
    preview()
    return window


def review_menu(root, trace_root, embedded=False):
    from combo_skills.board import name as card_name
    latest = recent_decisions(trace_root)
    if latest is None:
        if embedded:
            ttk.Label(root, text='暂无逐手记录。完成一局托管或陪练后，点击刷新。').pack(pady=40)
            return
        messagebox.showinfo('复盘最近一局', '还没有逐手记录。用新版启动一局后再打开复盘。', parent=root)
        return None
    path, game, result, rows = latest
    window = root if embedded else tk.Toplevel(root)
    title_text = f'对局复盘 · 第 {game} 局 · {result}'
    if embedded:
        ttk.Label(window, text=title_text).pack(anchor='w', padx=12)
    else:
        window.title(title_text)
        window.geometry('930x585')
    frame = ttk.Frame(window, padding=12)
    frame.pack(fill='both', expand=True)
    frame.columnconfigure(1, weight=1)
    frame.rowconfigure(0, weight=1)
    turns = tk.Listbox(frame, width=40, exportselection=False)
    turns.grid(row=0, column=0, sticky='ns')
    detail = tk.Text(frame, wrap='word', state='disabled', padx=12, pady=8)
    detail.grid(row=0, column=1, sticky='nsew', padx=(10, 0))
    scroll = ttk.Scrollbar(frame, command=turns.yview)
    turns.configure(yscrollcommand=scroll.set)
    scroll.grid(row=0, column=0, sticky='nse')
    marks = {}
    marks_file = path.with_suffix('.marks.jsonl')
    if marks_file.is_file():
        import json
        for line in marks_file.read_text(encoding='utf-8').splitlines():
            try:
                mark = json.loads(line)
                if mark['game'] == game:
                    marks[mark['decision']] = mark['note']
            except (ValueError, KeyError):
                continue

    def title(row):
        return f'{"★ " if row["step"] in marks else ""}T{row["turn"]} · 第 {row["step"]} 手 · {row["prompt"]}'

    for row in rows:
        turns.insert('end', title(row))

    def show(*_):
        index = turns.curselection()
        if not index:
            return
        row = rows[index[0]]
        lines = [f'Bot 首选  {row["default"]}', f'实际决定  {row["final"]}',
                 f'AI  {row["ai"]}', f'LP  {row.get("lp") or "未知"}']
        for key, label in (('hand', '手牌'), ('my_field', '我方怪兽'), ('opponent_field', '对方怪兽')):
            lines.append(f'{label}  ' + ('、'.join(card_name(c) if c else '未知' for c in row[key]) or '空'))
        lines.extend(['', '引擎候选', *(row['candidates'] or ['该提示由本地策略计算应答'])])
        if row['step'] in marks:
            lines.extend(['', '错手备注  ' + marks[row['step']]])
        detail.configure(state='normal')
        detail.delete('1.0', 'end')
        detail.insert('1.0', '\n'.join(lines))
        detail.configure(state='disabled')

    def mark():
        index = turns.curselection()
        if not index:
            return
        i = index[0]
        row = rows[i]
        note = simpledialog.askstring('标记错手', '这一手的问题或你希望的动作', parent=window,
                                      initialvalue=marks.get(row['step'], ''))
        if note is None:
            return
        try:
            mark_decision(path, game, row['step'], note.strip() or '需要复查')
        except OSError as exc:
            messagebox.showerror('无法保存标记', str(exc), parent=window)
            return
        marks[row['step']] = note.strip() or '需要复查'
        turns.delete(i)
        turns.insert(i, title(row))
        turns.selection_set(i)
        show()

    turns.bind('<<ListboxSelect>>', show)
    turns.selection_set(0)
    show()
    ttk.Button(frame, text='标记这手为错手', command=mark).grid(row=1, column=1, sticky='e', pady=(10, 0))
    return window


def bot_management(root, deck, on_save=None, on_refresh=None):
    import json
    import queue
    import threading
    import bot_designer as designer

    import paths
    from bot_profiles import BOT_NAMES, suggested_bot
    main, extra, side = read_ydk(deck) if Path(deck).is_file() else ([], [], [])
    window = tk.Toplevel(root)
    window.title('Agent数据库')
    from bot_library import library
    window.geometry('830x640')
    book = ttk.Notebook(window)
    book.pack(fill='both', expand=True)
    installed = ttk.Frame(book)
    book.add(installed, text='已安装bot')
    pane = ttk.Frame(book, padding=16)
    book.add(pane, text='设计与优化')
    from spirit_panel import factory_panel
    workspace = ttk.Notebook(book)
    book.add(workspace, text='自动训练')
    import agent_training
    def inspect_rules(profile):
        if not messagebox.askyesno('审核候选规则','用候选规则替换编辑器草稿？只有点击保存并启用才会更新 Bot。',parent=window):return
        show_draft(profile)
        status.set('候选规则尚未验证，保存前请检查优先级和适用条件。')
        book.select(pane)
    agent_training.panel(workspace,lambda:deck,inspect_rules)
    review = ttk.Frame(workspace)
    pool = tk.Frame(workspace)
    workspace.add(review, text='最近一局复盘')
    workspace.add(pool, text='路线求解与验证')
    content = ttk.Frame(review)

    def reload_review():
        for child in content.winfo_children():
            child.destroy()
        try:
            review_menu(content, Path(paths.HOME) / 'logs' / 'audit', embedded=True)
        except (OSError, ValueError) as exc:
            ttk.Label(content, text=f'无法读取复盘：{exc}').pack(pady=20)

    ttk.Button(review, text='刷新复盘', command=reload_review).pack(anchor='e', padx=12, pady=5)
    content.pack(fill='both', expand=True)
    review.bind('<Map>', lambda event: reload_review() if event.widget == review else None)
    factory_panel(pool)
    heading = tk.StringVar()
    bar = ttk.Frame(pane)
    bar.pack(fill='x')
    ttk.Label(bar, textvariable=heading).pack(side='left')
    names = ttk.Frame(pane)
    names.pack(fill='x', pady=6)
    bot_name = tk.StringVar()
    filename = tk.StringVar()
    for label, variable in [('Bot 名称', bot_name), ('文件名', filename)]:
        ttk.Label(names, text=label).pack(side='left', padx=(0, 6))
        ttk.Entry(names, textvariable=variable, width=25).pack(side='left', fill='x', expand=True, padx=(0, 10))
    ttk.Label(pane, text='按顺序匹配可用操作。每副卡表启用一份规则，其他决策交给基础 Bot。').pack(anchor='w')
    actions = {'发动': 'Activate', '连锁': 'Chain', '通常召唤': 'Summon', '特殊召唤': 'SpSummon',
               '盖放怪兽': 'SetMonster', '盖放魔陷': 'SetSpell', '改变表示': 'Repos'}
    conditions = {'任何时候': 'always', '我方回合': 'own_turn', '对方回合': 'enemy_turn',
                  '对手有怪兽': 'opp_monster', '对手有后场': 'opp_backrow', '我方无怪兽': 'own_empty'}
    rule_row = ttk.Frame(pane)
    rule_row.pack(fill='x', pady=6)
    card = ttk.Combobox(rule_row, state='readonly', width=25)
    card.pack(side='left', fill='x', expand=True)
    action = ttk.Combobox(rule_row, state='readonly', values=list(actions), width=10)
    condition = ttk.Combobox(rule_row, state='readonly', values=list(conditions), width=12)
    for selector in (action, condition):
        selector.pack(side='left', padx=4)
        selector.current(0)
    ttk.Label(pane, text='AI 设计要求（选填）').pack(anchor='w')
    instructions = tk.Text(pane, height=2, wrap='word')
    instructions.pack(fill='x', pady=4)
    editor = tk.Text(pane, wrap='word', height=7)
    editor.pack(fill='both', expand=True)
    status = tk.StringVar()
    loaded = None
    loaded_file = None
    initial_names = None

    def read_draft():
        data = json.loads(editor.get('1.0', 'end'))
        if not isinstance(data, dict):
            raise ValueError('规则编辑区需要 JSON 对象。')
        data['name'] = bot_name.get()
        return designer.validate(data, main, extra)

    def show_draft(profile):
        data = dict(profile)
        data.pop('name', None)
        editor.delete('1.0', 'end')
        editor.insert('1.0', json.dumps(data, ensure_ascii=False, indent=2))

    def add_rule():
        if card.current() < 0:
            status.set('请先选择卡组和卡片。')
            return
        try:
            profile = read_draft()
            rule = dict(card=int(card.get().rsplit(' ', 1)[-1]),
                        action=actions[action.get()], when=conditions[condition.get()])
            if rule in profile['rules']:
                raise ValueError('已有这条规则。')
            profile['rules'].append(rule)
            show_draft(designer.validate(profile, main, extra))
            editor.see('end')
            status.set('已加入草稿。可继续添加规则，或保存并启用。')
        except ValueError as exc:
            status.set(str(exc))

    ttk.Button(rule_row, text='添加规则', command=add_rule).pack(side='left')
    def dirty():
        return (editor.edit_modified() or instructions.get('1.0', 'end').strip()
                or initial_names != (bot_name.get(), filename.get()))

    def load():
        nonlocal loaded, loaded_file, initial_names
        existing = loaded = designer.load_profile(main, extra)
        current = existing or {'name': Path(deck).stem, 'rules': [], 'side_note': ''}
        heading.set(f'{Path(deck).stem} · 基础策略 {BOT_NAMES[suggested_bot(main)]}' if main else '请选择新建 Bot')
        from combo_skills.board import name as card_name
        card.configure(values=[f'{card_name(cid)}  {cid}' for cid in dict.fromkeys(main + extra)])
        if main:
            card.current(0)
        else:
            card.set('')
        loaded_file = designer.path_for(main, extra) if existing else None
        bot_name.set(current['name'])
        filename.set(loaded_file.name if loaded_file else Path(deck).stem + '.json')
        initial_names = bot_name.get(), filename.get()
        instructions.delete('1.0', 'end')
        show_draft(current)
        editor.edit_modified(False)
        status.set('已载入已有 Bot，可继续优化。' if existing else '选择 AI 设计或手动填写规则，保存后自动绑定主卡和额外。')

    def create(target=None):
        nonlocal deck, main, extra, side
        from bot_profiles import REGISTRY, GENERIC
        def matches(cards):
            if not target:
                return True
            if target.suffix == '.json':
                return designer.path_for(*cards[:2]) == target
            if target.name == GENERIC:
                return suggested_bot(cards[0]) == 'bot_generic'
            return REGISTRY.get(suggested_bot(cards[0]), {}).get('path') == target

        if target and main and matches((main,extra,side)):
            book.select(pane)
            return
        path = filedialog.askopenfilename(parent=window, title=('优化 Bot · 选择对应卡组' if target else '新建 Bot · 选择卡组'),
            initialdir=str(paths.client_deck_dir() or Path(deck).parent), filetypes=[('游戏王卡组', '*.ydk')])
        if not path:
            return
        try:
            cards = read_ydk(path)
            if not cards[0]:
                raise ValueError('卡组缺少主卡。')
            if not matches(cards):
                raise ValueError('这副卡组与所选 Bot 不匹配。')
        except (OSError, ValueError) as exc:
            messagebox.showerror('无法载入卡组',str(exc),parent=window)
            return
        if dirty() and not messagebox.askyesno(
                '切换卡组', '放弃当前草稿和输入的要求？', parent=window):
            return
        book.select(pane)
        deck = path
        main, extra, side = cards
        load()

    def update_identity(profile):
        nonlocal loaded, loaded_file, initial_names
        loaded = profile
        loaded_file = designer.path_for(main, extra)
        if bot_name.get() == initial_names[0]:
            bot_name.set(profile['name'])
        if filename.get() == initial_names[1]:
            filename.set(loaded_file.name)
        initial_names = profile['name'], loaded_file.name

    def sync_library():
        if on_refresh:
            on_refresh()
        if initial_names is None or not dirty():
            load()
        elif loaded:
            renamed = designer.load_profile(main, extra)
            if renamed and dict(renamed, name=loaded['name']) == loaded:
                update_identity(renamed)

    refresh = library(installed, lambda: (main, extra), sync_library, create)
    new_button = ttk.Button(bar, text='新建 Bot', command=create)
    new_button.pack(side='right')
    ttk.Label(pane, textvariable=status, wraplength=710).pack(anchor='w', pady=5)
    buttons = ttk.Frame(pane)
    buttons.pack(fill='x')
    result = queue.Queue()

    def generate():
        if not main:
            status.set('请先点击新建 Bot 选择卡组。')
            return
        try:
            previous = read_draft()
        except ValueError:
            status.set('请检查 Bot 名称和规则内容。')
            return
        request = instructions.get('1.0', 'end').strip()
        for button in (new_button, save_button, generate_button):
            button.configure(state='disabled')
        book.tab(installed, state='disabled')
        book.tab(workspace, state='disabled')
        editor.configure(state='disabled')
        for control in rule_row.winfo_children():
            control.state(['disabled'])
        status.set('正在请求模型…')

        def run():
            try:
                result.put((designer.generate(main, extra, side, request, previous), None))
            except Exception as exc:
                result.put((None, str(exc)))

        def poll():
            try:
                profile, error = result.get_nowait()
            except queue.Empty:
                window.after(100, poll)
                return
            for button in (new_button, save_button, generate_button):
                button.configure(state='normal')
            book.tab(installed, state='normal')
            book.tab(workspace, state='normal')
            editor.configure(state='normal')
            for control in rule_row.winfo_children():
                control.state(['!disabled'])
            if error:
                status.set(error)
            else:
                show_draft(profile)
                status.set('草稿已生成，请审阅后保存。')

        threading.Thread(target=run, daemon=True).start()
        window.after(100, poll)

    def save():
        nonlocal loaded, loaded_file, initial_names
        try:
            if not main or read_ydk(deck)[:2] != (main, extra):
                raise ValueError('请重新选择卡组，卡表为空或已改变。')
            profile = read_draft()
            if not profile['rules'] and not loaded:
                raise ValueError('请先生成或填写至少一条规则。')
            saved = designer.load_profile(main, extra)
            current_file = designer.path_for(main, extra) if saved else None
            if (loaded != saved or loaded_file != current_file) and not messagebox.askyesno(
                    '规则已更改','该卡表的已安装规则已改变，仍要用当前草稿覆盖吗？',parent=window):
                return
            loaded_file = designer.save(profile, main, extra, filename.get())
            loaded = profile
            filename.set(loaded_file.name)
            bot_name.set(profile['name'])
            initial_names = bot_name.get(), filename.get()
            editor.edit_modified(False)
            refresh(loaded_file)
            if on_save:
                on_save(deck)
            status.set('已保存并绑定当前卡表。')
        except (OSError, ValueError) as exc:
            status.set(str(exc))

    generate_button = ttk.Button(buttons, text='AI 设计／优化', command=generate)
    generate_button.pack(side='left')
    save_button = ttk.Button(buttons, text='保存并启用', command=save)
    save_button.pack(side='right')
    return window
