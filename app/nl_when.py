# -*- coding: utf-8 -*-
r"""nl_when.py —— 用大白话说「这张卡什么时候才发」，自动生成**规范条件格式**。

## 为什么要有这个

`知识库/02_卡用法.tsv` 的 `when` 列只认英文键：
`turn=me;min_opp_backrow=1;opp_act_from=grave`。
界面里虽然有一格一格的下拉框，但**能写什么、要不要组合、哪些是同一件事的不同说法**
全靠记 —— 实测下来的结果就是用户说的那句「我添加了很多还是有不少遗漏」：
填了 30 张卡，20 张只写了 `turn=me`，真正该写的事件条件（对手从哪发动/指定了谁）
一条没写，而 AI 在实战里就退回"任何时候都发"。

所以这一层只做一件事：**中文 → 规范串**，并且
  · 认不出的片段**明说**（绝不静默丢 —— 静默丢 = 看起来在填、实际没生效）
  · 一次能翻一句里并列的好几个条件（"我的回合，对手后场至少1张"）
  · 翻完给出**还没用到哪些条件**的清单（这是补漏的关键，不是附带功能）
  · 生成物当场用 `kb_build.parse_when` 自校验一遍，绝不产出编译不过的串

## 两套条件语言，一套语义

同一句人话，在两个地方要写成两种格式：

    卡片知识库（note）   turn=me;min_opp_monsters=1
    combo 剧本（combo）  回合 = 我方 / 对手怪兽 >= 1

键名不同（`min_opp_monsters` vs `opp_min_monsters`）、能写的集合也不同
（知识库有事件条件，combo 有手牌条件；知识库有「我方后场」，combo 没有）。
所以内部先归一成语义 dict，再按目标渲染 —— **能力差集要明确告诉用户**，
不能悄悄丢掉（"我写了手牌含狼烟，为什么 AI 不按这个走？"就是这么来的）。

## 用法

    python nl_when.py "我的回合，对手后场至少1张"              # → 知识库格式
    python nl_when.py --target combo "我的回合，我方场上没有怪兽"
    python nl_when.py --catalog                               # 列出所有能写的条件
    python nl_when.py --reverse "turn=me;min_opp_backrow=1"    # 规范串 → 人话（核对用）
    python nl_when.py --missing "turn=me"                      # 还没用到哪些条件

    python nl_when.py 输入.txt --target combo                  # 一个文件一次翻一批

全本地、0 token、无第三方依赖。
"""
import argparse
import os
import re
import sys

BASE = os.path.dirname(os.path.abspath(__file__))
if BASE not in sys.path:
    sys.path.insert(0, BASE)

# ---------------------------------------------------------------- 系列别名
# `min_grave_setcode` 要的是 setcode 十六进制码（`card_notes` 用
# `B.is_setcode` 判，所以必须是真码，不能写系列名）。
# 这里只放**项目里真在用**的那几个：查不到的系列一律让用户写码，
# 不许猜 —— 猜错的表现是"条件永远不成立"，比不写还糟。
SERIES = {
    '六武众': '103d',
    '紫炎': '103d',      # 紫炎也是 0x103d 这一族
}

# 值的中文名（只用于反向翻译 / 提示，存盘永远是英文键）
VALUE_CN = {
    'turn': {'me': '我的回合', 'opp': '对手的回合'},
    'phase': {'draw': '抽卡阶段', 'standby': '准备阶段', 'main': '主要阶段1',
              'battle': '战斗阶段', 'main2': '主要阶段2', 'end': '结束阶段',
              'damage': '伤害计算时'},
    'opp_act_from': {'hand': '手卡', 'field': '场上', 'grave': '墓地',
                     'deck': '卡组', 'banished': '除外区', 'extra': '额外卡组'},
    'opp_act_kind': {'monster': '怪兽效果', 'spell': '魔法', 'trap': '陷阱'},
    'opp_act_targets': {'opp_grave': '对手墓地', 'my_grave': '我方墓地',
                        'opp_field': '对手场上', 'my_field': '我方场上'},
    'opp_summon_kind': {'normal': '通常召唤', 'special': '特殊召唤',
                        'extra': '额外卡组特召', 'flip': '反转召唤'},
}

