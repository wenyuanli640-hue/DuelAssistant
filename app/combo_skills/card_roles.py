# -*- coding: utf-8 -*-
"""卡牌角色层（决策层第 2 层）—— 运行时用的全卡池卡面知识。

数据由 `build_card_roles.py` 从 `environments/card_kb.py` 离线导出
（`combo_skills/data/card_roles.json`，约 400KB，懒加载）。

── 为什么这一层存在 ────────────────────────────────────────────────
决策层要知道"这张卡到底是来干什么的"：它能检索？能展开？是终端大怪？是手坑？
不知道这些，规划器就只能按打点数数 ⇒ **哪里亮了点哪里**。

这一层不是手写的几张卡，而是**覆盖全卡池**（当前 14440 张），
所以它是"让工具学会玩所有卡组"的地基：
新增一副牌 = 丢进 .ydk → 这层立刻知道每张卡的角色 → 战术包才可能自动生成。

🔴🔴 **绝不照搬 card_kb 的 `_role`**
card_kb 里有一条"魔法/陷阱没识别出更具体角色时一律判 removal"的兜底
（那是为 SIDE 卡片推荐设计的）。后果：**7941 张卡戴着 removal 帽子**，
安全地带（保护）、究极·背水之阵（爆发）全被当成解场。
运行时绝不能吃这个亏 —— 所以这里只导出**细粒度 tags**，
角色由本模块自己按标签推断（见 `runtime_role`）。

🔴 **查不到怎么办**：返回 None / 空集，**绝不猜**。
查不到说明这张卡在导出时的卡池里，让上层按"无额外知识"处理，
比给个瞎猜的角色安全（瞎猜的角色会被规划器当真，反而更蠢）。
"""

import os
import json
from combo_skills import tuning as _TU
from combo_skills import card_overrides as _CO

_HERE = os.path.dirname(os.path.abspath(__file__))
_DATA = os.path.join(_HERE, 'data', 'card_roles.json')

_ENABLED = _TU.flag('YGO_CARD_ROLES')

TYPE_MONSTER = 0x1
TYPE_SPELL = 0x2
TYPE_TRAP = 0x4
# 🔴 必须是这一串，**绝不能写成 0x41**（记忆里踩过的坑）
EXTRA_BITS = 0x40 | 0x2000 | 0x800000 | 0x4000000

# 魔陷的"表侧留场"类型位（ygopro constant.lua）。已用真卡数据核过：
#   六武之门 27970830 = 0x20002（永续魔法）、六武众的团结 72345736 = 0x20002、
#   诸刃 21007444 = 0x4（通常陷阱）、荒行 27821104 = 0x10002（速攻）、
#   光之护封剑 72302403 = 0x2（通常魔法，靠效果赖在场上）。
TYPE_QUICKPLAY = 0x10000
TYPE_CONTINUOUS = 0x20000
TYPE_EQUIP = 0x40000
TYPE_FIELD = 0x80000

_CACHE = None          # None=未加载，False=加载失败
_TAG_ORDER = []
_CARDS = {}


# ---------------------------------------------------------------- 加载
def _ensure():
    """懒加载。首次查询读一次盘；失败就把 _CACHE 置 False，从此静默退化。"""
    global _CACHE, _TAG_ORDER, _CARDS
    if _CACHE is not None:
        return _CACHE
    if not _ENABLED:
        _CACHE = False
        return _CACHE
    try:
        with open(_DATA, encoding='utf-8') as f:
            raw = json.load(f)
        _TAG_ORDER = raw.get('_tag_order') or []
        _CARDS = raw.get('_cards') or {}
        _CACHE = True
    except Exception:
        _CACHE = False
    return _CACHE


def reload():
    """重新加载（主要在测试里用）。"""
    global _CACHE
    _CACHE = None
    return _ensure()


def loaded():
    loaded_ok = _ensure()
    return bool(loaded_ok) and bool(_CARDS)


def pool_size():
    return len(_CARDS) if _ensure() else 0


# ---------------------------------------------------------------- 基础查询
def tags_of(cid):
    """标签集合（如 {'search','special'}）。查不到返回空 frozenset。"""
    if not cid or not _ensure():
        return frozenset()
    row = _CARDS.get(str(int(cid)))
    if row is None:
        return frozenset()
    mask = row[0]
    return frozenset(t for i, t in enumerate(_TAG_ORDER) if mask >> i & 1)


def has_tag(cid, tag):
    return tag in tags_of(cid)


def meta_of(cid):
    """(type, atk, level)；查不到返回 (None, None, None)。"""
    if not cid or not _ensure():
        return (None, None, None)
    row = _CARDS.get(str(int(cid)))
    if row is None:
        return (None, None, None)
    try:
        return (int(row[1]), int(row[2]), int(row[3]))
    except Exception:
        return (None, None, None)


def is_monster(cid):
    t = meta_of(cid)[0]
    return bool(t) and bool(t & TYPE_MONSTER)


def is_spell(cid):
    t = meta_of(cid)[0]
    return bool(t) and bool(t & TYPE_SPELL)


def is_trap(cid):
    t = meta_of(cid)[0]
    return bool(t) and bool(t & TYPE_TRAP)


def is_extra(cid):
    t = meta_of(cid)[0]
    return bool(t) and bool(t & EXTRA_BITS)


