# -*- coding: utf-8 -*-
"""combo「包含」清单里的**类别表达式**解析器。

为什么要有这个：玩家写「这套 combo 要什么卡」时，很多位置根本不想写死卡名 ——
「三选二」里的调整件、补位用的 4 星以下本家，写死一个卡名，换个构筑就全废。

    起手 = 紫炎的狼烟(54031490)          ← 具体卡
    调整 = 战士族·调整                    ← 类别
    补位 = 4星以下·六武众                 ← 类别（系列名用「名字里含」匹配）

语法：
  · 多个条件用 `·` / `/` / `+` / 空格 分隔，全部满足才算匹配（AND）
  · 种族     战士族 / 魔法师族 / 龙族 …
  · 属性     暗属性 / 光 / 炎 …
  · 星级     4星 / 4星以下 / 4星以上 / 3~5星
  · 攻击力   攻1500 / 攻击力1500以上 / 攻1500~2500
  · 守备力   守2000 / 守备力1500以下 / 守1000~2000
  · 类型     怪兽 / 魔法 / 陷阱 / 调整 / 同调 / 超量
  · 角色     手坑 / 除去 / 检索 / 干扰 / 展开 / 保护 …（card_roles 的标签）
  · 其他     当**名字里含这个词**处理（六武众 / 紫炎 …），玩家就是这么想的

🔴 数据源是本地 `cards.cdb`（paths.cdb_path()），不在就降级成「只认具体卡名」。
   绝不联网，也绝不在决策热路径上查 —— 只在编译/编辑时调用。
"""
import os
import re
import sqlite3

from combo_skills import card_roles as _R

_RACE = {
    '战士': 1, '魔法师': 2, '天使': 4, '恶魔': 8, '不死': 16, '僵尸': 16,
    '机械': 32, '水': 64, '炎': 128, '岩石': 256, '鸟兽': 512, '植物': 1024,
    '昆虫': 2048, '雷': 4096, '龙': 8192, '兽战士': 32768, '恐龙': 65536,
    '鱼': 131072, '海龙': 262144, '爬虫': 524288, '念动力': 1048576,
    '幻神兽': 2097152, '创造神': 4194304, '幻龙': 8388608, '电子界': 16777216,
}
_ATTR = {'地': 1, '水': 2, '火': 4, '炎': 4, '风': 8, '光': 16, '暗': 32, '神': 64}
_TYPE_BIT = {
    '怪兽': 0x1, '魔法': 0x2, '陷阱': 0x4, '通常': 0x10, '效果': 0x20,
    '融合': 0x40, '仪式': 0x80, '灵魂': 0x200, '同盟': 0x400, '二重': 0x800,
    '调整': 0x1000, '同调': 0x2000, '衍生物': 0x4000, '超量': 0x800000,
    '灵摆': 0x1000000, '连接': 0x10000000,
}
_TAG_CN = {
    '手坑': 'handtrap', '除去': 'removal', '干扰': 'negate', '检索': 'search',
    '抽卡': 'draw', '展开': 'swarm', '特召': 'special', '保护': 'protect',
    '打手': 'beater', '穿透': 'pierce', '墓地': 'grave', '后场': 'backrow',
    '遗言': 'float', '怪兽效果': 'monster_effect',
}

_DB = None
_DB_TRIED = False

_NUM = {'一': 1, '二': 2, '三': 3, '四': 4, '五': 5, '六': 6, '七': 7,
        '八': 8, '九': 9, '十': 10, '十一': 11, '十二': 12}


def _db():
    """cards.cdb → {cid: (name, level, race, attribute, type, atk, def)}。只查一次。"""
    global _DB, _DB_TRIED
    if _DB is not None or _DB_TRIED:
        return _DB
    _DB_TRIED = True
    try:
        import paths as _P
        p = _P.cdb_path()
    except Exception:                                    # noqa: BLE001
        p = ''
    if not p or not os.path.exists(p):
        return None
    try:
        con = sqlite3.connect(p)
        cur = con.cursor()
        cur.execute('select d.id, t.name, d.level, d.race, d.attribute, d.type, '
                    'd.atk, d.def '
                    'from datas d left join texts t on t.id = d.id')
        _DB = dict((int(r[0]), (r[1] or '', int(r[2] or 0) & 0xff,
                                int(r[3] or 0), int(r[4] or 0), int(r[5] or 0),
                                int(r[6] or 0), int(r[7] or 0)))
                   for r in cur.fetchall())
        con.close()
    except Exception:                                    # noqa: BLE001
        _DB = None
    return _DB


def reload_db():
    global _DB, _DB_TRIED
    _DB = None
    _DB_TRIED = False
    return _db()


def db_ready():
    return bool(_db())


def _star(tok):
    """'4星以下' / '3~5星' / '四星' → (min, max)；不是星级条件返回 None。"""
    m = re.match(r'^(\d+|[一二三四五六七八九十]+)\s*星以下$', tok)
    if m:
        n = _NUM.get(m.group(1)) or int(m.group(1))
        return (0, n)
    m = re.match(r'^(\d+|[一二三四五六七八九十]+)\s*星以上$', tok)
    if m:
        n = _NUM.get(m.group(1)) or int(m.group(1))
        return (n, 99)
    m = re.match(r'^(\d+)\s*[~-]\s*(\d+)\s*星$', tok)
    if m:
        return (int(m.group(1)), int(m.group(2)))
    m = re.match(r'^(\d+|[一二三四五六七八九十]+)\s*星$', tok)
    if m:
        n = _NUM.get(m.group(1)) or int(m.group(1))
        return (n, n)
    return None


