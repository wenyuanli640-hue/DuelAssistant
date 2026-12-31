# -*- coding: utf-8 -*-
"""headless_duel.py —— 不开客户端，直接用两个 Python bot 跑对局。

用途：
  1) skill 全自动迭代：跑 N 局 → 胜率 / 手数 / 错误，全部落 JSON，可反复刷。
  2) 回归验证：改完 skill 先在这里跑 20 局，确认没把"必赢局面"打崩。
  3) 卡组 A/B：同一个 skill 换两套卡组对同一对手，比较胜率。

为什么这么快：真实客户端渲染一帧动画要几百毫秒，而这里两个 bot 直接按协议
一问一答（实测一整局 282 手 ≈ 1 秒），所以"刷 100 局看胜率"是分钟级的事。

对局节奏（AI.Server 实测）：
  --mode match  → 一场 MATCH 打完 2~3 盘才算"一场"（盘间会要求换备牌）
  --mode single → 一场只有 1 盘，打完房间就解散，必须重起服务端

用法：
    # 六武众 vs 废二，打 30 局
    python headless_duel.py --games 30

    # 换对手卡组/skill
    python headless_duel.py --deck duel_decks/D01.ydk --skill six_samurai \\
        --opp-deck duel_decks/D24.ydk --opp-skill meta_beat --games 50

    # 单盘制（每盘重起服务端）
    python headless_duel.py --mode single --games 10
"""
import argparse
import json
import os
import socket
import subprocess
import sys
import threading
import time

HERE = os.path.dirname(os.path.abspath(__file__))
if HERE not in sys.path:
    sys.path.insert(0, HERE)
import paths as P                      # 游戏目录/服务端/卡库统一由它解析

# AI.Server 位置参数（实测语义）：
#   1: lflist(-1=不过滤)  2: rule(5=MR5)  3: mode(0=单盘 1=MATCH)  4..: 杂项
#   起手 5 张、每回合抽 1 张、LP 8000
SERVER_ARGS = ['-1', '5', '0', 'F', 'F', 'F', '8000', '5', '1', '0', '0']


def find_server():
    p = P.server_exe()
    if not p:
        raise SystemExit('未找到本地服务端，请检查便携版 app/local_server 目录。')
    d = os.path.dirname(p)
    return d, p, (P.cdb_path() or os.path.join(d, 'cards.cdb'))


def free_port(start=28000, tries=80):
    """找一个能监听的端口（避免上一次残留进程占着）。"""
    for p in range(start, start + tries):
        s = socket.socket()
        try:
            s.bind(('127.0.0.1', p))
            s.close()
            return p
        except OSError:
            s.close()
    raise SystemExit('找不到空闲端口')


def wait_port(port, timeout=20.0):
    end = time.time() + timeout
    while time.time() < end:
        # A connect-and-close probe can end a single-room server before players join.
        with socket.socket() as probe:
            try:
                probe.bind(('127.0.0.1',port))
            except OSError:
                time.sleep(.15)
                return True
        time.sleep(.08)
    return False


class Server:
    def __init__(self, port, mode=1, logpath=None):
        self.port = port
        self.mode = mode
        self.logpath = logpath
        self.proc = None

    def start(self):
        d, exe, _ = find_server()
        args = list(SERVER_ARGS)
        args[2] = str(self.mode)
        f = open(self.logpath, 'ab') if self.logpath else subprocess.DEVNULL
        self.proc = subprocess.Popen([exe, str(self.port)] + args, cwd=d,
                                     stdout=f, stderr=subprocess.STDOUT)
        if self.logpath:
            f.close()
        return wait_port(self.port)

    def stop(self):
        if self.proc and self.proc.poll() is None:
            subprocess.run(['taskkill', '/F', '/T', '/PID', str(self.proc.pid)],
                           capture_output=True)
            time.sleep(0.15)
        self.proc = None


