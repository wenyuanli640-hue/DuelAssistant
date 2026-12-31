# -*- coding: utf-8 -*-
"""card_author.py —— 让大模型把「这张卡是什么」编译成「这张卡怎么用」。

## 为什么单独一个模块

`combo_author.py` 解决的是「这套牌怎么展开」；这里解决的是「这张卡在这套牌里
什么时候用」。两件事的输入、输出、验收都不一样，但**共用一份连接配置**
（`combo_author.json`）—— 它们同属"编写期 LLM"，预算都是几十秒，
和对局中 700ms 的 `llm_advisor` 不是一类东西。

## 最重要的一条规矩：模型不写程序读的格式

`when` 是 DSL（`turn=me;min_opp_backrow=1`），`effects` 是
`序号:优先级:用法|序号:优先级:用法`。让模型直接写这两样，它一定会写出
看起来对、但解析器不认识的东西 —— 而这个项目的失败方式是**静默**的
（条件不认识 = 这条卡永远不发，界面上还显示"已保存"）。

所以模型只输出**意图级**字段：
    use（自然语言）+ order / priority / target / stack / no_chain
    + when_cn（**中文条件句**，交给 nl_when 翻译）
真正的 DSL 一律在本地由 `nl_when` / `kb_build` 生成。翻译不了的句子会变成
`warns` 显示给用户，不会被悄悄吞掉。

## 三档后端（和 combo_author 一致）
mock   —— 不联网，按卡面关键词拼一份**字段合法**的草稿，用来验证整条链。
ollama —— 本地模型 `/api/generate`。
openai —— 任何 OpenAI 兼容端点（DeepSeek / vLLM / LM Studio …）。
"""
import json
import os
import re
import socket
import sys
import threading
import urllib.error

import combo_author as CA
import kb_build as KB
import kb_store as S

BASE = os.path.dirname(os.path.abspath(__file__))

# 这些是 nl_when 真正认识的句式。**从 CATALOG 现取，不手抄** ——
# 手抄一份清单，等 nl_when 改了，模型照抄的就是废句式（静默失效）。
def _when_examples():
    """[(标签, 能单独用的例子)]。

    🔴 `我的回合 / 对手的回合` 这种「二选一」的展示串必须拆开取第一个：
       整串丢进解析器会把 " / 对手的回合" 判成没认出（catalog 是给人看的，
       不一定能整句解析）。提示词里只放**能跑通**的例子。
    """
    try:
        import nl_when as NW
        rows = [(l, e) for k, l, e in NW.CATALOG_NOTE
                if k != 'asceticism_consumable']
    except Exception:                   # noqa: BLE001
        rows = []
    out = []
    for label, ex in rows:
        first = ex.split(' / ')[0].strip()
        if first:
            out.append((label, first))
    return out


def _when_words():
    return '\n'.join('   - %s（例：%s）' % (l, e) for l, e in _when_examples())


