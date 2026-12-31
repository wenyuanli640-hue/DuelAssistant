# -*- coding: utf-8 -*-
"""知识库表格编译器：`知识库/*.tsv` → `card_overrides.json` + `card_notes/*.json`。

## 为什么要有这一层

`card_overrides.json` 是 JSON：改错一个逗号整份就失效（虽然有兜底，但会被
静默忽略），而且卡号是裸数字，人看不出是哪张卡。手填几百条时这很要命。

所以把**填表**和**存储**拆开：

    知识库/01_卡角色.tsv  ──┐
                            ├─▶ kb_build.py ─▶ card_overrides.json / card_notes/*.json
    知识库/02_卡用法.tsv  ──┘
    知识库/03_*.combo    ─────▶ combos_build.py（剧本，独立的编译器）

TSV 是纯文本、Excel 能开、卡名和理由都在同一行看得见，写错了报行号。

## 语义

  · **合并，不整体替换**：表里没有的卡，JSON 里原来的条目原样保留。
  · **表里有的卡覆盖 JSON**：同卡号以表为准（表是唯一事实源）。
  · **`#` 开头的行是注释**，空行忽略 —— 所以模板里可以留说明和示例。
  · **表头里带「示例」二字的行会被跳过**，方便把例子留着给人看。
  · 写盘前把原文件备份成 `<文件名>.bak`；`--check` 完全不写盘。

## 用法

    python kb_build.py                 # 编译并写盘
    python kb_build.py --check         # 只校验，报错但不写
    python kb_build.py --dir 知识库     # 指定表格目录

退出码：0 = 没有错误（警告不算），1 = 有错误（未写盘）。
"""
import argparse
import json
import os
import shutil
import sys

BASE = os.path.dirname(os.path.abspath(__file__))
KB_DIR = os.path.join(BASE, '知识库')
OVERRIDES = os.path.join(BASE, 'card_overrides.json')
NOTES_DIR = os.path.join(BASE, 'card_notes')

# ---------------------------------------------------------------- 合法取值
# 🔴 这几个元组必须和代码里的定义保持一致，改一处要改两处：
#    ROLES   ← combo_skills/card_overrides.py:ROLES
#    ORDERS  ← combo_skills/card_notes.py:order_of()
#    TARGETS ← combo_skills/card_notes.py:target_block_reason()
#    WHEN_KEYS ← combo_skills/card_notes.py:cond_ok()
ROLES = ('engine', 'extender', 'boss', 'interaction', 'removal',
         'protection', 'resource', 'beater', 'utility')
ORDERS = ('pre', 'post', 'never')
TARGETS = ('opp_monster', 'opp_field', 'opp_st_hit')
# 叠加：同一张卡对**同一目标**重复施加时有没有增量收益
#   no  = 没有（安全地带：第二张保护范围不变）→ 已有的在生效就不再发
#   yes = 有（恶魔之斧：第二张 +1000 攻击力照样叠）
#   不填 = 不知道 = 不限制
STACKS = ('no', 'yes')
# 回手 cost（cost_return_self）：这张卡的发动代价是「把己方场上一张卡弹回手」。
#   true  = 是（霞之谷的猎鹰 82199284 的攻击代价）；标了它，只要 combo 剧本
#           提到这张卡，就自动获得 cost_bounce 手术刀豁免（回手己方卡不再当自残拦）。
#   1/是 = 同 true；0/否/空 = 不标。
#   取值用 true 存进 all.json（combos._script_refs_cost_return 直接读真值）。
COST_RETURN_TRUE = ('1', 'true', 'yes', '是')
COST_RETURN_FALSE = ('0', 'false', 'no', '否', '')
WHEN_KEYS = ('turn',
             'min_my_monsters', 'max_my_monsters',
             'min_opp_monsters', 'max_opp_monsters',
             'min_opp_backrow', 'max_opp_backrow',
             'min_my_backrow', 'max_my_backrow',
             'can_battle', 'kill',
             'min_grave_setcode',
             # 荒行专用：这次能不能把被选中的那只怪消耗掉（同调/叠放）
             'asceticism_consumable',
             # ---- 事件类（2026-10-29 新增，见 card_notes._evt_ok）----
             'phase',
             'opp_act_from', 'opp_act_kind', 'opp_act_targets',
             'opp_summon_kind')

