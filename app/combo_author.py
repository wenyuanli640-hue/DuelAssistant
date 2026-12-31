# -*- coding: utf-8 -*-
"""LLM 帮写 combo —— 只生成「① 自然语言」那一栏的中文草稿，不碰 JSON。

════════════════════════════════════════════════════════════════════
为什么不直接出 JSON
════════════════════════════════════════════════════════════════════
`combo_spec.ACT_LABEL` 只有 10 个动作词，模型一定会写成 NormalSummon /
SpecialSummon / Attack —— 看着都合理，但词表不匹配在编译期是**静默丢整步**
（手册 §3.4d 踩过）。反过来 `nl_combo.parse_text` 的容错是**显式**的：
卡名匹配不到会报错并列出候选、某一步认不出来会说哪一步。

所以分工是：**模型写中文，nl_combo 做结构**。
模型的中文错有人兜底，JSON 的错没人兜底。

════════════════════════════════════════════════════════════════════
配置 combo_author.json（与 advisor.json 分开）
════════════════════════════════════════════════════════════════════
对局中的「智能参谋」是 700ms 预算，这里生成一本剧本要几十秒。
两套预算混在一个文件里，改这个必然污染那个。所以独立一份。

mode:
  mock    = 不联网。从卡组里挑几张卡拼一个**格式合法**的草稿，
            用来验证「生成 → 翻译 → 编译 → 写盘」整条链。默认值。
  ollama  = 本地模型，POST /api/generate，返回 {response}
  openai  = 任何 OpenAI 兼容端点（DeepSeek / vLLM / LM Studio / Ollama 的
            /v1/chat/completions），返回 choices[0].message.content

公开接口：
    load_cfg() / save_cfg()
    deck_cards(ydk)                  → [卡号]
    context(pack_key, deck=None)     → 素材 dict
    build_messages(intent, ctx)      → [{role, content}, ...]
    generate(intent, pack_key, ...)  → {'ok','text','mode','error','stats'}
    generate_async(intent, pack_key, done, ...)   后台线程版
    render_nl(script)                → 剧本 dict 反渲染成自然语言（写 few-shot）
    preview(pack_key, deck=None)     → 素材摘要，界面用来显示"模型会看到什么"
"""

import json
import os
import re
import threading
import time
import urllib.error
import urllib.parse
import urllib.request

BASE = os.path.dirname(os.path.abspath(__file__))
CFG_PATH = os.path.join(BASE, 'combo_author.json')
YDK_DIR = os.path.join(BASE, 'duel_decks')
COMBO_DIR = os.path.join(BASE, 'combo_skills', 'combos')

# ── 默认配置 ────────────────────────────────────────────────────────
DEFAULTS = {
    'enabled': True,
    'mode': 'mock',                       # mock / ollama / openai
    'endpoint': 'http://localhost:11434/api/generate',
    'model': 'qwen2.5:7b',
    'api_key': '',
    'timeout_sec': 120,                   # 生成比决策慢两个数量级，别照抄 3s
    'max_tokens': 1500,                   # 一本剧本 6~12 步，1500 够
    'temperature': 0.35,                  # 略高于决策：写剧本要一点发散
    'max_deck_cards': 45,                 # 卡组文本上限（防超长卡组撑爆上下文）
    'few_shot': 2,                        # 给几本现有剧本当范例
}

# 这些是 nl_combo.parse_step 真正认识的动词。写进 prompt 时逐字列出，
# 少一个模型就会自己发明一个同义词。
_STEP_WORDS = [
    ('通常召唤', '把怪兽表侧攻击表示放到场上'),
    ('盖放怪兽', '把怪兽里侧守备表示盖下去'),
    ('盖放魔陷', '把魔法/陷阱卡盖到后场'),
    ('发动', '发动魔法/陷阱/怪兽效果'),
    ('特殊召唤', '用卡的效果把怪兽特召出来'),
    ('同调召唤', '同调（写卡名就按那只出，不写就取候选第一只）'),
    ('超量召唤', '超量（同上）'),
    ('进战斗阶段', '不需要卡名'),
    ('结束回合', '不需要卡名'),
]

_WHEN_WORDS = [
    ('我的回合', '或「对手的回合」'),
    ('手里有：A、B', '手牌里**至少有一张**就成立'),
    ('手牌同时有：A、B', '必须**全部**都在手上'),
    ('手里没有：C', '有这张卡就不走这本（互斥用）'),
    ('我方场上有：X', '某张卡必须已经站在场上'),
    ('对手场上有：X', '对面某张卡已经站在场上（要拆它/躲它时用）'),
    ('我方场上怪兽不超过 N 只', '数字'),
    ('我方场上怪兽至少 N 只', '数字'),
    ('对手场上怪兽至少 N 只', '数字'),
    ('对手后场不超过 N 张', '数字'),
]

