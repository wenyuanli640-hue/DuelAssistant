# -*- coding: utf-8 -*-
"""知识库表格的**数据层**（无 GUI）：读表 / 写回单行 / 校验 / 编译 / 卡号反显。

## 为什么单独一层

`kb_build.py` 是「整份 TSV → JSON」的批处理，适合命令行；启动器里的编辑器
需要**行级**操作（只改这一行、只删这一条），而且要在打字时就告诉我
"这个卡号是啥卡、系统原本判它是什么"。

所以这里只做三件事，一件都不多：

    read_*()   把表读成 dict（带真实行号，方便删改）
    save_*()   校验通过后**就地替换那一行**，其余注释/顺序原样保留
    build()    调 kb_build 编译；校验规则与命令行**完全同一套**（不复制一份）

🔴 校验不自己写一套规则：把这一行拼成临时 TSV 扔给 `kb_build.build_overrides`
   跑 dry-run。这样"GUI 能存"和"命令行能编"永远等价，不会出现两套标准。
"""
import os
import shutil
import tempfile

import kb_build as KB
import tactic_packs as TP

BASE = os.path.dirname(os.path.abspath(__file__))


# 🔴🔴 2026-11-01：`SKILLS` 不再是写死的三项。
#    以前 kb_store 硬编码 ['generic','six_samurai','meta_beat']，而 launcher
#    扫的是 learned/ ⇒ 新建战术包只在「自动决斗」里出现，卡组战术包页看不到、
#    也不能编辑（用户实测）。现在统一走 tactic_packs 这个唯一真源。
#    用模块级 __getattr__ 动态返回，是为了不改动三处 `for k in S.SKILLS`
#    的老写法 —— 每次读都是最新列表，新建/导入完立刻生效。
def __getattr__(name):
    if name == 'SKILLS':
        return TP.keys()
    raise AttributeError('kb_store 没有属性 %r' % name)

ROLE_COLS = ('cid', 'name', 'role', 'value', 'threat', 'sacrifice_cost', 'note')
NOTE_COLS = ('cid', 'name', 'skill', 'order', 'no_chain', 'priority',
             'target', 'when', 'effects', 'use', 'stack', 'cost_return_self')

ROLE_HEADER = '卡号\t卡名\trole\tvalue\tthreat\tsacrifice_cost\t依据'
NOTE_HEADER = ('卡号\t卡名\t战术包\torder\tno_chain\tpriority\ttarget\t'
               'when\teffects\t用法\tstack\tcost_return_self')


# ---------------------------------------------------------------- 读表
def _read_raw(path):
    """整份文件按行读（保留注释与空行）→ [str]，末尾不带换行。"""
    if not os.path.exists(path):
        return []
    with open(path, encoding='utf-8-sig') as f:
        return [ln.rstrip('\r\n') for ln in f]


def _is_data(cells):
    """这一行是不是数据行（跳过空行 / # 注释 / 含「示例」的表头 / 真表头）。"""
    if not cells or not cells[0].strip():
        return False
    first = cells[0].strip()
    if first.startswith('#'):
        return False
    if '示例' in first:
        return False
    if first == '卡号':
        return False
    return True


def role_rows():
    """→ [{cid,name,role,value,sacrifice_cost,note,line,raw}]，line 为真实行号。"""
    out = []
    for i, ln in enumerate(_read_raw(KB.ROLE_TABLE), 1):
        cells = ln.split('\t')
        if not _is_data(cells):
            continue
        cells = [c.strip() for c in cells]
        cid = _int(cells[0])
        if cid is None:
            continue
        out.append({
            'cid': cid, 'name': _at(cells, 1), 'role': _at(cells, 2),
            'value': _at(cells, 3), 'threat': _at(cells, 4),
            'sacrifice_cost': _at(cells, 5), 'note': _at(cells, 6),
            'line': i, 'raw': ln,
        })
    return out


def _global_on():
    v = os.environ.get('YGO_CARD_NOTES_GLOBAL', '1')
    return str(v).strip().lower() not in ('0', 'false', 'off', 'no')