# `when` 里的布尔型键（表里写 1/0）。漏一个的表现是"这一条被静默丢掉"。
WHEN_BOOLS = ('can_battle', 'kill', 'asceticism_consumable')

# 事件类键的合法取值。**存盘/编译用这里的英文键**，界面只负责翻译成中文。
WHEN_ENUMS = {
    'phase': ('draw', 'standby', 'main', 'battle', 'main2', 'end', 'damage'),
    'opp_act_from': ('hand', 'field', 'grave', 'deck', 'banished', 'extra'),
    'opp_act_kind': ('monster', 'spell', 'trap'),
    'opp_act_targets': ('opp_grave', 'my_grave', 'opp_field', 'my_field'),
    'opp_summon_kind': ('normal', 'special', 'extra', 'flip'),
}

ROLE_TABLE = os.path.join(KB_DIR, '01_卡角色.tsv')
NOTE_TABLE = os.path.join(KB_DIR, '02_卡用法.tsv')

_errors = []
_warns = []


def err(msg):
    _errors.append(msg)


def warn(msg):
    _warns.append(msg)


# ---------------------------------------------------------------- 基础工具
def read_tsv(path):
    """读 TSV → [(行号, [单元格...])]。跳过空行、`#` 注释行、含「示例」的表头。"""
    rows = []
    if not os.path.exists(path):
        return rows
    # utf-8-sig：Excel 另存 UTF-8 会插 BOM，不剥掉第一列会变成 '\ufeff卡号'
    with open(path, encoding='utf-8-sig') as f:
        for i, ln in enumerate(f, 1):
            ln = ln.rstrip('\r\n')
            if not ln.strip():
                continue
            if ln.lstrip().startswith('#'):
                continue
            cells = [c.strip() for c in ln.split('\t')]
            if cells and '示例' in cells[0]:
                continue
            rows.append((i, cells))
    return rows


def load_json(path):
    try:
        with open(path, encoding='utf-8') as f:
            d = json.load(f)
        return d if isinstance(d, dict) else {}
    except FileNotFoundError:
        return {}
    except Exception as e:                       # noqa: BLE001
        warn('%s 读不动（%s），按空表处理' % (os.path.basename(path), e))
        return {}


def save_json(path, data):
    if os.path.exists(path):
        shutil.copy2(path, path + '.bak')
    tmp = path + '.tmp'
    with open(tmp, 'w', encoding='utf-8', newline='\n') as f:
        json.dump(data, f, ensure_ascii=False, indent=2)
        f.write('\n')
    os.replace(tmp, path)


def cell(cells, i):
    return cells[i].strip() if i < len(cells) else ''


def to_num(s, where, key):
    """空字符串 → None；不是数字 → 记错误并返回 None。"""
    if not s:
        return None
    try:
        return float(s)
    except ValueError:
        err('%s：%s 要填数字，现在是 %r' % (where, key, s))
        return None


def to_int(s, where, key):
    v = to_num(s, where, key)
    if v is None:
        return None
    if abs(v - int(v)) > 1e-9:
        err('%s：%s 要填整数，现在是 %r' % (where, key, s))
        return None
    return int(v)


def check_card(cid, where):
    """卡号必须在卡库里存在 —— 挡住手打错一位这种事。"""
    from combo_skills import board as B
    nm = B.name(cid)
    if nm == str(cid):
        err('%s：卡库里没有卡号 %d（是不是打错了？）' % (where, cid))
        return None
    return nm