_SYSTEM = '''你是游戏王 combo 编剧。玩家会说明他想怎么打，你负责写成一段「填好的模板」。

【绝对规则】
1. 你只输出模板文本，不要解释、不要 markdown 代码块、不要前后寒暄。
2. 动作只能用下面这些词，一个字都不能改。（程序靠字符串前缀识别，写同义词会整步丢失）
{step_words}
3. 条件只能用下面这些句式，不要发明新的。（程序认不出会静默忽略整行）
{when_words}
4. 卡名必须逐字照抄【卡组】里给出的写法，不要简写、不要加括号卡号。
5. 只写「这套牌真的能做到」的步骤。某张卡现在不在场、素材等级不对、当回合发不了
   （比如刚盖下去的陷阱），都不要写进去。
6. 步骤控制在 3~8 步。宁可少写，也不要凑数。

【输出格式】（严格照抄这个骨架，不要加别的段落）
剧本名：一句话说清这本干什么
来源：出处或「AI 草稿」

什么时候用：
  我的回合
  手里有：某张卡

按顺序做：
  1. 通常召唤：某张卡
  2. 发动：某张卡

不要写「备注」段：备注挂在**最后一步**上，这句解释会被当成那一步的注释，
不是整本剧本的注释（实测踩过）。想解释就写进「来源」那一行。
'''

_USER = '''【这套牌想怎么赢】
{idea}

【卡组】（{ndeck} 种卡 / 共 {nslots} 张，含完整效果文本；卡名照抄这里的写法）
{deck}

【玩家贴的攻略】（要照着它提炼出可执行的 combo；攻略里的卡名如果卡组里没有，
就只保留"思路"，别硬编不存在的卡）
{guide}

【这个战术包已有的剧本】（照它们的风格写，不要重复已有内容）
{samples}

【这次要写】
{intent}
'''


# ══════════════════════════════════════════════════════════════════
# 配置
# ══════════════════════════════════════════════════════════════════
# 🔴 2026-11-04：密钥优先从环境变量读。原来 advisor.json 和
#    combo_author.json 明文存同一把 DeepSeek key，打包/分享时极易泄露。
#    设了环境变量就以它为准，而且绝不把它的值写回文件（见 save_cfg）。
KEY_ENV_VARS = ('YGO_LLM_API_KEY', 'DEEPSEEK_API_KEY', 'OPENAI_API_KEY')


def api_key_from_env():
    """→ 环境变量里的 LLM 密钥；没设就返回 ''。"""
    for name in KEY_ENV_VARS:
        v = str(os.environ.get(name) or '').strip()
        if v:
            return v
    return ''


def secret_hint():
    """给界面用的一行提示（说清当前密钥从哪来、怎么迁到环境变量）。"""
    for name in KEY_ENV_VARS:
        if str(os.environ.get(name) or '').strip():
            return ('密钥已由环境变量 %s 提供，两份配置文件里不必再写明文。'
                    % name)
    return ('建议用 setx YGO_LLM_API_KEY "<你的 key>" 提供密钥；'
            '设好并重开启动器后，可一键清掉配置文件里的明文。')


def peek_keys():
    """只看一眼两份配置里有没有明文 key，**不改动文件**。"""
    key, n = '', 0
    for p in (CFG_PATH, os.path.join(BASE, 'advisor.json')):
        try:
            with open(p, encoding='utf-8') as f:
                d = json.load(f)
        except Exception:                   # noqa: BLE001
            continue
        if isinstance(d, dict) and str(d.get('api_key') or '').strip():
            n += 1
            key = key or str(d['api_key']).strip()
    return n, key


def move_keys_to_env():
    """把两份 json 里的明文 api_key 清空，返回 (改了几个文件, 原密钥)。

    ⚠️ 只清文件，环境变量要用户自己设；原密钥返回给界面拼 setx 命令。
    """
    key, n = '', 0
    for p in (CFG_PATH, os.path.join(BASE, 'advisor.json')):
        try:
            with open(p, encoding='utf-8') as f:
                d = json.load(f)
        except Exception:                   # noqa: BLE001
            continue
        if not isinstance(d, dict):
            continue
        old = str(d.get('api_key') or '').strip()
        if not old:
            continue
        key = key or old
        d['api_key'] = ''
        try:
            with open(p, 'w', encoding='utf-8') as f:
                json.dump(d, f, ensure_ascii=False, indent=2)
            n += 1
        except Exception:                   # noqa: BLE001
            pass
    return n, key


def load_cfg():
    """读 combo_author.json；缺的字段用默认补，坏的整份回默认。"""
    d = dict(DEFAULTS)
    try:
        with open(CFG_PATH, encoding='utf-8') as f:
            raw = json.load(f)
        if isinstance(raw, dict):
            for k, v in raw.items():
                if k not in d:
                    d[k] = v            # 保留用户自己加的自定义 prompt 等
                elif isinstance(DEFAULTS[k], bool):
                    d[k] = bool(v)
                elif isinstance(DEFAULTS[k], int) and not isinstance(DEFAULTS[k], bool):
                    try:
                        d[k] = int(v)
                    except (TypeError, ValueError):
                        pass
                elif isinstance(DEFAULTS[k], float):
                    try:
                        d[k] = float(v)
                    except (TypeError, ValueError):
                        pass
                else:
                    d[k] = v
    except FileNotFoundError:
        pass
    except Exception:                   # noqa: BLE001
        pass
    env = api_key_from_env()
    if env:
        d['api_key'] = env
        d['_key_from_env'] = True       # 界面据此把密钥框留空、不回写
    return d