def _atkdef(tok):
    """'攻击力1500' / '攻1500以上' / '守2000以下' / '攻1500~2500' → (kind, min, max)。

    kind = 'atk' | 'def'；不是攻击/守备力条件返回 None。
    """
    m = re.match(r'^(攻击力|攻|ATK|atk)\s*(\d+)\s*(以上|以下|以上~|~)?\s*(\d+)?$', tok)
    if not m:
        m = re.match(r'^(守备力|守|DEF|def)\s*(\d+)\s*(以上|以下|以上~|~)?\s*(\d+)?$', tok)
    if not m:
        return None
    kind = 'atk' if m.group(1) in ('攻击力', '攻', 'ATK', 'atk') else 'def'
    lo = int(m.group(2))
    tail = m.group(3) or ''
    hi = m.group(4)
    if tail == '以上' and hi:
        return (kind, lo, int(hi))
    if tail == '以上':
        return (kind, lo, 999999)
    if tail == '以下':
        return (kind, 0, lo)
    if tail in ('以上~', '~') and hi:
        return (kind, lo, int(hi))
    # 纯数字「攻1500」= 正好 1500
    return (kind, lo, lo)


def parse(expr):
    """类别表达式 → 过滤条件 dict。

    {'races':[...], 'attrs':[...], 'types':[...], 'stars':(lo,hi),
     'atkdef':[(kind,lo,hi),...], 'tags':[...], 'names':[...]}
    返回空 dict = 这个表达式里没有可识别的条件（调用方应报错而不是静默放过）。
    """
    spec = {}
    if not expr:
        return spec
    for raw in re.split(r'[·/+、,，]|\s+', str(expr).strip()):
        tok = raw.strip()
        if not tok:
            continue
        st = _star(tok)
        if st:
            spec.setdefault('stars', []).append(st)
            continue
        ad = _atkdef(tok)
        if ad:
            spec.setdefault('atkdef', []).append(ad)
            continue
        if tok.endswith('族') and tok[:-1] in _RACE:
            spec.setdefault('races', []).append(_RACE[tok[:-1]])
            continue
        if tok.endswith('属性') and tok[:-2] in _ATTR:
            spec.setdefault('attrs', []).append(_ATTR[tok[:-2]])
            continue
        if tok in _ATTR and len(tok) == 1:      # 单字属性：暗 / 光 / 炎
            spec.setdefault('attrs', []).append(_ATTR[tok])
            continue
        if tok in _TYPE_BIT:
            spec.setdefault('types', []).append(_TYPE_BIT[tok])
            continue
        if tok in _TAG_CN:
            spec.setdefault('tags', []).append(_TAG_CN[tok])
            continue
        if tok.endswith('族') or tok.endswith('性'):
            continue                            # 认不出的族/属性，跳过别乱匹配
        spec.setdefault('names', []).append(tok)
    return spec


def match(cid, spec):
    """这张卡符合这个类别条件吗。"""
    if not spec:
        return False
    db = _db()
    if not db:
        return False
    try:
        cid = int(cid)
    except (TypeError, ValueError):
        return False
    row = db.get(cid)
    if row is None:
        return False
    name, level, race, attr, ctype, atk, defv = row
    for r in spec.get('races', ()):
        if race != r:
            return False
    for a in spec.get('attrs', ()):
        if attr != a:
            return False
    for t in spec.get('types', ()):
        if not (ctype & t):
            return False
    for lo, hi in spec.get('stars', ()):
        if not (lo <= level <= hi):
            return False
    for kind, lo, hi in spec.get('atkdef', ()):
        v = atk if kind == 'atk' else defv
        # 🔴 攻击力「?」在 cdb 里存的是负值（-2 等），直接当 0 会比不过「以上」，
        #    也比不过「以下」—— 保守起见，负值一律当"未知"，跳过这一条（不匹配）。
        if v < 0:
            return False
        if not (lo <= v <= hi):
            return False
    for w in spec.get('names', ()):
        if w not in name:
            return False
    for tg in spec.get('tags', ()):
        if not _R.has_tag(cid, tg):
            return False
    return True


def resolve(expr, pool=None):
    """类别表达式 → 卡号 list（按 cdb id 排序）。pool 给定时只在池子里找。"""
    spec = parse(expr)
    if not spec:
        return []
    cids = pool if pool is not None else sorted((_db() or {}).keys())
    out = [c for c in cids if match(c, spec)]
    return sorted(out)


def name_of(cid):
    row = (_db() or {}).get(int(cid))
    return (row[0] if row else '') or ''


def describe(expr, limit=4):
    """人话描述这个类别匹配到了什么（给界面显示，别只显示表达式）。"""
    spec = parse(expr)
    if not spec:
        return '（没认出条件）'
    got = resolve(expr)
    if not got:
        return '没有卡符合'
    shown = '、'.join(name_of(c) for c in got[:limit])
    return '%s 等 %d 张' % (shown, len(got)) if len(got) > limit else shown


def is_category(expr):
    """这是类别表达式（而不是具体卡名）吗？给解析器分流用。"""
    return bool(parse(expr))