def run_one_session(port, a, b, mode, deadline):
    """一次连接里把一场（可能 1~3 盘）打完。返回 (A战绩, B战绩, 备注)。"""
    from bot_client import BotClient
    out = {}

    def go(tag, cfg):
        bot = BotClient('127.0.0.1', port, cfg['name'], cfg['deck'], cfg['skill'],
                        ready_delay=0.15, verbose=bool(cfg.get('verbose')),
                        log_fp=cfg.get('log_fp'), echo=bool(cfg.get('verbose')),
                        games=0 if mode else 1, rematch=bool(mode), side_swap_n=cfg.get('side_swap', 0),
                        mode=mode, pace=cfg.get('pace', 0.0))
        try:
            bot.run()
        except Exception as ex:
            bot.err = '%s: %s' % (type(ex).__name__, ex)
        out[tag] = bot

    ta = threading.Thread(target=go, args=('a', a), daemon=True)
    tb = threading.Thread(target=go, args=('b', b), daemon=True)
    ta.start()
    tb.start()
    while time.time() < deadline and (ta.is_alive() or tb.is_alive()):
        time.sleep(0.2)
        ba, bb = out.get('a'), out.get('b')
        if ba and bb and (not ta.is_alive()) and (not tb.is_alive()):
            break
    # 超时：直接掐掉（对局卡死不能把整批任务吊住）
    for t in (ta, tb):
        if t.is_alive():
            pass
    ba, bb = out.get('a'), out.get('b')
    return ba, bb


