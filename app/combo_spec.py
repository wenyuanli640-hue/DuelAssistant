# -*- coding: utf-8 -*-
r"""combo_spec.py —— combo 的「规范格式」中间层（自然语言 → 规范格式 → 剧本）

为什么要多这一层
----------------
以前是 自然语言 →(一步)→ 剧本 JSON。能跑，但有两个毛病：

  1. **改不了**。JSON 里全是 `"act": "Summon", "card": 2511717`，
     人看不出这是哪张卡；改错一个逗号整份就废了，也没法复制给别人看。
  2. **错在哪说不清**。翻译丢了几步，只能靠"总步数不对"猜。

现在是三段流水线，中间那份就是「规范格式」：

    自然语言 ──translate──▶ 规范格式（.combo，人能读能改）──compile──▶ 剧本 JSON

规范格式长这样（`[适用]` 是启用条件，`[步骤]` 是按顺序做）：

    # ===== combo 规范格式 v1 =====
    剧本名：六武众 狼烟起手 → 真紫炎
    来源：六武众标准展开

    [适用]
    回合 = 我方
    手牌含 = 紫炎的狼烟(54031490), 辉斩(49721904)
    我方怪兽 <= 0

    [步骤]
    1. 发动 紫炎的狼烟(54031490)
    2. 通常召唤 辉斩(49721904)
    3. 同调召唤 真六武众-紫炎(40044917)

写法约定（全部宽松，写错会有**带行号的**报错，不静默丢东西）：
  · 卡名后面的 `(数字)` 是卡 id，可以省（省了就查卡库，要求名字唯一）；
    也可以只写 `(数字)`。渲染时一律带上，防止重名歧义。
  · 条件：`回合 = 我方|对手|任意`
          `手牌含 = 卡A, 卡B`
          `手牌含全部 = 卡A, 卡B` / `手牌不含 = 卡A`
          `我方怪兽 <= N` / `>= N` / `= N`
          `对手怪兽 <= N` / `>= N`
          `我方场上有 = 卡A`（这张卡必须站在我方场上，比如安全地带要猎鹰）
          `对手后场 <= N`
  · 动作：通常召唤 / 盖放怪兽 / 盖放魔陷 / 发动 / 特殊召唤 / 同调召唤 /
          超量召唤 / 进战斗阶段 / 结束回合；也认英文 Summon/Activate/…。
  · `#` 到行尾是备注（会写进剧本的 note，给人看，不影响执行）。
  · 顺序不重要：`[适用]`/`[步骤]` 两个小节必须出现，节内顺序按行来。

三个可选小节（管主阶段以外的决策）：
  · `[优先选]`：选卡时优先抓这几张。只作用于**非场上**候选
    （手卡/卡组/墓地/除外），用来指定"阴鬼效果拉影武者"这种。
  · `[选卡]`：按**引擎提示码**精准选卡，**允许候选在场上**。
    左边写引擎提示（回到手牌 / 表侧攻击表示 / …，或直接写提示码数字），
    右边写卡名或「对方的怪兽」这种类别。为什么必须靠提示码：同一个
    "选卡"消息可能是选破坏对象、选解放对象、选回手牌的卡……只有提示码
    能区分；按"候选里有某张卡就选"来写，在别的场合会干出纯亏的事。
  · `[战斗]`：进战斗阶段点名派谁攻击（`攻击 = 卡名`）。剧本本来只管
    主阶段，但有些 combo 的触发点在攻击宣言（安全地带被弹回手 →
    破坏它指定的怪兽），不点名就永远打不出来。

命令行
------
    # 自然语言 → 规范格式（只生成中间稿，不碰剧本）
    python combo_spec.py --from-nl combo_notes/六武众.txt --out combo_notes/六武众.combo

    # 规范格式 → 剧本 JSON（仅预览）
    python combo_spec.py --spec combo_notes/六武众.combo

    # 规范格式 → 直接写进 combo_skills/combos/<skill>.json
    python combo_spec.py --spec combo_notes/六武众.combo --skill six_samurai --save

    # 已有剧本 → 规范格式（想手改老剧本时用）
    python combo_spec.py --from-json combo_skills/combos/six_samurai.json --index 0

全本地运行，0 token。
"""
import argparse
import json
import os
import re
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
if HERE not in sys.path:
    sys.path.insert(0, HERE)

import nl_combo as NL                      # noqa: E402  卡名解析/大白话解析都在那边
from combo_skills import board as B        # noqa: E402

SPEC_HEADER = 'combo 规范格式 v1'
COMBO_DIR = os.path.join(HERE, 'combo_skills', 'combos')

# act -> 规范中文动作名
ACT_LABEL = {
    'Summon': '通常召唤',
    'SetMonster': '盖放怪兽',
    'SetSpell': '盖放魔陷',
    'Activate': '发动',
    'SpSummon': '特殊召唤',
    'Synchro': '同调召唤',
    'Xyz': '超量召唤',
    'Repos': '改变表示形式',
    'ToBattle': '进战斗阶段',
    'ToEnd': '结束回合',
}
# 不需要写卡名的动作
NO_CARD_ACTS = ('ToBattle', 'ToEnd')
# 卡名可写可不写（同调/超量写了就按目标卡过滤，不写就取候选第一张）
OPTIONAL_CARD_ACTS = ('Synchro', 'Xyz', 'SpSummon')

_CARD_REF = re.compile(r'^\s*(.*?)\s*\(\s*(\d+)\s*\)\s*$')
_LINE_HEAD = re.compile(r'^\s*(?:#\d+\s*[.、．)]|[-–—·•*]|\d+\s*[.、．)])\s*')

# [选卡] 左边能写什么 → 引擎的 HINT_SELECTMSG 提示码。
# 值直接抄 ygopro 客户端 script/constant.lua 的 HINTMSG_*，不是猜的。
# 为什么必须用提示码：同一个"选卡"消息，可能是选破坏对象、选解放对象、
# 选回手牌的卡……只有提示码能区分。剧本要是按"候选里有某张卡就选"来写，
# 在别的场合（比如要炸自己的卡）就会干出纯亏的事。
PICK_HINTS = {
    '解放': 500, '丢弃': 501, '破坏': 502, '除外': 503, '送去墓地': 504,
    '回到手牌': 505, '返回手牌': 505, '加入手牌': 506, '返回卡组': 507,
    '召唤': 508, '特殊召唤': 509, '盖放': 510,
    '表侧表示': 514, '里侧表示': 515,
    '攻击表示': 516, '守备表示': 517,
    '表侧攻击表示': 522, '表侧守备表示': 523,
    '自己的卡': 529,
}
# 反查：一个提示码可能有好几个写法，渲染时取第一个（写进源文件的用词要稳定，
# 否则每次渲染都换个说法，用户会以为文件被谁改过）
_PICK_LABEL = {}
for _k, _v in PICK_HINTS.items():
    _PICK_LABEL.setdefault(_v, _k)
del _k, _v

# [选卡] 右边能写的"某一类"（不写具体卡名时用）
_PICK_WHO = (('对方', 'opp'), ('对手', 'opp'), ('敌方', 'opp'),
             ('我方', 'me'), ('自己', 'me'), ('己方', 'me'))


def _pick_left(hint):
    """提示码 → 规范格式 `[选卡]` 左边的写法（渲染用）。

    取 `_PICK_LABEL` 里登记的第一个词，保证同一份文件每次渲染出来都一样 ——
    否则用户会以为文件被谁改过。
    """
    try:
        h = int(hint or 0)
    except Exception:
        return str(hint)
    return _PICK_LABEL.get(h) or str(h)


def _pick_right(rule):
    """一条 `[选卡]` 规则 → 规范格式右边的写法。"""
    ids = [int(x) for x in (rule.get('ids') or [])]
    if ids:
        s = ', '.join(card_ref(c) for c in ids)
    else:
        who = rule.get('who')
        if who == 'opp':
            s = '对方的怪兽' if rule.get('monster') else '对方的卡'
        elif who == 'me':
            s = '我方的怪兽' if rule.get('monster') else '我方的卡'
        else:
            return '（不干预）'
    if rule.get('faceup'):
        s += ' 表侧'
    elif rule.get('facedown'):
        s += ' 里侧'
    return s


