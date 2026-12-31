# -*- coding: utf-8 -*-
"""本地网络代理（MITM）—— 真正"接管你自己的角色"。

原理：
  你把游戏客户端里的服务器地址从 `真实IP:端口` 改成 `127.0.0.1:代理端口`。
  本程序原样双向转发你和服务器之间的所有数据；当服务器发来"该你决策了"
  （STOC_GAME_MSG 里的 22 种 SelectXxx），代理**抢先**用 AI 算出应答字节，
  以 CTOS_RESPONSE 发回服务器，并把客户端自己那次应答吞掉（避免重复应答）。

  与 WindBot 方案的本质区别：这里客户端是你本人的号/客户端，AI 只是替你做决策。

协议格式（全部实证自 WindBot 源码 YGOSharp.Network）：
  封包 = [uint16 LE 长度][载荷]，长度不含这 2 字节头
  载荷 = [1 字节消息类型][消息体]
  STOC_GAME_MSG(0x01) 的载荷 = [GameMessage 1 字节][消息体]
  CTOS_RESPONSE(0x01) 的载荷 = [应答字节]

state 重建：代理没有 WindBot 的 C# Duel 对象，所以自己从协议流里跟踪
  双方各区域的卡 ID + LP + 回合/阶段（解析 UPDATE_DATA/MOVE/SET/LP_UPDATE/
  NEW_TURN/NEW_PHASE/HINT），再喂给既有的决策引擎 —— 这样"不撞高攻、
  不开自残黑洞"这些智能逻辑在代理模式下依然有效。

我方座位判定：决策提示的消息体第一个字节就是"被问方的座位号"，而服务器
  只会把 SelectXxx 发给必须应答的那一方 —— 所以第一个拦截到的提示即我方座位，
  无需追踪谁先手（GetLocalPlayer 的坑直接绕开）。
"""
import argparse
import collections
import os
import random
import shutil
import socket
import struct
import sys
import threading
import time

from combo_skills import protocol as P
from external_policy_server import make_policy
from match_tools import room_label, side_plan_from_env, swap_plan

# ---- 协议常量 ----
CTOS_RESPONSE = 0x01
CTOS_HAND_RESULT = 0x03
CTOS_TP_RESULT = 0x04
CTOS_PLAYER_INFO = 0x10
CTOS_EXTERNAL_ADDRESS = 0x17
CTOS_CREATE_GAME = 0x11
CTOS_JOIN_GAME = 0x12
STOC_GAME_MSG = 0x01
STOC_SELECT_HAND = 0x03
STOC_SELECT_TP = 0x04
STOC_JOIN_GAME = 0x12
STOC_TYPE_CHANGE = 0x13
STOC_DUEL_END = 0x16
STOC_REPLAY = 0x17
# 0x18 = 服务器把"你的思考时间开始计时"告诉客户端，客户端必须回
# CTOS_TIME_CONFIRM(0x15) 确认。真客户端是单线程顺序处理，所以它的确认
# 一定排在后续任何应答之前；代理是双线程、秒答，会抢在确认前面 ——
# 这个包序差异是"发动魔法后卡死"的头号嫌疑，见 _autoplay 里的顺序屏障。
STOC_TIME_LIMIT = 0x18
CTOS_TIME_CONFIRM = 0x15
STOC_DUEL_START = 0x15
STOC_CHANGE_SIDE = 0x07
STOC_WAITING_SIDE = 0x08

# 终局后等客户端把 .yrp 落盘的最长秒数。
# 实测：自动保存模式要等结算动画播完，1.2 秒常常不够 → 曾经整场都收不到。
REPLAY_WAIT = 8.0

# 额外卡组类型位（融合/同调/超量/连接）。⚠️ 千万别写成 0x41：
# 0x1 是"怪兽卡"，会让所有怪兽都被判成额外卡组。
EXTRA_BITS = 0x40 | 0x2000 | 0x800000 | 0x4000000


def split_client_deck(body):
    """把客户端自己发的 `CTOS_UPDATE_DECK` 拆成 (main, extra, side)。

    body = `int32(主+额外张数) int32(副张数) int32*卡id`，id 顺序是 **主、额外、副**。

    协议里主卡组和额外卡组之间**没有分隔字段**，只有个合计数。所以靠卡表推断
    分界：额外卡组怪（融合/同调/超量/连接）必然排在主卡组之后，从尾部往回扫，
    连着是额外怪的那一段就是额外卡组。返回 None 表示这个包不可信（长度对不上）。
    """
    if len(body) < 8:
        return None
    total, nside = struct.unpack_from('<ii', body, 0)
    if total < 0 or nside < 0 or 8 + 4 * (total + nside) != len(body):
        return None
    ids = list(struct.unpack_from('<%di' % (total + nside), body, 8))
    pool, side = ids[:total], ids[total:]
    from combo_skills import board
    cut = total
    while cut > 0:
        info = board.card_info(pool[cut - 1])
        if info is None:
            break
        if int(info.get('type') or 0) & EXTRA_BITS:
            cut -= 1
        else:
            break
    return pool[:cut], pool[cut:], side
CTOS_UPDATE_DECK = 0x02
CTOS_HS_READY = 0x22
CTOS_HS_START = 0x25

# 客户端版本号（1.036.2 -> 0x1362）。
# ygopro 1.036 的联机模式在"单人/人机"场景下的关键点：
#   AI.Server 是【单房间】服务器 —— 它不维护房间列表，
#   任何一条 JOIN_GAME 都直接进那个唯一房间。
#   而客户端联机模式进来后停在"房间列表"界面，列表永远是空的，
#   所以用户手动根本点不进房（这就是之前"客户端连上代理却代打 0 手"的原因）。
# --auto-join 就是替客户端补这一条 JOIN_GAME。
CLIENT_VERSION = 0x1362


def load_ydk_payload(path):
    """把 .ydk 读成 CTOS_UPDATE_DECK 的 payload（不含消息类型字节）。

    真客户端在房间界面点【准备】前必须先发这条，服务器才知道你打什么卡组；
    托管时客户端是纯观战、没人去点"选卡组"，所以这里替它发。
    格式：int32(主+额外张数) int32(副张数) int32*卡id（主→额外→副）
    """
    main, extra, side, cur = [], [], [], None
    with open(path, encoding='utf-8') as f:
        for line in f:
            line = line.strip()
            if line.startswith('#'):
                if line == '#main':
                    cur = main
                elif line == '#extra':
                    cur = extra
                elif line in ('#!side', '#side'):
                    cur = side
                continue
            if cur is not None and line.isdigit():
                cur.append(int(line))
    p = struct.pack('<ii', len(main) + len(extra), len(side))
    for cid in main + extra + side:
        p += struct.pack('<i', cid)
    return p


def _utf16(s, pad_chars=None):
    b = s.encode('utf-16-le')
    if pad_chars is not None:
        b = b + b'\x00' * (pad_chars * 2 - len(b))
    return b

# 状态重建与消息名表放在 duel_state.py —— headless 的 Python bot 用的是
# 完全同一份逻辑（同一条服务器广播、同一套决策），不然两边打出来的结果没法比。
from duel_state import GM, LOC_DECK, LOC_HAND, LOC_MZONE, LOC_SZONE  # noqa: E402
from duel_state import LOC_GRAVE, LOC_REMOVED, LOC_EXTRA, DuelState  # noqa: E402,F401

# 只自动应答"我们有解析器"的消息；其余透传给客户端（避免瞎回导致 RETRY）
AUTO_IDS = {k: v for k, v in GM.items() if v in P.PARSERS}


# stdout 写锁：s2c / c2s 两个线程都会打日志。
# sys.stdout 的 TextIOWrapper 不是线程安全的 —— 并发 write 时后一行的文本会插到
# 前一行的换行符之前，日志变成 "…属正常收尾[proxy 21:12:34] 处理服务器包异常…"
# 粘成一坨，排查时没法读。所有输出统一走这把锁。
_PRINT_LOCK = threading.Lock()


def plog(*a, **k):
    with _PRINT_LOCK:
        print(*a, **k)


def recv_exact(sock, n):
    buf = b''
    while len(buf) < n:
        try:
            chunk = sock.recv(n - len(buf))
        except OSError:
            return None
        if not chunk:
            return None
        buf += chunk
    return buf


def read_packet(sock):
    hdr = recv_exact(sock, 2)
    if hdr is None:
        return None
    (ln,) = struct.unpack('<H', hdr)
    if ln == 0:
        return b''
    return recv_exact(sock, ln)