def save_cfg(d):
    """写回。只写认识的键 + 用户自定义键，保持人可读。

    🔴 环境变量提供的密钥绝不落盘，否则等于没迁出来。
    """
    out = dict(d or {})
    out.pop('_key_from_env', None)
    if out.get('api_key') and out['api_key'] == api_key_from_env():
        out['api_key'] = ''
    try:
        with open(CFG_PATH, 'w', encoding='utf-8') as f:
            json.dump(out, f, ensure_ascii=False, indent=2)
        return True
    except Exception:                   # noqa: BLE001
        return False


# ══════════════════════════════════════════════════════════════════
# 素材：卡组 / 剧本
# ══════════════════════════════════════════════════════════════════
def _read_ydk(path):
    """读 .ydk 的 #main 段 → [卡号]。没有 #main 就当整份都算。"""
    out, sec = [], None
    try:
        with open(path, encoding='utf-8', errors='replace') as f:
            for ln in f:
                s = ln.strip()
                if not s or s.startswith('#'):
                    if s.startswith('#'):
                        low = s.lower()
                        if low == '#main':
                            sec = 'main'
                        elif low in ('#extra', '!side', '#side'):
                            sec = 'other'
                    continue
                if sec in (None, 'main'):
                    if s.isdigit():
                        out.append(int(s))
    except Exception:                   # noqa: BLE001
        return []
    return out


def deck_cards(deck=None, pack_key=''):
    """→ [卡号]。deck 可以是 .ydk 路径 / 名字片段 / 空（按包名猜）。"""
    if deck:
        p = deck if os.path.isabs(deck) else os.path.join(YDK_DIR, deck)
        if not p.lower().endswith('.ydk'):
            p += '.ydk'
        if os.path.isfile(p):
            return _read_ydk(p)
        # 当成名字片段在 duel_decks 里找
        hits = [fn for fn in os.listdir(YDK_DIR) if fn.lower().endswith('.ydk')
                and deck.lower() in fn.lower()] if os.path.isdir(YDK_DIR) else []
        if hits:
            return _read_ydk(os.path.join(YDK_DIR, sorted(hits)[0]))
    # 按包名猜：meta_beat → 含 "Meta Beat" 的 ydk
    if pack_key and os.path.isdir(YDK_DIR):
        want = pack_key.replace('_', ' ').lower()
        for fn in sorted(os.listdir(YDK_DIR)):
            if fn.lower().endswith('.ydk') and want in fn.lower():
                return _read_ydk(os.path.join(YDK_DIR, fn))
    return []


def _cards_of(pack_key, deck=None):
    """这个包用哪个卡组：优先显式 deck，其次 learned/*.json 里记的 deck，
    最后按包名猜。返回**未去重**的卡号（张数有意义，别在调用方之前去重）。"""
    if not deck:
        for d in ('learned', 'generated'):
            p = os.path.join(BASE, 'combo_skills', d, pack_key + '.json')
            if os.path.isfile(p):
                try:
                    with open(p, encoding='utf-8') as f:
                        t = json.load(f)
                    deck = str((t or {}).get('deck') or '')
                except Exception:       # noqa: BLE001
                    pass
                if deck:
                    break
    return deck_cards(deck or None, pack_key)


def _brief(cid):
    """卡号 → 给模型看的一行。查不到就返回 None（不编造）。"""
    try:
        from combo_skills import board as B
        ci = B.card_info(cid)
    except Exception:                   # noqa: BLE001
        return None
    if not ci:
        return None
    name = ci.get('name') or str(cid)
    typ = int(ci.get('type') or 0)
    if typ & 0x1:                       # 怪兽
        lv = ci.get('level')
        head = '%s [怪兽 %s星 %s/%s]' % (name, lv, ci.get('atk'), ci.get('def'))
    elif typ & 0x2:
        head = '%s [魔法]' % name
    elif typ & 0x4:
        head = '%s [陷阱]' % name
    else:
        head = '%s [%s]' % (name, cid)
    desc = (ci.get('desc') or '').replace('\n', ' ').strip()
    return head + (('\n    ' + desc) if desc else '')


def _load_scripts(pack_key):
    p = os.path.join(COMBO_DIR, (pack_key or 'generic') + '.json')
    if not os.path.isfile(p):
        return []
    try:
        with open(p, encoding='utf-8') as f:
            data = json.load(f)
    except Exception:                   # noqa: BLE001
        return []
    if isinstance(data, dict):
        data = data.get('combos') or []
    return [d for d in data if isinstance(d, dict)]


_ACT_CN = None


def _act_word(act):
    """动作英文 → nl_combo 认识的中文动词。Repos 没有对应词，返回 None。"""
    global _ACT_CN
    if _ACT_CN is None:
        try:
            from nl_combo import STEP_VERBS
            _ACT_CN = {a: vs[0] for vs, a in STEP_VERBS}
        except Exception:               # noqa: BLE001
            _ACT_CN = {}
    return _ACT_CN.get(act)


