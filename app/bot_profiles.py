"""Discover policies without importing their decision code into the launcher."""
import ast
from functools import lru_cache
from pathlib import Path
import re
from types import ModuleType

BOT_DIR = Path(__file__).resolve().parent / 'bots'
GENERIC = '通用Bot.py'
BOT_NAMES = {}
REGISTRY = {}
ERRORS = {}


def metadata(data):
    if len(data) > 2_000_000:
        raise ValueError('Bot 文件过大')
    tree = ast.parse(data.decode('utf-8-sig'))
    node = next((n for n in tree.body if isinstance(n, ast.Assign)
                 and any(isinstance(t, ast.Name) and t.id == 'BOT' for t in n.targets)), None)
    if node is None or not any(isinstance(n, ast.FunctionDef) and n.name == 'decide'
                               and len(n.args.args) == 5 for n in tree.body):
        raise ValueError('缺少 BOT 描述或五参数 decide 函数')
    meta = ast.literal_eval(node.value)
    if (not isinstance(meta, dict) or not isinstance(meta.get('id'), str)
            or not re.fullmatch('bot_[a-z0-9_]+', meta['id']) or meta['id'] == 'bot_generic'
            or not isinstance(meta.get('name'), str) or not meta['name'].strip()
            or meta['name'] == '通用 Bot' or type(meta.get('priority')) is not int
            or not isinstance(meta.get('plan'), str) or not isinstance(meta.get('match'), list)
            or not meta['match']):
        raise ValueError('无效的 Bot 描述')
    for rule in meta['match']:
        if (not isinstance(rule, (tuple, list)) or len(rule) not in (2,3)
                or type(rule[0]) is not int or rule[0] < 1
                or not isinstance(rule[1], list) or not rule[1]
                or not all(type(i) is int and i > 0 for i in rule[1])
                or (len(rule)==3 and rule[2]!='distinct')):
            raise ValueError('卡组匹配条件无效')
    return meta


def refresh():
    REGISTRY.clear()
    ERRORS.clear()
    BOT_NAMES.clear()
    policy.cache_clear()
    for path in sorted(BOT_DIR.glob('*.py')):
        if path.name == GENERIC or path.name.startswith('_'):
            continue
        try:
            meta = metadata(path.read_bytes())
            if meta['id'] in REGISTRY or meta['name'] in BOT_NAMES.values():
                raise ValueError('Bot 标识或名称重复')
            REGISTRY[meta['id']] = dict(meta, path=path)
            BOT_NAMES[meta['id']] = meta['name']
        except Exception as exc:
            ERRORS[path.name] = str(exc)
    BOT_NAMES['bot_generic'] = '通用 Bot'


@lru_cache(None)
def policy(key):
    path = REGISTRY[key]['path']
    module = ModuleType('bots.' + key)
    module.__file__ = str(path)
    module.__package__ = 'bots'
    exec(compile(path.read_bytes(), str(path), 'exec'), module.__dict__)
    return module


def suggested_bot(main):
    core = set(main)
    for meta in sorted(REGISTRY.values(), key=lambda m: m['priority']):
        if all(sum(cid in rule[1] for cid in (core if len(rule)==3 else main)) >= rule[0]
               for rule in meta['match']):
            return meta['id']
    return 'bot_generic'


refresh()


def read_ydk(path):
    parts = {'#main': [], '#extra': [], '!side': []}
    section = None
    with open(path, encoding='utf-8-sig', errors='ignore') as source:
        for line in source:
            text = line.strip().lower()
            if text in ('#!side', '#side'):
                text = '!side'
            if text in parts:
                section = parts[text]
            elif section is not None and text.isdecimal():
                section.append(int(text))
    return parts['#main'], parts['#extra'], parts['!side']