_SYSTEM = '''你是游戏王单卡用法编译器。玩家给你一张卡的完整卡面文本，以及这套牌的制胜思路。
你的任务：写这张卡在**这套牌里**怎么用，并给出几个设置字段。

【绝对规则】
1. 只输出一个 JSON 对象。不要 markdown 代码块，不要解释，不要前后寒暄。
2. 只能依据【卡面文本】。卡面没写的能力不要编；拿不准就把 priority 给 50、
   when_cn 给空数组。宁可保守，也不要写一个看起来很帅但实际发不出来的用法。
3. 字段白名单（写别的会被程序丢掉）：
   use        字符串，40~120 字中文。写「什么时候发 / 什么时候别发 / 为什么」。
              **不要复述卡面效果**（玩家自己会看）。不要写「根据局势灵活使用」这种废话。
   order      "pre" | "post" | "never"
              pre  = 通招之前先发，让它在你展开前就生效（检索、场地、永续压制）
              post = 通招之后再考虑（默认，大多数卡）
              never= 不主动发，只留着应对（代价大或时机要求高的卡）
   priority   1~100 的整数。普通 50；重要 70~85；关键 90+（越大越先发）。
   target     "" | "opp_monster" | "opp_field" | "opp_st_hit"
              只在「效果必须指向对手的卡、否则根本不该发」时才填。
              opp_st_hit = 拆后场（只点对手里侧盖卡 / 表侧永续·装备·场地·永续陷阱）
   stack      "" | "no" | "yes"
              同一张卡对**同一个对象**重复施加没有增量收益时填 "no"（例：安全地带）。
   no_chain   true 只在「连锁时点也绝不发」时用（代价极大的卡）。手坑一律 false。
   when_cn    中文条件句数组，一句一个元素。只能用下面这些句式：
{when_words}
   effects    可选。数组，元素形如 {{"idx":0,"pri":90,"use":"检索"}}，idx 从 0 开始。
              拿不准就给空数组。

【输出示例】
{{"use":"对手检索或堆墓时连锁它，把这次资源断掉；先手没有压制场时也可以先摆上，逼对手不敢堆墓。","order":"post","priority":80,"target":"","stack":"","no_chain":false,"when_cn":["对手的回合"],"effects":[]}}

现在只输出 JSON。'''

_USER = '''【这套牌想怎么赢】
{idea}

【这套牌里的其他卡】（只给名字，帮你判断这张卡在牌组里的位置）
{deck}

【要编译的这张卡】
卡号：{cid}
卡名：{name}
种类：{kind}
卡面文本：
{desc}

系统自动判定：{role}（**仅供参考，不一定对**；拿不准就以卡面为准）
玩家现在的写法：{cur_use}

现在输出 JSON。'''

# 提示词里给模型看的「种类」，只用于理解，不参与写盘
_KIND_BITS = ((0x1, '怪兽'), (0x2, '魔法'), (0x4, '陷阱'),
              (0x40, '融合'), (0x80, '仪式'), (0x2000, '同调'),
              (0x800000, '超量'), (0x10000000, '连接'))


# ══════════════════════════════════════════════════════════════════
# 配置：和 combo_author 共用一份
# ══════════════════════════════════════════════════════════════════
def load_cfg():
    return CA.load_cfg()


def save_cfg(d):
    return CA.save_cfg(d)


def ping(cfg=None, timeout=12):
    return CA.ping(cfg, timeout)


# ══════════════════════════════════════════════════════════════════
# 素材
# ══════════════════════════════════════════════════════════════════
def _kind(raw):
    t = int((raw or {}).get('type') or 0)
    bits = [nm for bit, nm in _KIND_BITS if t & bit]
    if int((raw or {}).get('level') or 0):
        bits.append('%s 星' % raw.get('level'))
    if int(t & 0x1):
        bits.append('%s / %s' % (raw.get('atk'), raw.get('def')))
    return ' · '.join(bits) or '未知'


def _deck_names(pack_key, limit=40):
    """这套牌里的卡名（去重带张数）。**只给名字**：给全部效果文本会撑爆上下文，
    而判断"这张卡在牌组里的位置"只需要知道还有谁。"""
    from collections import Counter
    try:
        from combo_skills import board as B
        cids = CA._cards_of(pack_key)
    except Exception:                   # noqa: BLE001
        return ''
    cnt = Counter(cids)
    out = []
    for cid, n in cnt.most_common(limit):
        nm = B.name(cid)
        if nm and nm != str(cid):
            out.append('%s×%d' % (nm, n))
    return '、'.join(out)


