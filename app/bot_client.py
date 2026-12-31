# -*- coding: utf-8 -*-
"""bot_client.py —— 纯 Python 写成的"WindBot"（协议级客户端）。

为什么要自己写一个：
  1) WindBot.exe 打完一局必然 Close 连接（GameBehavior.OnDuelEnd 里写死），
     房间随之解散 → 你的客户端必然弹「连接已断开」，永远没法自动开下一把。
     这是编译进 exe 的行为，改不了（沙箱也拦着 C# 编译）。
  2) 想"不开客户端直接跑几百局"来迭代 skill，也必须有能自己进房、自己打完、
     自己重开的客户端。WindBot.exe 同样做不到连打。
  3) BO3 换备牌（STOC_CHANGE_SIDE）WindBot 也只是被动回一个原卡组。

所以这里按 WindBot 源码（GameBehavior.cs / GameClient.cs / YGOSharp.Network）
逐个包复刻一份：握手 → 选卡组 → 准备 → 21 种决策交给 combo_skills → 终局 → 重开。

协议要点（全部源码实证）：
  CTOS_EXTERNAL_ADDRESS(0x17) = uint32(0) + UTF16(host + "\\0")   ← 变长、无长度前缀
  CTOS_PLAYER_INFO(0x10)      = UTF16(name) 定长 20 字符（40 字节，零填充）
  CTOS_JOIN_GAME(0x12)        = int16 版本 + 6 字节(0xCC,0xCC,0,0,0,0) + UTF16(房间名) 定长 20 字符
                                真客户端那 6 字节的第 3-4 字节是 lflist，WindBot 用 0xCCCC 也能进。
  CTOS_UPDATE_DECK(0x02)      = int32(主+额外张数) int32(副张数) int32*卡id
  CTOS_HS_READY(0x22)         = 空
  STOC_TYPE_CHANGE(0x13)      = 1 字节：低 4 位=座位号(0/1)，高 4 位=是否房主
  STOC_CHANGE_SIDE(0x07)      = BO3 第二/三局前换备牌，客户端要回一条 UPDATE_DECK
  STOC_TIME_LIMIT(0x18)       = [int8 座位][剩余秒数...]，座位是自己就先回
                                CTOS_TIME_CONFIRM(0x15)，然后才发应答（包序！）

用法：
    # 单独当对手 / 当测试 bot
    python bot_client.py --host 127.0.0.1 --port 27941 --name Bot \
        --deck duel_decks/D02.ydk --skill generic --games 1

    # 连打（自动重开，不需要任何人点按钮）
    python bot_client.py ... --games 0        # 0 = 一直打
"""
import argparse
import os
import random
import socket
import struct
import sys
import time

from combo_skills import protocol as P
from duel_state import DuelState, GM
from external_policy_server import make_policy
from bot_profiles import read_ydk
from match_tools import room_label, side_plan_from_env, swap_plan

# ---- CTOS ----
CTOS_RESPONSE = 0x01
CTOS_UPDATE_DECK = 0x02
CTOS_HAND_RESULT = 0x03
CTOS_TP_RESULT = 0x04
CTOS_PLAYER_INFO = 0x10
CTOS_JOIN_GAME = 0x12
CTOS_SURRENDER = 0x14
CTOS_TIME_CONFIRM = 0x15
CTOS_CHAT = 0x16
CTOS_EXTERNAL_ADDRESS = 0x17
CTOS_HS_READY = 0x22
CTOS_HS_START = 0x25

# ---- STOC ----
STOC_GAME_MSG = 0x01
STOC_ERROR_MSG = 0x02
STOC_SELECT_HAND = 0x03
STOC_SELECT_TP = 0x04
STOC_HAND_RESULT = 0x05
STOC_TP_RESULT = 0x06
STOC_CHANGE_SIDE = 0x07
STOC_WAITING_SIDE = 0x08
STOC_JOIN_GAME = 0x12
STOC_TYPE_CHANGE = 0x13
STOC_LEAVE_GAME = 0x14
STOC_DUEL_START = 0x15
STOC_DUEL_END = 0x16
STOC_REPLAY = 0x17
STOC_TIME_LIMIT = 0x18
STOC_CHAT = 0x19
STOC_HS_PLAYER_ENTER = 0x20
STOC_HS_PLAYER_CHANGE = 0x21

# PlayerChange 状态位（与 WindBot PlayerChange 枚举一致）
PC_OBSERVE, PC_READY, PC_NOT_READY, PC_LEAVE = 0x8, 0x9, 0xA, 0xB

MSG_RETRY = 1
MSG_START = 4
MSG_WIN = 5

CLIENT_VERSION = 0x1362        # 1.036.2
AUTO_IDS = {k: v for k, v in GM.items() if v in P.PARSERS}


def plog(msg, fp=None):
    line = '[bot %s] %s' % (time.strftime('%H:%M:%S'), msg)
    print(line, flush=True)
    if fp is not None:
        try:
            fp.write(line + '\n')
            fp.flush()
        except Exception:
            pass