class Proxy:
    def __init__(self, cli, srv, policy, verbose=False, unparsed_timeout=20.0,
                 trace=False, auto_hand=True, passive=False, auto_join=False,
                 auto_ready=False, my_deck=None, join_delay=1.5, pace=0.0,
                 pace_file=None, manual_file=None, match_mode=False,
                 side_swap_n=0, auto_reconnect=False, room_name='',
                 room_password=None, auto_time_confirm=True,
                 replay_dir=None, replay_out=None, side_advisor=False):
        self.cli = cli
        self.srv = srv
        self.policy = policy
        self.verbose = verbose
        self.trace = trace
        # 出手节奏（秒/次决策）。
        # 🔴 不加节奏时 AI 会在十几秒内把整局打完（实测 166 手 / 14 秒，约 84ms 一手），
        # 客户端的动画根本跟不上，人看到的就是"刚进游戏几步就断了"——其实那局已经打完、
        # 对手退出、房间解散。加 0.9s 节奏后一局约 2~3 分钟，既能看清也方便评估卡组。
        self.pace = max(0.0, float(pace or 0))
        # 运行中可切换节奏：给一个文件路径，每手前读一次（stat 比对 mtime，
        # 没变就不读盘）。启动器写这个文件就能在【极速/观看】之间实时切换，
        # 不用停环境重开一局。
        self.pace_file = pace_file
        self._pace_stamp = None
        # 运行中切换【AI 托管 / 手动接管】：文件里写 1 = 把决策权交还客户端
        # （提示照常转发，自己右键点，跟没装代理一样），写 0 = 恢复 AI 代打。
        # 用途：AI 某一步走不通、或客户端界面跟服务器错位时，不用停环境重开，
        # 直接切成手动把这一局救回来。
        self.manual_file = manual_file
        # ---- 对局录像 ----
        # 客户端（ygopro_gui）联机对战时会把每一盘写进 replay/ 目录。
        # 一整场结束（STOC_DUEL_END）后把本场新产生的 .yrp 收走，
        # 按「日期_AI对练_序号」重命名存到 replay_out。
        # 无头模拟不起客户端，所以没有录像 —— 那个模式本来就不需要。
        self.replay_dir = replay_dir
        self.replay_out = replay_out
        self._replay_seen = set()
        self._replay_start = time.time()
        # 兼容"只保留最后一份"的客户端：它每盘覆盖同一个 _LastReplay.yrp，
        # 没有新文件名可用，只能靠 mtime 判断这一盘是不是新写出来的。
        self._replay_last_mtime = 0.0
        if replay_dir and os.path.isdir(replay_dir):
            try:
                self._replay_seen = {
                    os.path.join(replay_dir, fn)
                    for fn in os.listdir(replay_dir)
                    if fn.lower().endswith('.yrp')}
            except OSError:
                pass
        self._manual_stamp = None
        self.manual = False
        self.duel_over = False
        self.auto_hand = auto_hand
        self.passive = passive
        self.auto_join = auto_join
        self.joined = False      # auto-join 只补一次
        # 🔴 真 ygopro 客户端【自己会发 JOIN_GAME】（它在房间列表点加入/自动加入）。
        # 以前收到 PLAYER_INFO 就抢着代发，服务器收到两条 JOIN_GAME →
        # 直接踢人，客户端显示"网络传输发生错误"（system 1402）。
        # 所以改成：先等客户端自己进房，超时才补。
        self.player_info_at = 0.0
        self.join_delay = join_delay
        self.auto_ready = auto_ready
        self.my_deck = my_deck   # 托管方卡组 .ydk（进房后代客户端选）
        self.deck_sent = False
        self.ready_sent = False
        # ---- MATCH / BO3 ----
        # 服务器 mode=1 时一场可以连打 2~3 盘，盘间会发 STOC_CHANGE_SIDE 要求换备牌。
        # 托管状态下没人去点"换备牌"界面，必须代它回一条 UPDATE_DECK，
        # 否则下一盘永远开不起来（客户端会卡在换牌界面等人操作）。
        self.match_mode = match_mode
        self.side_swap_n = max(0, int(side_swap_n or 0))
        # 🔴 2026-11-01：换备牌的依据统一为「AI辅助」。
        #    launcher 传 --side-advisor 打开这条链路；没开 AI辅助就一张都不换。
        #    不传（模拟对手 / 老脚本）则保留旧的 --side-swap N 启发式，互不干扰。
        self.side_advisor_mode = bool(side_advisor)
        self.changes_side = 0
        self._deck_cur = None    # (main, extra, side) 当前生效的卡组
        self._side_base = None
        self._side_planned_round = None
        self._review_complete = False
        # 上一局对手信息：盘间 reset_duel() 会清空 zones，必须先累积下来
        self._opp_seen = set()   # 本场日志里记录过的全部对手卡号
        self._opp_last = {}      # 上一盘终局的 场上/墓地/除外 快照
        self._side_pending_at = 0.0   # 收到 CHANGE_SIDE 的时刻（判"换备牌卡住"用）
        self._side_warned = False
        self._side_submitted = False  # 这一轮换备牌我们有没有代交过
        self._side_retried = False    # 这一轮有没有做过"重发卡组"的兜底
        if my_deck:
            try:
                from bot_client import read_ydk
                m, e, sd = read_ydk(my_deck)
                self._deck_cur = (m, e, sd)
            except Exception as ex:
                self.log('读取卡组失败（忽略）: %s' % ex)
        # ---- 房间（密码房）----
        # 代理对握手包是纯转发，密码本来就跟着客户端自己发的那条走；
        # 只有"客户端没自己进房、要代理代发"时才需要这两个值。
        self.room_name = room_name or ''
        self.room_password = room_password
        # ---- 断线续场（实验性）----
        # 一场 MATCH 打完后服务端会解散房间。默认由客户端自己显示"连接已断开"，
        # 用户重新点连接即可。打开这个开关后代理会：不关客户端 socket → 等
        # host_ai 把服务端起回来 → 用【客户端自己的握手包原文】重新进房 → 交卡组 → 准备。
        self.auto_reconnect = auto_reconnect
        self.reconnecting = False
        self.reconnect_attempts = 0
        self.hs = {}             # 客户端原始握手包 {0x17:..., 0x10:..., 0x12:...}
        self.started_once = False
        # ---- 房主开局 ----
        # 服务器**不会自己开局**：必须由房主在"双方都 ready"后发 CTOS_HS_START(0x25)。
        # 真客户端是房主时由人的手点"开始"；托管状态下没人点 → 代理必须代发，
        # 否则房间永远停在"都准备好了但不开打"（实测：重连后新房间就卡死在这）。
        self.room_seat = None
        self.room_host = False
        self.room_ready = {0: False, 1: False}
        self.hs_started = False
        self.start_requests = 0
        self.duel_running = False
        self._last_start_at = 0.0
        # 发送锁：s2c 线程（代打应答）和 c2s 线程（转发客户端的包）会同时写
        # 同一个服务器 socket。sendall 不是原子的 —— 两条包交错会直接把字节流
        # 写坏，服务器判非法包 → 断开（表现为"连上就掉"）。必须串行化。
        self.send_lock = threading.Lock()
        self.unparsed_timeout = unparsed_timeout
        self.lock = threading.Lock()
        self.ds = DuelState()
        # 每种 CTOS 类型"还欠几次"客户端应答要吞。
        # 用计数器而不是一次性标志：客户端的应答可能比服务器的下一个提示更晚到，
        # 一次性标志会被前一个迟到的应答消耗掉，导致后一个应答漏吞 -> 服务器收到
        # 重复应答 -> MSG_RETRY（实测踩过：#71 吞掉后 #72 的应答漏发）。
        self.suppress = {}
        self.pending_type = None           # 等客户端应答的类型
        self.pending_until = 0.0           # 超时则代注入
        self.pending_msg = None            # pending 对应的消息名（看门狗生成合法默认应答用）
        self.stop = threading.Event()
        self.count = 0
        self.leaked = 0          # 被误转发给客户端的决策提示数（应恒为 0）
        # ---- MSG_RETRY 重发机制 ----
        # 服务器判定"上一手应答非法"时会发 MSG_RETRY(1)，然后**等客户端重发**，
        # 期间不再发任何新包。代理以前把它当纯通知透传、从不重发 ->
        # 服务器永久等待 -> 双方界面一起定格（本地双开实测 81 秒零包）。
        # WindBot 源码更直接：OnRetry 里 Connection.Close() 直接投降
        # （说明"这条路径不重发就会死"）。
        self.last_resp = None            # 上一次发给服务器的应答（不含类型字节）
        self.last_resp_type = CTOS_RESPONSE   # 它属于哪种 CTOS（猜拳是 0x03/0x04）
        self.last_hint_payload = None    # 上一次被吞掉的完整决策提示包（重试兜底要用）
        self.last_hint_name = None
        self.retries = 0                 # 连续 RETRY 次数（成功代打后清零）
        # 卡住检测：最后一次收到服务器包的时刻（看门狗用它判定"双方都沉默了"）
        self.last_rx_at = time.time()
        self._stall_logged = False
        self._stall_retried = False      # 卡住时是否已经试过"重发上一次应答"
        # ---- 包序屏障（0x18 TimeLimit -> 0x15 TimeConfirm -> 应答）----
        # 真客户端单线程：收到 STOC_TIME_LIMIT 就先回 CTOS_TIME_CONFIRM，
        # 之后才会发自己的应答。代理是秒答，会抢在确认前把应答发出去。
        self.time_limit_pending = 0     # 已转发给客户端、还没等到确认的 TimeLimit 数
        self.seen_time_confirm = False  # 见过真客户端的 TimeConfirm 才启用屏障
        self.deferred = []              # 被屏障挡住的待发应答 [(pkt, ts)]
        # 2026-10-20：改成【代理自己代发 TimeConfirm】。
        # 以前的"等客户端确认"会让每一次决策凭空多出 0~1.5 秒等待 ——
        # 客户端在播抽卡/发动动画时，它的确认会迟到 1~3 秒（实测 11:04:38 那次
        # 排队 2 秒后兜底放行，客户端 1 秒后才确认），表现就是
        # "抽卡、强欲而谦虚之壶选卡时明显卡一下，别的回合直接过"。
        # 决策本身只要 0.006~0.07 毫秒（bench_decide.py 实测），根本不是 AI 在思考。
        # 现在：收到发给我方的 0x18 就立刻回 0x15（包序与真客户端完全一致），
        # 然后把客户端稍后补发的那条 0x15 吞掉（计数器，复用 suppress）。
        self.auto_time_confirm = bool(auto_time_confirm)
        self.tc_sent = 0                # 代理代发的 TimeConfirm 条数
        # 最近 120 个双向包的原始字节：卡死时一次性打出来，不用再靠猜
        self.ring = collections.deque(maxlen=120)

    # ---- 发送 ----
    def _send(self, sock, payload):
        with self.send_lock:
            sock.sendall(struct.pack('<H', len(payload)) + payload)

    def to_server(self, payload):
        if self.reconnecting:
            return               # 上游正在换连接，这一条丢掉（别把旧 socket 写崩）
        self._send(self.srv, payload)

    def to_client(self, payload):
        self._send(self.cli, payload)

    def log(self, msg):
        if self.verbose:
            # 打时间戳：没有它，"一局到底跑了多久""是不是几十毫秒就打完"根本看不出来。
            plog('[proxy %s] %s' % (time.strftime('%H:%M:%S'), msg), flush=True)

    # ---- 包序屏障：STOC_TIME_LIMIT -> CTOS_TIME_CONFIRM -> 应答 ----
    def _emit_resp(self, pkt):
        """发应答；若客户端还没确认 TimeLimit，就先排队，等确认到了再发。

        真客户端是"收到 TimeLimit 立刻确认，然后才发自己的应答"，单线程天然有序。
        代理是 s2c 线程秒答，很容易抢在客户端那条确认前面 —— 服务器看到的
        包序就和真客户端不一样了。实测卡死那一次正是这种错序。
        """
        with self.lock:
            if self.seen_time_confirm and self.time_limit_pending > 0:
                self.deferred.append((bytes(pkt), time.time()))
                self.log('包序屏障：应答先排队，等客户端 TimeConfirm（待发 %d 条）'
                         % len(self.deferred))
                return
        self.to_server(pkt)

    def _flush_deferred(self, force=False):
        now = time.time()
        send_now, keep = [], []
        with self.lock:
            if not self.deferred:
                return
            if force or self.time_limit_pending <= 0:
                send_now, self.deferred = [p for p, _ in self.deferred], []
            else:
                for p, ts in self.deferred:
                    # 客户端迟迟不确认也不能把对局吊死：1.5 秒后照发。
                    # 这个值要够大 —— 客户端正在播卡片发动动画时，它的
                    # TimeConfirm 迟到 1 秒是常态（实测卡死那次就是 ~1s）。
                    if now - ts > 1.5:
                        send_now.append(p)
                    else:
                        keep.append((p, ts))
                self.deferred = keep
        for p in send_now:
            try:
                self.to_server(p)
            except OSError:
                self.stop.set()
                return
        if send_now:
            self.log('包序屏障：补发 %d 条应答' % len(send_now))

    def _pace_now(self):
        """当前出手节奏。配了 pace_file 就每手读一次（mtime 变了才真读盘）。

        极速（0）= 整局十几秒跑完，适合批量迭代 skill；
        观看（0.9 左右）= 一局 3~4 分钟，适合人工验收。
        """
        if not self.pace_file:
            return self.pace
        try:
            st = os.stat(self.pace_file)
            stamp = (st.st_mtime_ns, st.st_size)
            if stamp != self._pace_stamp:
                self._pace_stamp = stamp
                with open(self.pace_file, encoding='utf-8') as f:
                    txt = f.read().strip()
                v = float(txt) if txt else 0.0
                v = min(10.0, max(0.0, v))
                if abs(v - self.pace) > 1e-6:
                    self.pace = v
                    self.log('出手节奏切换为 %s' % (
                        '极速（全速跑，适合刷数据）' if v <= 0 else '%.2f 秒/手（观看）' % v))
        except (OSError, ValueError):
            # 文件被删/写到一半：沿用上一次的值，绝不影响对战
            pass
        return self.pace

    def _manual_now(self):
        """当前是否"手动接管"（决策权交还客户端）。

        文件内容写 1 就是手动、0 就是 AI。切换瞬间要做两件事：
        1) 清空 suppress 计数 —— 否则手动期间客户端自己的应答还会被当成
           "AI 已经代答过"吞掉，用户点了没反应，比卡住更迷惑。
        2) 打一行日志点名，方便事后从日志确认到底是什么时候切的。
        """
        if not self.manual_file:
            return self.manual
        try:
            st = os.stat(self.manual_file)
            stamp = (st.st_mtime_ns, st.st_size)
            if stamp != self._manual_stamp:
                self._manual_stamp = stamp
                with open(self.manual_file, encoding='utf-8') as f:
                    txt = f.read().strip().lower()
                v = txt not in ('', '0', 'off', 'ai', 'false', 'no')
                if v != self.manual:
                    self.manual = v
                    with self.lock:
                        self.suppress.clear()
                        self.pending_type = None
                    self.log('切换为【%s】' % (
                        '手动接管：决策提示交回客户端，自己右键点' if v
                        else 'AI 托管：决策由 AI 代答，客户端纯观战'))
        except OSError:
            pass
        return self.manual

    def _legal_resp(self, name, body, resp):
        """把 AI 的答案修成【协议合法】的答案。

        不做这层，遇到下面两种 SelectChain 就会给出非法应答：
        服务器回 MSG_RETRY 等我们重发，双方一起卡死。

        WindBot 源码 GameBehavior.OnSelectChain 是权威口径：
          - count == 0            -> 必须回 -1（没有任何可连锁项）
          - count == 1 且 forced  -> 必须回 0（唯一且强制，不允许"不发"）
        日志里出现过的 body 全是 count=0（11 字节 = player1 + count1 +
        specount1 + hint1:4 + hint2:4），那时候回 -1 是对的；
        真正会炸的是"唯一强制连锁"，例如对方发动的永续魔法。
        """
        if name != 'SelectChain' or not body or len(body) < 3:
            return resp
        try:
            count = body[1]
        except IndexError:
            return resp
        if count == 0:
            return P.enc_int32(-1)
        # 每个连锁项 14 字节：flag(1) forced(1) id(4) con(1) loc(1) seq(1) sseq(1) desc(4)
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

    def _autoplay(self, name, body, payload=None):
        """AI 代答一次决策。成功代答返回 True（该提示不再转发给客户端）。

        代打：只回服务器，【绝不转发】给客户端。客户端的棋盘完全由通知类消息
        （MOVE/SET/UPDATE_DATA/NEW_PHASE/NEW_TURN...）驱动，决策提示对它没有
        渲染价值；吞掉它，客户端界面只会更干净（纯观战，零弹窗）。

        协议层已验证：吞掉提示不影响服务器接收我们的应答
        （proxy_repro.py：真 AI.Server 0 次 MSG_RETRY，正常终局）。
        """
        with self.lock:
            if self.ds.my_seat is None and body:
                self.ds.my_seat = body[0] & 1
            state = self.ds.to_state()
            # 每手顺手记一次对手公开出现的卡（盘间 reset 会清空，先累积）
            self._note_opponent(state)
            hint = self.ds.hint
            # 提示码一次性：读完就清零，否则下一个没带提示的选择决策会读到
            # 上一条的残留（"要回手牌"读成"要破坏"），剧本会拿安全地带去送墓。
            # 与 bot_client.decide 同一处理，两条链路必须一致。
            self.ds.hint = 0
        t_start = time.perf_counter()
        resp = None
        try:
            resp = self.policy.decide(name, body, state, hint)
        except Exception as ex:
            # 🔴 绝不把提示转交客户端！一旦转发，真人客户端立刻弹出
            # 「连锁？」「是否发动？」的模态窗，必须手动右击选"否"才能继续
            # —— 这正是"对手每做一步就卡住不动"的根因。
            # 异常时用【协议合法的默认应答】顶上（长度/字段按消息类型算好），
            # 打法差一点无所谓，决斗必须继续。
            self.log('决策异常 %s: %s -> 改用协议安全默认应答' % (name, ex))
        if resp is None:
            resp = P.safe_default(name)
        # 协议合法性守卫：AI 的答案再"合理"，不合法就等于把连接卡死
        resp = self._legal_resp(name, body, resp)
        # 决策耗时探针：卡顿时别再靠"手感"猜是 AI 在思考还是协议在等。
        # 正常 decide 只要 0.01~0.1 毫秒（bench_decide.py 实测），
        # 这里只量"算答案"的时间，不含 --pace 的刻意等待。
        cost_ms = (time.perf_counter() - t_start) * 1000
        if cost_ms > 50:
            self.log('! 决策耗时 %.1f ms（异常偏慢，正常应 <1ms）：%s'
                     % (cost_ms, name))
        try:
            # 出手节奏：先等一会再把答案发出去，让客户端把动画播完。
            # 用 stop.wait 而不是 sleep，停止/断线时能立刻退出。
            pace = self._pace_now()
            if pace > 0:
                self.stop.wait(pace)
            # 走屏障：保证"N 秒确认 -> 我方应答"的包序和真客户端一致
            self._emit_resp(bytes([CTOS_RESPONSE]) + bytes(resp))
        except OSError:
            self.stop.set()
            return False
        with self.lock:
            self.pending_type = None
        # 记下来：万一服务器判定这手非法发 MSG_RETRY，要原样重发（见 pump_s2c）
        self.last_resp = bytes(resp)
        self.last_resp_type = CTOS_RESPONSE
        self.last_hint_payload = payload
        self.last_hint_name = name
        self.retries = 0
        self.count += 1
        self.log('代打 #%d %s body=%s resp=%s（不转发客户端）'
                 % (self.count, name, body.hex(), resp.hex()))
        return True

    # ---- 断线续场（实验性）----
    def _reconnect(self):
        """上游断开时尝试自动续场：保持客户端 socket 不动，换一条新上游连接。

        为什么需要它：一场 MATCH 打完后服务端会解散房间、关掉我们这条上游连接，
        客户端这时就显示"连接已断开"。如果代理**不把 FIN 转给客户端**，而是自己
        重连、用【客户端自己的握手包原文】重新进房，客户端就有机会无感进入下一场
        （它从没收到过断开，只会看到"又进了一个房间"）。

        风险：真客户端在终局画面上收到新的 JOIN_GAME/TYPE_CHANGE 会怎么反应，
        只能实测。所以这是可选项（--auto-reconnect），失败就退回老行为。
        """
        if not self.auto_reconnect or self.reconnect_attempts >= 5:
            return False
        if self.stop.is_set():
            return False
        self.reconnect_attempts += 1
        self.reconnecting = True
        self.log('上游断开 —— 第 %d 次尝试自动续场（客户端连接保持不动）'
                 % self.reconnect_attempts)
        try:
            self.srv.close()
        except OSError:
            pass
        host = getattr(self, 'real_host', None)
        port = getattr(self, 'real_port', None)
        if not host:
            self.reconnecting = False
            return False
        new = None
        deadline = time.time() + 40
        while time.time() < deadline and not self.stop.is_set():
            try:
                new = socket.create_connection((host, port), timeout=3)
                break
            except OSError:
                time.sleep(0.5)
        if new is None:
            self.log('续场失败：%.0f 秒内没连上新上游' % 40)
            self.reconnecting = False
            return False
        new.settimeout(None)
        self.srv = new
        # 用客户端【原文】握手包重放 —— 房间名/密码/版本全都原样，不用猜格式
        replay = [self.hs.get(CTOS_EXTERNAL_ADDRESS),
                  self.hs.get(CTOS_PLAYER_INFO),
                  self.hs.get(CTOS_JOIN_GAME)]
        sent = 0
        for pkt in replay:
            if pkt:
                try:
                    self._send(new, pkt)
                    sent += 1
                except OSError:
                    pass
        if not replay[2]:
            # 客户端从来没发过 JOIN_GAME（被我们代发过）→ 自己造一条
            jg = (bytes([CTOS_JOIN_GAME]) + struct.pack('<h', CLIENT_VERSION)
                  + bytes([0xCC, 0xCC, 0, 0, 0, 0]) + _utf16(self.room_name, 20))
            if self.room_password:
                jg += _utf16(self.room_password, 20)
            self._send(new, jg)
        with self.lock:
            self.suppress.clear()
            self.deferred = []
            self.time_limit_pending = 0
            self.pending_type = None
            self.ds.reset_duel()
            if hasattr(self.policy, 'reset'):
                self.policy.reset()
            self.ds.my_seat = None
        self.duel_over = False
        self.deck_sent = False
        self.ready_sent = False
        self.changes_side = 0        # 新的一场，换备牌计数归零
        if self._side_planned_round is not None and self._side_base:
            self._deck_cur = self._side_base
            self._side_planned_round = None
        self.hs_started = False
        self.room_ready = {0: False, 1: False}
        self.last_rx_at = time.time()
        self.reconnecting = False
        self.log('已重连上游并重放 %d 条握手包，等服务器回 JOIN_GAME…' % sent)
        return True

    # ---- 服务器 -> 客户端 ----
    def pump_s2c(self):
        try:
            while not self.stop.is_set():
                payload = read_packet(self.srv)
                if payload is None:
                    if self._reconnect():
                        continue
                    self.log('服务器关闭了连接（s2c EOF）')
                    break
                try:
                    self._on_server_packet(payload)
                except Exception as ex:
                    # 单个包处理失败 = 掉线一整局，绝不能这么脆。
                    # 这里只跳过这个包（不转发：转发可能造成重复应答），继续对战。
                    self.log('处理服务器包异常（已跳过该包）: %s' % ex)
        except Exception as ex:
            self.log('s2c 异常: %s' % ex)
        finally:
            self.stop.set()

    # ---- 对局录像收集 ----
    def _collect_replay(self):
        """整场结束后，把 replay 目录里本场新写的 .yrp 收走重命名。

        放线程里做，并且**轮询**：客户端不是收到终局包就立刻落盘
        （自动保存模式要等结算动画走完，慢的时候 3~5 秒），
        只扫一次 1.2 秒会漏 —— 这是"打完了却没录像"的一半原因。
        """
        if not self.replay_out or not self.replay_dir:
            return
        threading.Thread(target=self._collect_replay_worker,
                         daemon=True).start()

    def _replay_scan(self):
        """返回这一盘新产生的 [(路径, mtime)]。没有就返回空列表。

        先找"时间戳文件名"的新录像；只有这类一个都没有时，才退回到
        `_LastReplay.yrp`（只保留最后一份的客户端）。两者同时更新时
        只收时间戳那个 —— 否则同一盘会存成两个文件。
        """
        out = []
        last_hit = None
        try:
            names = sorted(os.listdir(self.replay_dir))
        except OSError:
            return out
        for fn in names:
            if not fn.lower().endswith('.yrp'):
                continue
            p = os.path.join(self.replay_dir, fn)
            try:
                st = os.stat(p)
            except OSError:
                continue
            if st.st_size < 64:
                # 客户端刚建完文件、内容还没写完，下一轮再看
                continue
            if fn.lower() == '_lastreplay.yrp':
                # 覆盖式文件：没有新文件名，只能比 mtime
                if st.st_mtime > max(self._replay_start, self._replay_last_mtime):
                    last_hit = (p, st.st_mtime)
                continue
            if p in self._replay_seen or st.st_mtime < self._replay_start:
                continue
            out.append((p, st.st_mtime))
        if out:
            if last_hit:
                # 同一次对局的副本，记账免得下次当"新录像"再收一遍
                self._replay_seen.add(last_hit[0])
                self._replay_last_mtime = max(self._replay_last_mtime, last_hit[1])
            return out
        return [last_hit] if last_hit else []

    def _replay_take(self, fresh):
        os.makedirs(self.replay_out, exist_ok=True)
        for p, mt in fresh:
            self._replay_seen.add(p)
            self._replay_last_mtime = max(self._replay_last_mtime, mt)
            no = self._replay_next_no()
            dst = os.path.join(
                self.replay_out,
                '%s_AI对练_%03d.yrp' % (time.strftime('%Y%m%d'), no))
            shutil.copy2(p, dst)
            try:
                kb = os.path.getsize(dst) / 1024.0
            except OSError:
                kb = 0.0
            self.log('录像已保存：%s（%.1f KB，源 %s）'
                     % (os.path.basename(dst), kb, os.path.basename(p)))

    def _replay_diagnose(self):
        """没等到新录像时，说清楚到底是哪一环断的。

        没有这段的话，用户只能看到"没录像"，分不清是
        ① 客户端没开自动保存 ② 写在了别的目录 ③ 落盘太慢。
        """
        try:
            files = []
            for fn in os.listdir(self.replay_dir):
                if fn.lower().endswith('.yrp'):
                    try:
                        files.append((os.stat(os.path.join(self.replay_dir, fn)).st_mtime, fn))
                    except OSError:
                        pass
        except OSError:
            return
        if not files:
            self.log('  ↳ %s 里一个 .yrp 都没有 → 客户端根本没在写录像；'
                     '检查 system.conf 的 auto_save_replay 是否为 1'
                     % self.replay_dir)
            return
        files.sort(reverse=True)
        mt, fn = files[0]
        self.log('  ↳ %s 里最新的是 %s（%s），不是本场新写的；'
                 '若客户端刚打完就来查，试着多等几秒'
                 % (self.replay_dir, fn,
                    time.strftime('%m-%d %H:%M:%S', time.localtime(mt))))

    def _collect_replay_worker(self):
        deadline = time.time() + REPLAY_WAIT
        try:
            if not os.path.isdir(self.replay_dir):
                self.log('!! 录像目录不存在：%s' % self.replay_dir)
                return
            while time.time() < deadline:
                time.sleep(0.4)
                fresh = self._replay_scan()
                if fresh:
                    self._replay_take(fresh)
                    return
            self.log('（这一盘没等到新录像文件）')
            self._replay_diagnose()
        except Exception as ex:
            self.log('!! 收录像失败：%r' % (ex,))

    def _replay_next_no(self):
        mx = 0
        try:
            for fn in os.listdir(self.replay_out):
                m = __import__('re').search(r'AI对练_(\d+)\.yrp$', fn)
                if m:
                    mx = max(mx, int(m.group(1)))
        except OSError:
            pass
        return mx + 1

    # ---- 上一局对手信息（给盘间换备牌问大模型用）----
    def _note_opponent(self, state):
        """把这一刻对手公开区域里出现过的卡号累积进本场记录。

        用户：「如果发送对方信息有困难，就把该局日志中记录过的对方卡全发送就行」。
        这里不挑区域、不猜卡组，凡是对手露过面的卡号一律记下 —— 代理看不到
        对手手牌/盖卡的真实卡号，累积记录是最完整的可用信息。
        """
        try:
            p1 = (state or {}).get('p1') or {}
            for key in ('hand', 'mzone', 'szone', 'grave', 'banished', 'extra'):
                for cid in (p1.get(key) or []):
                    try:
                        c = int(cid)
                    except (TypeError, ValueError):
                        continue
                    if c > 0:
                        self._opp_seen.add(c)
        except Exception:                                # noqa: BLE001
            pass

    def _snapshot_opponent(self):
        """抓一份「上一盘终局」的对手场上 / 墓地 / 除外 快照。"""
        try:
            st = self.ds.to_state()
            p1 = st.get('p1') or {}
            self._opp_last = dict(
                (k, [int(c) for c in (p1.get(k) or []) if c])
                for k in ('mzone', 'szone', 'grave', 'banished'))
            self._note_opponent(st)
        except Exception:                                # noqa: BLE001
            self._opp_last = {}

    def _side_context(self, m, e, sd):
        """盘间问大模型时要发的全部信息。"""
        return {
            'opp_seen': sorted(self._opp_seen),
            'opp': dict(self._opp_last),
            'main': [int(c) for c in m],
            'extra': [int(c) for c in e],
            'side': [int(c) for c in sd],
        }

    def _apply_ai_side(self, m, e, sd):
        """按 AI辅助 的建议换备牌。返回 (main, side)，任何不确定都原样返回。"""
        from combo_skills import side_advisor as SA
        if os.environ.get('YGO_ADAPTIVE_SIDE') == '1':
            current_main, _, current_side = self._deck_cur
            if not SA.enabled() or not self._opp_seen:
                return current_main, current_side
            from bot_designer import load_profile
            ctx = self._side_context(m, e, sd)
            ctx['side_note'] = (load_profile(m, e) or {}).get('side_note', '')
            sug = SA.suggest(ctx)
            if not sug:
                return current_main, current_side
            from bot_client import side_swap_by_suggestion
            return side_swap_by_suggestion(m, sd, sug['out'], sug['in'])
        if not SA.enabled():
            self.log('换备牌依据 = AI辅助：当前【未开启】⇒ 一张都不换，原样重交')
            return m, sd
        sug = SA.suggest(self._side_context(m, e, sd))
        if not sug:
            self.log('换备牌：AI辅助没给出合法建议 ⇒ 原样重交，不换牌。原因：%s'
                     % (SA.last_error() or '未知'))
            return m, sd
        from bot_client import side_swap_by_suggestion
        nm, nsd = side_swap_by_suggestion(m, sd, sug['out'], sug['in'])
        if nm == list(m) and nsd == list(sd):
            self.log('换备牌：建议没能 1:1 落地 ⇒ 不换')
            return m, sd
        # 换完自检：主卡组必须 40~60 张。推断不出主/额外边界时可能算出
        # 非法张数 —— 那就宁可原样重交（合法、只是没换牌），也不能提交非法卡组。
        if not (40 <= len(nm) <= 60):
            self.log('换备牌后主卡组 %d 张（非法）→ 退回原样重交' % len(nm))
            return m, sd
        self.log('换备牌【AI辅助】：换出 %d 张 / 换入 %d 张，'
                 '主 %d→%d 张、副 %d→%d 张（都没变）｜%s'
                 % (len(sug['out']), len(sug['in']), len(m), len(nm),
                    len(sd), len(nsd), sug.get('why') or ''))
        self.log('  问询依据：本场记录到对手卡 %d 种；上一盘终局 %s'
                 % (len(self._opp_seen),
                    '、'.join('%s=%d' % (k, len(v))
                             for k, v in self._opp_last.items() if v) or '无快照'))
        return nm, nsd

    # ---- 人机托管：代客户端选卡组 + 点准备 ----
    def _deck_payload_now(self):
        """当前这一盘要交的卡组字节。

        BO3 盘间换备牌有两条互斥路径：
          · --side-advisor（launcher 本地代理页）：依据统一是「AI辅助」，
            没开就一张不换；开了就把上一局对手信息 + 我方卡组发给大模型，
            严格按建议 1:1 换，主/副卡组张数不变。
          · --side-swap N（旧启发式，模拟对手 / 老脚本）：按卡号换前 N 张。

        返回 None = 完全不知道卡组（既没给 --my-deck，客户端也没交过）——
        调用方必须据此"不要代交"，绝不能拿空卡组去糊服务器。
        """
        if self._deck_cur is None:
            if not self.my_deck:
                return None
            if not hasattr(self.policy, 'bind_deck'):
                return load_ydk_payload(self.my_deck)
            from bot_profiles import read_ydk
            self._deck_cur = read_ydk(self.my_deck)
        from bot_client import deck_payload, side_swap
        m, e, sd = self._deck_cur
        if self._side_base is None:
            self._side_base = tuple(tuple(part) for part in (m, e, sd))
        if self.changes_side > 0:
            plan = side_plan_from_env()
            if os.environ.get('YGO_ADAPTIVE_SIDE') == '1':
                if self._side_planned_round != self.changes_side:
                    self._side_planned_round = self.changes_side
                    m, sd = self._apply_ai_side(self._side_base[0], e, self._side_base[2])
                    self._deck_cur = (m, e, sd)
            elif plan:
                if self._side_planned_round != self.changes_side:
                    self._side_planned_round = self.changes_side
                    try:
                        m, e, sd = swap_plan(self._side_base, plan)
                        self._deck_cur = (m, e, sd)
                        self.log('BO3 换备计划已应用：%s' % plan['name'])
                    except ValueError as exc:
                        self.log('BO3 计划无法应用，提交当前卡组：%s' % exc)
            elif self.side_advisor_mode:
                m, sd = self._apply_ai_side(m, e, sd)
                self._deck_cur = (m, e, sd)
            elif self.side_swap_n > 0:
                new_m, new_sd = side_swap(m, sd, self.side_swap_n)
                if not (40 <= len(new_m) <= 60):
                    self.log('换备牌后主卡组 %d 张（非法）→ 退回原样重交'
                             % len(new_m))
                else:
                    m, sd = new_m, new_sd
                    self._deck_cur = (m, e, sd)
                    self.log('换备牌：换上 %d 张（主 %d / 额外 %d / 副 %d）'
                             % (self.side_swap_n, len(m), len(e), len(sd)))
        self._bind_bot_deck(m, e)
        return deck_payload(m, e, sd)

    def _bind_bot_deck(self, main, extra):
        if hasattr(self.policy, 'bind_deck'):
            warning = self.policy.bind_deck(main, extra)
            if warning:
                self.log(warning)

    def _remember_client_deck(self, body):
        """记住客户端自己交的卡组（本地代理模式没有 --my-deck，只能学）。

        BO3 换备牌时必须由代理回一条 UPDATE_DECK，可代理原本不知道用户用的什么卡组；
        而客户端进房点准备前一定发过 UPDATE_DECK —— 从那一条学就够了。
        这解决了「换 side 界面被吞掉却没人交牌 → 双方卡到超时」的死锁。
        """
        if self.my_deck:
            return                       # 给了 --my-deck 就一律以它为准
        parts = split_client_deck(body)
        if parts is None:
            return
        m, e, sd = parts
        if not m:
            return
        self._deck_cur = (list(m), list(e), list(sd))
        self._bind_bot_deck(m, e)
        self.log('记住客户端选的卡组：主 %d / 额外 %d / 副 %d（BO3 换备牌用）'
                 % (len(m), len(e), len(sd)))

    def _try_start(self):
        """房主 + 双方 ready -> 代发 HS_START。

        要允许多次重发：服务器对"过早"的 HS_START 是**静默丢弃**的（不报错、
        不开局），而我们这边判断"双方 ready"的时刻可能比服务器登记得早
        （实测：重连后的新房间就是发了一次没反应，然后永远不再发 → 卡死）。
        所以由看门狗每 2 秒补发一次，最多 8 次；一旦 MSG_START 到了就停。
        """
        if self.duel_running:
            return
        if not (self.room_host and self.room_ready.get(0) and self.room_ready.get(1)):
            return
        now = time.time()
        if self.start_requests and now - self._last_start_at < 2.0:
            return
        if self.start_requests >= 8:
            return
        try:
            self.to_server(bytes([CTOS_HS_START]))
            self.start_requests += 1
            self._last_start_at = now
            self.hs_started = True
            self.log('代理代房主开局（HS_START 第 %d 次，双方都已准备）'
                     % self.start_requests)
        except OSError:
            self.stop.set()

    def _auto_ready(self, force=False):
        if self.my_deck and (force or not self.deck_sent):
            data = self._deck_payload_now()
            if not data:
                self.log('没有可用卡组，跳过代交（客户端自己选）')
            else:
                self.to_server(bytes([CTOS_UPDATE_DECK]) + data)
                self.deck_sent = True
                self.log('自动选卡组 %s（payload %d 字节）'
                         % (os.path.basename(self.my_deck), len(data)))
        if force or not self.ready_sent:
            self.to_server(bytes([CTOS_HS_READY]))
            self.ready_sent = True
            with self.lock:
                # 之后客户端若也点了准备，这条要吞掉，否则服务器收到重复 ready
                self.suppress[CTOS_HS_READY] = \
                    self.suppress.get(CTOS_HS_READY, 0) + 1
            if self.room_seat is not None:
                self.room_ready[self.room_seat] = True
            self.log('已替客户端点【准备】')
            self._try_start()

    def _on_server_packet(self, payload):
        self.last_rx_at = time.time()
        self._stall_logged = False
        self._stall_retried = False
        # 留档：卡死时把最近 120 个包原样打出来，省得再靠猜
        if payload:
            self.ring.append((self.last_rx_at, 'S',
                              payload[:160].hex() + ('..%dB' % len(payload)
                                                     if len(payload) > 160 else '')))
        if self.passive:
            self.to_client(payload)
            return
        if not payload:
            self.to_client(payload)
            return
        t = payload[0]
        forward = True
        if t == STOC_JOIN_GAME:
            label = room_label(payload)
            if label:
                self.log(label)

        # 服务器给我们这个座位开始计时。
        #   · 默认（auto_time_confirm）：代理【立刻】代回 CTOS_TIME_CONFIRM，
        #     包序与真客户端一致（0x15 在应答之前），且完全不依赖客户端的动画进度。
        #     代价：客户端稍后会补发一条自己的 0x15，要吞掉（复用 suppress 计数器）。
        #   · 旧行为（--no-auto-confirm）：只记一笔，让应答排队等客户端确认。
        # ⚠️ 必须只算【发给我方座位】的那条：服务器连对手的计时也发过来，
        #    客户端只确认自己那条；把对手的也算进去会让屏障永远等不到确认。
        if t == STOC_TIME_LIMIT and len(payload) >= 2:
            seat = self.ds.my_seat
            if seat is not None and payload[1] == seat:
                if self.auto_time_confirm:
                    try:
                        self.to_server(bytes([CTOS_TIME_CONFIRM]))
                    except OSError:
                        self.stop.set()
                        return
                    with self.lock:
                        # 每条 0x18 只吞一条客户端确认；上限防御，避免客户端
                        # 某次没确认导致计数越积越多、以后误吞真应答。
                        n = self.suppress.get(CTOS_TIME_CONFIRM, 0)
                        if n < 4:
                            self.suppress[CTOS_TIME_CONFIRM] = n + 1
                        self.time_limit_pending = 0
                        self.tc_sent += 1
                else:
                    with self.lock:
                        self.time_limit_pending += 1

        # ---- 人机托管：进房后替客户端【选卡组 + 点准备】----
        # 真客户端进房间后必须有人点【准备】，服务器才会发 TYPE_CHANGE 开始决斗。
        # 托管状态下客户端是纯观战，没人去点 → 表现为"进了房间但永远 0 手"。
        if self.auto_ready and t == STOC_JOIN_GAME:
            try:
                self._auto_ready()
            except OSError:
                self.stop.set()
                return
            except Exception as ex:
                self.log('自动准备失败（忽略）: %s' % ex)
        if self.trace:
            extra = ''
            if t == STOC_GAME_MSG and len(payload) >= 2:
                extra = ' GameMsg=%d(%s)' % (payload[1], GM.get(payload[1], '?'))
            if t == STOC_GAME_MSG:
                self.log('S->C type=0x%02x%s len=%d' % (t, extra, len(payload)))
            else:
                self.log('S->C type=0x%02x%s len=%d hex=%s'
                         % (t, extra, len(payload), payload[:64].hex()))

        # MATCH 模式：上一盘结束 → 服务器要求换备牌，交完卡组就自动开下一盘。
        # 🔴 2026-10-21 修死锁：以前这里无条件 `forward = False`，但"代交卡组"那段
        # 还带着 `if self.auto_ready and self.my_deck` 的门 —— 本地代理模式这两个都是
        # 空的，于是**既没代交、又把换备牌界面吞掉了**：客户端根本不知道要换牌，
        # 双方谁都不提交，硬等到服务器超时判负。现象就是
        # 「卡在换 side，对手已经换完了，我这边一动不动直到时间结束」。
        # 现在的铁律：**只有真代交了才许吞**，否则原样放行让人自己换。
        if t == STOC_CHANGE_SIDE:
            self.changes_side += 1
            self._side_pending_at = time.time()
            self._side_warned = False
            self._side_submitted = False
            self._side_retried = False
            data = None
            try:
                data = self._deck_payload_now()
            except Exception as ex:
                self.log('换备牌组装卡组失败: %s' % ex)
            if data:
                try:
                    self.to_server(bytes([CTOS_UPDATE_DECK]) + data)
                except OSError:
                    self.stop.set()
                    return
                self.log('服务器要求换备牌（第 %d 次）—— 已代客户端交牌'
                         '（主 %d / 额外 %d / 副 %d）'
                         % ((self.changes_side,) + (tuple(len(x) for x in
                                                          self._deck_cur)
                                                    if self._deck_cur else (-1,) * 3)))
                self._side_submitted = True
                # 换牌界面才吞：真客户端收到它会弹模态界面等人操作，托管时没人点
                forward = False
            else:
                self.log('服务器要求换备牌（第 %d 次）—— 没有卡组信息，'
                         '换备牌界面放行给你自己换（不加 --match 则不会走到这里）'
                         % self.changes_side)
        if t == STOC_WAITING_SIDE:
            self.log('对手还没交牌，等待中…')
        if t == STOC_DUEL_START:
            self.started_once = True
            self._side_pending_at = 0.0
            self.log('新一盘开始（本场第 %d 盘）' % (self.changes_side + 1))

        if t == STOC_DUEL_END:
            # 🔴 服务端是"一局一份进程"的：本局结束 → 对手(WindBot)主动退出 →
            # 房间解散 → 服务器关掉我们这条连接，随后自己退出。
            # 也就是说——**打完一局必然断线，这是正常收尾，不是故障**。
            # host_ai 会自动重启服务端和对手，重新点一次【连接】就能开下一局。
            self.duel_over = True
            self._snapshot_opponent()   # 终局再存一次，最完整
            if self._side_planned_round is not None and self._side_base:
                self._deck_cur = self._side_base
                self._side_planned_round = None
                self.changes_side = 0
            self.deck_sent = False
            self.ready_sent = False
            self.hs_started = False
            self.duel_running = False
            self.start_requests = 0
            self._last_start_at = 0.0
            if self.match_mode:
                self.log('本盘结束（MATCH 模式：下一盘由服务器自动续，不需要你点任何东西）')
            else:
                self.log('服务器宣告本局结束（STOC_DUEL_END），接下来断开属正常')
            self._collect_replay()

        if t == STOC_TYPE_CHANGE and len(payload) >= 2:
            self.room_seat = payload[1] & 0xF
            self.room_host = ((payload[1] >> 4) & 0xF) != 0
            self.start_requests = 0
            self._last_start_at = 0.0
            self.log('房间座位=%d（%s）' % (self.room_seat,
                                        '房主，负责开局' if self.room_host else '客'))
        if t == 0x21 and len(payload) >= 2:      # HS_PLAYER_CHANGE
            ch = payload[1]
            pos, state = (ch >> 4) & 0xF, ch & 0xF
            if pos <= 1:
                self.room_ready[pos] = (state == 0x9)
            self._try_start()

        if t == STOC_TYPE_CHANGE and self.auto_ready and self.my_deck:
            # TYPE_CHANGE = "你现在是座位 N"，每一盘都会重发一次。
            # 第一盘由 STOC_JOIN_GAME 那条路负责；这里只兜"后面几盘"。
            if self.duel_over or self.started_once:
                try:
                    self._auto_ready(force=True)
                except OSError:
                    self.stop.set()
                    return

        if t == STOC_GAME_MSG and len(payload) >= 2:
            msg_id = payload[1]
            body = payload[2:]
            with self.lock:
                try:
                    self.ds.apply(msg_id, body)
                except Exception as ex:
                    # 棋盘状态重建失败只影响"判断力"，绝不能连累连接
                    self.log('状态重建失败 %s（忽略）: %s' % (GM.get(msg_id, '?'), ex))
            if msg_id == 4:                       # MSG_START：决斗开始
                # 第 1 字节 = 我在引擎里的玩家号（0=先手）。它和房间座位不是一回事，
                # 混用会让 SelectPlace/胜负判断整体反过来（headless 实测踩过）。
                if body:
                    self.ds.my_seat = body[0] & 0xF
                # 🔴 reset_duel() 会清空 zones ⇒ 上一盘对手信息必须在清空前抓下来，
                #    否则盘间问大模型时只剩空快照。
                self._snapshot_opponent()
                self.ds.reset_duel()
                if hasattr(self.policy, 'reset'):
                    self.policy.reset()
                self.started_once = True
                self.duel_running = True
                self._review_complete = False
                self.start_requests = 0
                try:
                    from combo_skills import audit as _A
                    _A.new_game()
                    from combo_skills import combos as _C
                    _C.reset_all()
                except Exception:
                    pass
                self.log('决斗开始（引擎座位 %s）' % self.ds.my_seat)
            elif msg_id == 1:                     # MSG_RETRY：上一手应答被判非法
                # 🔴 这是"发动永续魔法后整个对局卡死"的真凶。
                # 服务器发 RETRY 后**不再发任何新包**，它在等客户端重发上一次的
                # 应答。代理以前把 RETRY 当纯通知透传、从不重发 ->
                # 服务器永久等待 -> 你我两边界面一起定格（实测 81 秒零包）。
                # WindBot 更直接：OnRetry 里 Connection.Close() 直接投降。
                # 正确做法：重发上一次的答案；第二次还不认，就改成"最保守的
                # 合法答案"（SelectChain 选第一个连锁）。
                self.retries += 1
                if self.last_resp is not None:
                    resp = self.last_resp
                    if self.retries >= 2 and self.last_hint_name == 'SelectChain':
                        resp = P.enc_int32(0)
                    try:
                        self.to_server(bytes([self.last_resp_type]) + bytes(resp))
                    except OSError:
                        self.stop.set()
                        return
                    self.log('服务器要求重发（MSG_RETRY #%d）-> 重发 %s 的应答 %s'
                             % (self.retries, self.last_hint_name,
                                bytes(resp).hex()))
                else:
                    self.log('!! 收到 MSG_RETRY 但没有可重发的应答（无历史决策）')
                forward = False
            elif msg_id == 5:                     # MSG_WIN：终局
                # body = [int8 winner][int8 reason]
                winner = body[0] if body else None
                seat = self.ds.my_seat
                if winner == 2:
                    who = '（本局平局）'
                elif winner is None or seat is None:
                    who = ''
                else:
                    who = '（本局%s）' % ('胜利' if winner == seat else '失败')
                self.duel_over = True
                if not self._review_complete:
                    from combo_skills import audit as _A
                    _A.timeline('duel_result', result=who.strip('（）') or '结果未知')
                    self._review_complete = True
                self.log('决斗结束%s —— 本局共代打 %d 手' % (who, self.count))
            elif msg_id in AUTO_IDS:
                name = AUTO_IDS[msg_id]
                if self._manual_now():
                    # 手动接管：原样转发，客户端弹自己的面板，用户自己右键点。
                    # 这就是"没装代理"的行为 —— AI 走不通时的逃生通道。
                    self.log('手动接管：放行 %s 给客户端处理' % name)
                elif self._autoplay(name, body, payload):
                    forward = False
            else:
                # 纯通知：服务器不期待任何应答，客户端也不会发 CTOS。
                # 🔴 绝不能在这里设 pending_type！GameMessage 里绝大多数都是纯通知
                # （NEW_TURN/MOVE/SET/LP_UPDATE/HINT/RETRY/WAITING/SUMMONED...），
                # 真正"必须客户端应答"的只有 AUTO_IDS 里那 21 种（= WindBot 源码
                # GameBehavior.cs ExternalDecisionMessages 全集，已全部有解析器）。
                # 一旦给纯通知设了 pending，看门狗会在 unparsed_timeout 后注入一个
                # **没有对应问题的** CTOS_RESPONSE，服务器判非法应答 → RETRY/踢人，
                # 表现为"明明不用做决策和操作，代理却卡住不继续"。
                # （双 WindBot 自测没暴露：Bot 对每个提示都秒回，pending 总被顺手
                #  清掉；真人客户端对纯通知是沉默的，pending 只能等看门狗乱注入。）
                if self.trace:
                    self.log('纯通知透传 GameMsg=%d(%s)，不设等待'
                             % (msg_id, GM.get(msg_id, '?')))
        elif t in (STOC_SELECT_HAND, STOC_SELECT_TP):
            # 自动猜拳 / 选先后。
            # ⚠️ 源码实证（YGOClient.cs:32-40）：客户端走
            #    Connection.Send(CtosMessage.HandResult, (byte)result)，
            #    (byte) 隐式转 int → 命中 Send(CtosMessage, int) →
            #    实际发出 5 字节 [0x03][int32 result]。
            #    只发 2 字节的话服务器读 int32 会越界 → 连接被判异常 → 直接终局（秒输）。
            # ⚠️ 猜拳值必须 1/2/3（Executor.cs:38-40 Program.Rand.Next(1,4)），0 是非法值。
            if self.auto_hand and not self._manual_now():
                if t == STOC_SELECT_HAND:
                    ctos, val = CTOS_HAND_RESULT, random.randint(1, 3)
                else:
                    ctos, val = CTOS_TP_RESULT, random.randint(0, 1)
                self.to_server(bytes([ctos]) + P.enc_int32(val))
                with self.lock:
                    self.suppress[ctos] = self.suppress.get(ctos, 0) + 1
                # 记下来，供 MSG_RETRY 原样重发（猜拳的应答类型是 0x03/0x04，
                # 不是 0x01，混用会把字节流写坏）
                self.last_resp = P.enc_int32(val)
                self.last_resp_type = ctos
                self.last_hint_name = '猜拳' if t == STOC_SELECT_HAND else '选先后'
                self.retries = 0
                # 🔴 代答之后必须【连同提示一起吞掉】，不能照旧转发。
                # 只代答不吞 = 客户端自己也走一遍猜拳/选先后：
                #   服务器 10:14:27 就按代理的答案开局了，客户端却还在选先后界面，
                #   用户十几秒后才点，它自己那条应答又被 suppress 吞掉 ->
                #   客户端永远等一个"早已过去"的服务器回应，界面定格在「等待对方行动」，
                #   而且此时没有任何面板可点（连手动跳过都做不到）。
                # 本地双开必现（对手是人操作，节奏慢，错位窗口很长）。
                # 吞掉之后客户端只会收到服务器广播的 STOC_HAND_RESULT(0x06) /
                # STOC_TYPE_CHANGE + MSG_START，状态机直接进决斗，不会双轨。
                forward = False
                self.log('自动应答 %s = %d（提示不转发客户端）'
                         % ('猜拳' if t == STOC_SELECT_HAND else '选先后', val))
            else:
                # 不代答：等客户端自己答，超时则由看门狗兜底
                with self.lock:
                    self.pending_type = CTOS_HAND_RESULT if t == STOC_SELECT_HAND else CTOS_TP_RESULT
                    self.pending_until = time.time() + self.unparsed_timeout

        # 默认转发给客户端，让界面正常刷新；
        # 但决策提示（AUTO_IDS）一律不转发 —— 见上面注释。
        # 下面这行是防御性断言：真出现就是 bug，日志里直接点名，不用再靠"手感卡住"猜。
        if forward and t == STOC_GAME_MSG and len(payload) >= 2 \
                and payload[1] in AUTO_IDS and not self.manual:
            self.leaked += 1
            self.log('!! 决策提示 %s 被转发给客户端（不应发生，客户端会弹窗卡住）'
                     % AUTO_IDS[payload[1]])
        if forward:
            self.to_client(payload)

    # ---- 客户端 -> 服务器 ----
    def pump_c2s(self):
        try:
            while not self.stop.is_set():
                payload = read_packet(self.cli)
                if payload is None:
                    self.log('客户端关闭了连接（c2s EOF）'
                             + ('，本局已结束，属正常收尾' if self.duel_over
                                else '，本局尚未开始或已中断'))
                    break
                if self.passive:
                    self.to_server(payload)
                    continue
                if payload:
                    self.ring.append((time.time(), 'C', payload[:160].hex()))
                    # 记下客户端的原始握手包，续场时原样重放（含房间名/密码）
                    if payload[0] in (CTOS_EXTERNAL_ADDRESS, CTOS_PLAYER_INFO,
                                      CTOS_JOIN_GAME):
                        self.hs[payload[0]] = payload
                    # 客户端自己交的卡组 → 记下来。本地代理模式没有 --my-deck，
                    # 只有从这里学到卡组，BO3 换备牌时才有人交牌（见 _remember_client_deck）。
                    if payload[0] == CTOS_UPDATE_DECK and not self.reconnecting:
                        if self.my_deck:
                            # 🔴 托管模式：卡组一律以 --my-deck 为准。
                            # 客户端进房时会把**它自己上次选的卡组**发上来（用户手点
                            # 准备也一样），READY 被我们吞了，但这条若转发就会把托管
                            # 卡组顶掉 —— 现象就是「启动器里选的卡组没生效，实际打了
                            # 另一个卡组」。所以吞掉；若我们已代交过，再补发一次，
                            # 保证服务器最终记住的是托管卡组。
                            try:
                                parts = split_client_deck(payload[1:])
                            except Exception:
                                parts = None
                            info = ('（主 %d / 额外 %d / 副 %d）'
                                    % tuple(len(x) for x in parts)) if parts else ''
                            self.log('客户端也想交卡组%s → 不采用，托管卡组固定为 %s'
                                     % (info, os.path.basename(self.my_deck)))
                            if self.deck_sent:
                                try:
                                    data = self._deck_payload_now()
                                except Exception as ex:
                                    data = None
                                    self.log('重发托管卡组失败: %s' % ex)
                                if data:
                                    try:
                                        self.to_server(bytes([CTOS_UPDATE_DECK]) + data)
                                        self.log('已重发托管卡组 %s，覆盖掉客户端的'
                                                 % os.path.basename(self.my_deck))
                                    except OSError:
                                        self.stop.set()
                                        break
                            continue
                        try:
                            self._remember_client_deck(payload[1:])
                        except Exception as ex:
                            self.log('解析客户端卡组失败（忽略）: %s' % ex)
                    if self.reconnecting:
                        self.log('续场中：丢弃客户端包 0x%02x' % payload[0])
                        continue
                    with self.lock:
                        n = self.suppress.get(payload[0], 0)
                        if n > 0:
                            self.suppress[payload[0]] = n - 1
                            self.log('吞掉客户端应答 0x%02x（已由 AI 代打，该类还剩 %d 次要吞）'
                                     % (payload[0], n - 1))
                            continue
                        # 客户端自己答了我们正在等的（--no-auto-hand 的猜拳/选先后，
                        # 或决策异常转交后用户的手动应答）：必须清掉 pending，
                        # 否则看门狗超时后会重复注入一次。
                        if self.pending_type is not None and payload[0] == self.pending_type:
                            self.pending_type = None
                if self.trace:
                    if payload and payload[0] == CTOS_RESPONSE:
                        # 客户端自己的应答：手动接管时要靠它对比"真客户端回的是什么"
                        self.log('C->S type=0x%02x len=%d hex=%s'
                                 % (payload[0], len(payload), payload[:32].hex()))
                    else:
                        # 握手/控制包全量打 hex：真客户端连不上时靠这个对比格式
                        self.log('C->S type=0x%02x len=%d hex=%s'
                                 % (payload[0] if payload else 0xFF,
                                    len(payload), payload[:64].hex()))
                self.to_server(payload)
                # 客户端确认了 TimeLimit -> 屏障解除，把排队的应答补发出去
                if payload and payload[0] == CTOS_TIME_CONFIRM:
                    with self.lock:
                        self.seen_time_confirm = True
                        if self.time_limit_pending > 0:
                            self.time_limit_pending -= 1
                    self._flush_deferred()
                # ---- 人机托管：进房 ----
                # 真客户端的联机模式自己会发 JOIN_GAME（房间列表里点加入 / 自动加入），
                # 只有"客户端停在空列表、永不自己发"的那种情况才需要代发。
                # 所以这里只记时间，由看门狗在 join_delay 秒后判断是否补发；
                # 抢发会让服务器收到两条 JOIN_GAME → 判定非法 → 直接断线。
                if self.auto_join and payload and not self.joined:
                    t0 = payload[0]
                    if t0 == CTOS_PLAYER_INFO:
                        self.player_info_at = time.time()
                        self.log('收到 PlayerInfo，先让客户端自己进房（%.1fs 内不发则代发）'
                                 % self.join_delay)
                    elif t0 == CTOS_JOIN_GAME:
                        self.joined = True
                        self.log('客户端自己进了房（0x12），不再代发 JOIN_GAME')
        except Exception as ex:
            self.log('c2s 异常: %s' % ex)
        finally:
            self.stop.set()

    # ---- 看门狗：客户端被转交提示后始终不答时兜底注入 ----
    # 两种合法等待场景：① --no-auto-hand 的猜拳/选先后交给客户端点，它一直不点；
    # ② 决策异常时把提示转交客户端让用户手动答，用户也不答。
    # 决策类提示正常都由代理自己代答（不转发、不等待），纯通知不需要应答，
    # 所以绝不会出现"给纯通知配的 pending 被看门狗乱注入"。
    def _dump_ring(self):
        """卡死瞬间把最近的双向包原样倒出来。

        没有这个，"卡住"就只剩一句现象：看不到最后一次服务器消息是什么、
        我们回了什么、客户端有没有插话。有了它才能判断到底是应答被拒、
        还是服务器在等另一方。
        """
        with self.lock:
            items = list(self.ring)
        self.log('---- 卡住现场：最近 %d 个包 ----' % len(items))
        for ts, d, hx in items:
            tag = ''
            try:
                b = bytes.fromhex(hx.split('..')[0])
                if d == 'S' and b and b[0] == STOC_GAME_MSG and len(b) >= 2:
                    tag = ' GameMsg=%d(%s)' % (b[1], GM.get(b[1], '?'))
                elif d == 'S' and b:
                    tag = ' STOC=0x%02x' % b[0]
                elif b:
                    tag = ' CTOS=0x%02x' % b[0]
            except (ValueError, IndexError):
                pass
            self.log('  %s %s%s %s'
                     % (time.strftime('%H:%M:%S', time.localtime(ts)),
                        d, tag, hx))
        self.log('---- 现场结束 ----')

    def watchdog(self):
        while not self.stop.wait(0.5):
            # 屏障兜底：客户端一直不回 TimeConfirm 时也要把应答放出去
            self._flush_deferred()
            # ---- 卡住检测 ----
            # 服务器和客户端同时沉默，是本项目最难查的一类故障：
            # 界面上只看到"卡住不动"，日志里什么都没有。这里主动点名，
            # 并把最后 120 个包原样倒出来 —— 有这份东西才能定位是哪个应答被拒。
            idle = time.time() - self.last_rx_at
            if idle > 15 and not self._stall_logged:
                self._stall_logged = True
                self.log('!! 已 %.0f 秒没收到服务器任何包（最后一次动作：%s）—— '
                         '若客户端也不动，就是卡在等某个应答；'
                         '看前面有没有 MSG_RETRY / 决策异常'
                         % (idle, self.last_hint_name or '尚未有决策'))
                self._dump_ring()
                # 最后一招：把上一次的应答再发一遍。
                # 服务端此时已经彻底静默，重复一条应答最多是"多余"，不会更糟；
                # 但如果它其实是没收到/没匹配上，这一下就能把对局救回来。
                if not self._stall_retried and self.last_resp is not None:
                    self._stall_retried = True
                    try:
                        self.to_server(bytes([self.last_resp_type])
                                       + bytes(self.last_resp))
                        self.log('!! 重发最后一次应答（%s %s）试探能否解锁'
                                 % (self.last_hint_name, self.last_resp.hex()))
                    except OSError:
                        break
            elif idle < 5:
                self._stall_logged = False

            # ---- 换备牌卡住检测 ----
            # 2026-10-21 用户报障：换 side 时对手已交牌、我们这边一动不动直到超时。
            # 根因是"吞了界面却没代交"。这种坑在日志里原本只有一行"要求换备牌"，
            # 完全看不出后面没人交。现在超时就直接点名。
            if self._side_pending_at:
                waited = time.time() - self._side_pending_at
                if waited > 20 and not self._side_warned:
                    self._side_warned = True
                    if self._side_submitted:
                        self.log('!! 换备牌已代交卡组、等了 %.0f 秒还没开下一盘 —— '
                                 '多半是对手还没交（正常），也可能服务器判我们的卡组非法；'
                                 '再不动就点【切到手动接管】自己换一次。' % waited)
                    else:
                        self.log('!! 换备牌等了 %.0f 秒仍没人交牌 —— 换备牌界面已经放行，'
                                 '请到客户端里手动换牌并确认。' % waited)
                # 一次性兜底：代交过却一直没动静，重发一次（同一份卡组，最多重复提交，
                # 服务器只会再登记一次；但能救"包丢了/被静默丢弃"这种不可见故障）。
                if (self._side_submitted and not self._side_retried
                        and waited > 25):
                    self._side_retried = True
                    try:
                        data = self._deck_payload_now()
                        if data:
                            self.to_server(bytes([CTOS_UPDATE_DECK]) + data)
                            self.log('!! 换备牌 %.0f 秒没动静，重发一次卡组' % waited)
                    except OSError:
                        break
                    except Exception as ex:
                        self.log('重发卡组失败（忽略）: %s' % ex)
            else:
                self._side_warned = False
                self._side_retried = False

            # ---- 兜底开局：房主迟迟没开成，就反复补 HS_START ----
            if (self.room_host and not self.duel_running
                    and self.room_ready.get(0) and self.room_ready.get(1)):
                self._try_start()

            # ---- 兜底代发 JOIN_GAME ----
            # 只有客户端发了 PlayerInfo 却一直不自己进房时才补（有人机托管才有）。
            if (self.auto_join and not self.joined and self.player_info_at
                    and time.time() - self.player_info_at > self.join_delay):
                self.joined = True
                try:
                    jg = (bytes([CTOS_JOIN_GAME])
                          + struct.pack('<h', CLIENT_VERSION)
                          + bytes([0xCC, 0xCC, 0, 0, 0, 0])
                          + _utf16('', 20))
                    self.to_server(jg)
                    self.log('客户端 %.1fs 没自己进房，代发 JOIN_GAME（版本 0x%X）'
                             % (self.join_delay, CLIENT_VERSION))
                except OSError:
                    break

            inject = False
            with self.lock:
                if self.pending_type is not None and time.time() > self.pending_until:
                    ctos = self.pending_type
                    self.pending_type = None
                    self.suppress[ctos] = self.suppress.get(ctos, 0) + 1
                    inject = True
            if inject:
                try:
                    # 猜拳/选先后与决策类应答同样是 [type][int32]（源码实证）
                    if ctos == CTOS_HAND_RESULT:
                        val = random.randint(1, 3)
                        self.to_server(bytes([ctos]) + P.enc_int32(val))
                        self.log('看门狗注入默认应答 0x%02x = %d' % (ctos, val))
                    elif ctos == CTOS_TP_RESULT:
                        val = random.randint(0, 1)
                        self.to_server(bytes([ctos]) + P.enc_int32(val))
                        self.log('看门狗注入默认应答 0x%02x = %d' % (ctos, val))
                    else:
                        # 决策类兜底：按消息类型生成【格式合法】的默认应答，
                        # 绝不能无脑发 int32（SelectPlace 只要 3 字节，
                        # SelectCard 只要 [count][indices]，发长了会污染字节流）
                        resp = P.safe_default(self.pending_msg or '')
                        self.to_server(bytes([ctos]) + resp)
                        self.log('看门狗注入默认应答 %s = %s'
                                 % (self.pending_msg, resp.hex()))
                except OSError:
                    break

    def run(self):
        threads = [threading.Thread(target=self.pump_s2c, daemon=True),
                   threading.Thread(target=self.pump_c2s, daemon=True),
                   threading.Thread(target=self.watchdog, daemon=True)]
        for t in threads:
            t.start()
        try:
            while not self.stop.is_set():
                time.sleep(0.5)
        except KeyboardInterrupt:
            pass
        finally:
            self.stop.set()
            for s in (self.cli, self.srv):
                try:
                    s.close()
                except OSError:
                    pass


