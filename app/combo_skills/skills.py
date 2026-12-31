# -*- coding: utf-8 -*-
"""combo skill 框架：基类 + 通用兜底策略 + 六武众专属技能。

设计：每个 skill 的 decide(message, parsed, state, hint) 返回响应字节；
返回 None 表示"这条我不接管"，由通用兜底策略处理。
通用兜底保证对局能推进、不崩；专属 skill 只在其熟悉的局面上覆盖。
"""
import random

from combo_skills import protocol as P
from combo_skills import board as B
from combo_skills import tactics as T
from combo_skills import card_notes as CN
from combo_skills import card_triggers as CT
from combo_skills import effect_ledger as EL
from combo_skills import audit
from combo_skills import yesno as Y

# 卡牌能指向的目标类型 → 允许的区域 LOC。DECK=1 HAND=2 MZONE=4 SZONE=8 GRAVE=16
# 🔴 SelectCard 的源卡归属照妖镜：`_last_card` 是粘性的（会留到下次激活），
#    拿它当源卡会把「卡组检索」记成「月之书→卡组」、把「荒行选自己的六武众」
#    记成「旋风→影武者」（旋风只炸魔陷，规则上不可能）。类型对不上就一律不记。
_TGT_LOC = {'st': (0x08,), 'monster': (0x04,), 'grave': (0x10,),
            'hand': (0x02,), 'any': (0x04, 0x08)}


def _best_activate(cands, pri_table, state):
    """在可发动列表里挑优先级最高、且当前条件允许发动的卡。"""
    b = B.Board(state)
    best = None
    for c in cands:
        pri = pri_table.get(c['id'], 0)
        if pri and B.should_activate(c['id'], b) and (best is None or pri > best[0]):
            best = (pri, c)
    return best


def _pick_attacker(atk_list, state):
    """挑一个"该攻击"的我怪：能直接攻击优先，否则只挑打得过对手最高攻的。"""
    b = B.Board(state)
    direct = [c for c in atk_list if c.get('direct')]
    if direct:
        return direct[0]
    best = None
    for c in atk_list:
        a = B.atk(c['id'])
        if a is not None and (best is None or a > best[0]):
            best = (a, c)
    if best and (B.attack_kills(best[0], b) or B.can_attack(best[0], b)):
        return best[1]
    return None


def _idle_smart(parsed, state, skill_key, summon_pri=None, set_pri=None,
                activate_pri=None):
    """主阶段的统一出口：**规划器优先，优先级表兜底**（方案 A）。

    🔴 为什么改到战术包里面而不是留在 Policy.decide 外面：
       `ScriptedSkill.decide` 对 SelectIdleCmd 一定会落到 base 的
       `choose_idle` 并返回非 None，路由根本走不到 `Policy.decide` 那层的
       规划器 —— 所以 `YGO_PLANNER=1` 以前**只对 `--skill generic` 生效**，
       具名战术包完全没用上。

    🔴 优先级表必须一起传（`pri=`）：规划器自己只认通用先验（打点/角色/
       覆盖表），不知道"这套牌先出阴鬼再出影武者"。不传就等于用规划器
       换掉战术包的全部顺序知识。

    规划器关着（默认）时 `plan_idle` 直接返回 `fallback_fn()`，
    行为与改动前逐字节一致 —— 这是能安全 A/B 的前提。
    """
    from combo_skills import planner as PL      # 延迟导入：planner 依赖 tactics
    def _fallback():
        return T.choose_idle(parsed, state,
                             summon_pri=summon_pri,
                             set_pri=set_pri,
                             activate_pri=activate_pri,
                             skill_key=skill_key)
    return PL.plan_idle(parsed, state, skill_key, fallback_fn=_fallback,
                        pri={'Summon': summon_pri, 'SetMonster': set_pri,
                             'Activate': activate_pri})


class DeckSkill:
    NAME = 'base'

    def decide(self, message, parsed, state, hint):
        return None  # 不处理 -> 回落通用


