# -*- coding: utf-8 -*-
"""新决策层（规划器）：用「局面评估 + 行动评分」替代旧的「写死顺序贪心清单」。

为什么要有这一层（背景，2026-10-25）：
  旧 choose_idle 是固定 6 步贪心 —— 通招→盖怪→发魔陷→盖后场→特召→战阶/结束，
  优先级表又是「手写重点怪清单、不是全卡组白名单」，表外的怪靠 allow_unknown
  按打点随机召一只「免得空过」。结果是：没有规划、没有「为什么」，哪里亮了点哪里。

  本模块把决策改成：**枚举本回合所有候选动作 → 给每个动作打「做了之后盘面好不好」
  的分 → 选分最高的**。不再是「清单里第一个合法的」。安全闸门（自残拦截、连锁去重、
  解放排序、位置选择）全部复用旧层，绝不重写。

设计原则：
  · 完全并行于 tactics，不改旧代码；用环境变量 YGO_PLANNER=1 才启用。
  · plan_idle 找不到「正收益」动作时，**直接掉回旧 choose_idle**（平滑、可回退）。
  · 评分是 1-ply 启发式（不模拟引擎），但已经能区分「展开威胁 / 完成同调」与
    「随机通招一个杂鱼」，从根上消灭 allow_unknown 的乱点。

用法：
  YGO_PLANNER=1 python external_policy_server.py --skill six_samurai
"""
import os

from combo_skills import tactics as T
from combo_skills import board as B
from combo_skills import protocol as P
from combo_skills import card_notes as CN
from combo_skills import card_value as CV
from combo_skills import card_roles as CR
from combo_skills import audit
from combo_skills import tuning as _TU

ENABLED = _TU.flag('YGO_PLANNER')

# P1-3｜机会成本：这张卡留在手里也有价值（当素材 / 当干扰 / 等更好的时点）。
# 关掉退回"只加不减"（= 永远偏向多做动作）。
_OPP_COST = _TU.flag('YGO_OPP_COST')

# =====================================================================
# 目标层：哪些卡值得优先建立
#
# 🔴 这里曾经是一张**写死卡号**的表（只有六武众 / meta_beat 那 7 张）。
#    后果是：任何别的卡组跑规划器，`_goal_bonus` 恒为 0，打分退化成
#    "特召 > 通招 > 按攻击力"—— 也就是"哪里亮了点哪里"换了个地方长回来。
#    而"学会所有卡组"的路线要求战术包由 `.ydk + 全卡池知识` 自动生成，
#    不可能给每副牌手写 7 个卡号。
#
# 现在：**角色定档（可迁移）+ 写死表覆盖（专用组合件）**。
#   · `_ROLE_GOAL_BONUS`：按 card_roles.runtime_role 给通用先验，
#     14440 张全卡池都能查，新卡组零配置就有目标感。
#   · `_ESTABLISH_BONUS`：只留"这套牌特有的组合件"，语义是 combo 补丁，
#     优先于角色先验。它是**覆盖**而不是叠加 —— 安全地带在 meta_beat 里
#     值 120，不代表它在任何牌里都值 120。
# =====================================================================
_ROLE_GOAL_BONUS = {
    'boss':        140,   # 终端：做出来就是这一局的收口
    'engine':      110,   # 检索/抽滤：让这套牌转起来
    'extender':     70,   # 自己能从手上特召：展开件
    'protection':   45,   # 保护：保住已有的场面
    'interaction':  40,   # 康/手坑：留着打对手，不必抢着摆
    'removal':      30,   # 解场：看局面，不该无脑先发
    'resource':     30,   # 墓地回收
    'beater':       15,   # 站场输出：没有角色时才靠它
    'utility':       0,
}

_ESTABLISH_BONUS = {
    # 六武众：门(攒指示物) / 团结(攒指示物+抽卡) / 紫炎(终端) / 阴鬼(展开件)
    27970830: 140,   # 六武之门
    72345736: 120,   # 六武众的团结
    29981921: 200,   # 真六武众-紫炎（终端，最高优先）
    2511717:  90,    # 真六武众-阴鬼
    54031490: 100,   # 紫炎的狼烟（检索展开件）
    # meta_beat：安全地带 + 猎鹰 锁（组合件，角色先验估不出来）
    38296564: 120,   # 安全地带
    82199284: 160,   # 霞之谷的猎鹰（终端）
}

