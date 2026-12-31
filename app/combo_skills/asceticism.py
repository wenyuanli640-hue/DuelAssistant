# -*- coding: utf-8 -*-
"""六武众的荒行（27821104）：「消耗证明」闸门。

## 规则来自 lua，不是卡面猜的

`./ygopro/script/c27821104.lua` 三处关键：

```lua
function c27821104.tfilter(c,atk,code,e,tp)
    return c:IsSetCard(0x103d) and not c:IsCode(code) and c:IsAttack(atk) ...
end
function c27821104.filter(c,e,tp)
    return c:IsFaceup() and c:IsSetCard(0x103d)
        and Duel.IsExistingMatchingCard(tfilter,tp,LOCATION_DECK,0,1,nil,c:GetAttack(),c:GetCode(),...)
end
...
    tc:RegisterEffect(e1)          -- e1 = PHASE_END 破坏
function c27821104.desop(e,...)
    Duel.Destroy(e:GetHandler(),REASON_EFFECT)     -- 炸的是 tc
```

由此得到三条硬事实：

1. **比较用 `GetAttack()` = 当前攻击力**，不是原本攻击力。
   所以「阴鬼在有其他六武众时是 1700」可以和原本 1700 的缘/伊郎配对 ——
   乍看反直觉，但这是 lua 的实际行为（`GetAttack` 带光环）。
2. **`not IsCode(code)` = 排除同名**。
3. 🔴 **结束阶段破坏的是 `tc`（你选的场上那只），不是特招出来的那只。**

第 3 条是整个闸门的立足点。所以「荒行的副作用」准确表述是：

> **你选的那只 tc 今天必须死。** 本回合把它同调 / 叠放 / 解放掉，它就
> 已经离场，结束阶段无事发生 → **零代价**；发完什么都不做，就是拿
> 1 张荒行 + 1 只怪，换 1 只活不到下回合的怪。

这也是用户「绝大部分情况不需要开」的量化说法：**没有消耗路径就别开**。

## 本卡组（1103 Six Samurai）的合法对子

| 场上 tc | 当前攻 | 卡组可拉 | 消耗路径 |
|---|---|---|---|
| 隐退者 61737116 | 400 | 影武者 1498130 | 3+2=5 同调 |
| 阴鬼 2511717（有其他六武众） | 1700 | 缘 75116619 / 伊郎 27782503 | 3+4=7 同调 |
| 辉斩 49721904 | 1800 | 斩次 95519486 | 4+4=8 叠放 / 同调需调整 |
| 辉斩（有 2 只其他） | 2100 | 师范 83039729 | —— |
| 缘 75116619 | 1700 | 伊郎 27782503 | 4+4=8 叠放 |

⚠️ 用户原始设计里的三个 case 有两处数值要纠正（见 `卡说明_使用指南.md`）：
· 「隐居者 400 ⇄ 影武者 200」→ 影武者原本攻是 **400**，成立。
· 「影木(场上 1700) ⇄ 缘 1700」→ **成立**（阴鬼光环计入当前攻）。
· 「鬼斩(伊郎 1700) → 斩次 1800」→ **不成立**，差 100；伊郎只能配缘。

## 开关

`YGO_ASCETICISM=0` 关掉整个闸门（A/B 用）。与 `YGO_CARD_NOTES` 分开：
关知识层会让闸门拿到空卡说明，测出来是「没测」而不是「没发生」。
"""
import itertools

from combo_skills import board as B

CARD = 27821104          # 六武众的荒行
SIX = 0x103d             # 「六武众」setcode

TYPE_MONSTER = 0x1
TYPE_TUNER = 0x1000
TYPE_SYNCHRO = 0x2000
TYPE_XYZ = 0x800000

# 本卡组里会改**自身**当前攻击力的六武众，值来自 c<id>.lua 的
# EFFECT_UPDATE_ATTACK。只登记实际会遇到的这两张，其余一律按原本攻算。
#   阴鬼：SetValue(1500)，条件「有其他六武众」→ 200 → 1700
#   辉斩：SetValue(300)，条件「自己以外有 2 只以上六武众」→ 1800 → 2100
_ATK_BOOST = {
    2511717: (1, 1500),      # 需要 >=1 只其他六武众
    49721904: (2, 300),      # 需要 >=2 只其他六武众
}


