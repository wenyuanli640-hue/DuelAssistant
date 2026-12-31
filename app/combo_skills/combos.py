# -*- coding: utf-8 -*-
"""combo 剧本：把「外部资料 / 教学 / 自己的理解」变成可执行步骤。

现有 skill 只会在优先级表里挑一张卡，写不出"A 之后必须接 B"这种顺序知识。
这个模块补上这一层：**剧本是本 JSON，执行器是这里**，不改代码就能灌新 combo。

剧本文件放 `combo_skills/combos/<skill名>.json`，skill 名对应即自动生效：

```json
[
  {
    "name": "六武众 阴鬼起手 → 紫炎",
    "source": "六武众标准展开",
    "when": {"turn": "me", "hand_any": [2511717], "my_max_monsters": 0},
    "steps": [
      {"act": "Summon",   "card": 2511717, "note": "通招阴鬼，召唤成功特招影武者"},
      {"act": "Activate", "card": 27970830, "note": "先开门吃指示物"},
      {"act": "Summon",   "card": 1498130, "note": "影武者落地（2 星调整）"},
      {"act": "Synchro",  "note": "阴鬼 4 + 影武者 2 = 6 星紫炎"}
    ]
  }
]
```

`act` 可取值（对应 SelectIdleCmd 的分组）：
  `Summon` / `SetMonster` / `SetSpell` / `Activate` / `SpSummon`
  `Synchro`（= SpSummon，语义标注用）/ `ToBattle` / `ToEnd`

**安全边界**（宁可少做，也不许做错）：
  · `when` 不满足 → 整个剧本不启用
  · 某一步在当前候选里找不到 → 直接跳过这一步，继续找下一步
  · 剧本给出的动作仍要过 tactics 的自残闸门（`activate_is_bad`）
  · 一步都没命中 → 立刻交回给基础 skill，不影响原有行为
"""
import json
import os
import re

from combo_skills import protocol as P
from combo_skills import board as B
from combo_skills import tactics as T
from combo_skills import card_notes as CN


def _combo_overrides_note():
    """剧本写明的这一步，是否压过卡说明里的 `when`。默认开。

    🎯 2026-11-01 用户定的语义：combo 剧本 > 单卡用法的发动条件，
       但**只管剧本点名的那张卡那一步** —— 其他卡、这张卡的其他效果
       照旧按单卡用法判（自带康的 boss 该康还得康）。
       `YGO_COMBO_OVERRIDE_NOTE=0` 一次性退回旧行为（A/B 实验用）。
    """
    v = os.environ.get('YGO_COMBO_OVERRIDE_NOTE', '1')
    return str(v).strip().lower() not in ('0', 'false', 'off', 'no')


def _note_ok(cid, parsed, state, by_script=False):
    """剧本这一步要发动的卡，卡说明层允许吗？

    只认 `when` 这一条（`order` 是主阶段排序概念，剧本自己已经排好顺序了）。
    没有写说明的卡一律放行 —— 缺省不等于禁止。

    🎯 `by_script=True` = 这是剧本**显式写明的一步**，时机以剧本为准，
       `when` 不再否决它。注意调用方**已经先过了** `activate_block_reason`
       （合法性 + 自残闸门），所以放宽的只是“时机条件”。
    """
    if by_script and _combo_overrides_note():
        return True
    try:
        sk = (parsed or {}).get('_skill_key')
        note = CN.get(int(cid), sk)
        if not note:
            return True
        return CN.cond_ok(note.get('when'), B.Board(state), parsed, sk)
    except Exception:
        return True

COMBO_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'combos')

# 版本化 skill 名（evolved_D01_20261021_182415）→ 基础名（evolved_D01）
_VER_SUFFIX = re.compile(r'^(.*)_\d{8}_\d{6}$')

_ACT_GROUP = {
    'Summon': ('Summon', P.IDLE['Summon']),
    'SpSummon': ('SpSummon', P.IDLE['SpSummon']),
    'Synchro': ('SpSummon', P.IDLE['SpSummon']),
    'Xyz': ('SpSummon', P.IDLE['SpSummon']),
    'Repos': ('Repos', P.IDLE['Repos']),
    'SetMonster': ('SetMonster', P.IDLE['SetMonster']),
    'SetSpell': ('SetSpell', P.IDLE['SetSpell']),
    'Activate': ('Activate', P.IDLE['Activate']),
}

# 同调 / 超量在引擎里都挂在 SpSummon 组下，只能靠卡的类型位区分。
# 类型位来源：cards.cdb 的 datas.type（0x2000 同步 / 0x800000 XYZ）。
TYPE_SYNCHRO = 0x2000
TYPE_XYZ = 0x800000
_EXTRA_ACT_TYPE = {'Synchro': TYPE_SYNCHRO, 'Xyz': TYPE_XYZ}


def _has_type(cid, mask):
    """这张卡（卡号）是否带 mask 类型位。查不到卡就当"不是"，宁可不出。"""
    try:
        info = B.card_info(int(cid)) or {}
        return bool(int(info.get('type') or 0) & mask)
    except (TypeError, ValueError):
        return False