# `order: pre` 的抢占上限（每回合）。理由同 combos._pre_activate：
# 这一步不推进任何步骤指针，服务器一直拒绝就会在同一处反复抢占。
_PRE_TURN = [None]
_PRE_N = [0]


def evaluate(board):
    """盘面静态评估：数值越大对「我方」越有利。

    仅用于「这步该不该进攻 / 该不该结束」这类粗判，不作行动搜索的细粒度依据。
    """
    if board is None:
        return 0.0
    s = 0.0
    # 🔴 `my_monsters()` / `opp_monsters()` 返回的是**卡号列表**（int），
    #    不是 dict。这里原来写 `c['id']`，一旦被调用就 TypeError ——
    #    而它此前全项目零调用点，所以一直没暴露。别改回下标取值。
    my_mons = board.my_monsters()
    opp_mons = board.opp_monsters()
    s += sum(max(0, B.atk(c) or 0) for c in my_mons) * 0.5
    s += len(my_mons) * 50
    s -= len(opp_mons) * 50
    s -= sum(max(0, B.atk(c) or 0) for c in opp_mons) * 0.3  # 对手威胁
    s += len(board.my_szone()) * 20
    s -= len(board.opp_szone()) * 20
    s -= board.opp_hidden() * 30          # 对手盖着的未知卡 = 潜在威胁
    lp = board.my_lp() or 8000
    olp = board.opp_lp() or 8000
    s += (lp - olp) * 0.01
    return s


def _goal_bonus(cid, skill_key):
    """目标层：这套牌想建立什么 → 加权分。

    取分顺序（越靠前越可信）：
      1. `_ESTABLISH_BONUS`：这套牌特有的组合件（人工确认过，语义最准）
      2. 额外卡组 → boss：`CR.is_extra` 读的是**类型位**，不是猜出来的角色。
         这条很重要 —— `runtime_role` 把紫炎标成 removal、三叉龙标成 resource，
         而"额外卡组的怪就是终端"这件事对所有卡组都成立。
      3. `runtime_role` 的通用先验：14440 张都能查，新卡组零配置也有目标感。
      4. 都没有 → 0（纯按动作目录打分）

    ⚠️ 已知噪声（不是本函数的锅，别在这里硬修）：`card_roles` 的上游抽取
       对我们的牌有明显错标 —— 六武众的团结（抽卡发动机）被标 removal、
       神之宣告被标 removal、王虎/雷王被标 extender。所以第 3 步只能给
       "方向大致对"的先验，不能当真理。真正的解法是 §P2-5 那件事：
       把"效果类别"收敛成一张表（按效果而不是按卡），这里只消费它。
       在那之前，`_ESTABLISH_BONUS` 覆盖表就是已知卡组的兜底。
    """
    try:
        cid = int(cid)
    except (TypeError, ValueError):
        return 0
    hit = _ESTABLISH_BONUS.get(cid)
    if hit is not None:
        return hit
    try:
        if CR.is_extra(cid):
            return _ROLE_GOAL_BONUS['boss']
    except Exception:
        pass
    try:
        role = CR.runtime_role(cid)
    except Exception:
        role = None
    return _ROLE_GOAL_BONUS.get(role, 0)


def _pri_of(pri, kind, cid):
    """从战术包的优先级表里取这张卡的分数，取不到返回 None。

    🔴 `None` 和 `0` 必须分开：表里没记录 = 表没覆盖（该按通用先验打分）；
       表里写 0 = **这套牌明确不想主动用**（手坑留在手里当干扰）。
       把两者混成一个数，就是"哪里亮了点哪里"的另一种写法。
    """
    if not pri:
        return None
    table = pri.get(kind)
    if not table:
        return None
    try:
        v = table.get(int(cid))
    except (TypeError, AttributeError):
        return None
    return None if v is None else float(v)


