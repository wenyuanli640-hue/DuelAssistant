# -*- coding: utf-8 -*-
"""棋盘状态助手：把 external policy 的 state 读成"局势"，让决策不再无脑。

state 结构（WindBot ExternalPolicyClient.CaptureState，已读源码确认）:
    p0 = 自己   （AIUtil.cs:16 / Executor.cs:34  Bot = Duel.Fields[0]）
    p1 = 对手
    每个 player: {hand, deck, extra, mzone, szone, grave, banished} 都是**卡 ID 数组**
    lp: {p0, p1}   另有 turn / turnPlayer / phase

⚠️ state 只有卡 ID，**没有 ATK / 攻击表示 / 表里侧**。
   ATK 一律用本机 cards.cdb 按 ID 查（见 _ensure）。
"""
import os
import sqlite3
import sys
import threading
from combo_skills import tuning as _TU

# 保证无论从哪个工作目录启动，都能 import 到根目录下的 paths.py
_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

# cards.cdb 位置统一问 paths.py（换机器/换安装目录不用改代码）。
# 下面这份只是 paths 不可用时的最后回退。
_CDB_CANDIDATES = [
    r'./ygopro2/cdb/cards.cdb',
    r'./ygopro/cdb/cards.cdb',
    r'./ygopro/cards.cdb',
]


def _find_cdb():
    """按优先级找卡库：环境变量 → paths.py 探测 → 旧候选列表。"""
    env = _TU.text('YGO_CDB') or None
    if env and os.path.isfile(env):
        return env
    try:
        import paths as _P
        p = _P.cdb_path()
        if p and os.path.isfile(p):
            return p
    except Exception:
        pass
    return next((p for p in _CDB_CANDIDATES if os.path.exists(p)), None)

# 🔴 必须是 RLock：`_ensure()` 持锁时会调 `_open_conn()`，而后者也要这把锁
#    （同一个线程重入）。用普通 Lock 会直接死锁，界面一查卡就永远卡住。
_lock = threading.RLock()     # 全表载入（_ensure）+ 建连接用
_q_lock = threading.Lock()    # 串行化共享 sqlite 连接上的查询
_cards = None        # id -> dict(atk, def, type, level, name)  ← **全表**
_one = {}            # id -> dict(...)  ← 按需查到的单卡（界面/决策都走这里）
_miss = set()        # 查过但库里没有的卡号：别再反复打 SQL
_conn = None         # 共享只读连接（check_same_thread=False + _q_lock）
_cdb_used = None


def reset_card_database():
    """Drop cached data after switching game clients in Settings."""
    global _cards, _conn, _cdb_used
    with _lock, _q_lock:
        if _conn is not None:
            _conn.close()
        _conn = _cards = _cdb_used = None
        _one.clear()
        _miss.clear()

# 我方区域（用于判断"这张卡是不是我的"）
_MY_ZONES = ('hand', 'deck', 'extra', 'mzone', 'szone', 'grave', 'banished')


_SELECT_ONE = ("SELECT d.id,d.type,d.atk,d.def,d.level,d.race,d.attribute,"
               "d.setcode,d.alias,t.name,t.desc "
               "FROM datas d LEFT JOIN texts t ON d.id=t.id WHERE d.id=?")


def _row_info(r):
    """sqlite 一行 → card_info 的 dict（全表载入和按需查询共用同一形状）。"""
    return {'atk': r['atk'], 'def': r['def'],
            'type': r['type'], 'level': r['level'],
            'race': r['race'], 'attribute': r['attribute'],
            'setcode': r['setcode'], 'alias': r['alias'],
            'name': r['name'],
            # desc = 官方卡面效果文本。tactics.py 靠它自动给卡分类
            # （全场破坏/只炸对方/召唤触发…），不用为每张卡手写规则。
            'desc': r['desc'] or ''}


