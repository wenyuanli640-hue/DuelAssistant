# -*- coding: utf-8 -*-
"""从协议流重建的棋盘状态（代理与无头 bot 共用一份）。

为什么单独抽出来：本地代理（接管真人客户端）和 headless 的 Python bot
（自己就是一个客户端）看到的是**同一套服务器广播**，状态重建逻辑必须完全一致，
否则同一手牌在两条链路上会给出不同决策，调 skill 就没有可比性。

座位一律用服务器原始编号 0/1；`my_seat` 决定谁是"我方"。
"""
import struct

# 状态重建诊断：YGO_STATE_DBG=1（或 all）打印会改棋盘的三类消息；
# YGO_STATE_DBG=<msg_id>（>1）只打印那一种。
# ⚠️ 以前 1 既当"开关"又被当成 msg_id 过滤器，于是 `YGO_STATE_DBG=1`
#    实际过滤成"只打印 MSG_RETRY"，看起来像"诊断完全没输出"。
import os as _os
_raw = (_os.environ.get('YGO_STATE_DBG') or '').strip().lower()
_DBG = bool(_raw) and _raw not in ('0', 'no', 'false', 'off')
_DBG_ALL = _raw in ('1', 'all', 'yes', 'true', 'on')
try:
    _DBG_ID = int(_raw) if _raw.isdigit() and int(_raw) > 1 else 0
except ValueError:
    _DBG_ID = 0
_dbg_n = [0]

# ---- CardLocation ----
LOC_DECK, LOC_HAND, LOC_MZONE, LOC_SZONE = 0x01, 0x02, 0x04, 0x08
LOC_GRAVE, LOC_REMOVED, LOC_EXTRA = 0x10, 0x20, 0x40

# GameMessage 值 -> 名（WindBot YGOSharp.OCGWrapper.Enums.GameMessage，逐个核对过枚举）
GM = {
    10: 'SelectBattleCmd', 11: 'SelectIdleCmd', 12: 'SelectEffectYn', 13: 'SelectYesNo',
    14: 'SelectOption', 15: 'SelectCard', 16: 'SelectChain', 18: 'SelectPlace',
    19: 'SelectPosition', 20: 'SelectTribute', 21: 'SortChain', 22: 'SelectCounter',
    23: 'SelectSum', 24: 'SelectDisfield', 25: 'SortCard', 26: 'SelectUnselect',
    132: 'RockPaperScissors', 140: 'AnnounceRace', 141: 'AnnounceAttrib',
    142: 'AnnounceCard', 143: 'AnnounceNumber',
}

MSG_START = 4
MSG_WIN = 5
MSG_RETRY = 1

# 「六武众的团结」：①按六武众每次召唤/特召贴 1 个武士道指示物（上限 2），
# ②把有指示物的它送墓抽等量卡。指示物本身拿不到 ⇒ 由召唤次数反推（见 to_state）。
CARD_UNITED = 72345736
SIX_SAMURAI_SETCODE = 0x103d


def _is_six_samurai(cid):
    """这张卡属于「六武众」系列吗（setcode 0x103d）。

    卡库没加载/查不到时**按"是"算**：团结的指示物宁可高估（提前抽 2 张），
    也不要全部按 0 算 —— 那样它会一直不发动，等于整张卡作废。
    """
    try:
        from combo_skills import board as _B
        if not _B.loaded():
            return True
        return bool(_B.is_setcode(int(cid), SIX_SAMURAI_SETCODE))
    except Exception:
        return True


