# -*- coding: utf-8 -*-
"""通用战术守卫（tactics）—— 与具体卡组无关的「基本牌技」。

为什么需要它：现有 skill 只会"按优先级表挑一张卡"，完全不看局面。
实测中 agent 犯过的两类硬伤都出在这里：

  1. 自己用激流葬/黑洞把自己刚铺的场炸掉（"陷阱破坏自己怪兽"）
  2. 对方站着 1900 的雷王，这边通招 800 攻的怪白送 —— 而不是盖放守备

根本原因（代码级）：
  · `SetMonster`（盖放怪兽·里侧守备）这个动作**全项目没有一处使用**，
    所以永远只会"通招 → 被战破 → 掉血"。
  · 目标归属靠「卡名出现在哪边区域」猜（Board.owner），
    镜像/同名对局两边都有同一张卡时必然猜错 → 选中自己的怪。

本模块提供三层，全部**不依赖具体卡组**：

  A. 卡面文本分类（`card_flags`）
     数据源 = 本机 cards.cdb 的 `texts.desc`，也就是**官方卡面文本**。
     按关键词把卡分成「全场破坏 / 只炸对方 / 只炸自己 / 召唤成功触发 / 检索 / 抽卡」，
     新卡池不用手写规则也能自动生效。

  B. 局面守卫（`should_activate` 增强 / `summon_is_suicide` / `owner_of`）
     把「这一手会不会亏」算清楚。

  C. 统一的主阶段选择器（`choose_idle`）
     取代三份各写一遍的 _idle，通招 / 盖放守备 / 发行 / 盖后场 一个决策树。
"""
from combo_skills import protocol as P
from combo_skills import board as B
from combo_skills import audit
from combo_skills import card_notes
from combo_skills import card_triggers as CT
from combo_skills import card_protect as CP
from combo_skills import card_value as CV
from combo_skills import effect_ledger as EL
from combo_skills import tuning as _TU
from combo_skills import feasibility as FEAS
# 安全地带 + 霞之谷的猎鹰：这张卡的"三窗口"纪律（用户 2026-10-30 指定）。
# 只负责**这一张卡**的窗口/目标，不依赖具体卡组，所以放在战术守卫这一层。
from combo_skills import safezone as _SZ
# LLM 决策参考（可选，默认关）。**只在同类多候选打平时问一句**，
# 拿不到结果立刻返回 None —— 对本模块来说它跟"没有这个功能"完全等价，
# 所以不需要开关回退分支：`_LLM.hint()` 内部第一行就是 enabled 判断。
from combo_skills import llm_advisor as _LLM

# 战阶诊断开关：YGO_BATTLE_DBG=1 时，把自己看不懂的战阶局面打出来。
# 只在排查"为什么不攻击"时用，平时不产生任何输出。
import os as _os
import re as _re
_DBG_BATTLE = _TU.flag('YGO_BATTLE_DBG')
_dbg_n = [0]

# =====================================================================
# A. 卡面文本分类
# =====================================================================
F_AOE_ALL = 'aoe_all'      # 全场破坏（把自己也炸掉）：场上的怪兽全部破坏
F_AOE_OPP = 'aoe_opp'      # 只炸对方
F_AOE_SELF = 'aoe_self'    # 只炸自己
F_DESTROY = 'destroy'      # 泛指破坏
F_TARGET_ANY = 'target_any'  # 「以场上1只怪兽为对象」→ 可能指向自己
F_SUMMON_FX = 'summon_fx'  # 「这张卡召唤成功时」→ 通招本身有价值
F_SEARCH = 'search'        # 加入手卡
F_DRAW = 'draw'            # 抽卡
F_LOCK = 'lock'            # 使…不能 / 无效
F_BOOST = 'boost'          # 攻击力上升

# ⚠️ 顺序有讲究：先匹配「对方/自己」的定向版本，最后才匹配无主语的 AOE_ALL，
#    因为「对方场上的怪兽全部破坏」里也含「场上的怪兽全部破坏」这个子串。
_FLAG_RULES = [
    (F_AOE_OPP, ('对方场上的怪兽全部破坏', '对方场上的怪兽全部')),
    (F_AOE_SELF, ('自己场上的怪兽全部破坏',)),
    (F_AOE_ALL, ('场上的怪兽全部破坏', '场上所有怪兽', '双方场上的怪兽',
                 '场上的怪兽全部除外', '场上的卡全部破坏')),
    (F_SUMMON_FX, ('这张卡召唤成功时', '这张卡召唤·特殊召唤成功时')),
    (F_TARGET_ANY, ('以场上1只', '以场上的1只', '场上1只表侧表示怪兽为对象')),
    (F_DESTROY, ('破坏',)),
    (F_SEARCH, ('加入手卡',)),
    (F_DRAW, ('抽卡', '抽出', '抽1张', '抽2张')),
    (F_LOCK, ('不能攻击', '效果无效', '不能特殊召唤', '不能召唤')),
    (F_BOOST, ('攻击力上升', '攻击力·守备力上升', '攻击力变成')),
]

_flags_cache = {}

# 守卫实际触发了多少次 —— 用来判断"没提升"到底是"守卫没用"还是"守卫根本没用上"。
# bench_ab.py 每组结束会打印并清零。
STAT = {'set_monster': 0, 'blocked_activate': 0, 'skip_summon': 0,
        'battle_blocked': 0, 'battle_unknown': 0, 'clear_backrow': 0,
        'battle_low_first': 0,
        'blocked_ids': None, 'suicide_ids': None}


def reset_stat():
    from collections import Counter
    STAT['set_monster'] = 0
    STAT['blocked_activate'] = 0
    STAT['skip_summon'] = 0
    STAT['clear_backrow'] = 0
    STAT['battle_blocked'] = 0
    STAT['battle_unknown'] = 0
    STAT['blocked_ids'] = Counter()
    STAT['suicide_ids'] = Counter()


def _bump_blocked(cid, reason=None, turn=None):
    STAT['blocked_activate'] += 1
    if STAT['blocked_ids'] is None:
        from collections import Counter
        STAT['blocked_ids'] = Counter()
    STAT['blocked_ids'][int(cid)] += 1
    if reason:
        audit.record(reason, turn=turn, cid=int(cid), name=B.name(cid),
                     why=B.desc(cid)[:60])


def card_flags(cid):
    """按官方卡面文本给一张卡打标签。返回 set；卡库缺失时返回空集（不拦决策）。"""
    try:
        cid = int(cid)
    except (TypeError, ValueError):
        return set()
    if cid in _flags_cache:
        return _flags_cache[cid]
    txt = B.desc(cid) or ''
    out = set()
    if txt:
        for flag, keys in _FLAG_RULES:
            if flag in out:
                continue
            # 定向版本已经命中，就不再落进无主语的全场破坏
            if flag == F_AOE_ALL and (F_AOE_OPP in out or F_AOE_SELF in out):
                continue
            if any(k in txt for k in keys):
                out.add(flag)
    _flags_cache[cid] = out
    return out


def has_flag(cid, flag):
    return flag in card_flags(cid)


# =====================================================================
# B. 局面守卫
# =====================================================================
def owner_of(card, state):
    """这张卡（在决策包里）属于谁？'me' / 'opp' / None（不确定）。

    ⚠️ 这是「不炸自己」的关键，必须用**包里的 controller 字段**精确算：
        SelectCard 每张卡的 `con` 是服务器座位号，`state['mySeat']` 也是
        服务器座位号（来自 MSG_START 第一字节），直接比较即可。
    以前的 Board.owner(cid) 靠"卡名出现在哪边区域"猜，镜像/同名对局
    （两边都有雷王）必然返回 'both'，于是把自己的怪当成对手的怪炸掉。
    """
    con = card.get('con')
    my = (state or {}).get('mySeat')
    if con is not None and my is not None:
        return 'me' if (con & 1) == (int(my) & 1) else 'opp'
    return None


# 卡面里出现这些字样 ⇒ 这张卡**可以指向对手的后场**（魔法·陷阱区）。
# 🔴 2026-10-24 真局审计发现：`F_DESTROY and opp_n == 0` 这一条把旋风
#    （"以场上1张魔法·陷阱卡为对象…破坏"）当成"对手空场、没有合法目标"拦掉，
#    一局里被拦 101 次。旋风根本不看对手有没有怪兽。
#    正确判据是「目标区域」，不是「对手怪兽数」。
_BACKROW_TARGET_KEYS = (
    '魔法·陷阱卡', '魔法卡', '陷阱卡', '盖放的卡', '盖放的一张',
    '场上的卡', '场上2张卡', '场上的2张卡', '场上1张卡', '场上的1张卡',
    '场上任意', '双方的场上',
)


def can_hit_backrow(cid):
    """这张破坏类卡能否选对手**后场**当目标（能 ⇒ 对手空场也照样有目标）。"""
    txt = B.desc(cid) or ''
    return any(k in txt for k in _BACKROW_TARGET_KEYS)


def only_hits_backrow(cid):
    """这张卡的效果**只能**指向魔法·陷阱区吗？（典型：旋风）

    判据是两条同时成立：
      1. 卡面出现后场关键词（can_hit_backrow）
      2. 整篇卡面**一个「怪兽」都没有** —— 效果从头到尾不碰怪兽区

    🔴 2026-10-25 真局：我方回合链旋风，SelectCard 的候选里只有自家场上
       刚铺的荒行（con=0, loc=0x08）→ 只能炸自己。根因是发动闸门只问
       "对手有没有怪兽"，而旋风根本不看怪兽区，它只看魔陷区。
       → 正确判据是「目标区域」：只能打后场的卡，对手后场为 0 张时
         发动 = 必然自残，无论怪兽区是什么情况。

    ⚠️ 故意保守：卡面里只要出现过「怪兽」二字（例如"自己场上有怪兽
       存在的场合才能发动"）就判 False —— 那种卡多半还能干别的，
       宁可误放，不可把解场手段废掉。
    """
    txt = B.desc(cid) or ''
    if not txt or not can_hit_backrow(cid):
        return False
    return '怪兽' not in txt


# =====================================================================
# B2. 展开前的「拆坑闸门」
# =====================================================================
# 用户实测提出的问题：对手明明 2~3 张后场（多半是奈落/神警/次元幽闭），
# 手上也有旋风，AI 却先通招展开 → 吃一张坑，展开断了，旋风还剩在手里。
# 根因不是"不会用旋风"，是**顺序**：choose_idle 第 1 步通招，第 3 步才发动魔陷。
# 所以这里在**所有层之前**加一道闸门：空场起手 + 对手后场够多 + 手上有能点后场的卡
# → 先拆一张，再展开。
#
# 为什么门槛是 2 张：1 张后场时先展开更常见（可能是自己的展开件/永续），
# 拆它等于白换；2 张以上才明显是"有备而来"。
CLEAR_BACKROW_MIN = 2
# 关掉的办法：环境变量 YGO_CLEAR_BACKROW=0（bot_client / proxy_server 有对应
# --no-clear-backrow 参数，会给这里赋值 False）。
CLEAR_BACKROW_ENABLED = _TU.flag('YGO_CLEAR_BACKROW')


def hits_my_backrow_too(cid):
    """这张卡发动时会连**我方**后场一起炸掉吗？（大风暴 vs 羽毛扫）

    单体拆（旋风）只炸一张，与我方后场无关；群体拆要看主语：
    羽毛扫写「对方场上的魔法·陷阱卡全部破坏」→ 只炸对面；
    大风暴写「场上的魔法·陷阱卡全部破坏」→ 无主语，双方全炸。
    """
    txt = B.desc(cid) or ''
    if '魔法·陷阱' not in txt or '全部破坏' not in txt:
        return False
    return not ('对方' in txt or '对手' in txt)


def clear_backrow_first(parsed, state):
    """展开前先拆坑。返回应答字节；不需要/拆不了就返回 None（交回原流程）。

    只在三个条件同时成立时才动手：
      1. 我方场上**没有怪兽**（正在起手/断了展开，这一手就是要用通招）
      2. 对手后场 >= CLEAR_BACKROW_MIN 张
      3. 手上/场上有一张**现在就能发动**、且能点对手后场的卡（过得了自残闸门）
    """
    if not CLEAR_BACKROW_ENABLED:
        return None
    g = parsed.get('groups') or {}
    if not g.get('Activate'):
        return None
    b = B.Board(state)
    if b.my_monsters():
        return None                      # 场上已经有怪 ≤ 不是"起手展开"，别浪费风
    if b.opp_backrow() < CLEAR_BACKROW_MIN:
        return None
    for c in g['Activate']:
        cid = c['id']
        if not can_hit_backrow(cid):
            continue
        if hits_my_backrow_too(cid) and b.my_szone():
            continue                     # 大风暴会炸掉自己的后场，这手不划算
        if activate_block_reason(cid, b):
            continue                     # 过不了自残闸门（例如黑洞炸自己）
        STAT['clear_backrow'] += 1
        audit.record('pre_clear_backrow', turn=b.turn, cid=int(cid),
                     name=B.name(cid), opp_backrow=b.opp_backrow(),
                     my_backrow=len(b.my_szone()))
        return P.enc_idle(c['index'], P.IDLE['Activate'])
    return None


def _count_side_monsters(b, side):
    ids = b.my_monsters() if side == 'me' else b.opp_monsters()
    return len(ids)


def _side_value(b, side):
    """某侧怪兽区的**总威胁度**（`card_value.threat`）。

    给「全场破坏值不值得」这类交换比用。

    🔴 为什么用 `threat` 而不是光用 `value`：
       光看价值会得出「雷王(5.45) 略低于三眼怪(5.50) ⇒ 激流葬一换一不亏」，
       可雷王正压着对面 1000 攻的怪、三眼怪根本打不动它 —— 实际是我在
       用"场面优势"换"一张检索"。`threat` 把打点也折进去（雷王 6.21 >
       三眼怪 5.90），判断才对得上"场面占优就别同归于尽"这个直觉。

    里侧怪 id 是 0 ⇒ 按未知卡算，不会因为是里侧就当成 0
    （那样会系统性高估"炸对面"的收益）。

    🔴 绝不抛异常：这个函数在闸门里，抛了就等于这一步不回包。
    """
    try:
        ids = b.my_mzone() if side == 'me' else b.opp_mzone()
    except Exception:
        return 0.0
    tot = 0.0
    for cid in ids:
        try:
            tot += CV.threat(cid)
        except Exception:
            tot += 2.0
    return tot


def _hurts_own_atk(cid, board_only=False):
    """发动这张卡会不会**降低我方攻击力**？True = 别发。

    🔴 以前完全没有这一条：闸门只认「全场破坏」类，于是"自己场上怪兽
       攻击力下降"这种纯自残的效果会被无脑发动（把自己打点打没）。

    判据的关键是**主语窗口**，不能整篇搜关键词：
      卡面常有「①：对方场上的怪兽攻击力下降500。②：…自己场上的…重叠」
      这种句子，整篇搜"自己场上"会把**降对手攻的好卡**误判成自残。
      所以逐个"下降"位置往前截一句，只看这一句里主语是谁。

    🔴 2026-10-25 修（真局 90 次误拦）：主语窗口里**既没有「对方」也没有
       「自己」**时，以前默认判自残。可卡面大量存在「以场上1只怪兽为对象…
       那只怪兽攻击力下降800」这种句子——主语是「那只怪兽」（对象指代），
       选敌是降对方攻、选我是保护自己，**可敌可我**。实测受害者：
        禁忌的圣枪(27243130)「对象怪兽攻降800，不受其他的魔法·陷阱卡的
       效果影响」——它明明是保护卡，90/101 次连锁机会全被这道闸门吃掉。
       → 现在：窗口里有「自己/我方」才算自残；没有明确主语就不拦
         （宁可贵误放，不可把唯一的保护手段废掉）。

    🔴 `board_only=True`（2026-10-29 用户要求「禁止一切自残」后新增）：
       只认**牵连到我方整片场**的降攻（「自己场上的怪兽攻击力下降」），
       不认「这张卡自己降攻」——后者是卡的自带代价（图腾鸟没素材时
       攻降 300、召唤神弓每次康扣 800），把它算成自残会让这张卡的
       无效化效果永远发不出来。

    🔴 判主语必须**取离关键词最近的那一个**（2026-10-29 修）：
       「②：自己墓地没有魔法卡存在的场合，这张卡的攻击力下降3000」
       这一句里同时有「自己」和「这张卡」，整窗 `any()` 会先撞上「自己」
       判成整片场降攻 ⇒ 闪术兵器（一张标准无效化卡）被误杀。
       现在的口径：窗口里所有主语标记取**位置最大**的那个，再分类。
    """
    txt = B.desc(cid) or ''
    if not txt:
        return False
    DOWN = ('攻击力下降', '攻击力·守备力下降', '攻击力和守备力下降',
            '攻击力减半', '攻击力变成一半', '攻击力变成0', '攻击力变为0',
            '攻击力下降为0', '攻击力直到回合结束时下降')
    # 三类主语。按"离关键词最近"取胜者：
    #   self  整片场（自己场上的… / 自己 / 我方）→ 两种模式都拦
    #   card  这张卡自己（这张卡 / 此卡 / 此怪兽）→ 只有严格模式拦
    #   unknown（该怪兽 / 那只怪兽 = 对象指代，可敌可我）→ 永不拦
    #   opp（对方 / 对手）→ 永不拦
    SUBJ = (
        (2, ('自己场上的', '我方场上的', '自己场上', '我方场上',
             '自己', '我方'), 'self'),
        (1, ('这张卡的', '这张卡', '此卡的', '此卡', '此怪兽'), 'card'),
        (0, ('该怪兽', '那只怪兽', '那只', '对方', '对手'), 'unknown'),
    )
    for key in DOWN:
        start = 0
        while True:
            i = txt.find(key, start)
            if i < 0:
                break
            start = i + len(key)
            win = txt[max(0, i - 30):i]
            # 只保留"当前这一句"：句号/换行/编号之前的都丢掉
            for sep in ('。', '\n', '①', '②', '③', '④', '⑤', '●'):
                j = win.rfind(sep)
                if j >= 0:
                    win = win[j + 1:]
            # 取"离关键词最近"的主语：位置最大者胜；位置相同按优先级
            # （self > card > unknown）——「自己场上的」压过「自己」。
            best = None
            for _pri, keys, kind in SUBJ:
                for k in keys:
                    p = win.rfind(k)
                    if p < 0:
                        continue
                    cand = (p, _pri, len(k), kind)
                    if best is None or cand > best:
                        best = cand
            best_kind = best[3] if best else None
            if best_kind == 'self':
                return True           # 我方整片场被打点 → 两种模式都拦
            if best_kind == 'card' and not board_only:
                return True           # 只有"这张卡自己降攻" → 严格模式才拦
            # unknown / opp / 没有主语 → 不拦（宁可误放，不可误杀保护手段）
    return False


# 连锁里"功能同类"的归类：同一连锁里同 tag 的效果发第二次基本是浪费资源。
_CHAIN_TAGS = (
    ('negate', ('无效',)),                      # 无效化对方效果，优先级最高
    # 保护类：给对象加"不吃魔陷/不被选"的抗性。典型是禁忌的圣枪(27243130)
    # 「对象怪兽攻降800，不受其他的魔法·陷阱卡的效果影响」——它文本里
    # 没有「无效」二字，以前 tag=None，既没优先度又是 _hurts_own_atk 的
    # 重点误判对象（主语「那只怪兽」可敌可我）。2026-10-25 实测：连锁
    # 机会 101 次里 90 次被这道闸门吃掉。
    ('protect', ('不受其他的魔法', '不受魔法·陷阱', '不受魔法卡的效果',
                 '不受陷阱卡的效果', '不能成为', '不会受', '不受效果影响')),
    ('boost', ('攻击力上升', '攻击力·守备力上升')),
    # ⚠️ 不能只写「抽卡」：官方文本多是「自己抽2张」/「从自己卡组抽2张卡」，
    #    根本不含「抽卡」两个字。漏了这个，同类去重就完全失效。
    ('draw', ('抽卡', '抽出', '抽1张', '抽2张', '抽3张', '抽4张',
              '自己抽', '从卡组抽')),
    ('search', ('加入手卡',)),
    ('revive', ('特殊召唤', '从墓地')),
    # ⚠️ `除外` 必须算进"解场"这一类，否则次元幽闭（正文只有「除
    #    外」两个字）的 tag 是 None，既拿不到去重也拿不到打分 ——
    #    于是它和圣防可以同时挂上同一条链（用户 2026-10-29 报的 bug）。
    ('destroy', ('破坏', '除外')),
)


def effect_body(txt):
    """从卡面里切出**这张卡做了什么**，而不是"什么时候能发"。

    🔴 这是 2026-10-29 修掉的根源 bug：以前拿整段卡面去匹配关键词，
       结果**触发条件里的字**被当成了这张卡的功能 ——
       奈落的落穴「怪兽**特殊召唤**时才能发动。那些怪兽**破坏**并除外」
       ⇒ 命中 `revive`（它排在 `destroy` 前面）⇒ 和真正的复活卡分成
       两类 ⇒ 去重失效。激流葬同理。
    做法：取「才能发动」之后的第一句。卡面里这一句就是效果本体。
    切不出来（永续/装备这类没有触发条件的）就退回整段，保持旧行为。
    """
    txt = txt or ''
    for mk in ('才能发动', '才能把这张卡发动', '必须发动'):
        p = txt.rfind(mk)
        if p >= 0:
            rest = txt[p + len(mk):].lstrip('。')
            # 只取第一句：后面常常是"维持代价""离场时自炸"这类附加条文
            q = rest.find('。')
            if q > 0:
                rest = rest[:q]
            if rest.strip():
                return rest
    return txt


def chain_tag(cid):
    """这条链在"功能"上属于哪一类（用于去重）。无法归类返回 None。"""
    txt = B.desc(cid) or ''
    body = effect_body(txt)
    for _src in (body, txt):        # 先在效果本体里找，找不到再退回整段
        for tag, keys in _CHAIN_TAGS:
            if any(k in _src for k in keys):
                return tag
        if _src is body:
            continue
    return None