def _open_conn():
    """共享只读连接（惰性建）。建不起来就返回 None，调用方按"卡库缺失"降级。

    🔴 `check_same_thread=False` + `_q_lock`：决策线程、界面线程、预热线程
       都会查同一张表；sqlite 连接不是线程安全的，必须串行化。
    """
    global _conn, _cdb_used
    if _conn is not None:
        return _conn
    with _lock:
        if _conn is not None:
            return _conn
        path = _find_cdb()
        if path is None:
            return None
        try:
            c = sqlite3.connect(path, check_same_thread=False)
            c.row_factory = sqlite3.Row
            _conn = c
            if _cdb_used is None:
                _cdb_used = path
        except Exception:                            # noqa: BLE001
            _conn = None
    return _conn


def _ensure():
    """把**整张** cards.cdb 拉进内存。

    ⚠️ 只有真的需要"遍历所有卡"的地方才该调它：
       `db_ready()`（预热）、`announce_cards()`（WindBot 的 announce 语义）、
       `nl_combo` / `replay_*` 这些离线工具。
    🔴 界面里查一张卡**不要**走这里 —— 见 `card_info()`。
    """
    global _cards
    if _cards is not None:
        return
    with _lock:
        if _cards is not None:
            return
        conn = _open_conn()
        if conn is None:
            _cards = {}
            return
        try:
            with _q_lock:
                rows = conn.execute(
                    "SELECT d.id,d.type,d.atk,d.def,d.level,d.race,d.attribute,"
                    "d.setcode,d.alias,t.name,t.desc "
                    "FROM datas d JOIN texts t ON d.id=t.id").fetchall()
            _cards = {int(r['id']): _row_info(r) for r in rows}
        except Exception:                            # noqa: BLE001
            _cards = {}


def db_ready():
    _ensure()
    return bool(_cards)


def db_size():
    """已载入的卡数（没全表载就是 `len(_one)`）。给启动日志用。"""
    if _cards is not None:
        return len(_cards)
    return len(_one)


def db_path():
    return _cdb_used or _find_cdb()


def card_info(cid):
    """单卡信息。**按需查询**，绝不为了查一张卡而拉全表。

    🔴 2026-11-02：以前这里第一行就是 `_ensure()` ⇒ 界面只要显示一列卡名，
       就得 fetchall 整张 cdb（7.7MB / 约 0.5s / 30MB 内存），
       「卡组战术包」第一次打开就卡在 2s 掉不下来。
       现在顺序是：单卡缓存 → 已载入的全表 → **单条 SQL**（走主键索引）。
    """
    try:
        k = int(cid)
    except (TypeError, ValueError):
        return None
    with _lock:
        return _cached_card_info(k)


def _cached_card_info(k):
    v = _one.get(k)
    if v is not None:
        return v
    if _cards is not None:
        v = _cards.get(k)
        if v is not None:
            _one[k] = v
        return v
    if k in _miss:
        return None
    conn = _open_conn()
    if conn is None:
        return None
    try:
        with _q_lock:
            row = conn.execute(_SELECT_ONE, (k,)).fetchone()
    except Exception:                                # noqa: BLE001
        return None
    if row is None:
        _miss.add(k)
        return None
    v = _row_info(row)
    _one[k] = v
    return v


def atk(cid):
    """怪兽攻击力；非怪兽/未知返回 None（调用方要区分"没有"和"不知道"）。"""
    ci = card_info(cid)
    if ci is None:
        return None
    if not (ci['type'] & 0x1):      # 0x1 = 怪兽
        return None
    return ci['atk'] if ci['atk'] is not None else None


def is_monster(cid):
    ci = card_info(cid)
    return bool(ci and (ci['type'] & 0x1))


def defence(cid):
    """怪兽守备力；非怪兽/未知返回 None。

    为什么需要它：判断"该攻击表示还是守备表示"必须同时看攻和守。
    只看攻击力就会出现「500/2000 的墙怪被攻击表示召唤」这种白送。
    """
    ci = card_info(cid)
    if ci is None or not (ci['type'] & 0x1):
        return None
    return ci['def'] if ci['def'] is not None else None


TYPE_EFFECT = 0x20


def is_effect(cid):
    """效果怪兽（type 位 0x20）。通常怪兽为 False。

    用途：解放/祭品时优先解放**没有效果的**怪 —— 效果怪可能带检索、
    展开、压制，解放掉等于自断。以前完全不区分，随机解放。
    """
    ci = card_info(cid)
    if ci is None or not (ci['type'] & 0x1):
        return False
    return bool(ci['type'] & TYPE_EFFECT)


