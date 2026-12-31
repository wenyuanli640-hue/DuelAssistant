# -*- coding: utf-8 -*-
r"""nl_combo.py —— 用大白话写 combo 剧本，自动翻译成 combos/*.json

你不会写 JSON 也能灌 combo：按下面的格式写一个 .txt（或者直接在对话里
说给我听，我来翻译），本脚本负责把它变成 combo 剧本。

文件长这样（每一项都能省；"备注"可以写多行，挂在最近的一条步骤上）：

    剧本名：六武众 狼烟+辉斩起手 → 真六武众-紫炎
    来源：六武众标准展开

    什么时候用：
      我的回合
      手里有：紫炎的狼烟、辉斩
      我场上怪兽不超过 0 只

    按顺序做：
      1. 发动：紫炎的狼烟
      2. 通常召唤：辉斩
      3. 发动：增援
      4. 同调召唤：真六武众-紫炎

    备注：辉斩召唤成功时会特召影武者（2 星调整），同调时注意留着

用法：
    python nl_combo.py combo_notes/六武众.txt --skill six_samurai
    python nl_combo.py combo_notes/六武众.txt --skill six_samurai --dry-run
    python nl_combo.py --skill six_samurai --text "剧本名：...（整段贴这里）"

翻译规则：
  · 卡名去 cards.cdb 里查（支持只写一半，如"狼烟"，但必须唯一；
    重名/查不到会直接报错并列出候选，不会瞎猜）
  · "什么时候用"每条译成 when 条件；不认识的写法会警告并忽略
  · "按顺序做"每条译成一个动作步骤；剧本找不到的卡 → 整篇报错不写入
  · 结果追加进 combo_skills/combos/<skill>.json，同名剧本整体替换
  · 全本地运行，0 token

动作词对照（写错常见形态也能认）：
  通常召唤 / 通招            → Summon
  盖放怪兽 / 盖一只怪兽       → SetMonster（里侧守备）
  盖放魔陷 / 盖魔法 / 盖陷阱  → SetSpell
  发动 / 使用                → Activate
  特殊召唤 / 特招            → SpSummon
  同调召唤 / 同召 / 同步召唤  → Synchro
  超量召唤                   → Xyz
  进战斗阶段                 → ToBattle
  结束回合                   → ToEnd
"""
import argparse
import json
import os
import re
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

from combo_skills import board as B  # noqa: E402

COMBO_DIR = os.path.join(HERE, 'combo_skills', 'combos')

# ---------------------------------------------------------------- 动作词表
# ⚠️ 顺序有讲究：先匹配更具体的词（"通常召唤"要先于"召唤"类被尝试），
#    "特殊召唤"里含"召唤"所以必须整体比对前缀，不能按子串。
STEP_VERBS = [
    (('通常召唤', '通招'), 'Summon'),
    (('盖放怪兽', '盖一只怪兽', '怪兽盖放', '里侧守备表示放置', '覆盖怪兽'), 'SetMonster'),
    (('盖放魔陷', '盖魔法陷阱', '盖一张魔陷', '盖放魔法', '盖放陷阱', '盖魔陷'), 'SetSpell'),
    (('特殊召唤', '特招'), 'SpSummon'),
    (('同调召唤', '同召', '同步召唤', '同步'), 'Synchro'),
    (('超量召唤', '超量'), 'Xyz'),
    (('进战斗阶段', '进入战斗阶段', '进战阶'), 'ToBattle'),
    (('结束回合', '结束这个回合', '直接结束'), 'ToEnd'),
    (('发动', '使用'), 'Activate'),
]

_ENUM = re.compile(r'^\s*(?:\d+\s*[.、．]|[-–—·•*])\s*')
_NUM = re.compile(r'(\d+)')


# ---------------------------------------------------------------- 卡名 → id
class CardNotFound(Exception):
    pass


def _name_index():
    """卡名 → [id, ...]（同名多 id 全留下，重名时要求写全名）。"""
    B._ensure()
    idx = {}
    for cid, c in B._cards.items():
        nm = c.get('name')
        if nm:
            idx.setdefault(nm, []).append(int(cid))
    return idx