def chain_span(cid):
    """这张卡是"扫全场"还是"点单只"（'mass' / 'single' / None）。

    用来在同类里挑**覆盖面更大**的那张：对手两只攻击表示怪时，
    圣防（全部破坏）比次元幽闭（除外1只）划算得多。
    """
    txt = B.desc(cid) or ''
    body = effect_body(txt)
    # 🔴 和 `chain_tag` 一样要**退回整段**再找一遍：次元幽闭的张数写在
    #    触发条件里（「选择1只攻击怪兽才能发动」），效果本体只剩「那只…
    #    除外」，只切本体的话 span=None ⇒ 拿不到覆盖面 ⇒ 和圣防同分。
    for _src in (body, txt):
        if '全部' in _src:
            return 'mass'
        for k in ('1只', '1张', '选择1只', '那只'):
            if k in _src:
                return 'single'
    return None


def _need_count(cid):
    """这张卡发动时要指定几只/几张（卡面里写的「2只」之类）。默认 1。"""
    txt = B.desc(cid) or ''
    n = 1
    for m in _re.finditer(r'([1-3])\s*只', txt):
        try:
            n = max(n, int(m.group(1)))
        except (TypeError, ValueError):
            pass
    return n


def _revive_source(cid):
    """复活卡从哪抓素材：'grave' / 'banished' / None（不是复活卡）。"""
    if chain_tag(cid) != 'revive':
        return None
    txt = B.desc(cid) or ''
    if '墓地' not in txt and '除外' in txt:
        return 'banished'
    if '墓地' in txt:
        return 'grave'
    return None


def my_pending_claims(state):
    """我方这条链上**还没结算**的效果已经指定走了哪些格子 → [(loc, seq)]。

    🔴 靠 `lastTargets[].by`：MSG_CHAINING(70) 记下了"刚上链的是谁的卡"，
       MSG_BECOME_TARGET(83) 紧跟其后，所以 `by` 就是发起指定的一方。
       只看 `side`（那是**被指定**的卡属于谁）会分不清两种情况：
         · 我方死者苏生选了我方墓地 A   → seat=我, by=我  ⇒ 素材被预约
         · 对手 D.D.乌鸦点了我方墓地 A  → seat=我, by=对手 ⇒ 恰恰该抢
    """
    out = []
    my = (state or {}).get('mySeat')
    if my is None:
        return out
    for t in (state or {}).get('lastTargets') or []:
        try:
            if int(t.get('by')) == int(my):
                out.append((t.get('loc'), t.get('seq')))
        except (TypeError, ValueError):
            continue
    return out


def material_block_reason(cid, b, state):
    """复活素材已经被**自己这条链**预约光了 → 返回原因，否则 None。

    用户 2026-10-29 报的两个场景都落在这里：
      · 死者苏生指定墓地 A，再连锁活死人的呼声也选 A
        → 呼声后上链先结算，把 A 拉走，苏生解不到那张卡，白发
      · 后场两张诸刃，都选墓地同一组怪 → 其中一张白发
    判据很保守：**只有剩下的素材真的不够**时才拦（只会少拦，不会误拦）。
    """
    src = _revive_source(cid)
    if not src or b is None or state is None:
        return None
    claims = my_pending_claims(state)
    if not claims:
        return None
    loc = 0x10 if src == 'grave' else 0x20      # GRAVE / BANISHED
    try:
        pool = (b.my_grave() if src == 'grave'
                else b._ids('me', 'banished'))
        n_pool = len([x for x in (pool or []) if x])
    except Exception:
        return None
    taken = len([1 for (l, _s) in claims if l == loc])
    if n_pool - taken >= _need_count(cid):
        return None
    return 'no_free_material'


def _is_attack_pos(b, side, seq):
    """这只怪是不是攻击表示。姿势查不到时按攻击表示算 ——
    宁可让扫场卡多算一只，也别因为信息缺失把它静默降级。"""
    try:
        p = b._pos_map(side, 'mzone').get(seq)
    except Exception:
        return True
    if p is None:
        return True
    try:
        return bool(int(p) & 0x3)       # 0x1 表攻 / 0x2 里攻 都有这一位
    except (TypeError, ValueError):
        return True


def immune_to_destroy(monster_cid):
    """这只怪能不能被效果破坏。查不到卡面一律按"能"算。"""
    txt = B.desc(monster_cid) or ''
    if not txt:
        return False
    return ('不会被' in txt or '不被' in txt) and '效果破坏' in txt


def removal_coverage(cid, b):
    """这张解场卡预计能清掉对手几只怪。看不懂卡面就按 1 算。"""
    if b is None or chain_span(cid) != 'mass':
        return 1
    txt = B.desc(cid) or ''
    only_atk = '攻击表示' in txt and '攻击表示怪兽全部' in txt
    banish = '除外' in effect_body(txt)
    n = 0
    try:
        for i, m in enumerate(b.opp_mzone() or []):
            if not m:
                continue
            if only_atk and not _is_attack_pos(b, 'opp', i):
                continue
            if not banish and immune_to_destroy(m):
                continue
            n += 1
    except Exception:
        return 1
    return n


def _chain_is_mine(ch, state):
    """这条连锁的发动者是我方吗？

    判据用决策包里的 `con`（controller）字段，和 `owner_of` 同一套奇偶口径。
    拿不到 con 或本地座位时返回 False —— 不确定就不拦（宁可误放）。
    """
    con = ch.get('con')
    my = (state or {}).get('mySeat')
    if con is None or my is None:
        return False
    try:
        return (int(con) & 1) == (int(my) & 1)
    except (TypeError, ValueError):
        return False


def chain_owner_known(ch, state):
    """这条链的归属**确定**吗？返回 True/False，拿不到返回 None（不确定）。

    🔴 和 `_chain_is_mine` 分开是必须的：那个函数把"不确定"也返回 False，
       适合"不确定就不拦"的闸门；但 `choose_chain` 要的是"确定是我方才能选"，
       两者语义相反 —— 混用会把所有链都判成"不是我的"，一条都不敢选。

    实测（2026-10-28，137 次带链的 SelectChain）：133 次链条全是我方的，
    4 次混着对手的卡（`con` 与 mySeat 奇偶不同）。旧代码不筛归属，
    那 4 次会把**对手的卡**当成"我要发动"返回它的 index —— 非法应答。
    """
    con = ch.get('con')
    my = (state or {}).get('mySeat')
    if con is None or my is None:
        return None
    try:
        return (int(con) & 1) == (int(my) & 1)
    except (TypeError, ValueError):
        return None


def chain_has_opp(chains, state):
    """这条连锁里有没有**确定是对手**的卡？

    只用来回答一件事：我方这张神字辈，是不是在康对手刚发动的卡。
    拿不准（`chain_owner_known` 返回 None）一律算"没有" —— 那是"放行"方向，
    和多拦一张自家的召唤相比，宁可少拦。
    """
    for ch in chains or ():
        if chain_owner_known(ch, state) is False:
            return True
    return False


# 出现这些字样 ⇒ 这张卡**不只**管特殊召唤（还能康魔法·陷阱 / 通常召唤）。
# 我方回合连锁它，多半是拿神之宣告/神之警告去反制对方响应我方召唤的坑
# （奈落/神警），那是**关键操作**，绝不能拦。
_NEG_SUMMON_EXCLUDE = ('魔法', '陷阱', '反转召唤')


def negates_summon(cid):
    """这张卡的效果**专门**就是"无效怪兽的特殊召唤"吗？

    🔴 2026-10-25 真局：我方同调出正义盟军 灾亡虫（5 星以上），自家场上
       的侵入魔鬼·蟑蠊（"可以把这张卡1个超量素材取除，5星以上的怪兽的
       特殊召唤无效并破坏"）被引擎列成可连锁项 —— 它的 lua 没判"是谁在
       召唤"，于是触发在自己的同调上。连锁它 = 把自己的终端无效掉。
       → 判据：文本同时含「无效」和「特殊召唤」。

    🔴 光靠那两条**会误杀**，真局 10 盘立刻暴露（meta_beat 2.1 次/局）：
       神之宣告「●魔法·陷阱卡发动时…那个发动无效并破坏 / ●自己或对方把
       怪兽召唤·反转召唤·特殊召唤之际…」、神之警告同理 —— 它们也能康
       魔陷，我方回合连锁它们是**正确且关键**的（反制对方响应我方召唤
       的奈落/神警）。所以再要求：文本里没有「魔法」「陷阱」「反转召唤」。
       蟑蠊只有"特殊召唤无效并破坏"，过；神宣/神警被排除。
    """
    txt = B.desc(cid) or ''
    if not txt or '无效' not in txt or '特殊召唤' not in txt:
        return False
    return not any(k in txt for k in _NEG_SUMMON_EXCLUDE)


# 「一次召唤本身可以被无效」的卡面说法。全池实测：同时含「召唤」「无效」的
# 1017 张里，只有 89 张用这三种写法之一描述"把召唤无效"（其余是"特召成功后
# 把效果无效""特召时发动"之类，语义完全不同，不能算进来）。
_SUMMON_NEG_PHRASES = ('召唤·反转召唤·特殊召唤', '召唤无效', '特殊召唤无效')


def negates_a_summon(cid):
    """这张卡能不能**把一次召唤本身**无效掉（含神之宣告/神之警告这种兼康魔陷的）。

    和 `negates_summon` 的分工（两个都要，别合并）：
      · `negates_summon` 判据**严**：只认"专门无效特殊召唤"（蟑蠊）。
        用途 = 我方回合连锁自家的它，等于把自己刚出的怪无效掉。
      · 本函数判据**宽**：任何"把召唤无效"的卡（神宣/神警/升天的角笛…）。
        只在 `state['summoningSeat']==0`（我方召唤正挂着）时使用。
        那个时间窗里神字辈只有"无效这次召唤"这一个合法指向 ——
        它兼康魔陷的那半边根本用不上，所以放宽是安全的。

    🔴 这就是 2026-10-29 那局"神之警告自己六武众影木"的根因：
       `negates_summon` 因为神警文本里有「魔法」「陷阱」把它排除了（那条
       排除本来是为了放行"用神宣反制对手响应我方召唤的坑"），于是没有任何
       判据能回答"这次召唤是谁的"。现在用 60/62 的召唤事件来答。
    """
    txt = B.desc(cid) or ''
    if not txt or '无效' not in txt:
        return False
    return any(p in txt for p in _SUMMON_NEG_PHRASES)


_warned_seen = [False]


def _warn_no_seen():
    """`seen` 没传只告警一次，避免每步刷屏。"""
    if _warned_seen[0]:
        return
    _warned_seen[0] = True
    audit.record('warn_chain_no_seen')


# 本回合已经翻过的怪（seq 集合）。用来保证"翻→IDLE→翻"这个循环一定会停：
# 万一 state 的 zone_pos 没跟上（翻完还是记着旧姿势），没有这道闸就会
# 一直翻同一只，永远进不了战阶。
_FLIPPED = {'turn': None, 'seqs': set()}
# 刚决定要翻的怪：让 choose_position 知道"这一下是要翻成攻表"，
# 否则它会按墙怪逻辑又摆回守备，等于没翻。
_PENDING_FLIP = {'turn': None, 'cid': None}
# 最近一次**真的发动**的卡（主阶段或连锁）。给"选目标"用。
# 🔴 引擎问 SelectCard 时不会告诉你是哪张卡的效果在选 —— 只能靠这个上下文。
#    踩过的坑：靠"候选全是我方六武众 + 卡组有对子"去猜荒行，结果
#    「选王宫弹压」（候选里恰好有辉斩）和「六武众之理解放一只」都被接管，
#    前者把该炸的弹压换成辉斩，后者把主力当祭品挑走。
_LAST_ACT = {'turn': None, 'cid': None, 'where': None}
# 本回合"已经试着发动过"的卡（cid 集合）。唯一用途：`_pick_activate` 的
# post 阶段给 `order: pre` 的卡兜底时，避免"服务器拒了 → 我们又答同一张"
# 的原地死循环。跨回合自动清空（key 里带 turn）。
_TRIED = {'turn': None, 'ids': None}


def _try_mark(cid, turn):
    if _TRIED['turn'] != turn or _TRIED['ids'] is None:
        _TRIED['turn'] = turn
        _TRIED['ids'] = set()
    try:
        _TRIED['ids'].add(int(cid))
    except (TypeError, ValueError):
        pass


def _try_seen(cid, turn):
    if _TRIED['turn'] != turn or _TRIED['ids'] is None:
        return False
    try:
        return int(cid) in _TRIED['ids']
    except (TypeError, ValueError):
        return False


# 刚刚宣言攻击的是我方哪只怪（同一个回合有效，`choose_targets` 用完即清）。
# 🔴 为什么需要它：引擎问"攻击谁"时只给候选清单，不说是谁在攻击。
#    不知道攻击者打点就没法判断"这只我打不打得过" —— 而默认排序恰好是
#    「威胁大的优先」，等于让紫炎去撞对面最强的怪。
#    踩过的坑：按"候选全是对手怪兽"猜攻击目标，会把地碎/月之书的选目标
#    也接管（同样是全对手怪兽）—— 所以只认"紧跟攻击宣言的那一次"。
_BATTLE_ATTACKER = {'turn': None, 'cid': None}


def _remember_attacker(turn, cid):
    try:
        _BATTLE_ATTACKER['turn'] = turn
        _BATTLE_ATTACKER['cid'] = int(cid)
    except (TypeError, ValueError):
        _BATTLE_ATTACKER['turn'] = None
        _BATTLE_ATTACKER['cid'] = None


def _note_activate(cid, turn, where='idle'):
    """记下"刚刚发动的是哪张卡"。

    🎯 2026-10-29 起连锁里也要记（`where='chain'`）：D.D.乌鸦是在 SelectChain
       里发动的，紧接着服务器就会问"除外哪张"（SelectCard）。不记的话，
       `choose_targets` 根本不知道自己正在替哪张卡选目标，也就做不出
       「对手要用哪张就除外哪张」。
    """
    try:
        _LAST_ACT['cid'] = int(cid)
        _LAST_ACT['turn'] = turn
        _LAST_ACT['where'] = where
    except (TypeError, ValueError):
        pass


def last_activate(turn=None):
    """最近一次发动的是哪张卡（同一回合内有效）。拿不到返回 None。"""
    if turn is not None and _LAST_ACT['turn'] != turn:
        return None
    return _LAST_ACT['cid']


def pick_repos(g, state, b):
    """有该翻回来的怪吗？返回 (group_index, cid) 或 None。

    🔴 只处理两类，已经是攻击表示的不动（那是 deliberate 的选择）：
      · **里侧守备(0x8)** —— 上回合自己盖的 / 被对手月之书盖掉的。
        不翻就是白占一个怪兽区、永远打不了人，用户肉眼最常看到的就是它。
      · **表侧守备(0x4)** —— 召唤时被判"打不过"而摆守备的，现在能打了就该转攻。

    翻的代价/收益：
      · 收益 = 这只怪能打过对手场上所有威胁 ⇒ 翻上来是实打实的输出
      · 代价 = 翻上来会被对手打死 ⇒ 不翻（宁可继续藏着）
      对手空场时威胁为 0 ⇒ 一定要翻（那是可以直击的免费伤害）。
    """
    zp = ((state or {}).get('zone_pos') or {}).get('p0') or {}
    mp = zp.get('mzone') or {}
    if not mp or not g.get('Repos'):
        return None
    posmap = {}
    for k, v in mp.items():
        try:
            posmap[int(k)] = int(v)
        except Exception:
            continue
    if not posmap:
        return None
    tn = getattr(b, 'turn', None)
    if _FLIPPED['turn'] != tn:
        _FLIPPED['turn'] = tn
        _FLIPPED['seqs'] = set()
    threat = b.opp_threat()
    best = None
    for c in g['Repos']:
        seq = c.get('seq')
        try:
            seq = int(seq)
        except Exception:
            continue
        if seq in _FLIPPED['seqs']:
            continue
        pos = posmap.get(seq)
        if pos is None or not (pos & (POS_FACEDOWN_DEF | POS_FACEUP_DEF)):
            continue
        cid = int(c['id'])
        atk = B.atk(cid)
        dfn = B.defence(cid) or 0
        if not atk or atk <= 0:
            continue
        has_flip = CT.has_trigger(cid, 'flip')
        if has_flip:
            # 反转效果：翻上来白赚一个效果（三眼怪检索…）。
            # 但翻完它就在明面上了，所以只在对手打不死它时才翻。
            if threat and atk <= threat:
                continue
        else:
            # 🔴 只翻"打手型"的怪（ATK >= DEF）。
            #    把 200/2000 的阴鬼从里侧（2000 防的墙）翻成 200 攻，
            #    是**纯亏** —— 这正是用户说的"场值下降"，不能干。
            if atk < dfn:
                continue
            if threat and atk <= threat:
                continue                  # 翻上来会被打死 → 继续藏着
        if best is None or atk > best[0]:
            best = (atk, c['index'], cid, seq)
    if best is None:
        return None
    _FLIPPED['seqs'].add(best[3])
    _PENDING_FLIP['turn'] = tn
    _PENDING_FLIP['cid'] = best[2]
    return best[1], best[2]


def _pick_set_monster(cands):
    """空场要盖一只怪时，**盖哪只**。

    盖下去的怪兽会：失去攻击力（只能当墙）、失去名字的公开性（六武众
    这种靠卡名联动的牌受影响）、失去召唤成功时的效果。所以要盖**当墙
    最划算的那只**：

      · 守备力越高越好（站得住 = 挡下一击）
      · 攻击力低的优先（把 1800 的打手盖成 800 防的墙 = 主动废掉打点）
      · 有**反转效果**的优先（盖下去等着被翻开，白赚一个效果）
    """
    best, best_s = None, None
    for c in cands:
        cid = int(c['id'])
        atk = B.atk(cid) or 0
        dfn = B.defence(cid) or 0
        s = dfn * 2 - atk
        if CT.loaded() and CT.has_trigger(cid, 'flip'):
            # 反转效果：盖下去不是浪费，是蓄力（肿头龙盖着能清全场特召怪）
            s += 1200
        if best_s is None or s > best_s:
            best, best_s = c, s
    return best or cands[0]


def _is_my_turn(b):
    """现在是谁的回合？turnPlayer 已由 to_state 归一成**视角号**（0 = 我方）。

    🔴 拿不到就当不是我方回合（不拦）—— 宁可漏拦，不可拿滞后数据乱拦。
    """
    try:
        return b.turn_player == 0
    except Exception:
        return False


# 🔴 闸门开关必须和**知识层**开关分开：
#   做 A/B 时要"知识层开（尺子能用）+ 闸门关（旧行为）"才能量出真差值。
#   第一版用 YGO_CARD_TRIGGERS=0 当对照组，结果尺子本身失效恒为 0，
#   测出一堆 0 次 —— 那是**没测**，不是"没发生"。
_GATE_ENEMY_TARGET = _TU.flag('YGO_ENEMY_TGT_GATE')
# 盖怪时"挑最没价值的那只"而不是列表第一只（A/B 用）
_PICK_SET = _TU.flag('YGO_PICK_SET')
# 攻击力到多少就不再考虑「盖放守备」（打手站着比盖着值钱，见 should_set_monster）
_SET_MIN_ATK = _TU.num('YGO_SET_MIN_ATK')
# 同攻（1900 撞 1900）要不要打出去（A/B 用，见 choose_battle）
_ATK_TIE = _TU.flag('YGO_ATK_TIE')
# 表侧怪一只都打不过时，要不要转而试探旁边盖着的里侧怪（A/B 用）
_ATK_BESIDE = _TU.flag('YGO_ATK_HIDDEN_BESIDE')
# 通招/盖放「手坑」= 白废一张干扰（A/B 用）
_NO_HANDTRAP = _TU.flag('YGO_NO_HANDTRAP')
# 对手回合连锁、对手怪兽区完全空着 ⇒ 点怪兽的卡必然只能点自己（A/B 用）
_CHAIN_EMPTY_FIELD = _TU.flag('YGO_CHAIN_EMPTY')
# 发动前结算预测：效果会不会在结算时被持续无效场吞掉（A/B 用）
# 与「抗性知识层」的开关分开：YGO_PROTECT 关掉知识来源，
# YGO_NEG_PREDICT 关掉这条判定本身。混成一个开关就没法做 A/B
# （尺子失效测出恒 0，那是"没测"不是"没发生"）。
_NEG_PREDICT = _TU.flag('YGO_NEG_PREDICT')
# 对手空场直击时由**低攻到高攻**依次打（先派弱的去踩坑）
_DIRECT_LOW_FIRST = _TU.flag('YGO_DIRECT_LOW')

# 🔴 2026-10-30：对手场上**全是里侧未知卡**（state 里 cid=0）时要不要试探性攻击。
#    旧行为是"一只都不打"，实测 226 次 / 20 局（≈11 次/局）—— 等于把整个战阶
#    白送。里侧盖怪几乎都是**守备表示**：打不过只吃反伤，怪不会死。
#    两条保险：①攻击力够压常见下级守备；②LP 够厚，反伤不会直接打死自己。
_ATTACK_UNKNOWN = _TU.flag('YGO_ATTACK_UNKNOWN')
_UNKNOWN_MIN_ATK = _TU.num('YGO_ATTACK_UNKNOWN_MIN_ATK')    # 低于它撞里侧白吃反伤
_UNKNOWN_MIN_LP = _TU.num('YGO_ATTACK_UNKNOWN_MIN_LP')      # LP 太低不做试探
# 解放/弃子的取舍里"这张卡的保留价值"参与排序（P1-3，A/B 用）
# 关掉退回旧的「档位 + 攻击力」手写序。
_SAC_COST = _TU.flag('YGO_SAC_COST')
# 无效化卡的**价值门槛**：对手这条链值不值一张康（P1-4，A/B 用）
_NEG_WORTH = _TU.flag('YGO_NEG_WORTH')


