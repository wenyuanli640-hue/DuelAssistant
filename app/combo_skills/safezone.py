# -*- coding: utf-8 -*-
"""安全地带（38296564）的「三窗口」发动纪律 + 霞之谷的猎鹰（82199284）引爆线。

## 用户规则（2026-10-30 原话）

  ① 对方发动效果要破坏我方场上怪兽 → 安全地带选择自己**权重最高**的怪兽保护；
     有复数安全地带时按顺序保护权重次之的，**不可复数安全地带选同一只**。
  ② 对方将覆盖的这张卡选为效果对象时 → 这张卡选择**一张对手的怪兽**为对象发动。
  ③ 我方场上有猎鹰且没有被无效效果、对方场上有表侧表示怪兽 → 我方进入战斗阶段
     **优先发动**，选对方场上权重最高的怪兽；然后猎鹰攻击宣言**必须**把这张
     「以对方怪兽为对象的安全地带」弹回手牌（安全地带离场 → 破坏那只）。

## 为什么写死在代码里，而不是 combo 剧本

剧本 DSL 只能表达"什么条件下按顺序做第几步"，表达不了「三选一的窗口」
（protect / opp / 不发动），也表达不了"多张同名卡按权重依次选不同目标"。
这和荒行（`asceticism.py`）是同一类问题：**条件分支 + 目标约束**，只能写代码。

## 🔴 为什么拿不到"这张安全地带挂在谁身上"

`MSG_UPDATE_DATA` 的 query_flags 是 `0x00e81fff`，**不含** QUERY_TARGET_CARD(0x8000)
和 QUERY_EQUIP_CARD(0x4000)，引擎也不发 MSG_EQUIP。安全地带用的是
`SetCardTarget`（EFFECT_TYPE_TARGET），同样查不到。
⇒ 只能**自己登记**：每次由我们选目标时把 `(seq, cid)` 记下来；下一次选保护
对象时排掉它。登记只增不减，靠"那只怪已经不在场上"自动过期。

## 三个窗口的判据（全部来自事件消息，不靠猜）

  ① `lastChainSeat == 1`（刚上链的是对手的卡）+ 那张卡 `destroys=True`
     + 卡面里有「怪兽」（排除大风暴这种只炸魔陷的）+ 目标里有我方怪兽
     （不取对象的黑洞/地碎没有目标记录，按"我方有表侧怪"算）。
  ② 同上，但 `lastTargets` 里有一条 `side=0 / loc=魔陷区 / id=安全地带`
     且 `by` 是对手 ⇒ 对手点了这张卡。
  ③ 我方回合 + 战斗阶段 + 猎鹰表侧在场 + 场上没有技能抽取型无效
     + 对手有**表侧攻击表示**怪兽（安全地带 lua 只收 IsFaceup()+IsAttackPos()）。

## 猎鹰那条为什么必须拦

`c82199284.lua` 的 e1 是 EFFECT_ATTACK_COST：**攻击宣言时强制**把场上 1 张卡
（不能是它自己）弹回手 —— 不是"可以"。所以：
  · 没有"指向对手的安全地带"时，**不许派猎鹰攻击**（弹回来的必然是张好卡）；
  · 一旦派了，505 选卡**必须**点那张安全地带（点别的 = 白弹 + 那只怪还留着）。
"""
from combo_skills import audit
from combo_skills import board as B
from combo_skills import card_protect as CP
from combo_skills import card_value as CV
from combo_skills import protocol as P
from combo_skills import tuning as _TU

SAFE = 38296564          # 安全地带（永续陷阱）
FALCON = 82199284        # 霞之谷的猎鹰（4 星 攻 2000）

LOC_MZONE = 0x04
LOC_SZONE = 0x08
POS_ATTACK = 0x1         # 表侧攻击表示（POS_FACEUP_ATTACK）
POS_UP = 0x5             # 表侧（攻/守）
PHASE_BATTLE = 0x08

_ON = _TU.flag('YGO_SAFEZONE')

# 这张卡的专属簿记。
#  🔴 不并进 tactics 的 `_LAST_ACT`：那块是"最近一次发动"的跨模块上下文，
#     这里记的是"保护了谁 / 指向谁"，混在一起会互相踩。
_ST = {
    'turn': None,        # 最近一次发动安全地带的回合
    'mode': None,        # 'protect'（保护我方）/ 'opp'（指向对手）
    'seq': None,         # 发动的那张安全地带的 seq（能从事件里拿到才有）
    'protected': [],     # [[seq, cid], ...] 已被安全地带保护的我方怪兽
    'armed': None,       # {'seq': 安全地带 seq, 'target': 对手怪兽 cid}
    'falcon_turn': None, # 本回合派过猎鹰攻击
}