def parse_when(s, where):
    """`turn=me;min_opp_backrow=1` → dict。"""
    if not s:
        return None
    out = {}
    for part in s.replace('；', ';').split(';'):
        part = part.strip()
        if not part:
            continue
        if '=' not in part:
            err('%s：when 的 %r 不是「键=值」' % (where, part))
            continue
        k, v = part.split('=', 1)
        k, v = k.strip(), v.strip()
        if k not in WHEN_KEYS:
            err('%s：when 里没有 %r 这个键（可用：%s）'
                % (where, k, ', '.join(WHEN_KEYS)))
            continue
        if k == 'turn':
            if v not in ('me', 'opp'):
                err('%s：turn 只能是 me / opp，现在是 %r' % (where, v))
                continue
            out[k] = v
        elif k in WHEN_ENUMS:
            # 事件类条件：值是一组固定英文枚举（中文只活在界面里）
            vv = v.lower()
            if vv not in WHEN_ENUMS[k]:
                err('%s：%s 只能是 %s，现在是 %r'
                    % (where, k, ' / '.join(WHEN_ENUMS[k]), v))
                continue
            out[k] = vv
        elif k == 'min_grave_setcode':
            # 语法：103d:4 —— 系列码:张数
            if ':' not in v:
                err('%s：min_grave_setcode 要写成「系列码:张数」，如 103d:4' % where)
                continue
            sc, n = v.split(':', 1)
            n = to_int(n, where, 'min_grave_setcode 的张数')
            if n is None:
                continue
            out[k] = {sc.strip().lower(): n}
        elif k in WHEN_BOOLS:
            out[k] = v in ('1', 'true', 'yes', '是', 'True')
        else:
            n = to_int(v, where, k)
            if n is not None:
                out[k] = n
    return out or None


def parse_effects(s, where):
    """`1:95:检索4个指示物:min_my_monsters=2|0:100:加攻` →

        {'1': {'priority': 95, 'use': '检索4个指示物',
               'when': {'min_my_monsters': 2}},
         '0': {'priority': 100, 'use': '加攻'}}

    四段都可省后半部分：`序号:优先级` 就够，`序号:优先级:用法` 也行，
    要加条件才写第四段。段内用半角冒号，所以**用法里不要写半角冒号**
    （写全角「：」）。多条效果用 `|` 或 `;` 分隔。
    """
    if not s:
        return None
    out = {}
    for part in s.replace('；', ';').split('|'):
        part = part.strip()
        if not part:
            continue
        bits = part.split(':', 3)
        if len(bits) < 2:
            err('%s：effects 的 %r 要写成「序号:优先级:用法:条件」' % (where, part))
            continue
        idx = to_int(bits[0], where, 'effects 序号')
        pri = to_int(bits[1], where, 'effects 优先级')
        if idx is None or pri is None:
            continue
        e = {'priority': pri}
        if len(bits) > 2 and bits[2].strip():
            e['use'] = bits[2].strip()
        if len(bits) > 3 and bits[3].strip():
            w = parse_when(bits[3], where + ' 的效果 %s' % idx)
            if w:
                e['when'] = w
        out[str(idx)] = e
    return out or None


def dump_when(w):
    """when dict → 表里的 `键=值;键=值`（parse_when 的逆运算）。"""
    if not w or not isinstance(w, dict):
        return ''
    out = []
    for k, v in w.items():
        if k == 'min_grave_setcode' and isinstance(v, dict):
            for sc, n in v.items():
                out.append('%s=%s:%s' % (k, sc, n))
        elif isinstance(v, bool):
            out.append('%s=%s' % (k, '1' if v else '0'))
        else:
            out.append('%s=%s' % (k, v))
    return ';'.join(out)


def dump_effects(d):
    """effects dict → 表里的 `序号:优先级:用法:条件`（parse_effects 的逆运算）。"""
    if not d or not isinstance(d, dict):
        return ''
    out = []
    for idx in sorted(d, key=lambda x: int(x) if str(x).isdigit() else 99):
        e = d[idx] if isinstance(d[idx], dict) else {}
        use = str(e.get('use') or '').replace('|', '／').replace(':', '：')
        w = dump_when(e.get('when'))
        out.append('%s:%s:%s:%s' % (idx, e.get('priority', ''), use, w)
                   if w else '%s:%s:%s' % (idx, e.get('priority', ''), use))
    return '|'.join(out)


