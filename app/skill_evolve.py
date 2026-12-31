# -*- coding: utf-8 -*-
"""skill 进化：用无头对局自动把「哪张卡先出更划算」试出来。

不是训练神经网络，是**进化搜索**（爬山 + 随机扰动）：
    优先级表就是一组权重 → 随机扰动 → 打 N 盘 → 胜率高就留下 → 下一代接着扰动

这样做的意义：优先级表现在是手写的（"我觉得阴鬼应该 100 分"），
而 1000 把对局能把"实际哪张卡先出赢得多"测出来，比拍脑袋靠谱。

用法（默认就是我建议的参数，约 1000 盘 / 20~40 分钟）：
    python skill_evolve.py --deck duel_decks/D01.ydk --skill six_samurai ^
        --opp-deck duel_decks/D02.ydk --opp-skill generic --budget 1000

    python skill_evolve.py --budget 100          :: 先快速验一下流程
    python skill_evolve.py --resume ...          :: 从上次最好的表接着进化（默认行为）

产物：`combo_skills/learned/evolved_<卡组>.json`，
每次有提升都会把**精确到秒的版本号**写进 skill 名称
（`evolved_D01_20261021_182415`），并在 `combo_skills/learned/versions/`
留一份快照，想回滚旧版本直接用那个名字。
下次 `--skill evolved_D01`（文件名）或 `--skill evolved_D01_20261021_182415`
（版本名）都能用，两个名字指向同一张表。

⚠️ 口径说明（很重要，别误读）：
  · 胜率是"对指定对手 skill / 卡组"的胜率，不是绝对强度。
    对手换成 meta_beat 或真人的主流构筑，结论可能不同 —— 想更稳就多换几个对手各跑一轮。
  · 40 盘一评估的噪声约 ±8 个百分点，所以只有"明显更好"的变异才会被留下。
    预算紧就别指望调出 3% 的细微差别。
"""
import argparse
import copy
import json
import os
import random
import time

HERE = os.path.dirname(os.path.abspath(__file__))

from headless_duel import Server, free_port        # noqa: E402
from headless_duel import run_one_session          # noqa: E402
from combo_skills import skills as S               # noqa: E402

EVAL_SKILL = '__evolve__'

# 版本快照目录：每次"有提升"的更新都留一份，文件名带精确到秒的版本号。
# 放在 learned/ 的子目录里，load_learned_skills 只扫顶层，不会自动注册进来。
VERSIONS_DIR = os.path.join(HERE, 'combo_skills', 'learned', 'versions')

# 并行跑多个进化任务时用来隔离：日志目录 + 端口段。
# （free_port 是从固定起点顺序找的，两个进程同时跑会撞同一个端口，
#   虽然有重试保护，错开起点更干净。）
TAG = ''
PORT_BASE = 28000


# ---------------------------------------------------------------- 基线表
def baseline_table(skill_name):
    """把现有 skill 的优先级表取成一份可进化的数据。"""
    if skill_name == 'six_samurai':
        return {
            'name': 'evolved_six_samurai',
            'summon_pri': dict(S.SS_STARTER_PRI),
            'spell_pri': dict(S.SS_SPELL_PRI),
            'set_pri': {},
            'atk': {},
            'hand_pri': {},
        }
    if skill_name == 'meta_beat':
        return {
            'name': 'evolved_meta_beat',
            'summon_pri': dict(S.MB_SUMMON_PRI),
            'spell_pri': dict(S.MB_SPELL_PRI),
            'set_pri': dict(S.MB_SET_PRI),
            'atk': {},
            'hand_pri': {},
        }
    raise SystemExit('只支持从 six_samurai / meta_beat 起手（其它请直接喂 learned JSON）')