def reset():
    """新一局：全部清零（由 combos.reset_all 在 MSG_START 时调用）。"""
    _ST['turn'] = None
    _ST['mode'] = None
    _ST['seq'] = None
    _ST['protected'] = []
    _ST['armed'] = None
    _ST['falcon_turn'] = None


def on():
    return _ON


# ---------------------------------------------------------------- 小工具
def _owner(c, st):
    """候选卡的归属：'me' / 'opp' / None（信息不足，不猜）。"""
    con = c.get('con')
    my = (st or {}).get('mySeat')
    if con is None or my is None:
        return None
    try:
        return 'me' if (int(con) & 1) == (int(my) & 1) else 'opp'
    except (TypeError, ValueError):
        return None


def _pos_map(b, side, zone='mzone'):
    zp = (b.state or {}).get('zone_pos') or {}
    d = zp.get('p0' if side == 'me' else 'p1') or {}
    raw = d.get(zone) or {}
    out = {}
    for k, v in raw.items():
        try:
            out[int(k)] = v
        except (TypeError, ValueError):
            continue
    return out


def _mzone_pairs(b, side):
    """该侧怪兽区 [(seq, cid, pos), ...]。

    🔴 为什么不能直接用 `enumerate(my_mzone())`：state 里的区域是**压缩过的
       列表**（`sorted(d.items())` 只留占位），中间空了格子时下标 ≠ 格子号。
       而 SelectCard 候选里的 `seq` 是**真实格子号**，两者混用会让
       "这张已经被保护了"永远对不上。能拿到 `zone_pos` 的键（就是真实 seq）
       时按它对；拿不到才退回下标。
    """
    ids = b.my_mzone() if side == 'me' else b.opp_mzone()
    pm = _pos_map(b, side)
    seqs = sorted(pm.keys())
    if seqs and len(seqs) == len(ids):
        return [(s, cid, pm.get(s)) for s, cid in zip(seqs, ids)]
    return [(i, cid, pm.get(i)) for i, cid in enumerate(ids)]


def _szone_pairs(b):
    """我方魔陷区 [(seq, cid), ...]（用来确认"那张安全地带还在不在原格子"）。"""
    ids = b.my_szone()
    pm = _pos_map(b, 'me', 'szone')
    seqs = sorted(pm.keys())
    if seqs and len(seqs) == len(ids):
        return [(s, cid) for s, cid in zip(seqs, ids)]
    return list(enumerate(ids))


def _attack_pos(b, side):
    """该侧**表侧攻击表示**的怪兽 [(seq, cid), ...]。

    🔴 姿势缺失（老 state / 短块）时**按攻击表示算**：安全地带的合法目标
       比"能确认的"多，宁可让引擎在 SelectCard 那头再筛，也不要因为信息
       缺失把这条规则静默关掉（项目里踩过太多次"闸门因缺信息恒 False"）。
    """
    out = []
    for seq, cid, pos in _mzone_pairs(b, side):
        # 🔴 cid=0 的**要留下**：怪兽区里有格子、卡号未知（报文没给），
        #    它仍然是"表侧攻表的怪兽"。按卡库查不到就丢掉，等于把
        #    安全地带的目标池清空 —— 12 局 sz_falcon_attack=0 的一半原因。
        if cid and not B.is_monster(cid):
            continue
        if pos is not None:
            try:
                if not (int(pos) & POS_ATTACK):
                    continue
            except (TypeError, ValueError):
                pass
        out.append((seq, cid))
    return out