class ComboScript:
    def __init__(self, data):
        self.d = data
        self.name = data.get('name') or '?'
        self.source = data.get('source') or ''
        self.when = data.get('when') or {}
        self.steps = data.get('steps') or []
        self.i = 0          # 当前执行到第几步
        self.turn_seen = None
        self.started_turn = None   # 最近一次真的动手是在第几回合
        self.done = False
        self.hits = 0

    def tick(self, state):
        """新回合 → 指针归零。

        剧本是"**这个回合**怎么打"的计划，不是一次性任务。以前 done 整局粘住，
        起手第一步做不了就把整本作废（实测 18 盘主展开一次没走通）。
        """
        tn = (state or {}).get('turn')
        if tn != self.turn_seen:
            self.i = 0
            self.done = False
            self.turn_seen = tn

    def active(self, state):
        """这本剧本现在该不该跑。

        🔴 关键：**已经开跑的一轮不再复查 `when`**。
           `when` 写的是"起手条件"（手上有狼烟+阴鬼、手上没有影武者…），
           而执行过程中手卡/场面必然会变 —— 狼烟一进墓地、阴鬼一落地，
           条件立刻不成立。如果每次调用都复查，剧本会在第 1 步之后被掐断：
           实测「狼烟起手」发完狼烟、通招阴鬼后就再也没有第 3 步（同调紫炎）。
        """
        self.tick(state)
        if self.done:
            return False
        if self.i == 0:
            return self.applies(state)
        return True

    def in_play(self, state):
        """这本剧本**这一回合**正在生效（给战斗阶段和选卡用）。

        🔴 不能直接用 active()：主阶段的步骤走完（i 到末尾）后 done=True，
           active() 立刻变 False —— 但「安全地带 + 猎鹰」的战斗指令必须
           在**同一回合的战斗阶段**继续生效，否则那个 combo 永远打不出来。
        """
        if self.active(state):
            return True
        tn = (state or {}).get('turn')
        return self.started_turn is not None and tn == self.started_turn

    def ran_this_turn(self, state):
        """这一回合**真的按剧本动过手**（主阶段有步骤执行成功）。

        战斗指令用这个而不是 in_play：猎鹰攻击宣言的代价是"把场上 1 张卡
        弹回手牌"。如果这一回合安全地带根本没摆上去（步骤没跑成），
        派它去攻击弹的就是张随机卡 —— 纯亏。宁可这一手不按剧本打，
        也不能拿张废卡去换一次攻击。
        """
        tn = (state or {}).get('turn')
        return self.started_turn is not None and tn == self.started_turn

    @property
    def prefer(self):
        """选卡偏好：这张剧本要用到的关键卡（例如阴鬼效果必须特招影武者）。

        为什么需要：剧本只管"主阶段做哪个动作"，而「阴鬼召唤成功时从手卡
        特招哪只」是另一类决策（SelectCard），规则基础挑候选时只看归属，
        候选全是我方时等于**取手卡第一张** —— 手卡顺序一换，紫炎就出不来了。
        """
        return tuple(int(x) for x in (self.d.get('prefer') or []))

    @property
    def goal(self):
        """这套牌的目的：{'terminal': 终端卡号, 'parts': 候选件, 'need': 要几件,
        'then': 凑齐后做什么}。

        🔴 为什么要有它（2026-10-30 用户报"六武众学不会出紫炎"）：
        剧本语言原先只能描述「这一回合按什么顺序做」，描述不了
        「这套牌只有一个目的，那个目的要凑齐哪几个件」。

        实测症状：600 局日志里，卡组检索（提示码 506）共 636 次，
        选到**阴鬼 304 次**、选到**影武者只有 41 次** —— 因为按"卡牌价值"
        排序时阴鬼(engine, 5.10) 永远压过影武者(protection, 4.20)。
        而紫炎的卡面要求「战士族调整 ＋ 调整以外的「六武众」怪兽」，
        **影武者才是那个唯一的调整件**，阴鬼抽一百张也出不了紫炎。

        有了 `parts` + `need`，运行时就能算出「还差哪件」，让检索去拿缺的那张。
        """
        g = self.d.get('goal') or {}
        if not g:
            return None
        parts = tuple(int(x) for x in (g.get('parts') or []))
        if not parts:
            return None
        return {
            'terminal': int(g.get('terminal') or 0),
            'parts': parts,
            'need': int(g.get('need') or 2),
            'then': g.get('then') or None,
        }

    def missing_parts(self, state):
        """还差哪几件（不在手上的候选件）。

        🔴 "在手上"是唯一判据 —— 件凑齐了就得能用，留在手上也是"有"。
        场上已有的件也算有（已经站场了，同调时直接用）。
        """
        g = self.goal
        if not g:
            return ()
        b = B.Board(state)
        have = set(int(x) for x in (b.me.get('hand') or []))
        try:
            have |= set(int(x) for x in b.my_faceup('mzone'))
        except Exception:
            pass
        return tuple(p for p in g['parts'] if p not in have)

    def goal_ready(self, state):
        """部件是否已经凑够（可以出终端了）。

        判据 = 手上/场上的候选件数量 ≥ need。**不是**"missing 为空"——
        候选件有 3 个而 need=2 时，缺 1 件仍然能凑齐（剩下的两件够用）。
        """
        g = self.goal
        if not g:
            return False
        b = B.Board(state)
        have = set(int(x) for x in (b.me.get('hand') or []))
        try:
            have |= set(int(x) for x in b.my_faceup('mzone'))
        except Exception:
            pass
        got = sum(1 for p in g['parts'] if p in have)
        return got >= g['need']

    def bind_goal(self, goal):
        """把卡组级的目标绑到这本剧本上（自己没有 [目标] 时）。

        🔴 为什么要"卡组级"而不是"每本剧本各写一份"：
        用户原话是「**它只有一个目的**啊，就是要出真六武众紫炎」。
        目标是**这套牌**的属性，不是某一本剧本的属性 —— 任何一本剧本
        （哪怕是「诸刃续盘」这种跟紫炎无关的）触发选卡时，都该知道
        "这套牌在凑紫炎，现在缺影武者"。
        """
        if self.d.get('goal') or not goal:
            return
        self.d['goal'] = dict(goal)

    @property
    def allow_self_harm(self):
        """这本剧本**明确允许**自残（康自己的召唤/效果、把自己场上的怪降攻）。

        🎯 2026-10-29 用户要求：默认禁止一切自残，只有剧本里写了
        「允许自残：是」（规范格式）→ `script['allow_self_harm'] = true`
        才放行。为什么必须是显式的：AI 看不出"这次康的是对手还是自己"——
        SelectChain 包里根本没有被响应的那一环，唯一能确认"目标是我方的"
        信号是 MSG_SUMMONING 的 ctrl。所以默认一律不往自己身上打；
        真需要（例如用「月之书」盖自己的反转怪再翻回来）就在这里写清楚。
        """
        return bool(self.d.get('allow_self_harm'))

    @property
    def cost_bounce(self):
        """这本剧本的卡**以"回手自己/同盟卡"为代价或触发**（如霞之谷的猎鹰：
        攻击代价是把场上一张卡弹回手；或某些卡的效果 cost 是把自己弹回手）。

        🎯 这是"收益性回手"，不是自残——但闸门默认把"回手自己/同盟"当自残拦。
        所以这里显式放行。**范围严格收窄**：只允许"回手 cost"这一种情形，
        「炸自己场 / 降自己攻」两条铁律照旧由 tactics 拦着（cost_bounce 不碰它们）。
        比对 `allow_self_harm`：那个是掀开整道自残闸门（连炸己场都放行），
        危险；这个只开"回手 cost"一条缝。
        """
        return bool(self.d.get('cost_bounce'))

    @property
    def picks(self):
        """按**引擎提示码**选卡：[{'hint': 505, 'ids': [...], 'who': 'opp'/'me', 'monster': bool}]。

        🔴 为什么 prefer 不够：「霞之谷的猎鹰」攻击宣言的代价是"把自己场上
           1 张卡回到手牌"，候选全在**我方场上**，而 prefer 明确排除场上候选
           （怕选目标时自残）。可这个 combo 的成败恰恰取决于弹的是不是安全地带
           —— 弹错了就是把别的卡白送回去。提示码能把这类决策和"选破坏对象"
           彻底分开（505 = 请选择要返回手牌的卡）。
        """
        return list(self.d.get('picks') or [])

    @property
    def battle(self):
        """战斗阶段的指定动作：{'attack': 卡 id}。

        剧本本来只管主阶段（SelectIdleCmd）。但「安全地带 + 猎鹰」的触发点
        在**攻击宣言**（安全地带弹回手 → 被指定的怪兽破坏），不指定攻击者
        这件事就永远不会发生 —— 规则基础只会挑打得过的怪，不会为了触发
        离场效果去打一只"打不死"的怪。
        """
        return self.d.get('battle') or {}

    # ---- 启用条件 ----
    def applies(self, state):
        b = B.Board(state)
        w = self.when
        return self._applies(state, b, w, check_hand=True)

    def field_applies(self, state):
        """只看**场上**条件的 applies（忽略手牌条件）。

        给按提示码选卡（`[选卡]`）用：剧本写"手牌含安全地带"是描述**起手**，
        可等安全地带真的摆上场、手牌里早就没有了 —— 这时 505（弹回手牌）
        恰恰是该按剧本选的一手，用手牌条件当闸门就会把它挡在门外。
        """
        b = B.Board(state)
        return self._applies(state, b, self.when, check_hand=False)

    def _applies(self, state, b, w, check_hand=True):
        turn = w.get('turn')
        if turn == 'me' and state:
            if state.get('turnPlayer') is not None and b.turn_player != 0:
                # to_state 已经把 p0 归一成"我方"，turnPlayer 同理；0 = 我方
                return False
        hand = set(int(x) for x in (b.me.get('hand') or []))
        if check_hand:
            if 'hand_any' in w:
                if not hand & set(int(x) for x in w['hand_any']):
                    return False
            # hand_all：这些卡必须**同时**在手上（hand_any 是"有其一即可"，
            # 表达不了"阴鬼 + 影武者都在手上"这种展开前提）
            if 'hand_all' in w:
                if not set(int(x) for x in w['hand_all']) <= hand:
                    return False
            # hand_none：这些卡不能在手上（用来让两本剧本互斥，不依赖排序）
            if 'hand_none' in w:
                if hand & set(int(x) for x in w['hand_none']):
                    return False
            # 🔴 hand_any_n：**N 选 M**（"这几张里凑齐 N 张"）。
            #    为什么必须有：现有条件只有「全有」和「有其一」，表达不了
            #    「三选二」。而"凑部件"型 combo 的核心恰恰是 N 选 M ——
            #    六武众出紫炎要「影武者(调整) + (阴鬼 或 隐退者)」。
            #    写 hand_all 要求三张全在手（永不成立），写 hand_any 只要一张
            #    （太松）⇒ 这类 combo 以前**根本写不出来**，AI 只能靠
            #    14 本手写剧本硬凑，覆盖不到中间态。
            if 'hand_any_n' in w:
                ids, n = w['hand_any_n']
                if len(hand & set(int(x) for x in ids)) < int(n):
                    return False
        # 「我方场上有 = 霞之谷的猎鹰」：安全地带这种"要某张卡站在场上才成立"
        # 的 combo，没有这个条件就只能靠"我方怪兽 >= 1"蒙，会把没猎鹰的场算进来
        if 'my_field_all' in w:
            mine = set(b.my_mzone()) | set(b.my_szone())
            if not set(int(x) for x in w['my_field_all']) <= mine:
                return False
        if 'opp_field_all' in w:
            theirs = set(b.opp_mzone()) | set(b.opp_szone())
            if not set(int(x) for x in w['opp_field_all']) <= theirs:
                return False
        if 'my_max_monsters' in w:
            if len(b.my_monsters()) > w['my_max_monsters']:
                return False
        if 'my_min_monsters' in w:
            if len(b.my_monsters()) < w['my_min_monsters']:
                return False
        if 'opp_min_monsters' in w:
            if len(b.opp_monsters()) < w['opp_min_monsters']:
                return False
        if 'opp_max_monsters' in w:
            if len(b.opp_monsters()) > w['opp_max_monsters']:
                return False
        # 对手后场张数：写剧本时用来避开"对面一堆坑还硬展开"
        if 'opp_min_backrow' in w:
            if b.opp_backrow() < int(w['opp_min_backrow']):
                return False
        if 'opp_max_backrow' in w:
            if b.opp_backrow() > int(w['opp_max_backrow']):
                return False
        return True

    # ---- 在候选里找这一步 ----
    def _pick(self, step, parsed, state):
        act = step.get('act')
        card = step.get('card')
        if act in ('ToBattle', 'ToEnd'):
            key = 'can_battle' if act == 'ToBattle' else 'can_end'
            if parsed.get(key):
                return P.enc_idle(0, P.IDLE[act])
            return None
        if act not in _ACT_GROUP:
            return None
        gname, code = _ACT_GROUP[act]
        group = parsed['groups'].get(gname) or []
        # 🔴 同调/超量都走 SpSummon 这一组，组里**同时**可能躺着同步怪和 XYZ。
        #    剧本写「超量召唤」不写卡号时，以前直接取组里第一个 ⇒ 出来的可能
        #    是同步怪，步骤却记成 Xyz（"想叠放出个紫炎"）。按类型先筛一遍：
        #    筛完为空就认输，绝不退回全组。
        want_type = _EXTRA_ACT_TYPE.get(act)
        if want_type is not None and card is None:
            group = [c for c in group if _has_type(c.get('id'), want_type)]
        for c in group:
            if card is not None and int(c['id']) != int(card):
                continue
            if gname == 'Activate':
                # 🎯 自残闸门：默认整体掀开（allow_self_harm）或只开"回手 cost"
                #    一条缝（cost_bounce）。两者是**独立**的豁免，不能合并成
                #    ignore_self_harm —— cost_bounce 绝不能放行"炸己场/降己攻"。
                _allow_sh = self.allow_self_harm
                _cost_b = bool(parsed.get('_allow_cost_bounce'))
                if T.activate_block_reason(
                        c['id'], B.Board(state),
                        ignore_self_harm=_allow_sh,
                        cost_bounce=_cost_b):
                    continue
                # 🔴 剧本也必须过卡说明闸门。不然「荒行的消耗证明」在
                #    card_notes 里写得再严，剧本第 2 步照样能把荒行开出来
                #    —— `_pick` 唯一的分支是 `activate_is_bad`。
                # 🎯 2026-11-01 改口：剧本**显式点名**的这一步，时机以剧本为准
                #    （by_script=True）—— 这就是用户要的“combo 优先”。
                if not _note_ok(c['id'], parsed, state, by_script=True):
                    continue
            return P.enc_idle(c['index'], code)
        return None

    def next_action(self, parsed, state):
        """返回应答字节；None = 这一步做不了（或剧本已走完）。

        🔴 每回合重新开始：剧本是"**这个回合**怎么打"的计划，不是一次性任务。
           以前 `done` 是整局粘住的 —— 起手第 1 步做不了（例如诸刃还没盖上）
           就把整本跳过、标 done，之后这局再也不会试。
           实测代价：18 盘里主展开剧本一次都没走通，全被"一次没成=永久作废"吃掉。
        """
        if not self.steps:
            return None
        self.tick(state)
        if self.done:
            return None
        # 从当前位置往后找，最多扫完整个剧本
        while self.i < len(self.steps):
            step = self.steps[self.i]
            resp = self._pick(step, parsed, state)
            if resp is not None:
                self.i += 1
                self.hits += 1
                # 记下"这一回合动过手"：战斗阶段 / 选卡要用它判断剧本还在不在
                # 生效（步骤走完后 done=True，但同一个回合内战斗指令仍然有效）
                self.started_turn = (state or {}).get('turn')
                # 埋点：剧本真的走了这一步。判读剧本有没有在打，只能看这个 ——
                # 胜率方差太大，30 盘的噪声就盖过剧本的全部影响。
                try:
                    from combo_skills import audit as _A
                    _A.record('combo_step', script=self.name,
                              act=step.get('act'), cid=step.get('card'),
                              my_n=len(B.Board(state).my_monsters()))
                except Exception:
                    pass
                return resp
            # 这一步当前做不了 → 跳过（不阻塞、不强求顺序）
            # 🔴 诊断开关：`YGO_COMBO_TRACE=1` 时把"哪一步被跳过、当时有哪些候选"
            #    记进审计。排查「剧本明明该走却一步都没动」只能看这个 ——
            #    跳过是静默的，胜率和 combo_step 都看不出"跳过"这件事。
            if os.environ.get('YGO_COMBO_TRACE'):
                try:
                    from combo_skills import audit as _A
                    g = (parsed or {}).get('groups') or {}
                    _A.record('combo_skip', script=self.name,
                              act=step.get('act'), cid=step.get('card'),
                              i=self.i, size={k: len(v) for k, v in g.items()},
                              sp=[c.get('id') for c in (g.get('SpSummon') or [])])
                except Exception:
                    pass
            self.i += 1
        self.done = True
        return None