def render_nl(script, for_shot=False):
    """剧本 dict → 自然语言草稿。

    用途有两个：
      ① 给模型当 few-shot（`for_shot=True`：**故意不带卡号、不带长备注**，
         否则它会照着编 id、照着写两百字备注）
      ② 界面「从现有剧本反推一版中文」按钮（默认，带备注）
    返回 (text, warns)。
    """
    warns = []
    try:
        from combo_skills import board as B
    except Exception:                   # noqa: BLE001
        B = None

    def nm(cid):
        try:
            ci = B.card_info(cid) if B else None
            return (ci or {}).get('name') or str(cid)
        except Exception:               # noqa: BLE001
            return str(cid)

    out = ['剧本名：%s' % (script.get('name') or '未命名')]
    src = (script.get('source') or '').strip()
    # few-shot 里连"来源"也不要：原文往往是攻略段落，模型会以为要抄一整段
    if src and not for_shot:
        out.append('来源：%s' % src.splitlines()[0][:60])
    out.append('')
    out.append('什么时候用：')
    when = script.get('when') or {}
    if not when:
        out.append('  我的回合')
    if when.get('turn') == 'opp':
        out.append('  对手的回合')
    elif when.get('turn') == 'me':
        out.append('  我的回合')
    if when.get('hand_all'):
        out.append('  手牌同时有：%s' % '、'.join(nm(c) for c in when['hand_all']))
    if when.get('hand_any'):
        out.append('  手里有：%s' % '、'.join(nm(c) for c in when['hand_any']))
    if when.get('hand_none'):
        out.append('  手里没有：%s' % '、'.join(nm(c) for c in when['hand_none']))
    if when.get('my_field_all'):
        out.append('  我方场上有：%s' % '、'.join(nm(c) for c in when['my_field_all']))
    if when.get('opp_field_all'):
        out.append('  对手场上有：%s' % '、'.join(nm(c) for c in when['opp_field_all']))
    for k, fmt in (('my_max_monsters', '  我方场上怪兽不超过 %d 只'),
                   ('my_min_monsters', '  我方场上怪兽至少 %d 只'),
                   ('opp_max_monsters', '  对手场上怪兽不超过 %d 只'),
                   ('opp_min_monsters', '  对手场上怪兽至少 %d 只'),
                   ('opp_max_backrow', '  对手后场不超过 %d 张'),
                   ('opp_min_backrow', '  对手后场至少 %d 张')):
        if when.get(k) is not None:
            out.append(fmt % int(when[k]))
    out.append('')
    # 🔴 备注必须写在「按顺序做」**之前**：nl_combo.parse_text 见到「备注」时，
    #    如果已经有 steps，就把它挂到**最后一步**的 note 上，而不是剧本级 note。
    #    实测：写在末尾的"为什么这么打"会变成第 2 步的注释，剧本 note 永远是空。
    note = (script.get('note') or '').strip()
    if note and not for_shot:
        out.append('备注：%s' % note.replace('\n', ' ')[:200])
        out.append('')
    out.append('按顺序做：')
    n = 0
    for st in (script.get('steps') or []):
        act = st.get('act')
        w = _act_word(act)
        if w is None:
            warns.append('动作 %s 没有对应的中文写法，已跳过' % act)
            continue
        n += 1
        cid = st.get('card')
        if cid is None or act in ('ToBattle', 'ToEnd'):
            out.append('  %d. %s' % (n, w))
        else:
            out.append('  %d. %s：%s' % (n, w, nm(cid)))
    return '\n'.join(out), warns


def context(pack_key='', deck=None, idea='', cfg=None, guide=''):
    """拼好模型要看的全部素材。界面也能用（preview）。"""
    cfg = cfg or load_cfg()
    script = _load_scripts(pack_key)
    raw = _cards_of(pack_key, deck)
    uniq = _cards_of_joined(pack_key, deck)
    lines, got = [], 0
    for cid in uniq[:int(cfg.get('max_deck_cards') or 45)]:
        b = _brief(cid)
        if b:
            lines.append(b)
            got += 1
    samples = []
    for s in script[:int(cfg.get('few_shot') or 2)]:
        t, _w = render_nl(s, for_shot=True)
        if t.strip():
            samples.append(t)
    return {'pack': pack_key, 'deck_text': '\n'.join(lines), 'n_cards': got,
            'n_slots': len(raw), 'samples': samples, 'n_scripts': len(script),
            'idea': (idea or '').strip(), 'guide': (guide or '').strip()}


def _cards_of_joined(pack_key, deck):
    """deck 显式给了就用它，否则按包名猜。去重保序。"""
    seen, out = set(), []
    for cid in deck_cards(deck, pack_key):
        if cid not in seen:
            seen.add(cid)
            out.append(cid)
    return out


def build_messages(intent, ctx):
    """→ OpenAI 风格 messages。ollama 模式会把它折叠成一个大 prompt。"""
    system = _SYSTEM.format(
        step_words='\n'.join('   · %s —— %s' % (w, d) for w, d in _STEP_WORDS),
        when_words='\n'.join('   · %s%s' % (w, ('（%s）' % d) if d else '')
                             for w, d in _WHEN_WORDS))
    idea = ctx.get('idea') or '（未填，按卡组自然打法推断，别硬编不存在的组合）'
    user = _USER.format(
        idea=idea, ndeck=ctx.get('n_cards') or 0,
        nslots=ctx.get('n_slots') or 0,
        deck=ctx.get('deck_text') or '（没读到卡组，只能写通用步骤）',
        guide=ctx.get('guide') or '（没贴攻略，按卡组本身推断）',
        samples='\n\n'.join(ctx.get('samples') or []) or '（这个包还没有剧本，你是第一本）',
        intent=intent)
    return [{'role': 'system', 'content': system},
            {'role': 'user', 'content': user}]