def enabled():
    """`YGO_ASCETICISM=0` 关掉整条闸门（A/B 用）。默认开。"""
    try:
        from combo_skills import tuning as _TU
        return _TU.flag('YGO_ASCETICISM')
    except Exception:
        import os
        v = os.environ.get('YGO_ASCETICISM')
        if v is None:
            return True
        return v.strip().lower() not in ('0', 'false', 'no', 'off', '')


def handles(cid):
    """这张卡是不是本模块管的那张。

    给 `tactics.activate_block_reason` 用：荒行带 `destroy` 标签
    （因为结束阶段要炸怪），会被「对手空场 + 我方有怪 ⇒ 大概率炸自己」
    那条拦下来。可在消耗证明成立时，这个"破坏"是可控的零代价 ——
    只有本卡能拿这条豁免，别的 destroy 卡一律不许蹭。
    """
    try:
        return int(cid) == CARD
    except (TypeError, ValueError):
        return False


# ---------------------------------------------------------------- 卡属性

def _info(cid):
    try:
        return B.card_info(int(cid)) or {}
    except Exception:
        return {}


def _type(cid):
    try:
        return int(_info(cid).get('type') or 0)
    except (TypeError, ValueError):
        return 0


def _level(cid):
    try:
        return int(_info(cid).get('level') or 0)
    except (TypeError, ValueError):
        return 0


def is_monster(cid):
    return bool(_type(cid) & TYPE_MONSTER)


def is_tuner(cid):
    return bool(_type(cid) & TYPE_TUNER)


def is_synchro(cid):
    return bool(_type(cid) & TYPE_SYNCHRO)


def is_xyz(cid):
    return bool(_type(cid) & TYPE_XYZ)


def base_atk(cid):
    try:
        return int(B.atk(int(cid)) or 0)
    except (TypeError, ValueError):
        return 0


# ---------------------------------------------------------------- 场面

def six_on_field(board):
    """我方场上**表侧**的六武众怪兽（荒行的合法 tc 池）。"""
    out = []
    for cid in board.my_faceup('mzone'):
        if is_monster(cid) and B.is_setcode(cid, SIX):
            out.append(int(cid))
    return out


def _others(mons, tc):
    return len([c for c in mons if c != tc])


def now_atk(board, cid, mons=None):
    """这只卡在场上的**当前**攻击力（只算本卡组会改攻的自身效果）。

    🔴 为什么必须算光环：荒行用 `GetAttack()` 比较，阴鬼站场时是 1700
       而不是 200。只按 cdb 原始攻匹配会漏掉「阴鬼 ⇄ 缘」这条主力线路。
    """
    atk = base_atk(cid)
    boost = _ATK_BOOST.get(int(cid))
    if not boost:
        return atk
    need, val = boost
    if mons is None:
        mons = six_on_field(board)
    return atk + val if _others(mons, cid) >= need else atk


# ---------------------------------------------------------------- 卡组内容

_DECK_CACHE = {}


def _deck_file():
    """本套牌的 .ydk 路径。env `YGO_DECK_FILE` 优先，否则用六武众默认卡组。"""
    import os
    p = os.environ.get('YGO_DECK_FILE')
    if p and os.path.exists(p):
        return p
    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    cand = os.path.join(root, 'duel_decks',
                        '1103-sample-Asceticism Six Samurai.ydk')
    if os.path.exists(cand):
        return cand
    try:
        import glob
        hits = sorted(glob.glob(os.path.join(root, 'duel_decks',
                                             '*Six Samurai*.ydk')))
        if hits:
            return hits[0]
    except Exception:
        pass
    return None