def _action_value(kind, c, b, skill_key, pri=None, pref=()):
    """单个候选动作的启发式价值（做之前 vs 做之后的盘面增量估计）。

    返回 None 表示该候选不安全 / 不应考虑（如自残、被闸门拦）。

    `pri` 是战术包的优先级表字典 `{'Summon': {...}, 'SetMonster': {...}}`。
    🔴 必须传进来：方案 A 让规划器接手具名战术包的主阶段，如果不把卡组
       自己的优先级喂进打分，`six_samurai` / `meta_beat` 的先后顺序
       （阴鬼 > 影武者、雷王 > 王虎）就整条失效 —— 那等于用规划器换掉了
       战术包的全部知识，只剩一个通用先验。
    """
    try:
        cid = int(c['id'])
    except (KeyError, TypeError, ValueError):
        return None

    if kind == 'Summon':
        # 手坑不许通招（站场上零场值，还把手里唯一的干扰废掉）。
        # 🔴 `choose_idle` 一直有这道拦（实测 D24 通招遮蒙者 36/51 局），
        #    规划器以前没有 —— 一开规划器就把它退回去了。
        if T.is_fodder_handtrap(cid):
            audit.record('blk_summon_suicide', turn=b.turn, cid=cid,
                         name=B.name(cid), atk=B.atk(cid),
                         threat=b.opp_threat(), by='planner_handtrap')
            return None
        # 自残 / 自杀守卫：打不过、没召唤成功效果、又不能盖 → 不要
        suicide = T.summon_is_suicide(cid, b)
        worth = (T.has_flag(cid, T.F_SUMMON_FX) or B.is_tuner(cid))
        can_set = int(c.get('loc') or 0) == 0x02 and c.get('set_index') is not None
        if suicide and not worth and not can_set:
            # 与 choose_idle 同口径打点：不然"规划器开/关"两组没法比行为
            # （之前 planner 路径这里静默返回 None，审计里 blk_summon_suicide
            #  恒为 0，看着像"规划器从没拦过"，实际是没记账）。
            audit.record('blk_summon_suicide', turn=b.turn, cid=cid,
                         name=B.name(cid), atk=B.atk(cid),
                         threat=b.opp_threat(), by='planner')
            return None
        # 防御性盖放优先于自杀通招
        set_ids = getattr(b, '_set_ids', None)
        # 简化：直接给通招一个「展开价值」
        # 🔴 打点只能是微调项（上限 +100），不能当主项。
        #    以前是 `atk*0.5` —— 1900 攻的雷王光打点就 +950 分，
        #    战术包优先级表（0~100）连零头都算不上，于是
        #    「阴鬼(200攻，展开核心) vs 影武者(400攻，调整)」会选影武者，
        #    六武众的整套展开就断在第一步。
        #    与 card_value 的档位原则同一条：档位差 0.5 起步 ⇒ 数值翻不了档。
        val = 100 + min(max(0, B.atk(cid) or 0), 2500) * 0.04
        if worth:
            val += 120           # 有召唤成功效果 = 核心动点
        if B.is_tuner(cid):
            val += 40
        val += _goal_bonus(cid, skill_key)
        # 战术包的先后顺序（0~100 量级）作为附加项，不替换上面的先验：
        # 表里写 0 ⇒ 这套牌不想召它，直接判死（手坑之外的第二道）。
        p = _pri_of(pri, 'Summon', cid)
        if p is not None:
            if p <= 0:
                return None
            val += p
        # 🔴 机会成本（P1-3）：只加不减的公式永远偏向"多做动作"。
        #    打出一张 boss 却没有任何召唤成功效果，等于把一张 6 分的卡
        #    降级成 2 分的打手 —— 这笔账以前完全没算。
        #    系数按"这张卡本来的用途是不是打出去"分两档：
        #      有召唤成功效果/调整 ⇒ 打出去就是它的用法，代价小（×8）
        #      纯站场怪           ⇒ 打出去是浪费，代价大（×20）
        #    `value` 是 1.5~8 分的档位分（见 card_value），乘 20 后与
        #    通招的基线（100+）同量级，能真的影响选择。
        if _OPP_COST:
            try:
                cv = float(CV.value(cid) or 0.0)
            except Exception:
                cv = 0.0
            val -= cv * (8 if (worth or B.is_tuner(cid)) else 20)
            if val < 10:
                # 绝不扣成负分：空场该通招却不能通招，就是 miss_idle_empty
                # （"空场有压力却不出怪"）这条错的来源。
                val = 10
        return val

    if kind == 'SetMonster':
        if T.is_fodder_handtrap(cid):
            return None
        # 只在「对手有压力且我方空场」时是好棋（挡刀）
        if b.has_opp_pressure() and not b.my_monsters():
            base_v = 80
        else:
            base_v = 25
        p = _pri_of(pri, 'SetMonster', cid)
        if p is not None:
            base_v += p
        return base_v

    if kind == 'Activate':
        # 与 `choose_idle` 的 `_pick_activate` 保持同一套闸门，别在这里开天窗：
        #   · `order: never` 的卡（究极·背水之阵）不许主动发
        #   · `loc` 必须传进去 —— 不传就等于跳过"技能抽取会吞掉场上效果"
        #     那条预测（救援兔除外自己 vs 金星留在场上，判据全在 loc 上）
        #   · 卡说明的 `when` 必须判 —— 只判 target_block_reason 会漏掉
        #     "此时不该发"（诸刃的活人剑术那种）
        note = CN.get(cid, skill_key)
        if (note.get('order') or 'post').lower() == 'never':
            return None
        if T.activate_block_reason(cid, b, loc=c.get('loc')):
            return None
        if CN.target_block_reason(cid, b, skill_key):
            return None
        if not CN.cond_ok(note.get('when'), b, None, skill_key):
            return None
        if not B.should_activate(cid, b):
            return None
        val = 45            # 发动魔陷的基线价值（比随机通招略低，避免乱炸）
        val += _goal_bonus(cid, skill_key)
        p = _pri_of(pri, 'Activate', cid)
        if p is not None:
            val += p        # 战术包排的先后（门 90 / 团结 88 / 六武院 86）
        return val

    if kind == 'SetSpell':
        if len(b.my_szone()) >= 5:
            return None
        return 30           # 盖后场：留坑，但不如站怪

    if kind == 'SpSummon':
        # 特殊召唤通常是展开/终端的收口（同调/超量），价值最高
        val = 180 + min(max(0, B.atk(cid) or 0), 2500) * 0.04
        val += _goal_bonus(cid, skill_key)
        # 🔴 剧本点名的终端必须在这里也吃分。`choose_idle` 是"命中就硬返回"，
        #    而规划器只比分数 —— 不补这一项，方案 A 一开就把
        #    `install_terminal_prefer`（六武众：优先出紫炎）整条废掉，
        #    同调候选又退化成"引擎给的第一个"。
        if pref and cid in pref:
            val += 80
        return val

    return None