class ScriptedSkill:
    """基础 skill + 剧本包装。剧本没命中就完全走基础 skill，零副作用。"""

    NAME = 'scripted'

    def __init__(self, base, scripts, label=None):
        self.base = base
        self.scripts = list(scripts)
        self.NAME = label or ('%s+combo' % getattr(base, 'NAME', 'base'))
        self.fired = 0
        # 剧本点名过的同调/特召**终端**，按出现顺序收集（去重）。
        # 用途见 install_terminal_prefer()。
        self.terminal_prefer = []
        for sc in self.scripts:
            for st in (sc.steps or []):
                if st.get('act') in ('Synchro', 'SpSummon', 'Xyz'):
                    cid = st.get('card')
                    if cid is None:
                        continue
                    cid = int(cid)
                    if cid not in self.terminal_prefer:
                        self.terminal_prefer.append(cid)

    def install_terminal_prefer(self, parsed):
        """把「剧本点名的同调/特召终端」交给 tactics.choose_idle。

        🔴 2026-10-25 真局：同调候选 [灾亡虫, 自然兽, 紫炎, 紫炎, 光枪龙,
           木鳞龙, 三叉龙]，AI 选了 idx=0（灾亡虫）。根因是 choose_idle
           的特召步 `g['SpSummon'][0]` —— 永远取候选第一个，而引擎给的
           候选顺序是**它自己的排序**，跟"我们想出的终端"毫无关系。
           那一局只有「补场」一本剧本触发过，同调那一刻没有剧本在驱动。

        ⚠️ 只传递"选哪一个"，**不改步骤顺序**：通招 / 发魔陷仍然排在特召
           前面（写在 parsed 上而不是抢先答，就是为了这个 —— 早先试过在
           decide 里直接返回 SpSummon，会把"先通招再同调"的顺序打乱）。

        剧本没点名过任何终端 ⇒ 什么都不做，行为与改动前一致。
        """
        if self.terminal_prefer:
            parsed['_spsummon_prefer'] = tuple(self.terminal_prefer)

    def _stamp_self_harm(self, parsed, state):
        """把「剧本明确允许自残」这件事盖到 parsed 上，给 tactics 的闸门读。

        🎯 2026-10-29：默认**禁止一切自残**（康自己的召唤/效果、降我方场攻），
        只有剧本里写了「允许自残：是」才放行。判据放在这一层而不是 tactics：
        自残许可本来就是"这套打法的一部分"，属于剧本知识；tactics 只负责
        执行一个已经决定好的开关（`parsed['_allow_self_harm']`）。
        """
        if not isinstance(parsed, dict):
            return
        if not parsed.get('_allow_self_harm'):
            for sc in self.scripts or ():
                try:
                    if sc.allow_self_harm and sc.in_play(state):
                        parsed['_allow_self_harm'] = True
                        parsed['_allow_self_harm_from'] = sc.name
                        break
                except Exception:
                    continue
        # 🎯 手术刀豁免「回手 cost」（cost_bounce）：只开"把己方卡弹回手"一条缝。
        #    来源二选一：① 剧本显式写 `cost_bounce: true`；② 剧本里提到的卡，
        #    其单卡用法标了 `cost_return_self`（如霞之谷的猎鹰）。后者让"只要
        #    把这张卡写进 combo，回手 cost 自动放行"——配合 card_notes 标签，
        #    NL 转换器不用懂 hint 码也能用（见建议③的自动推断）。
        if not parsed.get('_allow_cost_bounce'):
            for sc in self.scripts or ():
                try:
                    if (sc.cost_bounce and sc.in_play(state)) \
                            or _script_refs_cost_return(sc):
                        parsed['_allow_cost_bounce'] = True
                        parsed['_allow_cost_bounce_from'] = sc.name
                        break
                except Exception:
                    continue

    def decide_scripts(self, message, parsed, state):
        """**只**跑剧本，不回落 base。没命中返回 None。

        单独拆出来是给「通用兜底剧本」用的：那一层的剧本要压在**任何 skill
        之上**（剧本是更具体的顺序知识），但它的 base 是 GenericPolicy，
        要是直接调 decide()，GenericPolicy 会抢答，skill 就永远轮不到了。
        """
        if message != 'SelectIdleCmd':
            return None
        self._stamp_self_harm(parsed, state)
        for sc in self.scripts:
            if not sc.active(state):
                continue
            resp = sc.next_action(parsed, state)
            if resp is not None:
                self.fired += 1
                return resp
        return None

    def decide(self, message, parsed, state, hint):
        # 🎯 自残许可必须在**所有**消息前盖好：SelectChain（康/解场）走的是
        #    下面的 else 分支直接进 base.decide，不会经过 decide_scripts。
        self._stamp_self_harm(parsed, state)
        if message == 'SelectIdleCmd':
            resp = self.decide_scripts(message, parsed, state)
            if resp is not None:
                # 🔴 剧本要走「通招 / 特召」之前，先把该前置的魔陷摆上去。
                #    真局 2026-10-25：`01_门展开` 剧本只写了 Activate 门 →
                #    Summon 阴鬼，玩家手里**顺带**摸到的团结就被跳过，等剧本
                #    跑完才由规则基础发 —— 那时阴鬼已经落地，这一回合的
                #    团结指示物就白丢了。剧本不可能穷举所有手牌组合，
                #    所以让 card_notes 的 order=pre 在召唤动作前抢一手。
                #    ⚠️ 只在剧本要「召唤」时抢：剧本自己写 Activate 步骤时
                #       （第 0 步发门）照原样执行，不会被打乱顺序。
                if _is_summon_act(resp):
                    pre = self._pre_activate(parsed, state)
                    if pre is not None:
                        return pre
                return resp
            # 剧本没命中 ≠ 不该按这个牌组的思路打：同调候选顺序是引擎排的，
            # 要按剧本点名的终端兜一层（只改"选哪个"，不改步骤顺序）。
            self.install_terminal_prefer(parsed)
        return self.base.decide(message, parsed, state, hint)

    def _active_scripts(self, state):
        """这一回合真正在生效的剧本（含已跑完主阶段、还要打战斗的那本）。"""
        out = []
        for sc in self.scripts or ():
            try:
                if sc.in_play(state):
                    out.append(sc)
            except Exception:                            # noqa: BLE001
                continue
        return out

    def _owned_cards(self, state):
        """当前在跑的剧本点名的卡号集合。

        用途：这些卡的**发动时机由剧本负责**。`_pre_activate`（“通招前先把
        order=pre 的卡摆上去”）不该把它们提前开掉 —— 否则剧本想在第 3 步
        发它，结果第 0 步就被抢发了，等于剧本白写。
        其他卡完全不受影响（仍然可以按 order=pre 抢先）。
        """
        cards = set()
        for sc in self._active_scripts(state):
            for st in (sc.steps or ()):
                cid = st.get('card')
                if cid is None:
                    continue
                try:
                    cards.add(int(cid))
                except (TypeError, ValueError):
                    continue
        return cards

    def _pre_activate(self, parsed, state):
        """把 `order: pre` 的卡在召唤前发掉。拿不到局面就不插手。"""
        if state is None or self.base is None:
            return None
        # 🔴 防死循环：pre 抢占发生在"剧本要召唤"之前，而它本身不推进剧本
        #    的步骤指针。万一引擎一直把同一张 pre 卡列出来（服务器拒绝、
        #    或者状态没刷新），就会在同一处反复抢占。按回合计数封顶。
        tn = (state or {}).get('turn')
        if getattr(self, '_pre_turn', None) != tn:
            self._pre_turn = tn
            self._pre_n = 0
        if getattr(self, '_pre_n', 0) >= 6:
            return None
        try:
            from combo_skills import board as _B
            from combo_skills import tactics as _T
            b = _B.Board(state)
            g = parsed.get('groups') or {}
            key = getattr(self.base, 'NAME', None)
            pri = getattr(self.base, 'ACTIVATE_PRI', None)
            # 🎯 剧本点名的卡不让“通招前抢先”截胡：时机归剧本。
            r = _T._pick_activate(g, b, parsed, pri, key, 'pre',
                                  exclude=self._owned_cards(state))
            if r is not None:
                self._pre_n += 1
            return r
        except Exception:
            return None


