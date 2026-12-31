"""目标可行性检查 —— 「我现在到底能不能做出额外卡组的终端」。

要解决的问题
============
决策层一直缺一个"我要做什么"的显式目标：优先级表只知道"先出这张卡"，
价值模型只知道"这张卡值多少分"，两者都回答不了下面这类问题 ——

    场上只有 1 只调整怪 + 1 只 4 星怪，额外卡组里 5/6/7/8 星同步都在。
    此时有张卡要求「把自己场上 1 只怪解放/送去墓地当代价」。
    → 解放了调整怪，这一回合（乃至这一局）就再也做不出任何同步。
    → 旧逻辑只看「攻击力最低的先扔」，调整怪 200 攻，正好第一个被扔。

换成"目标"的说法：这个动作**摧毁了唯一的可行展开线**。所以本模块只做一件事：
在**付出代价之前**回答"拿走这张卡，我还能不能做出终端"。

为什么不做真搜索
----------------
输入是脏的：战阶不解析 `MSG_UPDATE_CARD`，场上攻防增减看不见；`simulateActions`
不可信。但等级 / 素材数 / 调整位这三样是**静态卡面数据**，可靠且可迁移 ——
不依赖任何"预测引擎会怎么算"。

数据来源（全部实测确认，不用猜）
--------------------------------
* 类型位：`TYPE_SYNCHRO=0x2000`、`TYPE_XYZ=0x800000`（用紫炎/三叉/希望皇/海恶龙验过）
* 等级：cdb `datas.level`；超量卡的 level 字段存的是**阶级**
* 超量素材数：卡面原文 `4星怪兽×2` —— 用正则取 `×N`，不写死"都是 2"
* 调整位：`TYPE_TUNER=0x1000`（`B.is_tuner`）
* 里侧盖放的怪**不能**当素材（规则），所以只数表侧的

已知边界（宁可不拦）
--------------------
* 手卡里的怪算「潜在素材」但要通召，本回合通召可能已用过 —— 所以分两档：
  `ready_now()` 只用场上表侧，`reachable()` 才含手卡。**保护判断只用 ready_now**，
  因为"靠手卡还能救"这种话在没有通召次数信息时不可信。
* 融合 / 连接 / 仪式一律不判（素材条件不是"等级求和"能表达的）。
* 等级变化的卡（如"等级下降"效果）、衍生物、当作调整的卡，全部按卡面原值算，
  会低估可行性 —— 方向是"少保护"，不会为了保守而拦住正常动作。
"""

from combo_skills import tuning as _TU
from combo_skills import board as B

TYPE_SYNCHRO = 0x2000
TYPE_XYZ = 0x800000
TYPE_LINK = 0x4000000
TYPE_FUSION = 0x40
TYPE_RITUAL = 0x80

# 同调最多几只素材：实际最多 3（1 调整 + 2 非调整）。再多也没有实用终端。
_MAX_SYNCHRO_NON_TUNER = 2
# 没有卡面素材数时的超量默认值（取 2 是绝大多数；宁可少判可达）
_XYZ_DEFAULT_MATS = 2


def enabled():
    return _TU.flag('YGO_FEASIBLE')


def enabled_for(skill_key=None):
    """这一次决策该不该启用手性检查。

    🔴 `YGO_FEASIBLE_ONLY` 存在的唯一理由是**单边实验**：对手侧跑的也是
       我们这套代码（headless 的 `--opp-skill` 默认 generic），不限定战术包
       的话「我方少献错一只」和「对手少献错一只」会互相抵消，
       20 局、150 局的胜率差都看不出真实效应（记忆里 151 盘 57 vs 57 那次）。
    """
    if not enabled():
        return False
    only = _TU.text('YGO_FEASIBLE_ONLY')
    if only:
        return (skill_key or '') == only
    return True


def _type_of(cid):
    ci = B.card_info(cid) if cid else None
    return (ci or {}).get('type') or 0


def is_terminal(cid):
    """额外卡组的「终端」：同步 / 超量 / 连接。融合和仪式不算（素材条件不同）。"""
    t = _type_of(cid)
    return bool(t & (TYPE_SYNCHRO | TYPE_XYZ | TYPE_LINK))


def _xyz_mats(cid):
    """超量素材数：从卡面 `4星怪兽×2` 里取。

    🔴 不写死 2 —— 「No.16 色之支配者」是 ×3，按 2 判会把"素材不够"误判成"能做"，
       于是白保护一只其实用不上的怪。
    """
    import re
    txt = B.desc(cid) or ''
    m = re.search(r'怪兽\s*[×xX＊*]\s*(\d+)', txt)
    if m:
        try:
            return max(1, min(5, int(m.group(1))))
        except ValueError:
            pass
    return _XYZ_DEFAULT_MATS