def is_fodder_handtrap(cid):
    """这只怪**站到场上没有任何场值**，全部价值都在手里的干扰效果上。

    判据（两条都要满足，少了任何一条都会误伤）：
      ① 知识层说它有「丢弃/送去墓地」类的触发（手卡发动的干扰）
      ② 攻击力 < 1000（站场上既打不死人也不挡刀）

    实测命中：效果遮蒙者(0/0)、D.D.乌鸦(100/100)、灰流丽(0/0)。
    🔴 刻意**不**命中的：真六武众-缘(1700，有打点，留给战术包决定)、
       No.16 色之支配者(2300，Xyz 终端本来就靠它站场)。
       第一版只用「有 discard 触发」当判据，会把这两张一起误杀。
    """
    if not _NO_HANDTRAP or not CT.loaded():
        return False
    t = CT.triggers(cid) or ()
    if 'discard' not in t:
        return False
    try:
        a = B.atk(cid)
        return a is not None and a < 1000
    except Exception:
        return False


def missing_enemy_target(cid, b):
    """这张卡的目标按设计该在对手那边，可对手那边**没有**这类东西。

    返回缺失的类型（'monster' / 'st' / 'grave'），没有缺失返回 None。

    这是「月之书盖自己的怪」「旋风吹自己的卡」的根因：
    卡面说「以场上1只表侧表示怪兽为对象」= 两边都能点。对手场上没怪时，
    引擎给的候选就只剩我方怪兽 —— 而旧逻辑看见"能发动"就点了，
    于是**用一张牌把自己一只怪盖下去**，净亏一张牌 + 一次召唤。

    🔴 只信**自己查得到的东西**：
      · 后场（st）在 state 里对 MSG_SET 即时跟进，信得过；
      · 对手怪兽（monster）要等 UPDATE_DATA，连锁时点不可信 ⇒ 见
        activate_block_reason，连锁时跳过怪兽/墓地这两类。
    """
    if not _GATE_ENEMY_TARGET or not CT.loaded():
        return None
    if not CT.needs_enemy_target(cid):
        return None
    k = CT.target_kind(cid)
    try:
        if k == 'st':
            return 'st' if b.opp_backrow() <= 0 else None
        if k == 'monster':
            # 只认**表侧**的对手怪兽：里侧怪在 state 里是 id 0，
            # 而月之书只能以表侧怪兽为对象，拿它当目标会被引擎拒。
            return 'monster' if not b.opp_faceup_monsters() else None
        if k == 'grave':
            return 'grave' if not b.opp_grave() else None
        if k == 'any':
            # 🔴 lua 里旋风的目标区域写的是 LOCATION_ONFIELD（怪兽区+魔陷区
            #    合起来的常量），落到这里是 'any'。判据也要跟着合起来：
            #    对手既没有后场、也没有表侧怪兽 ⇒ 目标只剩我方 ⇒ 不发。
            if b.opp_backrow() <= 0 and not b.opp_faceup_monsters():
                return 'any'
    except Exception:
        return None
    # 类型不明 → 不拦（宁可漏拦，不可乱拦）
    return None


def blocked_enemy_targets(cid, b):
    """对手**有**这类目标，但全都打不动（抗性/不可取对象/不可破坏）。

    返回 (主要原因, 被挡张数) 或 None。

    为什么和 `missing_enemy_target` 分开：`missing_enemy_target` 判"没有目标"，
    这条判"有目标但没用"。两者的正确处置不同 —— 前者罚"别发"，后者也是
    "别发"，但原因要分开记，否则查日志时看不出是配卡问题还是对手太硬。

    🔴 只在"确实看到了对手的表侧怪"时才判：`opp_faceup_monsters()` 为空
       一律返回 None，把判断权交回 `missing_enemy_target`。这样连锁时点
       （对手刚召唤的怪还没进 state）不会被误拦 —— 那时我们根本没看到
       那些怪，也就谈不上"它们有抗性"。
    """
    if not CP.loaded() or b is None:
        return None
    try:
        k = CT.target_kind(cid)
    except Exception:
        return None
    if k not in ('monster', 'any'):
        return None
    try:
        ids = b.opp_faceup_monsters() or []
    except Exception:
        return None
    if not ids:
        return None
    ok, blocked = CP.enemy_targets_usable(cid, ids)
    if ok or not blocked:
        return None
    top = sorted(blocked.items(), key=lambda kv: (-kv[1], kv[0]))
    return (top[0][0], sum(blocked.values()))


# =====================================================================
# P1-4｜交康的价值门槛：对手这条链**是什么东西**，值不值一张康
#
# 🔴 以前 negate 在 `choose_chain` 里是固定 `score +3`，完全不看对手
#    那条链在做什么 —— 为一次「从卡组把 1 张卡加入手卡」交神之警告，
#    和为一个终端展开交神之警告同分。康是有限的（1 回合往往就 1~2 张），
#    这就是"资源过滤器缺位"最贵的一处。
#
# 判据只用**可靠知识**，任何一环查不到就返回 None = 没意见（照发）：
#   ① 末链必须是对手的（否则我们是在连锁自己，压根不知道在康谁）
#   ② `card_triggers.triggers` 的触发类别（召唤/检索/破坏…）
#   ③ `card_value.value` 的档位分（boss/engine 起步就高）
#   ④ `card_roles` 是不是额外卡组的终端
# =====================================================================

# 低于这个价值 ⇒ 不为它交康。0.5 = "至少得是个中等价值的东西"。
# 🔴 这个数是**策略参数**，不是推导出来的：定低了等于没门槛（旧行为），
#    定高了会把该交的康省掉（对手一个检索把终端做出来）。
#    改动它请配 `YGO_NEG_WORTH=0` 做单边 A/B，别凭感觉调。
_NEGATE_MIN_WORTH = _TU.num('YGO_NEG_MIN')


def negate_worth(chains, state=None, b=None):
    """这次交康能打掉的**是什么**，返回 0~1 的价值分。

    返回 None = **没意见**（信息不足，照发）。调用方必须把 None 当成放行 ——
    "查不到"绝不能当成"不值"，那会把整条无效化线路废掉
    （和 `card_protect` 的"查不到 ≠ 有抗性"是同一条规矩）。

    🔴 为什么用 `chain_tag` 而不是 `card_triggers.triggers()`：
       `triggers()` 给的是**时机位**（summon / spsummon / onfield / tograve /
       free），回答的是"这张卡什么时候发动"，不是"康掉它省了什么"。
       第一版拿它判"是否阻断召唤"，把雷王（triggers 里有 spsummon，
       可它是在**对手特召时**发动的诱发效果）判成"正在特召" —— 语义整个反了。
       时机位 ≠ 效果类别，这条 `card_triggers` 的文档里已经写过。

    已知的错源（宁可不拦）：`chain_tag` 是**按卡**归类、不看效果序号，
    卡面同时写了"破坏"和"检索"的卡会归到更靠前的 tag（`_CHAIN_TAGS` 有优先级）。
    `card_roles` 也有错标（六武众的团结被标成 removal）。
    两者叠加的方向不可预测，所以这里**只加分、不扣分**，并且分数不够时
    只是"不交"，不会主动做任何动作。
    """
    chains = list(chains or [])
    if not chains:
        return None
    # 🔴 连自己在哪一边都不知道，就无从判断"在康谁"。`_chain_is_mine` 在
    #    mySeat 缺失时会返回 False（"不确定就不拦"），拿它当"确定是对手"
    #    会把**自己的**链当成对手的，然后按它的价值去判要不要拦自己 —— 语义反了。
    if (state or {}).get('mySeat') is None:
        return None
    last = chains[-1]
    # ① 末链不是我方的才判。若末链是我方（连锁自己的卡），
    #    `pending_opp_chain` 会往前找对手更早的一条 —— 那是在康**非末链**，
    #    语义已经不对了，宁可放行也不猜。
    if _chain_is_mine(last, state):
        return None
    cid = last.get('id')
    if not cid:
        return None
    # 🔴 卡库不认识就什么都不说。`CV.value` 对未知卡返回的是 `_UNKNOWN`（2.0），
    #    那是个"没数据"的占位，不是"这张卡值 2 分" —— 拿它当已知信息，
    #    等于给一张不认识的卡编了价值（`B.name` 对未知 id 只会回显数字）。
    try:
        if B.name(cid) == str(int(cid)):
            return None
    except Exception:
        return None

    score = 0.0
    known = False

    # ② 效果类别（按卡面关键词，卡级）
    tag = chain_tag(cid)
    if tag:
        known = True
        score += {'search': 0.15,       # 检索：亏一张康换一张卡，通常不值
                  'draw': 0.10,         # 抽滤：更不值
                  'negate': 0.75,       # 对手也在交康，打掉它 = 直接换掉一张反制
                  'revive': 0.50,       # 展开/回收：常常是终端的前一步
                  'destroy': 0.50,      # 会拆我们的场
                  'boost': 0.40,
                  'protect': 0.40,
                  }.get(tag, 0.30)

    # ③ 价值档位（boss 6.0 / engine 5.0 / …）
    try:
        v = float(CV.value(cid) or 0.0)
    except Exception:
        v = 0.0
    if v > 0:
        known = True
        if v >= 6.0:
            score += 0.35          # 终端级
        elif v >= 4.5:
            score += 0.25
        elif v >= 3.0:
            score += 0.10

    # ④ 额外卡组 = 对手花了两只素材换的，值得打断
    try:
        from combo_skills import card_roles as _CR
        if _CR.is_extra(cid):
            score += 0.30
            known = True
            # 🔴 额外卡组的怪**至少要值一张康**：那是对手用 2 只以上素材换出来的。
            #    `chain_tag` 对"卡面没有关键词"的终端返回 None（三叉龙 0.4、
            #    低于 0.5 阈值 ⇒ 对三叉龙不交康，明显不对）。
            #    0.55 是保底值，不是"三叉龙值 0.55 分"——它的确切价值取决于
            #    场上局势，这里只保证"不会因为归类失败而被当成检索放过"。
            score = max(score, 0.55)
    except Exception:
        pass

    if not known:
        return None                # 什么都不知道 → 不判
    return max(0.0, min(1.0, score))


def pending_opp_chain(chains, state):
    """这条连锁里"我们正在响应"的那一环 —— 对手的最后一条链。

    引擎给的 `chains` 是整条连锁（含我方），最后一项是刚发动的。
    我们从尾部往前找第一条不是自己的。
    """
    for ch in reversed(list(chains or [])):
        if _chain_is_mine(ch, state):
            continue
        return ch
    return None


def negate_is_pointless(chains, state, b):
    """我方这张"无效化"卡，要响应的那个对手效果**本来就已经无效**。

    典型：对手开着技能抽取，代行者金星（留在场上）发动支付 LP 的效果 ——
    就算我们不发神之警告，技能抽取也会在结算时把它无效掉。
    这时丢一张无效化卡 = 纯亏一张牌。

    反过来，救援兔「把场上的这张卡除外才能发动」⇒ 结算时已不在场上
    ⇒ 技能抽取管不到它 ⇒ 这个特殊召唤真的会发生 ⇒ 神之警告**必须发**。

    🔴 判据全部来自可验证的静态知识（卡面抗性/代价）＋场上表侧魔陷，
       不看会滞后的怪兽区细节。任何一环查不到就返回 False（照发）。
    """
    if not CP.loaded() or b is None:
        return False
    ch = pending_opp_chain(chains, state)
    if not ch:
        return False
    try:
        if int(ch.get('loc') or 0) != 0x04:      # 不是场上的怪兽效果
            return False
    except Exception:
        return False
    cid = ch.get('id')
    if not cid:
        return False
    try:
        return CP.will_be_negated(int(cid), b, on_field=True)
    except Exception:
        return False


def _opp_slots(b, state, zone):
    """把对手某区域的**占用格**还原成伪卡字典，键格式和 SelectCard 包里一致。

    🔴 不能直接 `enumerate(b.opp['mzone'])`：那数组是**定长 5 格、空格填 0** 的
       （实测 `p1.szone=[0,0,0,0,0]` 而 `opp_backrow()` 返回 5）。拿它当"5 个
       目标"会得出"永远有没碰过的目标" ⇒ 这道闸门一次都不会触发。
       「这一格真有人」的唯一可靠证据是 `zone_pos` 里有它的姿势记录
       （只有真的收到过 UPDATE_DATA 的卡才会记）。
    """
    st = state or {}
    my = st.get('mySeat')
    if my is None:
        return []
    try:
        con = 1 - int(my)                     # 对手的**引擎座位号**
    except (TypeError, ValueError):
        return []
    pos_map = b._pos_map('opp', zone)
    if not pos_map:
        return []
    ids = b.opp.get(zone) or []
    loc = {'mzone': 0x04, 'szone': 0x08, 'grave': 0x10}.get(zone, 0)
    out = []
    for seq in sorted(pos_map):
        cid = 0
        if 0 <= seq < len(ids) and ids[seq] is not None:
            try:
                cid = int(ids[seq])
            except (TypeError, ValueError):
                cid = 0
        out.append({'loc': loc, 'con': con, 'seq': seq, 'id': cid, 'index': seq})
    return out


def all_targets_spent(cid, b):
    """这张卡本回合**所有可能的目标**是不是都已经被同类效果碰过了。

    这是账本里唯一真能省下一张卡的判定（用户方案 §4.2 的落地版）。
    典型场景：手牌两张魔族之链，第一张锁了对手唯一的怪 —— 第二张再锁
    同一只是纯白亏；两张月之书盖同一只同理。

    返回 True 才拦。**任何一环取不到信息就返回 False**（宁可漏拦）。
    """
    if not EL.on() or not CT.loaded():
        return False
    k = CT.target_kind(cid)
    if k not in ('monster', 'st', 'grave', 'any'):
        return False
    zones = {'monster': ['mzone'], 'st': ['szone'],
             'grave': ['grave'], 'any': ['mzone', 'szone']}[k]
    slots = []
    for z in zones:
        slots.extend(_opp_slots(b, b.state, z))
    if not slots:
        return False                # 对手那边本来就没东西 → 交给别的闸门
    hit = 0
    for c in slots:
        if EL.seen_any(b.state, c):
            hit += 1
    return hit >= len(slots)


def activate_block_reason(cid, b, chain=False, ignore_self_harm=False, loc=None,
                          event_proven=False, cost_bounce=False):
    """这一下发动为什么不该发？返回原因码（对应 audit.KINDS 里的 blk_*）；None = 可以发。

    判定顺序按"亏损严重程度"：
      0. 只能拆后场的卡，对手后场为空 → 必然自残 → 不发（**连锁时点也拦**）
      1. 只炸自己            → 永远不发
      2. 全场破坏，且我方不占便宜 → 不发（这就是"自己炸自己怪"）
      3. 全场破坏/泛指破坏，但对手空场 → 纯自残 → 不发
      4. 明确要求"对方场上"的卡，对手空场 → 发了也没效果 → 不发
      5. 发动后降低**我方**攻击力 → 不发（自己削弱自己毫无意义）

    ⚠️ 拆出"原因码"是为了审计：`activate_is_bad` 只回答是与否，
       审计需要知道是哪一类，才能分清「拦了几次降攻」和「拦了几次空炸」。

    🔴 `chain=True`（SelectChain 连锁时）：**所有基于"对手空场"的否决全部
       跳过**，只保留"只炸自己"和"降自己攻"两类确定自残。
       2026-10-25 实测根因：连锁时点的本地 state 看不到对手刚铺的场
       （对手特召的怪要等 MSG_UPDATE_DATA 才进 state，而 SelectChain 在
       NEW_CHAIN 时就来），opp_n 恒 0、opp_board_atk() 恒 0 ⇒
       `my_board_atk() >= opp_board_atk()` 恒真 ⇒ 激流葬连锁 14 次全被拦；
       安全地带/王虎（要"对方场上的怪兽"当目标）同理被拦 6+2 次。
       引擎把这张卡列为候选 = 发动条件已满足，不该再用滞后的 state 否决。

    🔴 `event_proven=True`：卡用法里**已经写明**"对手这次是在场上发怪兽效果 /
       指定了哪张"（`opp_act_kind` / `opp_act_from` / `opp_act_targets`）。
       这种声明本身就证明了目标存在，连锁时点再拿"对手怪兽区是空的"去否它
       只会把用户要的手坑变成永不发动（效果遮蒙者就是这种卡）。
       只影响"连锁里我能点谁"这一层，"只能拆后场"的闸门照旧。
    """
    f = card_flags(cid)
    # 🎯 安全地带：只认三个窗口（用户 2026-10-30 指定）。
    #    主阶段主动贴出去，既保护不到正在挨打的那只、也没有猎鹰去弹它，
    #    等于白扔一张永续陷阱。连锁时点走 `choose_chain` 的专用分支，
    #    这里不重复判（`chain=True` 时直接放行，免得两道口径打架）。
    if not chain:
        try:
            if int(cid) == _SZ.SAFE and not _SZ.idle_ok(b):
                return 'blk_safezone'
        except (TypeError, ValueError):
            pass
    my_n = _count_side_monsters(b, 'me')
    opp_n = _count_side_monsters(b, 'opp')
    # 目标该在对手那边、可对手没有 —— 早算一次，下面按"数据可不可信"分两处用
    miss_enemy = missing_enemy_target(cid, b)

    # 🔴 `ignore_self_harm` = **combo 剧本明确写了「允许自残：是」**（或者调用方
    #    在测一条专门的卡）。2026-10-29 用户要求「禁止一切自残」之后，默认
    #    路径（ignore_self_harm=False）对**所有卡**生效，无效化类不再豁免。
    #    🔴 真豁免时也只放过"这张卡自己降攻"这种自带代价（图腾鸟没素材时
    #    攻降 300）——「自己场上的怪兽攻击力下降」「只炸自己」照样拦，
    #    否则"允许自残"会变成"允许把自己场打光"。
    if not ignore_self_harm:
        if _hurts_own_atk(cid):
            return 'blk_self_atk_down'

        if F_AOE_SELF in f:
            return 'blk_aoe_self'
    else:
        if _hurts_own_atk(cid, board_only=True):
            return 'blk_self_atk_down'
        if F_AOE_SELF in f:
            return 'blk_aoe_self'
    # 🔴 收益性「回手 cost」豁免（cost_bounce）：单卡用法标了 `cost_return_self`
    #    的卡（如霞之谷的猎鹰——攻击代价把场上一张己方卡弹回手），其发动/攻击
    #    本质是"带收益的回手"，但闸门默认把"回手己方卡"当自残拦。这里单独开
    #    一条缝：只允许"回手 cost"这一种情形，且必须 `cost_bounce` 明确放行
    #    （剧本写 `cost_bounce:true`，或剧本提到的卡标了 `cost_return_self`）。
    #    ⚠️ 注意：这一条**不**放开「降己攻 / 炸己场」—— 那两条铁律不受
    #    cost_bounce 影响，仍由上面的 `_hurts_own_atk` / `F_AOE_SELF` 拦着。
    #    `ignore_self_harm` 为真时整道闸门已跳过，这里也不会再拦。
    #
    #    🔴🔴 这段必须**独立**在 if/else 之外（缩进 4 空格）。踩过一次：它原本
    #    被缩进到上面 `else:` 块里（8 空格），导致①只在 ignore_self_harm=True
    #    时进入、②那时 `not (ignore_self_harm or cost_bounce)` 恒 False ⇒
    #    整段是**死代码**，猎鹰标了 cost_return_self 也永远不会被拦（test_cost_bounce
    #    第 1 组 cost_bounce=False 期望 blk_self_return 却拿到 None）。
    if not (ignore_self_harm or cost_bounce):
        try:
            _note = card_notes.get(cid, None)
            if _note and _note.get('cost_return_self'):
                try:
                    audit.record('blk_self_return', turn=b.turn, cid=int(cid),
                                 name=B.name(cid))
                except Exception:
                    pass
                return 'blk_self_return'
        except Exception:
            pass
    # 🔴 必须放在 `if chain: return None` **之前**：连锁时点恰恰是这道闸门
    #    最该管事的时候（真局里就是"我方回合链旋风炸自己荒行"）。
    #    后场张数在 state 里对 MSG_SET 是即时跟进的，不像怪兽区要等
    #    UPDATE_DATA，所以连锁时点也信得过 —— 不受那条"对手空场不可信"
    #    豁免的影响。
    if only_hits_backrow(cid) and b.opp_backrow() <= 0:
        # 只能拆后场的卡（旋风/银河旋风…），对手后场 0 张 → 目标只能是我方
        return 'blk_backrow_no_target'
    # ------------------------------------------------------------ 结算预测
    # 我方这张卡从**怪兽区**发动（loc 0x04），场上有技能抽取型持续无效，
    # 而它的发动代价不会把自己移出场上 ⇒ 结算时照样被无效，cost 白付。
    # 用户点名的那条：技能抽取在场，代行者金星别发动支付 LP 的效果。
    # 🔴 反例必须放行：救援兔「把场上的这张卡除外才能发动」—— 结算时已
    #    不在场上，技能抽取管不到它，这个效果会正常生效。
    # 🔴 手卡/墓地发动的效果（loc != 0x04）不受影响，`will_be_negated`
    #    里也再判了一次"是不是怪兽效果"（魔法陷阱它管不到）。
    if loc is not None and _NEG_PREDICT:
        try:
            if int(loc) == 0x04 and CP.will_be_negated(cid, b, on_field=True):
                audit.record('blk_will_be_negated', turn=b.turn, cid=int(cid),
                             name=B.name(cid))
                return 'blk_will_be_negated'
        except Exception:
            pass
    # ------------------------------------------------------------ 目标抗性
    # 对手**有**这类目标，但它们全都"打不动"（不受效果影响 / 不可取对象 /
    # 不可被效果破坏）。用户举例 1 的正解：不吃怪兽效果的就别用怪兽效果打。
    # 这条放在 `if chain: return None` 之前 —— 抗性是卡自身的静态属性，
    # 只要 state 里认得那张卡的卡号就信得过，不需要等 UPDATE_DATA。
    imm = blocked_enemy_targets(cid, b)
    if imm:
        audit.record('blk_target_immune', turn=b.turn, cid=int(cid),
                     name=B.name(cid), why=imm[0], n=imm[1])
        return 'blk_target_immune'
    if miss_enemy == 'st':
        # 目标按设计是「对手的魔法·陷阱」。后场张数即时跟进 ⇒ 连锁时点也信得过。
        # 这是「旋风吹自己的盖卡」的正解：没得吹就别吹。
        return 'blk_no_enemy_target'
    if chain:
        # 卡用法已经写死"对手在做什么"⇒ 目标存在，别再拿滞后场面否它。
        if event_proven and miss_enemy in ('monster', 'grave', 'any'):
            return None
        # 连锁时点：本地 state 的"对手空场"不可信（UPDATE_DATA 滞后 +
        # 对手盖放的怪在 state 里是 id 0）。引擎给候选即条件已满足，
        # 这里再否它就是拿滞后数据废掉标准解场。
        #
        # 🔴 但**我方回合是例外，必须拦**。理由：
        #    「对手刚特召的怪还没进 state」只会发生在**对手回合**——那是他们
        #    在动。我方回合里对手场上摆的东西是我上回合就看熟了的，state 可靠。
        #    而用户看到的蠢操作（月之书盖自己的怪）恰恰发生在我方回合：
        #    六武众实测 18 局 22 次、D24 实测 17 局 8 次。
        #    对手回合仍然放行 ⇒ "盖对手刚同调出来的怪"这条标准用法一个不误杀。
        if _is_my_turn(b) and miss_enemy in ('monster', 'grave', 'any'):
            return 'blk_no_enemy_target'
        # 🔴 对手回合的例外：对手怪兽区**一个占位都没有**。
        #    放行的理由是"对手刚特召的怪还没进 state"，可那种情况至少
        #    怪兽区会有占位（哪怕是 id=0）。整个区空着 ⇒ 对手是在发动
        #    手卡/墓地/后场的效果，场上根本没有可取对象的怪
        #    ⇒ 点怪兽的卡（月之书/魔族之链）必然只能点自己 = 白亏一张。
        #    实测六武众 20 局：14 次真浪费里 11 次是这条路。
        # 🔴 对手回合要放行的**唯一**理由是"对手刚召唤的怪还没进 state"。
        #    那件事必然伴随 MSG_SUMMONED / MSG_SPSUMMONED（state 里记成
        #    `oppSummoned`）。没有这个事件 ⇒ 对手场上没表侧怪就是真的没有，
        #    此时点怪兽的卡只能点自己 ⇒ 白亏一张。
        #    🔴 不能用 `len(b.opp_mzone())` 判：对手盖着的怪 id 也是 0，
        #       和"刚召唤还没更新"长得一模一样，21 局实测这条路漏了 17 次。
        if _CHAIN_EMPTY_FIELD and miss_enemy == 'monster' \
                and not (b.state or {}).get('oppSummoned'):
            return 'blk_no_enemy_target'
        return None
    if miss_enemy in ('monster', 'grave', 'any'):
        # 目标按设计是「对手的表侧怪兽 / 对手墓地」。这两类在连锁时点
        # 不可信（对手刚铺的怪要等 UPDATE_DATA 才进 state），所以只在
        # 主阶段拦 —— 而那正是「月之书盖自己的怪」发生的地方。
        return 'blk_no_enemy_target'
    # ---------------------------------------------------------------- 账本
    # 本回合这张卡的**所有可能目标**都已经被同类效果碰过了 ⇒ 再发一次纯白亏。
    # 只在主阶段判（连锁时点的 state 不可信，`_opp_slots` 会退化成空表）。
    # 这是「两张魔族之链锁同一只怪」的唯一拦截点 —— 连锁内去重
    # （`blk_chain_dup`）管不到跨连锁的重复。
    if all_targets_spent(cid, b):
        audit.record('blk_ledger_spent', turn=b.turn, cid=int(cid),
                     name=B.name(cid), tgt=CT.target_kind(cid))
        return 'blk_ledger_spent'
    if F_AOE_ALL in f:
        # 对手没怪 = 纯自残
        if opp_n == 0:
            return 'blk_aoe_waste'
        # ---- 交换比（用户方案 §4.1 `NotSelfHarm` 的核心那一条）----
        # 旧口径是"我方**张数** >= 对手张数就不炸"，这条只管住了"张数占优"
        # 一种情形。漏掉的典型：我方 1 只 3000 终端 vs 对手 3 只小怪 ——
        # 张数 1 < 3 判"赚"，连打点总和也可能还压着，于是把自己的主力
        # 一换三送给对面。加上价值比才拦得住。
        # 🔴 **只做"更严"，不做"更松"**：价值比只用来**增加**拦截，
        #    绝不用它去推翻旧的张数/打点判定。方向单一才敢上线 ——
        #    漏炸一张黑洞只是少赚，炸掉自己更好的场是用户点名要消灭的蠢事。
        if CV.on() and _side_value(b, 'me') >= _side_value(b, 'opp'):
            return 'blk_aoe_waste'
        # 我方怪兽数 >= 对手 → 炸完自己不赚，还可能把压制力炸掉
        if my_n >= opp_n:
            return 'blk_aoe_waste'
        # 我方打点本来就压着对手 → 没必要同归于尽
        if b.my_board_atk() >= b.opp_board_atk():
            return 'blk_aoe_waste'
        return None
    if F_AOE_OPP in f:
        return 'blk_act_waste' if opp_n == 0 else None
    if F_DESTROY in f and opp_n == 0 and my_n > 0:
        # 泛指"破坏"的卡，对手空场时大概率没有合法目标；
        # 这时若还能发动，目标往往就是自己的怪 —— 宁可留着。
        # ⚠️ 但必须排除「能打后场」的卡（旋风/神鸟攻击…）：它们的目标在
        #    魔陷区，对手怪兽区空着完全不影响。误拦它们等于废掉一整类解场手段。
        if not can_hit_backrow(cid):
            # 🔴 荒行是唯一例外：它的 `destroy` 标签来自「结束阶段炸掉自己
            #    选的 tc」，而消耗证明成立时 tc 已经先被同调/叠放掉了 ⇒
            #    这个破坏不会发生。只有这一张卡能拿豁免（`handles` 认卡号），
            #    别的 destroy 卡不许蹭。
            from . import asceticism as _ASC
            if (_ASC.enabled() and _ASC.handles(cid)
                    and _ASC.gate_ok(b, None)[0]):
                return None
            return 'blk_act_waste'
    return None


