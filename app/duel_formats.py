"""Environment selection, sources and inline YDK validation."""

from collections import Counter
from contextlib import closing
from datetime import date, timedelta
from functools import lru_cache
import json
from pathlib import Path
import re
import shutil
import sqlite3
import tempfile

from bot_profiles import read_ydk
from environments.env_adapter import rule_at
import paths as P


DATA = Path(P.HOME) / 'environments'
LATEST_VERIFIED = {'OCG': '2026-10-01', 'TCG': '2026-10-19'}
TCG_RULES = (('2020-04-01', 'MR5'), ('2017-07-21', 'MR4'),
             ('2014-07-11', 'MR3'), ('2011-07-12', 'MR2'))


def read_json(path):
    return json.loads(Path(path).read_text(encoding='utf-8-sig'))


def read_limits(path):
    """Read a YGOPro lflist, including multi-list files and whitelist mode."""
    groups = {}
    name = Path(path).stem
    current = {}
    whitelist = False
    for line in Path(path).read_text(encoding='utf-8-sig', errors='replace').splitlines():
        line = line.strip()
        if line.startswith('!'):
            if current or whitelist:
                groups[name] = (current, whitelist)
            name, current, whitelist = line[1:].strip(), {}, False
        elif line.lower() == '$whitelist':
            whitelist = True
        elif line and not line.startswith('#'):
            match = re.fullmatch(r'(\d+)\s+([0-3])(?:\s*(?:#|--).*|\s*)', line)
            if not match:
                raise ValueError(f'禁限表格式错误：{line[:75]}')
            card, limit = map(int, match.groups())
            current[card] = limit
    if current or whitelist or not groups:
        groups[name] = (current, whitelist)
    return groups


def official_catalog(region):
    if region == 'OCG':
        timeline = read_json(DATA / 'banlist_timeline.json')['periods']
        entries = [(p['effective'], p['code'], DATA / p['banlist_file'], None) for p in timeline]
        entries.append(('2027-01-01', '202701', DATA / 'lflists/202701.conf', None))
    else:
        entries = []
        for path in (DATA / 'tcg_lflists').glob('*.conf'):
            try:
                date.fromisoformat(path.stem)
            except ValueError:
                continue
            entries.append((path.stem, path.stem, path, None))
        client = P.client_dir(auto_save=False)
        if client:
            client_list = Path(client) / 'lflist.conf'
            if not client_list.is_file():
                client_list = Path(client) / 'Data' / 'lflist.conf'
            if client_list.is_file():
                dates_path = DATA / 'tcg_effective_dates.json'
                dates = read_json(dates_path) if dates_path.is_file() else {}
                try:
                    names = read_limits(client_list)
                except (OSError, ValueError):
                    names = {}
                existing = {e[0] for e in entries}
                for name in names:
                    effective = dates.get(name)
                    if effective and effective not in existing:
                        entries.append((effective, effective, client_list, name))
                        existing.add(effective)
    return sorted(entries)


def historical_catalog(region):
    entries = official_catalog(region)
    return [e for i, e in enumerate(entries)
            if i + 1 < len(entries) or e[0] < LATEST_VERIFIED[region]]


def import_tcg_limits(source, effective, section=None):
    day = date.fromisoformat(effective).isoformat()
    groups = read_limits(source)
    if section is None and len(groups) == 1:
        section = next(iter(groups))
    if section not in groups:
        raise ValueError('请先选定文件里的 TCG 禁限表段落。')
    entries, whitelist = groups[section]
    if not entries or whitelist:
        raise ValueError('TCG 历史／当下要求一份非空的 Advanced 禁限表。')
    target = DATA / 'tcg_lflists' / f'{day}.conf'
    target.parent.mkdir(parents=True, exist_ok=True)
    with target.open('x', encoding='utf-8') as out:
        out.write(f'!TCG {day}\n')
        out.writelines(f'{cid} {limit}\n' for cid, limit in sorted(entries.items()))
    return target