def usable_as_material(cid):
    """这只怪能不能当同步/超量素材。

    🔴 超量怪有**阶级**没有等级，连接怪没有等级 —— 两者都当不了素材。
       它们的 `level` 字段里存的是阶级/连接数，直接拿去求和会算出
       "希望皇(阶级4) + 影武者(2) = 6 星同步"这种根本不存在的路线。
       实测表现：`key_piece` 把场上的蟑蠊（阶级4）当成关键件护着，
       21 局里出现了 6 次 —— 护住一只其实谁都用不上的怪。
    融合怪有等级、可以当同步素材（规则允许），所以不排除。
    """
    t = _type_of(cid)
    if not t & 0x1:                  # TYPE_MONSTER
        return False
    return not (t & (TYPE_XYZ | TYPE_LINK))


def pieces(state, include_hand=False):
    """可作为素材的怪：`{'id','tuner','level','zone'}`。

    场上只数**表侧**怪（里侧守备盖着的不能当同调/超量素材，这是规则）。
    `include_hand=True` 把手里能通召的怪也算进来 —— 只在"还有没有别的路"
    这种宽松判断里用。
    """
    b = B.Board(state)
    out = []
    up = []
    try:
        up = [c for c in b.my_faceup('mzone') if c and B.is_monster(c)]
        if not up:                       # 没有 zone_pos 的老 state → 退回全部
            up = b.my_monsters()
    except Exception:
        up = b.my_monsters()
    for cid in up:
        if not usable_as_material(cid):
            continue
        out.append({'id': cid, 'tuner': B.is_tuner(cid),
                    'level': B.level(cid), 'zone': 'mzone'})
    if include_hand:
        for cid in (b.me.get('hand') or []):
            cid = int(cid) if cid else 0
            if cid and usable_as_material(cid):
                out.append({'id': cid, 'tuner': B.is_tuner(cid),
                            'level': B.level(cid), 'zone': 'hand'})
    return out


def _synchro_ok(target_level, pcs):
    """1 只调整 + 1~2 只非调整，等级和 == 目标等级。"""
    if not target_level or target_level <= 0:
        return False
    tuners = [p for p in pcs if p['tuner'] and p['level']]
    others = [p for p in pcs if not p['tuner'] and p['level']]
    if not tuners or not others:
        return False
    for t in tuners:
        need = target_level - t['level']
        if need <= 0:
            continue
        # 单只非调整
        for o in others:
            if o['level'] == need and o is not t:
                return True
        # 两只非调整（只在 need 还能拆开时才试）
        if _MAX_SYNCHRO_NON_TUNER >= 2:
            for i in range(len(others)):
                for j in range(i + 1, len(others)):
                    if others[i]['level'] + others[j]['level'] == need:
                        return True
    return False


def _xyz_ok(rank, pcs, need):
    """N 只**同阶级**的怪，N == 卡面素材数。"""
    if not rank or rank <= 0:
        return False
    n = 0
    for p in pcs:
        if p['level'] == rank:
            n += 1
            if n >= need:
                return True
    return False


def can_make(tid, pcs):
    """这套素材能不能做出这个终端。不认识的额外卡一律 False。"""
    t = _type_of(tid)
    if not t:
        return False
    if t & TYPE_XYZ:
        return _xyz_ok(B.level(tid), pcs, _xyz_mats(tid))
    if t & TYPE_SYNCHRO:
        return _synchro_ok(B.level(tid), pcs)
    return False                              # 连接/融合/仪式不判


def terminals(state):
    """额外卡组里的终端（去重、保序）。state 缺 extra 时返回空。"""
    b = B.Board(state)
    seen, out = set(), []
    for raw in (b.me.get('extra') or []):
        try:
            cid = int(raw)
        except (TypeError, ValueError):
            continue
        if cid in seen or not is_terminal(cid):
            continue
        seen.add(cid)
        out.append(cid)
    return out


def reachable(state, include_hand=False):
    """现在能做出的终端列表。"""
    pcs = pieces(state, include_hand=include_hand)
    if not pcs:
        return []
    return [t for t in terminals(state) if can_make(t, pcs)]


def key_piece(cid, state, skill_key=None):
    """拿走这张卡之后，终端就一个都做不出来了 —— 它是唯一的关键件。

    只在"现在（只用场上表侧）已经有得做"的前提下才谈"拿走它就没有了"：
    本来就做不出来的话，"保护"没有意义，只会白白让决策变钝。
    """
    if not enabled_for(skill_key) or not cid:
        return False
    try:
        cid = int(cid)
    except (TypeError, ValueError):
        return False
    base = reachable(state, include_hand=False)
    if not base:
        return False
    pcs = [p for p in pieces(state, include_hand=False) if p['id'] != cid]
    if not pcs:
        return True
    left = [t for t in base if can_make(t, pcs)]
    return not left


def only_tuner(state):
    """场上表侧只有一只调整怪时返回它，否则 None。"""
    tuners = [p['id'] for p in pieces(state, include_hand=False) if p['tuner']]
    return tuners[0] if len(tuners) == 1 else None


def summary(state):
    """给审计/日志用的一行摘要。"""
    ready = reachable(state, include_hand=False)
    maybe = reachable(state, include_hand=True)
    return {'ready': [B.name(t) for t in ready],
            'maybe': [B.name(t) for t in maybe],
            'pieces': len(pieces(state, include_hand=False)),
            'tuners': len([p for p in pieces(state) if p['tuner']])}