def _pre_activate(parsed, b, skill_key):
    """把 `order: pre` 的魔陷在打分之前发掉。返回应答字节，None = 没有可发的。

    与 `combos.ScriptedSkill._pre_activate` 同一口径，区别是这里不需要基础
    skill 的 `ACTIVATE_PRI`：pre 阶段本来就按卡说明层的 priority 排序
    （门 90 > 团结 88 > 六武院 86），卡组表里没有这个阶段的序。

    🔴 每回合最多抢占 6 次：这一步不推进任何指针，服务器一直拒绝
       （卡片被无效 / 状态没刷新）就会在同一处反复抢占。
    """
    g = parsed.get('groups') or {}
    if not g.get('Activate'):
        return None
    tn = getattr(b, 'turn', None)
    if _PRE_TURN[0] != tn:
        _PRE_TURN[0] = tn
        _PRE_N[0] = 0
    if _PRE_N[0] >= 6:
        return None
    r = T._pick_activate(g, b, parsed, None, skill_key, 'pre')
    if r is not None:
        _PRE_N[0] += 1
    return r


def plan_idle(parsed, state, skill_key=None, fallback_fn=None, pri=None):
    """规划式主阶段决策。返回应答字节；找不到正收益动作时掉回 fallback_fn。

    fallback_fn 一般传旧的 T.choose_idle(...) 或 generic.decide(...)，
    保证「规划器没主意」时行为等价于旧逻辑（空场仍会通招、不会空过）。

    pri: 战术包的优先级表 `{'Summon': {cid:分}, 'SetMonster': {...},
         'Activate': {...}}`。传了就让卡组自己的先后参与打分（见 _action_value）。
    """
    if not ENABLED:
        return fallback_fn() if fallback_fn else None

    g = parsed.get('groups')
    if not g:
        return fallback_fn() if fallback_fn else None
    b = B.Board(state)

    # ---- 0) 通招前先摆 `order: pre` 的魔陷 ----
    # 🔴 这一支以前没有，规划器"只比分数"，于是六武之门/团结会排在通招**之后**。
    #    门的②是「六武众每次召唤给 2 个指示物」—— 晚摆一步，这次召唤白给。
    #    这是真局 #2 实锤过的回归，combos.ScriptedSkill._pre_activate 已经修过一次，
    #    规划器这条平行路径必须同步，否则一开 YGO_PLANNER 就退回去。
    pre = _pre_activate(parsed, b, skill_key)
    if pre is not None:
        return pre

    # ---- 0.5) 把能打的怪翻回攻击表示 ----
    # 🔴 这一步以前在规划器里**完全缺失**：候选只有
    #    SpSummon/Summon/SetMonster/Activate/SetSpell，一旦规划器给出正收益动作
    #    就不会回落 choose_idle，于是上回合盖下的怪（或被月之书盖掉的）
    #    永远翻不回来 —— 正好是用户点名要消灭的
    #    「高攻怪摆守备再也翻不回来」。
    #    表示形式变更不消耗任何资源，只是每回合一次的免费动作，所以放在打分之前。
    if _TU.flag('YGO_REPOS'):
        try:
            rep = T.pick_repos(g, state, b)
        except Exception:
            rep = None
        if rep is not None:
            idx, cid = rep
            audit.record('idle_repos', turn=b.turn, cid=int(cid),
                         name=B.name(cid), atk=B.atk(cid),
                         threat=b.opp_threat(), by='planner')
            return P.enc_idle(idx, P.IDLE['Repos'])

    # 剧本点名的终端（combos/skill_gen 写在 parsed 上）
    _pref = set()
    for x in (parsed.get('_spsummon_prefer') or ()):
        try:
            _pref.add(int(x))
        except (TypeError, ValueError):
            pass

    best = None  # (value, index, idle_kind, cid)
    for kind in ('SpSummon', 'Summon', 'SetMonster', 'Activate', 'SetSpell'):
        for c in g.get(kind, []) or []:
            v = _action_value(kind, c, b, skill_key, pri, _pref)
            if v is None:
                continue
            # 通招候选若更应盖放守备（防御），按 SetMonster 估值
            if kind == 'Summon':
                set_ids = {x['id'] for x in g.get('SetMonster', [])}
                if int(c['id']) in set_ids and T.should_set_monster(int(c['id']), b, True):
                    v = max(v, _action_value('SetMonster', c, b, skill_key, pri, _pref) or 0)
                    idx = None
                    for x in g.get('SetMonster', []):
                        if int(x['id']) == int(c['id']):
                            idx = x['index']
                            break
                    if idx is not None:
                        best = _keep_max(best, (v, idx, 'SetMonster', c['id']))
                    continue
            idx = c.get('index')
            best = _keep_max(best, (v, idx, kind, c['id']))

    if best is None or best[0] <= 0:
        # 规划器没找到值得做的动作 —— 交给旧逻辑（它会处理空场通招 / 战阶 / 结束）
        return fallback_fn() if fallback_fn else None

    score, idx, kind, cid = best
    # 打点：规划器到底在做什么。没有这条，"开/关规划器"就只能看胜率，
    # 而胜率在 6~40 局区间是纯噪声（见 audit 模块头）。
    audit.record('plan_pick', turn=b.turn, cid=int(cid),
                 name=B.name(cid), action=kind, score=round(score, 1))
    return P.enc_idle(idx, P.IDLE[kind])


def _keep_max(cur, cand):
    if cur is None or cand[0] > cur[0]:
        return cand
    return cur