# ══════════════════════════════════════════════════════════════════
# mock：不联网也要能跑通整条链
# ══════════════════════════════════════════════════════════════════
_RE_STEPNAME = re.compile(r'^(?:\d+\s*[.、．]|[-–—·•*])\s*')


def _mock(intent, ctx, pack_key='', deck=None):
    """从卡组里挑真卡拼一份**格式合法**的草稿。

    为什么不做成固定字符串：固定字符串过不了 nl_combo（卡名必须是卡组里
    真有的），测出来的是假绿。这里挑真卡，整条链才有意义。

    三步固定成「通招 → 盖魔陷 → 进战阶」，是因为模型以外的部分也要能验：
    三种不同动作、三个不同单词，缺一种就说明词表映射断了。
    """
    seen, cards = set(), []
    for cid in _cards_of(pack_key, deck):
        if cid in seen:                 # 同名卡在 ydk 里出现 3 次，别排 3 遍
            continue
        seen.add(cid)
        try:
            from combo_skills import board as B
            ci = B.card_info(cid)
        except Exception:               # noqa: BLE001
            continue
        if ci:
            cards.append(ci)
    mons = [c for c in cards if int(c.get('type') or 0) & 0x1]
    spells = [c for c in cards if int(c.get('type') or 0) & (0x2 | 0x4)]

    def first(pool):
        """意图里点过名的优先，否则取第一张。"""
        for c in pool:
            nm = c.get('name') or ''
            if nm and nm in intent:
                return c
        return pool[0] if pool else None

    mon, spell = first(mons), first(spells)
    steps = []
    if mon:
        steps.append(('通常召唤', mon.get('name')))
    if spell:
        steps.append(('盖放魔陷', spell.get('name')))
    if mon:
        steps.append(('进战斗阶段', None))

    name = (intent or 'AI 草稿').strip().splitlines()[0][:24]
    out = ['剧本名：%s' % name, '来源：AI 草稿（mock，未接模型）', '',
           '什么时候用：', '  我的回合']
    if mon and mon.get('name'):
        out.append('  手里有：%s' % mon['name'])
    out.append('')
    out.append('按顺序做：')
    if not steps:
        out.append('  1. 结束回合')
    for i, (w, nm) in enumerate(steps, 1):
        out.append('  %d. %s：%s' % (i, w, nm) if nm else '  %d. %s' % (i, w))
    out += ['', '备注：mock 只验证"生成→翻译→编译"这条链通不通；'
                '接上模型后这一段会被真实推理替换。']
    return '\n'.join(out)


# ══════════════════════════════════════════════════════════════════
# 调模型
# ══════════════════════════════════════════════════════════════════
# 🔴 直连、不读系统代理。用户开「梯子/科学上网」时 Windows 系统代理会把
#    本机所有 urllib 请求绕到代理端口；连 DeepSeek 要么被墙代理卡死、要么
#    连本地 ollama 时走代理直接连不上 —— 表现为「AI 几分钟没回应」。
#    这里显式给一个空的 ProxyHandler，强制直连，绕开系统代理的干扰。
_NO_PROXY = urllib.request.ProxyHandler({})


def _post(url, payload, api_key='', timeout=120):
    data = json.dumps(payload, ensure_ascii=False).encode('utf-8')
    req = urllib.request.Request(url, data=data, method='POST')
    req.add_header('Content-Type', 'application/json')
    if api_key:
        req.add_header('Authorization', 'Bearer ' + api_key)
    opener = urllib.request.build_opener(_NO_PROXY)
    with opener.open(req, timeout=timeout) as r:
        return json.loads(r.read().decode('utf-8', 'replace'))


def _clean(text):
    """剥掉模型爱加的围栏和开场白。只留模板正文。"""
    t = (text or '').strip()
    t = re.sub(r'^```[a-zA-Z]*\s*', '', t)
    t = re.sub(r'\s*```$', '', t)
    # 从「剧本名」开始截，前面说了什么都不要
    m = re.search(r'^\s*剧本名\s*[：:]', t, re.M)
    if m:
        t = t[m.start():]
    return t.strip()