def _is_summon_act(resp):
    """剧本这一手是不是**通常召唤**。

    🔴 只认 `Summon`(0)，**不认 `SpSummon`(1)** —— 试过两种都认，5 盘就发现
       坏处远大于好处：特召往往是展开里最关键的一步（荒行双杀、阴鬼拉影武者、
       师范特招），被前置魔陷插一手打断的代价，比"这一次特召少拿 1 个指示物"
       大得多。宁可漏 1 个指示物，也不能断展开。
    """
    try:
        import struct
        v = struct.unpack('<i', bytes(resp))[0]
    except Exception:
        return False
    return (v & 0xFFFF) == 0        # IDLE Summon=0


# 候选卡所在的「非场上」区域。选卡偏好只在这些区域生效 —— 一旦候选里有
# 场上的卡（怪兽区/魔陷区），说明这是"选目标/选破坏对象"，
# 那时候按剧本偏好去选，很可能选中自己场上的关键卡（自残）。
_SELF_ZONE_LOCS = (0x01, 0x02, 0x10, 0x20)   # 卡组 / 手卡 / 墓地 / 除外
_FIELD_LOCS = (0x04, 0x08)                    # 怪兽区 / 魔法·陷阱区


def _script_refs_cost_return(sc):
    """剧本里提到的卡，是否有任一张的单卡用法标了 `cost_return_self`
    （"回手自己/同盟卡作 cost"）。有 ⇒ 这本剧本该享受 cost_bounce 豁免。"""
    cids = set()
    d = getattr(sc, 'd', None) or {}
    for st in (d.get('steps') or []):
        c = st.get('card') if isinstance(st, dict) else None
        if c:
            try:
                cids.add(int(c))
            except (TypeError, ValueError):
                pass
    a = (d.get('battle') or {}).get('attack')
    if a:
        try:
            cids.add(int(a))
        except (TypeError, ValueError):
            pass
    for p in (d.get('picks') or []):
        for x in (p.get('ids') or []):
            try:
                cids.add(int(x))
            except (TypeError, ValueError):
                pass
    for cid in cids:
        try:
            note = CN.get(cid)
            if note and note.get('cost_return_self'):
                return True
        except Exception:
            continue
    return False