# 知识库里能写的键 → 人话（补漏清单的顺序也按这个走：先常用，后事件类）
CATALOG_NOTE = [
    ('turn', '谁的回合', '我的回合 / 对手的回合'),
    ('min_my_monsters', '我方怪兽数 ≥ N', '我方怪兽至少 2 只'),
    ('max_my_monsters', '我方怪兽数 ≤ N', '我方场上没有怪兽'),
    ('min_opp_monsters', '对手怪兽数 ≥ N', '对手怪兽至少 1 只'),
    ('max_opp_monsters', '对手怪兽数 ≤ N', '对手场上没有怪兽'),
    ('min_opp_backrow', '对手后场数 ≥ N', '对手后场至少 1 张'),
    ('max_opp_backrow', '对手后场数 ≤ N', '对手没有后场'),
    ('min_my_backrow', '我方后场数 ≥ N', '我方后场至少 1 张'),
    ('max_my_backrow', '我方后场数 ≤ N', '我方后场空的'),
    ('can_battle', '现在能进战斗阶段', '能进战斗阶段'),
    ('kill', '现在能打死对手怪兽', '能打死对手怪兽'),
    ('min_grave_setcode', '墓地某系列张数 ≥ N', '墓地有 4 张六武众'),
    ('asceticism_consumable', '荒行：这次能消耗掉', '荒行这次能消耗掉'),
    ('phase', '现在是什么阶段', '战斗阶段'),
    ('opp_act_from', '对方从哪发动', '对手从墓地发动'),
    ('opp_act_kind', '对方发动的是什么', '对手发动怪兽效果'),
    ('opp_act_targets', '对方效果指定的', '对手指定了我方墓地的卡'),
    ('opp_summon_kind', '对方这次召唤方式', '对手特殊召唤'),
]

# combo 的 `[适用]` 能写的（键名和上面不同，值也有几张卡名）
CATALOG_COMBO = [
    ('turn', '回合', '我的回合 / 对手的回合'),
    ('hand_any', '手牌含（有其一即可）', '手牌含 紫炎的狼烟'),
    ('hand_all', '手牌含全部（同时有）', '手牌含全部 狼烟, 阴鬼'),
    ('hand_none', '手牌不含', '手牌不含 六武之门'),
    ('my_field_all', '我方场上有', '我方场上有 霞之谷的猎鹰'),
    ('my_min_monsters', '我方怪兽数 ≥ N', '我方场上至少 2 只怪兽'),
    ('my_max_monsters', '我方怪兽数 ≤ N', '我方场上没有怪兽'),
    ('opp_min_monsters', '对手怪兽数 ≥ N', '对手场上至少 1 只怪兽'),
    ('opp_max_monsters', '对手怪兽数 ≤ N', '对手场上没有怪兽'),
    ('opp_min_backrow', '对手后场数 ≥ N', '对手后场至少 1 张'),
    ('opp_max_backrow', '对手后场数 ≤ N', '对手没有后场'),
]

_WARN = []


def _warn(msg):
    if msg not in _WARN:
        _WARN.append(msg)


# =====================================================================
# 1. 中文 → 语义
# =====================================================================
_MY = r'(?:我(?:方)?|自己|自家|这边)'
_OPP = r'(?:对手|对方|敌方|对面)'
_MON = r'(?:场上)?(?:的)?(?:怪兽|怪物|怪)'
_BACK = r'(?:后场|魔陷|魔法[·・]?陷阱(?:卡)?(?:区)?|盖卡|盖牌)'

# 比较词 → 'min' / 'max' / 'eq'
_CMP = (r'(<=|≤|=<|>=|≥|=>|不超过|至多|最多|不多于|不少于|至少|'
        r'少于|不到|不足|超过|多于|等于|恰好|=)')
_CMP_KIND = {
    '<=': 'max', '≤': 'max', '=<': 'max',
    '不超过': 'max', '至多': 'max', '最多': 'max', '不多于': 'max',
    '少于': 'max', '不到': 'max', '不足': 'max',
    '>=': 'min', '≥': 'min', '=>': 'min',
    '不少于': 'min', '至少': 'min', '超过': 'min', '多于': 'min',
    '=': 'eq', '等于': 'eq', '恰好': 'eq',
}


def _put(sem, key, kind, n):
    """把 (键, 比较方向, 数字) 记进语义 dict；同一键写两次以**更严**的为准。"""
    slot = sem.setdefault(key, {})
    if kind == 'eq':
        slot['min'] = slot['max'] = n
    elif kind == 'min':
        slot['min'] = max(slot.get('min', n), n)
    else:
        slot['max'] = min(slot.get('max', n), n)