def is_permanent_st(cid):
    """表侧表示会**一直留在场上**的魔陷：永续魔法 / 装备魔法 / 场地魔法 / 永续陷阱。

    用途 = 「拆后场」该不该点它（旋风，2026-10-29 用户指定）：
    里侧盖卡一律可以拆，表侧只拆这几类 —— 表侧的通常魔法/速攻/通常陷阱
    结算完本来就该进墓地，值得点它们的唯一例外是「光之护封剑」那种
    靠自身效果赖在场上的，而那是**逐张点名**的例外，不归这个函数管。

    ⚠️ 查不到类型返回 False（不是 True）：宁可少拆一张，也不要把
       通常魔法当成永续魔法点掉。
    """
    t = meta_of(cid)[0]
    if not t:
        return False
    return bool(t & (TYPE_CONTINUOUS | TYPE_EQUIP | TYPE_FIELD))


# ---------------------------------------------------------------- 角色推断
def runtime_role(cid):
    """运行时角色。返回枚举字符串之一，查不到返回 None。

    engine       检索/抽滤 —— 这套牌的牌发动机
    extender     自己从手上特召/铺场 —— 展开件
    boss         额外卡组 / 高星上级 —— 终端
    interaction  康/手坑 —— 打断与反制
    removal      破坏/除外他人的卡 —— 解场
    protection   保护/替身 —— 保场面
    resource     墓地回收/利用 —— 资源
    beater       低星高打点 —— 站场输出
    utility      以上都不是 —— 暂未识别

    ⚠️ **已知上游缺陷（不是本层的锅，要单独治）**：
      card_kb 的标签抽取对"中文卡面省略主语"处理不完整。典型受害者：
      安全地带(38296564) 因卡面写了离场破坏条款被标成 removal，实际是保护类。
      要根治得回去改 `environments/card_kb.py` 的抽取规则 ——
      本层的原则是**不拿弱信号编角色**，但也不假装能修好上游的错标。

    🔴 **人工标定优先**：`card_overrides.json` 里写了这张卡的 role 就直接返回，
       连 tags 查不到都不影响（有人明确说过它是什么，比关键词匹配可信）。
       实测：本家 45 种卡有 16 种被这层标错/标粗，removal 一类吃掉全卡组 51%，
       所以这个口子是必须的，不是锦上添花。
    """

    ov = _CO.role(cid)
    if ov:
        return ov

    tags = tags_of(cid)
    if not tags:
        return None
    monster = 'monster_effect' in tags
    backrow = 'backrow' in tags

    # 反制优先：一张既能康又能炸的卡，它存在的首要意义是打断
    if 'negate' in tags or 'handtrap' in tags:
        return 'interaction'
    # 发动机优先于展开：检索/抽滤是"让这套牌转起来"的东西
    if 'search' in tags or 'draw' in tags:
        return 'engine'
    # 怪兽自己能特召 = 展开件；额外卡组里靠特召出场的，多半就是终端本身
    if monster and 'special' in tags:
        return 'boss' if is_extra(cid) else 'extender'
    if 'removal' in tags:
        return 'removal'
    if 'protect' in tags or 'float' in tags:
        return 'protection'
    if 'grave' in tags:
        return 'resource'
    # 🔴 **只剩 special 的魔陷不许编成 resource**。
    #    实测：奈落的落穴/神之宣告/激流葬都被打上了 `special`，但那是因为
    #    卡面写了"怪兽被**特殊召唤时**"——这是**触发条件**，不是它自己能拉怪。
    #    card_kb 对这个维度的主语判别没做（只对 negate/removal/protect/float 做了），
    #    于是它们全被本函数判成 resource（"会回收资源的牌"），纯粹是想当然。
    #    宁可落到下面的 backrow 经验兜底，也不要拿弱信号编一个具体角色。
    if backrow:
        # 🔴 继承 card_kb 的经验兜底（原文已论证）：中文卡面大量省略主语，
        #    导致 **旋风 / 黑洞 / 地碎 / 月之书** 这些最典型的解场卡**连 removal
        #    标签都没标出来**（实测 tags 只有 backrow）。而"这张卡是魔或陷"是
        #    100% 可靠的 type 位，魔陷的作用几乎必然是解场/应对。
        #    相比标成 unknown 让规划器完全看不见这些后场，按 removal 计更接近真相。
        return 'removal'
    if is_extra(cid):
        return 'boss'
    if 'beater' in tags or 'swarm' in tags:
        return 'beater'
    return 'utility'


# ---------------------------------------------------------------- 卡组画像
def deck_profile(cids):
    """给一副牌做"角色画像"。

    这就是**战术包自动生成的第一块砖**：
    丢进一副 .ydk（主+备+额外），立刻能看出这副牌靠什么赢
    （多少张发动机 / 多少个展开件 / 终端是谁 / 有没有康），
    不必先给它手写剧本。返回 dict，键是角色名，值是 [(cid, 出现次数)]。
    """
    if not _ensure():
        return {}
    cnt = {}
    for cid in cids:
        try:
            key = int(cid)
        except (TypeError, ValueError):
            continue
        if str(key) not in _CARDS:
            continue
        cnt.setdefault(key, 0)
        cnt[key] += 1
    prof = {}
    for cid, n in cnt.items():
        prof.setdefault(runtime_role(cid), []).append((cid, n))
    for r in prof:
        prof[r].sort(key=lambda x: -x[1])
    return prof


def summarize_profile(prof):
    """把 deck_profile 的结果压成一行人话（报告/日志用）。"""
    if not prof:
        return '（无卡面知识）'
    order = ['engine', 'extender', 'boss', 'interaction', 'removal',
             'protection', 'resource', 'beater', 'backrow', 'utility']
    parts = []
    for r in order:
        items = prof.get(r)
        if not items:
            continue
        n = sum(x[1] for x in items)
        parts.append('%s×%d' % (r, n))
    return ' '.join(parts)