def _notes_dir():
    """卡说明 JSON 所在目录。

    🔴 必须走 `KB.NOTES_DIR` 而不是 `card_notes._DIR`：
       测试会把 KB.NOTES_DIR 指到临时目录，若这里写死项目目录，
       测试就会**真的改到项目里的 all.json**（曾经把「六武之门」
       写成空壳，六武众展开当场断掉）。
    """
    d = getattr(KB, 'NOTES_DIR', None)
    if d:
        return d
    import combo_skills.card_notes as CN
    return CN._DIR


def _read_all():
    import json
    p = os.path.join(_notes_dir(), 'all.json')
    try:
        with open(p, encoding='utf-8') as f:
            d = json.load(f)
    except Exception:
        return {}
    return {k: v for k, v in d.items()
            if not k.startswith('_') and isinstance(v, dict)}


def _write_all(d):
    import json
    os.makedirs(_notes_dir(), exist_ok=True)
    with open(os.path.join(_notes_dir(), 'all.json'), 'w',
              encoding='utf-8') as f:
        json.dump(d, f, ensure_ascii=False, indent=2)


def pack_cards(skill):
    try:
        import combo_skills.card_notes as CN
        return CN.pack_cards(skill)
    except Exception:
        return set()


def _note_rows_global():
    try:
        import combo_skills.card_notes as CN
        CN.reload_all()
    except Exception:
        pass
    d = _read_all()
    out = []
    for cid, v in d.items():
        r = {'cid': cid, 'skill': 'generic', 'name': v.get('name') or ''}
        for k in ('order', 'no_chain', 'priority', 'target',
                  'when', 'effects', 'use', 'stack', 'cost_return_self'):
            r[k] = v.get(k) if v.get(k) not in (None, '') else ''
        out.append(r)
    return out


def note_rows():
    if _global_on():
        rows = _note_rows_global()
        if rows or _read_all():
            return rows
        # 还没编译过（没有 all.json）/ 全新环境：回落到 TSV，别给用户一个空列表。
        # `kb_build.build()` 一跑就会生成 all.json。
    return _note_rows_tsv()


def _note_rows_tsv():
    out = []
    for i, ln in enumerate(_read_raw(KB.NOTE_TABLE), 1):
        cells = ln.split('\t')
        if not _is_data(cells):
            continue
        cells = [c.strip() for c in cells]
        cid = _int(cells[0])
        if cid is None:
            continue
        out.append({
            'cid': cid, 'name': _at(cells, 1), 'skill': _at(cells, 2) or 'generic',
            'order': _at(cells, 3), 'no_chain': _at(cells, 4),
            'priority': _at(cells, 5), 'target': _at(cells, 6),
            'when': _at(cells, 7), 'effects': _at(cells, 8), 'use': _at(cells, 9),
            'stack': _at(cells, 10), 'cost_return_self': _at(cells, 11),
            'line': i, 'raw': ln,
        })
    return out


def _at(cells, i):
    return cells[i].strip() if i < len(cells) else ''


def _int(s):
    try:
        return int(str(s).strip())
    except (TypeError, ValueError):
        return None


# ---------------------------------------------------------------- 单行 → TSV
def role_line(rec):
    return '\t'.join([
        str(rec.get('cid') or '').strip(),
        _clean(rec.get('name')),
        _clean(rec.get('role')),
        _num(rec.get('value')),
        _num(rec.get('threat')),
        _num(rec.get('sacrifice_cost')),
        _clean(rec.get('note')),
    ])


def note_line(rec):
    return '\t'.join([
        str(rec.get('cid') or '').strip(),
        _clean(rec.get('name')),
        _clean(rec.get('skill')) or 'generic',
        _clean(rec.get('order')),
        _clean(rec.get('no_chain')),
        _num(rec.get('priority')),
        _clean(rec.get('target')),
        _clean(rec.get('when')),
        _clean(rec.get('effects')),
        _clean(rec.get('use')),
        _clean(rec.get('stack')),
        _clean(rec.get('cost_return_self')),
    ])


