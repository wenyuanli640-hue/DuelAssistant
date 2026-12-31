# -*- coding: utf-8 -*-
"""YGOPro/WindBot 决策消息的 body 解析与响应字节编码。

所有格式严格对照 WindBot 源码（GameBehavior.cs / MainPhaseAction.cs /
BattlePhaseAction.cs / GameMessage.cs）实现，外部策略要回的字节就是
WindBot 内部 ToValue() 原样发回服务器的内容。
"""
import struct
import itertools

# ---- GameMessage 枚举（只列外部策略会收到决策的消息） ----
MSG = {
    'SelectBattleCmd': 10,
    'SelectIdleCmd': 11,
    'SelectEffectYn': 12,
    'SelectYesNo': 13,
    'SelectOption': 14,
    'SelectCard': 15,
    'SelectChain': 16,
    'SelectPlace': 18,
    'SelectPosition': 19,
    'SelectTribute': 20,
    'SelectCounter': 22,
    'SelectSum': 23,
    'SelectDisfield': 24,
    'SelectUnselect': 26,
}

# IdleCmd 动作号（MainPhaseAction.MainAction）
IDLE = {'Summon': 0, 'SpSummon': 1, 'Repos': 2, 'SetMonster': 3,
        'SetSpell': 4, 'Activate': 5, 'ToBattle': 6, 'ToEnd': 7}
# BattleCmd 动作号（BattlePhaseAction.BattleAction）
BATTLE = {'Activate': 0, 'Attack': 1, 'ToMain2': 2, 'ToEnd': 3}


class Reader:
    """极简小端读取器。"""
    def __init__(self, data: bytes):
        self.b = data
        self.i = 0

    def byte(self):
        v = self.b[self.i]; self.i += 1; return v

    def int16(self):
        v = struct.unpack_from('<h', self.b, self.i)[0]; self.i += 2; return v

    def int32(self):
        v = struct.unpack_from('<i', self.b, self.i)[0]; self.i += 4; return v

    def remaining(self):
        return len(self.b) - self.i


# ---- 编码器（响应字节） ----
def enc_int32(v: int) -> bytes:
    return struct.pack('<i', v)


def enc_idle(index: int, action: int) -> bytes:
    """主阶段指令：value = (index<<16) | action，4 字节小端。"""
    return struct.pack('<i', (index << 16) | action)


def enc_battle(index: int, action: int) -> bytes:
    """战斗阶段指令：同上格式。"""
    return struct.pack('<i', (index << 16) | action)


def enc_select_indices(indices) -> bytes:
    """SelectCard/Tribute 响应：[选中数] + [各卡在 body 列表中的序号]。"""
    return bytes([len(indices)] + [int(x) & 0xFF for x in indices])


def enc_cancel() -> bytes:
    """可取消且不选：回 -1（4 字节小端）。"""
    return struct.pack('<i', -1)


def enc_bitmask(bits) -> bytes:
    """SelectChain / SelectSum 响应：32 位小端位掩码。"""
    v = 0
    for b in bits:
        v |= (1 << b)
    return struct.pack('<I', v & 0xFFFFFFFF)


# ---- 解析器（body = messageBase64 去掉首字节后的部分） ----
def parse_idle(body: bytes) -> dict:
    r = Reader(body)
    r.byte()  # player
    groups = {'Summon': [], 'SpSummon': [], 'Repos': [], 'SetMonster': [],
              'SetSpell': [], 'Activate': []}
    keys = ['Summon', 'SpSummon', 'Repos', 'SetMonster', 'SetSpell']
    for k in keys:
        count = r.byte()
        for i in range(count):
            cid = r.int32(); con = r.byte(); loc = r.byte(); seq = r.byte()
            groups[k].append({'index': i, 'id': cid, 'con': con,
                              'loc': loc, 'seq': seq})
    count = r.byte()
    for i in range(count):
        cid = r.int32(); con = r.byte(); loc = r.byte(); seq = r.byte(); desc = r.int32()
        groups['Activate'].append({'index': i, 'id': cid, 'con': con,
                                   'loc': loc, 'seq': seq, 'desc': desc})
    can_battle = r.byte() != 0
    can_end = r.byte() != 0
    r.byte()  # CanShuffle
    return {'groups': groups, 'can_battle': can_battle, 'can_end': can_end}