TYPE_TUNER = 0x1000


def is_tuner(cid):
    """调整怪。⚠️ 类型位是 0x1000，不是 0x10（0x10 是效果怪兽）。

    为什么单独判它：调整怪盖下去（里侧守备）**不能当同步素材**，
    所以"打不过就盖放"这条对调整怪是错的 —— 盖了等于废掉一次同步机会。
    """
    ci = card_info(cid)
    return bool(ci and (ci['type'] & TYPE_TUNER))


def name(cid):
    ci = card_info(cid)
    return ci['name'] if ci else str(cid)


def desc(cid):
    """官方卡面效果文本（cards.cdb 的 texts.desc）。卡库缺失时返回空串。"""
    ci = card_info(cid)
    return (ci or {}).get('desc') or ''


def level(cid):
    ci = card_info(cid)
    return ci['level'] if ci else None


class Board:
    """包装一次 state，提供"谁在场、谁攻击力高"这类判断。"""

    def __init__(self, state):
        st = state or {}
        self.state = st
        self.me = st.get('p0') or {}
        self.opp = st.get('p1') or {}
        self.lp = st.get('lp') or {}
        self.turn = st.get('turn', 0)
        self.turn_player = st.get('turnPlayer', 0)
        self.phase = st.get('phase', 0)

    # ---- 基本访问 ----
    def _ids(self, side, zone):
        v = self.me.get(zone) if side == 'me' else self.opp.get(zone)
        return [int(x) for x in (v or []) if x is not None]

    # ---- 姿势（表侧/里侧）----
    # POS_FACEUP=0x5、POS_FACEDOWN=0xa（ygopro script/constant.lua）
    _UP_MASK = 0x5
    _DOWN_MASK = 0xa

    def _pos_map(self, side, zone):
        """该侧该区域 {seq: pos}。没有 zone_pos 的老 state 返回空 dict。"""
        zp = (self.state or {}).get('zone_pos') or {}
        d = zp.get('p0' if side == 'me' else 'p1') or {}
        m = d.get(zone) or {}
        out = {}
        for k, v in m.items():
            try:
                out[int(k)] = v
            except (TypeError, ValueError):
                continue
        return out

    def _faceup_ids(self, side, zone):
        """该侧该区域里**表侧**的卡 id 列表。

        🔴 关键：**不知道姿势的按表侧算**。duel_state 在拿不到 pos 的短块里会
           主动不记，那时候"没有记录"≠"里侧" —— 一律当成表侧，免得闸门因为
           信息缺失而静默失效（静默失效比误判更难查）。
        """
        ids = self._ids(side, zone)
        pm = self._pos_map(side, zone)
        if not pm:
            return ids
        out = []
        for i, cid in enumerate(ids):
            p = pm.get(i)
            if p is None or (int(p) & self._UP_MASK):
                out.append(cid)
        return out

    def my_faceup(self, zone='szone'):
        """我方某区域里表侧的卡 id（zone: 'mzone' / 'szone'）。"""
        return self._faceup_ids('me', zone)

    def my_faceup_field(self):
        """我方场上（怪兽区 + 魔陷区）**表侧**的全部卡 id。

        给 `[战斗] 需要在场` 用：盖着的安全地带弹回手是纯浪费（它还没指定过
        任何怪兽），所以"需要在场"必须是指表侧在场 —— 里侧的卡在 state 里
        也有真实卡号，只靠 id 判断分不出来。
        """
        return self.my_faceup('mzone') + self.my_faceup('szone')

    def my_mzone(self):
        return self._ids('me', 'mzone')

    def opp_mzone(self):
        return self._ids('opp', 'mzone')

    def my_monsters(self):
        return [c for c in self.my_mzone() if is_monster(c)]

    def opp_monsters(self):
        return [c for c in self.opp_mzone() if is_monster(c)]

    def opp_faceup(self, zone='mzone'):
        """对手该区域里**表侧**的卡 id（zone: 'mzone' / 'szone'）。

        🔴 和 `opp_monsters()` 的区别决定了一批"取对象"卡该不该发：
           `opp_monsters()` 把里侧盖放的怪也算进来（它只是未知的卡），
           而「月之书」「真六武众-缘」这类卡的效果要求目标是**表侧表示**。
           2026-10-25 用户实测：开局对手盖了一怪，AI 判「对手有怪」就发动
           月之书，而当时唯一的合法目标是自己刚通召的阴鬼 → 盖自己，
           当回合的 2+3 同调直接断了。
        """
        return self._faceup_ids('opp', zone)

    def opp_faceup_monsters(self):
        """对手**表侧表示**的怪兽。取对象卡只在对手这里非空时才值得发。"""
        return [c for c in self.opp_faceup('mzone') if c and is_monster(c)]

    def my_grave(self):
        """我方墓地卡 id 列表（顺序 = 墓地顺序，最上面在后）。

        用途：判断「以墓地卡为代价」的效果值不值得发 —— 真六武众-缘要
        除外墓地 2 只六武众，把墓地掏空后诸刃/背水就彻底没素材了。
        """
        return self._ids('me', 'grave')

    def opp_grave(self):
        return self._ids('opp', 'grave')

    def opp_hidden(self):
        """对手区域里「有卡但不可知」的占位数量（cid=0）。

        对手里侧盖放的卡，服务器只给 0 —— 这是规则上正确的信息隐藏，
        但**"那里有张卡"本身是可见的**。不统计它就会出现：
          · 对手盖了两只里侧守备怪 → state 判成"对手空场"
          · 于是"空场必通招"被触发、或者战阶以为没威胁
        """
        return sum(1 for c in self.opp_mzone() if not c)

    def my_hidden(self):
        return sum(1 for c in self.my_mzone() if not c)

    def has_opp_pressure(self):
        """对手场上有没有能挡路的东西（明卡怪兽 + 未知里侧卡）。"""
        return bool(self.opp_monsters()) or self.opp_hidden() > 0

    def my_szone(self):
        """我方魔陷区卡 ID（判断后场是否已满 5 张，满了就别再盖）。"""
        return self._ids('me', 'szone')

    def opp_szone(self):
        return self._ids('opp', 'szone')

    def opp_backrow(self):
        """对手魔陷区**张数**（含里侧的 cid=0 占位）。

        里侧卡服务器只给 0，但"那儿盖着几张"本身是可见的 —— 这是判断
        "对手有没有坑/康，展开前要不要先拆"的唯一可用信号。
        """
        return len(self.opp_szone())

    def opp_hidden_backrow(self):
        """对手后场里**里侧（未知）**的张数。"""
        return sum(1 for c in self.opp_szone() if not c)

    def my_max_atk(self):
        vals = [a for a in (atk(c) for c in self.my_monsters()) if a is not None]
        return max(vals) if vals else 0

    def opp_max_atk(self):
        vals = [a for a in (atk(c) for c in self.opp_monsters()) if a is not None]
        return max(vals) if vals else 0

    def opp_threat(self):
        """对手场面的**最高威胁值**：每只怪取 max(攻击力, 守备力)，再取最大。

        为什么不能只看攻击力（`opp_max_atk`）：
          · 对手**守备表示**的墙怪，威胁是它的**守备力**。例如 500/2400 的怪，
            我方 1800 打上去既打不掉、还要吃 600 点反伤 —— 只看攻击力
            （500）就会误判成"打得过"。
          · 攻击表示的怪，威胁是攻击力（会被反打）。
        统一取 max(ATK, DEF) 后：攻击力 > 该值 ⇒ 打任何一只都不亏；
        否则一只都不打。代价是"对手有厚墙时不冒险"，收益是绝不白送 LP 和怪兽。

        ⚠️ 已知限制：这里用的是**卡面原始**攻守（cdb），不含场上装备/魔法造成的
        增减益 —— duel_state 目前只重建"哪张卡在哪个区域"，不记录实时攻守。
        所以当对手用收缩/装备改过数值时，仍可能低估威胁。要根治得解析
        MSG_UPDATE_DATA 里的 query 字段把实时攻守存进 state（已记为待办）。

        返回 None 表示**算不出来**（对手有怪但一张的打点都查不到）；
        返回 0 是合法值（例如效果遮蒙者 0/0 —— 打它没有任何风险）。
        """
        vals = []
        for c in self.opp_monsters():
            a, d = atk(c), defence(c)
            v = max([x for x in (a, d) if x is not None] or [None])
            if v is not None:
                vals.append(v)
        return max(vals) if vals else None

    def my_board_atk(self):
        return sum(a for a in (atk(c) for c in self.my_monsters()) if a is not None)

    def opp_board_atk(self):
        return sum(a for a in (atk(c) for c in self.opp_monsters()) if a is not None)

    def opp_lp(self):
        return int(self.lp.get('p1', 0) or 0)

    def my_lp(self):
        return int(self.lp.get('p0', 0) or 0)

    # ---- 归属判断 ----
    def owner(self, cid):
        """返回 'me' / 'opp' / 'both' / None。用于目标选择时避开自己的卡。"""
        cid = int(cid)
        mine = any(cid in self._ids('me', z) for z in _MY_ZONES)
        theirs = any(cid in self._ids('opp', z) for z in _MY_ZONES)
        if mine and theirs:
            return 'both'
        if theirs:
            return 'opp'
        if mine:
            return 'me'
        return None