def activate_is_bad(cid, b):
    """这一下发动会不会亏？True = 别发动（自残/空炸/无意义）。"""
    return activate_block_reason(cid, b) is not None


def summon_is_suicide(cid, b):
    """把这张怪通招到场上，下回合会不会白送？

    返回 True = 打不过对手场上最高攻的怪。
    注意这不等于"不要通招"——还要看它有没有召唤成功时的效果（见 should_set_monster）。
    """
    a = B.atk(cid)
    if a is None:
        return False              # 打点未知，不拦（保守放行）
    if not b.opp_monsters():
        return False
    opp = b.opp_max_atk()
    if opp <= 0:
        return False              # 对手怪打点也未知，不拦
    return a <= opp


def should_set_monster(cid, b, can_set=True):
    """打不过的时候，通招 vs 盖放守备，哪个对？

    盖放（里侧守备）的代价是**失去召唤成功时效果**，收益是活下来 + 对手
    不知道是什么，也拿不到战斗伤害。所以：

      有「召唤成功时」效果  → 通招（搏效果，这是卡组展开的核心）
      是调整怪（同步素材）  → 通招（盖下去不能当素材，等于废掉同步）
      没有以上价值且打不过  → 盖放守备

    🔴🔴 2026-10-30（用户报「雷王召唤的那回合不攻击对面里侧怪」）：
       上面这套判据**漏了一个前提** —— 盖放是把这张卡变成一面
       **守备力**的墙，代价是它这回合**不能攻击**、下回合翻面还要吃掉
       一次通招权。所以"盖"只对**打不动人的小怪**划算（三眼怪 1000/600：
       反正打不过，盖着还免掉战斗伤害，遗言照发）。
       对**主战打手**完全是自废武功：
         雷王 1900/**800** / 邪帝 2400/1000 / 猎鹰 2000/1200
       —— 旧代码把它们全判成"该盖"，真局 12 盘 `blk_summon_suicide`
       触发 **45 次**，雷王一次次被盖成 800 防的靶子，那一回合当然不会攻击；
       而且雷王的封锁检索是永续效果，盖着虽仍有效，却白丢了 1900 打点。
       阈值 `YGO_SET_MIN_ATK`（默认 1600）：攻击力到这个数就不许盖。
       （肿头龙 1200/1300、异次元女战士 1500/1600、三眼怪 1000/600 照旧可盖。）
    """
    if not can_set:
        return False
    if has_flag(cid, F_SUMMON_FX):
        return False
    if B.is_tuner(cid):
        return False
    a, d = B.atk(cid), B.defence(cid)
    if a is None or d is None:
        return False          # 攻守算不出来就别盖（宁可用原始打点站出去）
    if a >= _SET_MIN_ATK:
        return False          # 主战打手：站着才有输出和压制，绝不盖
    return summon_is_suicide(cid, b)


def attack_is_bad(attacker_atk, b):
    """这一下攻击会不会送怪？"""
    return not B.can_attack(attacker_atk, b)


def _atk_of(c):
    a = B.atk(c['id'])
    return a if a is not None else -1


_SIX_SETCODE = 0x103d            # 「六武众」系列 setcode（和 asceticism 里的一致）
_UNITED_CID = 72345736           # 六武众的团结


def _can_add_united_counter(st):
    """这回合还有没有"再召唤一只六武众"的正规路子？

    🔴 只认最确定的那一条：**通招权还在 + 手上有四星以下六武众**。
       故意不去猜特招（荒行/诸刃/门要看着墓地和剧本）—— 猜错的方向是
       "永远在等第二个指示物"，等于团结一辈子不抽卡；猜漏的方向只是
       "早一步抽 1 张"，两者代价完全不对等。
    """
    if (st or {}).get('myNormalSummoned'):
        return False
    hand = ((st or {}).get('p0') or {}).get('hand') or []
    for cid in hand:
        try:
            c = int(cid)
        except (TypeError, ValueError):
            continue
        if not c:
            continue
        try:
            if not B.is_monster(c) or not B.is_setcode(c, _SIX_SETCODE):
                continue
            lv = B.level(c)
        except Exception:
            continue
        if lv is not None and int(lv) <= 4:
            return True
    return False


def united_block_reason(b, skill_key=None):
    """「六武众的团结」的 ② 现在该不该发（送墓，抽指示物数量的卡）？

    用户规则（2026-10-29 原话）：
      · 一般情况要**攒满 2 个指示物**再送墓，抽 2 张；
      · 只有"这个回合再也凑不出第二个指示物"时，才接受现在就抽（抽 1 张）。

    指示物本身拿不到（state 不解析计数器），`state['united']` 是
    duel_state 按"它落地之后我方六武众召唤了几次"反推的估算值（0/1/2）。

    返回 None = 可以发；'blk_united_wait' = 还能凑，等满了再抽。
    """
    if not _UNITED_GATE or not _fix_on(skill_key):
        return None
    st = b.state or {}
    est = st.get('united')
    if est is None:
        return None                    # 算不出在不在场/几个 → 不掺和，维持旧行为
    try:
        est = int(est)
    except (TypeError, ValueError):
        return None
    if est >= 2:
        return None                    # 满了，抽 2 张
    if not _can_add_united_counter(st):
        return None                    # 这回合凑不出第二只 → 抽 1 张也认
    return 'blk_united_wait'


def _pick_activate(g, b, parsed, activate_pri, skill_key, stage, exclude=None):
    """从 Activate 组里挑一个该发的（带卡说明层）。

    stage='pre'   只挑「通招之前必须先摆上去」的卡（`order: pre`）
    stage='post'  其余全部（含默认）

    `exclude` = 卡号集合，这些卡**跳过**。用途：正在跑的 combo 剧本点名过的
    卡，发动时机归剧本，不能被“通招前抢先”这一步截胡（见 combos._owned_cards）。

    🔴 为什么要拆两段：`order` 语义是"铺场类永续/场地/检索"要抢在通招前。
       真局（2026-10-25 #2）实锤：手牌有六武之门、Activate 里也列着它，
       AI 还是先通召影武者 —— 因为旧代码把所有发动都排在第 3 步。而门的
       ②是「六武众每次召唤给 2 个指示物」，晚摆一步 = 这次召唤白给。

    🔴 order='pre' **只在"从手卡发动这张卡本身"时生效**（loc==0x02）。
       场上的永续魔法发动**起动效果**不属于铺场：否则门每回合都会在通招
       前把指示物花在加攻上（真局 #62/#67 的浪费就是这么来的）。

    🔴 同一张卡在 Activate 里可能有 2~3 条（引擎用 desc 区分效果序号）。
       效果自己写了 `when` 且不满足时，只丢这一条，不是整卡丢掉 ——
       门可以"这次不加攻，但 4 个指示物的检索照发"。
    """
    if not g.get('Activate'):
        return None
    if stage == 'pre' and not _TU.flag('YGO_CN_PRE'):
        return None          # A/B：关掉"通招前先摆"这一段
    use_eff = _TU.flag('YGO_CN_EFF')
    _skip = set()
    for _x in (exclude or ()):
        try:
            _skip.add(int(_x))
        except (TypeError, ValueError):
            continue
    cands = []
    for c in g['Activate']:
        try:
            cid = int(c['id'])
        except (KeyError, TypeError, ValueError):
            continue
        if cid in _skip:
            # 时机归正在跑的 combo 剧本（见 combos._owned_cards 的注释）。
            continue
        note = card_notes.get(cid, skill_key)
        order = (note.get('order') or 'post').lower()
        if order == 'never':
            # 只记一次发作证据：`order: never` 的卡（究极·背水之阵）在
            # 主阶段 Activate 里被列出来时不该发。有这条计数才知道闸门
            # 到底有没有被触发过（否则"改完没变化"分不清是闸门没用
            # 还是压根没走到）。
            audit.record('blk_note_order', turn=b.turn, cid=cid,
                         name=B.name(cid), where='idle',
                         use=(note.get('use') or '')[:44])
            continue
        from_hand = int(c.get('loc') or 0) == 0x02
        eff_order = order if from_hand else 'post'
        if stage == 'pre':
            if eff_order != 'pre':
                continue
        # 🔴 2026-10-30（用户报「强欲而谦虚之壶不在召唤雷王前发动」）：
        #    这里原来写的是 `elif eff_order == 'pre': continue` —— 它假设
        #    "pre 阶段一定已经把这张卡发掉了"。一旦 pre 那次没发成
        #    （`_pick_activate` 因为别的卡先返回 / 剧本贴着手牌走 /
        #    那一刻 Activate 组里还没列出来），post 阶段也会跳过它
        #    ⇒ **这张卡整局都不会发**，一直烂在手里。
        #    现在改成"pre 卡还在手牌就照样发"，优先级仍用它自己的 priority。
        #    防原地重试：同一回合已经试过发动、却还留在手牌（服务器拒了）
        #    ⇒ 不再试，否则引擎会一直问、我们一直答同一张。
        elif eff_order == 'pre' and _try_seen(cid, b.turn):
            continue

        why = activate_block_reason(
            cid, b, loc=c.get('loc'),
            # 剧本写了「允许自残：是」→ 主阶段的发动也按"只豁免自身降攻"放行，
            # 和 choose_chain 用的是同一个开关，别让同一个剧本两套口径。
            ignore_self_harm=bool((parsed or {}).get('_allow_self_harm')),
            # 🔴 手术刀豁免「回手 cost」（cost_bounce）：与上面的 allow_self_harm
            #    **独立**——只开"回手己方卡"一条缝，绝不顺带放行"炸己场/降己攻"。
            cost_bounce=bool((parsed or {}).get('_allow_cost_bounce')))
        if why:
            _bump_blocked(cid, why, b.turn)
            continue

        # 🔴 团结的 ②（送墓抽卡）在**场上**发动时受"等满 2 个指示物"约束；
        #    从手卡发动是"把它摆上去"，不在这条闸门的范围里（`from_hand`）。
        if cid == _UNITED_CID and not from_hand:
            _u = united_block_reason(b, skill_key)
            if _u:
                audit.record(_u, turn=b.turn, cid=cid, name=B.name(cid),
                             est=(b.state or {}).get('united'),
                             normal=bool((b.state or {}).get('myNormalSummoned')))
                continue
            # 放行也留一条证据：以后要核对"到底抽了 1 张还是 2 张"，
            # 只有 est 这个数能回答（引擎不回传抽了几张）。
            audit.record('united_draw', turn=b.turn, cid=cid, name=B.name(cid),
                         est=(b.state or {}).get('united'))

        # 🔴 目标约束：效果「以场上 1 只表侧怪为对象」这类卡，合法目标包含
        #    自己。对手场上没有表侧怪时发动 = 唯一的后果是拿自己开刀。
        #    真局（2026-10-25 用户报）：开局对手只盖了一只里侧怪，AI 发月之书
        #    把自己刚通召的阴鬼盖上 → 当回合 2+3 出紫炎断了；缘则除外墓地
        #    2 只六武众把自己弹回手。`when.min_opp_monsters` 拦不住，因为
        #    里侧盖放的怪在 state 里也算"怪兽"。
        why = card_notes.target_block_reason(cid, b, skill_key)
        if why:
            audit.record('blk_note_target', turn=b.turn, cid=cid,
                         name=B.name(cid), why=why, where='idle')
            continue

        # 🔴 重复无效（`stack: no`，用户 2026-10-29 的规则）：
        #    「效果叠加后没有变化就不要重复选同一个对象」。
        #    安全地带对同一只怪装第二张 = 保护范围一点没变，纯浪费一张卡；
        #    恶魔之斧不写 stack（默认可叠加），装两张 +2000 照发不误。
        why = card_notes.dup_block_reason(cid, b, skill_key)
        if why:
            audit.record('blk_note_dup', turn=b.turn, cid=cid,
                         name=B.name(cid), why=why, where='idle',
                         same=len([x for x in b.my_faceup('szone')
                                   if x == int(cid)]),
                         n_my=len(b.my_faceup('mzone')))
            continue

        eff = card_notes.effect_index(c, cid) if use_eff else None
        spec = card_notes.effect_spec(cid, eff, skill_key) if use_eff else {}
        if spec:
            if not card_notes.cond_ok(spec.get('when'), b, parsed, skill_key):
                audit.record('blk_note_effect', turn=b.turn, cid=cid,
                             name=B.name(cid), eff=eff,
                             use=(spec.get('use') or '')[:44])
                continue
            pri = spec.get('priority', 50)
        else:
            if not card_notes.cond_ok(note.get('when'), b, parsed, skill_key):
                audit.record('blk_note_when', turn=b.turn, cid=cid,
                             name=B.name(cid),
                             use=(note.get('use') or '')[:44])
                continue
            # 优先级怎么取：
            #   pre 阶段：用 card_notes 的 priority 排序（门 90 > 团结 88 >
            #             六武院 86），因为 pre 是个新阶段，卡组表里没有它的序。
            #   post 阶段：**卡组表说了算**。卡组表里没列 = 这张牌组不主动发
            #             （那是原作者的本意，不是我漏配）。
            # 🔴 曾经让 note.priority 无条件覆盖卡组表，40 盘实测胜率
            #    9.7% vs 基线 41.9% —— 把旋风/地碎/月之书/黑洞这些
            #    「这套牌本来就不主动发」的卡全放开了，每局多发 1 张低质量卡。
            if stage == 'pre':
                pri = note.get('priority')
                if pri is None:
                    pri = (activate_pri or {}).get(
                        cid, 1 if not activate_pri else 0)
            elif (card_notes.from_pack(note, skill_key, field='priority')
                  and note.get('priority') is not None
                  and _TU.flag('YGO_CN_PRI')):
                # 战术包自己写的 priority：这套牌就是要主动发它（诸刃/荒行…）
                # 🔴 必须是**字段级**（field='priority'）：包里只改了 use 却没写
                #    priority 时，不能拿通用层的 priority 去压卡组表 —— 那正是
                #    9.7% vs 41.9% 那次事故的形状（见 card_notes.load 注释）。
                pri = note['priority']
            elif activate_pri:
                pri = activate_pri.get(cid, 0)
            else:
                # 没有优先级表的卡组（generic 兜底层）才用通用层的 priority
                pri = note.get('priority')
                if pri is None:
                    pri = 1
        if pri:
            cands.append((pri, c))
    if not cands:
        return None
    cands.sort(key=lambda t: -t[0])
    best = cands[0][1]
    # 🤖 智能参谋（默认关）：2 张以上都能发时，问一句"先发哪张"。
    #    🔴 `cands` 是**过完全部闸门之后**的候选（order:never / 自残 /
    #       目标约束 / 重复无效 / when 条件都在上面 continue 掉了），
    #       所以它选不出"规则层不让发"的卡 —— 白名单天然成立。
    #       它也不改变"发不发"：cands 为空时这里根本走不到。
    if len(cands) >= 2:
        # 🔴 同一张卡在 Activate 组里可能有多条（引擎用 desc 区分效果序号），
        #    取分必须用 **max** 而不是 dict 覆盖 —— dict 会被遍历顺序里
        #    最后那条（pri 最小的）盖掉，于是那张卡在参谋眼里分数很低、
        #    排序掉到后面，mock 取首位就变成"改掉规则层的选择"。
        _pri_of = {}
        for _p, _c in cands:
            _cid = int(_c['id'])
            if _cid not in _pri_of or _p > _pri_of[_cid]:
                _pri_of[_cid] = _p
        _alt = _llm_pick('activate', [c for _p, c in cands], b.state,
                         why_of=lambda c, cid: '规则层优先级 %s' % _pri_of.get(cid),
                         score_of=lambda c, cid: _pri_of.get(cid))
        if _alt is not None and _alt != int(best['id']):
            for _p, c in cands:
                if int(c['id']) == _alt:
                    audit.record('llm_applied', turn=b.turn, slot='activate',
                                 cid=_alt, name=B.name(_alt),
                                 was=B.name(best['id']))
                    best = c
                    break
    # 🎯 安全地带要是从 IdleCmd 这条路发出去的（战斗阶段的空闲指令），
    #    也得把"这个窗口 = 指向对手"记上 —— 否则紧接着的 522 选目标会
    #    不知道自己在替谁选，退回默认排序（可能点到自己头上）。
    try:
        if int(best['id']) == _SZ.SAFE:
            _SZ.note_activation(b, 'opp', best.get('seq'))
    except (KeyError, TypeError, ValueError):
        pass
    audit.record('idle_activate', turn=b.turn, cid=int(best['id']),
                 name=B.name(best['id']), stage=stage,
                 eff=card_notes.effect_index(best, best['id']))
    _note_activate(best['id'], b.turn)
    _try_mark(best['id'], b.turn)
    return P.enc_idle(best['index'], P.IDLE['Activate'])