def main():
    ap = argparse.ArgumentParser(description='无头批量对战（不开客户端）')
    ap.add_argument('--deck', default='duel_decks/D01.ydk', help='我方卡组')
    ap.add_argument('--skill', default='six_samurai', help='我方 skill')
    ap.add_argument('--opp-deck', default='duel_decks/D02.ydk', help='对手卡组')
    ap.add_argument('--opp-skill', default='generic', help='对手 skill')
    ap.add_argument('--games', type=int, default=10, help='总共打几盘（match 模式下会自动凑满）')
    ap.add_argument('--mode', choices=['match', 'single'], default='match',
                    help='match=BO3（一场最多 3 盘）  single=单盘')
    ap.add_argument('--side-swap', type=int, default=3, help='BO3 换备牌张数')
    ap.add_argument('--pace', type=float, default=0.0, help='每手间隔（0=全速）')
    ap.add_argument('--timeout', type=float, default=180.0, help='每场最长秒数')
    ap.add_argument('--json', default=None, help='结果写到 JSON')
    ap.add_argument('--verbose', action='store_true', help='打印每一手（很吵）')
    ap.add_argument('--audit-dir', default='logs/audit', dest='audit_dir',
                    help='失误审计目录（默认开；无头以前完全没接，等于看不到行为）')
    ap.add_argument('--no-audit', action='store_true', dest='no_audit',
                    help='关掉失误审计')
    a = ap.parse_args()

    # 🔴 无头模式以前不写审计：它不走 bot_client 的 main()，所以
    #    audit.enable() 从来没被调用过。结果是"跑了几十盘、一条行为都看不到"，
    #    只能拿胜率说话 —— 而胜率方差大到看不出 5pp 的差异。
    if not a.no_audit:
        try:
            from combo_skills import audit as _A
            _adir = a.audit_dir if os.path.isabs(a.audit_dir) else os.path.join(HERE, a.audit_dir)
            os.makedirs(_adir, exist_ok=True)
            _apath = os.path.join(_adir, 'headless_%s_%s_%s.jsonl' % (
                time.strftime('%Y%m%d_%H%M%S'), a.skill,
                os.path.splitext(os.path.basename(a.deck))[0][:24]))
            if _A.enable(_apath):
                print('失误审计 → %s' % _apath, flush=True)
        except Exception as _ex:
            print('失误审计不可用（不影响对局）: %s' % _ex, flush=True)

    deck = a.deck if os.path.isabs(a.deck) else os.path.join(HERE, a.deck)
    opp_deck = a.opp_deck if os.path.isabs(a.opp_deck) else os.path.join(HERE, a.opp_deck)
    for p in (deck, opp_deck):
        if not os.path.isfile(p):
            raise SystemExit('卡组不存在: %s' % p)

    logdir = os.path.join(HERE, 'logs', 'headless')
    os.makedirs(logdir, exist_ok=True)
    # 只保留最后一场的详细日志，避免刷几百局把磁盘塞满
    loga = open(os.path.join(logdir, 'bot_a.log'), 'w', encoding='utf-8')
    logb = open(os.path.join(logdir, 'bot_b.log'), 'w', encoding='utf-8')

    mode = 1 if a.mode == 'match' else 0
    results = []
    t_start = time.time()
    print('=' * 64)
    print('无头对战：%s(%s)  vs  %s(%s)   目标 %d 盘  模式 %s'
          % (os.path.basename(deck), a.skill, os.path.basename(opp_deck),
             a.opp_skill, a.games, a.mode))
    print('=' * 64, flush=True)

    retries=0
    while len(results) < a.games:
        port = free_port()
        srv = Server(port, mode, os.path.join(logdir, 'server.log'))
        if not srv.start():
            print('!! 服务端起不来，重试…', flush=True)
            srv.stop()
            retries+=1
            if retries>=3:raise SystemExit("本地服务启动失败")
            time.sleep(0.5)
            continue
        retries=0
        a_cfg = {'name': 'SkillA', 'deck': deck, 'skill': a.skill,
                 'side_swap': a.side_swap, 'pace': a.pace,
                 'verbose': a.verbose, 'log_fp': loga}
        b_cfg = {'name': 'SkillB', 'deck': opp_deck, 'skill': a.opp_skill,
                 'side_swap': a.side_swap, 'pace': a.pace,
                 'verbose': a.verbose, 'log_fp': logb}
        deadline = time.time() + a.timeout
        ba, bb = run_one_session(port, a_cfg, b_cfg, mode, deadline)
        srv.stop()
        ra = (ba.results if ba else [])
        rb = (bb.results if bb else [])
        errs = []
        if ba and ba.err:
            errs.append('A:%s' % ba.err)
        if bb and bb.err:
            errs.append('B:%s' % bb.err)
        # 一盘一条记录（A 的视角）
        n = max(len(ra), len(rb))
        for i in range(n):
            res = ra[i] if i < len(ra) else 'unknown'
            results.append({'game': len(results) + 1, 'result': res,
                            'decisions': ba.decisions if ba else 0,
                            'err': '; '.join(errs)})
        if not n:
            results.append({'game': len(results) + 1, 'result': 'abort',
                            'decisions': 0, 'err': '; '.join(errs) or '无对局产生'})
        w = sum(1 for r in results if r['result'] == 'win')
        l = sum(1 for r in results if r['result'] == 'lose')
        d = sum(1 for r in results if r['result'] == 'draw')
        o = len(results) - w - l - d
        print('[%d/%d] 累计 %d胜 %d负 %d平 %d其他  胜率 %.0f%%  用时 %.0fs'
              % (len(results), a.games, w, l, d, o,
                 100.0 * w / max(1, w + l), time.time() - t_start), flush=True)
        if errs:
            print('    !! %s' % ' | '.join(errs), flush=True)

    total = len(results)
    w = sum(1 for r in results if r['result'] == 'win')
    l = sum(1 for r in results if r['result'] == 'lose')
    d = sum(1 for r in results if r['result'] == 'draw')
    ab = total - w - l - d
    summary = {'deck': os.path.basename(deck), 'skill': a.skill,
               'opp_deck': os.path.basename(opp_deck), 'opp_skill': a.opp_skill,
               'mode': a.mode, 'games': total, 'win': w, 'lose': l, 'draw': d,
               'abort': ab, 'win_rate': round(100.0 * w / max(1, w + l), 1),
               'seconds': round(time.time() - t_start, 1), 'records': results}
    print('-' * 64)
    print('总计 %d 盘：%d 胜 %d 负 %d 平 %d 异常，胜率 %.1f%%，耗时 %.0fs'
          % (total, w, l, d, ab, summary['win_rate'], summary['seconds']))
    if a.json:
        p = a.json if os.path.isabs(a.json) else os.path.join(HERE, a.json)
        os.makedirs(os.path.dirname(p), exist_ok=True)
        with open(p, 'w', encoding='utf-8') as f:
            json.dump(summary, f, ensure_ascii=False, indent=1)
        print('结果已写入 %s' % p)
    loga.close()
    logb.close()
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