def _eat(seg, pat, flags=0):
    """在 seg 里找 pat：命中就返回 (match, 挖掉命中段后的剩余串)。

    🔴 必须**挖掉**已经认过的片段，否则第二条规则会把同一句话再认一遍
       （"我方场上没有怪兽" 会被数量规则和空场规则各认一次）。
    """
    m = re.search(pat, seg, flags)
    if not m:
        return None, seg
    return m, seg[:m.start()] + ' ' + seg[m.end():]


def _count_rules(seg, sem):
    """数量类条件：我方/对手的怪兽数、后场数。"""
    made = []
    # 区域词：怪兽区 / 魔陷区。**至少要有"场上/后场/怪兽"其中之一**，
    # 否则「我方没有手牌」会被当成 my_monsters=0（那是完全不同的一件事）。
    ZONES = {
        'monsters': [r'(?:场上|场)(?:的)?(?:怪兽|怪物|怪)?', r'(?:怪兽|怪物|怪)'],
        'backrow': [r'(?:场上|场)?(?:的)?' + _BACK],
    }
    for who, side in ((_MY, 'my'), (_OPP, 'opp')):
        for zname in ('monsters', 'backrow'):
            for zone in ZONES[zname]:
                key = '%s_%s' % (side, zname)
                # ① 带比较词：「我方场上怪兽 ≥ 2」「对手后场至少 1 张」
                pat = (r'(?:' + who + r')' + zone +
                       r'(?:的)?(?:数量|张数|数目|数)?\s*' + _CMP +
                       r'\s*(\d+)\s*(?:只|张|枚)?')
                m, seg2 = _eat(seg, pat)
                if m:
                    _put(sem, key, _CMP_KIND.get(m.group(1), 'min'),
                         int(m.group(2)))
                    made.append((m.group(0), key))
                    seg = seg2
                    break
                # ② 不带数字的否定。🔴 中文两种语序都要认：
                #    「我方场上**没有**怪兽」（否定在前）和「对手**没有**后场」
                #    （否定在中间）—— 只写一种，另一种就会被报成"没认出来"。
                empty_a = (r'(?:' + who + r')' + zone +
                           r'(?:的)?(?:一只|1只)?\s*(?:都)?'
                           r'(?:没有|没|空|不存在|为零|是0)\s*'
                           r'(?:怪兽|怪物|怪|卡|盖卡)?')
                empty_b = (r'(?:' + who + r')\s*(?:的)?(?:一只|1只|一张|1张)?'
                           r'(?:都)?(?:没有|没)\s*' + zone)
                for _pat in (empty_a, empty_b):
                    m, seg2 = _eat(seg, _pat)
                    if m:
                        _put(sem, key, 'max', 0)
                        made.append((m.group(0), key))
                        seg = seg2
                        break
                else:
                    continue
                break
    return seg, made


def _flag_rules(seg, sem):
    made = []
    # 🔴 「不能」要先于「能」，否则 "不能进战斗阶段" 会被当成 can_battle=1
    for pat, key, val in (
            (r'(?:不能|没法|无法)(?:进入|进|转)?战斗阶段', 'can_battle', False),
            (r'(?:能|可以|够)(?:进入|进|转入|打)?战斗阶段', 'can_battle', True),
            (r'(?:打不过|打不死|杀不掉).{0,4}(?:对手|对方)?(?:的)?(?:怪兽|怪)',
             'kill', False),
            (r'(?:能|可以|打得过|打死|击破|杀得掉).{0,6}(?:对手|对方)?(?:的)?'
             r'(?:怪兽|怪)', 'kill', True),
            (r'荒行.{0,8}(?:能|可以).{0,4}(?:消耗|同调掉|叠掉|当素材)',
             'asceticism_consumable', True),
    ):
        m, seg2 = _eat(seg, pat)
        if m:
            sem[key] = val
            made.append((m.group(0), key))
            seg = seg2
    return seg, made


_PHASES = [('伤害(?:计算)?(?:时|步骤)', 'damage'),
           ('抽卡阶段', 'draw'), ('准备阶段', 'standby'),
           ('主要阶段(?:1|一)|主阶段(?:1|一)?', 'main'),
           ('主要阶段(?:2|二)|主阶段二', 'main2'),
           ('战斗阶段', 'battle'), ('结束阶段', 'end')]


def _phase_rules(seg, sem):
    made = []
    for pat, val in _PHASES:
        m, seg2 = _eat(seg, pat)
        if m:
            sem['phase'] = val
            made.append((m.group(0), 'phase'))
            seg = seg2
            break
    return seg, made