def pick_preferred(scripts, parsed, state):
    """按剧本声明的 `prefer` 选卡。返回应答字节，None = 不插手。

    🔴 为什么必须有这一层：剧本只能决定"主阶段做哪个动作"，而
       真六武众-阴鬼「召唤成功时从手卡把 1 只 4 星以下六武众特殊召唤」
       是一个 SelectCard 决策，规则基础挑候选时只按归属排序 ——
       候选全是我方（手卡）时等于**永远取手卡第一张**。
       实测：手卡 [阴鬼, 影武者, 辉斩] 三张各 1/3 概率被选到，
       选到辉斩就变成 3+4=7 星，紫炎（5 星）永远出不来。

    安全边界（宁可不错，也不许选错）：
      · 只在 SelectCard / SelectUnselect 用
      · 候选里只要有一张在**场上**，直接不插手（那是选目标，容易自残）
      · 拿得到 mySeat 时，候选必须全是我方的卡
      · 只有当前有剧本启用、且剧本写了 prefer、且候选真命中才动手
    """
    cards = parsed.get('cards') or []
    if not cards:
        return None
    if any(int(c.get('loc') or 0) in _FIELD_LOCS for c in cards):
        return None
    my = (state or {}).get('mySeat')
    if my is not None:
        for c in cards:
            if (int(c.get('con') or 0) & 1) != (int(my) & 1):
                return None
    mn = int(parsed.get('min') or 0)
    mx = int(parsed.get('max') or len(cards))
    need = min(max(mn, 1), mx, len(cards))
    for sc in scripts or ():
        pf = getattr(sc, 'prefer', None) or ()
        # 🔴🔴 2026-10-30：**缺的那件优先**（用户报"六武众学不会出紫炎"）。
        #    实测 600 局：卡组检索（提示码 506）636 次，选到阴鬼 304 次、
        #    选到影武者只有 41 次 —— 因为按"卡牌价值"排序，阴鬼(engine 5.10)
        #    永远压过影武者(protection 4.20)。可紫炎的卡面要求是
        #    「战士族调整 ＋ 调整以外的「六武众」怪兽」，**影武者才是那个
        #    唯一的调整件**，抽一百张阴鬼也出不了紫炎。
        #    剧本写了 `[目标]` 时，"还差哪件"就是明确的检索目标 —— 它比
        #    任何静态优先表都准，因为它**依赖当前手牌**（同一张卡，有时
        #    缺有时不缺）。
        #
        #    🔴 但**只在候选里真的有缺的那件时**才改顺序：缺隐退者、而这次
        #    只能从「辉斩/阴鬼/影武者」里选（阴鬼的效果拉 4 星以下六武众），
        #    缺隐退者跟这次选择毫无关系 —— 硬改顺序反而会把该拉的影武者
        #    挤掉（实测回归：手卡 [辉斩,阴鬼,影武者] 拉到了辉斩）。
        miss = ()
        try:
            miss = tuple(sc.missing_parts(state) or ())
        except Exception:
            miss = ()
        cand_ids = set(int(c.get('id') or 0) for c in cards)
        miss = tuple(m for m in miss if m in cand_ids)
        if miss:
            pf = tuple(miss) + tuple(p for p in pf if p not in miss)
        if not pf:
            continue
        # 剧本启用与否：启用时用它的 prefer；没启用时，只有它写了
        # `[目标]` 才用（否则每本剧本都去抢选卡权，比不写还乱）。
        try:
            act = sc.active(state)
        except Exception:
            act = False
        if not act and not miss:
            continue
        order = {cid: i for i, cid in enumerate(pf)}
        hit = [c for c in cards if int(c.get('id') or 0) in order]
        if not hit:
            continue
        hit.sort(key=lambda c: order[int(c.get('id') or 0)])
        idx = [c['index'] for c in hit[:need]]
        if len(idx) < need:      # 张数不够就补，绝不能少给（服务器会 RETRY）
            idx += [c['index'] for c in cards
                    if c['index'] not in idx][:need - len(idx)]
        try:
            from combo_skills import audit as _A
            _A.record('prefer_pick', cid=int(hit[0]['id']),
                      name=B.name(hit[0]['id']), script=sc.name, n=len(idx),
                      goal=('miss' if miss else ''))
        except Exception:
            pass
        return P.enc_select_indices(idx)
    return None


