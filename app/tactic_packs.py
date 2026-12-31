# -*- coding: utf-8 -*-
"""战术包**唯一真源**（2026-11-01）。

用户要求：「自动决斗」里能选的战术包和「卡组战术包」里能编辑的，
必须**一一对应、唯一、同名**；新建的包不能只出现在自动决斗里。

以前是两套各扫各的：
  · launcher.py   扫 `combo_skills/learned/*.json` + `generated/*.json`
  · kb_store.SKILLS 硬编码 `['generic','six_samurai','meta_beat']`
⇒ 新建包只进第一套，卡组战术包页里根本看不到、也没法编辑（用户实测踩到）。

现在所有界面（自动决斗下拉 / 卡组战术包下拉 / 单卡用法下拉 / 查这张卡）
一律走本模块：
  · `list_packs()` → [(key, 说明, 卡组code)]，供 launcher 的 `skill_choices()`
  · `label(key)`   → 纯名字，供 kb_store.skill_label() / 各页下拉
  · `keys()`       → 所有 key（唯一、有序）

🔴 key 一律取**文件名 stem**（不是 json 里的 name 字段）：
   决策层 `combo_skills/skills.py:load_learned_skills()` 会同时注册 name 和
   文件名两个别名，用文件名一定能对上 `--skill` 传进去的那个包。
   json 里的 `name` 只用来当显示名。

扫描来源（按优先级，先到先得、key 唯一）：
  1. 内置三个包（写死在代码里）
  2. `combo_skills/learned/*.json`        录像学习 / 进化 / 新建包
  3. `combo_skills/generated/*.json`      「战术包生成」产物
  4. `card_notes/packs/*.json`            单卡用法名单（新架构的"包含哪些卡"）
  5. `combo_skills/combos/*.json`         只写了 combo 剧本的包
"""
import json
import os
import re
import time

import paths as P

BASE = os.path.dirname(os.path.abspath(__file__))
COMBO_DIR = os.path.join(BASE, 'combo_skills')
LEARNED = P.learned_dir()
GENERATED = P.generated_dir()
COMBOS = os.path.join(COMBO_DIR, 'combos')
PACKS = os.path.join(BASE, 'card_notes', 'packs')

# (key, 下拉里那句人话说明, 切到这个包时自动选的卡组 code)
# 🔴 desc 一律以 label 开头，保证「自动决斗」和「卡组战术包」看到的名字一致。
BUILTIN_SKILLS = [
    ('six_samurai', '六武众（真六武众·六武之门控制）',
     '1103-sample-Asceticism Six Samurai'),
    ('meta_beat', 'Meta Beat（对策型控制·抗主流）', 'D24'),
    ('generic', '通用战术包（所有卡组共用）',
     '1103-sample-Asceticism Six Samurai'),
]

BUILTIN_LABELS = {
    'six_samurai': '六武众',
    'meta_beat': 'Meta Beat',
    'generic': '通用战术包',
}

_CACHE = None


def _json_of(path):
    try:
        with open(path, encoding='utf-8') as f:
            return json.load(f)
    except Exception:                                    # noqa: BLE001
        return None


def _learned_extra(t):
    """学习型/进化型包的附加说明（跟旧 launcher.load_learned_skills 一致）。"""
    if not isinstance(t, dict):
        return ''
    ver = str(t.get('version') or '')
    if len(ver) == 15:
        vtxt = ' v%s-%s %s:%s:%s' % (ver[4:6], ver[6:8], ver[9:11],
                                     ver[11:13], ver[13:15])
    elif ver:
        vtxt = ' v%s' % ver
    else:
        vtxt = ''
    note = str(t.get('note') or '')
    bad = ('未复现' in note) or ('不建议' in note) or ('过拟合' in note)
    if t.get('best_win_rate') is not None:
        return '%s 胜率 %.1f%% / %d 盘' % (
            ('【进化·复核未过】' if bad else '【进化】') + vtxt,
            float(t['best_win_rate']), int(t.get('games_spent') or 0))
    return '【学习型】%s %d 局统计' % (vtxt, len(t.get('source') or []))