def generate(intent, pack_key='', deck=None, idea='', cfg=None, timeout=None,
             guide=''):
    """跑一次生成。返回 {'ok','text','mode','error','stats'}，**不抛异常**。"""
    cfg = cfg or load_cfg()
    intent = (intent or '').strip()
    if not intent:
        return {'ok': False, 'text': '', 'mode': cfg.get('mode'),
                'error': '没说想让它怎么打', 'stats': {}}
    if not cfg.get('enabled'):
        return {'ok': False, 'text': '', 'mode': cfg.get('mode'),
                'error': 'combo_author.json 里 enabled=false', 'stats': {}}

    mode = str(cfg.get('mode') or 'mock').lower()
    ctx = context(pack_key, deck, idea=idea, cfg=cfg, guide=guide)
    stats = {'cards': ctx['n_cards'], 'slots': ctx['n_slots'],
             'samples': len(ctx['samples']), 'pack': pack_key}

    if mode == 'mock':
        return {'ok': True, 'text': _mock(intent, ctx, pack_key, deck), 'mode': 'mock',
                'error': '', 'stats': stats}

    msgs = build_messages(intent, ctx)
    to = float(timeout or cfg.get('timeout_sec') or 120)
    try:
        if mode == 'ollama':
            # 本地模型没有 chat 模板时 system 会被丢，所以合并成一段
            big = msgs[0]['content'] + '\n\n' + msgs[1]['content']
            r = _post(str(cfg['endpoint']),
                      {'model': cfg.get('model'), 'prompt': big, 'stream': False,
                       'options': {'temperature': float(cfg.get('temperature') or 0.3),
                                   'num_predict': int(cfg.get('max_tokens') or 1500)}},
                      cfg.get('api_key') or '', to)
            raw = r.get('response') or ''
        else:                                   # openai 兼容
            url = str(cfg['endpoint'])
            if not url.rstrip('/').endswith('/chat/completions'):
                url = url.rstrip('/') + '/chat/completions'
            r = _post(url, {'model': cfg.get('model'), 'messages': msgs,
                            'temperature': float(cfg.get('temperature') or 0.3),
                            'max_tokens': int(cfg.get('max_tokens') or 1500)},
                      cfg.get('api_key') or '', to)
            raw = (((r.get('choices') or [{}])[0].get('message') or {})
                   .get('content') or '')
    except urllib.error.HTTPError as ex:
        body = ''
        try:
            body = ex.read().decode('utf-8', 'replace')[:200]
        except Exception:               # noqa: BLE001
            pass
        return {'ok': False, 'text': '', 'mode': mode,
                'error': 'HTTP %s %s' % (ex.code, body), 'stats': stats}
    except urllib.error.URLError as ex:
        return {'ok': False, 'text': '', 'mode': mode,
                'error': '连不上 %s（%s）—— 模型起了吗？'
                         % (cfg.get('endpoint'), getattr(ex, 'reason', ex)),
                'stats': stats}
    except Exception as ex:             # noqa: BLE001
        return {'ok': False, 'text': '', 'mode': mode,
                'error': '%s: %s' % (type(ex).__name__, ex), 'stats': stats}

    text = _clean(raw)
    if not text:
        return {'ok': False, 'text': '', 'mode': mode,
                'error': '模型返回空内容', 'stats': stats}
    return {'ok': True, 'text': text, 'mode': mode, 'error': '', 'stats': stats}


def ping(cfg=None, timeout=12):
    """最小连通性测试。界面「🔌 测试」按钮用。

    mock 永远 ok（它不联网，不需要测）；真后端发一个只要 2 个字的请求，
    比让用户等 120s 才发现 endpoint 写错好得多。
    """
    cfg = cfg or load_cfg()
    mode = str(cfg.get('mode') or 'mock').lower()
    if mode == 'mock':
        return {'ok': True, 'ms': 0, 'mode': 'mock',
                'error': '', 'hint': 'mock 不联网，链路本来就通'}
    t0 = time.time()
    try:
        if mode == 'ollama':
            r = _post(str(cfg['endpoint']),
                      {'model': cfg.get('model'), 'prompt': '只回复：OK',
                       'stream': False, 'options': {'num_predict': 8}},
                      cfg.get('api_key') or '', timeout)
            got = (r.get('response') or '').strip()
        else:
            url = str(cfg['endpoint'])
            if not url.rstrip('/').endswith('/chat/completions'):
                url = url.rstrip('/') + '/chat/completions'
            r = _post(url, {'model': cfg.get('model'),
                            'messages': [{'role': 'user', 'content': '只回复：OK'}],
                            'max_tokens': 8},
                      cfg.get('api_key') or '', timeout)
            got = (((r.get('choices') or [{}])[0].get('message') or {})
                   .get('content') or '').strip()
    except urllib.error.HTTPError as ex:
        return {'ok': False, 'ms': int((time.time() - t0) * 1000), 'mode': mode,
                'error': 'HTTP %s（模型名写对了吗？端点对吗？）' % ex.code, 'hint': ''}
    except urllib.error.URLError as ex:
        return {'ok': False, 'ms': int((time.time() - t0) * 1000), 'mode': mode,
                'error': '连不上（%s）' % getattr(ex, 'reason', ex),
                'hint': '模型没起？端口不对？ollama 默认 11434'}
    except Exception as ex:             # noqa: BLE001
        return {'ok': False, 'ms': int((time.time() - t0) * 1000), 'mode': mode,
                'error': '%s: %s' % (type(ex).__name__, ex), 'hint': ''}
    return {'ok': True, 'ms': int((time.time() - t0) * 1000), 'mode': mode,
            'error': '', 'hint': '回了：%s' % (got[:20] or '（空但通）')}


def generate_async(intent, pack_key='', done=None, deck=None, idea='', cfg=None,
                   guide=''):
    """后台线程跑 generate，结果回调 done(result)。

    🔴 回调在**子线程**里执行。tk 界面必须把它塞进 queue，主线程 after()
       轮询再碰控件（手册 §5.4：后台只能塞 queue）。
    """
    def _run():
        try:
            r = generate(intent, pack_key, deck=deck, idea=idea, cfg=cfg,
                         guide=guide)
        except Exception as ex:         # noqa: BLE001
            r = {'ok': False, 'text': '', 'mode': '', 'stats': {},
                 'error': '%s: %s' % (type(ex).__name__, ex)}
        if done:
            try:
                done(r)
            except Exception:           # noqa: BLE001
                pass

    t = threading.Thread(target=_run, name='combo-author', daemon=True)
    t.start()
    return t


