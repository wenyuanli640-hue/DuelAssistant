# -*- coding: utf-8 -*-
"""战术守卫 A/B 基准：同一个 skill，开守卫 vs 关守卫，各打 N 盘看胜率。

用途很实际 —— "我觉得它变强了"没有意义，得用同一批对局量出来。
关守卫时用 monkeypatch 把 tactics.choose_idle/choose_battle 换回
2026-10-21 之前的老逻辑（只看优先级表、从不盖放守备）。

    python bench_ab.py --games 200            # 各 200 盘（约 8 分钟）
    python bench_ab.py --games 50 --skill meta_beat --deck duel_decks/D24.ydk

⚠️ 200 盘的噪声仍有约 ±3.5 个百分点，别把 2% 的差异当结论。
"""
import argparse
import os
import time

HERE = os.path.dirname(os.path.abspath(__file__))

from headless_duel import Server, free_port, run_one_session   # noqa: E402
from combo_skills import protocol as P                         # noqa: E402
from combo_skills import board as B                            # noqa: E402
from combo_skills import skills as S                           # noqa: E402
from combo_skills import tactics as T                          # noqa: E402


# ---------------------------------------------------------------- 旧逻辑
def legacy_idle(parsed, state, summon_pri=None, set_pri=None, activate_pri=None,
                allow_battle=True, allow_end=True):
    """2026-10-21 之前的主阶段逻辑：只按优先级表出牌，从不盖放守备。"""
    g = parsed['groups']
    b = B.Board(state)
    if g['Summon']:
        if summon_pri:
            best = None
            for c in g['Summon']:
                pri = summon_pri.get(c['id'], 0)
                if pri and (best is None or pri > best[0]):
                    best = (pri, c)
            if best:
                return P.enc_idle(best[1]['index'], P.IDLE['Summon'])
        else:
            return P.enc_idle(g['Summon'][0]['index'], P.IDLE['Summon'])
    if g['Activate']:
        ok = [c for c in g['Activate'] if B.should_activate(c['id'], b)]
        if activate_pri:
            ok = [c for c in ok if activate_pri.get(c['id'], 0)]
            ok.sort(key=lambda c: -activate_pri[c['id']])
        if ok:
            return P.enc_idle(ok[0]['index'], P.IDLE['Activate'])
    if g['SetSpell']:
        return P.enc_idle(g['SetSpell'][0]['index'], P.IDLE['SetSpell'])
    if g['SpSummon']:
        return P.enc_idle(g['SpSummon'][0]['index'], P.IDLE['SpSummon'])
    if parsed['can_battle']:
        return P.enc_idle(0, P.IDLE['ToBattle'])
    return P.enc_idle(0, P.IDLE['ToEnd'])


def legacy_battle(parsed, state):
    b = B.Board(state)
    if parsed['attackable']:
        direct = [c for c in parsed['attackable'] if c.get('direct')]
        if direct:
            return P.enc_battle(direct[0]['index'], P.BATTLE['Attack'])
        best = None
        for c in parsed['attackable']:
            a = B.atk(c['id'])
            if a is not None and (best is None or a > best[0]):
                best = (a, c)
        if best and B.can_attack(best[0], b):
            return P.enc_battle(best[1]['index'], P.BATTLE['Attack'])
    if parsed['activable']:
        return P.enc_battle(parsed['activable'][0]['index'], P.BATTLE['Activate'])
    if parsed['can_main2']:
        return P.enc_battle(0, P.BATTLE['ToMain2'])
    return P.enc_battle(0, P.BATTLE['ToEnd'])


# ---------------------------------------------------------------- 跑一轮
def run_batch(games, deck, skill, opp_deck, opp_skill, mode, side_swap, timeout):
    logdir = os.path.join(HERE, 'logs', 'ab')
    os.makedirs(logdir, exist_ok=True)
    loga = open(os.path.join(logdir, 'bot_a.log'), 'w', encoding='utf-8')
    logb = open(os.path.join(logdir, 'bot_b.log'), 'w', encoding='utf-8')
    tally = {'win': 0, 'lose': 0, 'draw': 0, 'other': 0}
    try:
        while sum(tally.values()) < games:
            need = games - sum(tally.values())
            port = free_port()
            srv = Server(port, mode, os.path.join(logdir, 'server.log'))
            if not srv.start():
                srv.stop()
                time.sleep(0.4)
                continue
            a_cfg = {'name': 'A', 'deck': deck, 'skill': skill,
                     'side_swap': side_swap, 'pace': 0.0, 'log_fp': loga}
            b_cfg = {'name': 'B', 'deck': opp_deck, 'skill': opp_skill,
                     'side_swap': side_swap, 'pace': 0.0, 'log_fp': logb}
            ba, bb = run_one_session(port, a_cfg, b_cfg, mode, time.time() + timeout)
            srv.stop()
            res = (ba.results if ba else [])[:need]
            if not res:
                tally['other'] += 1
            for r in res:
                tally['win' if r == 'win' else
                      'lose' if r == 'lose' else
                      'draw' if r == 'draw' else 'other'] += 1
    finally:
        loga.close()
        logb.close()
    return tally