def _scan():
    rows, labels, order = {}, {}, []

    def add(key, label, desc='', deck=''):
        key = str(key or '').strip()
        if not key or key in rows:
            return
        label = str(label or key)
        rows[key] = (key, (desc or label), deck or '')
        labels[key] = label
        order.append(key)

    # 1) 内置
    for k, desc, deck in BUILTIN_SKILLS:
        add(k, BUILTIN_LABELS.get(k, k), desc, deck)

    # 2) learned（新建战术包 / 录像学习 / 进化都落在这里）
    if os.path.isdir(LEARNED):
        for fn in sorted(os.listdir(LEARNED)):
            if not fn.endswith('.json'):
                continue
            stem = fn[:-5]
            if stem.startswith('_gate'):
                continue
            t = _json_of(os.path.join(LEARNED, fn)) or {}
            nm = str(t.get('name') or stem)
            deck = os.path.splitext(str(t.get('deck') or ''))[0]
            add(stem, nm, '%s  %s' % (nm, _learned_extra(t)), deck)

    # 3) generated（skill_gen 推导出来的包）
    # 🔴 直接读 json，**不 import skill_gen**（2026-11-02）：
    #    它会拖进 tactics + card_roles + card_triggers + board —— 实测 0.22s，
    #    而列表只要 key / 显示名 / 原型名，这些 json 里本来就有。
    if os.path.isdir(GENERATED):
        try:
            from combo_skills.arch_labels import ARCH_LABEL as _AL
        except Exception:                                # noqa: BLE001
            _AL = {}
        for fn in sorted(os.listdir(GENERATED)):
            if not fn.endswith('.json'):
                continue
            t = _json_of(os.path.join(GENERATED, fn)) or {}
            if not t:
                continue
            key = str(t.get('key') or fn[:-5])
            disp = str(t.get('display') or key)
            arch = str(t.get('archetype') or '')
            add(key, disp, '%s  【自动生成】%s' % (disp, _AL.get(arch, arch)),
                str(t.get('deck') or ''))

    # 4) 单卡用法名单（新架构：包 = 一张名单 + 私有 combo 剧本）
    if os.path.isdir(PACKS):
        for fn in sorted(os.listdir(PACKS)):
            if fn.endswith('.json'):
                add(fn[:-5], fn[:-5])

    # 5) 只有 combo 剧本、还没建 learned/名单的包
    if os.path.isdir(COMBOS):
        for fn in sorted(os.listdir(COMBOS)):
            if fn.endswith('.json'):
                add(fn[:-5], fn[:-5])

    return rows, labels, order


def _data():
    global _CACHE
    if _CACHE is None:
        _CACHE = _scan()
    return _CACHE


def refresh():
    """新建/导入/删除包之后调一次，让所有下拉立刻看到变化。"""
    global _CACHE
    _CACHE = None


def list_packs():
    """→ [(key, 说明, 卡组code)]。launcher.SKILLS 直接用这个。"""
    rows, _labels, order = _data()
    return [rows[k] for k in order]


def keys():
    """→ [key...]（唯一、有序）。kb_store.SKILLS 走这个。"""
    return list(_data()[2])


def label(key):
    """→ 纯显示名。两处界面必须都用它，保证同名。"""
    rows, labels, _order = _data()
    k = str(key or '')
    return labels.get(k, k)


def has(key):
    return str(key or '') in _data()[0]


def ensure_pack_files(key, label_text=None):
    """新建战术包时把「名单」也建出来。

    光在 learned/ 建一张空优先级表，卡组战术包页虽然能选到（真源会扫到），
    但点进去没有任何卡，用户会以为"建了个空包没用"。这里同时落一份
    `card_notes/packs/<key>.json`，让它在名单体系里也是个正经的包。
    """
    key = str(key or '').strip()
    if not key:
        return None
    path = os.path.join(PACKS, key + '.json')
    if not os.path.isfile(path):
        os.makedirs(PACKS, exist_ok=True)
        with open(path, 'w', encoding='utf-8') as f:
            json.dump({'_pack': key, 'cards': [],
                       'label': label_text or key}, f,
                      ensure_ascii=False, indent=2)
    refresh()
    return path