# =====================================================================
# C. 统一的主阶段决策树
# =====================================================================
def _llm_pick(kind, cands, state, why_of=None, score_of=None):
    """把规则层算好的同类候选交给「智能参谋」问一句。返回建议卡号，None=没建议。

    🔴 三道保险，缺一不可：
      1. 只传**已经过完闸门**的候选 —— 它选不出规则层不给的卡；
      2. 返回值再查一遍候选表 —— 防后端返回上一局的缓存串味；
      3. 任何异常都吞掉 —— 参谋挂了不能影响对局（这条最重要）。
    """
    try:
        if not cands or len(cands) < 2 or not _LLM.enabled():
            return None
    except Exception:
        return None
    try:
        alts, ids = [], set()
        for c in cands:
            try:
                cid = int(c.get('id') or 0)
            except (TypeError, ValueError):
                continue
            if not cid or cid in ids:
                continue
            ids.add(cid)
            it = {'id': cid, 'what': _LLM.card_line(cid)}
            if why_of is not None:
                try:
                    w = why_of(c, cid)
                    if w is not None:
                        it['why'] = str(w)[:40]
                except Exception:
                    pass
            if score_of is not None:
                try:
                    s = score_of(c, cid)
                    if s is not None:
                        it['score'] = float(s)
                except (TypeError, ValueError):
                    pass
            alts.append(it)
        if len(alts) < 2:
            return None
        # 排序由 `llm_advisor.hint()` 统一做（按 score 降序）—— 放在那边
        # 才能连 `_near_tie` 的"打平"判断一起用上同一个顺序。
        got = _LLM.hint(kind, alts, state)
        if got is None or int(got) not in ids:
            return None
        return int(got)
    except Exception:
        return None


def _worth_setting(cid):
    """这张卡是不是「只能/值得盖下去」的类型？

    · 陷阱（0x4）        —— 只能盖放，不盖就永远用不了 → True
    · 速攻魔法（0x10002） —— 盖着对手回合也能发 → True
    · 通常/永续魔法      —— 盖下去要等下一回合翻开，等于白废一张 → False
      （黑洞 / 死者苏生 / 强欲而谦虚之壶都属这一类，它们走 Activate 组）

    唯一用途：`idle_set_orphan` 只对 True 的卡报警，否则"通常魔法没被盖"
    会把真正的白名单漏配淹掉（实测 47 条里 40 条是黑洞）。
    """
    ci = B.card_info(cid)
    if not ci:
        return True                    # 类型都查不到，宁可报出来让人看一眼
    t = int(ci.get('type') or 0)
    if t & 0x4:                        # TYPE_TRAP
        return True
    if (t & 0x2) and (t & 0x10000):    # TYPE_SPELL | TYPE_QUICKPLAY
        return True
    return False


def choose_idle(parsed, state, summon_pri=None, set_pri=None, activate_pri=None,
                allow_battle=True, allow_end=True, allow_unknown=True,
                skill_key=None):
    """主阶段 1/2 的统一决策。返回应答字节，None = 交回调用方处理。

    决策顺序（与之前三份 _idle 的最大差别是第 2、3 步的守备守卫）：

      1. 通招。挑优先级最高（没给表就挑打点最高）的怪；
         若"打不过且无召唤效果"→ 改判为盖放守备。
      2. 盖放守备。对手场上有压制、我方打不过，且手里有可盖的怪 → 盖下去。
      3. 发动魔陷。逐条过 activate_is_bad 闸门；不合法就跳过，不会空炸。
      4. 盖放后场。自己后场已满 5 张就不盖（服务器会拒，白跑一趟）。
      5. 特殊召唤。
      6. 进战阶 / 结束。

    allow_unknown（2026-10-24 新增，默认 True = 生产行为）
      优先级表是「手写重点怪清单」，**不是全卡组白名单**。看表的两种写法：
        · 表里显式写 0  → 明确的「别主动通招」（如 D.D.乌鸦 24508238）
        · 表里没有这条  → 这张表没覆盖到（六武众 15 张怪里有 4 张在表外：
                          斩次 1800 / 矢一 1300 / 隐退者 x2）
      旧逻辑把这两种当成一回事，只要表内一张都不匹配就 cand=None
      ⇒ **整整一个回合不通招、直接空过**。离线一直测不出来，因为
      tactics_port 的 `--pri-fill atk` 会先把表外怪按打点补录进表。
      allow_unknown=False 用于离线复现旧行为（`--pri-fill none`），做 A/B。
    """
    g = parsed['groups']
    b = B.Board(state)
    # "对手有压力" 要算上里侧未知卡：只看明卡会把"盖了两只守备怪"当成空场
    has_opp_pressure = b.has_opp_pressure()

    # ---- 0) 前置魔陷：通招之前先摆（门/团结/场地/检索/复活）----
    # 这些卡的价值全在"早一步"：六武之门和团结都要靠"之后每一次召唤"
    # 攒指示物，晚摆一回合就少一回合的收益；增援/狼烟改变手牌，先发才能
    # 用检索到的怪来通招。卡片说明写在 card_notes/，这里只按 order 分流。
    pre = _pick_activate(g, b, parsed, activate_pri, skill_key, 'pre')
    if pre is not None:
        return pre

    # ---- 1) 通招 / 盖放守备 ----
    # 🔴 手坑不进通招候选。它站到场上毫无场值，还把唯一的一次干扰废掉。
    #    卡组战术包已经把它排到最后一位，但"最后一位"在手里只有它时
    #    照出 —— D24 实测 51 局通招了 36 次遮蒙者，全走这条。
    _summ = [c for c in g['Summon'] if not is_fodder_handtrap(c['id'])]
    _setm = [c for c in g['SetMonster'] if not is_fodder_handtrap(c['id'])]
    if _summ:
        cand = None
        if summon_pri:
            best = None
            unknown = []          # 表里没记录的怪 = 表没覆盖，不等于「别召」
            for c in _summ:
                if c['id'] in summon_pri:
                    pri = summon_pri[c['id']]
                    if pri and (best is None or pri > best[0]):
                        best = (pri, c)
                else:
                    unknown.append(c)
            cand = best[1] if best else None
            if cand is None and unknown and allow_unknown:
                # 表内一个可出的都没有，但手里有表外怪 ⇒ 按打点出一只，
                # 别整回合空过（空场会让对手全部怪直接攻击）。
                # 显式 pri=0 的（手坑）不会被选到，它们不在 unknown 里。
                cand = max(unknown, key=_atk_of)
        else:
            # 没给优先级表（generic）：挑打点最高的，但下面仍会过"打不过"闸门
            cand = max(_summ, key=_atk_of)

        if cand is not None:
            # 🤖 智能参谋（可选，默认关）：手里有 2 只以上可通招的怪、打点又
            #    接近时，问一句"招哪只"。**只改"招哪只"，不改"招不招"** ——
            #    选完照样要过下面的 should_set_monster 和自残闸门，
            #    所以它最多是把 A 换成 B，不可能凭空多出一个动作。
            _alt = _llm_pick('summon', _summ, state,
                             # score 必须**编码规则层的真实偏好**：先看卡组表的
                             # 通招优先级，同优先级才比打点。只给打点的话
                             # "王虎 1700 vs 雷王 1900" 会被当成打平（确实接近），
                             # 但"三眼 1000 vs 雷王 1900"也才 0.53 —— 全凭运气。
                             score_of=lambda c, cid:
                             (summon_pri or {}).get(cid, 0) * 1000 + _atk_of(c))
            if _alt is not None and _alt != int(cand['id']):
                for c in _summ:
                    if int(c['id']) == _alt:
                        audit.record('llm_applied', turn=b.turn, slot='summon',
                                     cid=_alt, name=B.name(_alt),
                                     was=B.name(cand['id']))
                        cand = c
                        break
            set_ids = {c['id'] for c in g['SetMonster']}
            can_set = cand['id'] in set_ids
            if should_set_monster(cand['id'], b, can_set):
                # 盖放守备：同一张卡在 SetMonster 组里的 index 才是对的
                for c in g['SetMonster']:
                    if c['id'] == cand['id']:
                        STAT['set_monster'] += 1
                        audit.record('blk_summon_suicide', turn=b.turn,
                                     cid=int(c['id']),
                                     name=B.name(c['id']), atk=B.atk(c['id']),
                                     threat=b.opp_threat(), my_n=len(b.my_monsters()))
                        return P.enc_idle(c['index'], P.IDLE['SetMonster'])
            suicide = summon_is_suicide(cand['id'], b)
            worth = (has_flag(cand['id'], F_SUMMON_FX) or B.is_tuner(cand['id']))
            if worth or not suicide or can_set:
                #  有召唤成功效果 / 是调整怪 → 通招搏展开（卡组的核心动点）
                #  打得过                    → 正常通招
                #  打不过但能盖              → 上面已处理，走到这里是"能盖但不该盖"
                return P.enc_idle(cand['index'], P.IDLE['Summon'])
            if not b.my_monsters():
                # 🔴 空场宁可通招一个打不过的怪，也不能什么都不做：
                #    空场 = 对手所有怪都能直接攻击，掉的血比丢一只怪多得多。
                #    （实测踩过：1800 的辉斩对 1900 的雷王，判成"不召"反而更亏）
                return P.enc_idle(cand['index'], P.IDLE['Summon'])
            # 场上有怪能挡、这怪打不过、没效果、又不能盖 → 留着当素材/祭品
            STAT['skip_summon'] += 1

    # ---- 2) 不打算通招时，仍可盖放一只怪（空场挨打不如有个守备）----
    if _setm and has_opp_pressure:
        # 只在"我方场上没有怪兽"时才补一个守备，避免无意义铺场
        if not b.my_monsters():
            # 🔴 以前直接取 `g['SetMonster'][0]` —— 列表第一只，
            #    也就是**手牌顺序**，和"该盖谁"毫无关系。这就是
            #    "哪里亮了点哪里"：结果是把 1800 攻的打手盖下去当 800 防的墙。
            #    现在按"最适合当墙"挑：守备力高、攻击力低、有反转效果更好。
            cands = _setm
            pick = (_pick_set_monster(cands) if _PICK_SET else cands[0])
            return P.enc_idle(pick['index'], P.IDLE['SetMonster'])

    # ---- 2.5) 把能打的怪翻回攻击表示 ----
    # 🔴 这一步以前根本不存在：tactics.py 里 Repos 出现过 **0 次**。
    #    后果是上回合盖下去的怪（或被对手月之书盖掉的）永远盖着，
    #    白占一个怪兽区、永远打不了人 —— 用户肉眼一眼就看到。
    #    实测 18 局六武众：624 次主阶段有怪可翻，实际翻了 0 次。
    if _TU.flag('YGO_REPOS'):
        rep = pick_repos(g, state, b)
        if rep is not None:
            idx, cid = rep
            STAT['repos'] = STAT.get('repos', 0) + 1
            audit.record('idle_repos', turn=b.turn, cid=int(cid),
                         name=B.name(cid), atk=B.atk(cid),
                         threat=b.opp_threat())
            return P.enc_idle(idx, P.IDLE['Repos'])

    # ---- 3) 发动魔陷（带自残闸门 + 卡说明的条件/多效果取舍）----
    post = _pick_activate(g, b, parsed, activate_pri, skill_key, 'post')
    if post is not None:
        return post

    # ---- 4) 盖放后场（后场满了就别盖）----
    if g['SetSpell']:
        if len(b.my_szone()) < 5:
            # 先把「白名单里允许盖」的候选全收出来，再挑 —— 原来是一边扫一边
            # 取 max，拆成两步是为了让智能参谋能看见完整候选表（否则它只能
            # 在规则层的结论上签字，问不问都一样）。
            _setp = []
            for c in g['SetSpell']:
                pri = (set_pri or {}).get(c['id'], 4 if not set_pri else 0)
                if pri:
                    _setp.append((pri, c))
            best_set = max(_setp, key=lambda t: t[0]) if _setp else None
            if best_set is not None:
                # 🤖 智能参谋（默认关）：2 张以上可盖时问一句盖哪张。
                _alt = _llm_pick('set', [c for _p, c in _setp], state,
                                 why_of=lambda c, cid: '规则层优先级 %s'
                                 % (set_pri or {}).get(cid, 4),
                                 score_of=lambda c, cid: (set_pri or {}).get(cid, 4))
                if _alt is not None and _alt != int(best_set[1]['id']):
                    for _p, c in _setp:
                        if int(c['id']) == _alt:
                            audit.record('llm_applied', turn=b.turn, slot='set',
                                         cid=_alt, name=B.name(_alt),
                                         was=B.name(best_set[1]['id']))
                            best_set = (_p, c)
                            break
            if best_set:
                # 🎯 2026-10-30：这一步以前**完全不写审计**。后果是
                #    "大宇宙一直不盖"这种故障在日志里一个字都没有，
                #    只能靠读代码猜（用户报的四个问题里三个都是这种静默）。
                audit.record('idle_set', turn=b.turn, cid=int(best_set[1]['id']),
                             name=B.name(best_set[1]['id']), pri=best_set[0],
                             n=len(g['SetSpell']))
                return P.enc_idle(best_set[1]['index'], P.IDLE['SetSpell'])
            # 候选非空、却一张都没配上优先级 ⇒ 白名单漏了那张**该盖**的卡。
            # 这条审计是"下次再有人问某张陷阱为什么一直不盖"的直接答案。
            # ⚠️ 只报「陷阱 / 速攻魔法」：通常魔法（黑洞/死者苏生/强欲壶）
            #    本来就不该盖 —— 盖下去要等下一回合才能翻开发动，等于白废
            #    一张，它们走 Activate 组。不排除的话这条审计 47 次里全是
            #    黑洞，真正的漏配反而被淹掉。
            _orph = [c for c in g['SetSpell'] if _worth_setting(c['id'])]
            if _orph:
                audit.record('idle_set_orphan', turn=b.turn,
                             ids=[int(c['id']) for c in _orph][:6],
                             names=[B.name(c['id']) for c in _orph][:6])

    # ---- 5) 特殊召唤 ----
    if g['SpSummon']:
        # 🔴 剧本点名的终端优先（六武众：紫炎）。这是**只改"选哪一个"**，
        #    不改步骤顺序 —— 通招/发魔陷仍然排在特召前面。
        #    偏好由 combos.ScriptedSkill 写进 parsed['_spsummon_prefer']；
        #    没有剧本的层读不到 ⇒ 原样取第一个（行为与改动前完全一致）。
        pref = parsed.get('_spsummon_prefer') or ()
        if pref:
            ids = set(int(c['id']) for c in g['SpSummon'])
            for want in pref:
                if int(want) not in ids:
                    continue
                for c in g['SpSummon']:
                    if int(c['id']) == int(want):
                        audit.record('prefer_terminal', turn=b.turn,
                                     cid=int(want), name=B.name(want),
                                     n=len(g['SpSummon']))
                        return P.enc_idle(c['index'], P.IDLE['SpSummon'])
        # 🔴 有多个可选时**不能拿引擎排第一的那只**：那顺序和"该出谁"无关。
        #    用户实测到的就是这一条 —— 对手站着 2500，候选里有 2500 的
        #    No.39 和 1900 的蟑蠊，结果出了蟑蠊。现在按 `_my_pick_score`
        #    （价值 + 补缺口 + 打点需求）挑；没有剧本点名终端时才会走到这里。
        #
        # ⚠️ **范围故意收得很窄**：只有"对手站着我方打不过的怪，且候选里
        #    确实有够得着的"才改选。其余一律维持引擎顺序 —— 否则会拿
        #    "角色档位"去挑一只低攻打点（阴鬼 200 攻那种），把出终端的机会
        #    换成一张展开件，那是另一个方向的蠢。
        if _SP_PICK and _fix_on(skill_key) and len(g['SpSummon']) > 1:
            first = g['SpSummon'][0]
            # 只在"引擎排第一那只**够不着**"时才动手 —— 它够得着就说明这次
            # 选择没有"打不过"的问题，原样放行，别用价值模型去改它。
            if _atk_demand_bonus(first['id'], b, skill_key) <= 0:
                reach = [c for c in g['SpSummon'][1:]
                         if _atk_demand_bonus(c['id'], b, skill_key) > 0]
                if reach:
                    best = max(reach,
                               key=lambda c: _my_pick_score(c, b, skill_key))
                    audit.record('pick_spsummon_value', turn=b.turn,
                                 cid=int(best['id']), name=B.name(best['id']),
                                 n=len(g['SpSummon']), reach=len(reach),
                                 first=B.name(first['id']))
                    return P.enc_idle(best['index'], P.IDLE['SpSummon'])
        return P.enc_idle(g['SpSummon'][0]['index'], P.IDLE['SpSummon'])

    # ---- 6) 战阶 / 结束 ----
    # 走到这里说明既没通招、没盖怪、没发动、没盖后场、没特召。
    # 只在**对手场上有压力**时才算是失误：空场对空场不站怪并不亏
    # （真局审计第一次就抓到 2 条假阳性，手里只有 D.D.乌鸦这种手坑，
    #   对手也是空场 —— 手坑本来就不该通招出去）。
    # 压力含里侧未知卡：对手盖了两只守备怪时，我方空场不站怪就是挨打。
    if g['Summon'] and not b.my_monsters() and b.has_opp_pressure():
        audit.record('miss_idle_empty', turn=b.turn,
                     hand=[B.name(c['id']) for c in g['Summon'][:5]],
                     opps=len(b.opp_monsters()), hidden=b.opp_hidden())
    if allow_battle and parsed['can_battle']:
        return P.enc_idle(0, P.IDLE['ToBattle'])
    if allow_end and parsed['can_end']:
        return P.enc_idle(0, P.IDLE['ToEnd'])
    return None


def _probe_hidden(atk_list, b, state, hidden=0, where='only_hidden'):
    """对手有**算不出打点**的怪（里侧 cid=0 / 卡库查不到）时，够高就试探一手。

    返回应答字节，None = 不试探。

    🔴 为什么值得试探：里侧盖怪几乎都是**守备表示**。攻击力 > 守备力时
       直接破坏它；攻击力 < 守备力时只吃差值反伤、**自己的怪不会死**
       （规则：攻击守备表示怪兽时攻击方不受战斗破坏）。所以这一拳的
       最坏结果是一点 LP，最好结果是白拆一只盖怪 —— 而"一只都不打"
       等于把整个战阶送掉（旧行为实测 11 次/局）。
    阈值见 `YGO_ATTACK_UNKNOWN_MIN_ATK`（默认 1800）与 `..._MIN_LP`（2000）。

    `where` 只进审计，用来区分两种调用点：
      · `only_hidden` —— 对手场上**只有**算不出打点的怪（原行为）
      · `beside`      —— 对手有表侧怪但**一只都打不过**，旁边还有里侧怪
                        （2026-10-30 用户报「雷王不打背面表示的怪兽」）
    """
    if not atk_list:
        return None
    cand = max(atk_list, key=_atk_of)
    a = _atk_of(cand)
    lp = b.my_lp()
    if not (_ATTACK_UNKNOWN and a >= _UNKNOWN_MIN_ATK and lp > _UNKNOWN_MIN_LP):
        STAT['battle_unknown'] += 1
        audit.record('blk_attack_blind', turn=b.turn, opps=b.opp_monsters(),
                     threat=b.opp_threat(), hidden=hidden, where=where,
                     mz0=(state or {}).get('p0', {}).get('mzone'),
                     mz1=(state or {}).get('p1', {}).get('mzone'),
                     seat=(state or {}).get('mySeat'),
                     atk_list=[(c['id'], B.atk(c['id'])) for c in atk_list])
        return None
    try:
        audit.record('attack_unknown', turn=b.turn, cid=int(cand['id']),
                     name=B.name(cand['id']), atk=a, lp=lp, hidden=hidden,
                     where=where,
                     mz1=(state or {}).get('p1', {}).get('mzone'))
    except Exception:
        pass
    _remember_attacker(b.turn, cand['id'])
    return P.enc_battle(cand['index'], P.BATTLE['Attack'])