# ---------------- 卡组 ----------------
def write_ydk(path, main, extra, side):
    with open(path, 'w', encoding='utf-8') as f:
        f.write('#main\n')
        f.writelines('%d\n' % c for c in main)
        f.write('#extra\n')
        f.writelines('%d\n' % c for c in extra)
        f.write('!side\n')
        f.writelines('%d\n' % c for c in side)


def deck_payload(main, extra, side):
    """CTOS_UPDATE_DECK 的 payload（不含类型字节）。"""
    p = struct.pack('<ii', len(main) + len(extra), len(side))
    for cid in list(main) + list(extra) + list(side):
        p += struct.pack('<i', int(cid))
    return p


def side_swap(main, side, n):
    """BO3 换备牌：从副卡组拿 n 张进来、从主卡组剔 n 张出去（1:1，张数不变）。

    剔哪张：优先剔"第 3 张重复卡"（先砍冗余度最高的），再按卡 id 从大到小兜底，
    并且保证每张卡至少留 1 张 —— 这样不会把整套核心剃掉，也不会出现 39 张的非法卡组。
    """
    n = max(0, min(int(n), len(side), len(main)))
    if n == 0:
        return list(main), list(side)
    cnt = {}
    for c in main:
        cnt[c] = cnt.get(c, 0) + 1
    order = sorted(range(len(main)),
                   key=lambda i: (cnt.get(main[i], 1) < 2, -main[i]))
    drop = order[:n]
    new_main = [c for i, c in enumerate(main) if i not in set(drop)]
    bring = list(side[:n])
    new_main += bring
    new_side = list(side[n:]) + [main[i] for i in drop]
    return new_main, new_side


def side_swap_by_suggestion(main, side, out_ids, in_ids):
    """按 AI 辅助给的名单换备牌：out 从主卡组剔掉、in 从副卡组拿进来。

    🔴 严格 **1:1**：换出张数必须等于换入张数，主卡组和副卡组总张数都不变，
       额外卡组完全不碰。任何一条不满足就原样返回（宁可不换也不交非法卡组）。
       重复卡号按出现次数逐个剔除，不会把同名卡全删光。
    """
    try:
        out_ids = [int(c) for c in out_ids]
        in_ids = [int(c) for c in in_ids]
    except (TypeError, ValueError):
        return list(main), list(side)
    if not out_ids or len(out_ids) != len(in_ids):
        return list(main), list(side)
    m, sd = list(main), list(side)
    for c in out_ids:
        if c not in m:
            return list(main), list(side)
        m.remove(c)
    for c in in_ids:
        if c not in sd:
            return list(main), list(side)
        sd.remove(c)
    m += in_ids
    sd += out_ids
    if len(m) != len(main) or len(sd) != len(side):
        return list(main), list(side)
    return m, sd