class SpecError(Exception):
    """规范格式的错误，带行号（UI 会显示"第 N 行：…"）。

    ⚠️ 行号是**后补**的：解析函数先抛错，parse_spec 在 except 里补上 ln。
       所以 __str__ 必须动态拼，不能在 __init__ 里定死字符串（否则补的行号
       永远显示不出来 —— 上一版就是这个毛病）。
    """

    def __init__(self, msg, line=None):
        self.line = line
        self.msg = msg
        super().__init__(msg)

    def __str__(self):
        return ('第 %d 行：%s' % (self.line, self.msg)) if self.line else self.msg



# ------------------------------------------------------------------ 卡引用
def card_ref(cid):
    """卡 id → 规范格式里的写法 `卡名(id)`。卡库查不到就只留 `(id)`。"""
    try:
        info = B.card_info(int(cid)) or {}
        nm = (info.get('name') or '').strip()
    except Exception:
        nm = ''
    return ('%s(%d)' % (nm, int(cid))) if nm else '(%d)' % int(cid)


def parse_card_ref(text, idx, warn=None):
    """规范格式里的卡写法 → (id, 显示名)。支持 `名字` / `名字(123)` / `(123)`。"""
    s = (text or '').strip()
    if not s:
        raise NL.CardNotFound('没写卡名')
    m = _CARD_REF.match(s)
    if m:
        nm, cid = m.group(1).strip(), int(m.group(2))
        if nm:
            # 写了名字又写了 id：以 id 为准，但名字对不上要提醒（多半是改错了）
            try:
                real = (B.card_info(cid) or {}).get('name') or ''
            except Exception:
                real = ''
            if real and nm != real and nm not in real and real not in nm:
                if warn:
                    warn('卡名「%s」和 id %d（实际是「%s」）对不上，按 id 算'
                         % (nm, cid, real))
            return cid, real or nm
        real = (B.card_info(cid) or {}).get('name') or ''
        if not real:
            raise NL.CardNotFound('卡库里没有 id %d' % cid)
        return cid, real
    cid = NL.resolve_card(s, idx, warn)
    return cid, ((B.card_info(cid) or {}).get('name') or s)


# ------------------------------------------------------------------ 渲染
def _render_step_body(st):
    """一步 → `同调召唤 真六武众-紫炎(29981921)`（不含序号、不含备注）。

    [步骤] 和 [目标] 的「凑齐后」共用同一套渲染 —— 两处必须一模一样，
    否则渲染出去再解析回来会因为写法不同而丢步骤。
    """
    act = st.get('act')
    label = ACT_LABEL.get(act, act or '?')
    parts = [label]
    if st.get('card') is not None:
        parts.append(card_ref(st['card']))
    return ' '.join(parts)


def render_spec(spec, header=True, warnings=None):
    """spec dict → 规范格式文本（人能读、能改、能复制）。

    warnings：翻译阶段攒下的提醒，写成开头的 `# ⚠ …` 注释。这样用户能看见
    "哪句没认出来"，而不是日志一滚就没了；注释行解析时会被忽略，不影响编译。
    """
    out = []
    if header:
        out.append('# ===== %s =====' % SPEC_HEADER)
        out.append('# 这是"中间稿"：可以直接改、可以复制给别人。')
        out.append('# 卡名后面括号里是卡 id（改卡时建议连 id 一起改）。')
        for w in (warnings or [])[:10]:
            out.append('# ⚠ %s' % str(w).replace('\n', ' '))
        out.append('')
    out.append('剧本名：%s' % (spec.get('name') or '未命名剧本'))
    src = spec.get('source') or ''
    out.append('来源：%s' % (src or '（可留空）'))
    # 🎯 2026-10-29：默认**禁止一切自残**（康自己的召唤/自己的效果、把我方
    #    场上的怪降攻）。只有这一行写了「是」，这本剧本才允许往自己身上打。
    #    永远渲染出来（否也写），否则"没写"和"写了否"在界面上分不清。
    out.append('允许自残：%s' % ('是' if spec.get('allow_self_harm') else '否'))
    out.append('')

    out.append('[适用]')
    when = spec.get('when') or {}
    turn = when.get('turn')
    if turn == 'me':
        out.append('回合 = 我方')
    elif turn == 'opp':
        out.append('回合 = 对手')
    if when.get('hand_any_n'):
        # 🔴 「N 选 M」必须单独渲染：不写这段，`spec_from_script` → 文本 → 解析
        #    的往返会把它静默丢掉（12_追紫炎 就因此丢了「三选二」条件，实测
        #    test_combo_spec 往返那一项直接红）。
        _ids, _n = when['hand_any_n']
        out.append('手牌含任意 %d 张 = %s'
                   % (int(_n), ', '.join(card_ref(c) for c in _ids)))
    if when.get('hand_any'):
        out.append('手牌含 = %s' % ', '.join(card_ref(c) for c in when['hand_any']))
    if when.get('hand_all'):
        out.append('手牌含全部 = %s' % ', '.join(card_ref(c) for c in when['hand_all']))
    if when.get('hand_none'):
        out.append('手牌不含 = %s' % ', '.join(card_ref(c) for c in when['hand_none']))
    if when.get('my_field_all'):
        out.append('我方场上有 = %s'
                   % ', '.join(card_ref(c) for c in when['my_field_all']))
    if when.get('opp_field_all'):
        out.append('对手场上有 = %s'
                   % ', '.join(card_ref(c) for c in when['opp_field_all']))
    if 'my_max_monsters' in when and 'my_min_monsters' in when \
            and when['my_max_monsters'] == when['my_min_monsters']:
        out.append('我方怪兽 = %d' % when['my_max_monsters'])
    else:
        if 'my_min_monsters' in when:
            out.append('我方怪兽 >= %d' % when['my_min_monsters'])
        if 'my_max_monsters' in when:
            out.append('我方怪兽 <= %d' % when['my_max_monsters'])
    if 'opp_min_monsters' in when and 'opp_max_monsters' in when \
            and when['opp_min_monsters'] == when['opp_max_monsters']:
        out.append('对手怪兽 = %d' % when['opp_min_monsters'])
    else:
        if 'opp_min_monsters' in when:
            out.append('对手怪兽 >= %d' % when['opp_min_monsters'])
        if 'opp_max_monsters' in when:
            out.append('对手怪兽 <= %d' % when['opp_max_monsters'])
    if 'opp_min_backrow' in when and 'opp_max_backrow' in when \
            and when['opp_min_backrow'] == when['opp_max_backrow']:
        out.append('对手后场 = %d' % when['opp_min_backrow'])
    else:
        if 'opp_min_backrow' in when:
            out.append('对手后场 >= %d' % when['opp_min_backrow'])
        if 'opp_max_backrow' in when:
            out.append('对手后场 <= %d' % when['opp_max_backrow'])
    if len(out) and out[-1] == '[适用]':
        out.append('（不填 = 任何时候都能用）')
    out.append('')

    # [目标]：这套牌要凑什么。**只在真有目标时才渲染** —— 绝大多数剧本
    # 是"这一回合按顺序做"，没有目标概念，多一段空标题反而看不懂。
    # 🔴 同样是往返会丢的一块（12_追紫炎 的终端/部件/部件数曾经一渲染就没）。
    g = spec.get('goal') or {}
    if g.get('parts'):
        out.append('[目标]')
        out.append('（这套牌只有一个目的时写这里：终端 + 部件清单 + 要凑几件）')
        if g.get('terminal'):
            out.append('终端 = %s' % card_ref(g['terminal']))
        out.append('部件 = %s' % ', '.join(card_ref(c) for c in g['parts']))
        out.append('部件数 = %d' % int(g.get('need') or 2))
        if g.get('then'):
            out.append('凑齐后 = %s' % _render_step_body(g['then']))
        out.append('')

    # [包含]：这套 combo 用到哪些卡。**槽位名 + 具体卡名 或 类别**。
    #   类别是给"不想写死卡名"的位置用的（调整件、补位件…）：
    #       调整 = 战士族·调整
    #       补位 = 4星以下·六武众
    #   🔴 类别只在**本卡组的卡池**里解，所以换个构筑自动跟着变。
    parts = spec.get('parts') or []
    if parts:
        out.append('[包含]')
        out.append('（这套 combo 用到哪些卡。写死卡名或写类别都行：'
                   '类别 = 战士族·调整 / 4星以下·六武众 / 手坑）')
        for p in parts:
            slot = p.get('slot') or '卡'
            if p.get('cards'):
                out.append('%s = %s' % (
                    slot, '、'.join(card_ref(c) for c in p['cards'])))
            elif p.get('cat'):
                out.append('%s = %s' % (slot, p['cat']))
        out.append('')

    out.append('[步骤]')
    steps = spec.get('steps') or []
    if not steps:
        out.append('（至少要写一步）')
    for i, st in enumerate(steps, 1):
        line = '%d. %s' % (i, _render_step_body(st))
        note = (st.get('note') or '').replace('#', '＃').replace('\n', ' ')
        if note:
            line += '   # ' + note
        out.append(line)
    note = (spec.get('note') or '').replace('#', '＃').replace('\n', ' ')
    if spec.get('prefer'):
        out.append('')
        out.append('[优先选]')
        out.append('（选卡时优先选这些，一行一张或顿号分隔；不填就不干预选卡）')
        for cid in spec['prefer']:
            out.append(card_ref(cid))
    if spec.get('picks'):
        out.append('')
        out.append('[选卡]')
        out.append('（引擎让你选卡时按提示决定选谁。左边是引擎的提示，'
                   '右边写卡名或「对方的怪兽」这种类；不填就不干预）')
        for r in spec['picks']:
            out.append('%s = %s' % (_pick_left(r.get('hint')), _pick_right(r)))
    if spec.get('battle'):
        out.append('')
        out.append('[战斗]')
        out.append('（进战斗阶段时点名派谁去攻击）')
        _atk = (spec['battle'] or {}).get('attack')
        if _atk:
            out.append('攻击 = %s' % card_ref(_atk))
        _need = [int(x) for x in ((spec['battle'] or {}).get('need') or [])]
        if _need:
            out.append('需要在场 = %s' % ', '.join(card_ref(c) for c in _need))
    if note:
        out.append('')
        out.append('总备注：%s' % note)
    return '\n'.join(out) + '\n'


