"""决策参数总表 —— 所有可调开关/阈值的**唯一登记处**。

为什么要这个模块
================
之前每个子系统各自 `os.environ.get('YGO_XXX', '1')`，散在 10 个文件、27 处。
问题不是"读环境变量"，而是：

1. **找不到** —— 想改"交康阈值"得先知道它叫 `YGO_NEG_MIN`、在 `tactics.py:706`。
2. **不知道默认值是多少、改了会怎样** —— 默认值跟读取点写在一起，没有说明。
3. **不知道现在生效的是哪个值** —— 环境变量、代码默认、忘了改的文件，三者混着。

所以现在统一成：

    环境变量  >  tuning.json（项目根目录）  >  DEFAULTS（本文件）

* **想长期改**：编辑项目根目录的 `tuning.json`（有中文说明，键名即本表键名）。
* **临时 A/B**：还是用环境变量（`YGO_NEG_MIN=0.6 python ...`），优先级最高，
  不动文件、不影响别人。
* **想知道现在是多少**：`python tuning_report.py`

🔴 注意：本模块的值在**导入时**求得，运行中改文件不会热生效（重启才生效）。
   这是故意的——决策层读的是模块常量，中途变值会让同一局的前后判断不一致。

🔴 新增参数时**必须**在这里登记 DEFAULTS（含中文 desc），否则 `flag()` 会抛错，
   而不是偷偷用默认值。宁可炸在测试里，也不要留个没人知道的黑开关。
"""

import json
import os

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
TUNING_FILE = os.path.join(_ROOT, 'tuning.json')