def _clean(v):
    if v is None:
        return ''
    return str(v).replace('\t', ' ').replace('\n', ' ').replace('\r', ' ').strip()


def _num(v):
    s = _clean(v)
    if not s:
        return ''
    try:
        f = float(s)
    except ValueError:
        return s                      # 留给校验去报错，别在这里吞掉
    return '%g' % f


# ---------------------------------------------------------------- 校验
def validate(kind, rec):
    """→ (errors, warns)。**唯一的校验入口**，内部就是跑一遍真正的编译器。

    🔴 卡号先在这里挡一道：编译器对"空卡号"是**静默跳过**（批处理时合理），
       但在界面上等于"点了保存却什么都没发生"，必须当场报错。
    """
    if _int(rec.get('cid')) is None:
        return (['卡号必须填，而且是纯数字（.ydk 里那一串）'], [])

    if kind == 'role':
        header, line, fn = ROLE_HEADER, role_line(rec), KB.build_overrides
        fname = '01_卡角色.tsv'
    else:
        header, line, fn = NOTE_HEADER, note_line(rec), KB.build_notes
        fname = '02_卡用法.tsv'

    KB._errors[:] = []
    KB._warns[:] = []
    td = tempfile.mkdtemp(prefix='kbchk_')
    try:
        with open(os.path.join(td, fname), 'w', encoding='utf-8', newline='\n') as f:
            f.write(header + '\n' + line + '\n')
        fn(td, dry=True)
        return list(KB._errors), list(KB._warns)
    finally:
        shutil.rmtree(td, ignore_errors=True)
        KB._errors[:] = []
        KB._warns[:] = []


# ---------------------------------------------------------------- 写单行
def save(kind, rec):
    """校验 → 写回表 → 编译。返回 (ok, errors, warns)。

    🔴 有错误时**表也不动**（先校验后落盘）：半条写进去比不写更难查。
    """
    errs, warns = validate(kind, rec)
    if errs:
        return False, errs, warns

    if kind == 'note' and _global_on():
        return _save_note_global(rec, warns)

    if kind == 'role':
        path, newline, key = KB.ROLE_TABLE, role_line(rec), ('cid',)
    else:
        path, newline, key = KB.NOTE_TABLE, note_line(rec), ('cid', 'skill')

    lines = _read_raw(path)
    if not lines:
        lines = [(ROLE_HEADER if kind == 'role' else NOTE_HEADER)]

    target = _index_of(lines, kind, rec)
    if target is None:
        lines.append(newline)
    else:
        lines[target] = newline

    _write(path, lines)

    ok, e2, w2 = build()
    return ok, e2, list(warns) + list(w2)


def _eff_store(v):
    """界面填的 effects 文本 → `all.json` 里该存的 **dict**。

    🔴 运行时读的是 dict：`card_notes` 用 `(note.get('effects') or {}).get('0')`，
       `yesno.py` 直接当映射用。存成字符串**不会报错**，只会让"多效果取舍"
       静默失效（该用效果 0 的时候还是发效果 1）。
       表格格式：`序号:优先级:用法:条件`，多条用 `|` 分隔（kb_build.parse_effects）。
    """
    if isinstance(v, dict):
        return v
    txt = str(v or '').strip()
    if not txt:
        return ''
    try:
        d = KB.parse_effects(txt, '界面保存')
    except Exception:                                    # noqa: BLE001
        d = None
    return d if d else ''