def _resolve(c, b, st):
    """候选卡的**真实卡号**：报文里的 `id` 可能是 0，靠 (loc, seq) 回查 state。

    🔴🔴 2026-10-30 真局（`logs/sz_probe.txt` 第 2600 行）：
       `[提示码 522] 候选=[(82199284, 4, 1, '0x1'), (0, 4, 0, '0x1')]`
       对手那只表侧攻表怪兽的卡号在 SelectCard 里是 **0**。第一版直接
       `if not B.is_monster(cid): continue` ⇒ 候选池空 ⇒ 不选 ⇒ 安全地带
       发动了却没有目标 ⇒ 猎鹰那条线整条静默死掉（12 局 sz_falcon_attack=0）。
       `B.is_monster(0)` 为 False 是**卡库查不到**，不是"这不是怪兽"。

    回查顺序：报文 id > state 的 (loc, seq) 对位 > 0（未知，交给调用方按
    中性值处理，绝不因此丢候选）。
    """
    try:
        cid = int(c.get('id') or 0)
    except (TypeError, ValueError):
        cid = 0
    if cid > 0:
        return cid
    side = _owner(c, st)
    if side is None:
        return 0
    loc = c.get('loc')
    try:
        seq = int(c.get('seq'))
    except (TypeError, ValueError):
        return 0
    if loc in (None, LOC_MZONE):
        for s, c2, _p in _mzone_pairs(b, side):
            if s == seq:
                return c2 or 0
    if loc in (None, LOC_SZONE) and side == 'me':
        for s, c2 in _szone_pairs(b):
            if s == seq:
                return c2 or 0
    return 0


def _is_monster_slot(c, cid):
    """这张候选能不能当"怪兽"看。

    卡号查得到就按卡库判；查不到（cid=0）时**只认同怪兽区**（`loc=0x04`）
    的格子 —— 那是引擎已经筛过的候选，信息缺失不该把规则静默关掉。
    """
    if cid:
        return bool(B.is_monster(cid))
    return c.get('loc') == LOC_MZONE


def _destroys(cid):
    """这张卡的效果含"破坏"？卡库查不到 → False（宁可不发）。"""
    try:
        f = CP.fact(cid)
    except Exception:
        f = None
    return bool(f and f.get('destroys'))


def _negates(cid):
    """这张卡是"无效化"类（神之宣告/神之警告）？

    🔴 为什么要排掉：它们 `destroys=True`、又不取对象，长得和黑洞一模一样。
       但对手用神之宣告康我方一张魔法时，我方怪兽根本没危险 —— 这时候
       贴安全地带纯亏一张。`chain_tag` 是按卡面正文分类的，实测有效。
    """
    try:
        from . import tactics as _T
        return _T.chain_tag(cid) == 'negate'
    except Exception:
        return False


def _targets(st):
    return list((st or {}).get('lastTargets') or [])


def _opp_targets_safe(st):
    """对手这次效果的对象里，有没有这张**我方**的安全地带（里侧也认得）。"""
    my = (st or {}).get('mySeat')
    for t in _targets(st):
        if t.get('side') != 0:
            continue
        if t.get('loc') != LOC_SZONE:
            continue
        try:
            if int(t.get('id') or 0) != SAFE:
                continue
        except (TypeError, ValueError):
            continue
        by = t.get('by')
        if by is None:
            continue
        if my is not None:
            try:
                if (int(by) & 1) == (int(my) & 1):
                    continue        # 我方自己指定的，不算"对手点了这张卡"
            except (TypeError, ValueError):
                continue
        return True
    return False


def _safe_seq_from_targets(st):
    """对手点的那张安全地带在魔陷区第几格（用来在 505 时精确点它）。"""
    for t in _targets(st):
        if t.get('side') != 0 or t.get('loc') != LOC_SZONE:
            continue
        try:
            if int(t.get('id') or 0) == SAFE:
                return t.get('seq')
        except (TypeError, ValueError):
            continue
    return None


def seq_from_targets(st):
    """公开别名：给 `tactics.choose_chain` 记"发的是哪一格"用。"""
    return _safe_seq_from_targets(st)


def _destroys_my_monster(code, st):
    """对手这张卡是不是"要破坏我方场上的怪兽"。"""
    if not code or not _destroys(code) or _negates(code):
        return False
    txt = B.desc(code) or ''
    # 只炸魔陷的（大风暴）：卡面里根本没有「怪兽」两个字
    if '怪兽' not in txt:
        return False
    tg = _targets(st)
    if tg:
        # 取对象的：必须有一张是**我方怪兽**（旋风点我后场不算）
        return any(t.get('side') == 0 and t.get('loc') == LOC_MZONE for t in tg)
    # 不取对象的（黑洞/地碎/激流葬）：我方有表侧怪就算数
    return bool(B.Board(st).my_faceup('mzone'))