def handle_client(cli, addr, real_host, real_port, policy, verbose, trace=False,
                  auto_hand=True, passive=False, unparsed_timeout=20.0,
                  auto_join=False, auto_ready=False, my_deck=None, join_delay=1.5,
                  pace=0.0, pace_file=None, manual_file=None, match_mode=False,
                  side_swap_n=0, auto_reconnect=False, room_name='',
                  room_password=None, auto_time_confirm=True,
                  replay_dir=None, replay_out=None, side_advisor=False):
    plog('[proxy] 客户端接入 %s:%s -> 转发到 %s:%s' % (addr[0], addr[1], real_host, real_port),
          flush=True)
    try:
        srv = socket.create_connection((real_host, real_port), timeout=15)
    except OSError as ex:
        plog('[proxy] 连不上真实服务器 %s:%s（%s）—— 客户端这次连接被断开。'
             % (real_host, real_port, ex), flush=True)
        plog('[proxy]   检查：真实服务器开了吗？IP/端口填对了吗？'
             '启动器「真实服务器」那栏填的是**公网服务器**，不是 127.0.0.1。',
             flush=True)
        try:
            cli.close()
        except OSError:
            pass
        return
    srv.settimeout(None)
    cli.settimeout(None)
    # ⚠️ unparsed_timeout 必须显式传下去：漏传会用默认 20s，
    # 排查时把 --unparsed-timeout 调小会完全没效果（自己踩过）。
    proxy = Proxy(cli, srv, policy, verbose, unparsed_timeout=unparsed_timeout,
                  trace=trace, auto_hand=auto_hand, passive=passive,
                  auto_join=auto_join, auto_ready=auto_ready, my_deck=my_deck,
                  join_delay=join_delay, pace=pace, pace_file=pace_file,
                  manual_file=manual_file, match_mode=match_mode,
                  side_swap_n=side_swap_n, auto_reconnect=auto_reconnect,
                  room_name=room_name, room_password=room_password,
                  auto_time_confirm=auto_time_confirm,
                  replay_dir=replay_dir, replay_out=replay_out,
                  side_advisor=side_advisor)
    proxy.real_host = real_host
    proxy.real_port = real_port
    proxy.run()
    plog('[proxy] 会话结束 %s:%s（本局代打 %d 手，误转发决策提示 %d 个，'
          '代发 TimeConfirm %d 条）'
          % (addr[0], addr[1], proxy.count, proxy.leaked, proxy.tc_sent), flush=True)
    # 战术层计数器（tactics.STAT）。离线能看、真局看不到，等于改了没法验证：
    # 「盖放守备」有计数 ⇒ choose_idle 的守卫真的走到了；
    # 「放弃通招」一直为 0 而手里有怪 ⇒ 表外怪兜底可能没生效。
    try:
        from combo_skills import tactics as _T
        _sb = dict(_T.STAT)
        plog('[proxy] 战术统计：盖放守备 %d / 拦下自残发动 %d / 放弃通招 %d / '
             '拦下自杀攻击 %d / 场面不可信 %d'
             % (_sb.get('set_monster', 0), _sb.get('blocked_activate', 0),
                _sb.get('skip_summon', 0), _sb.get('battle_blocked', 0),
                _sb.get('battle_unknown', 0)))
        _top = (_T.STAT.get('blocked_ids') or {})       # 原对象是 Counter，dict(STAT) 会把它降级
        if hasattr(_top, 'most_common'):
            _top = _top.most_common(5)
        else:
            _top = sorted(_top.items(), key=lambda kv: -kv[1])[:5]
        if _top:
            from combo_skills import board as _B
            plog('[proxy]   被拦最多的卡：%s'
                 % ' | '.join('%s ×%d' % (_B.name(c), n) for c, n in _top))
        _safe = _T.STAT.get('suicide_ids') or {}
        if hasattr(_safe, 'most_common'):
            _safe = _safe.most_common(5)
        else:
            _safe = sorted(_safe.items(), key=lambda kv: -kv[1])[:5]
        if _safe:
            from combo_skills import board as _B2
            plog('[proxy]   差点送死的攻击手：%s'
                 % ' | '.join('%s ×%d' % (_B2.name(c), n) for c, n in _safe))
        _T.reset_stat()          # 清零，下一局重新计数（否则多局累加看不清）
    except Exception as _e:                                  # noqa: BLE001
        plog('[proxy] 战术统计不可用：%s: %s' % (type(_e).__name__, _e))