def preview(pack_key='', deck=None, idea='', cfg=None):
    """界面用：模型会看到什么（不联网）。"""
    ctx = context(pack_key, deck, idea=idea, cfg=cfg or load_cfg())
    return {'cards': ctx['n_cards'], 'samples': len(ctx['samples']),
            'scripts': ctx['n_scripts'],
            'deck_head': (ctx['deck_text'] or '').splitlines()[:6],
            'sample_head': (ctx['samples'] or [''])[0].splitlines()[:4]}


# ══════════════════════════════════════════════════════════════════
# C 方向：联网抓公开资料 + 批量生成基础 combo
# ══════════════════════════════════════════════════════════════════
# 🔴 全网搜索（2026-11-03 起）：不再只抓 yugipedia，改走 Bing 的网页搜索
#    （无需 API key，国内可达），按关键词全网搜，取结果标题 + 摘要。
#    这样「代行天使」「六武众」这些没有独立 yugipedia 攻略页的也能搜到
#    中文社区/博客的卡组打法。
_BING_SEARCH = 'https://www.bing.com/search'
_BING_UA = ('Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 '
            '(KHTML, like Gecko) Chrome/124.0 Safari/537.36')


def _web_search(query, timeout=12, limit=3):
    """全网搜一个关键词，返回 [(标题, 摘要, url), ...]。失败返回 []。"""
    from html import unescape
    q = query.strip()
    if not q:
        return []
    # 🔴 Bing 无 cookie 时中文分词很差，会把「游戏王」拆成「游戏」去匹配
    #    在线小游戏站。把用户填的本家名/卡组名用引号包起来强制短语匹配，
    #    让 Bing 别乱拆词。
    url = (_BING_SEARCH + '?' + urllib.parse.urlencode(
        {'q': q, 'setlang': 'zh-hans', 'mkt': 'zh-CN'}))
    req = urllib.request.Request(url)
    req.add_header('User-Agent', _BING_UA)
    req.add_header('Accept-Language', 'zh-CN,zh;q=0.9')
    try:
        opener = urllib.request.build_opener(_NO_PROXY)
        with opener.open(req, timeout=timeout) as r:
            page = r.read().decode('utf-8', 'replace')
    except Exception:                       # noqa: BLE001
        return []
    out = []
    # Bing 结果：<li class="b_algo"><h2><a href="...">标题</a></h2> ... <p>摘要</p>
    # 逐块解析，避免跨结果串台。
    for m in re.finditer(r'<li class="b_algo".*?</li>', page, re.S):
        blk = m.group(0)
        a = re.search(r'<h2[^>]*>\s*<a[^>]*href="([^"]+)"[^>]*>(.*?)</a>', blk, re.S)
        if not a:
            continue
        href = a.group(1)
        ttl = unescape(re.sub(r'<[^>]+>', '', a.group(2))).strip()
        snip_m = re.search(r'<p[^>]*>(.*?)</p>', blk, re.S)
        snip = unescape(re.sub(r'<[^>]+>', '', snip_m.group(1))).strip() \
            if snip_m else ''
        if not ttl:
            continue
        out.append((ttl, snip, href))
        if len(out) >= limit:
            break
    return out


def fetch_guide_from_web(queries, timeout=10, max_chars=3000):
    """全网搜公开资料，拼成一段"攻略摘要"文本（塞进 prompt 当 guide）。

    入参 queries = [关键词...]（卡组名 / 主轴卡名 / 任意搜索词）。每个关键词
    走 Bing 全网搜索，取前 3 条的标题 + 摘要，合并截断成一段攻略。

    返回 dict：
      {'ok': bool, 'text': '合并后的攻略摘要', 'hits': [命中的标题...],
       'error': '...', 'timeout_sec': n}

    🔴 绝不阻塞决策：这是**编写期**一次性动作（几十秒预算），不是对局中的事。
    🔴 抓不到（断网 / 搜索无结果）就返回 ok=False + 空 text，调用方降级
       成"不喂攻略"，绝不因此让生成失败。
    """
    queries = [q for q in (queries or []) if str(q).strip()]
    if not queries:
        return {'ok': False, 'text': '', 'hits': [], 'error': '没给关键词'}
    hits, parts = [], []
    for q in queries:
        q = str(q).strip()
        # 🔴 搜索词自动补游戏王上下文：用户可能只填「六武众」「代行天使」
        #    这类本家名。补上「游戏王 卡组」让搜索更聚焦卡组打法。
        #    已含「游戏王/OCG/YGO/决斗/卡组」就原样搜。
        if not any(k in q for k in ('游戏王', 'OCG', 'YGO', '决斗', '卡组')):
            q = '游戏王 卡组 ' + q
        try:
            rows = _web_search(q, timeout=timeout)
        except Exception:                       # noqa: BLE001
            rows = []
        if not rows:
            continue
        blk = ['【搜「%s」】' % q]
        for ttl, snip, _u in rows:
            hits.append(ttl)
            seg = '· %s' % ttl
            if snip:
                seg += '：%s' % snip
            blk.append(seg)
        parts.append('\n'.join(blk))
    if not parts:
        return {'ok': False, 'text': '', 'hits': hits,
                'error': '全网搜索没抓到任何结果（断网？关键词太偏？）'}
    text = '\n\n'.join(parts)[:max_chars * 2]
    return {'ok': True, 'text': text, 'hits': hits, 'error': ''}