def parse_battle(body: bytes) -> dict:
    r = Reader(body)
    r.byte()  # player
    activable = []
    count = r.byte()
    for i in range(count):
        cid = r.int32(); con = r.byte(); loc = r.byte(); seq = r.byte(); desc = r.int32()
        activable.append({'index': i, 'id': cid, 'con': con, 'loc': loc,
                          'seq': seq, 'desc': desc})
    attackable = []
    count = r.byte()
    for i in range(count):
        cid = r.int32(); con = r.byte(); loc = r.byte(); seq = r.byte(); diratt = r.byte()
        attackable.append({'index': i, 'id': cid, 'con': con, 'loc': loc,
                           'seq': seq, 'direct': diratt > 0})
    can_main2 = r.byte() != 0
    can_end = r.byte() != 0
    return {'activable': activable, 'attackable': attackable,
            'can_main2': can_main2, 'can_end': can_end}


def parse_card(body: bytes) -> dict:
    r = Reader(body)
    r.byte()  # player
    cancelable = r.byte() != 0
    minsel = r.byte()
    maxsel = r.byte()
    cards = []
    count = r.byte()
    for i in range(count):
        cid = r.int32(); con = r.byte(); loc = r.byte(); seq = r.byte(); pos = r.byte()
        cards.append({'index': i, 'id': cid, 'con': con, 'loc': loc,
                      'seq': seq, 'pos': pos})
    return {'cancelable': cancelable, 'min': minsel, 'max': maxsel, 'cards': cards}


def parse_chain(body: bytes) -> dict:
    r = Reader(body)
    r.byte()  # player
    count = r.byte()
    r.byte()  # specount
    r.int32()  # hint1
    r.int32()  # hint2
    chains = []
    for i in range(count):
        r.byte()  # flag
        forced = r.byte() != 0
        cid = r.int32(); con = r.byte(); loc = r.byte(); seq = r.byte(); sseq = r.byte()
        desc = r.int32()
        chains.append({'index': i, 'id': cid, 'con': con, 'loc': loc,
                       'seq': seq, 'desc': desc, 'forced': forced})
    return {'chains': chains}


def parse_effect_yn(body: bytes) -> dict:
    r = Reader(body)
    r.byte()  # player
    cid = r.int32(); con = r.byte(); loc = r.byte(); seq = r.byte(); r.byte(); desc = r.int32()
    return {'id': cid, 'con': con, 'loc': loc, 'seq': seq, 'desc': desc}


def parse_yesno(body: bytes) -> dict:
    """MSG_SELECT_YESNO：body = [int8 player][int32 desc]。

    🔴 以前是 `lambda b: {'desc': None}` —— **把实际存在的 desc 直接丢掉了**，
    于是这一层再怎么改都拿不到任何线索，只能盲答 1。desc 本身虽然是字符串 id
    （不能直接当卡号用），但它是未来实证解码规则唯一的原始材料，必须先留下来。
    """
    r = Reader(body)
    r.byte()  # player
    desc = r.int32() if r.remaining() >= 4 else None
    return {'desc': desc}


def parse_option(body: bytes) -> dict:
    r = Reader(body)
    r.byte()  # player
    count = r.byte()
    opts = [r.int32() for _ in range(count)]
    return {'options': opts}


def parse_position(body: bytes) -> dict:
    r = Reader(body)
    r.byte()  # player
    cid = r.int32(); pos = r.byte()
    return {'id': cid, 'allowed': pos}


def parse_sum(body: bytes) -> dict:
    r = Reader(body)
    mode = r.byte() == 0
    r.byte()  # player
    sumval = r.int32()
    minsel = r.byte()
    maxsel = r.byte()
    if maxsel <= 0:
        maxsel = 99
    mandatory = []
    optional = []
    for j in range(2):
        count = r.byte()
        for i in range(count):
            cid = r.int32(); con = r.byte(); loc = r.byte(); seq = r.byte()
            card = {'index': i, 'id': cid, 'con': con, 'loc': loc, 'seq': seq}
            opp = r.int32()
            op1 = opp & 0xFFFF
            op2 = opp >> 16
            if opp & 0x80000000:
                op1 = opp & 0x7FFFFFFF; op2 = 0
            if op2 > 0 and op1 > op2:
                card['val1'] = op2; card['val2'] = op1
            else:
                card['val1'] = op1; card['val2'] = op2
            card['select_seq'] = i
            (mandatory if j == 0 else optional).append(card)
    return {'mode': mode, 'sumval': sumval, 'min': minsel, 'max': maxsel,
            'mandatory': mandatory, 'optional': optional}