def _eat_value(seg, pat, val, sem, key, made, guard_my=True):
    """认出**值短语**（不要连主语一起吃掉），并跳过"其实是我方"的命中。

    🔴 为什么不能连「对手」一起匹配：一句话常常同时给出两个事实
       （「对手从墓地发动怪兽效果」＝ 从哪 + 什么），谁把整句吃掉，另一条就没了。
       所以每类规则只吃自己那段短语，剩下的留给别人。
    🔴 为什么要看前文 8 个字：中文里「我方从墓地发动」和「对手从墓地发动」
       只有一个词之差。命中位置往前是「我方」就不能记成对手的动作。
    """
    for m in re.finditer(pat, seg):
        head = seg[max(0, m.start() - 8):m.start()]
        if guard_my and re.search(_MY, head):
            continue
        sem[key] = val
        made.append((m.group(0), key))
        return seg[:m.start()] + ' ' + seg[m.end():], True
    return seg, False


def _opp_act_rules(seg, sem):
    """对手动作类：从哪发动 / 发动的是什么 / 指定了谁 / 怎么召唤的。"""
    made = []
    for pat, val in (
            (r'(?:从|在)?(?:手卡|手牌|手里)(?:中)?(?:发动|使用|丢弃|舍弃)', 'hand'),
            (r'(?:从|在)?(?:墓地|墓场)(?:中)?(?:发动|使用|打出)', 'grave'),
            (r'(?:从|在)?(?:卡组|牌组)(?:中)?(?:发动|使用)', 'deck'),
            (r'(?:从|在)?(?:除外区?)(?:中)?(?:发动|使用)', 'banished'),
            (r'(?:从|在)?(?:额外卡组)(?:中)?(?:发动|使用)', 'extra'),
            (r'(?:从|在)?(?:场上|场)(?:上)?(?:发动|使用)', 'field'),
    ):
        seg, ok = _eat_value(seg, pat, val, sem, 'opp_act_from', made)
        if ok:
            break
    for pat, val in ((r'(?:怪兽效果|怪兽的效果|怪兽起动效果|怪兽的起动效果)', 'monster'),
                     (r'(?:魔法卡|魔法效果|魔法)', 'spell'),
                     (r'(?:陷阱卡|陷阱效果|陷阱)', 'trap')):
        seg, ok = _eat_value(seg, pat, val, sem, 'opp_act_kind', made)
        if ok:
            break
    # 「对手指定了我方墓地的卡」：值和"谁"绑在一起，side+zone 合成一个枚举
    tgt = (r'(?:指定|选择|以|取|盯)(?:了)?\s*'
           r'(?:(?P<side>' + _MY + '|' + _OPP + r')?(?:的)?\s*)?'
           r'(?P<zone>墓地|墓场|场上|场)')
    m = re.search(tgt, seg)
    if m and not re.search(_MY, seg[max(0, m.start() - 8):m.start()]):
        zone = 'grave' if m.group('zone') in ('墓地', '墓场') else 'field'
        side = m.group('side') or ''
        who = 'my' if (side and re.match(_MY, side)) else 'opp'
        sem['opp_act_targets'] = '%s_%s' % (who, zone)
        made.append((m.group(0), 'opp_act_targets'))
        seg = seg[:m.start()] + ' ' + seg[m.end():]
    for pat, val in ((r'(?:额外卡组|同调|超量|融合|连接)(?:特殊)?召唤', 'extra'),
                     (r'(?:反转召唤)', 'flip'),
                     (r'(?:特殊召唤|特招|特召)', 'special'),
                     (r'(?:通常召唤|通招|召唤)', 'normal')):
        seg, ok = _eat_value(seg, pat, val, sem, 'opp_summon_kind', made)
        if ok:
            break
    return seg, made


def _grave_series_rules(seg, sem):
    """墓地系列张数：`min_grave_setcode` 要的是真 setcode。"""
    made = []
    names = '|'.join([re.escape(k) for k in SERIES]) or r'(?!x)x'
    pat = (r'墓地(?:里|中)?(?:有|存在)?\s*(\d+)\s*张(?:以上|或更多)?\s*'
           r'[「『"]?(' + names + r'|[0-9a-fA-F]{4})[」』"]?')
    m, seg2 = _eat(seg, pat)
    if m:
        raw = m.group(2)
        code = SERIES.get(raw) or raw.lower()
        sem['grave_series'] = {code: int(m.group(1))}
        made.append((m.group(0), 'min_grave_setcode'))
        return seg2, made
    # 反过来写：「墓地至少有 4 张六武众」
    pat2 = (r'墓地(?:里|中)?\s*(?:至少|不少于|>=|≥)\s*(\d+)\s*张\s*'
            r'[「『"]?(' + names + r'|[0-9a-fA-F]{4})[」』"]?')
    m, seg2 = _eat(seg, pat2)
    if m:
        raw = m.group(2)
        sem['grave_series'] = {SERIES.get(raw) or raw.lower(): int(m.group(1))}
        made.append((m.group(0), 'min_grave_setcode'))
        return seg2, made
    return seg, made