# ---- 条件发动表：不满足条件就"别主动发动"，宁可留着 ----
# 直接对应用户抱怨的几张卡：黑洞自残、月之书盖自己、地碎乱用
CONDITIONAL_ACTIVATION = {
    53129443: 'wipe',               # 黑洞
    53582587: 'wipe',               # 激流葬
    44095762: 'need_opp_monster',   # 神圣防护罩 -反射镜力-
    14087893: 'need_opp_monster',   # 月之书
    97169186: 'need_stronger_opp',  # 地碎
}


def should_activate(cid, b):
    """这张卡现在值不值得主动发动？False = 不要发动。"""
    cond = CONDITIONAL_ACTIVATION.get(int(cid))
    if cond is None or b is None:
        return True
    if cond == 'wipe':
        # 清场卡：只有我方场面不优于对手时才开，否则是自残
        if not b.opp_monsters():
            return False                # 对手没怪，纯自残
        return b.opp_board_atk() >= b.my_board_atk()
    if cond == 'need_opp_monster':
        return len(b.opp_monsters()) > 0
    if cond == 'need_stronger_opp':
        return b.opp_max_atk() > b.my_max_atk()
    return True


def can_attack(attacker_atk, b):
    """我方怪兽能不能安全进攻？不撞更高的攻击力，也不撞更厚的守备力。

    🔴 以前是 `if not b.opp_monsters(): return True` —— 本地 state 解析失败
       （座位搞反、卡号查不到、区域没刷新）时会得到"对手空场"，于是无脑进攻；
       如果对手实际站着 2500 攻的怪，就是拿 800 攻的怪送死。
       现在这条只在**确实**看到对手 0 只怪兽时才放行，并且战阶还会用
       服务器给的 `direct` 标记二次确认（见 tactics.choose_battle）。
    """
    if attacker_atk is None or b is None:
        return False                   # 不知道自己打点 / 没有局面，保守
    opps = b.opp_monsters()
    if not opps:
        return True                    # 对手确实无怪 → 直击，没有风险
    threat = b.opp_threat()
    if threat is None:
        # 对手有怪但一张打点都查不到（卡库缺卡）⇒ 不赌
        return False
    return attacker_atk > threat