def import_tcg_dates(source):
    from match_tools import write_json
    data = read_json(source)
    if not isinstance(data, dict) or not data:
        raise ValueError('发售日期 JSON 格式应为 {"卡号": "YYYY-MM-DD"}。')
    for card, day in data.items():
        if not card.isdecimal() or not isinstance(day, str) or date.fromisoformat(day).isoformat() != day:
            raise ValueError(f'无法识别卡号或发售日：{card}')
    target = DATA / 'tcg_release_dates.json'
    prior = read_json(target) if target.is_file() else {}
    write_json(target, dict(prior, **data))


def save_custom(spec):
    """Keep imported files with the launcher so a moved source is harmless."""
    resolve(spec)
    parent = DATA / 'custom_profiles'
    sources = [Path(spec[key]).resolve() for key in ('pool', 'limits')]
    if all(source.is_relative_to(parent.resolve()) for source in sources):
        return spec
    parent.mkdir(parents=True, exist_ok=True)
    target = Path(tempfile.mkdtemp(prefix='format-', dir=parent))
    saved = dict(spec)
    for key, source in zip(('pool', 'limits'), sources):
        dest = target / source.name
        if dest.exists():
            dest = target / (key + '-' + source.name)
        shutil.copyfile(source, dest)
        saved[key] = str(dest)
    if saved.get('section') not in read_limits(saved['limits']):
        groups = read_limits(saved['limits'])
        if len(groups) == 1:
            saved['section'] = next(iter(groups))
    resolve(saved)
    return saved


def resolve(spec, today=None):
    today = today or date.today()
    mode = spec['mode']
    if mode == 'custom':
        groups = read_limits(spec['limits'])
        key = spec.get('section')
        if key is None and len(groups) == 1:
            key = next(iter(groups))
        if key not in groups:
            raise ValueError('请选择自定义文件中的禁限表段落。')
        pool = Path(spec['pool'])
        if pool.suffix.lower() == '.cdb':
            with closing(sqlite3.connect(pool.resolve().as_uri() + '?mode=ro', uri=True)) as db:
                db.execute('SELECT id, alias FROM datas LIMIT 1').fetchall()
            custom_ids = None
        else:
            tokens = [part for line in pool.read_text(encoding='utf-8-sig').splitlines()
                      for part in re.split(r'[\s,]+', line.partition('#')[0].strip()) if part]
            if not tokens or not all(t.isdecimal() and 0 < int(t) <= 2147483647 for t in tokens):
                raise ValueError('文本卡池应为卡号，支持换行、空格和逗号分隔。')
            custom_ids = set(map(int, tokens))
        limits, whitelist = groups[key]
        return dict(name=spec['name'], region=None, rule=spec['rule'], limit=limits,
                    whitelist=whitelist, cutoff=None, pool=pool, ids=custom_ids, notes=[])

    region = spec.get('region', 'OCG')
    entries = official_catalog(region)
    notes = []
    if region == 'OCG' and spec.get('preview_202701'):
        today = date(2027, 1, 1)
    if mode == 'current':
        matches = [e for e in entries if date.fromisoformat(e[0]) <= today]
        if not matches:
            raise ValueError(f'缺少 {region} 当下禁限表。可导入自定义卡池和禁限表。')
        chosen = matches[-1]
        cutoff = today.isoformat()
        label = f'{region} 当下 · {chosen[0]}'
        if chosen[0] < LATEST_VERIFIED[region] or (
                len(matches) == len(entries) and (today - date.fromisoformat(chosen[0])).days > 105):
            notes.append('本地禁限表可能已过期')
    else:
        index = next((i for i, e in enumerate(entries) if e[1] == spec.get('code')), -1)
        if index < 0:
            raise ValueError('缺少该时期或下一期生效日，无法确定历史卡池截止日。')
        chosen = entries[index]
        next_day = entries[index + 1][0] if index + 1 < len(entries) else LATEST_VERIFIED[region]
        if next_day <= chosen[0]:
            raise ValueError('缺少下一期生效日，仍在适用的表请从「当下」选择。')
        cutoff = (date.fromisoformat(next_day) - timedelta(days=1)).isoformat()
        label = f'{region} {chosen[1]}'
    # Regional lists can contain gaps. Never stretch a known historical list across a missing period.
    if mode == 'historical' and (date.fromisoformat(cutoff) - date.fromisoformat(chosen[0])).days > 190:
        raise ValueError('下一期数据有缺口，无法确定历史卡池截止日。')
    rule = (rule_at(date.fromisoformat(cutoff))[0] if region == 'OCG' else
            next((r for day, r in TCG_RULES if cutoff >= day), None))
    if not rule:
        notes.append('缺少该时期的规则资料')
    groups = read_limits(chosen[2])
    limits, whitelist = groups[chosen[3]] if chosen[3] else next(iter(groups.values()))
    return dict(name=label, region=region, rule=rule, limit=limits, whitelist=whitelist,
                cutoff=cutoff, pool=None, ids=None, notes=notes)