def _save_note_global(rec, warns):
    """全局单档案保存：写 card_notes/all.json，并把这张卡加进当前包名单。

    🔴🔴 只写表单里**真有值**的字段，空的不动（除非调用方标明这是在"改一条
    已存在的记录"—— 见 rec['_had']）。踩过一次：一次空白表单保存把
    「六武之门」整条写成 `{"order":"post"}`，卡名/优先级/效果全没了，
    门不再"通招前先摆"，六武众展开当场断掉（test_card_notes 崩在 IndexError）。
    """
    import json
    import combo_skills.card_notes as CN
    d = _read_all()
    cid = str(int(rec['cid']))
    e = dict(d.get(cid) or {})
    # `_had` = 用户是从列表里**选中一条再来改**的。只有这种情况，"留空"
    # 才真的表示"清掉这一栏"；从「＋新填一条」进来时留空 = 没填，别删。
    had = bool(rec.get('_had'))
    for k in ('order', 'no_chain', 'priority', 'target',
              'when', 'effects', 'use', 'stack', 'cost_return_self'):
        v = rec.get(k)
        if v in (None, ''):
            if had:
                e.pop(k, None)
            continue
        if k == 'effects':
            v = _eff_store(v)
            if v in (None, ''):
                continue
        elif k == 'cost_return_self':
            # 存成布尔：combos._script_refs_cost_return 直接读真值
            s = str(v).strip().lower()
            if s in ('1', 'true', 'yes', '是'):
                v = True
            elif s in ('0', 'false', 'no', '否'):
                if had:
                    e.pop(k, None)
                continue
            else:
                continue
        e[k] = v
    # 卡名任何情况下都不许丢：它是列表、溯源、combo 里显示的依据。
    nm = (rec.get('name') or '').strip() or e.get('name') or ''
    if nm:
        e['name'] = nm
    # 🔴 只有"这次真的填了优先级"才升级 _pri_active。它决定这张卡能不能
    #    压过卡组自己的优先级表 —— 无条件设 True 就是 9.7% vs 41.9% 那次事故
    #    的形状（旋风/黑洞全被放开）。
    if rec.get('priority') not in (None, ''):
        e['_pri_active'] = True
    else:
        e.setdefault('_pri_active', False)
    d[cid] = e
    _write_all(d)
    sk = (rec.get('skill') or 'generic').strip()
    if sk and sk != 'generic':
        _add_pack_card(sk, cid)
    _mirror_note(cid, e, sk)
    CN.reload_all()
    return True, [], list(warns)


def _mirror_note(cid, entry, sk):
    """把界面改的这条也写回分层 JSON，免得下次 `kb_build` 重算 all.json 时抹掉。

    · 这张卡本来就在 `generic.json` 里 → 写回 generic（重算时 generic 胜出）
    · 否则写回当前包的 `<包>.json`（重算时"generic 没有 → 拿包的"）
    🔴 不镜像的后果实测过：界面上改完一条，跑一次「编译」就回到旧值，
       用户会以为"界面保存不了"。
    """
    import json
    import combo_skills.card_notes as CN

    def _load(p):
        try:
            with open(p, encoding='utf-8') as f:
                return json.load(f) or {}
        except Exception:
            return {}

    gen_path = os.path.join(_notes_dir(), 'generic.json')
    target = os.path.join(_notes_dir(), (sk or 'generic') + '.json')
    if str(cid) in _load(gen_path):
        target = gen_path
    table = _load(target)
    table[str(cid)] = dict(entry)
    with open(target, 'w', encoding='utf-8') as f:
        json.dump(table, f, ensure_ascii=False, indent=2)


def _add_pack_card(sk, cid):
    import json
    import combo_skills.card_notes as CN
    p = os.path.join(_notes_dir(), 'packs', sk + '.json')
    os.makedirs(os.path.dirname(p), exist_ok=True)
    d = {}
    if os.path.exists(p):
        try:
            with open(p, encoding='utf-8') as f:
                d = json.load(f)
        except Exception:
            d = {}
    cards = [str(c) for c in (d.get('cards') or [])]
    if str(cid) not in cards:
        cards.append(str(cid))
    d['_pack'] = sk
    d['cards'] = cards
    with open(p, 'w', encoding='utf-8') as f:
        json.dump(d, f, ensure_ascii=False, indent=2)