# 基础 combo 的意图模板：批量生成时对每个模板跑一次。
# 模型会拿到「意图 + 卡组 + 已有剧本」，写出不重复的基础展开。
BATCH_INTENTS = [
    '先手第一回合的基础展开（通招谁、检索谁、铺出什么场）',
    '后手解场：面对对手摆好的场怎么破局',
    '起手抽滤/检索链：最快把手里的关键件凑齐',
    '出终端：凑素材做出本家终端（同调/超量/连接）',
]


def batch_generate(pack_key='', deck=None, idea='', cfg=None, intents=None,
                   guide='', timeout=None):
    """对一组意图逐个 generate，返回 [{result}, ...]。

    deck 可以是 .ydk 路径（任意卡组，不限于当前包）。intents 缺省用 BATCH_INTENTS。
    每个 result 形如 generate() 的返回值（含 ok/text/mode/error/stats）。
    """
    cfg = cfg or load_cfg()
    intents = intents or BATCH_INTENTS
    out = []
    for it in intents:
        r = generate(it, pack_key, deck=deck, idea=idea, cfg=cfg,
                     timeout=timeout, guide=guide)
        out.append(r)
    return out


def batch_generate_async(pack_key='', done=None, deck=None, idea='', cfg=None,
                         intents=None, guide=''):
    """后台线程跑 batch_generate，结果回调 done([result, ...])。"""
    def _run():
        try:
            r = batch_generate(pack_key, deck=deck, idea=idea, cfg=cfg,
                               intents=intents, guide=guide)
        except Exception as ex:                         # noqa: BLE001
            r = [{'ok': False, 'text': '', 'mode': '', 'stats': {},
                  'error': '%s: %s' % (type(ex).__name__, ex)}]
        if done:
            try:
                done(r)
            except Exception:                           # noqa: BLE001
                pass

    t = threading.Thread(target=_run, name='combo-batch', daemon=True)
    t.start()
    return t


def selfcheck():
    """离线自检：语法/配置/渲染/端点拼装。不联网。"""
    ok = fail = 0

    def ck(tag, got, want):
        nonlocal ok, fail
        if got == want:
            ok += 1
        else:
            fail += 1
            print('  ✗ %s  期望 %r 得到 %r' % (tag, want, got))

    d = load_cfg()
    ck('mode 在允许集合内', d['mode'] in ('mock', 'ollama', 'openai'), True)
    ck('默认超时够长', d['timeout_sec'] >= 30, True)

    # 动作词映射：ACT_LABEL 里除 Repos 外都必须有中文写法
    try:
        import combo_spec as CS
        missing = [a for a in CS.ACT_LABEL if _act_word(a) is None]
        ck('无中文写法的动作只剩 Repos', missing, ['Repos'])
    except Exception as ex:             # noqa: BLE001
        print('  ! 跳过 ACT_LABEL 对照：%s' % ex)

    # 渲染：一本最小剧本必须能渲染出「按顺序做」
    t, _w = render_nl({'name': 'x', 'when': {'turn': 'me'},
                       'steps': [{'act': 'Summon', 'card': 0}]})
    ck('渲染含按顺序做', '按顺序做：' in t, True)
    ck('渲染含动作词', '通常召唤' in t, True)

    # 清理：围栏 + 开场白
    ck('剥围栏', _clean('```text\n剧本名：a\n按顺序做：\n```'), '剧本名：a\n按顺序做：')
    ck('剥开场白', _clean('好的，这是剧本：\n剧本名：b'), '剧本名：b')

    print('自检：%d 通过 / %d 失败' % (ok, fail))
    return fail == 0


if __name__ == '__main__':
    import sys
    sys.stdout.reconfigure(encoding='utf-8')
    if len(sys.argv) > 1 and sys.argv[1] == 'preview':
        pk = sys.argv[2] if len(sys.argv) > 2 else 'meta_beat'
        p = preview(pk)
        print('包=%s  卡=%d 张  已有剧本=%d 本' % (pk, p['cards'], p['scripts']))
        print('--- 卡组前几行 ---')
        for ln in p['deck_head']:
            print(' ', ln.replace('\n', ' '))
        print('--- 范例前几行 ---')
        for ln in p['sample_head']:
            print(' ', ln)
    elif len(sys.argv) > 1 and sys.argv[1] == 'gen':
        pk = sys.argv[2] if len(sys.argv) > 2 else 'meta_beat'
        it = sys.argv[3] if len(sys.argv) > 3 else '先手铺开'
        r = generate(it, pk)
        print('ok=%s mode=%s err=%s' % (r['ok'], r['mode'], r['error']))
        print(r['text'])
    else:
        selfcheck()