# ------------------------------------------------------------------ 解析
def _cond_line(s, warn=None):
    """`[适用]` 的一行 → (key, value)。写错直接报 SpecError（不静默丢）。"""

    # 🔴 「手牌含任意 N 张 = A, B, C」单独处理：它的键名里夹着数字
    #    （"任意 2 张"），下面那个正则的键白名单匹配不到，会被误判成
    #    "看不懂这行"。所以必须在主正则**之前**试。
    #
    #    为什么必须有这个条件 —— **N 选 M**：
    #    现有条件只有「全有」(hand_all) 和「有其一」(hand_any)，
    #    表达不了「这三张里凑齐两张」。而这恰恰是"凑部件"型 combo 的核心：
    #    六武众要出紫炎得凑齐「影武者 + (阴鬼 或 隐退者)」三选二，
    #    写 hand_all 就要求三张全在手（永远不成立），写 hand_any 就只要一张
    #    （太松，一件就发狼烟）。两头都不对 ⇒ 这类 combo 根本写不出来。
    m2 = re.match(r'^手牌含任意\s*(\d+)\s*张\s*[=＝]\s*(.+)$', s)
    if m2:
        n = int(m2.group(1))
        if n <= 0:
            raise SpecError('「手牌含任意 N 张」的 N 得是正数')
        idx = NL._name_index()
        ids = []
        for p in NL._split_names(m2.group(2)):
            try:
                cid, _nm = parse_card_ref(p, idx, warn)
            except NL.CardNotFound as e:
                raise SpecError('手牌条件里的卡：%s' % e)
            ids.append(cid)
        if not ids:
            raise SpecError('「手牌含任意 N 张」后面要写卡名')
        if n > len(ids):
            raise SpecError('「手牌含任意 %d 张」但只列了 %d 张卡 —— 永远不成立'
                            % (n, len(ids)))
        # 存 list 而不是 tuple：剧本要落 JSON，tuple 一序列化就变 list。
        # 全链路统一成 list，往返比较才不会因为类型不同而红。
        return [('hand_any_n', [ids, n])]

    m = re.match(r'^(回合|手牌含全部|手牌同时含|手牌不含|手牌没有'
                 r'|手牌含|手牌有|我方场上有|我方场上存在|对手场上有|对手场上存在'
                 r'|我方怪兽|我方怪兽数|对手怪兽|对手怪兽数'
                 r'|对手后场|对手后场数|对手魔陷|对手魔陷数)'
                 r'\s*(<=|>=|≤|≥|=|＝|不等于|!=)\s*(.+)$', s)
    if not m:
        raise SpecError('「适用」里这行看不懂，要写成「键 = 值」，比如 回合 = 我方')
    key, op, val = m.group(1), m.group(2).replace('≤', '<=').replace('≥', '>='), m.group(3)
    val = val.strip()
    if key == '回合':
        v = val.replace('的回合', '').strip()
        if v in ('我方', '我', '自己', 'me', '自己回合'):
            return [('turn', 'me')]
        if v in ('对手', '对方', '敌方', 'opp', '对手回合'):
            return [('turn', 'opp')]
        if v in ('任意', '都行', 'any'):
            return []
        raise SpecError('「回合」只能写 我方 / 对手 / 任意')
    if key in ('手牌含', '手牌有', '手牌含全部', '手牌同时含', '手牌不含', '手牌没有'):
        idx = NL._name_index()
        ids = []
        for p in NL._split_names(val):
            try:
                cid, _nm = parse_card_ref(p, idx, warn)
            except NL.CardNotFound as e:
                raise SpecError('手牌条件里的卡：%s' % e)
            ids.append(cid)
        if key in ('手牌含全部', '手牌同时含'):
            return [('hand_all', ids)]     # 这些卡必须同时在手上
        if key in ('手牌不含', '手牌没有'):
            return [('hand_none', ids)]    # 这些卡不能在手上（让剧本互斥）
        return [('hand_any', ids)]
    # 「我方场上有 = 霞之谷的猎鹰」—— 安全地带这种"要某张卡站场上才成立"的
    # combo，没有这个条件就只能靠"我方怪兽 >= 1"蒙，会把没猎鹰的场也算进来
    if key in ('我方场上有', '我方场上存在', '对手场上有', '对手场上存在'):
        idx = NL._name_index()
        ids = []
        for p in NL._split_names(val):
            try:
                cid, _nm = parse_card_ref(p, idx, warn)
            except NL.CardNotFound as e:
                raise SpecError('场上条件里的卡：%s' % e)
            ids.append(cid)
        if not ids:
            raise SpecError('「%s」后面要写卡名' % key)
        mine = key.startswith('我方')
        return [('my_field_all' if mine else 'opp_field_all', ids)]
    nums = NL._NUM.search(val)
    if not nums:
        raise SpecError('「%s」要跟一个数字' % key)
    n = int(nums.group(1))
    if key.startswith('对手后场') or key.startswith('对手魔陷'):
        # 后场 = 魔法·陷阱区张数（里侧的也算，服务器只给 0 但位置上确实有卡）
        if op == '<=':
            return [('opp_max_backrow', n)]
        if op == '>=':
            return [('opp_min_backrow', n)]
        if op in ('=', '＝'):
            return [('opp_max_backrow', n), ('opp_min_backrow', n)]
        raise SpecError('后场数只支持 <= / >= / =')
    mine = key.startswith('我方')
    mx = 'my_max_monsters' if mine else 'opp_max_monsters'
    mn = 'my_min_monsters' if mine else 'opp_min_monsters'
    if op == '<=':
        return [(mx, n)]
    if op == '>=':
        return [(mn, n)]
    if op in ('=', '＝'):
        # `= N` 就是"正好 N 只"，上下界都要写 —— 只留 max 会变成"不超过 N"，
        # 语义悄悄放宽，剧本会在明明不满足时也启用
        return [(mx, n), (mn, n)]
    raise SpecError('怪兽数只支持 <= / >= / =')


