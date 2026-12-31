# -*- coding: utf-8 -*-
"""效果账本：记「本回合已经对哪个目标做过哪一类事」（用户方案 §2.2 的落地版）。

## 它补的是什么洞

现有代码只有**连锁内去重**（`blk_chain_dup`：同一连锁里不发两张同类卡）。
它管不住**跨连锁的重复**，也就是最常见的那种白亏：

    第 1 张魔族之链锁了对手的怪（那个怪已经被无效了）
    → 手牌第 2 张魔族之链再锁**同一只**  ⇒ 第二张纯白亏
    第 1 张月之书把对手的怪盖了
    → 第 2 张月之书再盖**同一只**        ⇒ 第二张纯白亏（它已经里侧了）

## 🔴 三个与方案不同、必须写明白的口径

**① 键没有 uid，只能用位置 + 卡号**
   SelectCard 包里只有 `con/loc/seq/id`（**盖着的卡 id 是 0**）。所以键取
   `(loc, con, seq, id, kind)`：
     · 同一张卡换区域 ⇒ loc 变 ⇒ 键变（对：状态不同了，可以再动它）
     · 同位置换了张卡 ⇒ id 变 ⇒ 键变（对：那是另一只怪）
     · 两张同名卡并列 ⇒ seq 不同 ⇒ 键不同（对）
   唯一会误判的是"同一张卡同一回合回到同一格"，极罕见，代价可忽略。

**② 判重只能放在"选目标之前"，不能放在"发动之后"**
   方案在 `ActionCandidate.TargetUids` 上判重 —— 它在发动前就有目标了。
   我们的引擎是"**先发动、再选目标**"，所以：
     · `choose_idle` 发动前：这张卡**所有可能目标**都已被命中过 ⇒ 别发（省钱的那条）
     · `choose_targets` 选目标时：已命中的目标排到后面（兜底）
   只有前一条真能省下一张卡。

**③ 记录是"乐观"的：发出去了就记，不等结算**
   方案要求"结算成功后才 Record"。我们拿不到可靠的结算事件（被无效的卡
   和成功的卡从协议上看不出差别）。乐观记录的代价是**可能多拦一次**
   （那张其实被无效了），收益是**一定不会重复浪费**。选后者：
   漏拦一次 = 白亏一张卡；多拦一次 = 少打一张本来也不该打的卡。

开关：`YGO_LEDGER=0` 全部退化成空操作（= 旧行为）。
"""

import os
from combo_skills import tuning as _TU

_ON = _TU.flag('YGO_LEDGER')

# 位置常量（ygopro script/constant.lua）
LOC_MZONE = 0x04
LOC_SZONE = 0x08
LOC_GRAVE = 0x10

_LOCK = {}
_SLOTS = {}          # slot -> 次数（不看 kind，给"这个目标本回合被碰过吗"用）
_TURN = [None]


def on():
    return _ON


def _sync(state):
    """回合变了就清空 —— 这就是方案里的 `ClearWindow(Turn)`。

    🔴 不用挂 `MSG_NEW_TURN` 事件：`state['turn']` 已经是重建层算好的，
       在这里懒比较既少一处接线，又不会因为事件漏接而"账本永远不清"
       （那会变成一次性的永久封锁，比不记还糟）。"""
    t = (state or {}).get('turn')
    if t != _TURN[0]:
        _TURN[0] = t
        _LOCK.clear()
        _SLOTS.clear()


def slot(card):
    """目标卡的键。卡号未知（里侧）时用 0，靠位置区分。"""
    if not card:
        return None
    try:
        seq = card.get('seq')
        return (int(card.get('loc') or 0),
                int(card.get('con') or 0),
                -1 if seq is None else int(seq),
                int(card.get('id') or 0))
    except (TypeError, ValueError):
        return None


def mark(state, card, kind):
    """记一笔：本回合已经对 `card` 做过 `kind` 类事。"""
    if not _ON:
        return
    k = slot(card)
    if k is None:
        return
    _sync(state)
    _LOCK[(k, kind)] = _LOCK.get((k, kind), 0) + 1
    _SLOTS[k] = _SLOTS.get(k, 0) + 1


def seen(state, card, kind):
    """本回合是否已经对 `card` 做过 `kind` 类事。"""
    if not _ON:
        return False
    k = slot(card)
    if k is None:
        return False
    _sync(state)
    return (k, kind) in _LOCK


def seen_any(state, card):
    """本回合是否已经对这张卡做过**任何**事（不分效果类别）。

    给 `choose_targets` 排序兜底用：已经命中过的目标往后排。
    只对**对手的卡**记账（见 skills.py 的 mark 调用点），所以不会跟
    六武众那种"反复指定自己人"的展开冲突。
    """
    if not _ON:
        return False
    k = slot(card)
    if k is None:
        return False
    _sync(state)
    return k in _SLOTS


def reset():
    """测试用：清空全部记录。"""
    _LOCK.clear()
    _SLOTS.clear()
    _TURN[0] = None


def size():
    return len(_LOCK)
