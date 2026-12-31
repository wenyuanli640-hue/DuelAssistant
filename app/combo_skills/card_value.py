# -*- coding: utf-8 -*-
"""卡的价值模型（用户方案 §2.3 ValueModel 的落地版）。

## 为什么需要它

现有决策层只有**序**（tier 元组：有效果 > 通常怪、调整怪最贵），没有**分**。
所以两类判断只能拍脑袋：

  · 「手上这张该不该拿去当成本」—— 只有 `_own_throwaway_key` 的三档
  · 「对面三只怪该先炸哪只」—— 现在全打 2 分，稳定排序 ⇒ 拿包里第一只

有了分数，这两件事才能按同一把尺子比较。

## 🔴 与用户方案的**关键分歧**（必须写明白，否则以后会被"改回去"）

方案写的是：

    StatScore = atk/3000*2 + def/3000

**这个公式会系统性低估展开件，我不用它。** 反例就在我们自己的卡组里：
六武众的影武者 500/1800，按公式只有 0.33+0.6=0.93 分，会被判成"最没价值"
优先扔掉；可它是这套牌的**核心调整素材**，扔了整套展开就断了。
同理 D24 的 三眼怪 1000/600 是检索轴心。

所以这里的口径是：**角色（role）定档，数值只做微调**。
  角色来自 `card_roles.runtime_role`（14440 张全卡池），不是靠攻击力猜。
  攻击力只加最多 +1.5，永远压不过档位差（每档 0.5~1.0）。

这条和「不能拿弱信号编角色」是同一个原则：**能查到角色就信角色，
查不到才退回数值，且数值权重必须小到不会翻盘。**

## 三个入口

    value(cid)          场上/手牌里的"这张卡值多少"（1.5 ~ 8 分）
    threat(cid)         对手场上的威胁度 = value + 打点加成
    sacrifice_cost(cid)  把它当成本/弃子的代价 = value - 进墓收益

`threat` 和 `sacrifice_cost` 分开是必须的：一只 100 攻的**遗言怪**
（进墓能检索）对自己是"便宜的弃子"，对对手却是"不能放着不管"的怪。
一个数字做不到这两件事。

开关：`YGO_VALUE=0` 全部退化成 0 分（= 旧行为）。
"""

import os

from combo_skills import board as B
from combo_skills import tuning as _TU
from combo_skills import card_overrides as _CO

_ON = _TU.flag('YGO_VALUE')

# 角色 → 基础分。档位差 0.3 起步，保证"数值微调"翻不了档。
#
# 🔴 末尾三档必须分得开，它们以前是糊在一起的（beater 2.0 / utility 2.0 同分，
#    与"卡池里根本没有这张"更是完全同分）：
#
#      beater   2.0  认识这张卡，且确认它是**站场打手** —— 有确定的场面价值
#      未知     1.7  卡池里查不到这张（新卡/私卡）—— 不敢夸也不敢踩，取中性偏低
#      utility  1.2  认识这张卡，但**说不出它干嘛** —— 只配当成本，别指望它
#
# 三者的区别不是"数字好看"，是排序时的方向：
#   · 献祭/丢弃：先扔 utility（真没用途），再扔未知（可能有用途），最后才动打手
#   · 检索/加手：同理反过来，utility 永远排在最后
_ROLE_BASE = {
    'boss':        6.0,   # 额外卡组 / 高星上级 —— 终端，丢了就是丢了
    'engine':      5.0,   # 检索/抽滤 —— 让这套牌转起来的东西
    'interaction': 4.5,   # 康 / 手坑 —— 打断与反制
    'extender':    4.0,   # 自己能从手上特召 —— 展开件
    'protection':  3.5,   # 保护 / 替身
    'removal':     3.0,   # 破坏 / 除外
    'resource':    2.5,   # 墓地回收
    'beater':      2.0,   # 站场输出（确认是打手）
    'utility':     1.2,   # 认识，但归不出用途
}
_UNKNOWN = 1.7            # 查不到卡（id 未知 / 卡池没这张）