def _step_line(s, idx, warn=None):
    """`[步骤]` 的一行 → step dict。"""
    s = _LINE_HEAD.sub('', s).strip()
    if not s:
        return None
    note = ''
    if '#' in s:
        s, note = s.split('#', 1)
        s, note = s.strip(), note.strip()
    act = None
    rest = ''
    for verbs, a in NL.STEP_VERBS:
        for v in verbs:
            if s == v or s.startswith(v):
                act, rest = a, s[len(v):]
                break
        if act:
            break
    if act is None:
        # 也认规范动作名/英文名（渲染出来的是中文，但手改时可能写成英文）
        low = s.lower()
        for a, label in ACT_LABEL.items():
            if s == label or s.startswith(label):
                act, rest = a, s[len(label):]
                break
            if low == a.lower():
                act, rest = a, ''
                break
            if low.startswith(a.lower() + ' '):
                act, rest = a, s[len(a):]
                break
    if act is None:
        raise SpecError('这一步的动作认不出来：%s（可用：%s）'
                        % (s, '、'.join(sorted(set(ACT_LABEL.values())))))
    rest = rest.lstrip('的了').lstrip('：:').strip()
    st = {'act': act}
    if rest:
        try:
            cid, nm = parse_card_ref(rest, idx, warn)
        except NL.CardNotFound as e:
            raise SpecError('卡「%s」：%s' % (rest, e))
        st['card'] = cid
        st['card_name'] = nm
    elif act in NO_CARD_ACTS:
        pass
    elif act in OPTIONAL_CARD_ACTS:
        pass       # 同调/超量/特召可以不写目标，编译时取候选第一张
    else:
        raise SpecError('「%s」必须写卡名' % ACT_LABEL.get(act, act))
    if note:
        st['note'] = note
    return st


def _part_line(s, idx, warn=None, ln=0):
    """`[包含]` 的一行 → part dict。

       起手 = 紫炎的狼烟(54031490)、六武众的团结(72345736)   → {'cards': [...]}
       调整 = 战士族·调整                                    → {'cat': '战士族·调整'}

    🔴 一行里**不能混**：要么全是具体卡名，要么是一个类别。混了就报错让用户
       拆成两行 —— 静默猜会让"到底要哪张"变成玄学。
    """
    if not re.search(r'[=＝]', s):
        raise SpecError('「包含」里这行看不懂，要写成「槽位 = 卡名 或 类别」'
                        '（例：起手 = 紫炎的狼烟(54031490)）', ln)
    slot, val = re.split(r'\s*[=＝]\s*', s, 1)
    slot = (slot or '').strip() or '卡'
    val = (val or '').strip()
    if not val:
        raise SpecError('「包含」里「%s」右边是空的' % slot, ln)

    cids = []
    all_cards = True
    for p in NL._split_names(val):
        try:
            cid, _nm = parse_card_ref(p, idx, warn)
        except NL.CardNotFound:
            all_cards = False
            break
        # 🔴 `名字(123)` 这种写法 parse_card_ref 是**直接采信 id 的**（只对
        #    "没写名字"的情况查库）。所以这里补一道：id 在卡库里查不到名字
        #    ⇒ 当它不是卡，走类别判定 / 报错，别把 99999999 当成真卡放过去。
        try:
            real = (B.card_info(cid) or {}).get('name') or ''
        except Exception:                                # noqa: BLE001
            real = ''
        if not real:
            all_cards = False
            break
        cids.append(cid)
    if all_cards and cids:
        return {'slot': slot, 'cards': cids}

    try:
        from combo_skills import card_filter as CF
    except Exception:                                    # noqa: BLE001
        CF = None
    if CF is not None and CF.is_category(val):
        if not CF.db_ready():
            raise SpecError('「%s」看着像类别（%s），但没找到 cards.cdb，'
                            '没法确认它匹配到什么。改成写死卡名，或先配好卡牌数据库。'
                            % (slot, val), ln)
        # 🔴 类别也必须**真的匹配到卡**才算数。否则"完全不知所云的东西"
        #    会被当成系列名（名字里含…）静默收下，运行时一片空白。
        if not CF.resolve(val):
            raise SpecError('「%s」这张卡名在卡库里查不到，当类别看也一张卡都匹配不到'
                            '（%s）。检查一下是不是打错字了。' % (slot, val), ln)
        return {'slot': slot, 'cat': val}
    raise SpecError('「包含」里「%s」既不是能查到的卡名，也不是认得出的类别。'
                    '类别要写成「战士族·调整」「4星以下·六武众」「手坑」这样；'
                    '一行里别把卡名和类别混着写。' % slot, ln)


def _goal_line(s, idx, warn=None):
    """`[目标]` 的一行 → (key, value)。

    🔴 为什么要有这个���节（2026-10-30 用户报"六武众学不会出紫炎"）：
    剧本语言原先只能描述「这一回合按什么顺序做」，描述不了
    「这套牌**只有一个目的**，那个目的要凑齐哪几个件」。

    六武众要出真六武众-紫炎，卡面写的是「战士族调整 ＋ 调整以外的
    「六武众」怪兽1只以上」—— 即需要「影武者(调整) + 阴鬼 或 隐退者」。
    这个"三选二"用 `hand_all` / `hand_any` 都写不出来（见 _cond_line 注释）。

    行格式（每个键一行）：
      终端 = 真六武众-紫炎(29981921)
      部件 = 六武众的影武者(1498130), 真六武众-阴鬼(2511717), 六武众的隐退者(61737116)
      部件数 = 2
      凑齐后 = 同调召唤 真六武众-紫炎(29981921)

    「部件」= 候选件的清单；「部件数」= 要凑几件（默认 2）。
    「凑齐后」= 凑齐时该做什么（目前只支持"同调召唤/特殊召唤/通常召唤"）。
    """
    m = re.match(r'^([^=＝]+?)\s*[=＝]\s*(.+)$', s)
    if not m:
        raise SpecError('「目标」里这行看不懂，要写成「键 = 值」，'
                       '比如 部件 = 六武众的影武者(1498130), 真六武众-阴鬼(2511717)')
    key, val = m.group(1).strip(), m.group(2).strip()
    if key in ('终端', '目标', 'Terminal'):
        cid, _nm = parse_card_ref(val, idx, warn)
        return [('terminal', cid)]
    if key in ('部件', '候选件', 'Parts'):
        ids = []
        for p in NL._split_names(val):
            try:
                cid, _nm = parse_card_ref(p, idx, warn)
            except NL.CardNotFound as e:
                raise SpecError('「部件」里的卡：%s' % e)
            ids.append(cid)
        if not ids:
            raise SpecError('「部件」后面要写卡名')
        return [('parts', ids)]
    if key in ('部件数', '需要几件', 'Count'):
        nums = NL._NUM.search(val)
        if not nums:
            raise SpecError('「部件数」要跟一个数字')
        n = int(nums.group(1))
        if n <= 0:
            raise SpecError('「部件数」得是正数')
        return [('need', n)]
    if key in ('凑齐后', '达成后', 'Then'):
        try:
            st = _step_line(val, idx, warn)
        except SpecError as e:
            raise SpecError('「凑齐后」这一步写不了：%s' % e)
        if not st:
            raise SpecError('「凑齐后」这一步看不懂')
        return [('then', st)]
    raise SpecError('「目标」里不认识「%s」这个键（可用：终端 / 部件 / '
                    '部件数 / 凑齐后）' % key)