# ---------------------------------------------------------------- 01 卡角色
def build_overrides(dirpath, dry):
    rows = read_tsv(os.path.join(dirpath, '01_卡角色.tsv'))
    if not rows:
        return 0
    table = load_json(OVERRIDES)
    seen = {}
    n_ok = 0
    for ln, cells in rows:
        where = '01_卡角色.tsv 第 %d 行' % ln
        if cell(cells, 0) == '卡号':          # 表头
            continue
        cid = to_int(cell(cells, 0), where, '卡号')
        if cid is None:
            continue
        if cid in seen:
            warn('%s：卡号 %d 在第 %d 行已经写过，这一行覆盖它'
                 % (where, cid, seen[cid]))
        seen[cid] = ln
        nm = check_card(cid, where)
        if nm is None:
            continue

        e = dict(table.get(str(cid)) or {})   # 保留原有条目，表里写的覆盖
        name = cell(cells, 1)
        e['name'] = name or e.get('name') or nm

        role = cell(cells, 2).lower()
        if role:
            if role not in ROLES:
                err('%s：role=%r 不合法（可用：%s）'
                    % (where, role, ', '.join(ROLES)))
            else:
                e['role'] = role
        for key, i in (('value', 3), ('threat', 4), ('sacrifice_cost', 5)):
            v = to_num(cell(cells, i), where, key)
            if v is not None:
                if key == 'value' and not (1.0 <= v <= 9.0):
                    warn('%s：value=%.2f 超出常理区间 1~8（档位最高是 boss 6.0）'
                         % (where, v))
                e[key] = v
        note = cell(cells, 6)
        if note:
            e['note'] = note

        if not any(k in e for k in ('role', 'value', 'threat', 'sacrifice_cost')):
            warn('%s：卡 %d 只填了名字/理由，没有任何生效字段，跳过' % (where, cid))
            continue
        table[str(cid)] = e
        n_ok += 1

    if not dry and n_ok:
        save_json(OVERRIDES, table)
    return n_ok


# ---------------------------------------------------------------- 02 卡用法
def build_notes(dirpath, dry):
    rows = read_tsv(os.path.join(dirpath, '02_卡用法.tsv'))
    if not rows:
        return 0
    # {战术包: {卡号: 条目}}，最后逐包合并进 card_notes/<包>.json
    per_skill = {}
    seen = {}
    n_ok = 0
    for ln, cells in rows:
        where = '02_卡用法.tsv 第 %d 行' % ln
        if cell(cells, 0) == '卡号':
            continue
        cid = to_int(cell(cells, 0), where, '卡号')
        if cid is None:
            continue
        skill = cell(cells, 2).lower() or 'generic'
        hit = (skill, cid)
        if hit in seen:
            warn('%s：%s 里的卡 %d 在第 %d 行已经写过，这一行覆盖它'
                 % (where, skill, cid, seen[hit]))
        seen[hit] = ln

        nm = check_card(cid, where)
        if nm is None:
            continue
        # 🔴 卡名和卡号对不上 = 这一行的所有条件都挂在**另一张卡**上。
        #    编译只看卡号，卡名只是给人看的 ⇒ 这种错永远不会报错，只会在
        #    实战里表现为"我明明配了黑洞，它从来没用过"。
        #    实测 2026-10-30 真表里就有两行：44095762 写成「黑洞」
        #    （其实是神圣防护罩）、12580477 写成「大风暴」（其实是雷击）。
        _nm_tab = cell(cells, 1)
        if _nm_tab and _nm_tab != nm:
            warn('%s：卡名「%s」和卡号 %d（%s）对不上 —— 条件会挂到「%s」身上。'
                 '卡名只是给人看的，真正生效的是卡号。'
                 % (where, _nm_tab, cid, nm, nm))

        e = {'name': cell(cells, 1) or nm}
        use = cell(cells, 9)
        if use:
            e['use'] = use

        order = cell(cells, 3).lower()
        if order:
            if order not in ORDERS:
                err('%s：order=%r 不合法（可用：%s）'
                    % (where, order, ', '.join(ORDERS)))
            else:
                e['order'] = order

        nc = cell(cells, 4)
        if nc:
            if nc.lower() in ('1', 'true', 'yes', '是'):
                e['no_chain'] = True
            elif nc.lower() in ('0', 'false', 'no', '否'):
                pass
            else:
                err('%s：no_chain 只填 1 或 0，现在是 %r' % (where, nc))

        pri = to_int(cell(cells, 5), where, 'priority')
        if pri is not None:
            e['priority'] = pri

        tgt = cell(cells, 6).lower()
        if tgt:
            if tgt not in TARGETS:
                err('%s：target=%r 不合法（可用：%s）'
                    % (where, tgt, ', '.join(TARGETS)))
            else:
                e['target'] = tgt

        when = parse_when(cell(cells, 7), where)
        if when:
            e['when'] = when

        stk = cell(cells, 10).lower()
        if stk:
            if stk not in STACKS:
                err('%s：stack=%r 不合法（可用：%s）'
                    % (where, stk, ', '.join(STACKS)))
            else:
                e['stack'] = stk

        crs = cell(cells, 11).strip()
        if crs:
            if crs.lower() in COST_RETURN_TRUE:
                e['cost_return_self'] = True
            elif crs.lower() not in COST_RETURN_FALSE:
                err('%s：cost_return_self 只填 1/0（true/false），现在是 %r'
                    % (where, crs))

        eff = parse_effects(cell(cells, 8), where)
        if eff:
            e['effects'] = eff

        if len(e) <= 1:
            warn('%s：卡 %d 除了名字没有任何内容，跳过' % (where, cid))
            continue
        per_skill.setdefault(skill, {})[str(cid)] = e
        n_ok += 1

    for skill, entries in sorted(per_skill.items()):
        path = os.path.join(NOTES_DIR, skill + '.json')
        if not dry:
            table = load_json(path)
            table.update(entries)
            os.makedirs(NOTES_DIR, exist_ok=True)
            save_json(path, table)
        # 提示：包没注册过就说明这份表暂时读不到
        if skill not in ('generic', 'six_samurai', 'meta_beat'):
            warn('战术包 %r 不在现有三个包里（generic / six_samurai / meta_beat），'
                 '写进去了也不会被读到 —— 除非你之后真做了这个战术包' % skill)
    if not dry:
        _rebuild_all_notes()
    return n_ok