# 内置包受保护：删它们会把基础打法清掉，且下次扫描又自动冒出来。
_BUILTIN_KEYS = set(BUILTIN_LABELS)


def delete_pack(key):
    """删除一个战术包：清掉它在**所有来源目录**里的同名 json。

    扫描来源有 4 个（learned / generated / packs / combos），一个包可能只
    在其中某一个目录有文件（比如「代行天使」只在 generated、「测试是否联动」
    只在 learned）。删的时候把这四处都清一遍，保证下拉里彻底消失。

    返回 (删除的文件路径列表, 错误消息或 None)。内置包拒绝删除。
    """
    key = str(key or '').strip()
    if not key:
        return [], '没给包名'
    if key in _BUILTIN_KEYS:
        return [], '「%s」是内置战术包，不能删' % label(key)
    removed = []
    for d in (LEARNED, GENERATED, PACKS, COMBOS):
        if not os.path.isdir(d):
            continue
        p = os.path.join(d, key + '.json')
        if os.path.isfile(p):
            try:
                os.remove(p)
                removed.append(p)
            except OSError as ex:
                return removed, '删 %s 失败：%s' % (p, ex)
    refresh()
    return removed, None


# ══════════════════════════════════════════════════════════════════
# 卡组成员名单（2026-11-04）
#
# 以前「包里有哪些卡」只能靠 kb_store._add_pack_card 隐式追加，而单卡用法页
# 恒为 generic ⇒ 那个分支永远不跑，界面上根本没有编辑入口。这里把读写收口，
# 让「② 战术包」页能直接导入 .ydk / 增删卡号，并把统计常显出来。
# ══════════════════════════════════════════════════════════════════

def pack_file(key):
    return os.path.join(PACKS, str(key or '').strip() + '.json')


def read_pack(key):
    """→ {'cards': [cid...], 'label': ..., 'updated_at': ...}；坏了当空名单。"""
    d = _json_of(pack_file(key)) or {}
    if not isinstance(d, dict):
        d = {}
    cards = []
    for c in (d.get('cards') or []):
        c = str(c).strip()
        if c and c not in cards:
            cards.append(c)
    return {'cards': cards, 'label': str(d.get('label') or ''),
            'updated_at': str(d.get('updated_at') or '')}


def write_pack(key, cards, label=None):
    """整份写回名单（去重保序）。返回文件路径；失败抛异常由界面接。"""
    key = str(key or '').strip()
    if not key:
        return None
    seen, clean = set(), []
    for c in (cards or []):
        c = str(c).strip()
        if c and c not in seen:
            seen.add(c)
            clean.append(c)
    d = _json_of(pack_file(key)) or {}
    if not isinstance(d, dict):
        d = {}
    d['_pack'] = key
    d['cards'] = clean
    if label is not None:
        d['label'] = label
    d['updated_at'] = time.strftime('%Y-%m-%d %H:%M:%S')
    os.makedirs(PACKS, exist_ok=True)
    p = pack_file(key)
    with open(p, 'w', encoding='utf-8') as f:
        json.dump(d, f, ensure_ascii=False, indent=2)
    refresh()
    return p


def cards_from_ydk(path, main_only=True):
    """读 .ydk → 去重保序的卡号列表。main_only=True 只收 #main 段。"""
    out, seen, sec = [], set(), None
    try:
        with open(path, encoding='utf-8', errors='replace') as f:
            for ln in f:
                s = ln.strip()
                if s.startswith('#'):
                    sec = s[1:].strip().lower()
                    continue
                if s.startswith('!'):          # !side = 副卡组，不算这套牌
                    sec = s[1:].strip().lower() or 'side'
                    continue
                if not s or not s.isdigit():
                    continue
                if sec == 'side':
                    continue
                if main_only and sec and sec != 'main':
                    continue
                if s not in seen:
                    seen.add(s)
                    out.append(s)
    except OSError:
        pass
    return out