def _turn_rules(seg, sem):
    made = []
    for pat, val in ((r'(?:我(?:方)?|自己|自家)(?:的)?回合', 'me'),
                     (_OPP + r'(?:的)?回合', 'opp')):
        m, seg2 = _eat(seg, pat)
        if m:
            sem['turn'] = val
            made.append((m.group(0), 'turn'))
            seg = seg2
            break
    return seg, made


_HAND_PATS = (
    # 🔴 顺序：先「含全部/同时有」，再「不含」，最后才是「含」。
    #    「手牌含全部 狼烟, 阴鬼」如果先被「含」吃掉，会变成"有其一即可"，
    #    条件一下子宽了十倍 —— 这种错不会报错，只会让剧本提前触发。
    (r'手(?:牌|卡|里)?\s*(?:同时有|都有|含全部|包含全部|全都有)\s*[：:]?\s*',
     'hand_all'),
    (r'手(?:牌|卡|里)?\s*(?:不含|没有|没)\s*[：:]?\s*', 'hand_none'),
    (r'手(?:牌|卡|里)?\s*(?:有|含|包含)\s*[：:]?\s*', 'hand_any'),
    (r'(?:我(?:方)?|自己)?\s*场上(?:有|存在|站着有|站着)\s*[：:]?\s*',
     'my_field_all'),
)

# 卡名清单到哪儿为止：碰到下一个条件的主语就停。
# 🔴 没有这个边界，「手牌含狼烟，我方场上没有怪兽」会把后半句整段当成卡名，
#    然后因为查不到这张卡而报一堆莫名其妙的错。
_NAME_STOP = (r'(?:我方|我|对手|对方|敌方|自己|回合|阶段|条件|如果|当|'
              r'能|不能|墓地|后场|怪兽|魔陷)')


def _hand_rules_all(text, sem):
    """整行先处理"手牌/场上有某张卡"。

    🔴 为什么必须在**切段之前**跑：卡名清单里本来就用逗号分隔
       （「手牌含全部 狼烟, 阴鬼」），先按逗号切段会把第二张卡切成另一段，
       于是变成"含全部 狼烟" + 一个认不出的「阴鬼」。
    """
    made = []
    for _ in range(4):                      # 一行最多认 4 条，够用
        hit = False
        for pat, key in _HAND_PATS:
            m = re.search(pat, text)
            if not m:
                continue
            rest = text[m.end():]
            # 到"下一个条件的主语"或行尾为止
            cut = re.search(_NAME_STOP, rest)
            body = rest[:cut.start()] if cut else rest
            names = [x.strip(' 　：:') for x in re.split(r'[、,，/和及]', body)
                     if x.strip(' 　：:')]
            names = [x for x in names
                     if x and not re.fullmatch(r'\d+\s*[张只枚]?', x)]
            if not names:
                continue
            sem[key] = names
            made.append((m.group(0) + body, key))
            text = text[:m.start()] + ' ' + text[m.end() + len(body):]
            hit = True
            break
        if not hit:
            break
    return text, made

def _strip_filler(seg):
    """把"的时候/的话/如果/当…时/才/就"这类纯语气剥掉，剩下没认出来的才报。

    🔴 也剥掉「的卡 / 的怪」这种残留名词：条件里已经说清"哪个区域"了，
       「对手指定了我方墓地的卡」认完之后剩下一个「的卡」不该算"没认出来"。
    """
    s = seg
    for pat in (r'^(?:如果|假如|若是|当|在)', r'(?:的时候|时候|的话|之时|时)$',
                r'^(?:并且|而且|同时|还有|另外|以及|且|和|还有)',
                r'(?:才|就|再)$', r'(?:的卡|的怪兽|的怪|的盖卡)$',
                r'^(?:对手|对方|敌方|我方|自己|自家)$',
                r'^(?:对手|对方|敌方|我方|自己|自家)?(?:发动|使用|开出|打出)$',
                r'^[的是了]', r'[的]$'):
        s = re.sub(pat, '', s.strip())
    return s.strip(' ，,、')


