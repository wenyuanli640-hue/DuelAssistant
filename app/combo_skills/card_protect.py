# -*- coding: utf-8 -*-
"""抗性 / 结算预测知识层 —— 「这个效果发出来到底有没有用」。

数据由 `build_card_protect.py` 从卡面原文离线导出
（`combo_skills/data/card_protect.json`，约 19KB，懒加载）。

── 它补的是 `card_triggers` 补不了的那一半 ──────────────────────────
`card_triggers` 只会说「目标该在对手那边」。可"对手那边有只怪"不等于
"打得到它"：

  · 对手的怪「不受其他卡的效果影响」→ 发什么都是白费
  · 对手的怪「不会成为对方的效果的对象」→ 取对象的卡发动后选不到目标，
    cost 白付、卡还占着格子
  · 对手的怪「不会被效果破坏」→ 破坏类的卡只剩一半价值

还有反向的一类：**我方怪兽被持续无效着**（技能抽取），它付 LP / 解放
的代价发动效果，结算时照样无效 —— 纯亏一次 cost。

## 结算预测：为什么需要「发动时自我离场」
技能抽取无效的是「**场上**的表侧表示怪兽的效果」。所以：

  救援兔「把场上的这张卡除外才能发动」→ 结算时已不在场上 → 无效不到它
                                        → 神之警告对它**有价值**
  代行者金星（留在场上）              → 结算时仍在场上 → 效果本来就不发
                                        → 神之警告对它**是浪费**

这条区分只能靠「发动代价会不会把自己移出场上」，已从卡面抽出。

🔴 **卡库里查不到的卡一律返回 None，不许猜"没有抗性"。**
   猜"没有抗性"比不判更危险 —— 它会让这道闸门在未知卡池上永远放行，
   而看起来像在工作。

开关：`YGO_PROTECT=0` 关掉（回退到没有这层知识的行为）。
"""

import json
import os
from combo_skills import tuning as _TU

_HERE = os.path.dirname(os.path.abspath(__file__))
_DATA = os.path.join(_HERE, 'data', 'card_protect.json')

_ENABLED = _TU.flag('YGO_PROTECT')

# 与 build_card_protect.py 的编码表一一对应
P_IMM_ALL = 1 << 0
P_IMM_MON = 1 << 1
P_IMM_ST = 1 << 2
P_UNTRGT_OPP = 1 << 3
P_UNTRGT_ANY = 1 << 4
P_INDEST = 1 << 5
P_BIND = 1 << 6

A_TARGETS = 1 << 0
A_DESTROY = 1 << 1
A_SELF_LEAVE = 1 << 2

NULL_NONE = 0
NULL_FIELD = 1

_CACHE = None          # None=未加载，False=加载失败
_CARDS = {}

NULL_LABEL = '场上的表侧表示怪兽的效果无效化'


# ---------------------------------------------------------------- 加载
def _ensure():
    global _CACHE, _CARDS
    if _CACHE is not None:
        return _CACHE
    if not _ENABLED:
        _CACHE = False
        return _CACHE
    try:
        with open(_DATA, encoding='utf-8') as f:
            raw = json.load(f)
        _CARDS = raw.get('_cards') or {}
        _CACHE = True
    except Exception:
        _CACHE = False
    return _CACHE


def loaded():
    return bool(_ensure())


def pool_size():
    return len(_CARDS) if _ensure() else 0


def _exists(cid):
    """这张卡在卡库里存在吗（用来区分"没抗性"和"我们不认识"）。"""
    try:
        from combo_skills import board as B
        return B.card_info(cid) is not None
    except Exception:
        return False


def _row(cid):
    if not _ensure():
        return None
    try:
        return _CARDS.get(str(int(cid)))
    except Exception:
        return None


# ---------------------------------------------------------------- 查询
def fact(cid):
    """这张卡的全部相关事实；卡库不认识的卡返回 None（不许猜）。

    返回 dict:
      protect    {imm_all, imm_mon, imm_st, untgt_opp, untgt_any,
                  indest, bind}
      targets    这张卡的效果要不要取对象
      destroys   这张卡的效果含破坏
      self_leaves 发动代价会把自己移出场上
      null       0=无 / 1=无条件全场怪兽效果无效
    """
    if not _ensure():
        return None
    try:
        cid = int(cid)
    except (TypeError, ValueError):
        return None
    r = _row(cid)
    if r is None and not _exists(cid):
        return None
    p = r[0] if r else 0
    a = r[1] if r else 0
    n = r[2] if r else NULL_NONE
    return {
        'protect': {
            'imm_all': bool(p & P_IMM_ALL),
            'imm_mon': bool(p & P_IMM_MON),
            'imm_st': bool(p & P_IMM_ST),
            'untgt_opp': bool(p & P_UNTRGT_OPP),
            'untgt_any': bool(p & P_UNTRGT_ANY),
            'indest': bool(p & P_INDEST),
            'bind': bool(p & P_BIND),
        },
        'targets': bool(a & A_TARGETS),
        'destroys': bool(a & A_DESTROY),
        'self_leaves': bool(a & A_SELF_LEAVE),
        'null': n,
    }