@lru_cache(maxsize=8)
def releases(region, stamp):
    path = DATA / ('ocg_release_dates.json' if region == 'OCG' else 'tcg_release_dates.json')
    return read_json(path) if stamp else {}


def inspect_deck(path, env):
    main, extra, side = read_ydk(path)
    sizes = f'主 {len(main)} / 额外 {len(extra)} / 副 {len(side)}'
    problems = []
    notes = list(env['notes'])
    if not (40 <= len(main) <= 60 and len(extra) <= 15 and len(side) <= 15):
        problems.append('卡组张数不合规')
    ids = set(main + extra + side)
    rows = {}
    pool = env['pool']
    db_file = pool if pool and pool.suffix.lower() == '.cdb' else P.cdb_path()
    if db_file and ids:
        query = ','.join('?' for _ in ids)
        with closing(sqlite3.connect(Path(db_file).resolve().as_uri() + '?mode=ro', uri=True)) as db:
            rows = {id_: (alias, ot, kind, name) for id_, alias, ot, kind, name in db.execute(
                f'SELECT d.id,d.alias,d.ot,d.type,t.name FROM datas d LEFT JOIN texts t ON t.id=d.id WHERE d.id IN ({query})',
                tuple(ids))}
    elif ids:
        notes.append('没有可用卡库，无法核对同名卡与地区')

    def canonical(card):
        return (rows.get(card) or (0,))[0] or card

    def label(card):
        row = rows.get(card)
        return (row[3] if row else None) or str(card)

    limits = {canonical(card): n for card, n in env['limit'].items()}
    for card, count in Counter(canonical(c) for c in main + extra + side).items():
        limit = limits.get(card, 0 if env['whitelist'] else 3)
        if count > limit:
            problems.append(f'{label(card)} {count}/{limit}')
    extra_types = 0x40 | 0x2000 | 0x800000 | 0x4000000
    for card, zone in [(c, False) for c in main] + [(c, True) for c in extra]:
        if card in rows and bool(rows[card][2] & extra_types) != zone:
            problems.append(f'{label(card)}所在卡组分区有误')
    region = env['region']
    dates = {}
    if region:
        path = DATA / f'{region.lower()}_release_dates.json'
        dates = releases(region, path.stat().st_mtime_ns if path.is_file() else 0)
    unknown = 0
    for card in sorted(ids):
        if env['ids'] is not None:
            if card not in env['ids'] and canonical(card) not in env['ids']:
                problems.append(f'{label(card)}不在自定义卡池')
        elif pool and card not in rows:
            problems.append(f'{label(card)}不在自定义卡库')
        elif region:
            row = rows.get(card)
            released = dates.get(str(canonical(card)))
            flag = 1 if region == 'OCG' else 2
            if row and not row[1] & flag:
                problems.append(f'{label(card)}不属于 {region} 卡池')
            elif not released:
                unknown += 1
            elif released > env['cutoff']:
                problems.append(f'{label(card)}晚于卡池截止日')
    if unknown:
        notes.append(f'{unknown} 种卡缺少 {region} 发售日期')
    status = '有不合规项' if problems else ('部分待核验' if notes else '合规')
    return ' · '.join([sizes, status] + list(dict.fromkeys(problems + notes)))