def _pick_line(s, idx, warn=None):
    """`[选卡]` 的一行 → {'hint': 505, 'ids': [...], 'who': 'opp'/'me', 'monster': bool}。

    左边是引擎提示（`PICK_HINTS` 里的词，或裸提示码数字），右边是选谁：
    具体卡名，或「对方的怪兽」这种类别。右边末尾可以再加 `表侧` / `里侧`
    限定姿势 —— 盖着的安全地带弹回手是纯浪费（它还没指定过任何怪兽）。
    """
    m = re.match(r'^([^=＝]+?)\s*[=＝]\s*(.+)$', s)
    if not m:
        raise SpecError('「选卡」里这行看不懂，要写成「提示 = 选谁」，'
                        '比如 回到手牌 = 安全地带(38296564)')
    left, right = m.group(1).strip(), m.group(2).strip()
    if left in PICK_HINTS:
        hint = PICK_HINTS[left]
    elif re.match(r'^\d+$', left):
        hint = int(left)
    else:
        raise SpecError('「选卡」左边的提示「%s」不认识（可用：%s；'
                        '也可以直接写引擎提示码的数字）'
                        % (left, '、'.join(sorted(set(PICK_HINTS)))))
    if hint <= 0:
        raise SpecError('「选卡」的提示码得是正数')
    faceup = facedown = None
    for word, flag in (('表侧', 'up'), ('正面', 'up'), ('里侧', 'down'),
                       ('背面', 'down'), ('盖着的', 'down')):
        if right == word or right.endswith(' ' + word) or right.endswith('的' + word):
            faceup, facedown = (True, None) if flag == 'up' else (None, True)
            right = right[:len(right) - len(word)].rstrip('的').strip()
            break
    who = None
    monster = False
    for w, side in _PICK_WHO:
        if right == w:
            who = side
            break
        for suf in ('的怪兽', '怪兽', '的卡', '卡'):
            if right == w + suf:
                who, monster = side, suf in ('的怪兽', '怪兽')
                break
        if who:
            break
    rule = {'hint': hint}
    if who:
        rule['who'] = who
        if monster:
            rule['monster'] = True
    else:
        ids = []
        for p in NL._split_names(right):
            try:
                cid, _nm = parse_card_ref(p, idx, warn)
            except NL.CardNotFound as e:
                raise SpecError('「选卡」右边这句：%s' % e)
            ids.append(cid)
        if not ids:
            raise SpecError('「选卡」右边要写卡名或「对方的怪兽」这类')
        rule['ids'] = ids
    if faceup:
        rule['faceup'] = True
    if facedown:
        rule['facedown'] = True
    return rule


def _battle_line(s, idx, warn=None):
    """`[战斗]` 的一行 → {'attack': 卡 id} 或 {'need': [卡 id, ...]}。"""
    m = re.match(r'^(?:攻击|去打|攻击者|派|让)\s*[=＝:：]?\s*(.+)$', s)
    if m:
        rest = m.group(1).strip()
        try:
            cid, _nm = parse_card_ref(rest, idx, warn)
        except NL.CardNotFound as e:
            raise SpecError('「战斗」要派的怪：%s' % e)
        return {'attack': cid}
    m = re.match(r'^(?:需要在场|要求在场|场上得有|前置)\s*[=＝:：]?\s*(.+)$', s)
    if m:
        ids = []
        for p in NL._split_names(m.group(1)):
            try:
                cid, _nm = parse_card_ref(p, idx, warn)
            except NL.CardNotFound as e:
                raise SpecError('「战斗」需要在场的卡：%s' % e)
            ids.append(cid)
        if not ids:
            raise SpecError('「需要在场」后面要写卡名')
        return {'need': ids}
    raise SpecError('「战斗」里这行看不懂，'
                    '要写成「攻击 = 霞之谷的猎鹰(82199284)」'
                    '或「需要在场 = 安全地带(38296564)」')


def _is_note_cont(raw, stripped, last_meta, section, rule_probe=None):
    """这行是不是「剧本名 / 来源 / 总备注」的缩进续行？

    🔴 必须支持：用户把来源写成两行是常事，不支持就会撞上
       「这行不在任何小节里」的报错，而报错完全没提示"续行要缩进"。
    ⚠️ 总备注在文件**末尾**（render_spec 就这么排），那时 section 还是最后
       一个小节，所以 note 的续行不能要求 section is None。但绝不能用
       "这行有没有等号"来判断是不是规则 —— 备注里写 `手牌不含 = 猎鹰`
       太正常了。改用 rule_probe：**能解析成一条规则**就说明是真规则，
       别吞；解析不了才是备注续行。
    """
    if not (last_meta and raw[:1].isspace() and stripped):
        return False
    if section is None:
        return True
    if last_meta != 'note':
        return False
    if section == 'steps':
        # 带序号/项目符号的一律是步骤，绝不被备注吞掉（吞了就是步骤凭空少一条）
        if _LINE_HEAD.match(stripped):
            return False
        return True
    if section in ('picks', 'battle'):
        # 能解析成一条规则 → 是真规则，别吞；解析不了 → 是备注续行
        if rule_probe is not None:
            try:
                if rule_probe(stripped):
                    return False
            except Exception:
                pass
        return True
    return True