def _delete_note_global(cid):
    """全局单档案删除：从 all.json 删掉，并从所有包名单里移除。"""
    import json
    import combo_skills.card_notes as CN
    k = str(int(cid))
    d = _read_all()
    if k not in d:
        return False, '表里没有这一条（可能已被删过）'
    del d[k]
    _write_all(d)
    pdir = os.path.join(_notes_dir(), 'packs')
    if os.path.isdir(pdir):
        for fn in os.listdir(pdir):
            if not fn.endswith('.json'):
                continue
            fp = os.path.join(pdir, fn)
            try:
                with open(fp, encoding='utf-8') as f:
                    pd = json.load(f)
            except Exception:
                continue
            cards = [str(c) for c in (pd.get('cards') or [])]
            nc = [c for c in cards if c != k]
            if nc != cards:
                pd['cards'] = nc
                with open(fp, 'w', encoding='utf-8') as f:
                    json.dump(pd, f, ensure_ascii=False, indent=2)
    # 分层 JSON 也要删：否则下次 `kb_build` 重算 all.json 会把它复活。
    for fn in os.listdir(_notes_dir()) if os.path.isdir(_notes_dir()) else []:
        if not fn.endswith('.json') or fn in ('all.json',):
            continue
        fp = os.path.join(_notes_dir(), fn)
        try:
            with open(fp, encoding='utf-8') as f:
                d2 = json.load(f)
        except Exception:
            continue
        if isinstance(d2, dict) and k in d2:
            d2.pop(k, None)
            with open(fp, 'w', encoding='utf-8') as f:
                json.dump(d2, f, ensure_ascii=False, indent=2)
    CN.reload_all()
    return True, '已删除'


def _index_of(lines, kind, rec):
    """找到要替换的那一行的下标（文件里第几个元素）。"""
    cid = _int(rec.get('cid'))
    skill = _clean(rec.get('skill')).lower() or 'generic'
    for i, ln in enumerate(lines):
        cells = ln.split('\t')
        if not _is_data([c.strip() for c in cells]):
            continue
        if _int(cells[0]) != cid:
            continue
        if kind == 'note':
            got = _at(cells, 2).lower() or 'generic'
            if got != skill:
                continue
        return i
    return None


def delete(kind, cid, skill=None):
    """删掉一条知识（表里的行 + 已编译进 JSON 的那一条）。→ (ok, msg)。

    🔴 必须两边都删：编译器是「合并」语义（表里没有的保留 JSON 原样），
       所以只删 TSV 行的话，JSON 里那条会**继续生效** —— 看起来删了其实没删。
    """
    if kind == 'note' and _global_on():
        return _delete_note_global(cid)
    path = KB.ROLE_TABLE if kind == 'role' else KB.NOTE_TABLE
    rec = {'cid': cid}
    if kind == 'note':
        rec['skill'] = skill or 'generic'
    lines = _read_raw(path)
    i = _index_of(lines, kind, rec)
    if i is None:
        # 表里没有、但编译结果里有（手改过 JSON，或历史上删漏了）—— 也清掉
        if _purge_json(kind, cid, skill):
            build()
            return True, '表里没有这一行，已从编译结果里删掉'
        return False, '表里没有这一条（可能已经被删过）'
    del lines[i]
    _write(path, lines)
    _purge_json(kind, cid, skill)
    ok, errs, _w = build()
    if not ok:
        return False, '删掉了，但编译报错：%s' % '；'.join(errs[:2])
    return True, '已删除'


def _purge_json(kind, cid, skill=None):
    """把已编译的 JSON 里那一条也去掉（不删表里别的卡）。"""
    try:
        cid = int(cid)
    except (TypeError, ValueError):
        return False
    if kind == 'role':
        path = KB.OVERRIDES
    else:
        path = os.path.join(KB.NOTES_DIR, (skill or 'generic') + '.json')
    d = KB.load_json(path)
    k = str(cid)
    if k not in d:
        return False
    del d[k]
    KB.save_json(path, d)
    return True


def _write(path, lines):
    if os.path.exists(path):
        shutil.copy2(path, path + '.bak')
    tmp = path + '.tmp'
    with open(tmp, 'w', encoding='utf-8', newline='\n') as f:
        f.write('\n'.join(lines).rstrip('\n') + '\n')
    os.replace(tmp, path)