def context(cid, pack_key='', idea='', cfg=None, cur_use='', pref=''):
    """拼模型要看的素材。查不到卡就返回 None（绝不编造）。"""
    info = S.card_info(cid)
    if not info:
        return None
    try:
        from combo_skills import board as B
        raw = B.card_info(int(cid)) or {}
    except Exception:                   # noqa: BLE001
        raw = {}
    deck = _deck_names(pack_key)
    # 玩家「这次」的偏好单独一段，拼在制胜思路后面，优先级高于它：
    # 让模型既看到这套牌的整体打法，又尊重玩家这一张卡的临时偏好。
    _pref = (pref or '').strip()
    _idea = (idea or '').strip() or (
        '（玩家没写。按控制/beat 的通用思路判断：'
        '不追求一波展开，优先让对手每张卡都亏。）')
    if _pref:
        _idea += '\n\n【玩家这次的偏好（优先听这个）】\n' + _pref
    return {
        'cid': int(cid), 'name': info.get('name') or str(cid),
        'desc': (info.get('desc') or '').strip(),
        'kind': _kind(raw),
        'role': '%s %s' % (info.get('role') or '未识别',
                           info.get('value') if info.get('value') is not None else ''),
        'deck': deck,
        'idea': _idea,
        'cur_use': (cur_use or '').strip() or '（还没写）',
        'n_deck': len([x for x in deck.split('、') if x]) if deck else 0,
    }


def build_messages(ctx):
    sys_p = _SYSTEM.format(when_words=_when_words())
    user_p = _USER.format(**ctx)
    return [{'role': 'system', 'content': sys_p},
            {'role': 'user', 'content': user_p}]


# ══════════════════════════════════════════════════════════════════
# 解析 / 校验
# ══════════════════════════════════════════════════════════════════
def _clean(text):
    """剥围栏 + 只留第一个 { 到最后一个 } 之间。"""
    t = (text or '').strip()
    t = re.sub(r'^```[a-zA-Z]*\s*', '', t)
    t = re.sub(r'\s*```$', '', t)
    i, j = t.find('{'), t.rfind('}')
    if i >= 0 and j > i:
        t = t[i:j + 1]
    return t.strip()


def _int_or(v, default=None):
    try:
        return int(str(v).strip())
    except (TypeError, ValueError):
        return default


def normalize(d):
    """模型 JSON → 知识库字段。返回 (fields, warns)。

    🔴 白名单式：枚举不认识就不写这一项（并记一条 warn），绝不猜。
    """
    warns = []
    f = {}

    use = re.sub(r'\s+', ' ', str(d.get('use') or '')).strip()
    if len(use) > 220:
        use = use[:220]
        warns.append('use 太长，已截到 220 字')
    if use:
        f['use'] = use

    order = str(d.get('order') or '').strip().lower()
    if order in ('pre', 'post', 'never'):
        f['order'] = order
    elif order:
        warns.append('order=%s 不认识（只能是 pre/post/never），已忽略' % order)

    pri = _int_or(d.get('priority'))
    if pri is not None:
        f['priority'] = str(max(1, min(100, pri)))
        if pri != max(1, min(100, pri)):
            warns.append('priority=%s 超出 1~100，已夹到边界' % pri)

    tgt = str(d.get('target') or '').strip().lower()
    if tgt in ('', 'opp_monster', 'opp_field', 'opp_st_hit'):
        if tgt:
            f['target'] = tgt
    elif tgt:
        warns.append('target=%s 不认识，已忽略' % tgt)

    stack = str(d.get('stack') or '').strip().lower()
    if stack in ('no', 'yes'):
        f['stack'] = stack
    elif stack:
        warns.append('stack=%s 不认识（只能是 no/yes），已忽略' % stack)

    if 'no_chain' in d:
        v = d.get('no_chain')
        f['no_chain'] = '1' if v in (True, 1, '1', 'true', 'True', '是') else '0'

    # ---- 中文条件句 → when DSL（唯一允许写 DSL 的地方是 nl_when）----
    parts = []
    raw_conds = d.get('when_cn')
    if isinstance(raw_conds, str):
        raw_conds = [raw_conds]
    if isinstance(raw_conds, list):
        try:
            import nl_when as NW
        except Exception as ex:                         # noqa: BLE001
            NW = None
            warns.append('nl_when 载入失败（%s），条件被丢掉' % ex)
        for s in raw_conds[:6]:
            s = str(s or '').strip()
            if not s:
                continue
            if NW is None:
                break
            r = NW.translate(s, 'note')
            if r.get('unparsed'):
                warns.append('条件没认出：%s' % '、'.join(r['unparsed'])[:40])
            for p in (r.get('text') or '').replace('；', ';').split(';'):
                p = p.strip()
                if p and p not in parts:
                    parts.append(p)
    if len(parts) > 4:
        warns.append('条件给了 %d 条，只保留前 4 条（太多会让这张卡永远不发）'
                     % len(parts))
        parts = parts[:4]
    if parts:
        f['when'] = ';'.join(parts)

    # ---- effects ----
    effs = {}
    raw_eff = d.get('effects')
    if isinstance(raw_eff, list):
        for e in raw_eff[:6]:
            if not isinstance(e, dict):
                continue
            idx = _int_or(e.get('idx'))
            if idx is None or not 0 <= idx <= 5:
                warns.append('effects 里有个序号 %r 不合法，已忽略' % e.get('idx'))
                continue
            pri2 = _int_or(e.get('pri', e.get('priority')), 60)
            effs[str(idx)] = {
                'priority': max(1, min(100, pri2)),
                'use': str(e.get('use') or '').replace('|', '／')
                       .replace(':', '：')[:40],
            }
    if effs:
        f['effects'] = KB.dump_effects(effs)
    return f, warns