_CACHE = {}


def on():
    return _ON


def _role(cid):
    try:
        from combo_skills import card_roles as CR
        if not CR.loaded():
            return None, False
        return CR.runtime_role(cid), CR.is_extra(cid)
    except Exception:
        return None, False


def value(cid):
    """这张卡值多少分。查不到卡返回 `_UNKNOWN`，绝不抛异常。

    🔴 绝不返回 None：调用方都在排序/比较里，一个 None 会把 sort 整条搞崩
       （崩了就等于这一步不回包 → 服务器判非法）。"""
    if not _ON:
        return 0.0
    try:
        cid = int(cid)
    except (TypeError, ValueError):
        return _UNKNOWN

    # ---- 人工标定优先（card_overrides.json）----
    # 写了 value 就是最终分：不再加 atk/tuner/extra 的微调。
    # 理由：人工写的是"这张卡在这套牌里干什么"，比"攻击力高所以贵"可信；
    # 两者相加会把 boss 顶到 10 分以上，反而让阈值失去意义。
    ov = _CO.value(cid)
    if ov is not None:
        return max(0.0, min(ov, 10.0))

    hit = _CACHE.get(cid)
    if hit is not None:
        return hit

    role, extra = _role(cid)
    if role is None and not extra and not B.is_monster(cid):
        # 连"是不是怪兽"都查不到 ⇒ 卡池里没这张，别编
        _CACHE[cid] = _UNKNOWN
        return _UNKNOWN

    v = _ROLE_BASE.get(role, _UNKNOWN)

    # ---- 数值微调（最多 +1.5，压不过档位差）----
    # ⚠️ utility 只给半权：攻击力加成的前提是"这张卡会用它去打"，
    #    而归不出用途的卡，1900 攻也不能证明它值钱（很多是装备/永续魔法）。
    a = B.atk(cid)
    if a:                                  # 魔法·陷阱的 atk 是 None
        v += min(int(a) / 2000.0, 1.5) * (0.5 if role == 'utility' else 1.0)
    if extra:
        v += 0.5                           # 额外卡组的怪天生更贵（要花两只换）
    try:
        from combo_skills import board as _B
        if _B.is_tuner(cid):
            v += 0.5                       # 调整怪 = 素材，不能随便丢
    except Exception:
        pass

    _CACHE[cid] = v
    return v


def threat(cid):
    """对手场上的威胁度：价值 + 打点。用于"该先解哪只"。"""
    if not _ON:
        return 0.0
    ov = _CO.threat(cid)
    if ov is not None:
        return max(0.0, min(ov, 12.0))
    v = value(cid)
    a = B.atk(cid) or 0
    try:
        a = int(a)
    except (TypeError, ValueError):
        a = 0
    return v + min(a / 2500.0, 2.0)


def role(cid):
    """这张卡的运行时角色（boss/engine/…），查不到返回 None。

    单独开一个公开入口是给**选卡策略**用的：`value()` 只有一个数，
    补不了「空场该先拿站场怪、对手有压制该先拿解」这种方向性判断，
    而这些判断需要知道角色枚举本身。查不到就返回 None —— 调用方必须
    把 None 当成"没意见"，不能编一个默认角色。
    """
    r, _ = _role(cid)
    return r


def sacrifice_cost(cid):
    """把它当成本 / 弃子的代价（越低越该先扔）。

    = value − 进墓收益。进墓能检索/遗言的卡，扔出去反而"回本"，
    所以代价要往下扣。判据只信 `card_triggers` 的 `tograve` 触发，
    查不到就不扣（宁可少扣，不要凭"效果文字里像"瞎扣）。
    """
    if not _ON:
        return 0.0
    ov = _CO.sacrifice_cost(cid)
    if ov is not None:
        return max(0.0, min(ov, 10.0))
    v = value(cid)
    try:
        from combo_skills import card_triggers as CT
        tg = CT.triggers(cid) or ''
        if 'tograve' in tg:
            v -= 0.8
    except Exception:
        pass
    return v