# ── 参数登记表 ────────────────────────────────────────────────────────
# kind: flag（0/1 开关） / num（数值） / text（字符串）
# default: 本文件是**兜底默认值**；tuning.json 里同键的值会覆盖它
DEFAULTS = {
    # ===== 主阶段：动作选择 =====
    'YGO_PLANNER': dict(
        kind='flag', default='0',
        desc='规划器接管主阶段（打分选动作）。0=固定优先级表，1=规划器优先、'
             '优先级表兜底。150 盘 A/B 差 -8.0pp(不显著)，故默认关'),
    'YGO_OPP_COST': dict(
        kind='flag', default='1',
        desc='规划器扣「这张卡本身的机会成本」（有召唤效果 ×8 / 纯站场 ×20）'),
    'YGO_REPOS': dict(
        kind='flag', default='1',
        desc='把盖着/守备的怪翻回攻击（只翻打手或有反转效果的，翻上来会被打死则不翻）'),
    'YGO_PICK_SET': dict(
        kind='flag', default='1',
        desc='盖怪时挑最适合当墙的那张（dfn*2-atk，反转怪额外加权），不用引擎顺序'),
    'YGO_NO_HANDTRAP': dict(
        kind='flag', default='1',
        desc='手坑（弃手卡代价 + 攻击力<1000）不进通招/盖放候选'),
    'YGO_CLEAR_BACKROW': dict(
        kind='flag', default='1',
        desc='主阶段前先清后场（旋风类优先吹对面后场），再做展开'),

    # ===== 主阶段：选卡方向（P0-1）=====
    'YGO_SEARCH_VALUE': dict(
        kind='flag', default='1',
        desc='SelectCard 按价值排序：收益侧（加手/召唤）取最强、成本侧（丢弃/破坏/'
             '除外/送墓/回手）取最便宜。0=回到引擎给的第一张'),
    'YGO_SELF_NEGATE': dict(
        kind='flag', default='1',
        desc='我方召唤**正在进行**时，禁止用"能把召唤无效"的卡（神之宣告/神之警告/'
             '升天的角笛…）去康自己。判据 = MSG_SUMMONING/SPSUMMONING 的 ctrl，'
             '且这条连锁里没有对手的卡（有则可能是在康对手，放行）'),
    'YGO_ATK_DEMAND': dict(
        kind='flag', default='1',
        desc='选召唤/特召目标时补一根**打点需求**轴：对手站着比我方最高打点还高的怪'
             '时，"够得着"的那只 +1.5。0=只按角色档位+卡面数值排（旧行为，'
             '会出现"对手 2500 站着却出 1900"）'),
    'YGO_SP_PICK': dict(
        kind='flag', default='1',
        desc='SpSummon 里有多只可选时按价值+打点需求挑；0=拿引擎排第一那只（旧行为）'),
    'YGO_FIX1029_ONLY': dict(
        kind='text', default='',
        desc='2026-10-29 那三处修复（自康召唤/打点需求/团结满2）**只对这个战术包'
             '生效**。空=双方都生效；写一个不存在的包名（如 -）=全部关闭。'
             '专做单边 A/B：headless 对手侧跑的是同一套代码，两边同改净效应会抵消'),
    'YGO_UNITED_GATE': dict(
        kind='flag', default='1',
        desc='六武众的团结：指示物估算满 2 个才送墓抽卡；只有"这回合再也凑不出'
             '第二个指示物"（通招已用或手上没有四星以下六武众）时才接受抽 1'),
    'YGO_MATERIAL_GATE': dict(
        kind='flag', default='1',
        desc='复活素材已被**自己这条链**预约走时不再抢：死者苏生选了墓地 A，'
             '再连锁活死人的呼声就不许再选 A（后上链先结算 ⇒ 苏生白发）；'
             '两张诸刃选同一组怪同理。0=退回旧行为'),
    'YGO_SPAN_PRI': dict(
        kind='flag', default='1',
        desc='解场卡按**覆盖面**排序：对手 ≥2 只攻击表示怪时，圣防（全部破坏）'
             '优先于次元幽闭（除外 1 只）；对手站着的怪全都"不会被效果破坏"时'
             '扫场卡反而降权。上限 +1.5（永远压不过无效化的 +3）'),

    # ===== 成本 / 交康（P1）=====
    'YGO_SAC_COST': dict(
        kind='flag', default='1',
        desc='解放/丢弃时同档内先比 sacrifice_cost 再比攻击力（别献掉真正的动点）'),
    'YGO_NEG_WORTH': dict(
        kind='flag', default='1',
        desc='给无效化卡加价值门槛（不值得就不交）。⚠️ 当前**实际 0 次触发**：'
             'chains 里几乎拿不到对手的链，见 MEMORY 的 P1-4 记录'),
    'YGO_NEG_MIN': dict(
        kind='num', default='0.5',
        desc='交康价值阈值 0~1。低于它就不交。调低=更容易交，调高=更省康。'
             '⚠️ 无数据校准（当前 0 次触发），0.5 是我的先验'),

    # ===== 硬闸门（防自残 / 防浪费）=====
    'YGO_NO_SELF_HARM': dict(
        kind='flag', default='1',
        desc='🎯 2026-10-29 用户要求：**禁止一切自残**（康自己的召唤/自己的卡、'
             '把自己场上的怪降攻、只炸自己），**除非 combo 剧本里写了**'
             '「允许自残：是」。0=回到旧行为（无效化类豁免这两条）'),
    'YGO_ENEMY_TGT_GATE': dict(
        kind='flag', default='1',
        desc='拦住「该指对手、但对手没有合法目标」的卡（月之书盖自己/旋风吹自己）'),
    'YGO_PROTECT': dict(
        kind='flag', default='1',
        desc='发动前置判定：目标有抗性 / 会被无效化 就别发（技能抽取、不可取对象）'),
    'YGO_NEG_PREDICT': dict(
        kind='flag', default='1',
        desc='「对手这个效果本来就会被无效 ⇒ 再贴一张无效卡是浪费」的判定。'
             '⚠️ 依赖 pending_opp_chain，当前环境拿不到对手链 ⇒ 恒不触发'),
    'YGO_CHAIN_EMPTY': dict(
        kind='flag', default='1',
        desc='对手空场时不发「只对怪兽生效」的定向卡（省一张解场）'),
    'YGO_LEDGER': dict(
        kind='flag', default='1',
        desc='效果账本：跨连锁去重（同一只怪别被两张魔族之链各锁一次）。'
             '⚠️ 140 局实测一次没触发，场景本身罕见'),
    'YGO_FEASIBLE': dict(
        kind='flag', default='1',
        desc='目标可行性检查：付出代价前先算「拿走这张卡还能不能做出终端」，'
             '别把唯一的调整/唯一凑得出等级的怪当祭品。'
             '300 盘单边：开 36.4% vs 关 33.6%（+2.8pp≈0.7σ，不显著）；'
             '但 combo_step +15%、keep_plan_piece 0.09/局（关 0）、'
             '新增失误接近 0 ⇒ 方向非负且机制确定在工作，保持开'),
    'YGO_FEASIBLE_ONLY': dict(
        kind='text', default='',
        desc='只对这一个战术包启用可行性检查（如 six_samurai），其它战术包'
             '（含对手侧默认的 generic）保持关闭。空=双方都开。'
             '专门用来做**单边** A/B：否则两边同时改，净效应算不出来'),
    'YGO_DIRECT_LOW': dict(
        kind='flag', default='1',
        desc='对手空场时直击**由低攻到高攻**（先派弱的去踩次元幽闭/魔法筒）'),
    'YGO_ATTACK_UNKNOWN': dict(
        kind='flag', default='1',
        desc='对手的怪全是**里侧未知**（算不出打点）时，够高就试探性攻击一手。'
             '0=旧行为（一只都不打，实测白送 11 次战阶/局）。'
             '里侧几乎都是守备表示，打不过只吃反伤、不死怪'),
    'YGO_ATTACK_UNKNOWN_MIN_ATK': dict(
        kind='int', default='1800',
        desc='上面那条试探攻击的最低攻击力。低于它撞里侧大概率白吃反伤'),
    'YGO_ATTACK_UNKNOWN_MIN_LP': dict(
        kind='int', default='2000',
        desc='试探攻击的最低 LP。低于它不做试探（反伤可能直接打死自己）'),
    'YGO_SET_MIN_ATK': dict(
        kind='int', default='1600',
        desc='攻击力达到多少的怪**不再考虑盖放守备**。盖放 = 把这张卡变成'
             '一面"守备力"的墙，代价是这回合不能攻击、下回合翻面还要吃一次'
             '通招权。所以只对打不动人的小怪（三眼怪 1000/600）划算。'
             '实测 meta beat：雷王 1900/800、邪帝 2400/1000、猎鹰 2000/1200 '
             '全被判成"该盖"，12 盘里触发 45 次 blk_summon_suicide，'
             '雷王被盖成里侧守备 → 那一回合当然不会攻击。0=退回旧行为'),
    'YGO_ATK_TIE': dict(
        kind='flag', default='0',
        desc='攻击力**相同**时要不要打出去（1900 撞 1900）。'
             '默认 0=不打：`threat` 取的是 max(ATK,DEF)，同攻分不清对手是攻是守 ——'
             '对手守备时攻守相等会让双方都不破坏（白费一次攻击，还多给对手一次'
             '响应幽闭/圣防的机会）；对手攻击时是双杀，但用雷王换掉对面一只'
             '兔子/恐龙并不赚。1=打（只在小样本上试过，150 局数据不可信）'),
    'YGO_ATK_HIDDEN_BESIDE': dict(
        kind='flag', default='1',
        desc='对手表侧怪**一只都打不过**、但场上还盖着里侧怪时，改去试探里侧。'
             '里侧多半是守备表示：打不过只吃反伤、自己的怪不会死。'
             '0=旧行为（只看表侧威胁，里侧怪连一次机会都没有，整个战阶空过）'),
    'YGO_SAFEZONE': dict(
        kind='flag', default='1',
        desc='安全地带「三窗口」纪律：①对手要破坏我方怪兽→保护权重最高的那只'
             '（多张按权重依次、不重复）②对手点这张卡→指定对手怪兽 '
             '③战斗阶段猎鹰在场且没被无效→指定对手最高权重，猎鹰攻击把它弹回手。'
             '0=退回旧行为（主阶段随便贴、猎鹰随便攻击）'),

    # ===== 智能参谋（LLM 决策参考）=====
    'YGO_LLM_ADVISOR': dict(
        kind='flag', default='1',
        desc='LLM 决策参考的**总闸**（叠加在 advisor.json 的 enabled 之上）。'
             '1 = 尊重 advisor.json；0 = 无论如何都当作关（不联网、不读配置）。'
             'A/B 用：`YGO_LLM_ADVISOR=0 python headless_duel.py …` 一键关掉，'
             '不用改 advisor.json。⚠️ 它本身不开启功能——advisor.json 的 '
             'enabled=false 时开这个也没用'),

    # ===== 知识层 =====
    'YGO_VALUE': dict(
        kind='flag', default='1',
        desc='价值模型 card_value（角色定档 + 数值微调）。0=关掉所有价值排序'),
    'YGO_CARD_NOTES': dict(
        kind='flag', default='1',
        desc='逐卡说明层 card_notes（何时发/发哪个效果/何时别发）'),
    'YGO_CN_PRE': dict(
        kind='flag', default='1',
        desc='允许 order:pre 的魔陷抢在通招之前发动（目前只有门/团结/六武院）'),
    'YGO_CN_EFF': dict(
        kind='flag', default='1',
        desc='多效果卡按效果序号取舍（门：检索 > 特召 > 加攻）'),
    'YGO_CN_PRI': dict(
        kind='flag', default='1',
        desc='允许卡级 priority 覆盖卡组优先级（只有战术包自己写的能压过）'),
    'YGO_CARD_ROLES': dict(
        kind='flag', default='1',
        desc='角色知识表 card_roles（14440 张，懒加载）'),
    'YGO_CARD_OVERRIDE': dict(
        kind='flag', default='1',
        desc='人工标定表 card_overrides.json（你写的 role/value 覆盖自动推断）。'
             '0=完全走自动推断'),
    'YGO_CARD_TRIGGERS': dict(
        kind='flag', default='1',
        desc='时机/目标归属表 card_triggers（13376 张）'),
    'YGO_YESNO': dict(
        kind='flag', default='1',
        desc='SelectYesNo/SelectOption 不再盲答「是」，只拦明确有害的'),

    # ===== 环境 / 路径 =====
    'YGO_CDB': dict(
        kind='text', default='',
        desc='卡库 cards.cdb 路径覆盖。留空 = 走 config.json / paths.py 自动探测'),

    # ===== 调试（默认全关，只影响日志量）=====
    'YGO_BATTLE_DBG': dict(
        kind='flag', default='0',
        desc='打印战阶判定过程（很啰嗦）'),
    'YGO_YESNO_TRACE': dict(
        kind='text', default='',
        desc='把 SelectYesNo 的问答追加写到这个文件路径'),
}