def translate(text, target='note', series=None):
    """中文 → 规范条件。

    返回 dict：
        sem       归一后的语义（调试/合并用）
        text      知识库格式的规范串（target=note 时才是权威产物）
        lines     combo `[适用]` 的行（target=combo 时才是权威产物）
        unparsed  没认出来的原文片段（**必须给用户看**）
        warnings  能力差集 / 歧义提醒
        unknown   unparsed 是否非空（调用方据此决定要不要拦住保存）
    """
    global _WARN
    _WARN = []
    if series:
        SERIES.update(series)
    sem = {}
    # 🔴 手牌清单要在切段**之前**吃掉（卡名之间本来就用逗号分隔）。
    text, _ = _hand_rules_all(text or '', sem)
    segs = [s for s in re.split(r'[，,;；。\n、]+', text or '') if s.strip()]
    left = []
    for s in segs:
        s = s.strip()
        # 🔴 顺序有讲究：`_flag_rules` 必须在 `_phase_rules` 之前。
        #    「不能进战斗阶段」如果先被阶段规则吃掉「战斗阶段」，就变成
        #    phase=battle（意思正好相反），剩下「不能进」还会被报成没认出来。
        for fn in (_turn_rules, _count_rules, _flag_rules, _phase_rules,
                   _opp_act_rules, _grave_series_rules):
            s, _made = fn(s, sem)
        s = _strip_filler(s)
        if s and len(re.sub(r'[的了是才就都也都]', '', s)) > 0:
            left.append(s)
    out = {'sem': sem, 'text': '', 'lines': [], 'unparsed': left,
           'warnings': list(_WARN), 'unknown': bool(left)}
    if target == 'combo':
        out['lines'], _w = to_combo(sem)
    else:
        out['text'], _w = render_note(sem)
    out['warnings'] = list(_WARN) + _w
    return out


# =====================================================================
# 2. 语义 → 各目标的规范串
# =====================================================================
def to_note(sem):
    """语义 → 知识库 `when` 的 dict（键就是 kb_build.WHEN_KEYS）。

    返回 (dict, warnings)。**这里不产出字符串** —— 渲染统一走
    `kb_build.dump_when`，保证顺序和转义规则只有一份。
    """
    w = []
    out = {}
    if sem.get('turn'):
        out['turn'] = sem['turn']
    for side, pre in (('my', 'min_my'), ('opp', 'min_opp')):
        for zone, suffix in (('monsters', '_monsters'), ('backrow', '_backrow')):
            slot = sem.get('%s_%s' % (side, zone))
            if not slot:
                continue
            if 'min' in slot:
                out['%s%s' % (pre, suffix)] = slot['min']
            if 'max' in slot:
                out['max_%s%s' % (side, suffix)] = slot['max']
    for k in ('can_battle', 'kill', 'asceticism_consumable'):
        if k in sem:
            out[k] = bool(sem[k])
    for k in ('phase', 'opp_act_from', 'opp_act_kind', 'opp_act_targets',
              'opp_summon_kind'):
        if sem.get(k):
            out[k] = sem[k]
    if sem.get('grave_series'):
        out['min_grave_setcode'] = dict(sem['grave_series'])
    # 卡片知识库没有"手牌/场上有某张卡"这种条件：`when` 是在**这张卡要发的时候**
    # 判的，手牌早就不在了。与其静默丢掉，不如明确告诉用户"这条只在 combo 里有效"。
    for k, cn in (('hand_any', '手牌含'), ('hand_all', '手牌含全部'),
                  ('hand_none', '手牌不含'), ('my_field_all', '我方场上有')):
        if sem.get(k):
            w.append('「%s」不是卡片知识库的条件（那是 combo 的起手前提），'
                     '这条没写进 when —— 要它生效请写在剧本的 [适用] 里。' % cn)
    return out, w


def _card_refs(names):
    """卡名清单 → `卡名(id)` 的写法（combo 规范格式要求）。

    🔴 查不到 / 重名的**不瞎猜**：原样保留，并且一定要 warn ——
       猜错的表现是剧本挂在一张完全无关的卡上，编译期不报错、实战里永远不触发。
    """
    try:
        import combo_spec as CS
    except Exception:                       # noqa: BLE001
        return list(names), []
    out, w = [], []
    for nm in names:
        try:
            cid = CS.NL.resolve_card(nm)
            out.append(CS.card_ref(cid))
        except Exception as ex:              # noqa: BLE001
            out.append(nm)
            w.append('卡名「%s」没能对上卡库（%s）——先按原样写进去了，'
                     '编译那一步会报错，改中间那栏就行。' % (nm, ex))
    return out, w