def resolve_card(name, idx=None, warn=None):
    """卡名 → 官方卡 id。精确优先；否则要求子串匹配唯一。"""
    name = (name or '').strip().strip('[]【】')
    if not name:
        raise CardNotFound('卡名为空')
    idx = idx or _name_index()
    if name in idx:
        ids = idx[name]
        return ids[0] if len(ids) == 1 else _pick_alias(ids, name, warn)
    hits = {nm: ids for nm, ids in idx.items() if name in nm}
    if len(hits) == 1:
        ids = list(hits.values())[0]
        return ids[0] if len(ids) == 1 else _pick_alias(ids, list(hits)[0], warn)
    if not hits:
        raise CardNotFound('卡库里找不到「%s」' % name)
    # 多个候选：按包含关系收窄（"紫炎" → 真六武众-紫炎 / 紫炎的影武者…）
    exactish = {nm: ids for nm, ids in hits.items() if nm.replace('-', '') == name.replace('-', '')}
    if len(exactish) == 1:
        ids = list(exactish.values())[0]
        return ids[0] if len(ids) == 1 else _pick_alias(ids, list(exactish)[0], warn)
    cands = '、'.join(sorted(hits))
    raise CardNotFound('「%s」对应多张卡（%s），请写全名' % (name, cands))


def _pick_alias(ids, name, warn=None):
    """同名多 id：取最小的（主卡形态通常在 alias 链头部）。"""
    ids = sorted(ids)
    if warn:
        warn('「%s」有多个 id %s，取 %d' % (name, ids, ids[0]))
    return ids[0]


def card_display(cid):
    info = B.card_info(cid) or {}
    return '%s(%d)' % (info.get('name') or '?', cid)


# ---------------------------------------------------------------- 解析
def _split_names(s):
    parts = re.split(r'[、,，/]', s)
    return [p.strip().strip('[]【】') for p in parts if p.strip()]


def parse_when(line, idx, warn):
    """"什么时候用"的一行 → (key, value)；不认识返回 None。"""
    s = _ENUM.sub('', line).strip()
    if not s:
        return None
    if s in ('我的回合', '自己回合', '我方回合', '自己的回合'):
        return ('turn', 'me')
    if s in ('对手的回合', '对方回合', '敌方回合', '对手回合'):
        return ('turn', 'opp')
    m = re.match(r'^(?:手里有|手牌有|手上有|手卡中有?)\s*[：:]\s*(.+)$', s)
    if m:
        return ('hand_any', [resolve_card(n, idx, warn) for n in _split_names(m.group(1))])
    # 「手牌同时有：阴鬼、影武者」—— 展开前提是"两张都在手上"时用
    m = re.match(r'^(?:手里|手牌|手上|手卡)?(?:同时有|含全部|都有)\s*[：:]\s*(.+)$', s)
    if m:
        return ('hand_all', [resolve_card(n, idx, warn) for n in _split_names(m.group(1))])
    # 「手牌没有：六武之门」—— 让两本剧本互斥，不依赖排序
    m = re.match(r'^(?:手里|手牌|手上|手卡)?(?:没有|不含)\s*[：:]\s*(.+)$', s)
    if m:
        return ('hand_none', [resolve_card(n, idx, warn) for n in _split_names(m.group(1))])
    # 「我方场上有：霞之谷的猎鹰」—— 安全地带这种"要某张卡站在场上才成立"的
    # combo。⚠️ 必须挡掉「我方场上有怪兽」这类纯数量的说法（下面有专门的分支），
    # 也要挡掉带数字的（「有 1 只怪」），否则会被当成卡名去查库。
    m = re.match(r'^(?:我(?:方)?|自己)场上(?:有|存在|站)着?\s*[：:]?\s*(.+)$', s)
    if m:
        rest = m.group(1).strip()
        if rest and not _NUM.search(rest) and not re.match(r'^[怪兽卡只]+$', rest):
            return ('my_field_all', [resolve_card(n, idx, warn)
                                     for n in _split_names(rest)])
    # 「对手场上有：熔岩魔神」—— 对方格子里的具体卡（和"我方场上有"对称）。
    #   用途：要"对面站了某张威胁卡才动手"的 combo（比如等着拆对面的安全地带）。
    #   ⚠️ 同样挡掉纯数量的说法（「对手场上有 2 只怪」走下面的 opp_min/max 分支）。
    m = re.match(r'^(?:对手|对方|敌方)场上(?:有|存在|站)着?\s*[：:]?\s*(.+)$', s)
    if m:
        rest = m.group(1).strip()
        if rest and not _NUM.search(rest) and not re.match(r'^[怪兽卡只]+$', rest):
            return ('opp_field_all', [resolve_card(n, idx, warn)
                                      for n in _split_names(rest)])
    # 对手后场（魔法·陷阱区）张数 —— 写"对面一堆坑就别硬展开"这种条件用
    if re.match(r'^(?:对手|对方|敌方)', s) and ('后场' in s or '魔陷' in s):
        n = _NUM.search(s)
        k = int(n.group(1)) if n else 0
        if any(w in s for w in ('不超过', '至多', '最多', '少于', '没有', '无后场')):
            return ('opp_max_backrow', k)
        return ('opp_min_backrow', k)
    if re.match(r'^我(?:方)?场上(?:的)?怪兽?不超过\s*\d+\s*只', s) or \
       re.match(r'^我(?:方)?场上(?:的)?怪兽?至多\s*\d+\s*只', s) or \
       re.match(r'^我(?:方)?场上没有怪兽', s) or \
       re.match(r'^我(?:方)?场上0只怪', s):
        n = _NUM.search(s)
        return ('my_max_monsters', int(n.group(1)) if n else 0)
    m = re.match(r'^我(?:方)?场上(?:的)?怪兽?至少\s*(\d+)\s*只', s)
    if m:
        return ('my_min_monsters', int(m.group(1)))
    m = re.match(r'^(?:对手|对方|敌方)场上(?:的)?怪兽?至少\s*(\d+)\s*只', s) or \
        re.match(r'^(?:对手|对方|敌方)场上至少有?\s*(\d+)\s*只\s*(?:怪兽)?', s) or \
        re.match(r'^(?:对手|对方|敌方)场上有\s*(\d+)\s*只\s*(?:怪兽)?', s)
    if m:
        return ('opp_min_monsters', int(m.group(1)))
    m = re.match(r'^(?:对手|对方|敌方)场上(?:的)?怪兽?不超过\s*(\d+)\s*只', s) or \
        re.match(r'^(?:对手|对方|敌方)场上没有怪兽', s) or \
        re.match(r'^(?:对手|对方|敌方)场上(?:至多|最多|不超过|少于)\s*(\d+)\s*只\s*(?:怪兽)?', s)
    if m:
        n = _NUM.search(s)
        return ('opp_max_monsters', int(n.group(1)) if n else 0)
    warn('「什么时候用」里有不认识的写法，已忽略：%s' % s)
    return None