def parse_spec(text, warn=None):
    """规范格式文本 → spec dict。

    只做格式校验和卡 id 解析；**不要求**卡属于某套卡组（那要在实战里看）。
    任何认不出的行都抛 SpecError（带行号），绝不静默丢弃 —— 静默丢一步，
    写进剧本后就是"这一步永远不执行"，比报错难查得多。
    """
    warn = warn or (lambda m: None)
    idx = NL._name_index()
    spec = {'name': '', 'source': '', 'when': {}, 'steps': [], 'prefer': [],
            'picks': [], 'battle': None, 'allow_self_harm': False, 'goal': {},
            'parts': []}
    section = None
    seen = set()
    last_meta = None      # 刚写过 剧本名 / 来源 → 允许缩进续行
    for ln, raw in enumerate((text or '').splitlines(), 1):
        line = raw.rstrip()
        stripped = line.strip()
        if not stripped:
            continue
        if stripped.startswith('#'):
            continue
        m = re.match(r'^剧本名\s*[：:]\s*(.*)$', stripped)
        if m:
            spec['name'] = m.group(1).strip()
            last_meta = 'name'
            continue
        # 🎯 「允许自残：是/否」——默认禁止自残，只有写「是」才放行。
        #    放在顶层（和 剧本名/来源 同级），不进 [适用]：它不是启用条件，
        #    而是"这本剧本允许自己的效果打自己"的一句授权。
        m = re.match(r'^允许自残\s*[：:]\s*(.*)$', stripped)
        if m:
            v = m.group(1).strip().lower()
            spec['allow_self_harm'] = v in ('是', '允许', '1', 'true', 'yes', 'y')
            last_meta = None
            continue
        m = re.match(r'^来源\s*[：:]\s*(.*)$', stripped)
        if m:
            spec['source'] = m.group(1).strip()
            last_meta = 'source'
            continue
        # 「来源」写不下时允许缩进续行（只认紧跟在 剧本名/来源/总备注 后面的
        # 缩进行）。不做这个，用户把来源写成两行就会撞上「这行不在任何小节里」
        # 的报错，而报错信息完全没提示"续行要缩进"。
        def _rule_probe(s):
            """这行能不能解析成当前小节的一条规则/步骤？（能 → 别当备注吞掉）"""
            if section == 'steps':
                _step_line(s, idx)
            elif section == 'picks':
                _pick_line(s, idx)
            elif section == 'battle':
                _battle_line(s, idx)
            else:
                return False
            return True

        if _is_note_cont(raw, stripped, last_meta, section, _rule_probe):
            spec[last_meta] = (spec.get(last_meta) or '') + ' ' + stripped
            continue
        m = re.match(r'^总备注\s*[：:]\s*(.*)$', stripped)
        if m:
            spec['note'] = m.group(1).strip()
            last_meta = 'note'
            continue
        if stripped in ('[适用]', '【适用】', '[适用条件]'):
            section = 'when'
            last_meta = None
            seen.add('when')
            continue
        if stripped in ('[步骤]', '【步骤】', '[操作步骤]'):
            section = 'steps'
            last_meta = None
            seen.add('steps')
            continue
        if stripped in ('[优先选]', '【优先选】', '[选用卡]', '[素材]'):
            section = 'prefer'
            last_meta = None
            seen.add('prefer')
            continue
        if stripped in ('[包含]', '【包含】', '[用卡]', '[用到]'):
            section = 'parts'
            last_meta = None
            seen.add('parts')
            continue
        if stripped in ('[目标]', '【目标】', '[这套牌的目的]'):
            section = 'goal'
            last_meta = None
            seen.add('goal')
            continue
        if stripped in ('[选卡]', '【选卡】', '[选择卡]'):
            section = 'picks'
            last_meta = None
            seen.add('picks')
            continue
        if stripped in ('[战斗]', '【战斗】', '[战斗阶段]'):
            section = 'battle'
            last_meta = None
            seen.add('battle')
            continue
        if stripped.startswith('（') and stripped.endswith('）'):
            continue          # 渲染出来的占位说明
        if section == 'parts':
            idx2 = NL._name_index()
            spec['parts'].append(_part_line(stripped, idx2, warn, ln))
            continue
        if section == 'prefer':
            idx2 = NL._name_index()
            for p in NL._split_names(stripped):
                try:
                    cid, _nm = parse_card_ref(p, idx2, warn)
                except NL.CardNotFound as e:
                    raise SpecError('「优先选」里的卡：%s' % e, ln)
                if cid not in spec['prefer']:
                    spec['prefer'].append(cid)
            continue
        if section == 'goal':
            try:
                for k, v in _goal_line(stripped, idx, warn):
                    spec['goal'][k] = v
            except SpecError as e:
                e.line = ln
                raise
            continue
        if section == 'picks':
            try:
                spec['picks'].append(_pick_line(stripped, idx, warn))
            except SpecError as e:
                e.line = ln
                raise
            continue
        if section == 'battle':
            try:
                r = _battle_line(stripped, idx, warn)
            except SpecError as e:
                e.line = ln
                raise
            # [战斗] 可以写多行：攻击 = 卡A + 需要在场 = 卡B，合并成一个 dict
            spec['battle'] = dict(spec['battle'] or {})
            spec['battle'].update(r)
            continue
        if section == 'when':
            try:
                for k, v in _cond_line(stripped, warn):
                    spec['when'][k] = v
            except SpecError as e:
                e.line = ln
                raise
        elif section == 'steps':
            try:
                st = _step_line(stripped, idx, warn)
            except SpecError as e:
                e.line = ln
                raise
            if st:
                spec['steps'].append(st)
        else:
            raise SpecError('这行不在任何小节里（上面要有 [适用] 或 [步骤]）', ln)
    if not spec['name']:
        # 没写名字不算错（UI 会用文件名兜），但会提醒
        warn('没写「剧本名：」，保存时要用文件名兜底')
    if 'steps' not in seen:
        raise SpecError('缺 [步骤] 小节')
    if not spec['steps']:
        raise SpecError('[步骤] 里一步都没有')
    return spec


# ------------------------------------------------------------------ 编译
def compile_spec(spec):
    """spec dict → combos.py 认识的剧本 dict（丢掉 card_name 这类辅助字段）。"""
    steps = []
    for i, st in enumerate(spec.get('steps') or [], 1):
        act = st.get('act')
        if act not in ACT_LABEL:
            raise SpecError('第 %d 步的动作「%s」不认识' % (i, act))
        out = {'act': act}
        if st.get('card') is not None:
            out['card'] = int(st['card'])
        elif act not in NO_CARD_ACTS and act not in OPTIONAL_CARD_ACTS:
            raise SpecError('第 %d 步（%s）没有卡' % (i, ACT_LABEL[act]))
        if st.get('note'):
            out['note'] = st['note']
        steps.append(out)
    when = {}
    for k, v in (spec.get('when') or {}).items():
        if k == 'turn' and v in ('me', 'opp'):
            when[k] = v
        elif k in ('hand_any', 'hand_all', 'hand_none'):
            ids = [int(x) for x in (v or []) if str(x).strip()]
            if ids:
                when[k] = ids
        elif k == 'hand_any_n':
            # N 选 M：[卡号列表, N]
            # 🔴 存成 **list 而不是 tuple**：剧本要落 JSON，tuple 一序列化就变
            #    list，往返比较必红（12_追紫炎 的往返测试就是这么红的）。
            #    消费端 `ids, n = w['hand_any_n']` 对两者都成立。
            ids, n = v
            ids = [int(x) for x in (ids or []) if str(x).strip()]
            n = int(n)
            if not ids:
                raise SpecError('「手牌含任意 N 张」没有卡')
            if n > len(ids):
                raise SpecError('「手牌含任意 %d 张」只列了 %d 张卡 —— 永远不成立'
                                % (n, len(ids)))
            when[k] = [ids, n]
        elif k in ('my_field_all', 'opp_field_all'):
            # 「我方场上有 = 猎鹰」：🔴 以前漏了这两个键，条件被静默丢掉 ——
            # 剧本变成"任何时候都能用"，而胜率上完全看不出来。
            ids = [int(x) for x in (v or []) if str(x).strip()]
            if ids:
                when[k] = ids
        elif k in ('my_max_monsters', 'my_min_monsters',
                   'opp_max_monsters', 'opp_min_monsters',
                   'opp_max_backrow', 'opp_min_backrow'):
            when[k] = int(v)
        else:
            # 🔴 绝不静默丢弃：新加的键漏进这个白名单，条件就凭空消失，
            #    剧本变成"任何时候都能用"，而胜率上完全看不出来（my_field_all
            #    就这么丢过一次）。宁可编译失败，也不能让它悄悄生效不了。
            raise SpecError('条件「%s = %r」编译时不认识'
                            '（combo_spec.compile_spec 漏了这个键？）' % (k, v))
    script = {'name': spec.get('name') or '未命名剧本',
              'source': spec.get('source') or '',
              'when': when,
              'steps': steps}
    prefer = [int(x) for x in (spec.get('prefer') or [])]
    if prefer:
        script['prefer'] = prefer
    # [选卡]：按引擎提示码精准选卡。校验严一点 —— 提示码写错的话，
    # 运行时只是"永远不命中"，看胜率看不出来，必须在这里就拦下来。
    picks = []
    for r in (spec.get('picks') or []):
        try:
            h = int(r.get('hint') or 0)
        except Exception:
            raise SpecError('「选卡」规则的提示码不对：%r' % (r,))
        if h <= 0:
            raise SpecError('「选卡」规则少了提示码（引擎的 HINT_SELECTMSG）')
        out = {'hint': h}
        ids = [int(x) for x in (r.get('ids') or []) if str(x).strip()]
        if ids:
            out['ids'] = ids
        if r.get('who') in ('opp', 'me'):
            out['who'] = r['who']
            if r.get('monster'):
                out['monster'] = True
        if r.get('faceup'):
            out['faceup'] = True
        if r.get('facedown'):
            out['facedown'] = True
        if 'ids' not in out and 'who' not in out:
            raise SpecError('「选卡」规则既没写卡名也没写对象类别（提示码 %d）' % h)
        picks.append(out)
    if picks:
        script['picks'] = picks
    # [战斗]：点名攻击者。只在真的写了卡时才带上，避免空 dict 被当成"要攻击"
    battle = spec.get('battle') or {}
    try:
        aid = int(battle.get('attack') or 0)
    except Exception:
        aid = 0
    need = [int(x) for x in (battle.get('need') or []) if str(x).strip()]
    if aid > 0:
        out_b = {'attack': aid}
        if need:
            out_b['need'] = need
        script['battle'] = out_b
    elif need:
        # 写了"需要在场"却不写"攻击"：这条规则永远不会有动作，是写漏了
        raise SpecError('「需要在场」写了但没写「攻击 = 」—— 战斗小节必须有点名的攻击者')
    if spec.get('note'):
        script['note'] = spec['note']
    if spec.get('allow_self_harm'):
        # 🎯 只有显式授权才写进剧本；没写就是"禁止自残"（默认）。
        script['allow_self_harm'] = True
    # [目标]：这套牌的目的（终端 + 要凑的部件）。写进剧本是为了让
    # 「凑件中」这个状态能被认出来 —— 手上只有一件时，AI 知道
    # "还差一件"，才知道该去检索而不是发狼烟凑第三张。
    g = spec.get('goal') or {}
    if g:
        out = {}
        if g.get('terminal'):
            out['terminal'] = int(g['terminal'])
        parts = [int(x) for x in (g.get('parts') or []) if str(x).strip()]
        if parts:
            out['parts'] = parts
        if g.get('need'):
            out['need'] = int(g['need'])
        if g.get('then'):
            out['then'] = g['then']
        if not out.get('parts'):
            raise SpecError('「目标」小节里没有「部件」—— 光有终端没有部件，'
                            '运行时不知道要凑什么')
        if not out.get('need'):
            out['need'] = 2
        if out['need'] > len(out['parts']):
            raise SpecError('「目标」里「部件数 = %d」但只列了 %d 个部件 —— 永远凑不齐'
                            % (out['need'], len(out['parts'])))
        script['goal'] = out
    # [包含]：这套 combo 用到哪些卡 / 哪类卡。运行时用来判断"这套牌有没有
    # 这套 combo 的料"，编辑时用来在界面上一眼看清需要什么。
    parts = []
    for p in (spec.get('parts') or []):
        item = {'slot': p.get('slot') or '卡'}
        if p.get('cards'):
            item['cards'] = [int(c) for c in p['cards'] if str(c).strip()]
        elif p.get('cat'):
            item['cat'] = str(p['cat'])
        else:
            continue
        parts.append(item)
    if parts:
        script['parts'] = parts
    return script