def parse_result(text):
    """模型原文 → (fields, warns, error)。error 非空表示整份不可用。"""
    raw = _clean(text)
    if not raw:
        return None, [], '模型返回空内容'
    try:
        d = json.loads(raw)
    except Exception as ex:                             # noqa: BLE001
        return None, [], '返回的不是合法 JSON（%s）' % ex
    if not isinstance(d, dict):
        return None, [], '返回的 JSON 不是对象'
    f, w = normalize(d)
    if not f:
        return None, w, 'JSON 里没有任何可用字段'
    return f, w, ''


# ══════════════════════════════════════════════════════════════════
# mock：按卡面关键词拼一份**字段合法**的草稿
# ══════════════════════════════════════════════════════════════════
def _mock(ctx):
    """不联网也要能验证「模型输出 → 校验 → 填表 → 保存」整条链。

    🔴 不要返回固定字符串：卡名和字段必须过得了后面的校验，否则测出来是假绿。
    """
    desc = ctx['desc']
    name = ctx['name']
    if any(k in desc for k in ('检索', '加入手卡', '加入手牌')):
        order, pri = 'pre', 82
        tail = '先手优先发它去找关键卡，别等对手把后场铺好才动。'
    elif any(k in desc for k in ('无效', '不能发动')):
        order, pri = 'post', 85
        tail = '留给对手最关键的一次发动；对方只是试探时不要先交。'
    elif any(k in desc for k in ('破坏', '送去墓地', '除外')):
        order, pri = 'post', 70
        tail = '等对手关键怪兽站住再发；能靠战斗解决就先留着。'
    elif any(k in desc for k in ('特殊召唤',)):
        order, pri = 'pre', 72
        tail = '先手有它就先铺开，但别把素材一次用光。'
    elif '陷阱' in ctx['kind']:
        order, pri = 'post', 60
        tail = '盖下去等对手先动；对方不进攻就别急着开。'
    elif '怪兽' in ctx['kind']:
        order, pri = 'post', 55
        tail = '按正常时点召唤；对手有后场时先留一手。'
    else:
        order, pri = 'post', 50
        tail = '按正常时点发；先确认它解决的是当前最疼的问题。'
    use = '%s：%s（mock 草稿，接上模型后会被真实推理替换）' % (name, tail)
    fields = {'use': use, 'order': order, 'priority': str(pri),
              'no_chain': '0'}
    if order == 'pre':
        fields['when'] = 'turn=me'
    if '破坏' in desc and '对手' in desc:
        fields['target'] = 'opp_monster'
    return fields, ['mock 模式：字段是关键词推断的，只用来验流程']