def _protected_seqs(b):
    """已登记且仍然有效的"被保护怪兽"：{(seq, cid)}。

    有效性 = 那张卡还在我方怪兽区。怪走了（被炸/被弹/被除外）就自动过期，
    不需要监听"安全地带离场"——它离场时本来就会把那只怪一起带走。

    🔴 卡号查不到（cid=0）时按**格子**判存活：`cid not in mz` 那边
       `mz` 是 `if c` 过滤过的，0 永远不在里面 ⇒ 登记当场就过期，
       两张安全地带会贴到同一只怪上。
    """
    mz = [c for c in b.my_mzone() if c]
    seats = {s for s, _c, _p in _mzone_pairs(b, 'me')}
    alive = []
    for item in _ST['protected'] or []:
        try:
            seq, cid = int(item[0]), int(item[1])
        except (TypeError, ValueError, IndexError):
            continue
        if cid:
            if cid not in mz:
                continue
        elif seq not in seats:
            continue
        alive.append([seq, cid])
    _ST['protected'] = alive
    return {(seq, cid) for seq, cid in alive}


def _protect_candidates(b):
    """还没被保护、且能当安全地带目标的**我方**怪兽：[(seq, cid), ...]。"""
    taken = _protected_seqs(b)
    return [(seq, cid) for seq, cid in _attack_pos(b, 'me')
            if (seq, cid) not in taken]


def _falcon_negated(b):
    """猎鹰的效果现在被无效了吗。

    本卡组自己就带 3 张**技能抽取**（82732705）—— 它在场时猎鹰的攻击代价
    效果整条被无效：攻击不付代价，也就**弹不回**安全地带。用户原话
    「猎鹰存在且**没有被无效效果**」正是指这个。
    """
    try:
        return bool(CP.field_null_src(b))
    except Exception:
        return False


def _can_bounce(b):
    """场上还有没有"指向对手怪兽的安全地带"（本局登记过 + 还在原格子）。"""
    a = _ST.get('armed')
    if not a:
        return None
    # 🔴 必须按**格子**确认，不能只判"我方魔陷区里还有没有一张安全地带"：
    #    那张被旋风拆掉、只剩另一张（保护我方怪的）时，凭后者就会派猎鹰
    #    出击，然后在 505 里弹错卡 —— 一弹就把自己的怪炸了。
    seq = a.get('seq')
    if seq is not None:
        try:
            seq = int(seq)
        except (TypeError, ValueError):
            return None
        if dict(_szone_pairs(b)).get(seq) != SAFE:
            return None
    elif SAFE not in b.my_faceup('szone'):
        return None
    tgt = a.get('target')
    tseq = a.get('tseq')
    # 「那只被点名的怪还在不在」：卡号查得到就按卡号，查不到按**格子**。
    # 🔴 只按卡号判会永远判否（报文里对手怪的 id 可能是 0）。
    alive = False
    if tgt:
        try:
            alive = int(tgt) in [int(x) for x in b.opp_mzone() if x]
        except (TypeError, ValueError):
            alive = False
    if not alive and tseq is not None:
        try:
            want = int(tseq)
        except (TypeError, ValueError):
            want = None
        if want is not None:
            alive = any(s == want for s, _c, _p in _mzone_pairs(b, 'opp'))
    if not alive:
        return None
    return a


# ---------------------------------------------------------------- 窗口判定
def chain_mode(b, st):
    """连锁时点该用哪个窗口。返回 (mode, why)；mode=None 表示"这一个不发"。

    mode: 'opp'（对手点了这张卡，指向对手怪兽）
          'protect'（对手要破坏我方怪兽，保护权重最高的那只）
    """
    st = st or {}
    if st.get('lastChainSeat') != 1:
        return None, 'not_opp_chain'
    if _opp_targets_safe(st):
        if not _attack_pos(b, 'opp'):
            return None, 'no_opp_target'
        return 'opp', 'opp_targets_this'
    code = st.get('lastChainCode')
    if not code:
        return None, 'no_chain_code'
    if not _destroys_my_monster(code, st):
        return None, 'not_destroy_my_monster'
    if not _protect_candidates(b):
        return None, 'nothing_to_protect'
    return 'protect', 'would_destroy_my_monster'


def battle_ready(b, st):
    """战斗阶段窗口（③）成不成立。"""
    st = st or {}
    if b.turn_player != 0:
        return False
    try:
        if not (int(st.get('phase') or 0) & PHASE_BATTLE):
            return False
    except (TypeError, ValueError):
        return False
    if FALCON not in b.my_faceup('mzone'):
        return False
    if _falcon_negated(b):
        return False
    return bool(_attack_pos(b, 'opp'))