def deck_total():
    """卡组总表（只算 `#main`，多重集）。读一次缓存；拿不到返回 None。"""
    from collections import Counter
    p = _deck_file()
    if not p:
        return None
    if p in _DECK_CACHE:
        return _DECK_CACHE[p]
    c = Counter()
    try:
        zone = None
        with open(p, encoding='utf-8', errors='ignore') as f:
            for line in f:
                s = line.strip()
                if not s:
                    continue
                if s.startswith('#') or s.startswith('!'):
                    zone = s
                    continue
                if zone != '#main':
                    continue          # 额外卡组/副卡组不算"能搜到的"
                try:
                    c[int(s)] += 1
                except ValueError:
                    continue
    except OSError:
        return None
    _DECK_CACHE[p] = c
    return c


def deck_pool(board):
    """我方可用的**卡组内容**。

    🔴🔴 这里是本模块最容易踩空的一条：`state['p0']['deck']` **恒为空**。
       引擎只回传"看得见的位置"，卡组内容属于隐藏信息，proxy 不传。

       第一版直接读它 ⇒ `deck_pairs` 永远返回 [] ⇒ 实局 80 局荒行 **0 次
       发动**。而审计里躺着 37 条"被拦"，看上去闸门在管事，实际上是尺子
       根本量不到东西 —— 这正是本项目反复踩的"没测 ≠ 没发生"。

    所以：先用 state 的 deck（proxy 哪天补上就自动生效），没有就从 .ydk
    卡表减去**已见位置**（手卡 / 场上 / 墓地 / 除外）推出来。都拿不到
    返回 None —— 调用方必须当成"不知道"，按保守处理。
    """
    from collections import Counter
    raw = []
    for cid in (board.me.get('deck') or []):
        try:
            raw.append(int(cid))
        except (TypeError, ValueError):
            continue
    if raw:
        return raw

    submitted = board.state.get('submitted_deck')
    total = Counter(submitted['main']) if submitted is not None else deck_total()
    if total is None:
        return None
    seen = Counter()
    for z in ('hand', 'mzone', 'szone', 'grave', 'banished'):
        for cid in (board.me.get(z) or []):
            try:
                seen[int(cid)] += 1
            except (TypeError, ValueError):
                continue
    return list((total - seen).elements())


def deck_pairs(board, tc_cid, mons=None):
    """卡组里能被荒行拉出来的卡（同当前攻、不同名、六武众、是怪兽）。

    拿不到卡组内容时返回 [] —— **保守拒绝**。"不知道卡组有什么"
    不等于"卡组里没有"，但也不能反过来当成"有"就开。
    """
    pool = deck_pool(board)
    if pool is None:
        return []
    mons = six_on_field(board) if mons is None else mons
    want = now_atk(board, tc_cid, mons)
    out = []
    for cid in pool:
        if cid == int(tc_cid):
            continue                      # lua: not c:IsCode(code)
        if not is_monster(cid) or not B.is_setcode(cid, SIX):
            continue
        if base_atk(cid) != want:
            continue
        if cid not in out:
            out.append(cid)
    return out


# ---------------------------------------------------------------- 消耗路径

def _extra_of(board, pred):
    out = []
    extra = board.me.get('extra')
    submitted = board.state.get('submitted_deck')
    if not extra and submitted is not None:
        extra = submitted['extra']
    for cid in (extra or []):
        try:
            cid = int(cid)
        except (TypeError, ValueError):
            continue
        if pred(cid):
            out.append(cid)
    return out


def find_synchro(board, need, pool):
    """pool 里含 need 的素材组合，能否同调出额外卡组里的同步怪。

    返回 (目标卡号, 素材组合) 或 (None, None)。
    """
    by_lv = {}
    for cid in _extra_of(board, is_synchro):
        by_lv.setdefault(_level(cid), []).append(cid)
    if not by_lv:
        return (None, None)
    pool = list(dict.fromkeys(int(c) for c in pool))
    for r in (2, 3, 4):
        for combo in itertools.combinations(pool, r):
            if need not in combo:
                continue
            tuners = sum(1 for c in combo if is_tuner(c))
            # 同调要有调整，且不能全是调整（全调整没有非调整素材）
            if tuners < 1 or tuners >= r:
                continue
            lv = sum(_level(c) for c in combo)
            hit = by_lv.get(lv)
            if hit and lv > 0:
                return (hit[0], combo)
    return (None, None)


