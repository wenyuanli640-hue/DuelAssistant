# -*- coding: utf-8 -*-
"""「要不要 / 选哪个」的评估式应答 —— 替换 SelectYesNo 恒答 1、SelectOption 恒答 0。

🔴🔴 **为什么这两条以前是"盲答"，以及为什么不能瞎改成评估式**

`SelectYesNo`（`MSG_SELECT_YESNO`）和 `SelectOption`（`MSG_SELECT_OPTION`）
在引擎协议里**只带描述代号（desc，一串 int32 字符串 id），不带任何卡号、
效果序号、归属字段**。所以光看这两个包本身，**根本无法知道引擎在问什么**。

历史上这里的代码是：

    SelectYesNo  →  P.enc_int32(1)   # 一律答应
    SelectOption →  P.enc_int32(0)   # 永远选第一个

这是纯盲答，确实是"最蠢的一类"。但要把它改聪明，唯一可行的抓手不是去猜 desc
（⚠️ 本项目**没有实测证据**证明 SelectOption 的 desc 遵循 SelectEffectYn 那种
`desc = 卡号*16 + 效果序号` 编码；在没有真盘数据前按那个公式解码会乱选），而是：

    **恢复"当前正在互动的是哪张卡"这个上下文。**

因为 SelectYesNo 几乎总是在我们已经开始了某个效果处理之后才被问到
（"付代价吗 / 要不要继续 / 是否适用"）。只要把它前面那条消息处理时的卡号
记下来（`GenericPolicy` 维护 `_last_card`，来源 SelectEffectYn / SelectChain），
我们就能把同一个问答落到**已成熟的 card_notes / tactics 闸门**上，
与 `SelectEffectYn` 保持同一套判断，不再分叉。

🔴 **默认值的取向是有讲究的**
- 定位不到卡 → **维持旧的"是"**。理由：SelectYesNo 大多是可选的正面/中性效果，
  在无法判断时答"否"会白白丢掉收益；答"是"至少与旧行为一致、可归因、可回退。
- 定位到卡 → 只有**明确有害**才改答"否"（代价自残 / 白白炸自己场 / 目标只能选自己）。
  宁可漏拦，不可误杀 —— 误拦等于白白作废一张牌。

开关：`YGO_YESNO=0` 整体回到旧行为（永远 1 / 永远 0）。
追踪：`YGO_YESNO_TRACE=<路径>` 把真实 desc / options 落盘，用于下个会话实证解码规则。
"""

from combo_skills import tuning as _TU
import os

ENABLED = _TU.flag('YGO_YESNO')
TRACE_PATH = _TU.text('YGO_YESNO_TRACE')

from combo_skills import protocol as P          # noqa: E402
from combo_skills import board as B             # noqa: E402
from combo_skills import tactics as T           # noqa: E402
from combo_skills import card_notes as CN       # noqa: E402


# ---------------------------------------------------------------- 追踪
def _trace(kind, parsed, state, hint, skill_key, last_card, resp):
    """落盘真实数据包，供下个会话实证（不这么做就只能靠猜）。"""
    if not TRACE_PATH:
        return
    try:
        import json
        import time
        rec = {
            't': round(time.time(), 3),
            'kind': kind,
            'hint': hint,
            'skill': skill_key,
            'last_card': last_card,
            'desc': (parsed or {}).get('desc'),
            'options': (parsed or {}).get('options'),
            'turn': (state or {}).get('turn'),
            'resp': resp,
        }
        with open(TRACE_PATH, 'a', encoding='utf-8') as f:
            f.write(json.dumps(rec, ensure_ascii=False) + '\n')
    except Exception:
        pass  # 追踪失败绝不影响决策


# ---------------------------------------------------------------- 卡上下文
def _resolve_card(parsed, last_card, hint):
    """尽力定位"引擎在问哪张卡"。返回卡号或 None。

    优先级：
      1. 包里自带 cid（某些路径会带）
      2. 上一次互动的卡（SelectEffectYn / SelectChain 记下来的）
      3. hint 本身就是卡号（SelectEffectYn 有时如此）——只在它长得像卡号时用

    ⚠️ desc **不参与**解码：SelectYesNo 的 desc 是字符串 id，
    本项目尚无论据证明它等于卡号，拿来当卡号会张冠李戴。
    """
    cid = (parsed or {}).get('id') or (parsed or {}).get('card')
    if cid:
        return int(cid)
    if last_card:
        return int(last_card)
    if hint and 1000 < int(hint) < 40000000:
        # 卡号量级（普通卡的 id 区间），字符串 id 不在这个范围
        return int(hint)
    return None