# ---------------- 客户端 ----------------
class BotClient:
    def __init__(self, host='127.0.0.1', port=27941, name='Bot',
                 deck_path='duel_decks/D02.ydk', skill='generic',
                 room='', password=None, mode=0, ready_delay=0.35,
                 pace=0.0, verbose=False, log_fp=None, rematch=True,
                 side_swap_n=0, games=1, seat_wait=20.0, echo=True,
                 passive=False):
        self.host = host
        self.port = port
        self.name = name
        self.deck_path = deck_path
        self.skill = skill
        self.room = room
        self.password = password
        self.mode = mode           # 0=单局 1=MATCH(BO3) 2=TAG
        self.ready_delay = ready_delay
        self.pace = max(0.0, float(pace or 0))
        self.verbose = verbose
        self.log_fp = log_fp
        self.rematch = rematch
        self.side_swap_n = side_swap_n
        self.games = games
        self.seat_wait = seat_wait
        self.echo = echo
        # 被动模式：只握手、只收包、什么都不回。用来冒充"真人客户端"验代理
        # （纯观战、不点准备、不答决策）。
        self.passive = passive
        # 服务器身份（从 [Server]: 聊天里认出来的）与"是不是公共服务器"。
        # 出错误码时用它区分「连错地方」和「真进不去房」。
        self.server_name = ''
        self.public_server = False
        # 被服务器踢了是否自动重连（见 run()）。外网服务器上"准备后被踢"很常见，
        # 重连一次通常就能进到新房间正常开局。
        self.retry_kick = 3
        self.kicked = False

        self.main, self.extra, self.side = read_ydk(deck_path)
        self._side_base = (tuple(self.main), tuple(self.extra), tuple(self.side))
        self._seen_opponent = set()
        self.policy = make_policy(skill)
        # 卡库预热：惰性载入会落在"第一手决策"上（实测 100~140ms），
        # 提前付掉，决斗里每一手都是 0.0x 毫秒。
        try:
            from combo_skills import board as _board
            _board.db_ready()
        except Exception:
            pass
        self.ds = DuelState()

        self.sock = None
        # ⚠️ 两个座位号不能混用（踩过：整局 RETRY 死循环）：
        #   seat        房间里的位置（STOC_TYPE_CHANGE 的低 4 位）—— 只管"准备/开始"这类房间逻辑
        #   engine_seat 引擎里的玩家号（MSG_START 的第 1 字节）—— 所有卡牌/区域/胜负都用它
        # 两者在 1v1 里经常是相反的（房主不一定是先手）。
        self.seat = None
        self.engine_seat = None
        self.is_host = False
        self.ready = {0: False, 1: False}     # 房间里的准备状态（按座位）
        self.names = {0: None, 1: None}
        self.started_once = False
        self.results = []          # ['win'|'lose'|'draw'|'timeout']
        self.last_resp = None
        self.last_resp_type = CTOS_RESPONSE
        self.last_hint_name = None
        self._last_body = None
        self.retries = 0
        self.decisions = 0
        self.duel_started_at = 0.0
        self.duel_over = False
        self.stop = False
        self.err = None
        self.changes_side = 0

    # ---- 底层收发 ----
    def log(self, msg):
        if not self.verbose:
            return
        line = '[bot %s][%s] %s' % (self.name, time.strftime('%H:%M:%S'), msg)
        if self.echo:
            print(line, flush=True)
        if self.log_fp is not None:
            try:
                self.log_fp.write(line + '\n')
                self.log_fp.flush()
            except Exception:
                pass

    def _send(self, payload):
        self.sock.sendall(struct.pack('<H', len(payload)) + payload)

    def _send_msg(self, ctos, body=b''):
        self._send(bytes([ctos]) + body)

    def _read_exact(self, n):
        buf = b''
        while len(buf) < n:
            chunk = self.sock.recv(n - len(buf))
            if not chunk:
                return None
            buf += chunk
        return buf

    def read_packet(self):
        hdr = self._read_exact(2)
        if hdr is None:
            return None
        (ln,) = struct.unpack('<H', hdr)
        if ln == 0:
            return b''
        return self._read_exact(ln)

    # ---- 握手 ----
    def connect(self):
        # 重连时要把"这一局的房间状态"清干净：座位是服务器新分配的，
        # 沿用旧座位会让 send_ready 去标记别人的座位。
        self.seat = None
        self.ready = {0: False, 1: False}
        self.duel_over = False
        s = socket.socket()
        s.settimeout(15)
        s.connect((self.host, self.port))
        s.settimeout(None)
        self.sock = s
        # 1) 外部地址（真客户端也会发；AI.Server 不看内容，但不能缺）
        ext = struct.pack('<I', 0) + (self.host + '\x00').encode('utf-16-le')
        self._send_msg(CTOS_EXTERNAL_ADDRESS, ext)
        # 2) 玩家名：定长 20 字符
        nm = self.name.encode('utf-16-le')[:38]
        self._send_msg(CTOS_PLAYER_INFO, nm + b'\x00' * (40 - len(nm)))
        # 3) 进房：版本 + 6 字节 + 房间名（定长 20 字符）
        jg = struct.pack('<h', CLIENT_VERSION) + bytes([0xCC, 0xCC, 0, self.mode, 0, 0])
        rn = self.room.encode('utf-16-le')[:38]
        jg += rn + b'\x00' * (40 - len(rn))
        if self.password:
            # 部分服务端在房间名后还读一个定长 20 字符的密码字段。
            # 本地 AI.Server 不读，多余的尾巴会被忽略（不是新包、不影响长度解析）。
            pw = self.password.encode('utf-16-le')[:38]
            jg += pw + b'\x00' * (40 - len(pw))
        self._send_msg(CTOS_JOIN_GAME, jg)
        self.log('已握手（名=%s 房间=%r 模式=%d）' % (self.name, self.room, self.mode))
        return True

    def send_deck(self, tag=''):
        new_main, new_side = self.main, self.side
        plan = side_plan_from_env() if tag == 'side' else None
        if tag == 'side' and os.environ.get('YGO_ADAPTIVE_SIDE') == '1':
            from combo_skills import side_advisor
            if side_advisor.enabled() and self._seen_opponent:
                main, extra, side = self._side_base
                opponent = self.ds.to_state()['p1']
                from bot_designer import load_profile
                profile = load_profile(main, extra) or {}
                advice = side_advisor.suggest(dict(main=main, extra=extra, side=side,
                    opp_seen=sorted(self._seen_opponent), opp=opponent,
                    side_note=profile.get('side_note', '')))
                if advice is not None:
                    self.main, self.side = side_swap_by_suggestion(main, side, advice['out'], advice['in'])
                    new_main = self.main
                    self.log('AI 已完成盘间卡组检查')
        elif plan:
            try:
                self.main, self.extra, self.side = swap_plan(self._side_base, plan)
                new_main = self.main
                self.log('BO3 换备计划已应用：%s' % plan['name'])
            except ValueError as exc:
                self.log('BO3 计划无法应用，提交当前卡组：%s' % exc)
        elif self.changes_side > 0 and self.side_swap_n > 0:
            new_main, new_side = side_swap(self.main, self.side, self.side_swap_n)
            self.main, self.side = new_main, new_side
        if hasattr(self.policy, 'bind_deck'):
            warning = self.policy.bind_deck(new_main, self.extra)
            if warning:
                self.log(warning)
        payload = deck_payload(new_main, self.extra, self.side)
        self._send_msg(CTOS_UPDATE_DECK, payload)
        self.log('提交卡组%s：主%d 额外%d 副%d'
                 % ('（已换备牌）' if tag == 'side' else '',
                    len(self.main), len(self.extra), len(self.side)))

    def send_ready(self):
        self._send_msg(CTOS_HS_READY)
        if self.seat is not None:
            self.ready[self.seat] = True
        self.log('已点【准备】')

    def try_start(self, why=''):
        """房主负责"开始决斗"。

        源码实证（WindBot GameBehavior.OnPlayerChange）：
            if (_room.IsHost && _room.IsReady[0] && _room.IsReady[1])
                Connection.Send(CtosMessage.HsStart);
        也就是说 —— **服务器不会自己开局**，必须由房主在"双方都 ready"后发
        CTOS_HS_START(0x25)。漏了这一步，两边就一直卡在房间里（协议上完全静默，
        界面上就是"进了房间但永远不开打"）。
        """
        if not (self.is_host and self.ready.get(0) and self.ready.get(1)):
            return False
        self._send_msg(CTOS_HS_START)
        self.log('房主发起开局（HS_START%s）' % (('：' + why) if why else ''))
        return True

    # ---- 决策 ----
    def _legal_resp(self, name, body, resp):
        """SelectChain 的合法性守卫（与 proxy_server 完全同口径）。

        count==0 → 必须 -1；count==1 且 forced → 必须 0。否则服务器回 MSG_RETRY。
        """
        if name != 'SelectChain' or not body or len(body) < 3:
            return resp
        count = body[1]
        if count == 0:
            return P.enc_int32(-1)
        off = 11
        forces = []
        for _ in range(count):
            if off + 2 > len(body):
                break
            forces.append(body[off + 1] != 0)
            off += 14
        if len(forces) == 1 and forces[0]:
            return P.enc_int32(0)
        return resp

    def decide(self, name, body, payload=None):
        state = self.ds.to_state()
        if os.environ.get('YGO_ADAPTIVE_SIDE') == '1':
            for zone in ('mzone', 'szone', 'grave', 'banished'):
                self._seen_opponent.update(cid for cid in state['p1'][zone] if cid)
        hint = self.ds.hint
        # 🔴 提示码是**一次性**的：引擎在每条 MSG_SELECT_* 前面发一条 MSG_HINT
        #    （HINT_SELECTMSG）。用完不清零，下一个没带提示的选择决策就会读到
        #    上一条的残留（比如"要回手牌"读成"要破坏"），剧本会拿安全地带去
        #    送墓。以前只有开新局才清零，实战里同一局几十个选择决策串味。
        self.ds.hint = 0
        try:
            resp = self.policy.decide(name, body, state, hint)
        except Exception as ex:
            self.log('决策异常 %s: %s -> 安全默认' % (name, ex))
            resp = None
        if resp is None:
            resp = P.safe_default(name)
        resp = self._legal_resp(name, body, resp)
        if self.pace > 0:
            time.sleep(self.pace)
        self._send_msg(CTOS_RESPONSE, bytes(resp))
        self.last_resp = bytes(resp)
        self.last_resp_type = CTOS_RESPONSE
        self.last_hint_name = name
        self._last_body = bytes(body or b'')
        self.retries = 0
        self.decisions += 1
        self.log('#%d %s body=%s resp=%s'
                 % (self.decisions, name, body.hex(), bytes(resp).hex()))

    # ---- 主循环 ----
    def handle(self, payload):
        """处理一个服务器包。返回 False 表示要退出循环。"""
        if not payload:
            return True
        t = payload[0]
        body = payload[1:]
        if self.passive:
            # 冒充真人客户端：只记录，不回应任何东西（决斗提示都由代理代答）
            if t == STOC_GAME_MSG and len(body) >= 1 and body[0] == MSG_WIN:
                winner = body[1] if len(body) > 1 else None
                self.results.append('win' if winner == self.engine_seat else 'lose')
                self.log('终局（被动观察）：%s' % self.results[-1])
            elif t == STOC_DUEL_END:
                self.duel_over = True
                self.log('看到 STOC_DUEL_END')
            elif t in (STOC_TYPE_CHANGE, STOC_SELECT_HAND, STOC_SELECT_TP,
                       STOC_CHANGE_SIDE, STOC_JOIN_GAME, STOC_DUEL_START):
                self.log('被动收到 STOC 0x%02x' % t)
            return True

        if t == STOC_TIME_LIMIT:
            # 服务器给谁计时：body[0] 是座位号。只确认自己那条（真客户端也是这样）。
            seat = self.engine_seat if self.engine_seat is not None else self.seat
            if len(body) >= 1 and seat is not None and body[0] == seat:
                self._send_msg(CTOS_TIME_CONFIRM)
            return True

        if t == STOC_JOIN_GAME:
            label = room_label(payload)
            if label:
                self.log(label)
            # body = lflist(4) rule(1) mode(1) duel_rule(1) ...
            lflist = rule = mode = duel_rule = None
            if len(body) >= 7:
                lflist, rule, mode, duel_rule = struct.unpack_from('<iBBB', body, 0)
            self.log('进房成功（房间 lflist=%s rule=%s mode=%s duel_rule=%s）'
                     % (lflist, rule, mode, duel_rule))
            # 只交卡组；【点准备要等 TYPE_CHANGE】—— 和 WindBot 一致。
            # 抢在 TYPE_CHANGE 之前发 READY，服务器可能还没把你算进座位里，
            # 那条 ready 就白发了（实测：两个 bot 都提早发 → 永远等不到开局）。
            self.send_deck()
            return True

        if t == STOC_TYPE_CHANGE:
            if len(body) >= 1:
                v = body[0]
                pos, host = v & 0xF, (v >> 4) & 0xF
                if pos <= 3:
                    self.seat = pos
                    self.is_host = host != 0
                    self.log('座位 = %d（%s）' % (pos, '房主' if self.is_host else '客'))
                else:
                    self.log('我是观战者（type=0x%02x），不适合代打' % v)
                    return True
            self.duel_over = False
            self.ds.reset_duel()
            if hasattr(self.policy, 'reset'):
                self.policy.reset()
            self.last_resp = None
            self.last_hint_name = None
            # 拿到座位 == 已经在选手列表里了，这时点准备才算数
            self.ready[self.seat] = True
            if self.ready_delay > 0:
                time.sleep(self.ready_delay)
            self.send_ready()
            self.try_start('自己刚准备完')
            return True

        if t == STOC_HS_PLAYER_ENTER:
            nm, pos = '', None
            try:
                nm = body[:40].decode('utf-16-le', 'ignore').split('\x00')[0]
                if len(body) > 40:
                    pos = body[40]
                    if pos < 8:
                        self.names[pos] = nm
            except Exception:
                pass
            self.log('房间进来人：%r 座位=%s' % (nm, pos))
            return True

        if t == STOC_HS_PLAYER_CHANGE:
            if not body:
                return True
            ch = body[0]
            pos, state = (ch >> 4) & 0xF, ch & 0xF
            if pos > 3:
                return True
            if state == PC_READY:
                self.ready[pos] = True
            elif state in (PC_NOT_READY, PC_LEAVE, PC_OBSERVE):
                self.ready[pos] = False
            elif state < 8:                     # 换座位
                pass
            self.log('房间状态：座位%d -> %s（ready=%s）'
                     % (pos, {PC_READY: '已准备', PC_NOT_READY: '取消准备',
                              PC_LEAVE: '离开', PC_OBSERVE: '观战'}.get(state, hex(state)),
                        self.ready))
            self.try_start('对手准备了')
            return True

        if t == STOC_SELECT_HAND:
            val = random.randint(1, 3)
            self._send_msg(CTOS_HAND_RESULT, P.enc_int32(val))
            self.last_resp, self.last_resp_type = P.enc_int32(val), CTOS_HAND_RESULT
            self.log('猜拳 = %d' % val)
            return True

        if t == STOC_SELECT_TP:
            val = random.randint(0, 1)
            self._send_msg(CTOS_TP_RESULT, P.enc_int32(val))
            self.last_resp, self.last_resp_type = P.enc_int32(val), CTOS_TP_RESULT
            self.log('选先后 = %s' % ('先攻' if val == 0 else '后攻'))
            return True

        if t == STOC_HAND_RESULT:
            self.log('猜拳结果 body=%s' % body.hex())
            return True
        if t == STOC_TP_RESULT:
            self.log('先后手结果 body=%s' % body.hex())
            return True

        if t == STOC_CHANGE_SIDE:
            # BO3：服务器要求换备牌。回一条 UPDATE_DECK 即可（可以原样，也可以换）。
            self.changes_side += 1
            self.log('要求换备牌（第 %d 次）' % self.changes_side)
            self.send_deck('side')
            return True

        if t == STOC_WAITING_SIDE:
            self.log('等待对手换备牌…')
            return True

        if t == STOC_DUEL_START:
            self.duel_started_at = time.time()
            self.decisions = 0
            self.log('决斗开始')
            return True

        if t == STOC_DUEL_END:
            self.log('决斗结束包（STOC_DUEL_END）')
            self.duel_over = True
            if self.games and len(self.results) >= self.games:
                return False
            if not self.rematch:
                return False
            # 🔴 自动重开的全部秘密就在这里：**不关连接**，等一会儿再交卡组+点准备。
            # 服务器（AI.Server / 真服务端）只有"房间空了"才会解散房间，
            # 双方都留在房里重新 ready，就会直接开下一局。
            time.sleep(1.2)
            self.log('自动重开：重新交卡组 + 点准备')
            if side_plan_from_env() or os.environ.get('YGO_ADAPTIVE_SIDE') == '1':
                self.main, self.extra, self.side = map(list, self._side_base)
                self.changes_side = 0
                self._seen_opponent.clear()
            self.send_deck()
            time.sleep(0.2)
            self.send_ready()
            return True
        if t == STOC_CHAT:
            txt = ''
            try:
                txt = body[2:].decode('utf-16-le', 'ignore').split('\x00')[0]
            except Exception:
                pass
            self.log('聊天: %r' % txt)
            # 顺手认出"这是哪种服务器"。本机 AI.Server 一句话都不说；
            # MyCard 官方系（含各种私服）会先报名字+随机房间+M/T 密码提示。
            # 出问题时这段是分辨"连错地方"还是"卡组被拒"的唯一线索。
            if txt.startswith('[Server]:'):
                s = txt[len('[Server]:'):].strip()
                if s and not self.server_name and 'Server' in s:
                    self.server_name = s
                if '密码输入M' in txt or '随机对战房间' in txt:
                    self.public_server = True
            return True

        if t == STOC_ERROR_MSG:
            code = body[0] if body else -1
            self.err = '服务器错误码 %d' % code
            if self.public_server:
                # 实测（2026-10-24）：连到 MyCard 官方系服务器时，机器人能进房间、
                # 能交卡组、能点准备，紧接着服务器把它**取消准备并踢掉**（错误码 2）。
                # 这类服务器按自己的禁卡表校验卡组，而我们的卡组是 2011 环境，
                # 直接被判非法。这不是机器人坏了，是连错地方。
                self.err += ('（%s 是公共服务器：它有自己的准入规则，'
                             '有时会在"交完卡组+点准备"之后把机器人取消准备并踢下线。'
                             '同样的机器人换个时机连又能正常开局，所以会自动重连）'
                             % (self.server_name or '该服务器'))
            else:
                self.err += ('  ← 进房被拒：确认服务器上已有房间、房间密码/'
                             '房间名对得上；若服务器是本地 AI.Server，'
                             '必须从游戏客户端目录启动')
            self.log('!! %s' % self.err)
            self.kicked = True
            return False

        if t == STOC_LEAVE_GAME:
            self.log('有人离开房间')
            return True

        if t == STOC_REPLAY:
            return True

        if t != STOC_GAME_MSG or len(body) < 1:
            self.log('未处理 STOC 0x%02x len=%d' % (t, len(payload)))
            return True

        # ---- 决斗内消息 ----
        msg_id = body[0]
        mbody = body[1:]
        try:
            self.ds.apply(msg_id, mbody)
        except Exception as ex:
            self.log('状态重建失败 %s: %s' % (GM.get(msg_id, msg_id), ex))

        if msg_id == MSG_RETRY:
            self.retries += 1
            # 死循环断路器：应答一直被判非法时，服务器会无限 RETRY。
            # 以前没有这道闸，两个 bot 互打能刷出 58 万条重发日志把整个进程拖死。
            if self.retries > 8:
                self.err = ('%s 的应答连续 %d 次被判非法（resp=%s body=%s）'
                            % (self.last_hint_name, self.retries,
                               self.last_resp.hex() if self.last_resp else '-',
                               self._last_body.hex() if self._last_body else '-'))
                self.log('!! %s → 放弃本局' % self.err)
                return False
            if self.last_resp is not None:
                resp = self.last_resp
                if self.retries >= 2 and self.last_hint_name == 'SelectChain':
                    resp = P.enc_int32(0)
                self._send_msg(self.last_resp_type, bytes(resp))
                self.log('!! 服务器要求重发（#%d）→ 重发 %s %s'
                         % (self.retries, self.last_hint_name, bytes(resp).hex()))
            return True

        if msg_id == MSG_START:
            if hasattr(self.policy, 'reset'):
                self.policy.reset()
            self.duel_started_at = time.time()
            self.decisions = 0
            self.duel_over = False
            try:
                from combo_skills import audit as _A
                _A.new_game()
                # 🔴 剧本进度必须每局清零：剧本对象常驻进程，不重置的话
                #    第一局走完 done=True，第二局起所有剧本都不再生效。
                from combo_skills import combos as _C
                _C.reset_all()
            except Exception:
                pass
            # MSG_START 第 1 字节 = 我在【引擎】里的玩家号（0=先手）。
            # 它和房间座位是两回事：WindBot 的 GetLocalPlayer(p) = IsFirst ? p : 1-p
            # 就是这么换算的。用错的话 SelectPlace/胜负判定全会反。
            if mbody:
                self.engine_seat = mbody[0] & 0xF
                self.ds.my_seat = self.engine_seat
            self.log('MSG_START 引擎座位=%s（房间座位 %s）body=%s'
                     % (self.engine_seat, self.seat, mbody[:12].hex()))
            return True

        if msg_id == MSG_WIN:
            winner = mbody[0] if mbody else None
            if winner is None:
                res = 'unknown'
            elif winner == 2:
                res = 'draw'
            elif self.engine_seat is None:
                res = 'unknown'
            else:
                res = 'win' if winner == self.engine_seat else 'lose'
            self.results.append(res)
            from combo_skills import audit as _A
            _A.timeline('duel_result', result=res)
            dur = (time.time() - self.duel_started_at) if self.duel_started_at else 0
            self.log('终局：%s（第 %d 局，代打 %d 手，耗时 %.0fs）'
                     % (res, len(self.results), self.decisions, dur))
            self.duel_over = True
            # 战术统计：让"战阶拦下多少次自杀式攻击"在无头对局里也看得见。
            # 没有这行的话，"不攻击"到底是守卫生效还是 AI 干脆不会打，分不清。
            try:
                from combo_skills import tactics as _T
                from combo_skills import board as _B
                _sb = dict(_T.STAT)
                self.log('战术统计：盖放守备 %d / 拦下自残 %d / 放弃通招 %d / '
                         '拦下自杀攻击 %d / 场面不可信 %d'
                         % (_sb.get('set_monster', 0), _sb.get('blocked_activate', 0),
                            _sb.get('skip_summon', 0), _sb.get('battle_blocked', 0),
                            _sb.get('battle_unknown', 0)))
                _top = _T.STAT.get('suicide_ids') or {}
                if hasattr(_top, 'most_common'):
                    _top = _top.most_common(5)
                else:
                    _top = sorted(_top.items(), key=lambda kv: -kv[1])[:5]
                if _top:
                    self.log('  差点送死的卡：%s'
                             % ' | '.join('%s ×%d' % (_B.name(c), n) for c, n in _top))
            except Exception as _e:                      # noqa: BLE001
                self.log('战术统计不可用：%s: %s' % (type(_e).__name__, _e))
            try:
                from combo_skills import tactics as _T2
                _T2.reset_stat()      # 清零，下一局重新计数
            except Exception:                             # noqa: BLE001
                pass
            return True

        if msg_id in AUTO_IDS:
            self.decide(AUTO_IDS[msg_id], mbody, payload)
            return True
        return True

    def run(self):
        """连上并一直打到 satisfies games 局（games=0 表示无限）。

        🔴 2026-10-24 实测：连外网 MyCard 系服务器（example.invalid:7911）时，
           服务器有时会在"交完卡组 + 点准备"之后把机器人**取消准备并踢掉**
           （STOC_ERROR_MSG 2）。同一台服务器、同样两个机器人，换个时机连又能
           正常开局 —— 说明那多半是房间状态/准入时机的问题，重连一次往往就好。
           以前这里遇到错误码直接退出，用户看到的就是"起不来"。现在自动重连。
        """
        # 座位标记：headless 双 bot 同进程共享 audit 模块，按 bot 名字（SkillA/B）
        # 标到事件上，复盘时才能把"己方/对手"分开（见 audit.set_seat）。
        try:
            from combo_skills import audit as _A
            _A.set_seat(self.name)
        except Exception:
            pass
        tries = max(1, int(self.retry_kick or 1))
        for attempt in range(1, tries + 1):
            self.kicked = False
            self.err = ''
            self._run_once()
            if not self.kicked:
                return self.results
            if self.stop or attempt >= tries:
                break
            self.log('被服务器踢了（错误码），%.1f 秒后重连重试（%d/%d）'
                     % (1.5, attempt + 1, tries))
            time.sleep(1.5)
        return self.results

    def _run_once(self):
        try:
            self.connect()
        except OSError as ex:
            self.err = '连接 %s:%d 失败: %s' % (self.host, self.port, ex)
            # 10061 = 端口没人监听。这一行红字在「模拟对手」里出现得最多，
            # 但真正的原因几乎都是"服务器没开"，不是机器人坏了 —— 把下一步写清楚。
            if getattr(ex, 'winerror', None) == 10061 or '积极拒绝' in str(ex) \
                    or 'refused' in str(ex).lower():
                self.err += ('  ← 该端口没有服务器在监听：先把游戏服务器开起来，'
                             '确认客户端能连上同一个地址，再点开始')
            plog(self.err, self.log_fp)
            return self.results
        self.sock.settimeout(None)
        while not self.stop:
            try:
                payload = self.read_packet()
            except OSError as ex:
                self.log('读包异常: %s' % ex)
                break
            if payload is None:
                self.log('服务器关闭了连接（已打完 %d 局）' % len(self.results))
                break
            try:
                if not self.handle(payload):
                    break
            except OSError as ex:
                self.log('发送异常: %s' % ex)
                break
            except Exception as ex:
                self.log('处理包异常（已跳过）: %s' % ex)
        try:
            self.sock.close()
        except OSError:
            pass
        return self.results