def _someone_listening(port, host='127.0.0.1', timeout=0.5):
    """本机这个端口上是否**已经有人 LISTEN**（用 connect 探，最准）。

    不能只看 bind 结果：Windows 的 SO_REUSEADDR 允许两个 socket 绑同一端口，
    bind 成功并不代表"这个端口归我"。
    """
    s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    s.settimeout(timeout)
    try:
        return s.connect_ex((host, port)) == 0
    except OSError:
        return False
    finally:
        try:
            s.close()
        except OSError:
            pass


def _bind_listener(port):
    """绑定 127.0.0.1:port 并返回监听 socket。

    Windows 优先 SO_EXCLUSIVEADDRUSE（独占，别人再绑会失败）；
    只有在确认**没人在听**（纯 TIME_WAIT 残影）时才退回 SO_REUSEADDR 重试，
    避免"抢占式重复绑定"把客户端连接偷走。
    """
    def _mk(exclusive):
        s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        if sys.platform == 'win32':
            if exclusive:
                s.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        else:
            s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        return s

    s = _mk(True)
    try:
        s.bind(('127.0.0.1', port))
        return s
    except OSError:
        s.close()
        if _someone_listening(port):
            raise                      # 真有人占着：交给调用方报清楚
        s = _mk(False)                 # 只剩 TIME_WAIT 残影
        s.bind(('127.0.0.1', port))
        return s