def find_xyz(board, need, pool):
    """pool 里和 need 同等级的另一只，能否叠出额外卡组里的 XYZ。"""
    by_rk = {}
    for cid in _extra_of(board, is_xyz):
        by_rk.setdefault(_level(cid), []).append(cid)
    if not by_rk:
        return (None, None)
    lv = _level(need)
    if lv <= 0 or lv not in by_rk:
        return (None, None)
    for other in pool:
        other = int(other)
        if other == need:
            continue
        if _level(other) == lv:
            return (by_rk[lv][0], (need, other))
    return (None, None)


def _proof_one(board, tc, mons, parsed):
    """单独评估「用 tc 当荒行目标」值不值。返回 dict。

    score 3 = tc 和拉出来的怪**都**能被消耗掉（最优，一般就是同调）
    score 2 = 只有 tc 能被消耗（拉出来的怪干站着，但 tc 不白死）
    score 0 = 都消耗不掉 → 拒绝
    """
    pairs = deck_pairs(board, tc, mons)
    if not pairs:
        return {'score': 0, 'why': 'no_deck_pair', 'tc': tc}

    best = {'score': 0, 'why': 'no_consume_path', 'tc': tc}
    # 场上除 tc 外还能当素材的怪（同调要两只以上时才用得上）
    others = [c for c in board.my_faceup('mzone') if is_monster(c)]

    for new in pairs:
        pool = others + [new]
        tgt, combo = find_synchro(board, tc, pool)
        if tgt is not None:
            sc = 3 if new in combo else 2
            if sc > best['score']:
                best = {'score': sc, 'path': 'synchro', 'tc': tc,
                        'new': new, 'extra': tgt, 'why': None}
        tgt, combo = find_xyz(board, tc, pool)
        if tgt is not None:
            # 叠放素材固定两只，new 一定在里面（tc 是另一只）
            if 3 > best['score']:
                best = {'score': 3, 'path': 'xyz', 'tc': tc,
                        'new': new, 'extra': tgt, 'why': None}
    return best


def proof(board, parsed=None, tc_cid=None):
    """消耗证明：现在开荒行会不会白亏。

    返回 dict：
      ok      True/False
      path    'lethal' / 'synchro' / 'xyz' / None
      tc      该选场上哪只当目标
      new     卡组里会拉出哪只
      extra   用掉的额外卡组终端
      why     拒绝原因（ok=False 时有值）
    """
    mons = six_on_field(board)
    if not mons:
        return {'ok': False, 'why': 'no_faceup_six', 'path': None}

    if tc_cid is not None:
        r = _proof_one(board, int(tc_cid), mons, parsed)
        r['ok'] = r['score'] >= 2
        return r

    best = None
    for tc in mons:
        r = _proof_one(board, tc, mons, parsed)
        if r['score'] < 2:
            continue
        # 同分保留先找到的（tc 池按场上 seq 顺序，稳定 → 可复现）
        if best is None or r['score'] > best['score']:
            best = r
    if best is None:
        return {'ok': False, 'why': 'no_consumable_target', 'path': None}
    best['ok'] = True
    return best


def lethal(board, parsed=None):
    """斩杀例外：本回合能直接打死，副作用无所谓。"""
    if not (parsed or {}).get('can_battle'):
        return False
    if board.opp_monsters():
        return False
    try:
        my = sum(base_atk(c) for c in board.my_monsters())
        opp_lp = int((board.lp or {}).get('p1', 8000))
    except (TypeError, ValueError):
        return False
    return my > 0 and my >= opp_lp


# ---------------------------------------------------------------- 对外闸门

_REJECT_SEEN = set()