def _rebuild_all_notes():
    """把各层 JSON 重算成全局单档案 `card_notes/all.json`（2026-11-01 架构）。

    🔴 为什么编译完必须重算：用户 2026-11-01 起「一张卡只有一份单卡用法」，
       运行时只读 `all.json`。如果这里只写 `<包>.json`，改完 TSV 点编译，
       运行时**看不到任何变化**（看起来像"编译没生效"）。

    规则与 `migrate_card_notes.py` 保持一致：
      · 先放 generic，再按包补 generic 没有的卡
      · 两边都有 → 冲突以 **generic** 为准（用户决定）
      · `_pri_active` 原样沿用已有的（它决定"能不能压卡组优先级表"，
        重建时改写它等于偷偷改决策行为 —— 9.7% vs 41.9% 那条红线）
    """
    gen = load_json(os.path.join(NOTES_DIR, 'generic.json'))
    prev = load_json(os.path.join(NOTES_DIR, 'all.json'))
    allnotes = {}
    for cid, v in gen.items():
        if str(cid).startswith('_') or not isinstance(v, dict):
            continue
        e = dict(v)
        e['_pri_active'] = False
        allnotes[str(cid)] = e
    for skill in _skill_files():
        if skill == 'generic':
            continue
        d = load_json(os.path.join(NOTES_DIR, skill + '.json'))
        for cid, v in d.items():
            if str(cid).startswith('_') or not isinstance(v, dict):
                continue
            cid = str(cid)
            if cid not in allnotes:
                e = dict(v)
                e['_pri_active'] = ('priority' in v)
                allnotes[cid] = e
                continue
            g = allnotes[cid]
            if 'priority' not in g and 'priority' in v:
                g['priority'] = v['priority']
                g['_pri_active'] = True
    # 保住人工标记过的 _pri_active（重建不是重新决策）
    for cid, e in allnotes.items():
        old = prev.get(cid) or {}
        if '_pri_active' in old:
            e['_pri_active'] = bool(old['_pri_active'])
    if allnotes:
        os.makedirs(NOTES_DIR, exist_ok=True)
        save_json(os.path.join(NOTES_DIR, 'all.json'), allnotes)


# ---------------------------------------------------------------- 反向导出
HEAD_01 = """# ===== 01_卡角色.tsv · 这张卡是什么、值多少（全局，不分战术包）=====
#  填完运行：python kb_build.py            只校验：python kb_build.py --check
#  结果写入：card_overrides.json（优先级高于自动推断，YGO_CARD_OVERRIDE=0 可整体关掉）
#
#  列  卡号           必填，卡库里查不到会报错（挡住手打错一位）
#      卡名           可空，空着自动补；只给人看
#      role           可空，可选：engine extender boss interaction removal
#                              protection resource beater utility
#      value          可空，1~8 的绝对分。填了就是最终分，不再叠加攻击力微调
#      threat         可空，只影响「对手场上先解哪只」；不填 = value + 打点
#      sacrifice_cost 可空，只影响「该不该把这张当成本丢掉」，越小越先被丢
#      依据           可空，一句话理由
#
#  只填 role → 档位分 + 攻击力/调整/额外微调（省事，先这样）
#  填了 value → 直接用你的数字（要精确控制时才用）
#
#  档位分：boss 6.0 / engine 5.0 / interaction 4.5 / extender 4.0
#          protection 3.5 / removal 3.0 / resource 2.5 / beater 2.0
#          （卡库查不到这张 = 1.7 兜底）/ utility 1.2（认识但说不出用途）
# ===== 以 # 开头的行和含「示例」的行都会被忽略 =====
"""