_CACHE = None
_SOURCE = {}


def _load_file():
    """读 tuning.json；不存在/坏掉都不致命（只用默认值），但会记下来。"""
    try:
        with open(TUNING_FILE, 'r', encoding='utf-8') as f:
            raw = json.load(f)
    except FileNotFoundError:
        return {}
    except Exception as e:                      # 坏 JSON 不该让引擎跑不起来
        _SOURCE['__error__'] = '%s: %s' % (type(e).__name__, e)
        return {}
    if not isinstance(raw, dict):
        return {}
    return {k: v for k, v in raw.items() if not str(k).startswith('_')}


def _raw(key):
    """取原始字符串值，并记录来源（env / file / default）。"""
    if key not in DEFAULTS:
        raise KeyError(
            'YGO 参数 %r 没在 combo_skills/tuning.py 的 DEFAULTS 里登记。'
            '新增参数请先登记（含中文 desc），否则没人查得到它。' % key)

    global _CACHE
    if _CACHE is None:
        _CACHE = _load_file()

    env = os.environ.get(key)
    if env is not None:
        _SOURCE[key] = 'env'
        return env

    if key in _CACHE:
        _SOURCE[key] = 'tuning.json'
        v = _CACHE[key]
        # 允许 JSON 里写 true/false，也允许写 "1"/0
        if isinstance(v, bool):
            return '1' if v else '0'
        return str(v)

    _SOURCE[key] = 'default'
    return DEFAULTS[key]['default']