def idle_ok(b):
    """主阶段（SelectIdleCmd）能不能主动发安全地带。

    🔴 用户规则里**没有**"主阶段自己贴一张"这个窗口：③ 明确写的是
       「我方进入战斗阶段优先发动」。主阶段发出去 = 既没保护到挨打的怪，
       也没猎鹰去弹它，纯浪费一张限定卡。
    """
    st = (b.state or {}) if b is not None else {}
    try:
        if not (int(st.get('phase') or 0) & PHASE_BATTLE):
            return False
    except (TypeError, ValueError):
        return False
    return battle_ready(b, st)


def note_activation(b, mode, seq=None):
    """记下"刚发动的这张安全地带是哪个窗口、在第几格"。"""
    _ST['turn'] = b.turn
    _ST['mode'] = mode
    _ST['seq'] = seq


# ---------------------------------------------------------------- 战斗阶段
def battle_activate(parsed, b, st):
    """③：战斗阶段优先发动安全地带（选对手权重最高的那只）。

    返回应答字节 / None。只在 `SelectBattleCmd` 的 activable 里有安全地带、
    且窗口成立时动手 —— 这是"优先"两个字的落点：排在所有攻击之前。
    """
    if not _ON:
        return None
    if not battle_ready(b, st):
        return None
    for c in parsed.get('activable') or []:
        try:
            if int(c.get('id') or 0) != SAFE:
                continue
        except (KeyError, TypeError, ValueError):
            continue
        note_activation(b, 'opp', c.get('seq'))
        try:
            from . import tactics as _T
            _T._note_activate(SAFE, b.turn, where='battle')
        except Exception:
            pass
        audit.record('sz_activate', turn=b.turn, cid=SAFE,
                     name=B.name(SAFE), seq=c.get('seq'),
                     falcon=bool(FALCON in b.my_faceup('mzone')),
                     opp=[B.name(x) for x in b.opp_faceup('mzone')][:4])
        return P.enc_battle(c['index'], P.BATTLE['Activate'])
    return None


def falcon_attack(parsed, b, st):
    """③ 后半：安全地带已指向对手怪兽 ⇒ 派猎鹰去攻击（弹它回来炸掉目标）。

    必须排在规则基础的"只派打得过的怪"前面：猎鹰 2000 常常打不过对面
    那只（正因为它强才被安全地带点名），可这一拳的价值根本不在战破 ——
    弹回安全地带 = 直接破坏那一只。
    """
    if not _ON:
        return None
    if _can_bounce(b) is None:
        return None
    for c in parsed.get('attackable') or []:
        try:
            if int(c.get('id') or 0) != FALCON:
                continue
        except (KeyError, TypeError, ValueError):
            continue
        _ST['falcon_turn'] = b.turn
        try:
            from . import tactics as _T
            _T._remember_attacker(b.turn, FALCON)
        except Exception:
            pass
        audit.record('sz_falcon_attack', turn=b.turn, cid=FALCON,
                     name=B.name(FALCON), target=_ST['armed'].get('target'),
                     direct=bool(c.get('direct')))
        return P.enc_battle(c['index'], P.BATTLE['Attack'])
    return None


def filter_attackable(atk_list, b):
    """猎鹰没有"可弹的对手安全地带"时，从攻击候选里剔掉。

    `EFFECT_ATTACK_COST` 是**强制**代价（见 c82199284.lua），没有这条
    剔除，猎鹰每次攻击都会白弹自己一张卡 —— 用户看到的就是"明明能打，
    打完自己少一张"。
    例外：场上有技能抽取 ⇒ 猎鹰效果被无效 ⇒ 不付代价，照常打。
    """
    if not _ON or not atk_list:
        return atk_list
    if _can_bounce(b) is not None or _falcon_negated(b):
        return atk_list
    out = []
    for c in atk_list:
        try:
            if int(c.get('id') or 0) == FALCON:
                continue
        except (KeyError, TypeError, ValueError):
            pass
        out.append(c)
    return out