def to_combo(sem):
    """语义 → combo `[适用]` 的行（文本，可直接粘进剧本）。"""
    w = []
    lines = []
    if sem.get('turn'):
        lines.append('回合 = %s' % ('我方' if sem['turn'] == 'me' else '对手'))
    for k, cn in (('hand_any', '手牌含'), ('hand_all', '手牌含全部'),
                  ('hand_none', '手牌不含'), ('my_field_all', '我方场上有')):
        got = sem.get(k)
        if not got:
            continue
        if isinstance(got, str):
            got = [got]
        refs, _w = _card_refs(got)
        w.extend(_w)
        lines.append('%s = %s' % (cn, ', '.join(refs)))
    for side, pre, cn in (('my', 'my', '我方怪兽'), ('opp', 'opp', '对手怪兽')):
        slot = sem.get('%s_monsters' % side)
        if not slot:
            continue
        if 'min' in slot:
            lines.append('%s >= %d' % (cn, slot['min']))
        if 'max' in slot:
            lines.append('%s <= %d' % (cn, slot['max']))
    slot = sem.get('opp_backrow')
    if slot:
        if 'min' in slot:
            lines.append('对手后场 >= %d' % slot['min'])
        if 'max' in slot:
            lines.append('对手后场 <= %d' % slot['max'])
    # combo 的 [适用] 没有这些键（它判的是"起手能不能开始打"，不是"这一手该不该发"）
    for k, cn in (('my_backrow', '我方后场'), ('phase', '阶段'),
                  ('opp_act_from', '对手从哪发动'), ('opp_act_kind', '对手发动什么'),
                  ('opp_act_targets', '对手指定了谁'),
                  ('opp_summon_kind', '对手召唤方式'),
                  ('grave_series', '墓地系列张数'),
                  ('can_battle', '能进战斗阶段'), ('kill', '能打死'),
                  ('asceticism_consumable', '荒行消耗')):
        if sem.get(k):
            w.append('「%s」不是 combo 剧本的条件（那是卡片知识库的发动条件），'
                     '这条没写进剧本 —— 要它生效请写进卡片知识库的 when。' % cn)
    if not lines:
        w.append('一条条件都没生出来：这个目标能写的条件里没有你说到的那些。')
    return lines, w


def render_note(sem):
    """语义 → 知识库规范串（唯一出口，保证和 kb_build 的格式一字不差）。"""
    import kb_build as KB
    d, w = to_note(sem)
    return KB.dump_when(d), w


# =====================================================================
# 3. 反向：规范串 → 人话（核对用）
# =====================================================================
def reverse(text, target='note'):
    """规范串 → 中文句子 list。用来回答"我到底给这张卡写了什么"。"""
    out = []
    if target == 'combo':
        for ln in (text or '').splitlines():
            ln = ln.strip()
            if not ln:
                continue
            m = re.match(r'^(回合|手牌含全部|手牌含|手牌不含|我方场上有|'
                         r'我方怪兽|对手怪兽|对手后场)\s*[=<>]=?\s*(.+)$', ln)
            if m:
                k, v = m.group(1), m.group(2).strip()
                if k == '回合':
                    out.append('%s' % ('我的回合' if '我' in v else '对手的回合'))
                elif k == '手牌含':
                    out.append('手牌里有 %s（有其一即可）' % v)
                elif k == '手牌含全部':
                    out.append('手牌里同时有 %s' % v)
                elif k == '手牌不含':
                    out.append('手牌里没有 %s' % v)
                elif k == '我方场上有':
                    out.append('我方场上有 %s' % v)
                else:
                    op = re.search(r'[<>=]+', ln).group(0)
                    sym = '≤' if '<' in op else ('≥' if '>' in op else '=')
                    out.append('%s %s %s' % (k, sym, v))
            else:
                out.append(ln)
        return out
    import kb_build as KB
    w = KB.parse_when(text, '核对') or {}
    KB._errors[:] = []
    for k, v in w.items():
        out.append(_one_cn(k, v))
    return out


def _one_cn(k, v):
    if k in VALUE_CN:
        return '%s：%s' % (_key_cn(k), VALUE_CN[k].get(v, str(v)))
    if isinstance(v, bool):
        base = _key_cn(k)
        return base if v else '不%s' % base
    if k == 'min_grave_setcode' and isinstance(v, dict):
        return '墓地至少有 %s 张 %s' % (
            '、'.join(str(n) for n in v.values()),
            '、'.join(_series_cn(c) for c in v))
    return '%s %s' % (_key_cn(k).replace(' N', '').replace('N', '').strip(), v)