def attack_kills(attacker_atk, b):
    """这一下能否把对手打到 0（能则不必计较换怪）。"""
    if attacker_atk is None:
        return False
    return b.opp_lp() - attacker_atk <= 0


# ---- AnnounceCard：按 WindBot OnAnnounceCard 的栈机规则筛可用卡 ----
# 源码实证 GameBehavior.cs:1745-1884 + Opcodes.cs:5-17
_OP_ADD, _OP_SUB, _OP_MUL, _OP_DIV = 0x40000000, 0x40000001, 0x40000002, 0x40000003
_OP_AND, _OP_OR, _OP_NEG, _OP_NOT = 0x40000004, 0x40000005, 0x40000006, 0x40000007
_OP_ISCODE, _OP_ISSETCARD = 0x40000100, 0x40000101
_OP_ISTYPE, _OP_ISRACE, _OP_ISATTRIBUTE = 0x40000102, 0x40000103, 0x40000104

_announce_cache = {}


def _has_setcode(sc, code):
    """卡组的 setcode 字段是若干 16 位小端的并集；判断是否含指定 setcode。"""
    if not sc or not code:
        return False
    for i in range(4):
        if (sc >> (16 * i)) & 0xFFFF == (code & 0xFFFF):
            return True
    return False


# 常用系列 setcode（卡组卡面里就是这些 16 位数，别自己编）
SETCODE_SIX_SAMURAI = 0x103d     # 「六武众」/「紫炎」全家