def choose_battle(parsed, state):
    """战斗阶段决策：**只派打得过的怪去打，打不过一只都不派**。

    🔴 自杀式攻击（拿 800 攻的怪撞 2500 攻的怪）的四种来源，逐个堵死：

      1. 只看攻击力、不看守备力
         对手的墙怪 500/2400，我方 1800 打上去打不掉、还反吃 600 LP。
         以前 `can_attack` 拿 1800 比对手的 500 ⇒ 判定"打得过"。
         → 改成比 `opp_threat()`（每只取 max(ATK,DEF) 再取最大）。

      2. 本地 state 说"对手空场"就无脑打
         座位搞反 / 区域没刷新 / 卡号查不到时都会得到空场假象。
         → 只有服务器明确给出 `direct`（真的可以直击）才走直击分支；
           否则一律按"对手有怪"处理，逐个过攻击力闸门。

      3. 攻击力来自卡面原始值，不含场上增减益
         对手装备 +1000 时仍按原值算 ⇒ 低估。这是**协议层的已知缺口**
         （duel_state 不解析 MSG_UPDATE_CARD），只能保守处理：
         闸门改成严格大于，且任何一只算不出打点就整轮放弃进攻。

      4. 打不过还去开战阶魔陷硬凑
         以前 `activable` 不管局面就发。现在只要本回合不能安全攻击、
         也不存在斩杀，就直接收手（ToEnd / ToMain2），不乱开战阶卡。
    """
    b = B.Board(state)
    atk_list = parsed['attackable']

    # 🎯 安全地带 + 猎鹰（用户 2026-10-30 规则③）：**优先发动，再派猎鹰**。
    #    ① `battle_activate`：战斗阶段 activable 里有安全地带、猎鹰在场没被
    #       技能抽取无效、对手有表侧攻表怪 ⇒ 立刻发动（排在一切攻击之前）。
    #    ② `falcon_attack`：安全地带已经指向对手怪兽 ⇒ 必须派猎鹰去打，
    #       让它在攻击宣言的强制代价里把那张安全地带弹回手（→ 破坏目标）。
    #       这一拳往往"打不过"对面（正因为强才被点名），绝不能交给下面
    #       「只派打得过的怪」那道闸门。
    _r = _SZ.battle_activate(parsed, b, state)
    if _r is not None:
        return _r
    _r = _SZ.falcon_attack(parsed, b, state)
    if _r is not None:
        return _r
    # 猎鹰的攻击代价是**强制**弹自己场上一张卡（c82199284.lua 的
    # EFFECT_ATTACK_COST）：没有"指向对手的安全地带"可弹时，把它从候选里
    # 剔掉，免得每打一拳就白丢一张卡。
    atk_list = _SZ.filter_attackable(atk_list, b)

    if atk_list:
        # ---- 1. 真·直击：只信服务器给的 direct 标记 ----
        direct = [c for c in atk_list if c.get('direct')]
        if direct:
            # 用户举例 4：对手空场时**由低到高**依次攻击。
            # 理由不是伤害计算（顺序和总伤害无关），而是"探雷"：
            # 对手的空场往往还盖着次元幽闭/魔法筒这类**只处理一只攻击者**的
            # 卡。先派最弱的那只去踩，损失最小；最贵的打手留到最后，
            # 等对面把坑交完了再打满。反过来（先上最大只）则是替对面
            # 挑了个最优的坑对象。
            # 🔴 只改顺序，不改"打不打"—— 直击本身就是赚的，全都打。
            if _DIRECT_LOW_FIRST:
                best = min(direct, key=_atk_of)
                STAT['battle_low_first'] = STAT.get('battle_low_first', 0) + 1
            else:
                best = max(direct, key=_atk_of)
            return P.enc_battle(best['index'], P.BATTLE['Attack'])

        # ---- 2. 必须打破对手的怪：**逐只配对** ----
        # 🔴 2026-10-30 用户报「紫炎攻击力已经比对面高了，却还不攻击」。
        #    旧实现拿 `opp_threat()`（**全场最大** max(ATK,DEF)）当统一门槛：
        #    只要对手场上有一只啃不动的墙，**全场谁都不许出手** ——
        #    紫炎 2500 面对「1900 的雷王 + 2600 守备的墙」会一只都不打，
        #    可打死那只 1900 明明是白赚。
        #    改成逐只配对：能打过**任意一只**就派最高攻的出去。
        opps = b.opp_monsters()
        hidden = b.opp_hidden()
        threats = []
        for o in opps:
            _oa, _od = B.atk(o), B.defence(o)
            _ov = max([x for x in (_oa, _od) if x is not None] or [0])
            if _ov > 0:
                threats.append(int(_ov))
        if threats:
            best = None
            for c in atk_list:
                a = B.atk(c['id'])
                if a is None:
                    STAT['battle_unknown'] += 1
                    continue
                # 🔴 2026-10-30：`>` 改成 `>=`。
                #    原来同攻（雷王 1900 撞对手 1900）也算"打不过"⇒ 一只都不打。
                #    可同攻打出去的结果只有两种，**都不亏**：
                #      · 对手攻击表示 → 双杀，用雷王换掉对面一只 1900 打手；
                #      · 对手守备表示 → 攻守相等，双方都不破坏、也没有伤害
                #        （规则如此），只是这一拳没收益。
                #    而"不出去"是确定的损失：整个战阶空过，对手下回合照样打过来。
                #    `YGO_ATK_TIE=0` 可退回旧行为（严格的 `>`），做单边 A/B。
                if not any((a >= t) if _ATK_TIE else (a > t) for t in threats):
                    # 一只都打不过（含"打不穿守备"）⇒ 这只怪不出手
                    STAT['battle_blocked'] += 1
                    if STAT['suicide_ids'] is None:
                        from collections import Counter
                        STAT['suicide_ids'] = Counter()
                    STAT['suicide_ids'][int(c['id'])] += 1
                    audit.record('blk_attack_suicide', turn=b.turn, cid=int(c['id']),
                                 name=B.name(c['id']), atk=a, threat=max(threats),
                                 min_threat=min(threats))
                    continue
                if best is None or a > best[0]:
                    best = (a, c)
            if best is not None:
                if _DBG_BATTLE and _dbg_n[0] < 40:
                    _dbg_n[0] += 1
                    print('[battle-ok] atk=%d threats=%s opps=%s attacker=%s'
                          % (best[0], threats, opps, best[1]['id']), flush=True)
                _remember_attacker(b.turn, best[1]['id'])
                return P.enc_battle(best[1]['index'], P.BATTLE['Attack'])
            # 🔴 2026-10-30（用户报「雷王召唤的那回合不攻击对面里侧怪兽」）：
            #    表侧怪**一只都打不过**，可对手场上还盖着里侧怪 ——
            #    上面的循环只拿表侧威胁做门槛，里侧怪连一次机会都没有，
            #    于是整个战阶一只都不出手。里侧怪打点未知、多半是守备表示，
            #    够高就该试探一手（最坏只吃反伤、不死怪）。
            #    只在 `best is None` 时兜底，绝不抢"有打得过的表侧怪"的路。
            if hidden and _ATK_BESIDE:
                _r = _probe_hidden(atk_list, b, state, hidden=hidden, where='beside')
                if _r is not None:
                    return _r
        elif hidden or opps:
            # 对手的怪**算不出打点**：要么是里侧未知（cid=0），要么卡库查不到。
            # 旧行为是一只都不打 —— 等于把战阶白送（实测 11 次/局）。
            # 里侧几乎都是守备表示：打不过只吃反伤，怪不会死，所以够高就试一手。
            # 具体判据与审计都在 `_probe_hidden()`（上面 `beside` 那条也用同一个）。
            _r = _probe_hidden(atk_list, b, state, hidden=hidden, where='only_hidden')
            if _r is not None:
                return _r
            if _DBG_BATTLE and _dbg_n[0] < 12:
                _dbg_n[0] += 1
                _st = state or {}
                print('[battle-dbg] mySeat=%s p0m=%s p1m=%s opps=%s hidden=%s atklist=%s'
                      % (_st.get('mySeat'), (_st.get('p0') or {}).get('mzone'),
                         (_st.get('p1') or {}).get('mzone'), opps, hidden,
                         [(c['id'], B.atk(c['id'])) for c in atk_list]), flush=True)
        else:
            # 真·算不出来：服务器没给 `direct`，本地又看不见任何对手的卡。
            # 这是"状态重建和服务器不一致"—— 看不见对手场面时绝不出手，
            # 那正是自杀式攻击的入口。
            STAT['battle_unknown'] += 1
            audit.record('blk_attack_blind', turn=b.turn, opps=opps,
                         threat=b.opp_threat(), hidden=hidden,
                         mz0=(state or {}).get('p0', {}).get('mzone'),
                         mz1=(state or {}).get('p1', {}).get('mzone'),
                         seat=(state or {}).get('mySeat'),
                         atk_list=[(c['id'], B.atk(c['id'])) for c in atk_list])
            if _DBG_BATTLE and _dbg_n[0] < 12:
                _dbg_n[0] += 1
                _st = state or {}
                print('[battle-dbg] mySeat=%s p0m=%s p1m=%s opps=%s hidden=%s atklist=%s'
                      % (_st.get('mySeat'), (_st.get('p0') or {}).get('mzone'),
                         (_st.get('p1') or {}).get('mzone'), opps, hidden,
                         [(c['id'], B.atk(c['id'])) for c in atk_list]), flush=True)

    # 🔴 安全地带不能走"战阶随便开一张"这条兜底：它的三个窗口由
    #    `battle_activate` 专门判定，走到这里说明窗口不成立（对面全是守备/
    #    猎鹰不在/被技能抽取无效），再开就是白扔。
    _act = [c for c in parsed['activable']
            if int(c.get('id') or 0) != _SZ.SAFE]
    if _act:
        return P.enc_battle(_act[0]['index'], P.BATTLE['Activate'])
    if parsed['can_main2']:
        return P.enc_battle(0, P.BATTLE['ToMain2'])
    return P.enc_battle(0, P.BATTLE['ToEnd'])


_FIELD_LOCS = (0x04, 0x08)      # 怪兽区 / 魔法·陷阱区


def _all_on_field(cards):
    """候选是不是**全部**在场上（怪兽区/魔陷区）？

    🔴 这条判据把「选目标」和「选自己的卡」彻底分开，实测必须分开：
       真局 20 盘里 `blk_tgt_self_only` 触发 151 次，其中绝大多数是
       **卡组检索**（狼烟/增援/阴鬼特召，候选 7 张全是自己的六武众）——
       在这里拦一下等于让 AI 不会检索。后来统计：候选张数 7 的有 89 次。
       只有"候选全在场上"才谈得上"选择 = 炸自己的场 / 把自己的怪当成本"。

    loc 缺失（老报文/解析失败）时返回 False：不确定就不插手。
    """
    locs = [c.get('loc') for c in cards]
    if not locs or any(l is None for l in locs):
        return False
    try:
        return all(int(l) in _FIELD_LOCS for l in locs)
    except (TypeError, ValueError):
        return False


def _synchro_material_pick(cards, state, skill_key, mn, mx):
    """同调/超量时"选哪几只当素材"。返回 (indices, 说明) 或 None。

    🔴🔴 为什么必须单独写（2026-10-30 用户报"六武众学不会出紫炎"）：
    引擎在同调时会问「选哪几只怪兽作为素材」，候选是**我方场上的怪兽**。
    这条消息以前落进 `choose_targets` 的「候选全在场上」分支，按
    `_own_throwaway_key`（**最没价值优先**）排序 —— 那套排序是为
    "炸自己的场/拿自己的怪当成本"设计的，对同调**方向正好相反**。

    实测（600 局日志，同调紫炎那一步之后）：紧跟着 68 次
    `blk_tgt_self_only`，候选名是「六武众的影武者」—— 影武者是整套牌
    **唯一的调整怪**，紫炎的卡面要求「战士族调整 ＋ 调整以外的六武众怪兽」，
    它在"最没价值"排序里属于该扔的 ⇒ **素材选错，紫炎直接白发**。

    正确口径：**选能凑出终端的那几只**。`FEAS.can_make(终端, 素材组合)`
    正好会验等级和（3+2=5 出紫炎；3+4=7 出不了）。

    只在「候选全是自己场上的怪兽」且「额外卡组里有终端」时才插手；
    凑不出终端就返回 None，交回原来的排序（宁可老行为，也别乱选）。

    返回 None 的三种情况（都不是错，是"这一手不该由我定"）：
      · 额外卡组里没有终端（state 里没有 extra）
      · 没有任何素材组合能凑出终端（本来就出不来，选谁都一样）
      · 引擎要的数量和素材数对不上（mn/mx 与组合大小不兼容）
    """
    if not cards or not FEAS.enabled_for(skill_key):
        return None
    # 🔴🔴 候选必须全是**我方场上的怪兽**（同调素材只能是我方场上的怪）。
    #    ⚠️ 别漏了归属判据：引擎在**对手回合**也会问 SelectCard（对手在
    #    选自己的素材），候选里全是**对手的**怪兽 —— 实测 12 局里 14 次
    #    `pick_synchro_material` 有 5 次选的是**对手的牌**
    #    （硬邦邦岩铁/神圣球体/敌方六武众）。那是给对手算的终端，
    #    跟我方要出紫炎毫无关系。
    my = (state or {}).get('mySeat')
    ids = []
    for c in cards:
        try:
            cid = int(c.get('id'))
        except (TypeError, ValueError):
            return None
        if not B.is_monster(cid):
            return None
        if not FEAS.usable_as_material(cid):
            return None
        # 归属：用 `owner_of`（和"不炸自己"同一套判据：`con & 1 == my & 1`）。
        # `mySeat` 拿不到时（老 state / 解析失败）**保守退出** ——
        # 宁可交回旧排序，也不能拿对手的怪当自己的素材算终端。
        if my is None:
            return None
        if owner_of(c, state) != 'me':
            return None
        ids.append(cid)
    if not ids:
        return None

    terms = FEAS.terminals(state)
    if not terms:
        return None

    need = min(max(int(mn or 1), 1), int(mx or len(cards)), len(cards))
    if need < 1:
        return None

    # 逐个终端试：找出"能凑出它"的素材组合
    import itertools
    best = None
    for t in terms:
        try:
            lvl = B.level(t)
        except Exception:
            lvl = 0
        for r in (2, 3, 4):
            if r > len(ids):
                break
            if need != r:
                continue          # 引擎要的数量 = 素材数，对不上就跳过
            for combo in itertools.combinations(range(len(ids)), r):
                pcs = [{'id': ids[i], 'tuner': B.is_tuner(ids[i]),
                        'level': B.level(ids[i]), 'zone': 'mzone'}
                       for i in combo]
                try:
                    ok = FEAS.can_make(t, pcs)
                except Exception:
                    ok = False
                if not ok:
                    continue
                # 同一终端可能有多种凑法：偏好**等级和刚好等于**、且调整怪在里面的
                score = (1 if any(p['tuner'] for p in pcs) else 0,
                         sum(p['level'] or 0 for p in pcs))
                if best is None or score > best[0]:
                    best = (score, t, combo)
            if best is not None:
                break       # r 从小到大，先找到最简的
        if best is not None:
            break           # 终端按额外卡组顺序，先找到的第一个
    if best is None:
        return None
    _score, term, combo = best
    idxs = [cards[i]['index'] for i in combo]
    why = '%s ← %s' % (B.name(term),
                       ' + '.join(B.name(ids[i]) for i in combo))
    return idxs, why


def _own_throwaway_key(c, state=None, skill_key=None):
    """候选清一色是我方时，先扔哪张：越没价值越先扔。

    只在"不能取消、必须选"的强制成本里用（解放自己、把自己场上 1 张
    卡当素材…）。排序口径和 `_tribute_key` 一致 —— 通常怪/无效果先走，
    同档内攻击力低的先走；魔陷没有攻击力，统一排在怪兽后面（后场一般
    比站场怪便宜，但比"能特召的效果怪"贵，所以夹在中间）。

    ⚠️ 绝不返回 None/抛异常：宁可排序结果不理想，也不能让决策崩掉
       （崩了就等于这一步不回包，服务器直接判非法）。
    """
    cid = c.get('id')
    try:
        a = B.atk(cid)
    except Exception:
        a = None
    cost = 0.0
    if _SAC_COST:
        try:
            cost = float(CV.sacrifice_cost(cid) or 0.0)
        except Exception:
            cost = 0.0
    if a is None:                      # 魔法·陷阱 / 未知 → 夹在中间
        return (1, round(cost, 1), 0)
    txt = B.desc(cid) or ''
    tier = 0
    if txt:
        tier = 1                       # 果有果文字 ⇒ 有效果
        if '调整' in txt:
            tier = 2                   # 调整怪 = 同调素材，最不该扔
    # 🔴 P2：同 `_tribute_key` —— 拿走它就没有终端可做了，排到最贵一档。
    if FEAS.key_piece(cid, state, skill_key):
        tier += 3
    return (tier, round(cost, 1), int(a))


# =====================================================================
# D2. 我方候选的取舍方向（检索拿什么 / 成本丢什么）
#
# 🔴 为什么必须由**提示码**定方向，而不是一律"挑价值最高的"：
#    同一个 SelectCard 在两种语义下方向正好相反 ——
#      引擎说「加入手卡」(506)：这是我方收益 ⇒ 该挑**最有用**的那张
#      引擎说「丢弃」(501)   ：这是我方成本 ⇒ 该挑**最没用**的那张
#    一律取高分，丢手卡时会把核心展开件先扔掉；一律取低分，检索时
#    永远拿到一张杂鱼。真局 trace 实证（logs/tuner/iter1，96 次带候选
#    的 SelectCard）：88 次直接取了候选里的第一张，命中卡平均价值
#    2.69 分，而候选最高平均 3.26 分 —— 就是在按引擎给的顺序拿。
#
# 🔴 只在**候选全是我方**且提示码给出明确方向时才插手：
#    · 候选里有对手的卡 → 上面那套"对手优先"的排序更权威，别覆盖
#    · 候选全在场上 → 由 `_own_throwaway_key` 负责（那是"把自己的场
#      当成本"，与"从卡组拿牌"不是一回事）
#    · 提示码没覆盖（514 表侧/515 里侧/549 攻击对象…）→ 维持原序，
#      宁可不动，也不许按分数瞎猜一个语义
#
# 500 解放 / 501 丢弃 / 502 破坏 / 503 除外 / 504 送墓 / 505 回手 /
# 507 回卡组  = 成本侧（这些东西离开我方，越便宜越好）
# 506 加手 / 508 召唤 / 509 特召            = 收益侧（这些进入我方，越值越好）
_HINT_COST = frozenset((500, 501, 502, 503, 504, 505, 507))
_HINT_GAIN = frozenset((506, 508, 509))

# 开关与其它守卫一致：默认生效，`YGO_SEARCH_VALUE=0` 退回"按引擎顺序"。
# 另外 `YGO_VALUE=0` 时 `CV.value` 恒为 0 ⇒ 排序退化成稳定排序 = 旧行为，
# 所以这两把开关任意一把关掉都能干净回退。
_SEARCH_VALUE = _TU.flag('YGO_SEARCH_VALUE')


def _hint_dir(hint):
    """提示码指示的取舍方向：+1 越值越好 / -1 越便宜越好 / 0 不表态。"""
    try:
        h = int(hint or 0)
    except (TypeError, ValueError):
        return 0
    if h in _HINT_GAIN:
        return 1
    if h in _HINT_COST:
        return -1
    return 0


def _board_gap_bonus(cid, b):
    """这张卡**现在**能不能补上盘面的缺口。最多 +1.4 分。

    🔴 上限必须小：`card_value` 的档位差是 0.5 起步，补正一旦超过 1.5 就会
       用"局面"推翻"角色"（把 boss 判得比 engine 还低），那是另一套尺子。
       这里只做微调，语义是"同档之间先拿更对症的那张"。

    两条判据都只信 Board 能给的事实，查不到就当没意见：
      · 我方空场 → 能站住的怪（ATK>=800）优先。空场时检索一张需要配合的
        魔法，往往这一回合还是挨打；先站住才有下一步。
      · 对手有压制 → 解场/打断类优先（对手站着打点，我方先拿坑比先拿
        展开件更能止血）。`opp_threat()` 为 None（算不出）时按"没意见"。
    """
    bonus = 0.0
    try:
        if not b.my_monsters():
            a = B.atk(cid) or 0
            if B.is_monster(cid) and int(a) >= 800:
                bonus += 0.8
    except Exception:
        pass
    try:
        if b.opp_threat():
            if CV.role(cid) in ('interaction', 'removal'):
                bonus += 0.6
    except Exception:
        pass
    return bonus


def _my_pick_score(c, b, skill_key=None):
    """收益侧取舍分：价值 + 补缺口 + 打点需求。候选里的卡可能是 dict 也可能是裸卡号。"""
    try:
        cid = int(c.get('id') if isinstance(c, dict) else c)
    except (TypeError, ValueError):
        return 0.0
    return (CV.value(cid) + _board_gap_bonus(cid, b)
            + _atk_demand_bonus(cid, b, skill_key))


def _mirror_target_index(cards, state, skill_key=None):
    """「对手动哪张，我就动哪张」——把**刚发生的那一件**对应的候选选回来。

    两类，都由卡用法里的条件声明，不看候选特征去猜：
      ① `when.opp_act_targets`（D.D.乌鸦）—— 对手这次的效果指定了哪张
         （MSG_BECOME_TARGET=83），就选同一张。用户原话：「对方要用哪张
         我就除外哪张」。
      ② `when.opp_act_kind` / `opp_act_from`（效果遮蒙者）—— 刚发动效果的
         就是场上的那只怪（MSG_CHAINING=70 的卡号），要康的就是它本身，
         按威胁排序去挑别的怪等于康错人。

    只对**自己写了上面这些条件**的卡生效 —— 其它卡照旧按威胁/价值挑，
    行为一点不变（否则会动到月之书/缘/荒行那些已经调好的取舍）。

    返回候选下标；不适用返回 None。
    """
    st = state or {}
    cid = last_activate(st.get('turn'))
    if not cid:
        return None
    try:
        when = (card_notes.get(cid, skill_key) or {}).get('when') or {}
    except Exception:
        return None
    if not when:
        return None

    # ① 「对手指定了哪张，我就动哪张」——D.D.乌鸦
    #    从最近的一条往前找。三条都对齐才算同一张：
    #      · `con`（候选的服务器座位）== `seat`
    #      · `loc` / `seq` 完全相同
    #    卡号只在两边都知道时才比 —— 里侧的卡引擎给的是 0，比了就永远对不上。
    if 'opp_act_targets' in when:
        for t in reversed(st.get('lastTargets') or []):
            for i, c in enumerate(cards):
                if c.get('loc') != t.get('loc') or c.get('seq') != t.get('seq'):
                    continue
                if c.get('con') is None or t.get('seat') is None:
                    continue
                if (int(c['con']) & 1) != (int(t['seat']) & 1):
                    continue
                if t.get('id') and c.get('id') and int(t['id']) != int(c['id']):
                    continue
                return i

    # ② 「点刚发效果的那只怪」——效果遮蒙者
    #    条件里写的是"对方场上怪兽发怪兽效果"，那么要康的就是**那只怪本身**，
    #    按威胁排序去挑别的怪等于康错人。
    #    🔴 优先用 (区域, 位置) 定位，卡号只当兜底：实测 SelectCard 的候选
    #       里**卡号可能是 0**（乌鸦选墓地时整组 id=0），只按卡号找会全落空。
    if ('opp_act_kind' in when or 'opp_act_from' in when) \
            and st.get('lastChainSeat') == 1:
        code = st.get('lastChainCode')
        cloc, cseq = st.get('lastChainLoc'), st.get('lastChainSeq')
        for i, c in enumerate(cards):
            if owner_of(c, st) != 'opp':
                continue
            if cloc is not None and cseq is not None \
                    and c.get('loc') == cloc and c.get('seq') == cseq:
                return i
            try:
                if code and int(c.get('id') or 0) == int(code):
                    return i
            except (TypeError, ValueError):
                continue
    return None


