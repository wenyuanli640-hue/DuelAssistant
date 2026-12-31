# -*- coding: utf-8 -*-
"""卡牌「时机 / 目标归属」知识层 —— 运行时用的卡面原文知识。

数据由 `build_card_triggers.py` 从 `cards.cdb` 的卡面原文离线导出
（`combo_skills/data/card_triggers.json`，约 215KB，懒加载）。

── 它回答角色层回答不了的两个问题 ──────────────────────────────────
角色层（`card_roles`）只能说"这张卡大概是解场卡"。可：

  · **月之书** 和 **安全地带** 在角色层里都是 `removal`。
    但月之书盖对手=赚、盖自己=纯亏；安全地带恰恰相反。
    不知道"目标该在谁那里"，通用层就只能哪里能点就点哪里 ——
    这正是「月之书盖自己怪、旋风吹自己卡」的根因。

  · **三眼怪** 的检索是「反转时」触发，**雷王** 是「场上存在」。
    生成器不知道 ⇒ 给重坑牌挑了个站不住的通招。

答案都写在卡面原文里，不用训练：
  「以**对方**墓地1张卡为对象」   → 目标归属于对手
  「那只怪兽**变成里侧守备表示**」→ 作用方向有害（该对敌）
  「那只怪兽**不会被战斗破坏**」  → 作用方向有利（该对己）
  「这张卡**召唤成功时**才能发动」→ 触发时机

🔴 **查不到就返回 None，绝不猜**。知识缺失时上层按"没有额外知识"处理，
   比给个瞎猜的归属安全 —— 瞎猜会变成"看起来在思考的乱选"。

开关：`YGO_CARD_TRIGGERS=0` 关掉（回退到没有这层知识的行为）。
"""

import json
import os
from combo_skills import tuning as _TU

_HERE = os.path.dirname(os.path.abspath(__file__))
_DATA = os.path.join(_HERE, 'data', 'card_triggers.json')

_ENABLED = _TU.flag('YGO_CARD_TRIGGERS')

# 与 build_card_triggers.py 的编码表一一对应
SIDES = ('unknown', 'opp', 'mine', 'either')
KINDS = ('unknown', 'monster', 'st', 'grave', 'any', 'banish', 'hand',
         'deck')

_CACHE = None          # None=未加载，False=加载失败
_TRIG_ORDER = []
_CARDS = {}


# ---------------------------------------------------------------- 加载
def _ensure():
    """懒加载。首次查询读一次盘；失败就置 False，从此静默退化。"""
    global _CACHE, _TRIG_ORDER, _CARDS
    if _CACHE is not None:
        return _CACHE
    if not _ENABLED:
        _CACHE = False
        return _CACHE
    try:
        with open(_DATA, encoding='utf-8') as f:
            raw = json.load(f)
        _TRIG_ORDER = raw.get('_trig_order') or []
        _CARDS = raw.get('_cards') or {}
        _CACHE = True
    except Exception:
        _CACHE = False
    return _CACHE


def loaded():
    return bool(_ensure())


def pool_size():
    return len(_CARDS) if _ensure() else 0


def _row(cid):
    if not _ensure():
        return None
    try:
        return _CARDS.get(str(int(cid)))
    except Exception:
        return None


# ---------------------------------------------------------------- 目标归属
def side_of(cid):
    """这张卡以什么为对象时，目标按设计该在谁那里。

    'opp'    明确规定是对方的东西（D.D.乌鸦 → 对方墓地）
    'mine'   明确规定是自己的东西（六武之门 4 豆 → 自己卡组）
    'either' 卡面写「场上…」—— 两边都能点，敌我未定（月之书/旋风）
    None     这张卡不用选对象，或没抽到
    """
    r = _row(cid)
    return SIDES[r[0]] if r else None


def target_kind(cid):
    """目标是什么类型的东西：monster / st / grave / any / None。"""
    r = _row(cid)
    return KINDS[r[1]] if r else None


def harm_of(cid):
    """作用句里"有害"的条数（破坏/除外/回手/盖/降攻/无效）。"""
    r = _row(cid)
    return r[2] if r else 0


def good_of(cid):
    """作用句里"有利"的条数（不会被破坏/不会成为对象/加攻）。"""
    r = _row(cid)
    return r[3] if r else 0


def needs_enemy_target(cid):
    """这张卡的目标按设计应该在**对手**那边 —— 那就必须等有敌目标才发。

    判定：
      卡面明说「对方…」                → 是（D.D.乌鸦、效果遮蒙者）
      卡面说「场上…」且作用方向有害      → 是（月之书、旋风）
      卡面说「场上…」且作用方向有利      → 否（安全地带：那是保护自己的怪）
      卡面说「自己…」                  → 否

    🔴 没有这条知识的卡一律返回 False（不拦）。宁可漏拦，不可乱拦 ——
       乱拦会连"六武之门给自己的怪加攻"这种正确操作一起废掉。
    """
    r = _row(cid)
    if not r:
        return False
    side = SIDES[r[0]]
    if side == 'opp':
        return True
    if side == 'either':
        # 有害且没有有利表述 = 这是张打向对手的卡
        return r[2] > 0 and r[3] <= 0
    return False


def wants_own_target(cid):
    """这张卡的目标按设计应该在**自己**这边（保护/强化/复活到自己场上）。"""
    r = _row(cid)
    if not r:
        return False
    side = SIDES[r[0]]
    if side == 'mine':
        return True
    if side == 'either':
        return r[3] > 0 and r[2] <= 0
    return False


# ---------------------------------------------------------------- 触发时机
def triggers(cid):
    """触发时机名元组：summon / flip / tograve / destroy / oppturn /
    discard / onfield / battle / endphase / tribut。"""
    r = _row(cid)
    if not r:
        return ()
    return tuple(_TRIG_ORDER[i] for i in range(len(_TRIG_ORDER))
                 if r[4] >> i & 1)


def has_trigger(cid, name):
    r = _row(cid)
    if not r:
        return False
    try:
        i = _TRIG_ORDER.index(name)
    except ValueError:
        return False
    return bool(r[4] >> i & 1)


_TRIG_LABEL = {
    'summon': '召唤/特召时',
    'flip': '反转时',
    'tograve': '送墓时',
    'destroy': '被破坏时',
    'oppturn': '对手回合',
    'discard': '需从手卡丢弃',
    'onfield': '场上持续',
    'battle': '战斗时',
    'endphase': '结束阶段',
    'tribut': '需解放',
}


def when_label(cid):
    """人话：这张卡什么时候能用。没抽到就返回空串（别编）。"""
    ts = triggers(cid)
    if not ts:
        return ''
    return '、'.join(_TRIG_LABEL.get(t, t) for t in ts)


def describe(cid):
    """调试用：一行说清这张卡的目标归属与时机。"""
    s = side_of(cid)
    if s is None:
        return '（无目标/时机知识）'
    return '目标%s(%s) 有害%d 有利%d 时机[%s]' % (
        {'opp': '对手', 'mine': '自己', 'either': '任意'}.get(s, s),
        {'monster': '怪兽', 'st': '魔陷', 'grave': '墓地',
         'any': '任意卡'}.get(target_kind(cid), '?'),
        harm_of(cid), good_of(cid), when_label(cid) or '随时')