def is_setcode(cid, code):
    """这张卡属于某个系列吗？（用于"墓地里有几只六武众"这类计数）

    ⚠️ 卡库缺失时返回 False（不是抛异常）：调用方的计数会算成 0，
       结果是"条件不满足 → 不发动"，属于安全方向的降级。
    """
    ci = card_info(cid)
    if not ci:
        return False
    return _has_setcode(ci.get('setcode'), code)


def announce_cards(opcodes):
    """返回满足 opcodes 条件的卡 ID 列表（顺序同 WindBot 的 NamedCardsManager 遍历）。
    卡库不可用或筛不出时返回空列表。

    ⚠️ 这里**必须**全表（WindBot 的 announce 就是在全卡池里筛）。
    """
    _ensure()
    if not _cards:
        return []
    key = tuple(opcodes)
    if key in _announce_cache:
        return _announce_cache[key]

    def eval_card(c):
        st = []
        for op in opcodes:
            if op == _OP_ADD:
                if len(st) >= 2:
                    b = st.pop(); a = st.pop(); st.append(a + b)
            elif op == _OP_SUB:
                if len(st) >= 2:
                    b = st.pop(); a = st.pop(); st.append(a - b)
            elif op == _OP_MUL:
                if len(st) >= 2:
                    b = st.pop(); a = st.pop(); st.append(a * b)
            elif op == _OP_DIV:
                if len(st) >= 2:
                    b = st.pop(); a = st.pop()
                    st.append(int(a / b) if b else 0)
            elif op == _OP_AND:
                if len(st) >= 2:
                    b = st.pop(); a = st.pop(); st.append(a & b)
            elif op == _OP_OR:
                if len(st) >= 2:
                    b = st.pop(); a = st.pop(); st.append(a | b)
            elif op == _OP_NEG:
                if st:
                    st.append(-st.pop())
            elif op == _OP_NOT:
                if st:
                    st.append(0 if st.pop() != 0 else 1)
            elif op == _OP_ISCODE:
                if st:
                    st.append(1 if st.pop() == c['id'] else 0)
            elif op == _OP_ISSETCARD:
                if st:
                    st.append(1 if _has_setcode(c['setcode'], st.pop()) else 0)
            elif op == _OP_ISTYPE:
                if st:
                    st.append(1 if (st.pop() & c['type']) > 0 else 0)
            elif op == _OP_ISRACE:
                if st:
                    st.append(1 if (st.pop() & c['race']) > 0 else 0)
            elif op == _OP_ISATTRIBUTE:
                if st:
                    st.append(1 if (st.pop() & c['attribute']) > 0 else 0)
            else:
                st.append(op)
        return len(st) == 1 and st[0] != 0

    # WindBot 过滤：跳过 Token；跳过"旧卡别名变体"(alias>0 且 id-alias<10)
    out = []
    for cid, c in _cards.items():
        if not c['name']:
            continue
        if c['type'] & 0x2000000:            # TYPE_TOKEN
            continue
        al = c['alias'] or 0
        if al > 0 and 0 <= cid - al < 10:
            continue
        try:
            if eval_card({'id': cid, 'type': c['type'], 'race': c['race'],
                          'attribute': c['attribute'], 'setcode': c['setcode']}):
                out.append(cid)
        except Exception:
            continue
    out.sort()
    _announce_cache[key] = out
    return out