def main():
    ap = argparse.ArgumentParser(description='游戏王本地代理：接管你自己的角色，AI 代打')
    ap.add_argument('--listen-port', type=int, default=23999, help='本地监听端口（客户端连这里）')
    ap.add_argument('--real-host', required=True, help='真实服务器 IP/域名')
    ap.add_argument('--real-port', type=int, required=True, help='真实服务器端口')
    ap.add_argument('--skill', default='generic', help='generic | six_samurai | meta_beat')
    ap.add_argument('--unparsed-timeout', type=float, default=20.0,
                    help='客户端多久不答就代注入（秒）')
    ap.add_argument('--verbose', action='store_true', help='打印每一手代打')
    ap.add_argument('--trace', action='store_true', help='追踪每一个转发包的类型（排查用')
    ap.add_argument('--no-auto-hand', dest='auto_hand', action='store_false',
                    help='不自动答猜拳/选先后，交给客户端自己点')
    ap.add_argument('--passive', action='store_true',
                    help='纯转发模式：完全不拦截/不代打（用于排查）')
    ap.add_argument('--auto-join', dest='auto_join', action='store_true',
                    help='人机托管：客户端进联机模式后替它发 JOIN_GAME（AI.Server 是单房间）')
    ap.add_argument('--auto-ready', dest='auto_ready', action='store_true',
                    help='人机托管：进房后代客户端选卡组并点【准备】（否则决斗永不开始）')
    ap.add_argument('--my-deck', default=None,
                    help='托管方卡组 .ydk（配 --auto-ready，进房后自动选中）')
    ap.add_argument('--pace', type=float, default=0.0,
                    help='每次代打决策前等待的秒数（人机对练建议 0.8~1.2，否则整局十几秒就打完）')
    ap.add_argument('--pace-file', default=None,
                    help='运行中切换节奏：每手读这个文件里的秒数（0=极速），改文件即时生效')
    ap.add_argument('--manual-file', default=None,
                    help='运行中切换【AI 托管/手动接管】：文件写 1 = 决策权交还客户端'
                         '（自己右键点），0 = AI 代打。卡住时的逃生通道')
    ap.add_argument('--join-delay', type=float, default=1.5,
                    help='等客户端自己进房的秒数，超时才代发 JOIN_GAME（默认 1.5）')
    ap.add_argument('--match', dest='match_mode', action='store_true',
                    help='MATCH/BO3：盘间自动换备牌 + 重新准备（一场能连打 2~3 盘不断线）')
    ap.add_argument('--side-advisor', dest='side_advisor', action='store_true',
                    help='盘间换备牌的依据统一为「AI辅助」：把上一局对手信息 + 我方卡组'
                         '发给大模型，按建议 1:1 换牌；AI辅助没开就一张都不换')
    ap.add_argument('--side-swap', type=int, default=0,
                    help='（旧启发式，仅 --side-advisor 未开时生效）'
                         '换备牌时从副卡组换进几张（0=原样重交）')
    ap.add_argument('--auto-reconnect', action='store_true',
                    help='（实验）一场打完后不关客户端连接，自己重连上游续下一场')
    ap.add_argument('--no-auto-confirm', dest='auto_time_confirm',
                    action='store_false',
                    help='不代发 CTOS_TIME_CONFIRM，改回"等客户端确认再放行应答"'
                         '（旧行为，每次决策多 0~1.5 秒等待，仅排查用）')
    ap.add_argument('--replay-dir', default=None,
                    help='客户端录像目录（默认自动探测 ygopro/replay）；'
                         '不配 --replay-out 时不生效')
    ap.add_argument('--replay-out', default=None,
                    help='对局结束后把新录像按「日期_AI对练_序号.yrp」存到这里')
    ap.add_argument('--room', default='', help='房间名（仅在代理代发进房时使用）')
    ap.add_argument('--password', default=None, help='房间密码（同上）')
    ap.add_argument('--no-audit', action='store_true', dest='no_audit',
                    help='关掉失误审计（默认开，写 logs/audit/*.jsonl）')
    ap.add_argument('--audit-dir', default='logs/audit', dest='audit_dir',
                    help='审计文件目录')
    ap.add_argument('--no-clear-backrow', action='store_true',
                    dest='no_clear_backrow',
                    help='关掉「先拆坑再展开」闸门（默认开）')
    a = ap.parse_args()

    if a.no_clear_backrow:
        from combo_skills import tactics as _T0
        _T0.CLEAR_BACKROW_ENABLED = False

    # ---- 失误审计：默认开 ----
    # "AI 会不会打牌"靠失误数衡量，不靠胜率（方差太大、自对弈信号为零）。
    if not a.no_audit:
        try:
            from combo_skills import audit as _A
            p = os.path.join(a.audit_dir, '%s_%s_proxy.jsonl'
                             % (time.strftime('%Y%m%d_%H%M%S'), a.skill))
            if _A.enable(p):
                plog('[proxy] 失误审计 → %s' % p, flush=True)
        except Exception as ex:
            plog('[proxy] 失误审计不可用: %s' % ex, flush=True)

    policy = make_policy(a.skill)
    # 卡库惰性载入会落在"决斗里的第一条决策"上（实测 SelectBattleCmd 多花 112ms）。
    # 挪到启动预热：决斗开始后背的每一手都是 0.0x 毫秒。
    try:
        from combo_skills import board as _board
        _t0 = time.perf_counter()
        ok_db = _board.db_ready()
        plog('[proxy] 卡库预热 %s（%.0f ms）'
             % ('完成，%d 张' % _board.db_size() if ok_db else '失败，决策将保守降级',
                (time.perf_counter() - _t0) * 1000), flush=True)
    except Exception as ex:
        plog('[proxy] 卡库预热异常（忽略）: %s' % ex, flush=True)
    # 🔴 2026-11-03 用户报「本地代理开了，客户端依旧无法连接到主机」。
    #    实测根因：**Windows 的 SO_REUSEADDR 语义 = 允许"抢占式重复绑定"**
    #    （Linux 那套只复用 TIME_WAIT 的语义在这里不成立）。上次没退干净的
    #    旧代理还 LISTENING 23999 时，新代理照样 bind 成功、日志也照打
    #    "监听成功"，但**客户端的连接全被旧进程接走** —— 旧进程内部早就
    #    失效了，于是一律"无法连接到主机"，而用户看着新日志一切正常。
    #    两条修正：
    #      ① Windows 用 SO_EXCLUSIVEADDRUSE（独占绑定），重复绑直接失败；
    #      ② bind 之前先探一次有没有人在听，有就当场点破，不再假装成功。
    try:
        srv = _bind_listener(a.listen_port)
    except OSError as ex:
        plog('[proxy] 监听 127.0.0.1:%d 失败：%s' % (a.listen_port, ex), flush=True)
        if _someone_listening(a.listen_port):
            plog('[proxy] !! 端口 %d 上已经有一个进程在监听了 —— 客户端会连到'
                 '那个进程，不是你刚启动的这次。' % a.listen_port, flush=True)
            plog('[proxy]    那个多半是上次没退干净的旧代理（启动器崩溃/被强关时会'
                 '留下）。它的内部状态早就废了，所以客户端一律"无法连接到主机"。',
                 flush=True)
            plog('[proxy]    处理：① 启动器点【停止】；② 任务管理器结束残留的 '
                 'python.exe / proxy_server.py；③ 或换一个本地端口。', flush=True)
        else:
            plog('[proxy] 端口 %d 处于 TIME_WAIT 残影且独占绑定被拒，等 1~2 分钟'
                 '或用另一个本地端口。' % a.listen_port, flush=True)
        raise
    srv.listen(8)
    plog('[proxy] 监听 127.0.0.1:%d  决策策略=%s'
          % (a.listen_port, a.skill), flush=True)
    plog('[proxy] 请把客户端服务器地址改成 127.0.0.1:%d（原为 %s:%d）'
          % (a.listen_port, a.real_host, a.real_port), flush=True)
    if not a.passive:
        plog('[proxy] 托管模式：21 种决策提示由 AI 代答，且【不再转发给客户端】'
              '—— 你的客户端是纯观战，不会弹任何"连锁/是否发动"面板。', flush=True)
        if a.auto_time_confirm:
            plog('[proxy] 计时确认由代理代发：每步决策零等待（不再等客户端播完动画）。',
                  flush=True)
    if a.auto_join:
        plog('[proxy] 人机托管：客户端进联机模式后将自动进房（无需手动加入房间）。',
              flush=True)
    if a.auto_ready:
        plog('[proxy] 人机托管：进房后自动选卡组%s并点【准备】，决斗会直接开始。'
              % ('(%s)' % os.path.basename(a.my_deck) if a.my_deck else ''), flush=True)
    try:
        while True:
            cli, addr = srv.accept()
            session_policy = make_policy(a.skill) if a.skill.startswith('bot_') else policy
            t = threading.Thread(target=handle_client,
                                 args=(cli, addr, a.real_host, a.real_port, session_policy, a.verbose,
                                       a.trace, a.auto_hand, a.passive, a.unparsed_timeout,
                                       a.auto_join, a.auto_ready, a.my_deck,
                                       a.join_delay, a.pace, a.pace_file,
                                       a.manual_file, a.match_mode, a.side_swap,
                                       a.auto_reconnect, a.room, a.password,
                                       a.auto_time_confirm,
                                       a.replay_dir, a.replay_out,
                                       a.side_advisor),
                                 daemon=True)
            t.start()
    except KeyboardInterrupt:
        plog('\n[proxy] 关闭')
    finally:
        srv.close()
        try:
            from combo_skills import audit as _A
            if _A.is_enabled():
                for line in _A.format_report('proxy / %s' % a.skill).splitlines():
                    plog('[proxy] ' + line, flush=True)
                _A.close()
        except Exception:
            pass


if __name__ == '__main__':
    main()