# ---------------------------------------------------------------- 编译
def build(dry=False):
    """整份表 → JSON。→ (ok, errors, warns)。"""
    KB._errors[:] = []
    KB._warns[:] = []
    KB.build_overrides(KB.KB_DIR, dry)
    KB.build_notes(KB.KB_DIR, dry)
    errs, warns = list(KB._errors), list(KB._warns)
    KB._errors[:] = []
    KB._warns[:] = []
    return not errs, errs, warns


# ---------------------------------------------------------------- 卡号反显
def card_info(cid):
    """给界面的"填完卡号立刻告诉我这是啥"。

    → dict 或 None（卡库查不到这张）。字段：name/known/role/value/atk/def/
      level/monster/tuner/extra/desc/overridden/note
    """
    cid = _int(cid)
    if cid is None:
        return None
    from combo_skills import board as B
    nm = B.name(cid)
    known = nm != str(cid)
    if not known:
        return None

    role = value = None
    extra = False
    try:
        from combo_skills import card_roles as CR
        role = CR.runtime_role(cid)
        extra = CR.is_extra(cid)
    except Exception:
        pass
    try:
        from combo_skills import card_value as CV
        value = CV.value(cid)
    except Exception:
        pass

    ov = {}
    try:
        import json
        with open(os.path.join(BASE, 'card_overrides.json'), encoding='utf-8') as f:
            d = json.load(f)
        ov = d.get(str(cid)) or {}
    except Exception:
        ov = {}

    return {
        'cid': cid, 'name': nm, 'known': True, 'role': role, 'value': value,
        'atk': B.atk(cid), 'def': B.defence(cid), 'level': B.level(cid),
        'monster': B.is_monster(cid), 'tuner': B.is_tuner(cid), 'extra': extra,
        'desc': (B.desc(cid) or '').replace('\r', ' '),
        'overridden': bool(ov), 'note': ov.get('note') or '',
    }


def skill_label(key):
    # 🔴 名字必须和「自动决斗」下拉里的一致 —— 统一由 tactic_packs 提供。
    # 'generic' 现在是「单卡用法全局档案的默认视图」（所有写过用法的卡都在这儿），
    # 不再是"垫底的规则基础"，所以显示名是「通用战术包」。
    return TP.label(key)


# ---------------------------------------------------------------- 从卡组导入卡号
def read_ydk(path):
    """→ [卡号...]（主卡组 + 额外 + 副卡组，去重保序，跳过 # 注释）。"""
    out, seen = [], set()
    try:
        with open(path, encoding='utf-8', errors='ignore') as f:
            for ln in f:
                s = ln.strip()
                if not s or s.startswith('#') or s.startswith('!'):
                    continue
                if not s.isdigit():
                    continue
                cid = int(s)
                if cid not in seen:
                    seen.add(cid)
                    out.append(cid)
    except OSError:
        return []
    return out


def import_cards(cids, kind='role'):
    """把一批卡号加进表里（已存在的跳过）。→ (added, skipped)。

    只写「卡号 + 卡名」，role/value 留空 —— 空 role 不会覆盖任何东西，
    所以导入本身**不改变决策**，只是把待填清单铺在你面前。
    """
    existing = set()
    for r in (role_rows() if kind == 'role' else note_rows()):
        existing.add((r['cid'], r.get('skill') or ''))
    added = skipped = 0
    lines_add = []
    for cid in cids:
        info = card_info(cid)
        if not info:
            skipped += 1
            continue
        if kind == 'role':
            if (cid, '') in existing:
                skipped += 1
                continue
            lines_add.append('\t'.join([str(cid), info['name'], '', '', '', '', '']))
        else:
            if (cid, 'generic') in existing:
                skipped += 1
                continue
            lines_add.append('\t'.join([str(cid), info['name'], 'generic',
                                        '', '', '', '', '', '', '']))
        existing.add((cid, '' if kind == 'role' else 'generic'))
        added += 1
    if lines_add:
        path = KB.ROLE_TABLE if kind == 'role' else KB.NOTE_TABLE
        lines = _read_raw(path) or [
            (ROLE_HEADER if kind == 'role' else NOTE_HEADER)]
        lines.extend(lines_add)
        _write(path, lines)
        build()
    return added, skipped