def _series_cn(code):
    for k, c in SERIES.items():
        if c == str(code).lower():
            return k
    return str(code)


def _key_cn(k):
    for key, label, _ex in CATALOG_NOTE:
        if key == k:
            return label
    return k


CAT = {k: label for k, label, _e in CATALOG_NOTE}


# =====================================================================
# 4. 补漏：这个目标还能写哪些条件
# =====================================================================
def catalog(target='note'):
    """[(键, 中文, 示例句)] —— 按"常用在前"排好。"""
    return list(CATALOG_COMBO if target == 'combo' else CATALOG_NOTE)


def missing(current, target='note'):
    """`current`（规范串或 dict）里**还没用到**的条件键 → catalog 子集。

    这是"遗漏"最直接的答案：用户以为自己写全了，其实 18 个键只用了 2 个。
    """
    if isinstance(current, str):
        if target == 'combo':
            used = set()
            for ln in current.splitlines():
                m = re.match(r'^\s*([^=<>=\s]+)', ln)
                if m:
                    for key, _l, _e in CATALOG_COMBO:
                        if m.group(1).startswith(key) or key.startswith(m.group(1)):
                            used.add(key)
        else:
            import kb_build as KB
            used = set((KB.parse_when(current, '补漏') or {}).keys())
            KB._errors[:] = []
    else:
        used = set((current or {}).keys())
    return [(k, l, e) for k, l, e in catalog(target) if k not in used]


# =====================================================================
# 5. CLI
# =====================================================================
def _show(text, target='note', quiet=False):
    r = translate(text, target)
    if quiet:
        return r
    print('输入：%s' % text)
    if target == 'combo':
        print('条件：')
        for ln in (r['lines'] or ['（无）']):
            print('    %s' % ln)
    else:
        print('条件：%s' % (r['text'] or '（无）'))
    for u in r['unparsed']:
        print('  ⚠️ 没认出来：%s' % u)
    for w in r['warnings']:
        print('  ⚠️ %s' % w)
    if not r['unparsed'] and not r['warnings']:
        print('  ✅ 全部认出来了')
    return r


def main():
    ap = argparse.ArgumentParser(description='中文 → 规范条件（知识库 when / combo [适用]）')
    ap.add_argument('text', nargs='?', help='自然语言；写 - 从标准输入读；或给一个 .txt 路径')
    ap.add_argument('--target', choices=['note', 'combo'], default='note',
                    help='note=卡片知识库 when（默认）/ combo=剧本 [适用]')
    ap.add_argument('--catalog', action='store_true', help='列出所有能写的条件')
    ap.add_argument('--reverse', metavar='SPEC', help='规范串 → 人话（核对用）')
    ap.add_argument('--missing', metavar='SPEC', help='哪些条件还没用到')
    ap.add_argument('--check', action='store_true',
                    help='额外用 kb_build.parse_when 自校验一遍（推荐）')
    a = ap.parse_args()

    if a.catalog:
        print('%s 能写的条件（%d 条）：' % (
            'combo [适用]' if a.target == 'combo' else '卡片知识库 when',
            len(catalog(a.target))))
        for k, label, ex in catalog(a.target):
            print('  %-24s %-16s 例：%s' % (k, label, ex))
        return 0
    if a.reverse:
        for ln in reverse(a.reverse, a.target):
            print('  · %s' % ln)
        return 0
    if a.missing:
        miss = missing(a.missing, a.target)
        print('还没用到 %d 条（共 %d）：' % (len(miss), len(catalog(a.target))))
        for k, label, ex in miss:
            print('  %-24s %-16s 例：%s' % (k, label, ex))
        return 0

    text = a.text
    if text == '-':
        text = sys.stdin.read()
    elif text and os.path.isfile(text):
        with open(text, encoding='utf-8-sig') as f:
            text = f.read()
    if not text:
        ap.print_help()
        return 2

    lines = [ln for ln in text.splitlines() if ln.strip()]
    bad = 0
    for ln in lines:
        if ln.lstrip().startswith('#'):
            continue
        r = _show(ln.strip(), a.target)
        if a.check and a.target == 'note':
            import kb_build as KB
            KB._errors[:] = []
            KB.parse_when(r['text'], '自校验') if r['text'] else None
            if KB._errors:
                print('  ❌ 生成的串编译不过：%s' % '；'.join(KB._errors))
                bad += 1
            KB._errors[:] = []
        if r['unknown']:
            bad += 1
        print()
    return 1 if bad else 0


if __name__ == '__main__':
    raise SystemExit(main())