def enc_sum(mandatory, selected_seqs) -> bytes:
    """SelectSum 响应：[总数][mandatory数 个 0][各选中optional的 SelectSeq]。"""
    out = bytearray()
    out.append(len(mandatory) + len(selected_seqs))
    for _ in mandatory:
        out.append(0)
    for s in selected_seqs:
        out.append(int(s) & 0xFF)
    return bytes(out)


def parse_place(body: bytes) -> dict:
    r = Reader(body)
    player = r.byte()
    r.byte()  # min
    field = r.int32()
    field = (~field) & 0xFFFFFFFF
    if (field & 0x7f) != 0:
        loc = 0x4  # MonsterZone
        f = field & 0x7f
        zplayer = 0
    elif (field & 0x1f00) != 0:
        loc = 0x8  # SpellZone
        f = (field >> 8) & 0x1f
        zplayer = 0
    elif (field & 0x2000) != 0:
        loc = 0x200  # FieldZone
        f = 0x200
        zplayer = 0
    elif (field & 0xc000) != 0:
        loc = 0x400  # PendulumZone
        f = (field >> 14) & 0x3   # 归一化到本地区号位(z0,z1)
        zplayer = 0
    elif (field & 0x7f0000) != 0:
        loc = 0x4
        f = (field >> 16) & 0x7f
        zplayer = 1
    elif (field & 0x1f000000) != 0:
        loc = 0x8
        f = (field >> 24) & 0x1f
        zplayer = 1
    elif (field & 0x20000000) != 0:
        loc = 0x200
        f = 0x20000000
        zplayer = 1
    else:
        loc = 0x400
        f = (field >> 30) & 0x3
        zplayer = 1
    return {'player': player, 'loc': loc, 'field': field, 'f': f,
            'zplayer': zplayer}


def enc_place(player, loc, zone_index) -> bytes:
    """SelectPlace 响应：3 字节 [localPlayer, location, zoneIndex]。"""
    return bytes([player & 0xFF, loc & 0xFF, zone_index & 0xFF])


# ---- SelectCounter (22) ----
def parse_counter(body: bytes) -> dict:
    """[player][type i16][quantity i16][count u8] + count*[id i32][con u8][loc u8][seq u8][num i16]"""
    r = Reader(body)
    r.byte()  # player
    ctype = r.int16()
    quantity = r.int16()
    cards = []
    count = r.byte()
    for i in range(count):
        cid = r.int32(); con = r.byte(); loc = r.byte(); seq = r.byte(); num = r.int16()
        cards.append({'index': i, 'id': cid, 'con': con, 'loc': loc, 'seq': seq, 'num': num})
    return {'type': ctype, 'quantity': quantity, 'cards': cards}


def enc_counter(counts) -> bytes:
    """SelectCounter 响应：每张卡一个 int16 小端，【没有】数量前缀。
    源码实证 GameBehavior.cs:1290-1298（result = new byte[used.Count*2]）。"""
    out = bytearray()
    for c in counts:
        out += struct.pack('<H', int(c) & 0xFFFF)
    return bytes(out)


# ---- SelectDisfield (24) ----
def parse_disfield(body: bytes) -> dict:
    """[player][min][field i32]。⚠️掩码判读顺序与 SelectPlace 相反：
    先看高半区(1号位)再看低半区(0号位) —— 源码实证 GameBehavior.cs:1301-1340。"""
    r = Reader(body)
    player = r.byte()
    r.byte()  # min
    field = r.int32()
    field = (~field) & 0xFFFFFFFF
    if (field & 0x7f0000) != 0:
        loc, f, zplayer = 0x4, (field >> 16) & 0x7f, 1
    elif (field & 0x1f000000) != 0:
        loc, f, zplayer = 0x8, (field >> 24) & 0x1f, 1
    elif (field & 0x20000000) != 0:
        loc, f, zplayer = 0x200, 0, 1
    elif (field & 0x7f) != 0:
        loc, f, zplayer = 0x4, field & 0x7f, 0
    elif (field & 0x1f00) != 0:
        loc, f, zplayer = 0x8, (field >> 8) & 0x1f, 0
    elif (field & 0x2000) != 0:
        loc, f, zplayer = 0x200, 0, 0
    elif (field & 0xc000) != 0:
        loc, f, zplayer = 0x400, (field >> 14) & 0x3, 0
    else:
        loc, f, zplayer = 0x400, (field >> 30) & 0x3, 1
    return {'player': player, 'loc': loc, 'f': f, 'zplayer': zplayer}