def pack_stats(key):
    """→ (卡数, 剧本数, 最后改于)。给界面常显，不用打几十盘猜。"""
    key = str(key or '')
    n_cards = len(read_pack(key)['cards'])
    n_scripts = 0
    try:
        d = _json_of(os.path.join(COMBOS, key + '.json'))
        seq = (d.get('combos') or []) if isinstance(d, dict) else (d or [])
        n_scripts = len([x for x in seq if isinstance(x, dict)])
    except Exception:                                    # noqa: BLE001
        pass
    mt = 0.0
    for d in (PACKS, COMBOS, LEARNED, GENERATED):
        try:
            mt = max(mt, os.path.getmtime(os.path.join(d, key + '.json')))
        except OSError:
            continue
    when = time.strftime('%Y-%m-%d %H:%M', time.localtime(mt)) if mt else '—'
    return n_cards, n_scripts, when


# ══════════════════════════════════════════════════════════════════
# 复制 / 重命名（2026-11-04：原来只有「新建 + 删除」）
# ══════════════════════════════════════════════════════════════════

def _safe_key(name):
    s = str(name or '').strip()
    s = re.sub(r'[\s\\/:*?"<>|]+', '_', s).strip('._')
    return s[:40]


def copy_pack(key, new_key, new_label=None):
    """复制战术包：learned / generated / packs / combos 四处同名文件全带过去。

    内置包允许作为**源**（复制一份出来改），但不允许作为目标（会盖掉手写规则）。
    返回 (新写的文件路径列表, 错误消息或 None)。
    """
    key, new_key = str(key or '').strip(), _safe_key(new_key)
    if not key or not new_key:
        return [], '名字去掉空格和符号后是空的，换一个'
    if not has(key):
        return [], '源战术包「%s」不存在' % key
    if new_key in _BUILTIN_KEYS:
        return [], '「%s」是内置战术包，不能覆盖' % new_key
    if new_key == key:
        return [], '新名字和原来一样'
    label_text = str(new_label or new_key)
    made = []
    for d in (LEARNED, GENERATED, PACKS, COMBOS):
        src = os.path.join(d, key + '.json')
        if not os.path.isfile(src):
            continue
        dst = os.path.join(d, new_key + '.json')
        if os.path.isfile(dst):
            # 已经复制了一部分：回滚，避免留下半套包
            for p in made:
                try:
                    os.remove(p)
                except OSError:
                    pass
            return [], '「%s」已经存在（%s），换个名字' % (new_key, dst)
        data = _json_of(src)
        if data is None:                 # 坏文件不复制，免得写出一个 null
            continue
        if isinstance(data, dict):
            for fld in ('name', 'key', '_pack', 'base_name'):
                if str(data.get(fld) or '') == key:
                    data[fld] = new_key
            for fld in ('label', 'display'):
                # 显示名一律跟着新包走：留着源包的「测试包」会让下拉里
                # 两个包同名，用户分不清哪个是副本。
                if fld in data:
                    data[fld] = label_text
        try:
            os.makedirs(d, exist_ok=True)
            with open(dst, 'w', encoding='utf-8') as f:
                json.dump(data, f, ensure_ascii=False, indent=2)
            made.append(dst)
        except OSError as ex:
            for p in made:
                try:
                    os.remove(p)
                except OSError:
                    pass
            return [], '写 %s 失败：%s' % (dst, ex)
    if not made:
        return [], '没找到「%s」的任何文件' % key
    refresh()
    return made, None


def rename_pack(key, new_key, new_label=None):
    """重命名 = 复制 + 删原（内置包拒绝）。返回 (新文件, 删掉的文件, err)。"""
    key = str(key or '').strip()
    if key in _BUILTIN_KEYS:
        return [], [], '「%s」是内置战术包，不能重命名' % label(key)
    made, err = copy_pack(key, new_key, new_label)
    if err:
        return [], [], err
    removed, err = delete_pack(key)
    if err:
        return made, removed, '新包已建好，但旧包没删干净：%s' % err
    refresh()
    return made, removed, None