# ---- 六武众卡表（来自 duel_decks/D01.ydk，ID 取自 cards.cdb） ----
SS_MONSTERS = {
    2511717, 49721904, 1498130, 75116619, 83039729, 48505422,
    74094021, 63176202, 29981921,
}
# 起手件优先级（越大越想先通招）
SS_STARTER_PRI = {
    2511717: 100,   # 真六武众-阴鬼：通招检索/特招，核心
    49721904: 90,   # 真六武众-辉斩：检索/特招
    1498130: 80,    # 六武众的影武者：2 星调整，同步关键
    74094021: 60,   # 真六武众-瑞穂
    83039729: 60,   # 六武众的师范
    48505422: 50,   # 真六武众-竹刀
    75116619: 50,   # 真六武众-缘
}
# 优先发动的关键魔陷（在主阶段 Activate 组里）
SS_SPELL_PRI = {
    54031490: 85,   # 紫炎的狼烟：特招 4 星以下六武
    72345736: 80,   # 六武众的团结：装备检索
    32807846: 75,   # 增援：检索 4 星以下战士
    27970830: 70,   # 六武之门：计数强化
    83764718: 65,   # 死者苏生
}


class SixSamuraiSkill(DeckSkill):
    NAME = 'six_samurai'
    ACTIVATE_PRI = SS_SPELL_PRI   # 给 _pre_activate 用（剧本要通招前的前置排序）

    def decide(self, message, parsed, state, hint):
        if message == 'SelectIdleCmd':
            return self._idle(parsed, state)
        return None  # 其它消息先回落通用，后续按需扩展

    def _idle(self, parsed, state=None):
        # 交给战术守卫统一决策：
        #   优先级表照旧（先出起手件、再发关键魔陷），但多了一层"这一手亏不亏"：
        #   打不过对方最高攻的怪改盖放守备、自残的魔陷不发动。
        # `YGO_PLANNER=1` 时由规划器接管打分（优先级表参与计分），否则原样。
        return _idle_smart(parsed, state, self.NAME,
                           summon_pri=SS_STARTER_PRI,
                           activate_pri=SS_SPELL_PRI)


# ---- Meta Beat 卡表（来自 duel_decks/D24.ydk，ID 取自 cards.cdb） ----
# 2011 OCG 雷王/王虎 Beatdown + 控制后场构筑（对策型）
MB_SUMMON_PRI = {
    71564252: 100,   # 雷王：1900 打点 + 封锁检索，核心 beatstick
    82199284: 95,    # 霞之谷的猎鹰：2000 —— 本卡组**最高打点**，还能引爆安全地带
    83986578: 90,    # 王虎：召唤低攻怪即破坏，清场压制
    42009836: 85,    # 化石恐龙 肿头龙：封锁特殊召唤 + 反转，压制展开
    71413901: 75,    # 魔导战士 破坏者：1600 + 魔力指示物，可拆后场
    26202165: 70,    # 三眼怪：遗言检索怪，补资源
    7572887: 65,     # 异次元的女战士：1500/1600，打谁都能一换一
    9748752: 60,     # 邪帝 盖乌斯：除去 + 除外，需祭品
    80344569: 30,    # 新空间侠·大地鼹鼠：900 但战斗时弹怪，留作解场
    # 以下为手坑，不主动通招（留手应对）
    24508238: 0,     # D.D.乌鸦
    97268402: 0,     # 效果遮蒙者
}
# 主阶段优先发动的魔（通常只能在自己回合主动开的）
MB_SPELL_PRI = {
    98645731: 80,    # 强欲而谦虚之壶：抽 2
    44947065: 78,    # 强者的苦痛：对方全场按等级×100 降攻（雷王 1900 才压得住 4 星）
    81674782: 75,    # 次元的裂缝：墓地除外环境
    83764718: 60,    # 死者苏生：把打手/素材捞回来
    14087893: 45,    # 月之书：变里侧（多为应对，偶尔主动）
    5318639: 35,     # 旋风：弹回后场（有目标时更有价值）
    25789292: 30,    # 禁忌的圣杯：-400 攻/无效，多半是应对，主阶段只当补刀
    97169186: 25,    # 地碎：破坏最高攻怪（多为应对）
    53129443: 15,    # 黑洞：自残闸门会拦，留低优先级
}
# 盖放后场优先级（控制卡组核心：把陷阱盖下去，陆续盖光手中后场）
MB_SET_PRI = {
    # 🎯 2026-10-30（用户报「大宇宙不盖」）：这张表是**白名单式**取值
    #    （`pri = (set_pri or {}).get(cid, 4 if not set_pri else 0)`）——
    #    表里没有的卡 pri=0 ⇒ 永远不盖，一直烂在手里。所以凡是本卡组
    #    会盖的牌，全都必须在这里出现一次。
    30241314: 13,    # 大宇宙：被送去墓地的卡改为除外（封墓地，meta 核心）
    41420027: 12,    # 神之宣告
    84749824: 11,    # 神之警告
    5851097: 11,     # 虚无空间：双方不能特殊召唤（与大宇宙同时在场不会自毁）
    29401950: 10,    # 奈落的落穴
    70342110: 10,    # 次元幽闭
    53582587: 9,     # 激流葬
    44095762: 9,     # 神圣防护罩
    3819470: 9,      # 盗贼的七道具：陷阱发动无效（反击陷阱只能盖）
    36361633: 8,     # 威吓之咆哮
    93016201: 8,     # 王宫的弹压
    57139487: 8,     # 连锁除外
    35027493: 7,     # 魔之卡组破坏病毒
    46652477: 6,     # 转生的预言
    # 🎯 安全地带：先盖下去，下回合的战斗阶段才有牌可发（永续陷阱不能当回合发）。
    # 不放进来的话它在手里永远轮不到盖 —— MB_SET_PRI 是白名单式取值，
    # 表里没有 = 优先级 0 = 不盖（见 choose_idle 第 4 步）。
    38296564: 10,    # 安全地带（猎鹰引爆线的另一半）
    25789292: 6,     # 禁忌的圣杯（速攻，可盖）
    5318639: 5,      # 旋风（速攻，可盖）
    14087893: 5,     # 月之书（速攻，可盖）
}
# 主卡组攻击者打点（⚠️ 目前无人引用，纯注释用；战斗阶段实际读 cards.cdb）
MB_ATK = {
    71564252: 1900,  # 雷王
    82199284: 2000,  # 霞之谷的猎鹰
    83986578: 1700,  # 王虎
    71413901: 1600,  # 魔导战士 破坏者
    7572887: 1500,   # 异次元的女战士
    42009836: 1200,  # 肿头龙
    9748752: 2400,   # 邪帝
    26202165: 1000,  # 三眼怪
    80344569: 900,   # 新空间侠·大地鼹鼠
}