# ---- SortCard (25) ----
def parse_sortcard(body: bytes) -> dict:
    """[player][count u8] + count*[id i32][con u8][loc u8][seq u8]"""
    r = Reader(body)
    r.byte()  # player
    cards = []
    count = r.byte()
    for i in range(count):
        cid = r.int32(); con = r.byte(); loc = r.byte(); seq = r.byte()
        cards.append({'index': i, 'id': cid, 'con': con, 'loc': loc, 'seq': seq})
    return {'cards': cards}


def enc_sortcard(n: int) -> bytes:
    """SortCard 响应：count 字节，result[i] = 排序后第 i 张卡在原列表中的序号。
    默认 OnCardSorting 原样返回（GameAI.cs:455 cards.ToList()）→ 恒等排列。"""
    return bytes([i & 0xFF for i in range(n)])


# ---- SortChain (21) ----
def enc_sortchain() -> bytes:
    """SortChain 响应：恒 -1（源码实证 GameBehavior.cs:919 OnChainSorting）。"""
    return struct.pack('<i', -1)


def parse_sortchain(body: bytes) -> dict:
    """SortChain 的消息体 WindBot 根本不读（OnChainSorting 直接回 -1）。"""
    return {}


# ---- AnnounceAttrib (140) ----
def parse_announce_attrib(body: bytes) -> dict:
    """[player][count u8][available i32]；响应 int32 = 所宣言属性值之和。"""
    r = Reader(body)
    r.byte()  # player
    count = r.byte()
    available = r.int32()
    avail = [1 << i for i in range(7) if available & (1 << i)]
    return {'count': count, 'available': available, 'avail': avail}


# ---- AnnounceRace (141) ----
def parse_announce_race(body: bytes) -> dict:
    """[player][count u8][available i32]；响应 int32 = 所宣言种族值之和。"""
    r = Reader(body)
    r.byte()  # player
    count = r.byte()
    available = r.int32()
    avail = [1 << i for i in range(26) if available & (1 << i)]
    return {'count': count, 'available': available, 'avail': avail}


# ---- AnnounceNumber (143) ----
def parse_announce_number(body: bytes) -> dict:
    """[player][count u8] + count*[i32]；响应 int32 = 所选数字。"""
    r = Reader(body)
    r.byte()  # player
    count = r.byte()
    numbers = [r.int32() for _ in range(count)]
    return {'count': count, 'numbers': numbers}


# ---- AnnounceCard (142) ----
def parse_announce_card(body: bytes) -> dict:
    """[player][count u8] + count*[i32 opcode]；响应 int32 = 卡 ID。"""
    r = Reader(body)
    r.byte()  # player
    count = r.byte()
    opcodes = [r.int32() for _ in range(count)]
    return {'opcodes': opcodes}


# ---- RockPaperScissors (132) ----
def parse_rps(body: bytes) -> dict:
    r = Reader(body)
    r.byte()  # player
    return {}


def enc_rps(value: int) -> bytes:
    """RPS 响应 int32，必须 1/2/3（源码实证 Executor.cs:38-40 Rand.Next(1,4)）。"""
    return struct.pack('<i', int(value) if 1 <= int(value) <= 3 else 1)


# ---- SelectSum 子集和求解 ----
# 照搬 WindBot GameAI.OnSelectSum 的默认逻辑：在可选卡里挑若干张，
# 使其(主值 val1 或 备选值 val2)之和恰好等于(equal)或大于等于(larger)剩余目标，
# 且选中张数落在 [min,max] 内；否则服务器会判非法并 RETRY。
def select_sum_solve(mandatory, optional, sumval, minc, maxc, mode):
    """返回被选中「可选卡」的 list（含 select_seq），挑不出则返回空 list。"""
    mand_sum = sum(int(c.get('val1', 0) or 0) for c in mandatory)
    remaining = sumval - mand_sum
    lo = max(0, minc - len(mandatory))
    hi = max(0, maxc - len(mandatory))
    hi = min(hi, len(optional))

    def vals(card):
        v1 = int(card.get('val1', 0) or 0)
        v2 = int(card.get('val2', 0) or 0)
        return v1, (v2 if v2 else v1)

    # 特殊情形：目标为 0 且下限为 0 -> 一张都不选
    if remaining == 0 and lo == 0:
        return []

    n = len(optional)
    # 优先单卡（C# 先试 OpParam2 再 OpParam1）
    for c in range(n):
        v1, v2 = vals(optional[c])
        if mode:  # equal
            if v2 == remaining or v1 == remaining:
                return [optional[c]]
        else:     # larger
            if v2 >= remaining or v1 >= remaining:
                return [optional[c]]

    # 再试全选
    if n:
        s1 = sum(vals(optional[i])[0] for i in range(n))
        s2 = sum(vals(optional[i])[1] for i in range(n))
        if mode:
            if s1 == remaining or s2 == remaining:
                return list(optional)
        else:
            if s1 >= remaining or s2 >= remaining:
                return list(optional)

    # 组合搜索：size 从 lo 到 hi
    start = lo if lo > 1 else 2
    for c in range(start, hi + 1):
        for combo in itertools.combinations(range(n), c):
            s1 = sum(vals(optional[i])[0] for i in combo)
            s2 = sum(vals(optional[i])[1] for i in combo)
            if mode:
                if s1 == remaining or s2 == remaining:
                    return [optional[i] for i in combo]
            else:
                if s1 >= remaining or s2 >= remaining:
                    return [optional[i] for i in combo]
    # 兜底：实在凑不出，返回下限数量的卡（避免卡死，最坏情况仍可能 RETRY）
    return optional[:lo]