def is_protected(cid):
    """有任意一条"打不动"的抗性吗。查不到卡返回 None。"""
    f = fact(cid)
    if f is None:
        return None
    p = f['protect']
    return bool(p['imm_all'] or p['imm_mon'] or p['imm_st']
                or p['untgt_opp'] or p['untgt_any']
                or p['indest'] or p['bind'])


def is_null_field(cid):
    """这张卡是不是「无条件全场怪兽效果无效」（技能抽取）。"""
    f = fact(cid)
    return bool(f and f['null'] == NULL_FIELD)


def self_leaves(cid):
    """发动代价会把自己移出场上吗（除外/解放/送墓）。查不到 → False。"""
    f = fact(cid)
    return bool(f and f['self_leaves'])


def src_class(cid):
    """效果来源的类别：monster / spell / trap / None。"""
    try:
        from combo_skills import board as B
        ci = B.card_info(cid)
    except Exception:
        ci = None
    if not ci:
        return None
    t = ci.get('type') or 0
    if t & 0x1:
        return 'monster'
    if t & 0x2:
        return 'spell'
    if t & 0x4:
        return 'trap'
    return None


# ---------------------------------------------------------------- 判定
def blocks_target(src_cid, tgt_cid):
    """我方 `src_cid` 的效果能不能作用到 `tgt_cid` 上。

    返回原因码（'imm_all' / 'imm_mon' / 'imm_st' / 'untgt' / 'indest'）；
    None = 没有已知阻碍。

    🔴 任何一环查不到就返回 None（宁可漏拦）。特别是 `src` 的
       「取不取对象」查不到时不能假设它取对象 —— 那会把黑洞这类
       不取对象的解场卡一起废掉。
    """
    if not _ensure():
        return None
    ft = fact(tgt_cid)
    if ft is None:
        return None
    p = ft['protect']
    if not any(p.values()):
        return None
    fs = fact(src_cid)
    if fs is None:
        return None
    cls = src_class(src_cid)
    if cls is None:
        return None
    if p['imm_all']:
        return 'imm_all'
    if cls == 'monster' and p['imm_mon']:
        return 'imm_mon'
    if cls in ('spell', 'trap') and p['imm_st']:
        return 'imm_st'
    if fs['targets'] and (p['untgt_opp'] or p['untgt_any']):
        return 'untgt'
    if fs['destroys'] and p['indest']:
        return 'indest'
    return None


def enemy_targets_usable(src_cid, tgt_ids):
    """从一批对手的卡里挑出"我这个效果真能作用到"的那些。

    返回 (可用列表, {被挡的原因: 张数})。查不到卡时**照原样放行**
    （宁可漏拦）—— 这一点由 `blocks_target` 返回 None 保证。
    """
    ok, blocked = [], {}
    for cid in tgt_ids or []:
        why = blocks_target(src_cid, cid)
        if why is None:
            ok.append(cid)
        else:
            blocked[why] = blocked.get(why, 0) + 1
    return ok, blocked


def field_null_src(b):
    """场上有没有「无条件全场怪兽效果无效」的表侧魔陷。返回卡号或 0。"""
    if not _ensure() or b is None:
        return 0
    try:
        ids = list(b.my_faceup('szone') or []) + \
              list(b.opp_faceup('szone') or [])
    except Exception:
        return 0
    for cid in ids:
        try:
            if is_null_field(cid):
                return int(cid)
        except Exception:
            continue
    return 0


def will_be_negated(src_cid, b, on_field=True):
    """源码发动后，效果会不会在结算时被持续无效场吞掉。

    `on_field` 必须是**它发动时所在位置**是不是场上 —— 手卡发动的手坑
    （遮蒙者/乌鸦）不受技能抽取影响，传 False。

    判据三连：
      1. 它是怪兽效果（魔法/陷阱的技能抽取管不到）
      2. 场上有技能抽取型持续无效
      3. 它的发动代价**不会**把自己移出场上（救援兔会，所以放行）
    """
    if not _ensure() or b is None or not on_field:
        return False
    if src_class(src_cid) != 'monster':
        return False
    if not field_null_src(b):
        return False
    if self_leaves(src_cid):
        return False
    return True


def describe(cid):
    """调试用：一行说清这张卡的抗性与发动面。"""
    f = fact(cid)
    if f is None:
        return '（卡库不认识，无知识）'
    p = f['protect']
    names = [n for n, k in (('不受全效果', 'imm_all'),
                            ('不受怪兽效果', 'imm_mon'),
                            ('不受魔陷效果', 'imm_st'),
                            ('不可被对方取对象', 'untgt_opp'),
                            ('不可被取对象', 'untgt_any'),
                            ('不被效果破坏', 'indest'),
                            ('不被战斗破坏', 'bind')) if p[k]]
    out = '抗性[%s]' % ('、'.join(names) or '无')
    if f['targets']:
        out += ' 取对象'
    if f['destroys']:
        out += ' 破坏'
    if f['self_leaves']:
        out += ' 发动离场'
    if f['null'] == NULL_FIELD:
        out += ' ' + NULL_LABEL
    return out