# ---------------------------------------------------------------- SelectYesNo
def choose_yesno(parsed, state, hint=0, skill_key=None, last_card=None):
    """要不要 —— 评估式应答。返回 int（1=是 / 0=否）。

    只有"明确有害"才答否，其余维持旧的答应行为（见文件头）。
    """
    legacy = 1
    if not ENABLED:
        return legacy
    if state is None:
        # 🔴 没有局面 = 没法判断"会不会炸自己 / 有没有合法目标"，一律回到旧行为。
        #    2026-11-01 全局卡档案之后，卡说明对所有战术包都可见 ⇒ 以前"查不到
        #    说明所以放行"的路径会突然开始拦人。真局 state 永远不是 None，
        #    这里只是兜住异常输入，别让"缺局面"变成"悄悄答否"。
        return legacy

    cid = _resolve_card(parsed, last_card, hint)
    try:
        if cid:
            bd = B.Board(state)
            # ① 卡说明层明示"代价自残" → 别答应（如究极·背水之阵付 LP 到剩 100）
            if CN.no_chain_of(cid, skill_key):
                _trace('SelectYesNo', parsed, state, hint, skill_key, cid, 0)
                return 0
            # ② 会把自己的场白白炸掉（ tactic 层成熟判定，与 EffectYn 同源）
            if T.activate_is_bad(cid, bd):
                _trace('SelectYesNo', parsed, state, hint, skill_key, cid, 0)
                return 0
            # ③ 可选目标只能选到自己身上（对手没有可作为表侧目标的对象）
            if CN.target_block_reason(cid, bd, skill_key):
                _trace('SelectYesNo', parsed, state, hint, skill_key, cid, 0)
                return 0
    except Exception:
        # 🔴 任何异常都必须回到旧行为：宁可盲答也不能把牌回成非法值导致 RETRY 断线
        return legacy

    _trace('SelectYesNo', parsed, state, hint, skill_key, cid, legacy)
    return legacy


# ---------------------------------------------------------------- SelectOption
def choose_option(parsed, state, hint=0, skill_key=None, last_card=None):
    """选哪个 —— 返回选项下标（int）。

    🔴 绝大部分情况维持旧行为（选第一个）。原因见文件头：
    选项的 desc 是字符串 id，**没有实证**能映射成"哪个效果的文本"。
    在没有真盘数据支撑前做解码，等于把"永远选第一个"换成"永远乱选"
    —— 后者更糟，因为它看起来像在思考。

    这里只做两件确定有益的事：
      ① 下标合法性兜底（越界会 RETRY 断线，必须挡住）
      ② 卡说明层明示了"效果优先级"时，按声明偏好去挑对应的选项
    """
    legacy = 0
    if not ENABLED:
        return legacy

    opts = (parsed or {}).get('options') or []
    if not opts:
        return legacy
    # ① 越界保护：无论如何不许回超过 len(opts)-1 的下标
    if legacy >= len(opts):
        return 0

    cid = _resolve_card(parsed, last_card, hint)
    resp = legacy
    try:
        if cid:
            bd = B.Board(state)
            note = CN.get(cid, skill_key) or {}
            effects = note.get('effects') or {}
            if effects:
                # card_notes 里 effects 的 key 是效果序号，priority 越高越该选。
                # ⚠️ 这只能作为"偏好"，不能等同于选项下标 —— 所以仅当
                #    notes 显式给了 `option_order`（下标优先级）时才改答。
                order = note.get('option_order')
                if isinstance(order, list) and order:
                    for cand in order:
                        if isinstance(cand, int) and 0 <= cand < len(opts):
                            resp = cand
                            break
    except Exception:
        resp = legacy

    if resp >= len(opts):
        resp = legacy
    _trace('SelectOption', parsed, state, hint, skill_key, cid, resp)
    return resp