def _rule_match(rule, cards, my, need):
    """按一条 [选卡] 规则在候选里挑 need 张，返回 index 列表；凑不够返回 None。

    `faceup` / `facedown`：按表侧/里侧过滤。POS_FACEUP=0x5、POS_FACEDOWN=0xa
    （ygopro script/constant.lua），按位与就能判断，不用管是怪兽还是魔陷。
    """
    ids = set(int(x) for x in (rule.get('ids') or []))
    who = rule.get('who')
    only_mon = bool(rule.get('monster'))
    want_up = rule.get('faceup')
    want_down = rule.get('facedown')
    if not ids and not who:
        return None
    pool = []
    for c in cards:
        if ids and int(c.get('id') or 0) not in ids:
            continue
        if who:
            if my is None:
                return None          # 不知道自己是哪边，绝不猜
            if (int(c.get('con') or 0) & 1) != (int(my) & 1 if who == 'me'
                                                else 1 - (int(my) & 1)):
                continue
        if only_mon and not (int(c.get('loc') or 0) & 0x04):
            continue             # 0x04 = 怪兽区；魔陷区的卡不算怪兽
        pos = int(c.get('pos') or 0)
        if want_up and not (pos & 0x5):
            continue             # 不是表侧
        if want_down and not (pos & 0xa):
            continue             # 不是里侧
        pool.append(c)
    if len(pool) < need:
        return None                  # 宁可不错，也不许凑合（凑合 = 弹错卡）
    return [c['index'] for c in pool[:need]]


