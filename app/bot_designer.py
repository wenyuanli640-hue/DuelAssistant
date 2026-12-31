"""Data-only Bot profiles, bound to a deck independently of their filenames."""
import hashlib
import json
import re
from pathlib import Path
from uuid import uuid4

import paths
from match_tools import write_json

CONDITIONS = {'always', 'own_turn', 'enemy_turn', 'opp_monster', 'opp_backrow', 'own_empty'}
ACTIONS = {'Summon', 'SpSummon', 'Repos', 'SetMonster', 'SetSpell', 'Activate', 'Chain'}


def deck_key(main, extra):
    key = json.dumps([sorted(main), sorted(extra)], separators=(',', ':'))
    return hashlib.sha256(key.encode()).hexdigest()


def filename_for(value, suffix):
    name = value.strip()
    if name.lower().endswith(suffix):
        name = name[:-len(suffix)]
    if (not name or name.endswith((' ', '.')) or len(name) > 120
            or re.search(r'[<>:"/\\|?*\x00-\x1f]', name)
            or re.fullmatch(r'CON|PRN|AUX|NUL|COM[0-9]|LPT[0-9]', name.split('.')[0], re.I)
            or (suffix == '.py' and name.startswith('_'))):
        raise ValueError('请输入有效的文件名，不能包含路径、系统保留名或特殊字符。')
    return name + suffix


def path_for(main, extra):
    key = deck_key(main, extra)
    folder = Path(paths.HOME) / 'bots' / 'custom'
    default = folder / (key + '.json')
    if default.is_file():
        return default
    for path in sorted(folder.glob('*.json')):
        if path.is_symlink() or re.fullmatch('[0-9a-f]{64}', path.stem):
            continue
        try:
            deck = json.loads(path.read_text('utf-8-sig'))['deck']
            if deck_key(deck['main'], deck['extra']) == key:
                return path
        except (OSError, ValueError, TypeError, KeyError):
            continue
    old = Path(paths.HOME) / 'bot_profiles' / default.name
    return old if old.is_file() else default


def validate(profile, main, extra):
    if not isinstance(profile, dict) or not isinstance(profile.get('name'), str) or not profile['name'].strip():
        raise ValueError('Bot 需要名称。')
    rules = profile.get('rules')
    if not isinstance(rules, list) or len(rules) > 24:
        raise ValueError('rules 必须是最多 24 条规则的列表。')
    note = profile.get('side_note', '')
    if not isinstance(note, str) or len(note) > 1600:
        raise ValueError('换备备注最长 1600 字。')
    for rule in rules:
        if (not isinstance(rule, dict) or type(rule.get('card')) is not int
                or rule['card'] not in main + extra
                or not isinstance(rule.get('action'), str) or rule['action'] not in ACTIONS
                or not isinstance(rule.get('when'), str) or rule['when'] not in CONDITIONS):
            raise ValueError(f'规则含有无效卡号、行为或条件：{rule}')
    if len(profile['name'].strip()) > 80:
        raise ValueError('Bot 名称最长 80 个字符。')
    return {'name': profile['name'].strip(), 'rules': rules, 'side_note': note}


def load_profile(main, extra):
    try:
        return validate(json.loads(path_for(main, extra).read_text(encoding='utf-8-sig')), list(main), list(extra))
    except (ValueError, OSError, TypeError):
        return None


def choose(profile, message, parsed, state):
    if not profile or message not in ('SelectIdleCmd', 'SelectChain'):
        return None
    from combo_skills import protocol as P, tactics as T
    own, opp = state.get('p0') or {}, state.get('p1') or {}
    active = {'always', 'enemy_turn' if state.get('turnPlayer') == 1 else 'own_turn'}
    if opp.get('mzone'):
        active.add('opp_monster')
    if opp.get('szone'):
        active.add('opp_backrow')
    if not own.get('mzone'):
        active.add('own_empty')
    for rule in profile['rules']:
        action = rule['action']
        if rule['when'] not in active or (action == 'Chain') != (message == 'SelectChain'):
            continue
        cards = parsed['chains'] if action == 'Chain' else parsed['groups'][action]
        for card in cards:
            if card['id'] != rule['card']:
                continue
            if action == 'Chain':
                if any(c['forced'] for c in cards) or T.chain_owner_known(card, state) is False:
                    continue
                return P.enc_int32(card['index'])
            return P.enc_idle(card['index'], P.IDLE[action])
    return None


def generate(main, extra, side, instructions, current):
    from collections import Counter
    from bot_profiles import REGISTRY, suggested_bot
    from combo_skills import board, llm_advisor as L
    if L.mode() == 'mock':
        raise ValueError('请在设置中选择 OpenAI 兼容 API 或 Ollama，并填写模型和地址。')
    cards = [[cid, board.name(cid), n, (board.desc(cid) or '')[:170]]
             for cid, n in Counter(main + extra + side).items()]
    prompt = ('设计一个游戏王卡组 Bot 的有序优先规则。只输出 JSON，不输出程序代码。'
              'Bot 逐条匹配引擎的合法候选，未覆盖的决策交给原 Bot。规则越靠前优先级越高。'
              '输出 {"name":"名称","rules":[{"card":卡号,"action":"行为","when":"条件"}],"side_note":"换备参考"}。'
              '卡号必须属于主卡或额外，最多输出 8 条。动作：' + ', '.join(sorted(ACTIONS)) +
              '。条件：' + ', '.join(sorted(CONDITIONS)) +
              '。基础策略：' + REGISTRY.get(suggested_bot(main), {}).get('plan','通用策略') +
              '。side_note 只作参考，盘间仍需看对手。用户要求：' + instructions +
              '\n当前方案：' + json.dumps(current, ensure_ascii=False) +
              '\n卡表与卡片说明：' + json.dumps(cards, ensure_ascii=False))
    return validate(L._parse(L._call(prompt)), main, extra)


def replace_file(source, dest, write):
    """Keep the previous file recoverable if writing the renamed file fails."""
    if source.is_symlink() or dest.is_symlink():
        raise ValueError('不能修改符号链接。')
    if dest.exists() and dest != source:
        raise ValueError('已有同名文件，请换一个文件名。')
    if source.name == dest.name and source.parent == dest.parent:
        write(dest)
        return
    backup = None
    if source.exists():
        backup = source.with_name(uuid4().hex + '.bak')
        source.rename(backup)
    try:
        write(dest)
    except Exception:
        if backup:
            backup.rename(source)
        raise
    if backup:
        backup.unlink()


def save(profile, main, extra, filename=None):
    data = validate(profile, main, extra)
    data['deck'] = {'main': list(main), 'extra': list(extra)}
    current = path_for(main, extra)
    dest = current
    if filename is not None:
        name = filename_for(filename, '.json')
        if re.fullmatch('[0-9a-f]{64}', Path(name).stem) and Path(name).stem != deck_key(main, extra):
            raise ValueError('文件名与其他卡表的标识冲突。')
        dest = Path(paths.HOME) / 'bots' / 'custom' / name
    replace_file(current, dest, lambda path: write_json(path, data))
    return dest