# ══════════════════════════════════════════════════════════════════
# 主入口
# ══════════════════════════════════════════════════════════════════
def compile_card(cid, pack_key='', idea='', cfg=None, timeout=None, cur_use='',
                 pref=''):
    """跑一次编译。返回 {'ok','fields','warns','raw','mode','error'}，不抛异常。"""
    cfg = cfg or load_cfg()
    ctx = context(cid, pack_key, idea=idea, cfg=cfg, cur_use=cur_use, pref=pref)
    if ctx is None:
        return {'ok': False, 'fields': {}, 'warns': [], 'raw': '',
                'mode': cfg.get('mode'), 'error': '卡库里没有卡号 %s' % cid}
    if not cfg.get('enabled'):
        return {'ok': False, 'fields': {}, 'warns': [], 'raw': '',
                'mode': cfg.get('mode'),
                'error': 'combo_author.json 里 enabled=false'}

    mode = str(cfg.get('mode') or 'mock').lower()
    if mode == 'mock':
        f, w = _mock(ctx)
        return {'ok': True, 'fields': f, 'warns': w, 'raw': '（mock）',
                'mode': 'mock', 'error': ''}

    msgs = build_messages(ctx)
    # 🔴 单卡编译的兜底超时不能用 combo 的 120s：写一张卡不该要两分钟。
    #    3B 小模型本地出 JSON 顶多十几秒；云端也快。真卡住就该早点报错，
    #    而不是让用户盯着「读取中」干等几分钟再关窗。
    to = float(timeout or cfg.get('card_timeout_sec') or cfg.get('timeout_sec') or 45)
    mt = int(cfg.get('card_max_tokens') or 700)
    try:
        if mode == 'ollama':
            big = msgs[0]['content'] + '\n\n' + msgs[1]['content']
            r = CA._post(str(cfg['endpoint']),
                         {'model': cfg.get('model'), 'prompt': big,
                          'stream': False,
                          'options': {'temperature': float(cfg.get('card_temperature') or 0.2),
                                      'num_predict': mt}},
                         cfg.get('api_key') or '', to)
            raw = r.get('response') or ''
        else:                                   # openai 兼容
            url = str(cfg['endpoint'])
            if not url.rstrip('/').endswith('/chat/completions'):
                url = url.rstrip('/') + '/chat/completions'
            r = CA._post(url, {'model': cfg.get('model'), 'messages': msgs,
                               'temperature': float(cfg.get('card_temperature') or 0.2),
                               'max_tokens': mt},
                         cfg.get('api_key') or '', to)
            raw = (((r.get('choices') or [{}])[0].get('message') or {})
                   .get('content') or '')
    except urllib.error.HTTPError as ex:
        body = ''
        try:
            body = ex.read().decode('utf-8', 'replace')[:200]
        except Exception:                               # noqa: BLE001
            pass
        return {'ok': False, 'fields': {}, 'warns': [], 'raw': '',
                'mode': mode, 'error': 'HTTP %s %s' % (ex.code, body)}
    except urllib.error.URLError as ex:
        return {'ok': False, 'fields': {}, 'warns': [], 'raw': '', 'mode': mode,
                'error': '连不上 %s（%s）—— 模型起了吗？'
                         % (cfg.get('endpoint'), getattr(ex, 'reason', ex))}
    except (TimeoutError, socket.timeout):
        return {'ok': False, 'fields': {}, 'warns': [], 'raw': '', 'mode': mode,
                'error': '连不上 %s（超时）—— 模型起了吗？端口填对了吗？'
                         % cfg.get('endpoint')}
    except Exception as ex:                             # noqa: BLE001
        return {'ok': False, 'fields': {}, 'warns': [], 'raw': '', 'mode': mode,
                'error': '%s: %s' % (type(ex).__name__, ex)}

    f, w, err = parse_result(raw)
    if err:
        return {'ok': False, 'fields': {}, 'warns': w, 'raw': raw,
                'mode': mode, 'error': err}
    return {'ok': True, 'fields': f, 'warns': w, 'raw': raw,
            'mode': mode, 'error': ''}