def parse_unselect(body: bytes) -> dict:
    """SelectUnselect(26) 的 body 与 SelectCard 不同（多了 finishable/cancelable 两字节，
    并且有两段卡表：可选 + 已选）。照 WindBot InternalOnSelectUnselectCard 读。

    ⚠️ 之前直接复用 parse_card，字段整体错位一字节 → min/max 读成垃圾，
       回一个"张数不对"的选择 → 服务器 MSG_RETRY 死循环（实测过）。
    """
    r = Reader(body)
    r.byte()                      # player
    finishable = r.byte() != 0
    cancelable = (r.byte() != 0) or finishable
    r.byte()                      # min（上游语义：finishable 时可为 0）
    r.byte()                      # max（上游固定按 1 张处理）
    cards = []
    count = r.byte()
    for i in range(count):
        cid = r.int32(); con = r.byte(); loc = r.byte(); seq = r.byte(); pos = r.byte()
        cards.append({'index': i, 'id': cid, 'con': con, 'loc': loc,
                      'seq': seq, 'pos': pos})
    # 第二段是"已选中"的卡，响应里用不到
    return {'cancelable': cancelable, 'finishable': finishable,
            'min': 0 if finishable else 1, 'max': 1, 'cards': cards}

# 消息名 -> 解析函数
PARSERS = {
    'SelectIdleCmd': parse_idle,
    'SelectBattleCmd': parse_battle,
    'SelectCard': parse_card,
    'SelectTribute': parse_card,
    'SelectUnselect': parse_unselect,
    'SelectChain': parse_chain,
    'SelectEffectYn': parse_effect_yn,
    'SelectYesNo': parse_yesno,
    'SelectOption': parse_option,
    'SelectPosition': parse_position,
    'SelectSum': parse_sum,
    'SelectPlace': parse_place,
    'SelectCounter': parse_counter,
    'SelectDisfield': parse_disfield,
    'SortCard': parse_sortcard,
    'SortChain': parse_sortchain,
    'AnnounceAttrib': parse_announce_attrib,
    'AnnounceRace': parse_announce_race,
    'AnnounceNumber': parse_announce_number,
    'AnnounceCard': parse_announce_card,
    'RockPaperScissors': parse_rps,
}


def safe_default(message):
    """解析失败 / 策略全炸时的【格式合法】兜底应答。

    长度必须对：SelectPlace 只要 3 字节、SelectCard 只要 [count][indices]、
    SelectCounter 是每卡一个 int16……发长了会污染 TCP 字节流导致 RETRY/踢人。
    内容尽量无害（不发动、不选择、最小可选）。
    """
    if message in ('SelectCard', 'SelectTribute', 'SelectUnselect'):
        return bytes([0])             # [count=0]：一张都不选
    if message in ('SelectPlace', 'SelectDisfield'):
        return bytes([0, 0x04, 0])    # [localPlayer=0][MonsterZone][zone0]
    if message in ('SelectSum', 'SortCard'):
        return bytes([0])
    if message == 'SelectChain':
        # 连锁应答是 int32 索引，-1 = 不连锁（0 会去发动第一张连锁，多半非法）
        return enc_int32(-1)
    if message == 'SelectCounter':
        return b''
    if message == 'SortChain':
        return enc_int32(-1)
    return enc_int32(0)