HEAD_02 = """# ===== 02_卡用法.tsv · 这张卡什么时候发、发哪个效果（按战术包分层）=====
#  填完运行：python kb_build.py            只校验：python kb_build.py --check
#  结果写入：card_notes/<战术包>.json（战术包同名卡整条覆盖 generic）
#
#  列  卡号     必填，卡库里查不到会报错
#      卡名     可空
#      战术包   generic / six_samurai / meta_beat。泛用卡写 generic，专属卡写包名
#      order    pre=通招前先摆（只对「从手卡打出这张卡本身」生效）
#               post=通招后再考虑（默认） / never=不主动发（≠ 不在连锁里发）
#      no_chain 1=连锁时点也绝不发。**只给「代价大到任何时候都不该付」的卡**
#               （如背水之阵：付 LP 到 100）。手坑别写这一列，会误杀
#      priority 越大越先发，一般 40~100
#      target   opp_monster=效果只认对手表侧怪（没目标就不发）
#               opp_field=对手场上要有表侧卡才发
#               opp_st_hit=拆后场：只认对手「里侧盖放的魔陷」和「表侧永续魔法/
#                          装备/场地/永续陷阱」（光之护封剑除外）
#      when     键=值;键=值。可用键：turn(me/opp) / min_my_monsters /
#               max_my_monsters / min_opp_monsters / max_opp_monsters /
#               min_opp_backrow / max_opp_backrow / min_my_backrow /
#               max_my_backrow / can_battle(1/0) / kill(1/0) /
#               min_grave_setcode(系列码:张数，如 103d:4)
#      effects  多效果取舍：序号:优先级:用法:条件，多条用 | 隔开
#               序号 = 引擎 Activate 项 desc 的低 4 位（desc = 卡号*16+序号）
#     用法     一句话：怎么用、什么时候不该用。用法里别写半角冒号（会切开 effects）
#      stack    同一张卡对**同一目标**重复施加有没有增量收益
#               no = 没有。场上已有这张卡在生效，就不再对同一只怪发第二张
#                    （安全地带：第二张保护范围一点没变）
#               yes= 有。空着也是"有"，可以不填
#                    反例：恶魔之斧第二张 +1000 攻击力是叠加的，千万别写 no
#      cost_return_self  1=这张卡的发动代价是「把己方场上一张卡弹回手」
#                        （如霞之谷的猎鹰 82199284 的攻击宣言代价）。
#                        标了它，combo 剧本只要提到这张卡，就自动获得
#                        cost_bounce 手术刀豁免（回手己方卡不再当自残拦）。
# ===== 以 # 开头的行和含「示例」的行都会被忽略 =====
"""


def _skill_files():
    """按固定顺序列出要导出的 card_notes 文件（存在才导）。"""
    return ['generic', 'six_samurai', 'meta_beat']