def main():
    ap = argparse.ArgumentParser(description='战术守卫 A/B 基准')
    ap.add_argument('--games', type=int, default=100, help='每种条件各跑几盘')
    ap.add_argument('--deck', default='duel_decks/D01.ydk')
    ap.add_argument('--skill', default='six_samurai')
    ap.add_argument('--opp-deck', default='duel_decks/D02.ydk')
    ap.add_argument('--opp-skill', default='generic')
    ap.add_argument('--mode', choices=['match', 'single'], default='match')
    ap.add_argument('--side-swap', type=int, default=3)
    ap.add_argument('--timeout', type=float, default=240.0)
    a = ap.parse_args()

    deck = a.deck if os.path.isabs(a.deck) else os.path.join(HERE, a.deck)
    opp = a.opp_deck if os.path.isabs(a.opp_deck) else os.path.join(HERE, a.opp_deck)
    mode = 1 if a.mode == 'match' else 0

    print('=' * 66)
    print('战术守卫 A/B：%s(%s) vs %s(%s)，各 %d 盘'
          % (os.path.basename(deck), a.skill, os.path.basename(opp),
             a.opp_skill, a.games))
    print('=' * 66, flush=True)

    orig_idle, orig_battle = T.choose_idle, T.choose_battle
    results = {}

    # A：关守卫（旧逻辑）
    T.reset_stat()
    S.T.choose_idle = legacy_idle
    S.T.choose_battle = legacy_battle
    t0 = time.time()
    print('--- A 组：关守卫（旧逻辑，只会通招/发行，从不盖放守备）---', flush=True)
    ta = run_batch(a.games, deck, a.skill, opp, a.opp_skill, mode, a.side_swap,
                   a.timeout)
    results['A 关守卫'] = ta
    sa = dict(T.STAT)
    print('A 组完成：%d胜 %d负 %d平 %d异常  (%.0fs)  守卫触发：%s'
          % (ta['win'], ta['lose'], ta['draw'], ta['other'],
             time.time() - t0, sa or '无（旧逻辑不统计）'), flush=True)

    # B：开守卫（当前逻辑）
    T.reset_stat()
    S.T.choose_idle = orig_idle
    S.T.choose_battle = orig_battle
    t0 = time.time()
    print('--- B 组：开守卫（盖放守备 + 不自残 + 目标归属精确）---', flush=True)
    tb = run_batch(a.games, deck, a.skill, opp, a.opp_skill, mode, a.side_swap,
                   a.timeout)
    results['B 开守卫'] = tb
    sb = dict(T.STAT)
    print('B 组完成：%d胜 %d负 %d平 %d异常  (%.0fs)'
          % (tb['win'], tb['lose'], tb['draw'], tb['other'], time.time() - t0),
          flush=True)
    print('B 组守卫触发次数：盖放守备 %d / 拦下自残发动 %d / 放弃通招 %d'
          % (sb['set_monster'], sb['blocked_activate'], sb['skip_summon']),
          flush=True)
    top = (sb.get('blocked_ids') or {})
    # 🔴 blocked_ids 有时是 Counter、有时是普通 dict（跨组 reset_stat 之后
    #    Counter 被替换成 dict）—— 两种都要能出报表，不然 A/B 跑完 40 盘
    #    在最有一行崩掉，前面几十秒的结果全白算。
    try:
        top = top.most_common(6)
    except AttributeError:
        top = sorted(top.items(), key=lambda kv: -kv[1])[:6]
    if top:
        print('  被拦最多的卡：%s'
              % ' | '.join('%s ×%d' % (B.name(cid), n) for cid, n in top),
              flush=True)
    results['_stat'] = sb

    print('-' * 66)
    for name, t in results.items():
        if name.startswith('_'):
            continue
        decid = t['win'] + t['lose']
        rate = 100.0 * t['win'] / decid if decid else 0.0
        print('%-10s 胜率 %.1f%%   (%d胜/%d负, 平%d 异常%d)'
              % (name, rate, t['win'], t['lose'], t['draw'], t['other']))
    da = results['A 关守卫']['win'] / max(1, results['A 关守卫']['win']
                                          + results['A 关守卫']['lose'])
    db = results['B 开守卫']['win'] / max(1, results['B 开守卫']['win']
                                          + results['B 开守卫']['lose'])
    print('差值：%+.1f 个百分点（%d 盘条件下噪声约 ±%.1f）'
          % (100 * (db - da), a.games, 100 * 0.5 / max(1, a.games) ** 0.5))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