def main():
    ap = argparse.ArgumentParser(description='Python 版 WindBot（可连打/可无头）')
    ap.add_argument('--host', default='127.0.0.1')
    ap.add_argument('--port', type=int, default=27941)
    ap.add_argument('--name', default='流浪决斗者')
    ap.add_argument('--deck', default='duel_decks/D02.ydk')
    ap.add_argument('--skill', default='generic')
    ap.add_argument('--room', default='', help='房间名（部分服务端用）')
    ap.add_argument('--password', default=None, help='房间密码（密码房用）')
    ap.add_argument('--mode', type=int, default=0, help='0=单局 1=MATCH(BO3) 2=TAG')
    ap.add_argument('--games', type=int, default=1, help='打几局（0=一直打）')
    ap.add_argument('--no-rematch', dest='rematch', action='store_false',
                    help='打完不重开，直接退（旧 WindBot 行为）')
    ap.add_argument('--side-swap', type=int, default=0,
                    help='BO3 每次换备牌从副卡组换进几张（0=不换，原样重交）')
    ap.add_argument('--pace', type=float, default=0.0, help='每手间隔秒数')
    ap.add_argument('--retry-kick', type=int, default=3, dest='retry_kick',
                    help='被服务器踢下线（错误码）时自动重连几次（默认 3，0/1=不重连）')
    ap.add_argument('--verbose', action='store_true')
    ap.add_argument('--no-audit', action='store_true', dest='no_audit',
                    help='关掉失误审计（默认开，写 logs/audit/*.jsonl）')
    ap.add_argument('--audit-dir', default='logs/audit', dest='audit_dir',
                    help='审计文件目录')
    ap.add_argument('--no-clear-backrow', action='store_true',
                    dest='no_clear_backrow',
                    help='关掉「先拆坑再展开」闸门（默认开：空场起手且对手后场≥2 '
                         '时先用旋风类卡拆一张再展开）')
    ap.add_argument('--log-file', default=None)
    a = ap.parse_args()

    if a.no_clear_backrow:
        from combo_skills import tactics as _T0
        _T0.CLEAR_BACKROW_ENABLED = False
        plog('拆坑闸门：已关闭（--no-clear-backrow）', fp=None)

    fp = None
    if a.log_file:
        os.makedirs(os.path.dirname(os.path.abspath(a.log_file)), exist_ok=True)
        fp = open(a.log_file, 'a', encoding='utf-8')

    # ---- 失误审计：默认开 ----
    # 它是"AI 会不会打牌"的唯一可信度量（胜率方差太大、自对弈信号为零），
    # 所以默认就开，别让人忘了加参数导致一批数据白跑。
    audit_path = None
    if not a.no_audit:
        try:
            from combo_skills import audit as _A
            ts = time.strftime('%Y%m%d_%H%M%S')
            deck_tag = os.path.splitext(os.path.basename(a.deck))[0][:28]
            audit_path = os.path.join(a.audit_dir, '%s_%s_%s.jsonl'
                                      % (ts, a.skill, deck_tag))
            if _A.enable(audit_path):
                plog('失误审计 → %s' % audit_path, fp)
            else:
                plog('失误审计开启失败（不影响对局）', fp)
        except Exception as ex:
            plog('失误审计不可用: %s' % ex, fp)

    bot = BotClient(a.host, a.port, a.name, a.deck, a.skill, room=a.room,
                    password=a.password, mode=a.mode, pace=a.pace,
                    verbose=a.verbose, log_fp=fp, rematch=a.rematch,
                    side_swap_n=a.side_swap, games=a.games)
    bot.retry_kick = max(1, int(a.retry_kick or 1))
    res = bot.run()
    if bot.kicked:
        bot.err = '连续 %d 次被服务器踢下线（错误码）→ %s' % (bot.retry_kick,
                                                              bot.err)
    plog('结束：%d 局 %s %s' % (len(res), res,
                               ('err=%s' % bot.err) if bot.err else ''), fp)

    # ---- 失误审计总表 ----
    # 这是判断"这版 skill 有没有变好"的主要依据，比胜率可靠得多：
    # 单局胜负方差太大（30 局标准误 ≈ 8.9pp），而失误数是二值判定。
    try:
        from combo_skills import audit as _A
        if _A.is_enabled():
            rep = _A.format_report('%s / %s' % (a.skill,
                                                os.path.basename(a.deck)))
            for line in rep.splitlines():
                plog(line, fp)
            _A.close()
    except Exception as ex:
        plog('审计报表输出失败: %s' % ex, fp)
    if fp:
        fp.close()
    return 0


if __name__ == '__main__':
    sys.exit(main())
