"""Shared swap-plan, room and decision-ledger helpers."""

from collections import Counter
import json
import os
from pathlib import Path
import tempfile


EXTRA = 0x40 | 0x2000 | 0x800000 | 0x4000000
SIDE_GUIDES = {
    '墓地资源': ([24508238, 81674782, 30241314], [3819470, 60082869, 44095762, 14087893]),
    '后场控制': ([42703248, 60082869, 5318639, 3819470], [5851097, 30241314, 44095762, 84749824]),
    '高速展开': ([42009836, 97268402, 84749824, 93016201], [3819470, 60082869, 44947065, 44095762]),
}


def write_json(path, data):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    pending = None
    try:
        with tempfile.NamedTemporaryFile(dir=path.parent, delete=False, mode='w', encoding='utf-8') as f:
            pending = Path(f.name)
            json.dump(data, f, ensure_ascii=False, indent=2)
        pending.replace(path)
    finally:
        if pending:
            pending.unlink(missing_ok=True)


def swap_plan(base, plan):
    """Apply a pre-confirmed plan to the game-one configuration each time."""
    from combo_skills.board import card_info
    if not plan:
        return base
    main, extra, side = (list(part) for part in base)
    outgoing = [list(plan.get(key, [])) for key in ('out_main', 'out_extra')]
    incoming = list(plan.get('incoming', []))
    if (Counter(outgoing[0]) - Counter(main) or Counter(outgoing[1]) - Counter(extra)
            or Counter(incoming) - Counter(side)):
        raise ValueError('计划选中的卡片或份数与当前卡组不一致。')
    ins = [[], []]
    for card in incoming:
        info = card_info(card)
        if info is None:
            raise ValueError(f'无法核对卡号 {card} 的卡片类型。')
        ins[bool(info['type'] & EXTRA)].append(card)
    if any(len(want) != len(drop) for want, drop in zip(ins, outgoing)):
        raise ValueError('主卡组和额外卡组各自的换入与换出数量必须相等。')
    for target, add, drop in zip((main, extra), ins, outgoing):
        for cid in drop:
            target.remove(cid)
        target.extend(add)
        for cid in add:
            side.remove(cid)
        side.extend(drop)
    return main, extra, side


def side_plan_from_env():
    path = os.environ.get('YGO_SIDE_PLAN_FILE')
    if not path:
        return None
    with open(path, encoding='utf-8') as f:
        return json.load(f)


def suggested_swaps(base, matchup):
    main, _, side = base
    incoming_order, outgoing_order = SIDE_GUIDES[matchup]
    incoming = [cid for want in incoming_order for cid in side if cid == want]
    outgoing = [cid for want in outgoing_order for cid in main if cid == want]
    size = min(len(incoming), len(outgoing), 3)
    return {'out_main': outgoing[:size], 'out_extra': [], 'incoming': incoming[:size]}


def room_label(payload):
    if len(payload) < 8:
        return None
    mode, rule = payload[6:8]
    return f'房间规则 MR{rule} · ' + ('BO3' if mode == 1 else '单局' if mode == 0 else f'模式 {mode}')


def recent_decisions(root):
    """Latest completed game when available, otherwise latest recorded game."""
    traces = sorted(Path(root).glob('*.jsonl'), key=lambda p: p.stat().st_mtime_ns, reverse=True)
    incomplete = None
    for path in traces:
        if path.name.endswith('.marks.jsonl'):
            continue
        games = {}
        completed = {}
        with path.open(encoding='utf-8') as f:
            for line in f:
                try:
                    row = json.loads(line)
                except ValueError:
                    continue
                game = row.get('g')
                if row.get('t') == 'duel_result':
                    completed.setdefault(game, row.get('result'))
                elif row.get('t') == 'decision':
                    games.setdefault(game, []).append(row)
        for game, rows in reversed(list(games.items())):
            if game in completed:
                return path, game, completed[game], rows
            if incomplete is None:
                incomplete = (path, game, '未记录终局', rows)
    return incomplete


def mark_decision(path, game, decision, note):
    marks = path.with_suffix('.marks.jsonl')
    with marks.open('a', encoding='utf-8') as f:
        f.write(json.dumps({'game': game, 'decision': decision, 'note': note},
                           ensure_ascii=False) + '\n')
    return marks