# ---------------------------------------------------------------- 选目标
def pick(cards, b, st, hint, take):
    """SelectCard 阶段：安全地带的"选对象"和猎鹰的"弹回手"。

    返回下标列表 / None（不插手，交回默认）。
    """
    if not _ON or not cards:
        return None
    if int(hint or 0) == 505:
        return _bounce_pick(cards, b)
    if take != 1:
        return None
    try:
        from . import tactics as _T
        act = _T.last_activate((st or {}).get('turn'))
    except Exception:
        act = None
    if act != SAFE:
        return None
    mode = _ST['mode'] if _ST['turn'] == b.turn else None
    if not mode:
        return None
    want = 'me' if mode == 'protect' else 'opp'
    taken = _protected_seqs(b) if mode == 'protect' else set()
    taken_seq = {s for s, _c in taken}
    taken_cid = {c for _s, c in taken if c}
    pool = []
    for c in cards:
        if _owner(c, st) != want:
            continue
        cid = _resolve(c, b, st)
        if not _is_monster_slot(c, cid):
            continue
        pos = c.get('pos')
        if pos is not None:
            try:
                if not (int(pos) & POS_ATTACK):
                    continue
            except (TypeError, ValueError):
                pass
        try:
            seq = int(c.get('seq'))
        except (TypeError, ValueError):
            seq = None
        if mode == 'protect':
            # 🔴 按**格子**排重，卡号只做兜底：对手/我方怪物卡号查不到（cid=0）
            #    时按卡号排重会漏，同一只怪就被两张安全地带先后贴上。
            if seq in taken_seq or (cid and cid in taken_cid):
                continue
            score = CV.value(cid)
        else:
            score = CV.threat(cid)
        pool.append((score, c, cid, seq))
    if not pool:
        return None
    pool.sort(key=lambda t: -t[0])
    score, c, cid, seq = pool[0]
    # 🔴 用完就清窗口：`_LAST_ACT` 是粘性的，下一个 SelectCard（比如三眼怪
    #    遗言检索、或者对手结算完轮到我方某个效果选目标）不该再按安全地带
    #    的口径选人。
    _ST['mode'] = None
    if mode == 'protect':
        if seq is not None:
            _ST['protected'].append([seq, cid])
        else:
            try:
                _ST['protected'].append([int(c.get('seq')), cid])
            except (TypeError, ValueError):
                pass
        audit.record('sz_pick', turn=b.turn, cid=SAFE, mode='protect',
                     got=(B.name(cid) if cid else '(未知)'),
                     score=round(score, 2),
                     n=len(cards), prot=len(_ST['protected']))
    else:
        safe_seq = _ST.get('seq')
        if safe_seq is None:
            safe_seq = _safe_seq_from_targets(st)
        # `tseq` = 被点名那只对手怪的**格子号**。卡号可能是 0（报文不给），
        # 只靠卡号在 `_can_bounce` 里核对"它还在不在"会永远判否。
        _ST['armed'] = {'seq': safe_seq, 'target': cid, 'tseq': seq}
        audit.record('sz_pick', turn=b.turn, cid=SAFE, mode='opp',
                     got=(B.name(cid) if cid else '(未知)'),
                     score=round(score, 2),
                     n=len(cards), seq=safe_seq, tseq=seq)
    return [c['index']]


def _bounce_pick(cards, b):
    """505（HINTMSG_RTOHAND）：猎鹰的攻击代价，点那张指向对手的安全地带。

    找不到就**不插手**（交回默认的"最便宜"排序）——绝不能退而求其次去弹
    一张保护我方怪兽的安全地带：那等于自己炸自己一只怪。
    """
    a = _can_bounce(b)
    if a is None:
        return None
    # 🔴 必须是**本回合**由猎鹰的攻击宣言引出来的那一次 505。
    #    别的卡（强脱/月之书那一类）也会发 505，不认攻击者就会替它们
    #    把一张好端端的安全地带弹回手（顺带炸掉它保护的那只怪）。
    if _ST.get('falcon_turn') != b.turn:
        return None
    want = a.get('seq')
    cand = []
    for c in cards:
        try:
            if int(c.get('id') or 0) != SAFE:
                continue
        except (KeyError, TypeError, ValueError):
            continue
        if c.get('loc') not in (None, LOC_SZONE):
            continue
        pos = c.get('pos')
        if pos is not None:
            try:
                if not (int(pos) & POS_UP):
                    continue
            except (TypeError, ValueError):
                pass
        cand.append(c)
    hit = None
    if want is not None:
        for c in cand:
            if c.get('seq') == want:
                hit = c
                break
    if hit is None and len(cand) == 1:
        # 只有一张表侧安全地带 ⇒ 就是它（seq 对不上多半是格子号缺失）
        hit = cand[0]
    if hit is None:
        return None
    audit.record('sz_bounce', turn=b.turn, cid=SAFE,
                 name=B.name(SAFE), seq=hit.get('seq'),
                 target=a.get('target'), n=len(cards))
    # 弹回去之后这张就不在场上了（结算时破坏它指定的怪）⇒ 簿记立刻清掉，
    # 免得多张安全地带时把"指向对手"误认成还挂着。
    _ST['armed'] = None
    return [hit['index']]