def parse_step(line, idx, warn):
    """"按顺序做"的一行 → step dict；不认识返回 None。"""
    s = _ENUM.sub('', line).strip()
    if not s:
        return None
    for verbs, act in STEP_VERBS:
        for v in verbs:
            if s == v or s.startswith(v):
                rest = s[len(v):].lstrip('的了').lstrip()
                rest = rest.lstrip('：:').strip()
                step = {'act': act}
                if rest:
                    if act in ('ToBattle', 'ToEnd'):
                        warn('%s 不需要写卡名，「%s」已忽略' % (act, rest))
                    else:
                        step['card'] = resolve_card(rest, idx, warn)
                elif act not in ('ToBattle', 'ToEnd', 'Synchro', 'Xyz'):
                    warn('步骤「%s」没写卡名，执行时会按"该动作的第一张候选"来' % s)
                return step
    warn('「按顺序做」里有不认识的动作，已忽略：%s' % s)
    return None


def parse_text(text, warn=None):
    """整段自然语言 → combo 剧本 dict（与 combos.py 的格式一致）。"""
    warn = warn or (lambda m: print('  [警告] ' + m))
    idx = _name_index()
    script = {'name': '', 'source': '', 'when': {}, 'steps': [], 'prefer': []}
    section = None
    last_step = None
    top_note = []
    for raw in text.splitlines():
        line = raw.rstrip()
        if not line.strip():
            continue
        if line.strip().startswith('#'):
            continue
        m = re.match(r'^剧本名\s*[：:]\s*(.+)$', line.strip())
        if m:
            script['name'] = m.group(1).strip()
            continue
        m = re.match(r'^来源\s*[：:]\s*(.+)$', line.strip())
        if m:
            script['source'] = m.group(1).strip()
            continue
        if re.match(r'^什么时候用\s*[：:]?\s*$', line.strip()):
            section = 'when'
            continue
        if re.match(r'^按顺序做\s*[：:]?\s*$', line.strip()) or \
           re.match(r'^操作步骤\s*[：:]?\s*$', line.strip()):
            section = 'steps'
            continue
        # 「优先选：影武者」—— 展开要用到的关键卡，选卡时优先抓它
        m = re.match(r'^优先选(?:卡|用)?\s*[：:]\s*(.+)$', line.strip())
        if m:
            for n in _split_names(m.group(1)):
                cid = resolve_card(n, idx, warn)
                if cid not in script['prefer']:
                    script['prefer'].append(cid)
            last_step = None
            continue
        if re.match(r'^优先选(?:卡|用)?\s*[：:]?\s*$', line.strip()):
            section = 'prefer'
            continue
        m = re.match(r'^备注\s*[：:]\s*(.*)$', line.strip())
        if m:
            note = m.group(1).strip()
            if last_step is not None:
                last_step['note'] = note
            else:
                top_note.append(note)
            continue
        if section == 'when':
            kv = parse_when(line, idx, warn)
            if kv:
                k, v = kv
                if k in script['when']:
                    warn('条件 %s 重复，后者覆盖前者' % k)
                script['when'][k] = v
        elif section == 'steps':
            st = parse_step(line, idx, warn)
            if st:
                script['steps'].append(st)
                last_step = st
        elif section == 'prefer':
            for n in _split_names(line):
                cid = resolve_card(n, idx, warn)
                if cid not in script['prefer']:
                    script['prefer'].append(cid)
        else:
            # 还没进任何小节的行：当成剧本名/来源的补写或忽略
            if not script['name'] and len(line.strip()) <= 40:
                script['name'] = line.strip()
            else:
                warn('看不懂的行，已忽略：%s' % line.strip())
    if top_note:
        script['note'] = ' '.join(top_note)
    return script