def flag(key):
    """布尔开关。只把 '0' / 'false' / '' 当关，其余当开（与旧代码 `!= '0'` 同义）。"""
    v = str(_raw(key)).strip().lower()
    return v not in ('0', 'false', 'no', 'off', '')


def num(key):
    """数值参数。写错了回退默认值（不让一个错别字把整局搞崩）。"""
    v = _raw(key)
    try:
        return float(v)
    except (TypeError, ValueError):
        _SOURCE[key] = 'default(数值解析失败:%r)' % v
        return float(DEFAULTS[key]['default'])


def text(key):
    """字符串参数（路径之类）。"""
    return str(_raw(key) or '')


def source_of(key):
    """这个参数当前的值来自哪里：env / tuning.json / default。"""
    _raw(key)
    return _SOURCE.get(key, '?')


def report():
    """给 tuning_report.py 用的行列表：(键, 当前值, 默认值, 来源, 说明)。"""
    rows = []
    for key in DEFAULTS:
        d = DEFAULTS[key]
        if d['kind'] == 'flag':
            cur = '1/开' if flag(key) else '0/关'
        elif d['kind'] == 'num':
            cur = '%g' % num(key)
        else:
            cur = text(key) or '(空)'
        rows.append((key, cur, d['default'], d['kind'],
                     source_of(key), d['desc']))
    return rows