# ---------------------------------------------------------------- 评估
def evaluate(table, deck, opp_deck, opp_skill, games, mode, side_swap, timeout):
    """跑 games 盘，返回 (胜率, 胜, 负, 平, 异常)。"""
    S.SKILLS[EVAL_SKILL] = S.LearnedSkill(table, EVAL_SKILL)
    logdir = os.path.join(HERE, 'logs', 'evolve' + (('_' + TAG) if TAG else ''))
    os.makedirs(logdir, exist_ok=True)
    loga = open(os.path.join(logdir, 'bot_a.log'), 'w', encoding='utf-8')
    logb = open(os.path.join(logdir, 'bot_b.log'), 'w', encoding='utf-8')
    total = {'win': 0, 'lose': 0, 'draw': 0, 'other': 0}
    try:
        while sum(total.values()) < games:
            need = games - sum(total.values())
            port = free_port(PORT_BASE)
            srv = Server(port, mode, os.path.join(logdir, 'server.log'))
            if not srv.start():
                srv.stop()
                time.sleep(0.4)
                continue
            a_cfg = {'name': 'Evo', 'deck': deck, 'skill': EVAL_SKILL,
                     'side_swap': side_swap, 'pace': 0.0, 'log_fp': loga}
            b_cfg = {'name': 'Base', 'deck': opp_deck, 'skill': opp_skill,
                     'side_swap': side_swap, 'pace': 0.0, 'log_fp': logb}
            ba, bb = run_one_session(port, a_cfg, b_cfg, mode,
                                     time.time() + timeout)
            srv.stop()
            res = (ba.results if ba else [])[:need]
            if not res:
                total['other'] += 1
            for r in res:
                total['win' if r == 'win' else
                      'lose' if r == 'lose' else
                      'draw' if r == 'draw' else 'other'] += 1
            done = sum(total.values())
            print('    %d/%d 盘  当前 %d胜 %d负'
                  % (done, games, total['win'], total['lose']), flush=True)
    finally:
        loga.close()
        logb.close()
        S.SKILLS.pop(EVAL_SKILL, None)
    decid = total['win'] + total['lose']
    rate = 100.0 * total['win'] / decid if decid else 0.0
    return rate, total['win'], total['lose'], total['draw'], total['other']


# ---------------------------------------------------------------- 变异
def mutate(table, rng, strength=12):
    """随机扰动 1~3 个权重。pri=0 的卡（明确"不出"）不动 —— 那是刻意设定。"""
    t = copy.deepcopy(table)
    keys = [('summon_pri', k) for k in t.get('summon_pri', {})]
    keys += [('spell_pri', k) for k in t.get('spell_pri', {})]
    keys += [('set_pri', k) for k in t.get('set_pri', {})]
    keys = [(f, k) for f, k in keys if t[f][k] > 0]
    if not keys:
        return t
    for f, k in rng.sample(keys, min(rng.randint(1, 3), len(keys))):
        d = rng.randint(-strength, strength)
        if d == 0:
            d = strength
        t[f][k] = max(1, min(100, t[f][k] + d))
    return t


def diff(old, new):
    out = []
    for f in ('summon_pri', 'spell_pri', 'set_pri'):
        for k, v in new.get(f, {}).items():
            o = old.get(f, {}).get(k)
            if o is not None and o != v:
                from combo_skills import board as B
                out.append('%s:%s %d→%d' % (f[:6], B.name(int(k)), o, v))
    return out