def spec_from_script(script):
    """已有剧本 dict → spec（用于"载入老剧本再手改"）。"""
    steps = []
    for st in (script.get('steps') or []):
        s = {'act': st.get('act')}
        if st.get('card') is not None:
            s['card'] = int(st['card'])
            s['card_name'] = (B.card_info(s['card']) or {}).get('name') or ''
        if st.get('note'):
            s['note'] = st['note']
        steps.append(s)
    spec = {'name': script.get('name') or '未命名剧本',
            'source': script.get('source') or '',
            'when': dict(script.get('when') or {}),
            'steps': steps,
            'prefer': [int(x) for x in (script.get('prefer') or [])],
            'picks': [dict(r) for r in (script.get('picks') or [])],
            'battle': dict(script.get('battle') or {}) or None,
            'allow_self_harm': bool(script.get('allow_self_harm'))}
    if script.get('note'):
        spec['note'] = script['note']
    # [目标]：不复制过来的话，"载入老剧本再手改"会当场把目标段丢掉，
    # 而 compile 端又不会报错（它只是没看到 goal）⇒ 静默降级成普通剧本。
    if script.get('goal'):
        spec['goal'] = dict(script['goal'])
    # [包含]：同样必须复制过来 —— 载入老剧本再存一次就把部件清单静默丢了。
    if script.get('parts'):
        spec['parts'] = [dict(p) for p in script['parts']]
    return spec


# ------------------------------------------------------------------ 三阶段入口
def nl_to_spec(text, warn=None):
    """① 自然语言 → spec dict（再 render 就是规范格式）。

    复用 nl_combo.parse_text（同一套卡名解析、同一套动作词），只是结果现在
    停在"规范格式"这一站，而不是直接写 JSON。
    """
    warns = []
    w = warn or (lambda m: warns.append(m))
    script = NL.parse_text(text, warn=w)
    # 🎯 自然语言里写了「允许自残」就当授权（默认是禁止自残）。
    #    放在这里而不是 nl_combo 里：nl_combo 只认动作词，不认识这种授权句。
    _allow = any(('允许自残' in ln or '允许自伤' in ln)
                 for ln in (text or '').splitlines())
    spec = {'name': script.get('name') or '',
            'source': script.get('source') or '',
            'when': dict(script.get('when') or {}),
            'steps': [],
            'prefer': [int(x) for x in (script.get('prefer') or [])],
            'allow_self_harm': _allow}
    for st in script.get('steps') or []:
        s = {'act': st.get('act')}
        if st.get('card') is not None:
            s['card'] = int(st['card'])
            s['card_name'] = (B.card_info(s['card']) or {}).get('name') or ''
        if st.get('note'):
            s['note'] = st['note']
        spec['steps'].append(s)
    if script.get('note'):
        spec['note'] = script['note']
    spec['_warnings'] = warns
    return spec


# ── 剧本版本（2026-11-04）────────────────────────────────────────────
# 以前只有单卡级撤销，剧本改错整本就没了。每次保存前把「旧状态」留一份，
# 界面上就能「历史 / 对比 / 回退」。versions/ 是子目录，不会被
# tactic_packs._scan 当成战术包（它只扫 combos/*.json）。
VERSIONS_DIR = os.path.join(COMBO_DIR, 'versions')
MAX_VERSIONS = 30


def _version_dir(skill):
    return os.path.join(VERSIONS_DIR, str(skill or ''))


def _snapshot(skill, scripts, max_keep=MAX_VERSIONS):
    """存一份「写盘前」的剧本快照；失败不影响主流程，返回路径或 None。"""
    d = _version_dir(skill)
    try:
        os.makedirs(d, exist_ok=True)
        stamp = time.strftime('%Y%m%d-%H%M%S')
        # 🔴 后缀用固定 19 位的纳秒时间戳，字典序 == 时间序。
        #    用随机 6 位数会让「同一秒内的两次保存」顺序颠倒，历史列表
        #    最新在前就不可靠了。
        p = os.path.join(d, '%s-%019d.json' % (stamp, time.time_ns()))
        with open(p, 'w', encoding='utf-8') as f:
            json.dump(list(scripts or []), f, ensure_ascii=False, indent=1)
        files = sorted(fn for fn in os.listdir(d) if fn.endswith('.json'))
        for fn in (files[:-max_keep] if len(files) > max_keep else []):
            try:
                os.remove(os.path.join(d, fn))
            except OSError:
                pass
        return p
    except Exception:                                        # noqa: BLE001
        return None


def list_versions(skill):
    """→ [(path, 'YYYY-MM-DD HH:MM:SS', 剧本数)]，最新在前。"""
    d = _version_dir(skill)
    out = []
    if not os.path.isdir(d):
        return out
    for fn in sorted((x for x in os.listdir(d) if x.endswith('.json')),
                     reverse=True):
        p = os.path.join(d, fn)
        try:
            with open(p, encoding='utf-8') as f:
                data = json.load(f)
            seq = (data.get('combos') or []) if isinstance(data, dict) else (data or [])
            n = len([x for x in seq if isinstance(x, dict)])
        except Exception:                                    # noqa: BLE001
            n = -1
        s = fn[:-5]
        try:
            when = '%s-%s-%s %s:%s:%s' % (s[0:4], s[4:6], s[6:8],
                                          s[9:11], s[11:13], s[13:15])
        except Exception:                                    # noqa: BLE001
            when = s
        out.append((p, when, n))
    return out


def version_scripts(skill, path):
    """读某个版本的剧本列表（对比 / 回退共用）。skill 只用于校验路径归属。"""
    d = os.path.abspath(_version_dir(skill))
    if not os.path.abspath(path).startswith(d + os.sep):
        raise RuntimeError('这不是「%s」的历史版本文件' % skill)
    try:
        with open(path, encoding='utf-8') as f:
            data = json.load(f)
    except Exception as ex:                                  # noqa: BLE001
        raise RuntimeError('这个历史版本读不出来：%s' % ex)
    seq = (data.get('combos') or []) if isinstance(data, dict) else (data or [])
    return [x for x in seq if isinstance(x, dict)]


