# -*- coding: utf-8 -*-
"""最终验收：同一套代码、同一天，把「基线 skill」和「进化后 skill」各打 200 盘。

为什么必须同天重跑基线：战术守卫（tactics.py）是全局生效的，
基线和 evolved 都带着它。这样测出来的差值才是「进化本身」的贡献，
不会把守卫的功劳算到进化头上。

用法：
    python eval_final.py                :: 跑完全部 8 个组合（约 20 分钟）
    python eval_final.py --games 100    :: 每个组合 100 盘（快，噪声大）
    python eval_final.py --only ss      :: 只跑标签含 ss 的组合（补跑用）

产物：logs/eval/<tag>.json + 终端汇总表。
"""
import argparse
import glob
import json
import os
import subprocess
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))

# 对局组合。tag 命名：<skill>_vs_<对手>
# 🔴 2026-10-28：`evolved_D01` / `evolved_D24` 已被删除（战术包只留
#    generic / six_samurai / meta_beat 三个，原文见
#    logs/skill_backup/skills_removed_*.zip），因此这里只留基线四项。
#    要复查"进化版",解压那个 zip 回 combo_skills/learned/ 再把对应行加回来。
COMBOS = [
    # 六武众（D01）的两个对手
    ('ss_base_vs_d02', 'duel_decks/D01.ydk', 'six_samurai',
     'duel_decks/D02.ydk', 'generic'),
    ('ss_base_vs_d24', 'duel_decks/D01.ydk', 'six_samurai',
     'duel_decks/D24.ydk', 'meta_beat'),
    # meta beat（D24）的两个对手
    ('mb_base_vs_d01', 'duel_decks/D24.ydk', 'meta_beat',
     'duel_decks/D01.ydk', 'six_samurai'),
    ('mb_base_vs_d02', 'duel_decks/D24.ydk', 'meta_beat',
     'duel_decks/D02.ydk', 'generic'),
]


def run_combo(tag, deck, skill, opp_deck, opp_skill, games, port_base):
    out = os.path.join(HERE, 'logs', 'eval', '%s.json' % tag)
    env = dict(os.environ, PYTHONUTF8='1')
    t0 = time.time()
    r = subprocess.run(
        [sys.executable, '-u', 'headless_duel.py',
         '--deck', deck, '--skill', skill,
         '--opp-deck', opp_deck, '--opp-skill', opp_skill,
         '--games', str(games), '--mode', 'match',
         '--json', out],
        cwd=HERE, env=env, capture_output=True, text=True)
    took = time.time() - t0
    data = {}
    if os.path.exists(out):
        try:
            data = json.load(open(out, encoding='utf-8'))
        except Exception:
            data = {}
    return data, took, r.returncode


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--games', type=int, default=200)
    ap.add_argument('--only', default='', help='只跑标签含该字符串的组合')
    ap.add_argument('--tag', default='', help='汇总文件名后缀，两路并行时互不覆盖')
    a = ap.parse_args()

    os.makedirs(os.path.join(HERE, 'logs', 'eval'), exist_ok=True)
    combos = [c for c in COMBOS if (not a.only or a.only in c[0])]

    print('=' * 78)
    print('最终验收：基线 vs 进化后，每个组合 %d 盘（match/BO3，换备牌 3 张）' % a.games)
    print('=' * 78, flush=True)

    rows = []
    for tag, deck, skill, opp_deck, opp_skill in combos:
        print('\n[%s] %s(%s) vs %s(%s)'
              % (tag, os.path.basename(deck), skill,
                 os.path.basename(opp_deck), opp_skill), flush=True)
        data, took, rc = run_combo(tag, deck, skill, opp_deck, opp_skill,
                                   a.games, 0)
        if not data:
            print('  !! 没有拿到结果（退出码 %s）' % rc, flush=True)
            continue
        w = data.get('win', 0)
        l = data.get('lose', 0)
        d = data.get('draw', 0)
        o = data.get('other', 0)
        rate = 100.0 * w / (w + l) if (w + l) else 0.0
        rows.append({'tag': tag, 'deck': os.path.basename(deck), 'skill': skill,
                     'opp_deck': os.path.basename(opp_deck),
                     'opp_skill': opp_skill, 'games': data.get('games', 0),
                     'win': w, 'lose': l, 'draw': d, 'other': o,
                     'win_rate': round(rate, 1), 'seconds': round(took, 1)})
        print('  → %d胜 %d负 %d平 %d异常  胜率 %.1f%%  (%.0f 秒)'
              % (w, l, d, o, rate, took), flush=True)

    # ---- 汇总：把 base/evo 配对算差值 ----
    print('\n' + '=' * 78)
    print('汇总（同对手同卡组，只有 skill 不同）')
    print('=' * 78)
    by = {r['tag']: r for r in rows}
    pairs = [('ss_base_vs_d02', 'ss_evo_vs_d02', '六武众 vs generic(D02)'),
             ('ss_base_vs_d24', 'ss_evo_vs_d24', '六武众 vs meta_beat(D24)'),
             ('mb_base_vs_d01', 'mb_evo_vs_d01', 'meta_beat vs 六武众(D01)'),
             ('mb_base_vs_d02', 'mb_evo_vs_d02', 'meta_beat vs generic(D02)')]
    summary = []
    for bt, et, label in pairs:
        b, e = by.get(bt), by.get(et)
        if not b or not e:
            continue
        diff = e['win_rate'] - b['win_rate']
        summary.append({'label': label, 'base': b['win_rate'],
                        'evo': e['win_rate'], 'diff': round(diff, 1),
                        'base_games': b['games'], 'evo_games': e['games']})
        print('%-24s 基线 %5.1f%% (%d盘)  →  进化 %5.1f%% (%d盘)   %+.1fpp'
              % (label, b['win_rate'], b['games'],
                 e['win_rate'], e['games'], diff), flush=True)

    out = os.path.join(HERE, 'logs', 'eval',
                       'summary%s.json' % (('_' + a.tag) if a.tag else ''))
    with open(out, 'w', encoding='utf-8') as f:
        json.dump({'games_per_combo': a.games, 'rows': rows,
                   'pairs': summary}, f, ensure_ascii=False, indent=1)
    print('\n明细已写入 logs/eval/summary.json')
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