def choose_targets(cards, state, mn, mx, cancelable, prefer='opp', hint=0,
                   skill_key=None):
    """目标选择：优先挑对手的卡，张数严格落在 [min, max]。

    归属判断优先用包里的 con 字段（精确）；拿不到才退回卡名判断。

    🔴 2026-10-25 真局：候选里**只有我方**的卡时，旧实现给全部打 0 分，
       稳定排序保持原序 ⇒ 永远选第一个。实测后果：链了旋风之后
       SelectCard 候选只有自家刚铺的荒行 → 炸自己。
       → 现在：**候选全在场上**且全是我方时，按"最没价值"挑，而不是
         稳定排序给出的第一张。

    ⚠️ 故意**只限场上**（`_all_on_field`），而且**不取消**：
       · 卡组/手卡/墓地/除外的候选是"检索·回收·特招·弃牌"，本来就该
         选自己的卡 —— 在那里拦一下就把检索废了（实测 20 盘误伤 89 次）。
       · `enc_cancel()` 也不行：没有提示码时，`choose_targets` 分不清
         "选自己的卡去破坏"和"选自己的怪来保护/装备"。取消后者等于
         白白丢掉一次发动（安全地带那种）。

    🔴 `hint`（引擎提示码）决定"我方候选"的取舍方向，见 D2 段头：
       506/508/509 → 越值越好（检索/召唤/特召），
       500/501/502/503/504/505/507 → 越便宜越好（成本）。
       没给 hint 或提示码不表态 → 完全维持旧行为（稳定排序 = 引擎顺序）。
    """
    if not cards:
        return P.enc_select_indices([])
    _ = prefer
    b = B.Board(state)
    take = min(max(mn, 1), mx, len(cards))
    # 🎯 安全地带：两种情况都必须由这张卡自己的规则来选 ——
    #    ① 刚发动它，引擎问"指定哪只怪兽"（522）：
    #       protect 窗口选我方权重最高、且**没被另一张保护过**的那只；
    #       opp 窗口选对手权重最高的那只（威胁度）。
    #    ② 猎鹰攻击宣言的强制代价（505）：必须弹**那张指向对手**的安全地带，
    #       弹别的 = 白弹（指向我方怪兽的那张一弹就把自己的怪炸了）。
    try:
        _r = _SZ.pick(cards, b, state, hint, take)
        if _r is not None:
            return P.enc_select_indices(_r)
    except Exception:
        pass
    # 🎯 **攻击目标**：引擎问"这一拳打谁"。只认紧跟攻击宣言的那一次
    #    （`_remember_attacker` 打的标记），用完即清。
    # 🔴 为什么必须单独处理：默认排序是「对手的卡里挑**威胁最大**的」，
    #    那是"该先解哪只"的口径；拿来当攻击目标就是让紫炎 2500 专挑对面
    #    3000 的大哥撞。这里改成「能打过的里面挑最硬的」，一只都打不过
    #    才挑最弱的减少反伤。
    _ba = _BATTLE_ATTACKER
    if _ba.get('turn') is not None and _ba.get('turn') != b.turn:
        _BATTLE_ATTACKER['turn'] = None
        _BATTLE_ATTACKER['cid'] = None
    if (take == 1 and _ba.get('turn') == b.turn and _ba.get('cid')
            and cards
            and all(B.is_monster(c.get('id') or 0) for c in cards)
            and all(owner_of(c, state) == 'opp' for c in cards)):
        _atk = B.atk(_ba['cid']) or 0
        _who = _ba['cid']
        _BATTLE_ATTACKER['turn'] = None
        _BATTLE_ATTACKER['cid'] = None
        if _atk > 0:
            _vals = []
            for c in cards:
                _cid = int(c.get('id') or 0)
                _a2, _d2 = B.atk(_cid), B.defence(_cid)
                _v = max([x for x in (_a2, _d2) if x is not None] or [0])
                _vals.append((int(_v), c))
            _hit = [t for t in _vals if _atk > t[0] > 0]
            if _hit:
                _pick = max(_hit, key=lambda t: t[0])
            else:
                _pick = min(_vals, key=lambda t: t[0])
            audit.record('pick_battle_target', turn=b.turn, hint=int(hint or 0),
                         attacker=B.name(_who), atk=_atk,
                         got=B.name(_pick[1].get('id') or 0), threat=_pick[0],
                         beatable=[t[0] for t in _vals], n=len(cards))
            return P.enc_select_indices([_pick[1]['index']])
    # 🎯 镜像目标（D.D.乌鸦）：先看"是不是刚发动的那张卡要选对象、
    #    而且对手刚刚指定过一张"。只有 1 张要选时才适用。
    if take == 1:
        _mir = _mirror_target_index(cards, state, skill_key)
        if _mir is not None:
            audit.record('mirror_target', turn=(state or {}).get('turn'),
                         by=last_activate((state or {}).get('turn')),
                         got=B.name(cards[_mir].get('id') or 0),
                         n=len(cards), hint=int(hint or 0))
            return P.enc_select_indices([cards[_mir]['index']])
    # 🎯 拆后场（旋风）：候选里一定混着自家后场，先按卡片说明剔一遍。
    _act = last_activate((state or {}).get('turn'))
    if _act:
        _keep, _cut = card_notes.filter_st_candidates(cards, state, _act,
                                                     skill_key)
        if _cut:
            audit.record('st_filter', turn=(state or {}).get('turn'),
                         cid=_act, name=B.name(_act),
                         n=len(cards), left=len(_keep), hint=int(hint or 0))
            cards = _keep
    # 🎯 2026-10-29 bug ①：这次要挑的素材，**自己这条链**已经预约走了。
    #    死者苏生指定墓地 A → 再连锁活死人的呼声，如果这里还把 A 排在前面，
    #    呼声（后上链、先结算）把 A 拉走，苏生解不到目标 ⇒ 白发。
    #    `my_pending_claims` 只认 `by == 我` 的那几条 83：对手 D.D.乌鸦点了
    #    我方墓地同一张（by=对手）恰恰**该抢**，不能一起躲开。
    #    🔴 只在"剩下的候选还够 pick 的张数"时才剔，绝不把候选剔到不够选。
    if _MATERIAL_GATE:
        _claims = set(my_pending_claims(state))
        if _claims and len(cards) > take:
            _free = [c for c in cards
                     if (c.get('loc'), c.get('seq')) not in _claims]
            if len(_free) >= take:
                audit.record('skip_claimed_material',
                             turn=(state or {}).get('turn'),
                             cid=_act, name=B.name(_act),
                             n=len(cards), left=len(_free),
                             dropped=[B.name(c['id']) for c in cards
                                      if c not in _free][:4])
                cards = _free
    ranked = []
    for c in cards:
        who = owner_of(c, state)
        if who is None:
            who = b.owner(c['id'])
        # opp 最优先；both/None 排中间（不确定时至少不主动炸自己）
        score = 2 if who == 'opp' else (1 if who in ('both', None) else 0)
        # 🔴 对手的卡之间原来**全是并列 2 分**，稳定排序 ⇒ 永远拿包里第一张
        #    （引擎按 seq 排，等于"先炸最左边那只"）。有了价值模型才能回答
        #    「三只怪该先解哪只」。两级排序：
        #      ① 本回合还没被碰过的优先（账本，防重复堆在同一只上）
        #      ② 威胁大的优先（`threat` = 角色分 + 打点）
        if score == 2 and CV.on():
            key = (score,
                   0.0 if EL.seen_any(state, c) else 1.0,
                   CV.threat(c.get('id')))
        else:
            key = (score, 0.0, 0.0)
        ranked.append((key, c))
    _mine_all = all(t[0][0] == 0 for t in ranked)
    _dir = _hint_dir(hint) if (_mine_all and _SEARCH_VALUE) else 0
    # `take` 已在上面算过（镜像目标分支要用它），这里不再重算。

    if _mine_all and _dir > 0:
        # 收益侧（加手/召唤/特召）：按「价值 + 补缺口」挑，不再取候选第一张。
        # 这一支优先于"全在场上"的弃子排序：引擎明说要"加入手卡"时，
        # 就算是场上的卡，也是**回收**而不是把它当成本扔掉。
        ranked.sort(key=lambda t: -_my_pick_score(t[1], b, skill_key))
        audit.record('pick_value_gain', turn=(state or {}).get('turn'),
                     hint=int(hint or 0), n=len(cards),
                     got=[B.name(t[1]['id']) for t in ranked[:take]])
    elif _mine_all and _all_on_field(cards):
        # 候选清一色是我方**场上**的卡：选目标 = 炸自己的场 / 拿自己的怪当成本
        #
        # 🔴 荒行例外：荒行选 tc 不是"自残"，而是"选今天必须死的那只"。
        #    往下走 `_own_throwaway_key` 会挑**最没价值**的一只 —— 而荒行恰恰
        #    要挑「卡组里有同攻对子、且能本回合同调掉」的那只。选错 = 白炸。
        from . import asceticism as _ASC
        _ai = _ASC.pick_target(cards, state, mn, mx,
                                last_activate((state or {}).get('turn')))
        if _ai is not None:
            audit.record('asc_target', turn=(state or {}).get('turn'),
                         got=B.name(cards[_ai]['id']), n=len(cards),
                         hint=int(hint or 0),
                         names=[B.name(c['id']) for c in cards[:6]])
            return P.enc_select_indices([cards[_ai]['index']])
        audit.record('blk_tgt_self_only', turn=(state or {}).get('turn'),
                     n=len(cards), cancelable=bool(cancelable),
                     locs=[int(c.get('loc')) for c in cards[:6]],
                     names=[B.name(c['id']) for c in cards[:6]])
        # 🔴🔴 2026-10-30：**同调素材不能按"最没价值"挑**（用户报"学不会出紫炎"）。
        #    实测 600 局日志：同调紫炎那一步之后紧跟着 68 次 `blk_tgt_self_only`
        #    —— 引擎问"选哪几只怪当素材"，候选全在场上，于是走进这条分支，
        #    按 `_own_throwaway_key`（**最没价值优先**）排序。
        #    而紫炎的卡面要求「战士族调整 ＋ 调整以外的「六武众」怪兽」，
        #    影武者是**整套牌唯一的调整件** ⇒ 它在这个排序里属于"最该扔的"，
        #    于是被当成要丢的废牌 —— **素材选错，紫炎直接白发**。
        #
        #    正确口径：**素材要选"能凑出终端"的**，不是"最没价值的"。
        #    `FEAS.can_make(终端, 素材组合)` 就是干这个的：它会验等级和
        #    （3+2=5 出紫炎，3+4=7 出不了）。
        _mat = _synchro_material_pick(cards, state, skill_key, mn, mx)
        if _mat is not None:
            idxs, why = _mat
            audit.record('pick_synchro_material', turn=(state or {}).get('turn'),
                         n=len(cards), hint=int(hint or 0), got=why,
                         names=[B.name(c['id']) for c in cards[:6]])
            return P.enc_select_indices(idxs)
        # 不能取消（min >= 1 或引擎不允许）→ 按"最没价值"挑，绝不用原序
        ranked.sort(key=lambda t: _own_throwaway_key(t[1], state, skill_key))
        if FEAS.enabled_for(skill_key):
            _take = min(max(mn, 1), mx, len(cards))
            saved = [t[1] for t in ranked[_take:]
                     if FEAS.key_piece(t[1].get('id'), state, skill_key)]
            if saved:
                audit.record('keep_plan_piece', turn=(state or {}).get('turn'),
                             why='cost',
                             saved=[B.name(c['id']) for c in saved],
                             killed=[B.name(t[1]['id']) for t in ranked[:_take]])
    elif _mine_all and _dir < 0:
        # 成本侧（丢弃/送墓/破坏/除外/回手/回卡组）：按**弃子代价**升序。
        # 用 `sacrifice_cost` 而不是 `value`：进墓能触发的卡扔出去反而回本，
        # 代价要往下扣（否则会舍不得丢一张 100 攻的遗言怪）。
        ranked.sort(key=lambda t: CV.sacrifice_cost(t[1]['id']))
        audit.record('pick_value_cost', turn=(state or {}).get('turn'),
                     hint=int(hint or 0), n=len(cards),
                     got=[B.name(t[1]['id']) for t in ranked[:take]])
    else:
        ranked.sort(key=lambda t: (-t[0][0], -t[0][1], -t[0][2]))
    idx = [c['index'] for _, c in ranked[:take]]
    return P.enc_select_indices(idx)


# =====================================================================
# E. 解放（祭品）/ 表示形式 / 连锁选择
#   这三类以前要么完全没实现、要么实现得方向相反，是"操作看起来像随机"的主因。
# =====================================================================
def _tribute_key(c, state=None, skill_key=None):
    """解放候选取舍的排序键：**先看有没有价值，同档内再按攻击力升序**。

    🔴 一开始写成"单个分数"（-atk + 3000*有效果）是错的：3000 的权重会压过
       攻击力差异，导致「解放 2 只」时把 1800 攻的效果怪献掉、留下 200 攻的。
       用元组 (价值档, 攻击力) 排序，语义才是对的：

         价值档 0 = 通常怪 / 无效果、非调整   ← 最该献出去
         价值档 1 = 效果怪                    ← 可能带检索/展开/压制
         价值档 2 = 调整怪                    ← 同步素材，尽量留

    同档内攻击力低的先献（站不住场的先走）。返回的元组越小 = 越该解放。

    🔴 P1-3：同档内**先比保留价值**再比攻击力。旧序只看攻击力，于是
       「1800 攻的普通打手」会被留下、「1500 攻的检索件」先被献掉 ——
       攻击力和"这只怪在这套牌里干什么"完全无关。
       `sacrifice_cost` 已经含"进墓能触发就扣分"（遗言怪扔出去反而回本），
       正好是解放该看的那把尺子。
       ⚠️ 只做**同档内**细分：调整怪（tier 2）永远比通常怪（tier 0）贵 ——
          这条硬规则不许被价值分推翻，否则整套展开会断在素材上
          （`card_roles` 有错标，`value` 跟着错，不能让它有否决权）。
    """
    cid = c.get('id')
    a = B.atk(cid)
    atk = a if a is not None else 0
    tier = 0
    if B.is_effect(cid):
        tier += 1
    if B.is_tuner(cid):
        tier += 1
    # 🔴 P2：拿走这张卡就再也做不出终端了 → 排到**比调整怪还贵**的一档。
    #    调整怪加 1 档只是"尽量留"，而这里是"献了就这一局的展开线没了"。
    #    只做"更贵"，不做"不让献"：`choose_tribute` 有时必须献（引擎要求），
    #    那时宁可献别的；一只都躲不掉时按原序走，绝不返回空导致非法应答。
    if FEAS.key_piece(cid, state, skill_key):
        tier += 3
    cost = 0.0
    if _SAC_COST:
        try:
            cost = float(CV.sacrifice_cost(cid) or 0.0)
        except Exception:
            cost = 0.0
    return (tier, round(cost, 1), atk)


def choose_tribute(cards, state, mn, mx, cancelable, skill_key=None):
    """解放/祭品选择。

    🔴 以前 SelectTribute 和 SelectCard 走同一个 choose_targets(prefer='opp')，
       而那个函数**只看归属**（对手的卡优先）。解放时候选全是我方怪兽，
       归属分全是 0 ⇒ 排序完全不变 ⇒ 等于按服务器给的顺序**随机**解放，
       经常把 2500 攻的大怪献掉、留下 800 攻的杂鱼。
    """
    if not cards:
        return P.enc_select_indices([])
    ranked = sorted(cards, key=lambda c: _tribute_key(c, state, skill_key))
    take = min(max(mn, 1), mx, len(cards))
    killed, kept = ranked[:take], ranked[take:]
    if kept:
        # 只有"献掉低价值档、留下高价值档"才算规则真的起了作用 ——
        # 否则（全都同档）只是按攻击力排，不值得记。
        killed_top = max(_tribute_key(c, state, skill_key)[0] for c in killed)
        kept_low = min(_tribute_key(c, state, skill_key)[0] for c in kept)
        if killed_top < kept_low:
            audit.record('blk_tribute_value', turn=(state or {}).get('turn'),
                         killed=[B.name(c['id']) for c in killed],
                         kept=[B.name(c['id']) for c in kept])
        # P2：关键件确实因为可行性检查被留下了（而不是恰好没被选中）
        if FEAS.enabled_for(skill_key):
            saved = [c for c in kept if FEAS.key_piece(c.get('id'), state, skill_key)]
            if saved and not any(FEAS.key_piece(c.get('id'), state, skill_key) for c in killed):
                audit.record('keep_plan_piece', turn=(state or {}).get('turn'),
                             why='tribute',
                             saved=[B.name(c['id']) for c in saved],
                             killed=[B.name(c['id']) for c in killed])
    return P.enc_select_indices([c['index'] for c in ranked[:take]])


POS_FACEUP_ATK = 0x1
POS_FACEDOWN_ATK = 0x2
POS_FACEUP_DEF = 0x4
POS_FACEDOWN_DEF = 0x8


def choose_position(cid, allowed, state=None):
    """召唤/特召时的表示形式。

    🔴 以前恒选 0x1（表侧攻击）。对 500/2000 这种墙怪，攻击表示等于白送：
       打不过任何东西、还要吃战斗伤害，而守备表示能站着挡。
    规则：
      · 守备力明显高于攻击力（≥+500 或 ≥1.5 倍）→ 守备表示
      · 打不过对手场上最高攻、且守备力更高 → 守备表示
      · 其余情况 → 表侧攻击（要打人/要做素材）

    🔴 翻转召唤（pick_repos 决定"把这只翻回来"）时**强制表侧攻击**：
       否则 2100/2200 这种墙怪会被下面的守备逻辑又摆回守备，
       刚翻上来等于没翻，还白费一次表示形式变更。
    """
    if (_PENDING_FLIP['cid'] is not None
            and _PENDING_FLIP['cid'] == int(cid)):
        _PENDING_FLIP['cid'] = None
        if allowed & POS_FACEUP_ATK:
            return P.enc_int32(POS_FACEUP_ATK)
    atk = B.atk(cid)
    dfn = B.defence(cid)
    prefer_attack = True

    if atk is not None and dfn:
        if dfn >= atk + 500 or (atk > 0 and dfn >= atk * 1.5):
            prefer_attack = False
        elif atk <= dfn:
            # 守备力不低但也没明显优势：看对手打点
            b = B.Board(state) if state is not None else None
            if b is not None:
                opp = b.opp_max_atk()
                if opp > 0 and atk <= opp:
                    prefer_attack = False

    def pick(bits):
        for bit in bits:
            if allowed & bit:
                return bit
        return None

    if prefer_attack:
        r = pick((POS_FACEUP_ATK, POS_FACEUP_DEF,
                  POS_FACEDOWN_ATK, POS_FACEDOWN_DEF))
    else:
        r = pick((POS_FACEUP_DEF, POS_FACEDOWN_DEF,
                  POS_FACEUP_ATK, POS_FACEDOWN_ATK))
    res = r if r is not None else POS_FACEUP_ATK

    # ---- 审计 ----
    # 「墙怪」= 守备力明显高于攻击力（≥+500 或 ≥1.5 倍）。这种怪攻表出场
    # 等于白送：打不过任何东西，还要吃战斗伤害。
    if atk is not None and dfn:
        wallish = (dfn >= atk + 500) or (atk > 0 and dfn >= atk * 1.5)
        can_def = bool(allowed & (POS_FACEUP_DEF | POS_FACEDOWN_DEF))
        _tn = (state or {}).get('turn')
        if wallish and can_def:
            if res in (POS_FACEUP_DEF, POS_FACEDOWN_DEF):
                audit.record('blk_wall_atk_pos', turn=_tn, cid=int(cid), name=B.name(cid),
                             atk=atk, dfn=dfn, pos=res)
            else:
                # 能守备却选了攻表 —— 这一条正常永远不会出现，出现就是回归
                audit.record('miss_wall_atk_pos', turn=_tn, cid=int(cid), name=B.name(cid),
                             atk=atk, dfn=dfn, pos=res, allowed=allowed)
    return P.enc_int32(res)


# =====================================================================
# D3. 2026-10-29 用户点名的三处：「别康自己的召唤」「出够得着的那只」
#     「团结等满 2 个指示物」。三个都能单独关掉做单边 A/B。
# =====================================================================
_SELF_NEGATE = _TU.flag('YGO_SELF_NEGATE')    # 我方召唤时禁用"无效召唤"类卡
_NO_SELF_HARM = _TU.flag('YGO_NO_SELF_HARM')  # 全面禁自残（剧本写了才放行）
_ATK_DEMAND = _TU.flag('YGO_ATK_DEMAND')      # 选目标时考虑"够不够得着对手打点"
_SP_PICK = _TU.flag('YGO_SP_PICK')            # SpSummon 多选时按价值挑
_UNITED_GATE = _TU.flag('YGO_UNITED_GATE')    # 团结：满 2 个指示物才送墓抽
# 🎯 2026-10-29 用户报的三处"白发"：
_MATERIAL_GATE = _TU.flag('YGO_MATERIAL_GATE')  # 复活素材已被自己这条链预约 → 别再抢
_SPAN_PRI = _TU.flag('YGO_SPAN_PRI')            # 解场卡按覆盖面排序：扫场 > 点单只
_FIX_ONLY = _TU.text('YGO_FIX1029_ONLY')      # 单边实验：只对这个战术包生效


def _fix_on(skill_key=None):
    """这三处修复对**这一次决策**生效吗？

    和 `feasibility.enabled_for` 同一个理由：headless 的对手侧跑的也是这套
    代码，两边同改会让净效应互相抵消（记忆里 151 盘 57 vs 57 那次）。
      · `YGO_FIX1029_ONLY=` 空        ⇒ 双方都生效（生产默认）
      · `YGO_FIX1029_ONLY=six_samurai` ⇒ 只有六武众这边用新行为
      · 写一个不存在的包名（如 `-`）   ⇒ 等于全关，当基线臂用
    """
    if not _FIX_ONLY:
        return True
    return (skill_key or '') == _FIX_ONLY


def _atk_demand_gap(b):
    """对手最高打点比我方现有最高打点高出多少？返回对手那个值（0 = 没需求）。

    只看**表侧**对手怪兽：里侧怪我们不知道打点，按"没意见"处理（查不到 ≠ 有威胁）。
    """
    try:
        lo = [int(B.atk(c) or 0) for c in b.opp_faceup_monsters()]
        opp_best = max(lo) if lo else 0
        if opp_best <= 0:
            return 0
        if b.my_max_atk() >= opp_best:
            return 0
        return opp_best
    except Exception:
        return 0