def current_scripts(skill):
    """主文件里的剧本列表（对比时用）。"""
    p = os.path.join(COMBO_DIR, str(skill or '') + '.json')
    try:
        with open(p, encoding='utf-8') as f:
            d = json.load(f)
    except Exception:                                        # noqa: BLE001
        return []
    seq = (d.get('combos') or []) if isinstance(d, dict) else (d or [])
    return [x for x in seq if isinstance(x, dict)]


def restore_version(skill, path):
    """回退：先把当前状态也存一份快照（回退本身可再回退），再写回选中版本。"""
    _snapshot(skill, current_scripts(skill))
    data = version_scripts(skill, path)
    main = os.path.join(COMBO_DIR, str(skill or '') + '.json')
    os.makedirs(COMBO_DIR, exist_ok=True)
    with open(main, 'w', encoding='utf-8') as f:
        json.dump(data, f, ensure_ascii=False, indent=1)
    return main, len(data)


def validate_script(script, deck=None, spec_steps=None):
    """编译后的剧本静态体检 → (errors, warnings)。

    🔴 2026-11-04：以前这三类问题只能等进对局才发现 ——
       · 步骤里写了卡组里没有的卡 ⇒ 那步永远打不出来
       · when 写「手牌含全部 A/B」而 B 不在卡组 ⇒ 整本剧本永不触发
       · 自然语言里少认了一个动作 ⇒ 整步被静默丢掉
    deck 为空时不做「卡在不在卡组」的判断（宁可不报，也不误报）。
    返回的两个列表都只是给人看的字符串，不抛异常、不阻止写入。
    """
    errors, warnings = [], []
    have = set(str(x) for x in (deck or []))
    steps = script.get('steps') or []
    if spec_steps is not None and len(steps) < int(spec_steps):
        errors.append('规范格式里 %d 步、编译后只剩 %d 步 —— 有动作名不在 '
                      'ACT_LABEL 词表里（静默丢步）'
                      % (int(spec_steps), len(steps)))
    for i, st in enumerate(steps, 1):
        act = st.get('act')
        if act not in ACT_LABEL:
            errors.append('第 %d 步动作「%s」不在 ACT_LABEL 词表里' % (i, act))
        cid = st.get('card')
        if cid is not None and have and str(cid) not in have:
            warnings.append('第 %d 步（%s）的卡 %s 不在当前卡组/名单里，'
                            '这步大概率打不出来'
                            % (i, ACT_LABEL.get(act, act), cid))
    when = script.get('when') or {}
    if not when:
        warnings.append('没有任何触发条件：每回合都会先试这本，可能盖住别的剧本')
    for k in ('hand_any', 'hand_all', 'hand_none',
              'my_field_all', 'opp_field_all'):
        ids = when.get(k) or []
        if not have:
            continue
        miss = [str(x) for x in ids if str(x) not in have]
        if not miss:
            continue
        if k == 'hand_all':
            errors.append('条件「手牌含全部」里的卡 %s 不在卡组里 ⇒ 剧本永不命中'
                          % '/'.join(miss))
        else:
            warnings.append('条件「%s」里的卡 %s 不在当前卡组/名单里'
                            % (k, '/'.join(miss)))
    pair = when.get('hand_any_n')
    if isinstance(pair, (list, tuple)) and len(pair) == 2:
        ids, n = pair
        usable = [x for x in (ids or []) if not have or str(x) in have]
        if int(n) > len(usable):
            errors.append('「手牌含任意 %d 张」只可能有 %d 张可用 ⇒ 永不命中'
                          % (int(n), len(usable)))
    for cid in (script.get('prefer') or []):
        if have and str(cid) not in have:
            warnings.append('[优先选] 的卡 %s 不在当前卡组/名单里' % cid)
    return errors, warnings


def save_scripts(skill, new_scripts):
    """把剧本写进 combo_skills/combos/<skill>.json（同名整体替换）。"""
    path = os.path.join(COMBO_DIR, skill + '.json')
    existing = []
    if os.path.exists(path):
        try:
            data = json.load(open(path, encoding='utf-8'))
        except Exception as e:
            # ⚠️ 这里不能 raise SystemExit：本函数会被 GUI 工作台调用，
            #    SystemExit 不是 Exception 的子类，界面里的 except Exception 接不住，
            #    整个启动器会直接退出。
            raise RuntimeError('现有剧本文件读不出来，先修好再写：%s (%s)' % (path, e))
        if isinstance(data, dict):
            data = data.get('combos') or []
        existing = [d for d in data if isinstance(d, dict)]
    # 🔴 写盘前留一份「旧状态」快照 —— 改错了能回退。
    #    必须在下面的同名替换循环**之前**，否则存的是已经改完的新状态。
    _snapshot(skill, list(existing))
    names = [s.get('name') for s in existing]
    replaced, added = 0, 0
    for sc in new_scripts:
        if sc['name'] in names:
            existing[names.index(sc['name'])] = sc
            replaced += 1
        else:
            existing.append(sc)
            names.append(sc['name'])
            added += 1
    os.makedirs(COMBO_DIR, exist_ok=True)
    with open(path, 'w', encoding='utf-8') as f:
        json.dump(existing, f, ensure_ascii=False, indent=1)
    return path, added, replaced


# ------------------------------------------------------------------ main
def main():
    ap = argparse.ArgumentParser(
        description='combo 规范格式：自然语言 →(.combo)→ 剧本 JSON')
    src = ap.add_mutually_exclusive_group(required=True)
    src.add_argument('--from-nl', metavar='FILE', help='自然语言 .txt')
    src.add_argument('--nl-text', metavar='TEXT', help='直接贴自然语言')
    src.add_argument('--spec', metavar='FILE', help='规范格式 .combo（编译成剧本）')
    src.add_argument('--from-json', metavar='FILE', help='已有剧本 .json → 规范格式')
    ap.add_argument('--out', metavar='FILE', help='把结果写到这个文件（默认打印）')
    ap.add_argument('--index', type=int, default=0, help='--from-json 取第几本（0 起）')
    ap.add_argument('--skill', help='写入哪个 skill 的剧本文件（配合 --save）')
    ap.add_argument('--save', action='store_true', help='真的写盘（否则只打印）')
    a = ap.parse_args()

    def emit(text):
        if a.out:
            with open(a.out, 'w', encoding='utf-8') as f:
                f.write(text)
            print('已写入 %s' % a.out)
        else:
            print(text)

    try:
        if a.from_nl or a.nl_text:
            text = a.nl_text if a.nl_text else open(a.from_nl, encoding='utf-8').read()
            spec = nl_to_spec(text)
            for w in spec.pop('_warnings', []):
                print('[警告] %s' % w, file=sys.stderr)
            if not spec.get('name') and a.from_nl:
                spec['name'] = os.path.splitext(os.path.basename(a.from_nl))[0]
            emit(render_spec(spec))
            return 0

        if a.from_json:
            data = json.load(open(a.from_json, encoding='utf-8'))
            if isinstance(data, dict):
                data = data.get('combos') or [data]
            if not data:
                print('这个文件里没有剧本', file=sys.stderr)
                return 1
            i = max(0, min(a.index, len(data) - 1))
            emit(render_spec(spec_from_script(data[i])))
            return 0

        # --spec：编译
        spec = parse_spec(open(a.spec, encoding='utf-8').read(),
                          warn=lambda m: print('[警告] %s' % m, file=sys.stderr))
        script = compile_spec(spec)
        print(json.dumps(script, ensure_ascii=False, indent=1))
        if a.save:
            if not a.skill:
                print('--save 需要同时给 --skill', file=sys.stderr)
                return 2
            path, added, replaced = save_scripts(a.skill, [script])
            print('已写入 %s（新增 %d，替换 %d）' % (path, added, replaced))
        return 0
    except SpecError as e:
        print('[格式错误] %s' % e, file=sys.stderr)
        return 1
    except NL.CardNotFound as e:
        print('[卡名错误] %s' % e, file=sys.stderr)
        return 1
    except RuntimeError as e:
        print('[错误] %s' % e, file=sys.stderr)
        return 1


if __name__ == '__main__':
    sys.exit(main())