class DuelState:
    """从协议流重建的棋盘状态（座位用服务器原始编号 0/1）。"""

    def __init__(self):
        self.zones = {0: {}, 1: {}}
        # 🔴 2026-10-24：每张卡的**姿势**（pos）。以前只存卡号，于是"我方盖着的
        #    安全地带"和"已发动表侧放在场上的安全地带"在 state 里长得一模一样 ——
        #    两者都是 szone 里的一个卡号。后果：`[战斗] 需要在场 = 安全地带` 这道
        #    闸门分不出该不该派猎鹰攻击（弹一张盖着的陷阱是纯浪费）。
        #    pos 是 UpdateData 每个卡块的最后一个字节，见 apply() 里的布局注释。
        self.pos = {}
        self.bushido = {}
        self.lp = {0: 8000, 1: 8000}
        self.turn = 0
        self.turn_player = 0
        self.phase = 0
        self.hint = 0
        self.my_seat = None      # 由第一个被拦截的决策提示确定（代理）
                                 # 或由 STOC_TYPE_CHANGE 直接给定（bot）
        # 🔴 2026-10-26：本回合**每个座位各召唤/特召过几次**。
        #    只读计数，不参与区域重建，加它是为了解决一道没它解不了的闸门：
        #    「对手回合链月之书/魔族之链，可 state 里对手表侧怪=0」到底是
        #      (a) 对手真没表侧怪（发了只能点自己 ⇒ 白亏一张），还是
        #      (b) 对手刚召唤的怪要等 UPDATE_DATA 才进 state（那是标准用法）?
        #    光看区域永远分不清 —— (a) 里对手盖着的怪 id 也是 0，和 (b) 长得一样。
        #    有了这个计数：(b) 必然伴随 MSG_SUMMONED / MSG_SPSUMMONED。
        self.summon_evt = {0: 0, 1: 0}
        # 其中**只有六武众**的那几次（团结的指示物只认六武众）。
        self.six_evt = {0: 0, 1: 0}
        self.normal_evt = {0: 0, 1: 0}
        self.chain_counts = [0,0]
        self.summoning = None          # 正在进行的召唤是谁的（60/62 之后、61/63 之前）
        self.last_summon = None        # 最近一次**成功**召唤是谁的
        # 🎯 刚上链的那张卡是谁的（MSG_CHAINING=70 的 ctrl）。用来回答
        #    「我现在这张"无效化"要康的是对手的卡，还是**自己的**卡」——
        #    SelectChain 包里根本没有被响应的那一环，只有这个事件能答。
        self.chain_seat = None
        # 上链那张卡的**卡号**和**发动的区域**（同样是 70 的字段）。
        # 有它才能回答「对方是从手卡/墓地/场上发的」和「发的是怪兽/魔/陷」。
        self.chain_code = None
        self.chain_loc = None
        self.chain_seq = None
        # 最近一次「某张卡成为效果对象」（MSG_BECOME_TARGET=83）。
        # 🎯 2026-10-29 用户要求：D.D.乌鸦「对方要用哪张我就除外哪张」——
        #    在 SelectCard 时挑中对手刚指定的那一条，只能靠这个事件。
        self.targets = []
        # 最近一次成功召唤的种类：'normal'（61）/ 'special'（63）/ 'flip'（65）。
        # `extra`（从额外卡组特召）在 cond_ok 里按卡的类型位判 —— 实测
        # MSG_SPSUMMONING(62) 的 loc 恒为 MZONE（卡已经搬过去了），拿不到"从哪来"。
        self.summon_kind = None
        self.summon_code = None
        self.summon_seat = None
        self.dmg_step = False          # 伤害步骤（113 开始 / 114 结束）
        self.united_turn = None        # 团结落在我方场上的回合；None = 不在场
        self.united_base = 0           # 它落地那一刻我方已累计的六武众召唤次数

    def _six_summoned(self, seat):
        """本回合该座位「六武众」召唤/特召次数（团结贴指示物的唯一依据）。"""
        return self.six_evt.get(seat, 0)

    # ---- 区域存取：{location: {seq: cardId}} ----
    def _z(self, seat):
        return self.zones.setdefault(seat, {})

    def _remove(self, seat, loc, seq, cid=None):
        d = self._z(seat).setdefault(loc, {})
        if seq in d:
            d.pop(seq, None)
            self.pos.pop((seat, loc, seq), None)
            if loc == LOC_SZONE:
                self.bushido.pop((seat, seq), None)
        elif cid is not None:
            for k, v in list(d.items()):
                if v == cid:
                    d.pop(k, None)
                    self.pos.pop((seat, loc, k), None)
                    if loc == LOC_SZONE:
                        self.bushido.pop((seat, k), None)
                    break

    def _add(self, seat, loc, seq, cid, pos=None):
        self._z(seat).setdefault(loc, {})[seq] = cid
        if pos is not None:
            self.pos[(seat, loc, seq)] = pos
        else:
            self.pos.pop((seat, loc, seq), None)

    def _ids(self, seat, loc):
        """该区域里所有格子的卡号。**保留 0**。

        🔴 0 不是"空"，而是"有卡但你无权知道是什么"：对手里侧盖放的怪兽/
          盖放的魔陷，服务器下发的 cid 就是 0（这条规则在游戏上是对的）。
        以前这里 `if v` 把 0 滤掉 ⇒ 对手的里侧守备怪在 state 里**完全消失**
        ⇒ 我方以为"对手空场"⇒ 空场必通招/该直击之类的判断全部走错。
        现在保留 0 作为占位，由 Board.opp_hidden() 单独统计。
        """
        d = self._z(seat).get(loc, {})
        return [v for k, v in sorted(d.items())]

    def reset_duel(self):
        """新一局开始：清空区域和 LP，保留 my_seat（同一连接内座位不变）。"""
        self.zones = {0: {}, 1: {}}
        self.pos = {}
        self.bushido = {}
        self.lp = {0: 8000, 1: 8000}
        self.turn = 0
        self.turn_player = 0
        self.phase = 0
        self.hint = 0
        self.summon_evt = {0: 0, 1: 0}
        self.six_evt = {0: 0, 1: 0}
        self.normal_evt = {0: 0, 1: 0}
        self.chain_counts = [0,0]
        self.summoning = None          # 正在进行的召唤是谁的（60/62 之后、61/63 之前）
        self.last_summon = None        # 最近一次**成功**召唤是谁的
        # 🎯 刚上链的那张卡是谁的（MSG_CHAINING=70 的 ctrl）。用来回答
        #    「我现在这张"无效化"要康的是对手的卡，还是**自己的**卡」——
        #    SelectChain 包里根本没有被响应的那一环，只有这个事件能答。
        self.chain_seat = None
        # 上链那张卡的**卡号**和**发动的区域**（同样是 70 的字段）。
        # 有它才能回答「对方是从手卡/墓地/场上发的」和「发的是怪兽/魔/陷」。
        self.chain_code = None
        self.chain_loc = None
        self.chain_seq = None
        # 最近一次「某张卡成为效果对象」（MSG_BECOME_TARGET=83）。
        # 🎯 2026-10-29 用户要求：D.D.乌鸦「对方要用哪张我就除外哪张」——
        #    在 SelectCard 时挑中对手刚指定的那一条，只能靠这个事件。
        self.targets = []
        # 最近一次成功召唤的种类：'normal'（61）/ 'special'（63）/ 'flip'（65）。
        # `extra`（从额外卡组特召）在 cond_ok 里按卡的类型位判 —— 实测
        # MSG_SPSUMMONING(62) 的 loc 恒为 MZONE（卡已经搬过去了），拿不到"从哪来"。
        self.summon_kind = None
        self.summon_code = None
        self.summon_seat = None
        self.dmg_step = False          # 伤害步骤（113 开始 / 114 结束）
        self.united_turn = None        # 团结落在我方场上的回合；None = 不在场
        self.united_base = 0           # 它落地那一刻我方已累计的召唤次数

    # ---- 消息应用 ----
    def apply(self, msg_id, body):
        n = len(body)
        if _DBG and _dbg_n[0] < 900:
            # 指定 msg_id 时只看那一种；否则只看会改棋盘的几类（避免刷屏）
            want = (msg_id == _DBG_ID) if _DBG_ID else (msg_id in (6, 40, 50, 54))
            if want:
                _dbg_n[0] += 1
                print('[state-dbg] msg=%d %s' % (msg_id, body.hex()), flush=True)
        if msg_id in (101, 102) and n == 7:   # ADD_COUNTER / REMOVE_COUNTER
            counter, seat, loc, seq, amount = struct.unpack('<HBBBH', body)
            if counter == 3 and loc == LOC_SZONE:
                key = (seat, seq)
                delta = amount if msg_id == 101 else -amount
                self.bushido[key] = max(0, self.bushido.get(key, 0) + delta)
        elif msg_id == 6:                     # UPDATE_DATA：整区刷新
            if n < 2:
                return
            seat, loc = body[0], body[1] & 0x7F
            d, off = {}, 2
            # 🔴 卡数据块的真实布局（实测出来的，不是猜的）：
            #     u32 len            ← 含这 4 字节自身
            #     u32 query_flags    ← 0x00e81fff = "查询全部字段"
            #     u32 code           ← **卡号在这里，偏移 off+8**
            #     u8  ctrl, u8 loc, u8 seq, u8 pos
            #     ...按 query_flags 排列的其余字段（type/level/atk/def...）
            #   旧代码按 off+4 取卡号，取到的是 query_flags 0x00e81fff(=15212543)，
            #   这个卡号在 cdb 里不存在 ⇒ is_monster() 全 False ⇒ **整个棋盘被判成空的**。
            #   后果：所有看场面的判断（不撞高攻、盖放守备、自残闸门、目标归属）
            #   全部建立在空场上，等于从未生效。
            while off + 4 <= n:
                (ln,) = struct.unpack_from('<i', body, off)
                if ln < 4 or off + ln > n:
                    break
                # 有卡时 ln 通常是 80；但不同区域的 query_flags 不同，块可能更短。
                # off+8 需要 ln>=12；seq 在 off+14，需要 ln>=15，短块就退回"第几张"。
                if ln >= 12:
                    (cid,) = struct.unpack_from('<i', body, off + 8)
                    if cid:
                        seq = body[off + 14] if ln >= 15 else len(d)
                        d[seq] = cid
                        # pos 在 off+15（ctrl/loc/seq/pos 四字节的最后一个）。
                        # 短块（ln<16）拿不到姿势 —— 宁可不知道，也不要瞎猜。
                        if ln >= 16:
                            self.pos[(seat, loc, seq)] = body[off + 15]
                        else:
                            self.pos.pop((seat, loc, seq), None)
                off += ln
            # 🔴 2026-10-24 真局审计抓到的第二个状态 bug：
            #    服务器会给**双方**区域都下发 UPDATE_DATA，而"对手那一侧"的内容
            #    按"你能看到什么"来填 —— 开局/新回合常发来一串 `len=4` 的空块
            #    （实测：`01 04 | 04 00 00 00 x7`），表示"这些位置你无从得知"。
            #    旧代码无条件 `zones[seat][loc] = d` 覆盖 ⇒ **对手的整片怪兽区被
            #    清空** ⇒ 我方决策看到"对手空场" ⇒ 却拿不到服务器给的 `direct`
            #    标记 ⇒ 战阶判定"看不见对手场面"⇒ 有怪也不打。
            #    真局审计里这条一次 5.75 次/局，是"该打不打"的头号来源。
            #
            #    修法：对手区域只做**增量合并**，绝不覆盖成空。对手的离场由
            #    MSG_MOVE 的 from 段负责删除，不依赖整区刷新。
            if self.my_seat is not None and seat != self.my_seat:
                cur = self._z(seat).setdefault(loc, {})
                for k, v in d.items():
                    cur[k] = v
            else:
                self._z(seat)[loc] = d
        elif msg_id == 50:                    # MOVE：cid4+前后各(ctrl,loc,seq,pos)4+reason4 = 16
            if n < 16:
                return
            (cid,) = struct.unpack_from('<i', body, 0)
            pc, pl, ps = body[4], body[5], struct.unpack_from('<b', body, 6)[0]
            cc, cl, cs = body[8], body[9], struct.unpack_from('<b', body, 10)[0]
            self._remove(pc, pl & 0x7F, ps, cid)
            # 目的地的姿势：MOVE 的 to 段也是 (ctrl,loc,seq,pos)，pos 在 body[11]
            self._add(cc, cl & 0x7F, cs, cid, pos=body[11])
        elif msg_id == 70:                    # CHAINING：有一张卡"上链"了
            # 🎯 2026-10-29 用户要求「禁止自残 = 不准主动康自己的卡和效果」。
            #    拦这件事的唯一实证信号就在这里：MSG_CHAINING 告诉我们
            #    **刚上链的那张卡是谁的**。布局（和 60/62 同款）：
            #      u32 code + u8 ctrl + u8 loc + u8 seq + u8 sseq + u32 desc
            #    只读 code 和 ctrl（前 5 字节），后面的字段格式变了也不受影响。
            #    🔴 读不到/不认识就不写（保持 None）—— 宁可不拦，也不能瞎拦。
            if n < 5:
                return
            (code,) = struct.unpack_from('<i', body, 0)
            ctrl = body[4]
            if code and ctrl in (0, 1):
                self.chain_counts[ctrl]+=1
                self.chain_seat = ctrl
                self.chain_code = code
                # loc 在 offset 5（实测：`88e84f04 00 08 ...` = 团结，loc=0x08 魔陷区）。
                # 拿它回答「对方这次是从手卡/场上/墓地发的」。
                self.chain_loc = body[5] if n >= 6 else None
                # seq 在 offset 6。🔴 为什么需要它：SelectCard 的候选里
                # **卡号可能是 0**（引擎对某些选择只给位置不给卡号，实测
                # D.D.乌鸦选墓地时的候选全是 id=0），那种情况下"按卡号找那只"
                # 一定失败，只能靠 (区域, 位置) 定位。
                self.chain_seq = body[6] if n >= 7 else None
        elif msg_id == 83:                    # BECOME_TARGET：这些卡成了效果对象
            # 🎯 「对方要用哪张，我就除外哪张」唯一的信息来源。
            # 实测布局（_probe_msgs.py 一局 18 次，逐条和棋盘对过）：
            #     u8 count + count × (u8 ctrl, u8 loc, u8 seq, u8 pos)
            #   样本 `01 01 10 00 05` = 对手墓地里第 0 张成了对象（loc=0x10）。
            #   注意：ocgcore 源码里写的是 u32 count，但**实测是 u8** ——
            #   按源码猜的话每条都会多读 3 个字节，解出来全是垃圾。
            if n < 1:
                return
            cnt = body[0]
            if n != 1 + 4 * cnt:              # 长度对不上 = 布局不是这样，宁可不记
                return
            for i in range(cnt):
                off = 1 + 4 * i
                tc, tl, ts = body[off], body[off + 1], body[off + 2]
                cid = 0
                try:
                    cid = int((self._z(tc).get(tl) or {}).get(ts) or 0)
                except Exception:
                    cid = 0
                # 🔴 `by` = **谁**指定了它。MSG_CHAINING(70) 已经把刚上链
                #    那张卡的 ctrl 记进 `chain_seat`，83 紧随其后 ⇒ 这就是
                #    "发起这次指定的一方"。没有它分不清「我方死者苏生预约
                #    走的素材」和「对手 D.D.乌鸦点了我方墓地同一张」：
                #    前者不能再被第二张复活卡抢，后者恰恰应该抢。
                rec = {'seat': tc, 'loc': tl, 'seq': ts, 'id': cid,
                       'by': self.chain_seat}
                if rec not in self.targets:
                    self.targets.append(rec)
            # 一条连锁里可能连着几条 83（每个链接一次）。只留最近的 8 条，
            # 免得整局累积成一张长表 —— 用它的地方只关心"刚刚那次"。
            if len(self.targets) > 8:
                del self.targets[:-8]
        elif msg_id == 74:                    # CHAIN_END：整条连锁结算完毕
            # 连锁一结束，"刚上链的是谁"就过期了。不清掉的话，下一次
            # SelectChain 会拿着上一回合的旧值去判"这是不是我的卡"。
            self.chain_seat = None
            self.chain_code = None
            self.chain_loc = None
            self.chain_seq = None
            self.targets = []
        elif msg_id == 54:                    # SET：cid4+ctrl,loc,seq,pos4 = 8
            if n < 8:
                return
            (cid,) = struct.unpack_from('<i', body, 0)
            pc, pl, ps = body[4], body[5], struct.unpack_from('<b', body, 6)[0]
            # SET 的 pos 在 body[7]（盖下去必然是里侧，但照样记下来）
            self._add(pc, pl & 0x7F, ps, cid, pos=body[7])
        elif msg_id == 94:                    # LP_UPDATE
            if n < 5:
                return
            self.lp[body[0]] = struct.unpack_from('<i', body, 1)[0]
        elif msg_id == 40:                    # NEW_TURN
            if n < 1:
                return
            self.turn += 1
            self.turn_player = body[0]
            # 新回合：“本回合召唤过几次”归零
            self.summon_evt = {0: 0, 1: 0}
            self.six_evt = {0: 0, 1: 0}
            self.normal_evt = {0: 0, 1: 0}
            # 上回合挂着的“召唤进行中/刚召唤完”一律作废：跨回合再拿它判
            # “这一下是不是在康自己的召唤”必然答错。
            self.summoning = None
            self.last_summon = None
            self.chain_seat = None
            self.chain_code = None
            self.chain_loc = None
            self.chain_seq = None
            self.targets = []
            self.summon_kind = None
            self.summon_code = None
            self.summon_seat = None
            self.dmg_step = False
        elif msg_id == 41:                    # NEW_PHASE
            if n < 2:
                return
            self.phase = struct.unpack_from('<h', body, 0)[0]
        elif msg_id in (60, 62):              # SUMMONING / SPSUMMONING（"正要召唤"）
            # 这是**唯一**能在“神之警告还能康掉这次召唤”的时间窗内拿到的信号：
            # 召唤被无效时服务器不会再发 61/63，所以只能靠 60/62 判
            # “此刻挂着的那次召唤是谁的”。
            # 实测布局（YGO_STATE_DBG=60 / 62 抓的原始字节）：
            #   92880105 00 0400 01  → u32 code + u8 ctrl + u16 loc + ...
            # ctrl 就在 off 4，和 61/63 同位置（别按注释里的 "同 MSG_SET" 去读 off 5）。
            if n >= 5 and body[4] in (0, 1):
                self.summoning = body[4]
        elif msg_id in (61, 63):              # SUMMONED / SPSUMMONED
            # 🔴 消息号别猜：60/62 是 SUMMONING/SPSUMMONING（"开始召唤"），
            #    61/63 才是 SUMMONED/SPSUMMONED（"召唤成功"）。写成 60/61
            #    会把 SUMMONING 当成功、漏掉特召 —— 实测 oppSummoned 恒 False。
            # 布局同 MSG_SET：u32 code + u8 ctrl + u8 loc + u8 seq + u8 pos。
            # 只关心"哪个座位召唤过"，所以只读 ctrl；读不到就不计（宁可不算）。
            if n >= 5:
                (code,) = struct.unpack_from('<i', body, 0)
                ctrl = body[4]
                if code and ctrl in (0, 1):
                    self.summon_evt[ctrl] = self.summon_evt.get(ctrl, 0) + 1
                    if _is_six_samurai(code):
                        self.six_evt[ctrl] = self.six_evt.get(ctrl, 0) + 1
                    # 只有 61 计入“通常召唤已用”：63 是特招，不占通招权。
                    # （翻转召唤走 65，这里不计 —— 宁可低估，也不要误判“通招用完了”。）
                    if msg_id == 61:
                        self.normal_evt[ctrl] = self.normal_evt.get(ctrl, 0) + 1
                    self.summoning = None
                    self.last_summon = ctrl
                    # 召唤种类：61 通常/祭品召唤、63 特殊召唤。`extra`
                    # （从额外卡组）在这里判不出来（62 的 loc 恒为 MZONE），
                    # 由 cond_ok 按卡的类型位补。
                    self.summon_kind = 'normal' if msg_id == 61 else 'special'
                    self.summon_code = code
                    self.summon_seat = ctrl
        elif msg_id == 65:                    # FLIPSUMMONED（反转召唤成功）
            # 65 是"反转召唤**成功**"（64 是"正要反转召唤"）。占不占通招权
            # 取决于规则细节，这里**不计入 normal_evt**（宁可低估），
            # 只记"最近一次召唤是反转召唤" —— 奈落/神警这类"召唤时"的
            # 卡要按它判。
            if n >= 5:
                (code,) = struct.unpack_from('<i', body, 0)
                ctrl = body[4]
                if code and ctrl in (0, 1):
                    self.summon_kind = 'flip'
                    self.summon_code = code
                    self.summon_seat = ctrl
                    self.summoning = None
                    self.last_summon = ctrl
        elif msg_id == 113:                   # DAMAGE_STEP_START
            self.dmg_step = True
        elif msg_id == 114:                   # DAMAGE_STEP_END
            self.dmg_step = False
        elif msg_id == 2:                     # HINT（type==3 是 HINT_SELECTMSG）
            if n < 6:
                return
            if body[0] == 3:
                self.hint = struct.unpack_from('<i', body, 2)[0]

    def to_state(self):
        me = self.my_seat if self.my_seat is not None else 0
        opp = 1 - me

        def ps(seat):
            return {'hand': self._ids(seat, LOC_HAND), 'deck': self._ids(seat, LOC_DECK),
                    'extra': self._ids(seat, LOC_EXTRA), 'mzone': self._ids(seat, LOC_MZONE),
                    'szone': self._ids(seat, LOC_SZONE), 'grave': self._ids(seat, LOC_GRAVE),
                    'banished': self._ids(seat, LOC_REMOVED)}

        def ppos(seat):
            """该侧每个区域里**每张卡的姿势**：{'mzone': {seq: pos}, 'szone': {...}}。

            🔴 键必须是 `Board` 用的那套区域名（'mzone' / 'szone'），不能图省事
               填 LOC 常量 —— 第一版填了 0x04/0x08，Board 那边按字符串查，永远
               查不到，`my_faceup_field()` 静默退化成"全部按表侧算"，
               里侧/表侧闸门看着生效其实一次都没拦。
            POS_FACEUP=0x5、POS_FACEDOWN=0xa（ygopro script/constant.lua），
            按位与就能判断表侧/里侧，不用管是怪兽还是魔陷。
            """
            out = {}
            for loc, name in ((LOC_MZONE, 'mzone'), (LOC_SZONE, 'szone')):
                d = self._z(seat).get(loc, {})
                m = {seq: self.pos.get((seat, loc, seq))
                     for seq in sorted(d)}
                if any(v is not None for v in m.values()):
                    out[name] = m
            return out

        # ---- 六武众的团结：估算武士道指示物（0/1/2）----
        # 引擎**不告诉我们**这张卡现在贴了几个指示物（本地 state 只重建
        # "哪张卡在哪个区域"，不解析计数器）。唯一能用的证据是：
        # 它落地之后我方召唤/特招过几次（六武众每次 ±1，上限 2）。
        # 判不准的两种情形按**偏保守**处理（宁可等，不要抽 1 张）：
        #   · 本回合才落地 → 只算落地之后的那几次（`united_base` 之前的
        #     召唤发生在它不在场的时候，不给指示物）。
        #   · 上回合之前就在场 → 按满 2 个算。代价是"它其实只有 1 个"时会
        #     多抽 1 张少抽 1 张，但那种局面（整回合只召唤一次）在六武众
        #     里极少见；反之按 0/1 算会让它永远不发，白白占着后场。
        united = None
        try:
            _sz = self._z(me).get(LOC_SZONE) or {}
            if CARD_UNITED in _sz.values():
                if self.united_turn is None:
                    self.united_turn = self.turn
                    self.united_base = self._six_summoned(me)
                if self.united_turn != self.turn:
                    united = 2
                else:
                    united = max(0, min(2, self._six_summoned(me) - self.united_base))
            else:
                self.united_turn = None
        except Exception:
            united = None

        return {'p0': ps(me), 'p1': ps(opp),
                'bushido': {seq: value for (seat, seq), value in self.bushido.items() if seat == me},
                'zone_pos': {'p0': ppos(me), 'p1': ppos(opp)},
                'lp': {'p0': self.lp.get(me, 8000), 'p1': self.lp.get(opp, 8000)},
                # 🔴 turnPlayer 必须和 p0/p1 一样归一化成"视角号"：
                #    MSG_NEW_TURN 的 body[0] 是**绝对座位号**，而区域已经按
                #    my_seat 重排成 p0=我、p1=对手。以前直接把原始座位号塞进去，
                #    坐 1 号位时每一个"我方回合"都会被判成对手回合 ——
                #    表现是**所有 `turn: me` 的剧本永久不启用**，且只在后手局出现，
                #    极难从胜率上看出来（18 盘里主展开剧本一次都没跑）。
                'turn': self.turn,
                'turnPlayer': (0 if self.turn_player == me else 1),
                'phase': self.phase,
                # 对手本回合召唤/特召过吗 —— 归一到视角（和 p0/p1 一致）。
                # 判"对手表侧怪=0 到底是真空场还是 state 还没更新"的唯一信号。
                'oppSummoned': self.summon_evt.get(opp, 0) > 0,
                # 此刻**正挂着的**那次召唤是谁的（0=我 1=对手 None=没有）。
                # 这是「我方召唤时别拿神之宣告/神之警告去康自己」的唯一依据：
                # 召唤被无效时服务器不会再发 61/63，只有 60/62 赶得上那个窗口。
                # ⚠️ 已知残留：某次召唤被无效后不会再有 61 来清场，
                #    这个值会一直挂到下一次召唤或下个回合 —— 影响面是同一回合内
                #    后续几个连锁窗口可能多拦一次自家神字辈，可接受。
                'summoningSeat': (None if self.summoning is None
                                  else (0 if self.summoning == me else 1)),
                'lastSummon': (None if self.last_summon is None
                               else (0 if self.last_summon == me else 1)),
                # 🎯 刚上链的那张卡是谁的（0=我 1=对手 None=不知道）。
                # 判「我这张"无效化"是不是在康自己」的唯一实证信号 ——
                # SelectChain 的包里只有"我能发动的卡"，没有被响应的那一环。
                'lastChainSeat': (None if self.chain_seat is None
                                  else (0 if self.chain_seat == me else 1)),
                # 上链那张卡**从哪发动的 / 是哪张**（都是 70 的字段）。
                # `lastChainLoc` 用引擎原始 LOC 位（手 2 / 怪兽 4 / 魔陷 8 /
                # 墓地 0x10 / 除外 0x20 / 卡组 1 / 额外 0x40），解释权在
                # card_notes.cond_ok（状态层不掺卡的知识）。
                'lastChainLoc': self.chain_loc,
                'lastChainSeq': self.chain_seq,
                'lastChainCode': self.chain_code,
                'opponentChains': self.chain_counts[opp],
                # 最近一次「成为效果对象」的卡（83）：
                #   {'seat': 服务器原始座位, 'side': 0我/1对手, 'loc','seq','id'}
                # 🎯 D.D.乌鸦「对方要用哪张我就除外哪张」全靠它。
                #    `seat` 保留原始座位，是为了和 SelectCard 候选里的 `con`
                #    直接对齐；`side` 是给条件判断用的视角号。
                'lastTargets': [dict(t, side=(0 if t.get('seat') == me else 1))
                                for t in self.targets],
                # 最近一次成功召唤：种类（normal/special/flip）+ 卡号 + 座位。
                'lastSummonKind': self.summon_kind,
                'lastSummonCode': self.summon_code,
                'lastSummonSeat': (None if self.summon_seat is None
                                   else (0 if self.summon_seat == me else 1)),
                # 伤害步骤（113/114）。「计算伤害时」这类条件只能靠它。
                'inDamageStep': self.dmg_step,
                # 本回合通常召唤用过没有（63 特召不算；65 翻转召唤也不计）
                'myNormalSummoned': self.normal_evt.get(me, 0) > 0,
                # 「六武众的团结」当前指示物估算（None = 它不在我方场上）
                'united': united,
                'mySeat': me}