class MetaBeatSkill(DeckSkill):
    NAME = 'meta_beat'
    ACTIVATE_PRI = MB_SPELL_PRI

    def decide(self, message, parsed, state, hint):
        if message == 'SelectIdleCmd':
            return self._idle(parsed, state)
        if message == 'SelectBattleCmd':
            return self._battle(parsed, state)
        return None  # 其它消息回落通用

    def _idle(self, parsed, state=None):
        # 统一走战术守卫。三处修正：
        #   1. 通招前判断"打不过就盖放守备"（以前只会通招送死）
        #   2. 后场满 5 张就不再盖（以前会一直盖，服务器拒绝后重来）
        #   3. 魔陷过自残闸门（激流葬/黑洞在自己不亏时不发）
        return _idle_smart(parsed, state, self.NAME,
                           summon_pri=MB_SUMMON_PRI,
                           set_pri=MB_SET_PRI,
                           activate_pri=MB_SPELL_PRI)

    def _battle(self, parsed, state=None):
        # 战斗也统一走守卫：能直接攻击就让打点最高的去把伤害打满，
        # 否则只用打得过对方最高攻的怪进攻（绝不无脑撞怪换命）。
        return T.choose_battle(parsed, state)


# =====================================================================
# 学习型 skill：优先级表全部来自 JSON（由 replay_learn.py 从录像统计产出）
# 决策骨架与 MetaBeatSkill 完全一致 —— 只换"数据"，不换"逻辑"。
# =====================================================================
import json as _json
import os as _os

LEARNED_DIR = _os.path.join(_os.path.dirname(_os.path.abspath(__file__)), 'learned')


class LearnedSkill(DeckSkill):
    """从录像统计出的优先级表驱动的 skill。

    JSON 格式（replay_learn.py 产出）：
    {
      "name": "xxx",
      "source": ["a.yrp", ...],
      "summon_pri": {cardId: 1..10},
      "spell_pri":  {cardId: 1..10},
      "set_pri":    {cardId: 1..10},
      "atk":        {cardId: 攻击力},      # 可选，缺省回卡库查
      "hand_pri":   {cardId: 1..10},       # 可选，手坑类（低=不主动出）
      "notes":      {"cardId": "依据"}
    }
    """

    def __init__(self, table, name=None):
        self.t = table
        self.NAME = name or ('learned:' + str(table.get('name', '?')))
        self.summon_pri = {int(k): v for k, v in (table.get('summon_pri') or {}).items()}
        self.spell_pri = {int(k): v for k, v in (table.get('spell_pri') or {}).items()}
        self.set_pri = {int(k): v for k, v in (table.get('set_pri') or {}).items()}
        self.hand_pri = {int(k): v for k, v in (table.get('hand_pri') or {}).items()}
        self.atk = {int(k): v for k, v in (table.get('atk') or {}).items()}

    def decide(self, message, parsed, state, hint):
        if message == 'SelectIdleCmd':
            return self._idle(parsed, state)
        if message == 'SelectBattleCmd':
            return self._battle(parsed, state)
        return None

    def _idle(self, parsed, state=None):
        # 学习型 skill 只换"数据"（优先级表），决策骨架与其它 skill 一致，
        # 所以同样享受战术守卫（盖放守备 / 不自残 / 后场不满才盖）。
        return _idle_smart(parsed, state, getattr(self, 'NAME', None),
                           summon_pri=self.summon_pri,
                           set_pri=self.set_pri,
                           activate_pri=self.spell_pri)

    def _battle(self, parsed, state=None):
        # 战斗也统一走守卫：能直接攻击就让打点最高的去把伤害打满，
        # 否则只用打得过对方最高攻的怪进攻（绝不无脑撞怪换命）。
        return T.choose_battle(parsed, state)