def pick_by_hint(scripts, parsed, state, hint):
    """按剧本 `[选卡]` 声明的**引擎提示码**选卡。返回应答字节，None = 不插手。

    和 pick_preferred 的分工（两者互补，不重叠）：
      · prefer        不看提示码，只作用于**非场上**候选（手卡/卡组/墓地/除外）
      · pick_by_hint  只在提示码命中时才动手，**允许**候选在场上

    为什么必须靠提示码而不是"候选中含某张卡就选"：候选里有安全地带的场合
    非常多（要破坏自己的卡、要解放、要送墓…），那些场合弹/炸安全地带
    往往是纯亏。提示码是引擎自己说的"我现在要你选一张回手牌"，语义唯一。

    安全边界：
      · 闸门用 `field_applies`（只看场上条件）—— 剧本写"手牌含安全地带"是
        起手条件，等安全地带真摆上场时手牌里早没有了，用手牌条件当闸门
        会把 505 这一手挡在门外。
      · 规则命中但候选凑不够 need 张 → 整条跳过，交回默认策略。
      · 规则可以要求 `表侧`/`里侧` —— 盖着的安全地带弹回手是纯浪费
        （它还没指定过任何怪兽），必须能排除。
    """
    try:
        h = int(hint or 0)
    except Exception:
        return None
    if not h:
        return None
    cards = parsed.get('cards') or []
    if not cards:
        return None
    my = (state or {}).get('mySeat')
    mn = int(parsed.get('min') or 0)
    mx = int(parsed.get('max') or len(cards))
    need = min(max(mn, 1), mx, len(cards))
    for sc in scripts or ():
        rules = getattr(sc, 'picks', None) or ()
        if not rules:
            continue
        try:
            if not sc.field_applies(state):
                continue
        except Exception:
            continue
        for rule in rules:
            try:
                if int(rule.get('hint') or 0) != h:
                    continue
            except Exception:
                continue
            idx = _rule_match(rule, cards, my, need)
            if idx is None:
                continue
            try:
                from combo_skills import audit as _A
                first = [c for c in cards if c['index'] == idx[0]]
                _A.record('hint_pick', script=sc.name, hint=h,
                          cid=int(first[0]['id']) if first else None,
                          name=B.name(first[0]['id']) if first else '?',
                          n=len(idx))
            except Exception:
                pass
            return P.enc_select_indices(idx)
    return None