def export_all(dirpath):
    """把现在生效的 JSON 反显成两张 TSV。会先备份原表成 .bak。"""
    from combo_skills import board as B

    # ---- 01
    ov = load_json(OVERRIDES)
    rows = [HEAD_01.rstrip('\n'),
            '\t'.join(['卡号', '卡名', 'role', 'value',
                       'threat', 'sacrifice_cost', '依据'])]
    n1 = 0
    for k, e in ov.items():
        if str(k).startswith('_'):
            continue
        if not isinstance(e, dict):
            continue
        rows.append('\t'.join([
            str(k),
            str(e.get('name') or B.name(int(k))),
            str(e.get('role') or ''),
            '' if e.get('value') is None else '%g' % e['value'],
            '' if e.get('threat') is None else '%g' % e['threat'],
            '' if e.get('sacrifice_cost') is None else '%g' % e['sacrifice_cost'],
            str(e.get('note') or ''),
        ]))
        n1 += 1
    _write_tsv(os.path.join(dirpath, '01_卡角色.tsv'), rows)

    # ---- 02
    # 🔴 stack 必须加在**最后一列**：前 10 列的编号是写死的（cell(cells, N)），
    #    插在中间会把 when/effects/用法 全部错位。
    rows = [HEAD_02.rstrip('\n'),
            '\t'.join(['卡号', '卡名', '战术包', 'order', 'no_chain',
                       'priority', 'target', 'when', 'effects', '用法',
                       'stack', 'cost_return_self'])]
    n = 0
    for skill in _skill_files():
        tbl = load_json(os.path.join(NOTES_DIR, skill + '.json'))
        for k in tbl:
            if str(k).startswith('_'):
                continue
            e = tbl[k]
            if not isinstance(e, dict):
                continue
            rows.append('\t'.join([
                str(k),
                str(e.get('name') or B.name(int(k))),
                skill,
                str(e.get('order') or ''),
                '1' if e.get('no_chain') else '',
                '' if e.get('priority') is None else str(e['priority']),
                str(e.get('target') or ''),
                dump_when(e.get('when')),
                dump_effects(e.get('effects')),
                str(e.get('use') or '').replace('\t', ' ').replace('\n', ' '),
                str(e.get('stack') or ''),
                '1' if e.get('cost_return_self') else '',
            ]))
            n += 1
    _write_tsv(os.path.join(dirpath, '02_卡用法.tsv'), rows)
    return n1, n


def _write_tsv(path, rows):
    if os.path.exists(path):
        shutil.copy2(path, path + '.bak')
    # 注释行里的 tab 会让人（和 Excel）看成列，统一换成空格 —— 注释本来就不解析
    rows = [r.replace('\t', '    ') if r.lstrip().startswith('#') else r
            for r in rows]
    tmp = path + '.tmp'
    with open(tmp, 'w', encoding='utf-8', newline='\n') as f:
        f.write('\n'.join(rows) + '\n')
    os.replace(tmp, path)


# ---------------------------------------------------------------- 入口
def main(argv):
    ap = argparse.ArgumentParser(description='知识库 TSV → JSON 编译器')
    ap.add_argument('--dir', default=KB_DIR, help='表格目录（默认 知识库/）')
    ap.add_argument('--check', action='store_true', help='只校验，不写盘')
    ap.add_argument('--export', action='store_true',
                    help='反向：把现在生效的 JSON 反显成两张 TSV（会备份原表）')
    ap.add_argument('-q', '--quiet', action='store_true', help='少打印')
    a = ap.parse_args(argv[1:])

    d = a.dir if os.path.isabs(a.dir) else os.path.join(BASE, a.dir)
    if not os.path.isdir(d):
        print('目录不存在：%s' % d, file=sys.stderr)
        return 1

    if a.export:
        n1, n2 = export_all(d)
        print('已反显 → %s' % d)
        print('  01_卡角色  %d 条' % n1)
        print('  02_卡用法  %d 条（generic + six_samurai + meta_beat）' % n2)
        print('原表已备份为 *.tsv.bak。改完记得 python kb_build.py 编译回去。')
        return 0

    if not a.quiet:
        print('读表：%s' % d)
    n1 = build_overrides(d, a.check)
    n2 = build_notes(d, a.check)

    if not a.quiet:
        print('  01_卡角色  解析 %d 条  → %s'
              % (n1, '（未写盘）' if a.check else os.path.basename(OVERRIDES)))
        print('  02_卡用法  解析 %d 条  → %s'
              % (n2, '（未写盘）' if a.check else 'card_notes/*.json'))

    for w in _warns:
        print('  [警告] %s' % w)
    for e in _errors:
        print('  [错误] %s' % e, file=sys.stderr)

    if _errors:
        print('\n%d 个错误，未写盘。改完再跑一次。' % len(_errors))
        return 1
    if not a.quiet:
        print('\n完成。改动重启后生效（和 tuning.json 一样，故意不做热更，'
              '避免同一局前后判断不一致）。')
        print('看效果：python tuning_report.py overrides')
    return 0


if __name__ == '__main__':
    sys.exit(main(sys.argv))