def gate_ok(board, parsed=None):
    """给 `card_notes.cond_ok` 用：现在该不该开荒行。返回 (ok, why)。"""
    if not enabled():
        return (True, 'gate_off')
    if lethal(board, parsed):
        return (True, 'lethal')
    r = proof(board, parsed)
    if r.get('ok'):
        return (True, r.get('path'))
    why = r.get('why') or 'no_consumable_target'
    # 拒绝原因探针：闸门写完"0 次发动"到底是"没抽到"还是"每次都拦"，
    # 只看拦截计数分不出来。按 (原因, 场上怪) 去重，避免每步刷一条。
    try:
        mons = tuple(six_on_field(board))
        key = (why, mons)
        if key not in _REJECT_SEEN:
            _REJECT_SEEN.add(key)
            from combo_skills import audit as _A
            _A.record('asc_reject', why=why, turn=board.turn,
                      mons=[B.name(c) for c in mons],
                      deck=[B.name(int(c)) for c in (board.me.get('deck') or [])][:6])
    except Exception:
        pass
    return (False, why)


def _is_mine(c, state):
    con = c.get('con')
    if con is None:
        return False
    try:
        return (int(con) & 1) == (int((state or {}).get('mySeat', 0)) & 1)
    except (TypeError, ValueError):
        return False


HINTMSG_FACEUP = 500     # ygopro constant.lua；荒行的 SelectTarget 用的就是这个


def pick_target(cards, state, mn=1, mx=1, last_cid=None):
    """荒行发动后「选场上哪只当 tc」。返回 cards 下标；不是荒行场景返回 None。

    🔴 为什么要单独这个函数：荒行的 tc 是唯一的合法目标里最挑的一张 ——
       选错了（卡组里没有对子的那只）等于白白炸掉一只怪。而
       `choose_targets` 在「候选全是我方」时按"最没价值"排序，正好会挑中
       那只最没用的。必须在这里按「有没有对子 / 能不能消耗」重新排。

    🔴 识别条件只能靠 `last_cid`（刚发动的是哪张卡）。踩过两次：
       ① 用「候选里有六武众 + 卡组有对子」猜 → 「选王宫弹压」（候选里
          恰好有辉斩）被接管，该炸的弹压换成辉斩；
       ② 收紧成「候选全是六武众怪兽」→「六武众之理（解放一只六武众）」
          照样中招，把主力当祭品挑走；
       ③ 改用 hint==500 → 实局 hint 拿不到 500，`asc_target` 直接归零，
          荒行目标退回"最没价值"，反而更糟。
       结论：**只有「刚发动的就是荒行」这一个判据是可信的**。
    """
    if not cards or not enabled():
        return None
    if last_cid is None or int(last_cid) != CARD:
        return None
    if int(mn) != 1 or int(mx) != 1:
        return None
    b = B.Board(state)
    if not all(_is_mine(c, state) for c in cards):
        return None
    for c in cards:
        try:
            cid = int(c['id'])
        except (KeyError, TypeError, ValueError):
            return None
        if not is_monster(cid) or not B.is_setcode(cid, SIX):
            return None
    mons = six_on_field(b)
    if not mons:
        return None

    scored = []
    for i, c in enumerate(cards):
        cid = int(c['id'])
        if not deck_pairs(b, cid, mons):
            continue
        r = _proof_one(b, cid, mons, None)
        # 能消耗 > 消耗不掉；同分时**当前攻击力高的先选**（同攻要求下，
        # 攻高的那只通常就是主力，把它转成终端比留一只墙划算）
        scored.append((r['score'], now_atk(b, cid, mons), -i, i, r))
    if not scored:
        return None
    scored.sort(reverse=True)
    return scored[0][3]


def describe(board, parsed=None):
    """排查用的一段话：现在开荒行会拉什么、走哪条路。"""
    r = proof(board, parsed)
    if not r.get('ok'):
        return '荒行不可用：%s' % (r.get('why') or '?')
    return '荒行可行：%s，tc=%s → 拉 %s，用 %s' % (
        r.get('path'), B.name(r.get('tc')), B.name(r.get('new')),
        B.name(r.get('extra')) if r.get('extra') else '—')