def load_learned_skills():
    """扫描 combo_skills/learned/*.json，注册成 skill。返回 {name: LearnedSkill}。

    同时注册两个名字：
      · 表里的 `name` 字段（可能是带版本号的，如 evolved_D01_20261021_182415）
      · 文件名（stem，如 evolved_D01）—— 版本化之后旧命令/旧报告里的
        `--skill evolved_D01` 照样能用，两个名字指向同一个对象。
    """
    out = {}
    if not _os.path.isdir(LEARNED_DIR):
        return out
    for fn in sorted(_os.listdir(LEARNED_DIR)):
        if not fn.endswith('.json'):
            continue
        try:
            table = _json.load(open(_os.path.join(LEARNED_DIR, fn), encoding='utf-8'))
        except Exception:
            continue
        nm = str(table.get('name') or fn[:-5])
        sk = LearnedSkill(table, name=nm)
        out[nm] = sk
        stem = fn[:-5]
        if stem != nm:
            out.setdefault(stem, sk)
    return out


# ---- 通用兜底策略（保证推进、不崩） ----
from bots.通用Bot import GenericPolicy


# skill 注册表
SKILLS = {
    'generic': None,          # 仅通用
    'six_samurai': SixSamuraiSkill(),
    'meta_beat': MetaBeatSkill(),
}
# 学习型 skill（combo_skills/learned/*.json）动态并入
SKILLS.update(load_learned_skills())

# 自动生成的战术包（combo_skills/generated/*.json）动态并入。
# 它们不是手写、**也不是从录像学的**：由 skill_gen.py 拿 .ydk + 全卡池角色
# 分类直接推导出来的。这一步就是"学会所有卡组"的落点 —— 新增一副牌不需要
# 写一行代码，生成一次即可 `--skill` 直接用。加载失败绝不影响已有战术包。
try:
    from combo_skills import skill_gen as _sg
    for _k, _v in _sg.load_all().items():
        SKILLS.setdefault(_k, _v)
    del _k, _v
except Exception:
    pass

# ---- 挂上 combo 剧本（combo_skills/combos/<skill名>.json 存在才生效）----
# 剧本是同名 skill 的"前置知识"：命中就按剧本走，没命中完全交回原 skill。
# 想灌一套新 combo 只需写 JSON（或用 nl_combo.py 写大白话），不用改代码。
try:
    from combo_skills import combos as _combos
    _wrapped = set()      # 同一个对象别包装两次（别名会指到同一实例）
    for _nm in list(SKILLS):
        _sk = SKILLS[_nm]
        if _sk is None or id(_sk) in _wrapped:
            continue
        _wrapped.add(id(_sk))
        SKILLS[_nm] = _combos.wrap(_sk, _nm)
    del _nm, _sk, _wrapped
except Exception:
    pass  # 剧本加载失败绝不能影响正常对局


def wrap_generic_layer(base=None):
    """给「通用兜底」也包一层 combo 剧本（combo_skills/combos/generic.json）。

    🔴 为什么单独一个函数：`SKILLS['generic']` 存的是 None（表示"只要通用"），
       上面那圈 wrap 遇到 None 会跳过，于是写在 combos/generic.json 里的剧本
       一直是死文件。而"通用兜底 = 规则、combo 剧本 = 卡组玩法"这种用法，
       最自然的落点正好就是 generic。

    返回的对象仍然**永远**能应答：剧本没命中就走 base（GenericPolicy 本体）。
    """
    if base is None:
        base = GenericPolicy()
    try:
        from combo_skills import combos as _c
        return _c.wrap(base, 'generic')      # label 自动 = 'generic+combo'
    except Exception:
        return base