def _atk_demand_bonus(cid, b, skill_key=None):
    """对手站着我方打不过的怪时，"够得着的那只"额外加分。最多 +1.5。

    🔴 这条补的是**缺失的一整根轴**：原来的排序键只有"这张卡本身值多少分"
       （角色档位 + 卡面数值），完全没有"我现在需要什么"。用户看到的就是它的
       直接后果：对手 2500 站着，候选里有 2500 的 No.39 和 1900 的蟑蠊，
       结果出了 1900 —— 因为蟑蠊的角色档（interaction 4.5）比希望皇
       （protection 3.5）高 1.0，而打点差只值 0.3（`min(atk/2000, 1.5)`）。

    为什么加权能到 1.5（比 `_board_gap_bonus` 的 1.4 还大）：
      它要能压过"一个角色档差（1.0）+ 对手有压制时的 interaction 补正（0.6）"。
      再大会开始用打点推翻 boss/engine 的档位，那是另一套尺子，不做。

    判据只用**能查到的**事实（对手表侧最高打点 / 我方场上最高打点）：
      · 我方已经打得过 → 没有需求，不加分（此时宁可拿互动卡）
      · 对手一只表侧怪都没有 / 打点查不到 → 没意见
      · 候选不是怪、或自己打点也够不着 → 不加分
    """
    if not _ATK_DEMAND or not CV.on() or not _fix_on(skill_key):
        return 0.0
    opp_best = _atk_demand_gap(b)
    if opp_best <= 0:
        return 0.0
    try:
        if not B.is_monster(cid):
            return 0.0
        a = B.atk(cid)
        if a is None or int(a) < opp_best:
            return 0.0
        return 1.5
    except Exception:
        return 0.0


def choose_chain(parsed, state=None, seen=None, decline_bad=True,
                 skill_key=None):
    """连锁时选哪一条（或干脆不发）。

    🔴 以前恒 `enc_int32(0)` —— 无脑发动第一条。后果就是用户看到的
       "同一个连锁里把功能重复的卡全开出去"：两张都抽卡、两张都加攻，
       一次把资源打光，还顺手开了会削自己打点的效果。
    现在：
      · 会降低我方攻击力的、会自残的 → 直接排除
      · 卡说明写了「此时不该发」的 → 排除（诸刃的活人剑术就是这种）
      · 我方回合 + 自家 + "无效特殊召唤" 类 → 排除（打的是自己刚做的召唤）
      · 只能拆后场的卡（旋风）在对手后场为空时 → 排除（目标只剩自己）
      · 同一连锁里已经发过同类功能（抽卡/加攻/检索…）→ 排除
      · 有"无效化"类优先（那是打对手的，最值）
      · 一条都不值得 → 回 -1（不发动）
      · 只剩唯一一条且是强制发动 → 必须发（否则服务器判非法）

    🔴 `skill_key` 决定读哪一层卡说明（`card_notes/<战术包>.json`）。
       调用方没传时从 `parsed['_skill_key']` 取（Policy.decide 会注入）。
    """
    chains = parsed.get('chains') or []
    if not chains:
        return P.enc_int32(-1)
    if len(chains) == 1 and chains[0].get('forced'):
        # 🔴 强制链也要先确认是自己的卡：实测 4/137 次链条里混着对手的卡，
        #    对一条**对手的**强制链答 index 0 = 让服务器去发动别人的卡，
        #    那是非法应答（宁可落到下面回 -1）。
        if chain_owner_known(chains[0], state) is False:
            return P.enc_int32(-1)
        if seen is not None:
            t = chain_tag(chains[0].get('id'))
            if t:
                seen.add(t)
        return P.enc_int32(0)

    skill_key = skill_key or (parsed or {}).get('_skill_key')
    b = B.Board(state) if state is not None else None
    _tn = (state or {}).get('turn')
    # 我方回合？（turnPlayer 已由 to_state 归一成视角号，0 = 我方）
    _my_turn = (state or {}).get('turnPlayer') is not None and b.turn_player == 0
    if seen is None and decline_bad:
        # seen 由调用方在整条连锁里共享；不传就等于去重完全失效
        # （每次调用都是新的空集合 → 两张「抽2张」照样能连着发）。
        _warn_no_seen()
    best = None
    # 🎯 2026-10-29「禁止一切自残」：只有 combo 剧本里写了「允许自残：是」
    #    （编译成 script['allow_self_harm']=true，由 ScriptedSkill 盖到
    #    parsed['_allow_self_harm'] 上）才允许这条链往自己身上打。
    #    `YGO_NO_SELF_HARM=0` 时退回旧行为（无效化类豁免自残两条）。
    _allow_sh = bool((parsed or {}).get('_allow_self_harm'))
    if _allow_sh:
        audit.record('self_harm_allowed', turn=_tn,
                     script=(parsed or {}).get('_allow_self_harm_from') or '?')
    # 🔴 手术刀豁免「回手 cost」（cost_bounce）：与 allow_self_harm **独立**，
    #    只开"回手己方卡作 cost"一条缝，不放开"炸己场/降己攻"。
    _allow_cb = bool((parsed or {}).get('_allow_cost_bounce'))
    if _allow_cb:
        audit.record('cost_bounce_allowed', turn=_tn,
                     script=(parsed or {}).get('_allow_cost_bounce_from') or '?')

    def _ign(tag):
        """这一条要不要走"豁免自残"的分支？

        🔴 语义已经从"跳过自残闸门"收窄成"只豁免**这张卡自己**降攻"：
           召唤神弓/图腾鸟这类卡的无效化效果自带攻降，把它当自残拦掉，
           等于这张卡永远发不出来。真正牵连整片场的（「自己场上的怪兽
           攻击力下降」「只炸自己」）在 `activate_block_reason` 里照样拦。
        🔴 cost_bounce 不进这里：它是更窄的"回手 cost"豁免，必须作为
           独立参数传给 activate_block_reason，绝不能并入 ignore_self_harm
           （否则会顺带放行降己攻/炸己场）。
        """
        return _allow_sh or (tag == 'negate')
    for ch in chains:
        # 🔴 只在自己能发动的链里挑。`chains` 名义上是"我能选什么"，但实测
        #    （137 次带链的 SelectChain）有 4 次混进了对手的卡。不筛归属，
        #    就会把对手的卡当成"我要发动"返回它的 index —— 非法应答。
        #    `chain_owner_known` 返回 None（拿不到 con/mySeat）时**放行**，
        #    保持旧行为，不能用 `_chain_is_mine`（它把"不确定"也算 False）。
        if chain_owner_known(ch, state) is False:
            continue
        cid = ch.get('id')
        # 🎯 安全地带（38296564）：只认三个窗口里的前两个。
        #    用户 2026-10-30 原话：
        #      ① 对手发动效果要破坏我方场上怪兽 → 保护我方权重最高的那只；
        #      ② 对手把（盖着的）这张卡选为效果对象 → 指定对手一只怪兽发动；
        #      其余情况（我方自己开会、对手检索/抽卡/点我后场…）一律不发。
        #    ③（战斗阶段主动发）不在这条路上 —— 那条路是 SelectBattleCmd，
        #      见 `choose_battle` / `safezone.battle_activate`。
        #    🔴 直接 return，不参与下面的打分：这张卡的发动权是用户写死的，
        #       让 `destroy`/`span` 那套估值去加权，会出现"为了一张检索交掉
        #       唯一一张安全地带"。
        if b is not None and cid is not None:
            try:
                _cidn = int(cid)
            except (TypeError, ValueError):
                _cidn = None
            if _cidn == _SZ.SAFE:
                _mode, _why = _SZ.chain_mode(b, state)
                if not _mode:
                    audit.record('blk_safezone', turn=_tn, cid=_cidn,
                                 where='chain', why=_why,
                                 chain_seat=(state or {}).get('lastChainSeat'))
                    continue
                _SZ.note_activation(b, _mode, _SZ.seq_from_targets(state))
                audit.record('sz_chain', turn=_tn, cid=_cidn, n=len(chains),
                             mode=_mode, why=_why)
                _note_activate(_cidn, _tn, where='chain')
                return P.enc_int32(ch['index'])
        tag = chain_tag(cid)
        _decl = False          # 卡用法里有没有显式写"对手正在干什么"（见下）
        _proven = False        # 那条声明是不是等于"目标必然存在"（见下）
        # 🔴 卡说明的 `when` 也管**连锁时点**。这条是诸刃的活人剑术的
        #    真正入口 —— 它是陷阱，只会在 SelectChain 里被列出来，
        #    SelectIdleCmd 那条路根本走不到，所以在 _pick_activate 里
        #    写 when 等于没写。
        #    真局 #34 实锤：我方 con=0 的诸刃，应答槽位 0 直接发动了。
        #    它的代价是「结束阶段全部破坏 + 自己吃合计攻击力的伤害」，
        #    对手回合发动 = 白送两只怪站场再挨一次大伤害。
        #    forced（引擎要求必发）不拦，答 -1 会断线。
        if b is not None and cid is not None and not ch.get('forced'):
            _note = card_notes.get(cid, skill_key)
            # 🎯 用户在卡用法里**显式**写了「对手正在干什么」（从哪发动/发什么/
            #    指定了谁/什么阶段）⇒ 什么时候发是他定的，不该再被下面
            #    「这次交康值不值」那类估值启发式否掉。
            #    这是 D.D.乌鸦 / 效果遮蒙者 能按用户本意生效的前提：
            #    它们写死了 `opp_act_*`，剩下的判断交给用户。
            _decl = card_notes.note_declares_chain((_note or {}).get('when'))
            _proven = card_notes.note_proves_target((_note or {}).get('when'))
            if _note and card_notes.no_chain_of(cid, skill_key):
                # 🔴 这里判的是 `no_chain`，**不是** `order: never`。
                #    `never` 只表示"别主动发"，手坑（D.D.乌鸦/效果遮蒙者）
                #    写的正是它，而它们的正确用法就是在连锁里丢出去 ——
                #    用 never 拦连锁，实测 meta_beat 40 局误杀 143 次。
                #    `no_chain` 只给"代价大到任何时候都不该付"的卡
                #    （究极·背水之阵 把 LP 付到只剩 100）。
                audit.record('blk_note_order', turn=_tn, cid=int(cid),
                             name=B.name(cid), where='chain',
                             use=(_note.get('use') or '')[:44])
                continue
            if _note and not card_notes.cond_ok(_note.get('when'), b, None,
                                                skill_key, chain=True):
                audit.record('blk_note_when', turn=_tn, cid=int(cid),
                             name=B.name(cid), where='chain',
                             use=(_note.get('use') or '')[:44])
                continue
            # ⚠️ 这里**故意不查 target**（和 cond_ok 只信 turn 是同一条理由）：
            #    连锁时点对手刚特召的怪还没进 state（等 MSG_UPDATE_DATA），
            #    `opp_faceup_monsters()` 会是空的。在连锁里按它判"对手没目标"
            #    会把月之书盖对手刚同调出来的怪这种**标准正确用法**全废掉。
        # 🔴 我方回合 + 这条链是我方自己的 + 效果是"无效特殊召唤" → 打的
        #    必然是我方正在做的召唤（真局：链自家蟑蠊，把自己同调的
        #    灾亡虫无效并破坏）。这不是"重复发动"，是目标就是自己，
        #    所以放在 seen 去重和打分之前直接踢掉。
        #    🎯 2026-10-29：只在**剧本没写「允许自残」**时拦（`_allow_sh`）。
        if not _allow_sh and _my_turn and _chain_is_mine(ch, state) \
                and negates_summon(cid):
            audit.record('blk_chain_self_negate', turn=_tn, cid=int(cid),
                         name=B.name(cid))
            continue
        # 🔴 2026-10-29 用户实测的第二半：「神之警告康掉自己通召的六武众影木」。
        #    神宣/神警的卡面里有「魔法」「陷阱」「反转召唤」，被 `negates_summon`
        #    的排除表挡在门外（那张表是为了放行"用神宣反制对手响应我方召唤
        #    的奈落/神警"这道关键操作），于是**没有任何判据在拦"康自己的召唤"**。
        #    现在判据换成召唤事件本身：60/62（SUMMONING）才赶得上那个窗口 ——
        #    召唤一旦被无效，服务器就不会再发 61/63。
        #    再加一条"链上没有对手的卡"：有的话我方这张多半是在康对手刚发动的
        #    卡（奈落之类），那是正确操作，绝不能拦。
        if not _allow_sh and (_SELF_NEGATE or _NO_SELF_HARM) \
                and _fix_on(skill_key) and _chain_is_mine(ch, state) \
                and (state or {}).get('summoningSeat') == 0 \
                and negates_a_summon(cid) and not chain_has_opp(chains, state):
            audit.record('blk_chain_self_negate', turn=_tn, cid=int(cid),
                         name=B.name(cid), why='my_summon', n=len(chains),
                         ids=[B.name(c.get('id')) for c in chains[:4]],
                         cons=[c.get('con') for c in chains[:4]])
            continue
        # 🎯 2026-10-29 用户要求「不准主动康自己的卡和效果」。
        #    `MSG_CHAINING(70)` 告诉我们**刚上链的那张卡是谁的**：
        #      · 0（我方）→ 再选一张"无效化"就是在康自己的卡 ⇒ 拦
        #      · 1（对手）→ 正是标准康牌 ⇒ 放行
        #      · None（不知道）→ 不拦（宁可漏拦，也不能把标准康牌全废掉）
        #    🔴 只有 `YGO_NO_SELF_HARM=1`（默认）时生效；剧本写了
        #       「允许自残：是」可显式放行（`_allow_sh`）。
        if _NO_SELF_HARM and not _allow_sh and tag == 'negate' \
                and (state or {}).get('lastChainSeat') == 0:
            audit.record('blk_chain_self_negate', turn=_tn, cid=int(cid),
                         name=B.name(cid), why='my_card')
            continue
        # 无效化类不因"附带降自己攻"被拦：它的收益（打掉对手效果）远大于代价。
        # 否则像"图腾鸟"（①无效并破坏 / ②无素材时攻降300）这种好卡会被误杀。
        # 🔴 chain=True：连锁时点的 state 看不到对手刚铺的场，"对手空场"
        #    类否决会把激流葬/安全地带/王虎这些标准解场全废掉（实测
        #    14+6+2 次）。只保留确定自残的否决。
        # 🎯 2026-10-29 用户要求「禁止一切自残」：`ignore_self_harm` 现在**只有
        #    剧本写了「允许自残：是」才为真**（旧行为是 tag=='negate' 就豁免）。
        #    真豁免时也只放过"这张卡自己降攻"，见 activate_block_reason。
        if decline_bad and b is not None:
            # ---- 用户举例 2：对手这个效果**本来就会被无效** ----
            # 技能抽取开着、对手用留在场上的怪兽发动效果 ⇒ 我们不响应它也会
            # 被无效，丢一张无效化卡纯亏。反之（救援兔除外自己当代价，
            # 结算时不在场上）它真的会生效 ⇒ 照发。
            # 🔴 只对"无效化"类生效：这类卡的价值全在"打掉对手一个效果"，
            #    目标效果本来就没了，它的价值就是 0。其它卡（旋风/激流葬）
            #    打的是"已经发生的场面"，不受这条影响。
            if tag == 'negate' and _NEG_PREDICT \
                    and negate_is_pointless(chains, state, b):
                audit.record('blk_negate_pointless', turn=_tn, cid=int(cid),
                             name=B.name(cid))
                continue
            # ---- P1-4：对手这条链**值不值一张康** ----
            # 以前 negate 固定 score+3，为一次检索交康和为一个终端交康同分。
            # `negate_worth` 返回 None = 没意见（信息不足）→ 照发。
            # 🎯 卡用法里显式写了链上条件（`_decl`）就不走这条估值 ——
            #    用户已经把"什么时候康"写死了（例：效果遮蒙者只在对手场上
            #    怪兽发效果时康，包括救援兔那种"必须马上康"的场面）。
            if tag == 'negate' and _NEG_WORTH and not _decl:
                w = negate_worth(chains, state, b)
                if w is not None and w < _NEGATE_MIN_WORTH:
                    audit.record('blk_negate_not_worth', turn=_tn,
                                 cid=int(cid), name=B.name(cid),
                                 worth=round(w, 2),
                                 on=B.name((pending_opp_chain(chains, state)
                                            or {}).get('id') or 0))
                    continue
            why = activate_block_reason(cid, b, chain=True,
                                        ignore_self_harm=_ign(tag),
                                        cost_bounce=_allow_cb,
                                        loc=ch.get('loc'),
                                        event_proven=_proven)
            if why:
                audit.record('blk_chain_bad', turn=_tn, cid=int(cid),
                             name=B.name(cid), why=why)
                continue
            # 🎯 目标范围在**连锁**这条路上也要管（旋风）：对手后场只有
            #    表侧通常魔法/速攻/通常陷阱（比如光之护封剑）时别链 ——
            #    链了以后 SelectCard 那头按新规矩没有合法目标，等于白拆一张。
            why_t = card_notes.target_block_reason(cid, b, skill_key, chain=True)
            if why_t:
                audit.record('blk_chain_bad', turn=_tn, cid=int(cid),
                             name=B.name(cid), why=why_t)
                continue
            # 🎯 重复无效（`stack: no`）在连锁里同样要管 —— 安全地带在真局
            #    里几乎都是「对手要破坏我的怪 → 我连锁发动」这条路，只在
            #    主阶段拦等于没拦。我方自己的场在连锁瞬间是准的（滞后的
            #    只有对手那一侧），所以这条判据在 chain 时点可信。
            why_d = card_notes.dup_block_reason(cid, b, skill_key)
            if why_d:
                audit.record('blk_note_dup', turn=_tn, cid=int(cid),
                             name=B.name(cid), why=why_d, where='chain',
                             same=len([x for x in b.my_faceup('szone')
                                       if x == int(cid)]),
                             n_my=len(b.my_faceup('mzone')))
                continue
            # 🎯 用户 2026-10-29 bug ①②：复活素材已经被**自己这条链**预约光了。
            #      · 死者苏生指定墓地 A → 再连锁活死人的呼声也选 A
            #        ⇒ 呼声是后上链的一环、先结算，A 被它拉走 ⇒ 苏生白发
            #      · 后场两张诸刃，都选墓地同一组怪 ⇒ 其中一张白发
            #    `material_block_reason` 只在"剩下的素材真的不够"时才拦
            #    （保守方向），够的时候交给 `choose_targets` 去避开已预约的格子。
            if _MATERIAL_GATE and _fix_on(skill_key):
                why_m = material_block_reason(cid, b, state)
                if why_m:
                    audit.record('blk_chain_material', turn=_tn,
                                 cid=int(cid), name=B.name(cid), why=why_m,
                                 claimed=len(my_pending_claims(state)))
                    continue
        if tag and seen is not None and tag in seen:
            audit.record('blk_chain_dup', turn=_tn, cid=int(cid),
                         name=B.name(cid), tag=tag)
            continue            # 同类已发过 → 这就是"重复作用"
        score = 1
        if tag == 'negate':
            score += 3          # 无效化对手最值
        elif tag in ('revive', 'destroy'):
            score += 1
        elif tag == 'protect':
            # 保护我方关键怪不吃对方的魔陷坑：价值略高于普通解场
            # （解场换一张，保护可能省一整条展开链路）。
            score += 1
        # 🎯 用户 2026-10-29 bug ③：对手攻击宣言，我先链了次元幽闭（除外1只）
        #    又链了圣防（全部破坏），结果次元幽闭白发 —— 两张都是 `destroy`
        #    档，同分 ⇒ 谁在候选前面就发谁，覆盖面完全没进过排序。
        #    现在按"这张能清掉几只"加权：
        #      · 清 1 只（点单只）        → 不加分（2.0）
        #      · 清 2 只 / 3 只以上      → +1.0 / +1.5（3.0 / 3.5）
        #      · 对手站着的怪**全都免疫效果破坏** → 扫场卡注定空转，-1.0
        #        这正是用户那句"除非对面全是无法被效果破坏的怪兽"。
        #    🔴 上限 1.5 是刻意的：扫场最高 3.5 < 无效化的 4.0。为一次检索
        #       交康和为终端交康是另一把尺子，别让覆盖面把康牌压下去。
        #    🔴 `removal_coverage` 已经把"只看得见表侧/攻表"和"不可效果破坏"
        #       算进去了；连锁瞬间对手刚特召的怪还没进 state（`opp_mzone` 空）
        #       ⇒ 那时候 coverage=0 **不代表没目标**，所以只加分不拦。
        if tag == 'destroy' and _SPAN_PRI and _fix_on(skill_key) \
                and b is not None:
            _cov = removal_coverage(cid, b)
            if _cov >= 2:
                score += min((_cov - 1) * 1.0, 1.5)
                audit.record('pick_mass', turn=_tn, cid=int(cid),
                             name=B.name(cid), cover=_cov,
                             span=chain_span(cid))
            elif _cov == 0 and chain_span(cid) == 'mass' \
                    and b.opp_faceup_monsters():
                score -= 1.0
                audit.record('span_pri_down', turn=_tn, cid=int(cid),
                             name=B.name(cid), cover=0,
                             why='all_immune')
        if best is None or score > best[0]:
            best = (score, ch['index'], tag, cid)

    if best is None:
        return P.enc_int32(-1)  # 都不值得 → 不发动
    if seen is not None and best[2]:
        seen.add(best[2])
    # 🎯 记下刚发动的是哪张：D.D.乌鸦发完立刻会被问"除外哪张"，
    #    `choose_targets` 靠这个值判断"我该镜像对手的目标"。
    #    顺便留一条 `chain_use` 证据 —— 手坑有没有真的丢出去，只有这个查得到
    #    （以前只记"被拦"，发了什么一片空白）。
    audit.record('chain_use', turn=_tn, cid=best[3], name=B.name(best[3]),
                 tag=best[2], n=len(chains), score=best[0])
    _note_activate(best[3], _tn, where='chain')
    return P.enc_int32(best[1])