# ---------------------------------------------------------------- 主流程
def main():
    ap = argparse.ArgumentParser(description='用无头对局进化 skill 的优先级表')
    ap.add_argument('--deck', default='duel_decks/D01.ydk')
    ap.add_argument('--skill', default='six_samurai')
    ap.add_argument('--opp-deck', default='duel_decks/D02.ydk')
    ap.add_argument('--opp-skill', default='generic')
    ap.add_argument('--budget', type=int, default=1000, help='总盘数预算')
    ap.add_argument('--games-per-eval', type=int, default=40,
                    help='每个候选跑几盘（越大越准越慢）')
    ap.add_argument('--children', type=int, default=3, help='每代试几个变异体')
    ap.add_argument('--mode', choices=['match', 'single'], default='match')
    ap.add_argument('--side-swap', type=int, default=3)
    ap.add_argument('--timeout', type=float, default=240.0)
    ap.add_argument('--seed', type=int, default=20261021)
    ap.add_argument('--out', default=None)
    ap.add_argument('--tag', default='',
                    help='给日志目录加后缀，多个进化任务并行时互不覆盖')
    ap.add_argument('--port-base', type=int, default=28000,
                    help='空闲端口搜索起点，并行任务错开（如 28200）')
    ap.add_argument('--resume', default=None, help='从已有 JSON 继续进化')
    a = ap.parse_args()
    global TAG, PORT_BASE
    TAG = a.tag
    PORT_BASE = a.port_base

    deck = a.deck if os.path.isabs(a.deck) else os.path.join(HERE, a.deck)
    opp = a.opp_deck if os.path.isabs(a.opp_deck) else os.path.join(HERE, a.opp_deck)
    for p in (deck, opp):
        if not os.path.isfile(p):
            raise SystemExit('卡组不存在: %s' % p)

    if a.resume:
        table = json.load(open(a.resume, encoding='utf-8'))
    else:
        table = baseline_table(a.skill)
    best_rate = float(table.get('best_win_rate') or -1)

    mode = 1 if a.mode == 'match' else 0
    out = a.out or os.path.join(
        HERE, 'combo_skills', 'learned',
        'evolved_%s.json' % os.path.splitext(os.path.basename(deck))[0])
    os.makedirs(os.path.dirname(out), exist_ok=True)

    rng = random.Random(a.seed)
    spent = 0
    gen = int(table.get('generation') or 0)
    hist = list(table.get('history') or [])

    print('=' * 66)
    print('skill 进化：%s(%s)  vs  %s(%s)' % (os.path.basename(deck), a.skill,
                                              os.path.basename(opp), a.opp_skill))
    print('预算 %d 盘 / 每代 %d 个变异体 × %d 盘'
          % (a.budget, a.children, a.games_per_eval))
    print('=' * 66, flush=True)

    # 先测一次基线：没有可比基线，"提升"就无从谈起
    if best_rate < 0:
        rate, w, l, d, o = evaluate(table, deck, opp, a.opp_skill,
                                    a.games_per_eval, mode, a.side_swap, a.timeout)
        spent += w + l + d + o
        best_rate = rate
        hist.append({'gen': gen, 'kind': 'baseline', 'win_rate': round(rate, 1),
                     'w': w, 'l': l})
        print('基线：%.1f%%（%d胜 %d负）' % (rate, w, l), flush=True)

    while spent < a.budget:
        gen += 1
        cands = [mutate(table, rng) for _ in range(a.children)]
        scored = []
        for i, cand in enumerate(cands):
            print('第 %d 代 候选 %d/%d' % (gen, i + 1, len(cands)), flush=True)
            rate, w, l, d, o = evaluate(cand, deck, opp, a.opp_skill,
                                        a.games_per_eval, mode, a.side_swap,
                                        a.timeout)
            spent += w + l + d + o
            scored.append((rate, w, l, cand))
            print('  候选 %d：%.1f%%（%d胜 %d负）%s'
                  % (i + 1, rate, w, l,
                     '  <= 超过当前最优 %.1f%%' % best_rate
                     if rate > best_rate else ''), flush=True)
            if spent >= a.budget:
                break
        if not scored:
            break
        scored.sort(key=lambda t: -t[0])
        rate, w, l, cand = scored[0]
        hist.append({'gen': gen, 'kind': 'candidate', 'win_rate': round(rate, 1),
                     'w': w, 'l': l, 'changes': diff(table, cand)})
        improved = rate > best_rate
        if improved:
            print('  ✅ 第 %d 代提升：%.1f%% → %.1f%%' % (gen, best_rate, rate),
                  flush=True)
            for ch in diff(table, cand):
                print('     %s' % ch, flush=True)
            best_rate = rate
            table = cand
        else:
            print('  第 %d 代无提升（最优仍 %.1f%%）' % (gen, best_rate), flush=True)

        table['generation'] = gen
        table['best_win_rate'] = round(best_rate, 1)
        table['history'] = hist
        table['deck'] = os.path.basename(deck)
        table['opp_deck'] = os.path.basename(opp)
        table['opp_skill'] = a.opp_skill
        table['games_spent'] = spent
        table['note'] = ('由 skill_evolve.py 无头进化产出；胜负口径为对该对手，'
                         '不代表绝对强度')
        # 版本命名：每次更新都把"精确到秒"的版本号写进 skill 名称，
        # 有提升才留快照（没提升的迭代只是过程，不进 versions/）。
        ts = time.strftime('%Y%m%d_%H%M%S')
        base = 'evolved_%s' % os.path.splitext(os.path.basename(deck))[0]
        table['base_name'] = base
        table['version'] = ts
        table['updated_at'] = time.strftime('%Y-%m-%d %H:%M:%S')
        table['name'] = '%s_%s' % (base, ts)
        with open(out, 'w', encoding='utf-8') as f:
            json.dump(table, f, ensure_ascii=False, indent=1)
        if improved:
            os.makedirs(VERSIONS_DIR, exist_ok=True)
            snap = os.path.join(VERSIONS_DIR, '%s_%s.json' % (base, ts))
            with open(snap, 'w', encoding='utf-8') as f:
                json.dump(table, f, ensure_ascii=False, indent=1)
            print('  📌 版本快照：%s（--skill %s 可回滚到这一版）'
                  % (os.path.basename(snap), table['name']), flush=True)

    print('-' * 66)
    print('结束：共 %d 盘，最优胜率 %.1f%%，表已写入 %s' % (spent, best_rate, out))
    print('用法：--skill %s' % table.get('name'))
    print('     （旧名 --skill %s 同样有效，指向同一张表）'
          % os.path.splitext(os.path.basename(out))[0])
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