def compile_async(cid, pack_key='', done=None, idea='', cfg=None, cur_use='',
                  pref=''):
    """后台线程跑，回调在**子线程**里执行 —— 界面必须走 queue + after 轮询。"""
    def _run():
        try:
            r = compile_card(cid, pack_key, idea=idea, cfg=cfg, cur_use=cur_use,
                             pref=pref)
        except Exception as ex:                         # noqa: BLE001
            r = {'ok': False, 'fields': {}, 'warns': [], 'raw': '',
                 'mode': '', 'error': '%s: %s' % (type(ex).__name__, ex)}
        if done:
            try:
                done(r)
            except Exception:                           # noqa: BLE001
                pass

    t = threading.Thread(target=_run, name='card-author', daemon=True)
    t.start()
    return t


# ══════════════════════════════════════════════════════════════════
# 离线自检 / 手动试跑
# ══════════════════════════════════════════════════════════════════
DEMO_JSON = '''{"use":"对手检索或堆墓时连锁它，把这次资源断掉；先手没有压制场时也可以先摆上，逼对手不敢堆墓。","order":"post","priority":80,"target":"","stack":"","no_chain":false,"when_cn":["对手的回合","对手从墓地发动"],"effects":[]}'''


def selfcheck():
    ok = fail = 0

    def ck(cond, msg):
        nonlocal ok, fail
        if cond:
            ok += 1
            print('  ok   ' + msg)
        else:
            fail += 1
            print('  FAIL ' + msg)

    print('=== 1. 提示词 ===')
    sys_p = _SYSTEM.format(when_words=_when_words())
    ck('JSON' in sys_p, '提示词明确要求 JSON')
    ck('when_cn' in sys_p, '条件走中文（when_cn），不让模型写 DSL')
    ck('{when_words}' not in sys_p, '句式清单已展开（不是原始占位符）')

    print('=== 2. 校验 ===')
    f, w, e = parse_result(DEMO_JSON)
    ck(e == '', '示例 JSON 能解析')
    ck(f and f.get('when') == 'turn=opp;opp_act_from=grave',
       '中文条件翻成 DSL：%s' % (f or {}).get('when'))
    ck((f or {}).get('priority') == '80', '优先级')

    print('=== 3. 坏输入 ===')
    f2, w2, e2 = parse_result('```json\n{"use":"x","order":"NormalSummon"}\n```')
    ck(e2 == '' and 'order' not in (f2 or {}), '围栏能剥掉；非法 order 被丢掉')
    ck(any('order' in x for x in w2), '并且留下 warning（不静默）')
    ck(parse_result('不是 json')[2] != '', '非 JSON 明确报错')

    print('=== 4. mock 字段合法 ===')
    cids = CA._cards_of('meta_beat')[:8]
    good = 0
    for cid in cids:
        r = compile_card(cid, 'meta_beat')
        if not r['ok']:
            continue
        ff = r['fields']
        if (ff.get('order') in ('pre', 'post', 'never')
                and ff.get('use') and ff.get('priority')):
            good += 1
    ck(good >= min(4, len(cids)), '卡组里抽 %d 张，mock 都给出合法字段（%d）'
       % (min(8, len(cids)), good))

    print('\n%d 通过 / %d 失败' % (ok, fail))
    return 1 if fail else 0


def main(argv):
    if len(argv) >= 2 and argv[1] in ('--demo', 'demo'):
        cid = argv[2] if len(argv) > 2 else '71564252'
        ctx = context(cid, 'meta_beat')
        if not ctx:
            print('卡库里没有卡号 %s' % cid)
            return 1
        msgs = build_messages(ctx)
        print('--- system ---\n%s' % msgs[0]['content'])
        print('\n--- user ---\n%s' % msgs[1]['content'])
        return 0
    return selfcheck()


if __name__ == '__main__':
    sys.stdout.reconfigure(encoding='utf-8')
    raise SystemExit(main(sys.argv))