# ---------------------------------------------------------------- 合并写盘
def load_combo_file(path):
    if not os.path.exists(path):
        return []
    try:
        data = json.load(open(path, encoding='utf-8'))
    except Exception as e:
        raise SystemExit('现有剧本文件读不出来（先修好再追加）：%s (%s)' % (path, e))
    if isinstance(data, dict):
        data = data.get('combos') or []
    return [d for d in data if isinstance(d, dict)]


def merge_and_save(skill, script, dry=False):
    path = os.path.join(COMBO_DIR, skill + '.json')
    scripts = load_combo_file(path)
    names = [s.get('name') for s in scripts]
    if script['name'] in names:
        i = names.index(script['name'])
        print('替换同名剧本 #%d：%s' % (i + 1, script['name']))
        scripts[i] = script
    else:
        scripts.append(script)
        print('新增剧本（该 skill 现有 %d 本）' % (len(scripts) - 1))
    if dry:
        print('[dry-run] 不写盘，预览如下：')
    else:
        os.makedirs(COMBO_DIR, exist_ok=True)
        with open(path, 'w', encoding='utf-8') as f:
            json.dump(scripts, f, ensure_ascii=False, indent=1)
        print('已写入 %s' % path)
    print(json.dumps(script, ensure_ascii=False, indent=1))
    return path


# ---------------------------------------------------------------- main
def main():
    ap = argparse.ArgumentParser(description='大白话 → combo 剧本（combos/<skill>.json）')
    ap.add_argument('files', nargs='*', help='自然语言 .txt，可多个')
    ap.add_argument('--skill', required=True, help='挂到哪个 skill 下（文件名）')
    ap.add_argument('--text', default='', help='直接把整段自然语言贴在命令行里')
    ap.add_argument('--dry-run', action='store_true', help='只翻译预览，不写盘')
    a = ap.parse_args()

    texts = []
    if a.text:
        texts.append(('<命令行 --text>', a.text))
    for p in a.files:
        if not os.path.isfile(p):
            raise SystemExit('文件不存在: %s' % p)
        texts.append((os.path.basename(p), open(p, encoding='utf-8').read()))
    if not texts:
        raise SystemExit('给个 .txt 文件，或用 --text 贴一段')

    rc = 0
    for tag, text in texts:
        print('=' * 60)
        print('翻译 %s → combo_skills/combos/%s.json' % (tag, a.skill))
        print('=' * 60)
        script = parse_text(text)
        if not script['name']:
            script['name'] = os.path.splitext(tag)[0]
            print('  [警告] 没写剧本名，用文件名顶替：%s' % script['name'])
        if not script['steps']:
            print('  [错误] 「按顺序做」里一步都没解析出来，放弃写入')
            rc = 1
            continue
        # 步骤里凡是解析不出卡名的，整篇报错（写进去也是死步骤）
        bad = [s for s in script['steps']
               if s['act'] not in ('ToBattle', 'ToEnd', 'Synchro', 'Xyz') and 'card' not in s]
        if bad:
            print('  [错误] 有 %d 个步骤没匹配到卡名：%s'
                  % (len(bad), '；'.join(str(s.get('act')) for s in bad)))
            print('          （卡名必须和卡库一致；只写一半时必须唯一）')
            rc = 1
            continue
        print('剧本名：%s' % script['name'])
        print('条件：%s' % (script['when'] or '（任何时候）'))
        for i, s in enumerate(script['steps'], 1):
            extra = (' ' + s['note']) if s.get('note') else ''
            print('  %d. %-10s %s%s'
                  % (i, s['act'], card_display(s['card']) if 'card' in s else '', extra))
        merge_and_save(a.skill, script, dry=a.dry_run)
    return rc


if __name__ == '__main__':
    sys.exit(main())