def battle_choice(scripts, parsed, state):
    """剧本 `[战斗]` → 战斗阶段的攻击指令。None = 交回 tactics.choose_battle。

    🔴 2026-10-24 实战修正：原来有两道闸门，第一道 `ran_this_turn`
    （这一回合必须真的按剧本动过手）是**错的**，20 盘真局里 `[战斗]` 一次都没
    出手，链路断在第 3 级。真局里安全地带早被规则基础在前几个回合发动掉了
    （永续陷阱发动后一直表侧留在魔陷区），03 号剧本的 Activate 步骤永远走不到
    ⇒ started_turn 恒为 None ⇒ 这道闸门恒 False。可那一刻恰恰**正是**该派猎鹰
    攻击的时刻：安全地带表侧在场上，弹它回手就能炸掉它指定的怪兽。

    现在的闸门（两道，缺一不可）：
      1. `field_applies`：剧本的**场上**条件仍然成立（猎鹰在场、对手还有怪、
         我方回合）。对手怪兽打光了这一手就不攻击 —— 空场直击弹安全地带是纯亏
         （它指定的怪早没了）。
      2. `需要在场`：剧本声明的卡必须还在我方场上，而且必须是**表侧**。
         🔴 2026-10-24 真局诊断：我方**盖着**的卡在 state 里也记真实卡号
            （服务器允许你知道自己盖了什么），所以"id 在 szone 里"分不出
            表侧/里侧 —— 第一版闸门因此把"还盖着的安全地带"也算成在场，
            照样派猎鹰攻击，弹回手一张没指定过任何怪兽的陷阱，纯浪费。
            现在走 `Board.my_faceup_field()`（按 duel_state 记的 pos 判断）。
    """
    atk_list = parsed.get('attackable') or []
    if not atk_list:
        return None
    b = None
    for sc in scripts or ():
        bd = getattr(sc, 'battle', None) or {}
        try:
            aid = int(bd.get('attack') or 0)
        except Exception:
            aid = 0
        if not aid:
            continue
        try:
            if not sc.field_applies(state):
                continue
        except Exception:
            continue
        need = [int(x) for x in (bd.get('need') or []) if str(x).strip()]
        if need:
            if b is None:
                b = B.Board(state)
            if not set(need) <= set(b.my_faceup_field()):
                continue
        for c in atk_list:
            if int(c.get('id') or 0) != aid:
                continue
            try:
                from combo_skills import audit as _A
                _A.record('battle_pick', script=sc.name, cid=aid,
                          name=B.name(aid), direct=bool(c.get('direct')))
            except Exception:
                pass
            return P.enc_battle(c['index'], P.BATTLE['Attack'])
    return None


def load_scripts(name):
    """读 combo_skills/combos/<name>.json。没有就返回空列表。

    带版本号的名字（xxx_20261021_182415）会自动回退找 xxx.json，
    所以给 evolved_D01 写的剧本，对它之后的每个版本都继续生效。
    """
    path = os.path.join(COMBO_DIR, name + '.json')
    if not os.path.exists(path):
        m = _VER_SUFFIX.match(name or '')
        if m:
            alt = os.path.join(COMBO_DIR, m.group(1) + '.json')
            if os.path.exists(alt):
                path = alt
    if not os.path.exists(path):
        return []
    try:
        data = json.load(open(path, encoding='utf-8'))
    except Exception:
        return []
    if isinstance(data, dict):
        data = data.get('combos') or [data]
    out = [ComboScript(d) for d in data if isinstance(d, dict)]
    # 🔴 卡组级目标：任一本剧本写了 `[目标]`，就把它绑给**这个战术包的
    #    所有剧本**。用户原话「这套牌只有一个目的啊，就是要出真六武众紫炎」
    #    —— 目标是**这套牌**的属性，不是某一本剧本的属性。绑定之后，
    #    任何一本剧本触发选卡时都知道"现在缺哪一件"。
    deck_goal = None
    for sc in out:
        if sc.goal:
            deck_goal = sc.goal
            break
    if deck_goal:
        for sc in out:
            sc.bind_goal(deck_goal)
    for sc in out:
        _ALL_SCRIPTS.append(sc)
    return out


# 所有活着的剧本对象。剧本对象在 skills.py 导入时创建一次、常驻进程，
# 而 `i`（走到第几步）和 `done` 是**每局**的状态 —— 不重置的话，
# 第一局走完全部步骤，第二局以后所有剧本都是 done=True，等于永远不生效。
_ALL_SCRIPTS = []


def reset_all():
    """新一局开始：把所有剧本的进度清零。返回重置了几本。

    🔴 `started_turn` 也必须清：它是"这一回合动过手"的标记，战斗指令
       （[战斗] 小节）和提示码选卡都靠它判断剧本还在不在生效。不清的话，
       上一局最后动过手的回合号会带到下一局 —— 两边回合号都是从 1 开始数的，
       于是新的一局第 1 回合就被判成"剧本已经跑过了"，猎鹰会在安全地带
       还没摆上去的时候去攻击（代价是弹一张随机卡回手）。
       这个坑在单局测试里看不出来，只有连打多局才会暴露。
    """
    seen = set()
    n = 0
    for sc in _ALL_SCRIPTS:
        if id(sc) in seen:
            continue
        seen.add(id(sc))
        sc.i = 0
        sc.done = False
        sc.hits = 0
        sc.turn_seen = None
        sc.started_turn = None
        n += 1
    for layer in _LAYERS:
        if hasattr(layer, 'fired'):
            layer.fired = 0
    # 🎯 安全地带的过程簿记（保护了谁 / 指向谁）也必须跨局清零：
    #    两局的回合号都从 1 开始数，不清的话上一局第 3 回合的"指向对手"
    #    会被这一局第 3 回合当成真的，猎鹰会去弹一张不存在的安全地带。
    try:
        from . import safezone as _SZ
        _SZ.reset()
    except Exception:
        pass
    # 智能参谋同理：缓存键里带回合号，两局的 turn 都从 1 开始 ——
    # 不清的话上一局第 3 回合问出来的建议会被这一局第 3 回合**直接命中**，
    # 而那时手上的牌完全不同。这是"跨局串味"最容易漏的一处。
    try:
        from . import llm_advisor as _LA
        _LA.new_game()
    except Exception:
        pass
    return n


# 被 wrap 出来的 ScriptedSkill（reset_all 顺手清它们的命中计数）
_LAYERS = []


def wrap(base, name):
    """给基础 skill 包上同名剧本（有剧本才包）。"""
    scripts = load_scripts(name)
    if not scripts:
        return base
    layer = ScriptedSkill(base, scripts, label=name + '+combo')
    _LAYERS.append(layer)
    return layer
