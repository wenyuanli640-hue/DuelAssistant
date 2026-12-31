# -*- coding: utf-8 -*-
"""失误审计报表 —— 读 audit 生成的 JSONL，出「每局失误数」。

用法：

    # 单批
    python audit_report.py logs/audit/20261024_1930.jsonl
    python audit_report.py logs/audit/            # 目录 = 全部合并

    # 对比两批（改前 vs 改后）
    python audit_report.py --compare 基线.jsonl 改动.jsonl
    python audit_report.py --compare logs/old/ logs/new/

为什么用「每局失误数」而不是胜率：见 combo_skills/audit.py 顶部说明。
一句话 —— 单局胜负方差太大（30 局标准误 ≈ 8.9pp，比要量的效应还大），
而失误数是二值判定，方差小、不依赖对手强弱，且直接对应"人看着觉得傻"的手。
"""
import json
import os
import sys
from collections import Counter, OrderedDict

_KINDS = None


def _kinds():
    """复用 audit.KINDS 里的中文说明；独立运行时退回原始 kind。"""
    global _KINDS
    if _KINDS is not None:
        return _KINDS
    try:
        sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
        from combo_skills import audit
        _KINDS = dict(audit.KINDS)
    except Exception:
        _KINDS = {}
    return _KINDS


def _disp_w(s):
    """终端显示宽度：CJK 占 2 列。"""
    return sum(2 if ord(ch) > 0x2E7F else 1 for ch in s)


def _pad(s, w):
    return s + ' ' * max(0, w - _disp_w(s))


def _bucket(kind):
    if kind.startswith('blk_'):
        return 'blocked'
    if kind.startswith('miss_'):
        return 'miss'
    if kind.startswith('warn_'):
        return 'warn'
    return 'other'


def collect(paths):
    """返回 (Counter{(bucket,kind):n}, games, nfiles)。path 可以是文件或目录。"""
    files = []
    for p in paths:
        if os.path.isdir(p):
            files += [os.path.join(p, f) for f in sorted(os.listdir(p))
                      if f.endswith('.jsonl')]
        elif os.path.isfile(p):
            files.append(p)
    cnt = Counter()
    games_marks = 0
    max_g = 0
    for fp in files:
        try:
            with open(fp, encoding='utf-8') as f:
                for line in f:
                    line = line.strip()
                    if not line:
                        continue
                    try:
                        o = json.loads(line)
                    except Exception:
                        continue
                    t = o.get('t')
                    if not t:
                        continue
                    if t == 'game_start':
                        games_marks += 1
                        continue
                    cnt[(_bucket(t), t)] += 1
                    try:
                        max_g = max(max_g, int(o.get('g') or 0))
                    except Exception:
                        pass
        except Exception:
            continue
    games = max(games_marks, max_g, 1)
    return cnt, games, len(files)


def _rows(cnt, bucket):
    return sorted([(k, n) for (b, k), n in cnt.items() if b == bucket and n],
                  key=lambda t: -t[1])


def report(paths, title=None):
    cnt, games, nf = collect(paths)
    K = _kinds()
    out = []
    out.append('═' * 64)
    out.append(' 失误审计' + ((' · ' + title) if title else '') +
               '   [%d 文件 / %d 局]' % (nf, games))
    out.append('═' * 64)

    nb = sum(n for (b, _), n in cnt.items() if b == 'blocked')
    nm = sum(n for (b, _), n in cnt.items() if b == 'miss')
    nw = sum(n for (b, _), n in cnt.items() if b == 'warn')

    out.append('【闸门拦下的失误】数字大 = 规则在起作用')
    rows = _rows(cnt, 'blocked')
    if rows:
        for k, n in rows:
            out.append('  %s %6d   每局 %.2f' % (_pad(K.get(k, k), 38), n, n / games))
        out.append('  %s %6d   每局 %.2f' % (_pad('— 合计', 38), nb, nb / games))
    else:
        out.append('  0  ⚠ 一次都没触发 → 这批数据不可用（局面读不到 / 场景没出现）')

    out.append('')
    out.append('【真犯出去的失误】目标 0')
    rows = _rows(cnt, 'miss')
    if rows:
        for k, n in rows:
            out.append('  %s %6d   每局 %.2f' % (_pad(K.get(k, k), 38), n, n / games))
        out.append('  %s %6d   每局 %.2f' % (_pad('— 合计', 38), nm, nm / games))
    else:
        out.append('  0  ✓')

    if nw:
        out.append('')
        out.append('【健康度告警】会让审计失真')
        for k, n in _rows(cnt, 'warn'):
            out.append('  %s %6d' % (_pad(K.get(k, k), 38), n))
    out.append('═' * 64)
    return '\n'.join(out), cnt, games


def compare(pa, pb, la='基线', lb='改动'):
    _, ca, ga = report(pa, la)
    _, cb, gb = report(pb, lb)
    K = _kinds()
    keys = set(k for _, k in ca) | set(k for _, k in cb)
    out = []
    out.append('═' * 74)
    out.append(' 对比：%s(%d局) → %s(%d局)' % (la, ga, lb, gb))
    out.append('═' * 74)
    out.append(' %s %11s %11s %14s' % (_pad('项目', 38), la, lb, '变化(每局)'))
    out.append('-' * 74)
    for bucket, label in (('blocked', '闸门拦下'), ('miss', '真犯出去'),
                          ('warn', '健康度告警')):
        ks = sorted([k for k in keys if _bucket(k) == bucket],
                    key=lambda k: -(ca[(bucket, k)] + cb[(bucket, k)]))
        if not ks:
            continue
        out.append('【%s】' % label)
        for k in ks:
            a, b = ca[(bucket, k)], cb[(bucket, k)]
            pa_, pb_ = a / ga, b / gb
            out.append(' %s %11d %11d %+14.2f'
                       % (_pad(K.get(k, k), 38), a, b, pb_ - pa_))
    out.append('═' * 74)
    out.append(' 判读：拦下数上升 + 真犯数下降 = 改动有效；')
    out.append('       两边都是 0 = 该场景没出现，不能拿它下结论。')
    return '\n'.join(out)


def main():
    args = sys.argv[1:]
    if not args:
        print(__doc__)
        return 1
    if args[0] == '--compare':
        rest = args[1:]
        if len(rest) < 2:
            print('用法: audit_report.py --compare <基线文件/目录> <改动文件/目录>')
            return 2
        a, b = rest[0], rest[1]
        print(compare([a], [b]))
        return 0
    txt, _, _ = report(args)
    print(txt)
    return 0


if __name__ == '__main__':
    sys.exit(main())
