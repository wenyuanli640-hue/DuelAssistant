# -*- coding: utf-8 -*-
"""LLM 决策参考（LLMAdvisor）—— 只在**同类候选打平**时问一句，随时可降级。

## 它是什么 / 不是什么

不是"让 LLM 打牌"。是：规则层已经把动作算好了、闸门也过完了，只在
**「这一类里有 2 个以上都说得过去」** 的那一刻，问一句"这手挑哪个"。

    rules.py 算出候选 → 闸门过滤 → 【这里问一句】→ 执行

所以：

* LLM **生不出原子动作** —— 候选全是规则层给的，它只能挑编号（白名单）。
* LLM **推翻不了闸门** —— 闸门在 choose_idle 的更外层，选完照样要过。
* LLM **阻塞不了对局** —— 拿不到结果立刻返回 None，规则层照原样走。

## 为什么不是"每个决策都问"

`llm_coach.py` 那条铁律还在：一局 1973 个决策 × 1.5s = 8 分钟/盘，
所以**教练永远只离线**。这里能进在线，靠的是三条硬约束：

1. 只在**同类多候选**时问（单候选直接返回，连函数都不进）
2. 每回合**等待预算**（`wait_budget_ms` 毫秒），超了纯异步、绝不加时
3. 结果进了缓存（同局面同候选 ⇒ 0 延迟）

实测触发率约 **2~3 次/回合**，每局多花的墙钟时间 < 3 秒。

## 三档后端

| mode | 用途 | 说明 |
|---|---|---|
| `mock` | 验证管线 | 不联网，直接返回规则层第一候选（confidence 0.9）。§10 Day1 就是这个 |
| `ollama` | 本地小模型 | POST /api/generate，`format: json` 强制结构化 |
| `openai` | 云端 API | 任何 OpenAI 兼容端点（DeepSeek / vLLM / LM Studio…）|

## 配置

`advisor.json`（项目根目录，缺省即全部关闭）。**改完不用重启** —— 每次
`hint()` 会检查 mtime，变了就重载（只影响下一步决策，不回改已发生的事）。

## 与规范的对应

原始规范是 C# 的（TriggerDetector / PayloadBuilder / AsyncPrefetcher /
ResponseValidator / AdvisorFallback / policy.yaml）。本文件按同样的分层实现，
两处**有意偏离**，理由写在对应函数里：

* `combo_id` → `choice_id`（我们这里的"选项"是同类候选动作，不是 combo 编号；
  详见 `hint()` 的 docstring）
* 异步预取 → 「首次等待 + 后台续跑」（引擎是同步问答，没有真正的 phase tick
  可供 60% 处插入预取；详见 `_wait()`）
"""
import json
import os
import hashlib
import threading
import time
import urllib.error
import urllib.request
from collections import OrderedDict
from contextvars import ContextVar

suppress_hints = ContextVar('suppress_tactical_hints', default=False)

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
CFG_FILE = os.path.join(_ROOT, 'advisor.json')

# ── 默认配置（advisor.json 不存在时全用它 = 关闭）──────────────────────
DEFAULTS = {
    '_读我': 'LLM 决策参考。enabled=false 时本模块完全不介入（零开销、零联网）。'
            'mode=mock 可先验证管线是否通，再换成 ollama / openai。',
    'enabled': False,
    'mode': 'mock',
    'endpoint': 'http://localhost:11434/api/generate',
    'model': 'qwen2.5:7b',
    'api_key': '',
    'timeout_sec': 3.0,
    'temperature': 0.2,
    'max_tokens': 300,
    'wait_budget_ms': 1500,  # 每回合"停下来等结果"的总毫秒预算（含双方）；0=纯异步
    'wait_ms': 700,          # 单次最多等多久
    'cache': {'enabled': True, 'ttl_turns': 1, 'turn_bucket_size': 2},
    'validation': {'min_confidence': 0.6, 'whitelist_strict': True},
    'triggers': {
        'min_candidates': 2,      # 同类候选 ≥2 才问（规范 §11 single_combo_no_call）
        'multi_choice': True,     # 候选里存在"打点/价值接近"的两张
        'enemy_turn': True,       # 对手回合的干扰决策
        'near_tie_ratio': 0.85,   # 次优/最优 ≥ 这个比例 ⇒ 视为打平
    },
    'logging': {'record_every_call': True, 'record_rule_vs_llm': True},
    # 留空 = 用内置 PROMPT。想自己调提示词就在这里写，**必须**保留
    # {payload} / {n} / {min_conf} 三个占位符；写坏了会自动退回内置版本
    # （不会因为一个漏写的花括号让整个功能失效）。
    'prompt': '',
}

_lock = threading.RLock()
_cfg = None
_cfg_mtime = None
_cache = OrderedDict()          # key -> {'resp': dict, 'turn': int}
_inflight = {}                  # key -> {'t0': float, 'resp': dict|None, 'err': str|None}
_wait_left = {}                 # turn -> 剩余等待配额
_stats = {'calls': 0, 'hits': 0, 'accepted': 0, 'rejected': 0,
          'timeout': 0, 'errors': 0, 'asked': 0, 'waited_ms': 0}
_rej_why = {}
_last_reason = None

PROMPT = """你是游戏王 AI 的策略顾问。只输出 JSON，不要任何解释。

【局面】
{payload}

【任务】
从 candidates 里挑一个最合适的。**只能**从 candidates 里挑，共 {n} 个。

【输出格式】
{{
  "choice": "candidates 里的 id",
  "fallback": "次选 id 或 null",
  "confidence": 0.0,
  "reason": "中文，不超过 30 字",
  "intent_prediction": {{"enemy_intent": "一句话", "threat_level": 0.0}}
}}

【规则】
1. choice 必须逐字等于某个候选的 id
2. 判断没把握就给低 confidence（< {min_conf} 会被丢弃，这很正常，不丢人）
3. reason 说清"为什么这张比别的强"，不要复述局面
"""


# ══════════════════════════════════════════════════════════════════
# 配置
# ══════════════════════════════════════════════════════════════════
def _merge(dst, src):
    out = dict(dst)
    for k, v in (src or {}).items():
        if isinstance(v, dict) and isinstance(out.get(k), dict):
            out[k] = _merge(out[k], v)
        else:
            out[k] = v
    return out


def load(force=False):
    """读 advisor.json。文件 mtime 变了就重载（改配置不用重启）。"""
    global _cfg, _cfg_mtime
    with _lock:
        try:
            mt = os.path.getmtime(CFG_FILE)
        except OSError:
            mt = None
        if not force and _cfg is not None and mt == _cfg_mtime:
            return _cfg
        raw = {}
        if mt is not None:
            try:
                with open(CFG_FILE, 'r', encoding='utf-8') as f:
                    raw = json.load(f)
            except Exception:
                raw = {}
        _cfg = _merge(DEFAULTS, raw)
        # 🔴 2026-11-04：密钥优先从环境变量读，且只在内存里带，不落盘。
        _env = ''
        for _n in ('YGO_LLM_API_KEY', 'DEEPSEEK_API_KEY', 'OPENAI_API_KEY'):
            _env = str(os.environ.get(_n) or '').strip()
            if _env:
                break
        if _env:
            _cfg['api_key'] = _env
            _cfg['_key_from_env'] = True
        _cfg_mtime = mt
        return _cfg


def save(cfg):
    """写回 advisor.json（保留未知键，按当前文件为基底）。"""
    base = {}
    try:
        with open(CFG_FILE, 'r', encoding='utf-8') as f:
            base = json.load(f) or {}
    except Exception:
        base = {}
    base.update(cfg or {})
    # 🔴 环境变量提供的密钥不写回 advisor.json；界面用的临时标记也不写。
    base.pop('_key_from_env', None)
    _env = ''
    for _n in ('YGO_LLM_API_KEY', 'DEEPSEEK_API_KEY', 'OPENAI_API_KEY'):
        _env = str(os.environ.get(_n) or '').strip()
        if _env:
            break
    if _env and base.get('api_key') == _env:
        base['api_key'] = ''
    tmp = CFG_FILE + '.tmp'
    with open(tmp, 'w', encoding='utf-8') as f:
        json.dump(base, f, ensure_ascii=False, indent=2)
    os.replace(tmp, CFG_FILE)
    load(force=True)


def enabled():
    """总闸：`YGO_LLM_ADVISOR=0` 一票否决，否则看 advisor.json 的 enabled。"""
    try:
        from combo_skills import tuning as TU
        if not TU.flag('YGO_LLM_ADVISOR'):
            return False
    except Exception:
        pass
    try:
        return bool(load().get('enabled'))
    except Exception:
        return False


def mode():
    try:
        return str(load().get('mode') or 'mock')
    except Exception:
        return 'mock'


# ══════════════════════════════════════════════════════════════════
# ① 触发检测
# ══════════════════════════════════════════════════════════════════
def should_call(kind, cands, state):
    """该不该问。返回触发原因字符串，None = 不问。

    规范的 6 条触发条件里，有 4 条在我们这儿没有对应物（`entry_ok` 列表、
    `rule_confidence`、`pendingNegate` 的 0.4~0.6 灰区、`aggressionAmbiguous`），
    因为我们的规则层**不输出置信度**（它是一串 if-else，不是打分模型）。
    硬造一个 confidence 出来只会是自欺欺人。

    所以真正落地的是能直接观测的两条：
      · `multi_choice`  同类候选 ≥2，且其中至少两个"看起来差不多"
      · `enemy_turn`    对手回合的决策（干扰/留康的取舍）
    """
    cfg = load()
    trg = cfg.get('triggers') or {}
    if len(cands) < int(trg.get('min_candidates') or 2):
        return None

    # 打平判据：候选按规则层给的 order 排好，看前两名是否"接近"。
    # 不接近说明规则层很有把握，没必要问。
    if trg.get('multi_choice', True):
        a, b = _near_tie(cands, float(trg.get('near_tie_ratio') or 0.85))
        if a:
            return 'multi_choice'

    # 对手回合：任何一次都没被问过、且有 2 个以上选项
    if trg.get('enemy_turn', True):
        try:
            if int((state or {}).get('turnPlayer', -1)) != int((state or {}).get('mySeat', 0)):
                return 'enemy_turn'
        except (TypeError, ValueError):
            pass
    return None


def _near_tie(cands, ratio):
    """前两个候选是不是"差不多"。差值来自 `_score` 字段（由调用方塞）。"""
    try:
        s = [float(c.get('score')) for c in cands[:3] if c.get('score') is not None]
    except (TypeError, ValueError):
        s = []
    if len(s) >= 2 and s[0] > 0:
        return (s[1] / s[0] >= ratio), (s[1], s[0])
    # 没有分数可比（比如通招候选只有打点）：至少要有 2 个才算多选
    return (len(cands) >= 2), (0, 0)


# ══════════════════════════════════════════════════════════════════
# ② 输入打包
# ══════════════════════════════════════════════════════════════════
_PHASES = {0x01: '抽卡', 0x02: '准备', 0x04: '主要1', 0x08: '战斗',
           0x10: '主要2', 0x20: '结束'}


def _tags(cid):
    try:
        from combo_skills import card_roles as R
        t = R.tags_of(int(cid)) or ()
        return [x for x in sorted(t) if x not in ('backrow',)][:4]
    except Exception:
        return []


def card_line(cid):
    """一张卡压成一行：名字(攻/守·星)[标签]。卡库查不到就给 `?`。

    公开是因为 tactics 也要用同一套写法拼候选说明 —— 两边格式不一致的话
    模型会拿"雷王(1900/800)"和"雷王"当成两张卡。
    """
    try:
        from combo_skills import board as B
        nm = B.name(int(cid)) or '?'
        if not B.is_monster(int(cid)):
            tg = _tags(cid)
            return '%s[%s]' % (nm, ','.join(tg) if tg else '魔陷')
        lv = B.level(int(cid))
        return '%s(%s/%s%s)' % (nm, B.atk(int(cid)), B.defence(int(cid)),
                                '·%s星' % lv if lv else '')
    except Exception:
        return '?'


_card = card_line          # 内部旧名，保持兼容


def _pos_label(pos, faceup=None):
    try:
        p = int(pos)
    except (TypeError, ValueError):
        return ''
    if not (p & 0x1):
        return '守'
    return '攻'


def snapshot(state, cands, kind, reason):
    """压缩快照。目标是 <800 token：够模型判断，又不至于拖慢本地小模型。"""
    st = state or {}
    me = 'p0'
    op = 'p1'
    try:
        seat = int(st.get('mySeat') or 0)
        me, op = ('p%d' % seat), ('p%d' % (1 - seat))
    except (TypeError, ValueError):
        pass
    m = st.get(me) or {}
    o = st.get(op) or {}
    lp = st.get('lp') or {}

    def _z(seq_list):
        return ['%s:%s' % (i, _card(c)) for i, c in enumerate(seq_list or []) if c]

    snap = {
        'turn': st.get('turn'),
        'phase': _PHASES.get(st.get('phase'), st.get('phase')),
        'side': '自己回合' if reason != 'enemy_turn' else '对手回合',
        'lp': {'自己': lp.get(me), '对手': lp.get(op)},
        '手卡': [_card(c) for c in (m.get('hand') or [])][:8],
        '自己场上': _z(m.get('mzone')),
        '自己后场': _z(m.get('szone')),
        '对手场上': _z(o.get('mzone')),
        '对手后场': _z(o.get('szone')),
        '对手盖牌数': len([c for c in (o.get('szone') or []) if not c]),
        '墓地数': {'自己': len(m.get('grave') or []),
                   '对手': len(o.get('grave') or [])},
    }
    try:
        from combo_skills import tactics as T
        la = getattr(T, '_LAST_ACT', None) or {}
        if la.get('cid'):
            snap['上一步'] = '%s(%s)' % (_card(la['cid']), la.get('where'))
    except Exception:
        pass
    snap['candidates'] = [dict(id=c['id'], what=c.get('what'),
                               why=c.get('why'))
                          for c in cands]
    snap['reason'] = reason
    return snap


# ══════════════════════════════════════════════════════════════════
# ③ 异步请求 + 缓存
# ══════════════════════════════════════════════════════════════════
def _key(kind, cands, state):
    cfg = load()
    tb = int((cfg.get('cache') or {}).get('turn_bucket_size') or 2)
    try:
        turn = int((state or {}).get('turn') or 0)
    except (TypeError, ValueError):
        turn = 0
    st = state or {}
    raw = '|'.join([
        kind,
        str((turn // max(tb, 1))),
        ','.join(str(c.get('id')) for c in cands),
        ','.join(str(x) for x in (st.get('p0', {}).get('hand') or [])),
        ','.join(str(x) for x in (st.get('p0', {}).get('mzone') or [])),
        ','.join(str(x) for x in (st.get('p1', {}).get('mzone') or [])),
        ','.join(str(x) for x in (st.get('p1', {}).get('szone') or [])),
    ])
    return hashlib.md5(raw.encode('utf-8', 'ignore')).hexdigest()[:16]


def _cache_get(key):
    cfg = load()
    if not (cfg.get('cache') or {}).get('enabled', True):
        return None
    with _lock:
        it = _cache.get(key)
        if not it:
            return None
        _stats['hits'] += 1
        return it['resp']


def _cache_put(key, resp):
    cfg = load()
    if not (cfg.get('cache') or {}).get('enabled', True):
        return
    ttl = int((cfg.get('cache') or {}).get('ttl_turns') or 1)
    with _lock:
        _cache[key] = {'resp': resp, 'turn': int((resp or {}).get('_turn') or 0)}
        while len(_cache) > 256:
            _cache.popitem(last=False)
        # ttl 用简单容量控制替代时间控制：turn 已经进了 key，跨回合自然不同 key


def _ask_async(key, prompt, mock_cands=None):
    """发起后台请求。同一 key 不重复发（单飞）。"""
    with _lock:
        if key in _inflight:
            return
        ev = threading.Event()
        _inflight[key] = {'t0': time.time(), 'resp': None, 'err': None,
                          'th': None, 'ev': ev}
        _stats['asked'] += 1

    def run():
        try:
            txt = _call(prompt, mock_cands)
            obj = _parse(txt)
            with _lock:
                it = _inflight.get(key)
                if it is not None:          # 新局开过 → 这条已经不在表里了
                    it['resp'] = obj
        except Exception as ex:                      # noqa: BLE001
            with _lock:
                it = _inflight.get(key)
                if it is not None:
                    it['err'] = '%s' % ex
                _stats['errors'] += 1
        finally:
            with _lock:
                it = _inflight.get(key)
                ev2 = it.get('ev') if it else None
            if ev2 is not None:
                ev2.set()                   # 唤醒 _wait，不用轮询

    t = threading.Thread(target=run, name='llm-adv-%s' % key[:6], daemon=True)
    with _lock:
        # 记下线程句柄：`_take` 要靠它区分「还在跑」和「跑完了但返回 None」
        _inflight[key]['th'] = t
    t.start()


def _wait(key, budget_ms):
    """最多等 budget_ms。真到点就放弃 —— 线程继续跑，下次同 key 直接命中。

    🔴 用 `Event.wait()` 而不是 `sleep` 轮询：轮询要选一个"够短不浪费、
       够长不占 CPU"的间隔（第一版取 10ms），于是**每次提问固定多花
       10ms**。1638 次/300 局 ⇒ 白等 16 秒，占对局总时长的 4.5% ——
       足够把胜率搅出十几个百分点的噪声。Event 是精确唤醒，
       mock/快模型下开销接近 0。

    ⚠️ 与规范 §3 的「异步预取」有意偏离：规范假设有 phase 进度回调，能在
       60% 处提前发起请求。我们的引擎是**同步问答**（收到 MSG_SELECT_* 就
       必须应答），主阶段进度对我们不可观测。所以改成"第一次等一小会儿
       + 超时就纯异步"，等待总量由每回合的毫秒预算封顶。
    """
    t0 = time.time()
    with _lock:
        it = _inflight.get(key)
        if not it:
            return None
        if it['resp'] is not None or it['err']:
            return it['resp']
        ev = it.get('ev')
    if ev is None:
        return None
    ev.wait(max(0.0, budget_ms / 1000.0))
    with _lock:
        it = _inflight.get(key)
        if not it:
            return None
        if it['resp'] is not None or it['err']:
            return it['resp']
        _stats['waited_ms'] += int((time.time() - t0) * 1000)
    return None


def _take(key):
    """拿走结果（有就取，没有就 None），并清掉 in-flight 记录。

    🔴 必须区分「线程还在跑」和「线程跑完了但没结果」：前者要留着（下一
       次同 key 直接复用），后者不清掉的话这条 key 会被**永久占位** ——
       `_ask_async` 看到 key 已存在就跳过，于是这个局面从此再也发不出请求，
       每次都是 miss 且看不出原因（第一版 5/36 的 miss 里有一半是这个）。
    """
    with _lock:
        it = _inflight.get(key)
        if not it:
            return None
        if it['resp'] is None:
            th = it.get('th')
            dead = th is not None and not th.is_alive()
            if it['err'] or dead:
                _inflight.pop(key, None)
                if it['err']:
                    try:
                        from combo_skills import audit
                        audit.record('llm_err', why=str(it['err'])[:120])
                    except Exception:
                        pass
            return None
        _inflight.pop(key, None)
        return it['resp']


# ══════════════════════════════════════════════════════════════════
# ④ HTTP 后端
# ══════════════════════════════════════════════════════════════════
def _call(prompt, mock_cands=None):
    cfg = load()
    md = str(cfg.get('mode') or 'mock')
    if md == 'mock':
        return _mock_reply(mock_cands)
    if md == 'ollama':
        return _post_json(str(cfg.get('endpoint') or ''), {
            'model': cfg.get('model') or 'qwen2.5:7b',
            'prompt': prompt,
            'stream': False,
            'format': 'json',
            'options': {'temperature': float(cfg.get('temperature') or 0.2),
                        'num_predict': int(cfg.get('max_tokens') or 300)},
        }, None, float(cfg.get('timeout_sec') or 3.0)).get('response') or ''
    if md == 'openai':
        key = str(cfg.get('api_key') or '')
        body = {
            'model': cfg.get('model') or 'qwen2.5:7b',
            'messages': [{'role': 'user', 'content': prompt}],
            'temperature': float(cfg.get('temperature') or 0.2),
            'max_tokens': int(cfg.get('max_tokens') or 300),
        }
        # 🔴 端点自动补全：跟 combo_author / card_author 保持一致。
        #    用户在「AI辅助」页填 `https://api.openai.com/v1` 是最自然的写法，
        #    原来这里直接照发 ⇒ 打到 /v1 得到 404，而 combo 那边能通 ⇒
        #    同一个 key 在两个界面表现不一致，极难排查。
        url = str(cfg.get('endpoint') or '')
        if url and not url.rstrip('/').endswith('/chat/completions'):
            url = url.rstrip('/') + '/chat/completions'
        r = _post_json(url, body, key,
                       float(cfg.get('timeout_sec') or 3.0))
        try:
            return r['choices'][0]['message']['content'] or ''
        except (KeyError, IndexError, TypeError):
            raise RuntimeError('openai 返回结构不认识: %s' % str(r)[:160])
    raise RuntimeError('未知 mode: %s（应为 mock/ollama/openai）' % md)


def _post_json(url, body, key, timeout):
    if not url:
        raise RuntimeError('endpoint 为空')
    data = json.dumps(body, ensure_ascii=False).encode('utf-8')
    hdr = {'Content-Type': 'application/json'}
    if key:
        hdr['Authorization'] = 'Bearer %s' % key
    req = urllib.request.Request(url, data=data, headers=hdr, method='POST')
    with urllib.request.urlopen(req, timeout=timeout) as r:
        raw = r.read().decode('utf-8', 'replace')
    return json.loads(raw)


def _mock_reply(cands=None):
    """mock 后端：永远选第一个候选，confidence 0.9。

    存在的意义是把「打包 → 请求 → 校验 → 采纳 → 审计」这条管线跑通，
    不用等模型下载、不用联网。§10 Day1 就是这一步。

    🔴 候选**必须走参数**，不能放模块级全局：请求在线程里跑，两次提问挨得
       很近时后一次会把全局覆盖掉，前一次的线程就读到别人的候选表了
       （表现是 mock 偶尔返回一个不在当次白名单里的卡号，`_llm_pick` 只好
       丢弃 ⇒ 看起来像"参谋偶尔失灵"，其实是串味）。
    """
    c = cands or []
    if not c:
        return json.dumps({'choice': None, 'confidence': 0,
                           'reason': 'mock 无候选'}, ensure_ascii=False)
    return json.dumps({'choice': c[0]['id'], 'fallback': None,
                       'confidence': 0.9, 'reason': 'mock 取规则层首位',
                       'intent_prediction': {'enemy_intent': 'mock',
                                             'threat_level': 0.5}},
                      ensure_ascii=False)


def _parse(txt):
    """把模型输出变成 dict。容忍 ```json 围栏、前后废话。"""
    if isinstance(txt, dict):
        return txt
    s = (txt or '').strip()
    if s.startswith('```'):
        s = s.split('\n', 1)[-1]
        if s.rstrip().endswith('```'):
            s = s.rstrip()[:-3]
    i, j = s.find('{'), s.rfind('}')
    if i >= 0 and j > i:
        s = s[i:j + 1]
    try:
        obj = json.loads(s)
    except Exception:
        return None
    return obj if isinstance(obj, dict) else None


# ══════════════════════════════════════════════════════════════════
# ⑤ 四道校验
# ══════════════════════════════════════════════════════════════════
def validate(resp, cands):
    """返回 (ok, why)。任何一道不过 ⇒ 用规则层。

    1. 能解析成 dict（`_parse` 已做，这里兜底）
    2. choice 在白名单里（规范 §5 第 2 道）—— 这条挡住 99% 的幻觉
    3. entry_contract 仍满足 —— 我们的"契约"就是"这张卡还在候选里"，
       和第 2 道同源，但**分开记原因**，因为一个是"胡说"、一个是"过时"
    4. confidence 达标
    """
    cfg = load()
    v = cfg.get('validation') or {}
    if not isinstance(resp, dict):
        return False, 'parse_error'
    ch = resp.get('choice')
    ids = [c['id'] for c in cands]
    if ch not in ids:
        return False, 'not_in_whitelist'
    if v.get('whitelist_strict', True):
        # 候选必须**当前**还在（防止拿到上一回合缓存里的过期 choice）
        if ch not in [c['id'] for c in cands]:
            return False, 'entry_contract_failed'
    try:
        conf = float(resp.get('confidence'))
    except (TypeError, ValueError):
        return False, 'no_confidence'
    if conf < float(v.get('min_confidence') or 0.6):
        return False, 'low_confidence'
    return True, 'ok'


# ══════════════════════════════════════════════════════════════════
# ⑥ 对外主入口
# ══════════════════════════════════════════════════════════════════
def hint(kind, cands, state):
    """问一句。返回**建议选中的 cid**，None = 没建议（规则层照原样走）。

    参数
    ----
    kind : 'summon' / 'set' / 'activate' —— 只用于缓存分区和日志
    cands: 规则层已经排好序的候选，每个是 dict：
             id    : 建议的返回值（这里统一用卡号 int）
             what  : 一句话说明（给模型看）
             why   : 规则层为什么把它排在这（给模型看）
             score : 可选，用于判断"打平"
    state: duel_state 快照

    🔴 与规范 §4.1 的**有意偏离**：规范里 `choice` 是 `combo_id`（选哪套
       combo 展开）。我们的剧本引擎是"步骤驱动"的，一本剧本一旦 active
       就按步走，不存在"从 3 本里选 1 本执行"的分叉点 —— 硬套 combo_id
       会让 LLM 在一个不存在的选择上做决定。

       真正开放的分叉在**同类候选之间**：手里 3 只怪通招哪只、2 张陷阱
       盖哪张、3 张魔法先发哪张。这才是"规则层算得出、但算不好"的地方，
       也正是 LLM 的先验知识（卡组理解）能补上的地方。
       所以 `choice` 是 `candidate.id`（卡号），白名单 = 规则层的候选表。
    """
    if suppress_hints.get() or not enabled():
        return None
    try:
        cfg = load()
        # 候选去重（同卡号只留第一条 —— 手卡里有两张同名时规则层会给两条）
        seen = set()
        uniq = []
        for c in cands or ():
            cid = c.get('id')
            if cid is None or cid in seen:
                continue
            seen.add(cid)
            uniq.append(c)
        if len(uniq) < 2:
            return None
        # 🔴 必须按 `score` 降序排：调用方传进来的往往是**引擎顺序**（手卡
        #    先后），和我们想不想要它毫无关系。不排的话首位的不是规则层
        #    首选，mock 后端（取首位）会把每一次决策都变成"改掉规则层的
        #    选择"——实测 36 次 pick 里 15 次 applied，看着像参谋很活跃，
        #    实际全是排序错位。`_near_tie` 也靠这个顺序判断"打没打平"。
        uniq.sort(key=lambda x: -(x.get('score') or 0))

        reason = should_call(kind, uniq, state)
        if not reason:
            return None
        _stats['calls'] += 1          # 总询问次数（含缓存命中）

        key = _key(kind, uniq, state)
        hit = _cache_get(key)
        if hit is not None:
            ok, why = validate(hit, uniq)
            _tally(ok, why, hit, kind, uniq, cached=True)
            return int(hit['choice']) if ok else None

        # 发起（若还没发）
        payload = snapshot(state, uniq, kind, reason)
        _fmt = dict(payload=json.dumps(payload, ensure_ascii=False),
                    n=len(uniq),
                    min_conf=(cfg.get('validation') or {}).get('min_confidence', 0.6))
        tpl = str(cfg.get('prompt') or '').strip() or PROMPT
        try:
            prompt = tpl.format(**_fmt)
        except (KeyError, IndexError, ValueError):
            # 用户自定义模板写坏了（漏占位符 / 多余花括号）⇒ 退回内置
            prompt = PROMPT.format(**_fmt)
        _ask_async(key, prompt, uniq)

        # 等待（受每回合的**毫秒预算**限制）
        # 🔴 预算按毫秒而不是"次数"：一回合里双方都在问，按次数记的话
        #    2 次配额被我方+对手一凑就用光，后面全会 miss（实测 10 局
        #    47 次提问里 11 次没赶上）。按毫秒记则"快就多问几次、
        #    慢就自动少问"，mock/缓存几乎不耗时 ⇒ 永远不会被预算卡住。
        turn = int((state or {}).get('turn') or 0)
        budget_ms = int(cfg.get('wait_budget_ms') or 0)
        with _lock:
            left = _wait_left.setdefault(turn, budget_ms)
        resp = None
        if left > 0:
            _t0 = time.time()
            resp = _wait(key, min(int(cfg.get('wait_ms') or 0), left))
            _used = int((time.time() - _t0) * 1000)
            with _lock:
                _wait_left[turn] = max(0, left - _used)
        if resp is None:
            resp = _take(key)          # 不带等待地再摸一次（可能刚好赶回）
        if resp is None:
            _stats['timeout'] += 1
            try:
                from combo_skills import audit
                audit.record('llm_miss', slot=kind, n=len(uniq),
                             why=reason, turn=(state or {}).get('turn'))
            except Exception:
                pass
            return None

        _cache_put(key, resp)
        ok, why = validate(resp, uniq)
        _tally(ok, why, resp, kind, uniq)
        return int(resp['choice']) if ok else None
    except Exception as ex:                            # noqa: BLE001
        _stats['errors'] += 1
        try:
            from combo_skills import audit
            audit.record('llm_err', why=str(ex)[:120])
        except Exception:
            pass
        return None


def _tally(ok, why, resp, kind, cands, cached=False):
    global _last_reason
    _last_reason = why
    with _lock:
        if ok:
            _stats['accepted'] += 1
        else:
            _stats['rejected'] += 1
            _rej_why[why] = _rej_why.get(why, 0) + 1
    try:
        from combo_skills import audit
        if ok:
            audit.record('llm_pick', slot=kind,
                         cid=int(resp['choice']),
                         conf=round(float(resp.get('confidence') or 0), 2),
                         n=len(cands), cached=cached,
                         why=_squash((resp.get('reason') or '')[:40]))
        else:
            audit.record('llm_blk', slot=kind, why=why,
                         n=len(cands), cached=cached,
                         said=_squash(str(resp.get('choice'))[:30]))
    except Exception:
        pass


def _squash(s):
    return ''.join(ch if ch.isprintable() else ' ' for ch in str(s))[:60]


# ══════════════════════════════════════════════════════════════════
# 运维：统计 / 自检 / 清空
# ══════════════════════════════════════════════════════════════════
def stats():
    with _lock:
        d = dict(_stats)
        d['rejected_why'] = dict(_rej_why)
        d['cache_size'] = len(_cache)
        d['inflight'] = len(_inflight)
        d['last_reason'] = _last_reason
        d['enabled'] = enabled()
        d['mode'] = mode()
    # 🔴 采纳率的分母是「**给出了结论**的次数」，不是「询问次数」：
    #    缓存命中也会给结论，而超时/出错不会。用 calls 当分母会让
    #    采纳率算出 >100%（实测 accepted=300 / calls=150 就是这么来的）。
    judged = d['accepted'] + d['rejected']
    d['accept_rate'] = round(d['accepted'] / judged, 3) if judged else 0.0
    d['cache_hit_rate'] = round(d['hits'] / d['calls'], 3) if d['calls'] else 0.0
    return d


def new_game():
    """新一局开始：只清**回合级状态**，累计统计保留（UI 要显示整轮数据）。

    🔴 必须清：缓存键里含 `turn`，而两局的回合号都从 1 开始数 ——
       不清的话上一局第 3 回合的建议会被这一局第 3 回合直接命中，
       而那时手上的牌完全不同（和 safezone 的 `_ST['protected']` 同一个坑）。
    """
    with _lock:
        _cache.clear()
        _wait_left.clear()
        # `_inflight` 不清：那是在飞的请求，线程写完要回填。
        # 它的 key 里也带 turn，下一局自然不会被命中。


def reset(keep_cfg=True):
    with _lock:
        _cache.clear()
        _inflight.clear()
        _wait_left.clear()
        _rej_why.clear()
        for k in _stats:
            _stats[k] = 0
    if not keep_cfg:
        load(force=True)


def test_connection():
    """给 UI 用：发一条最简请求，返回 (ok, 说明)。**同步**，最多等 timeout。"""
    cfg = load()
    t0 = time.time()
    try:
        if mode() == 'mock':
            return True, 'mock 后端：不联网，管线可直接验证'
        txt = _call('只输出这个 JSON：{"choice": "ok", "confidence": 1}')
        obj = _parse(txt)
        ms = int((time.time() - t0) * 1000)
        if obj is None:
            return False, '连上了但返回不是 JSON（%d ms）：%s' % (ms, (txt or '')[:80])
        return True, '连上了，%d ms，回复：%s' % (ms, json.dumps(obj, ensure_ascii=False)[:60])
    except urllib.error.HTTPError as e:
        return False, 'HTTP %s：%s' % (e.code, (e.read() or b'')[:120])
    except urllib.error.URLError as e:
        return False, '连不上 %s（%s）' % (cfg.get('endpoint'), e.reason)
    except Exception as ex:                            # noqa: BLE001
        return False, '%s: %s' % (type(ex).__name__, ex)


def self_test():
    """离线自检：不开网络、不动决策。"""
    ok = fail = 0

    def ck(name, got, want):
        nonlocal ok, fail
        if got == want:
            ok += 1
        else:
            fail += 1
            print('  ✗ %s → %r（期望 %r）' % (name, got, want))

    # 1) 关着的时候一问三不知
    #    ⚠️ `load()` 返回的是模块单例，改它就是改全局 —— 所以只动这一个键，
    #    末尾再 `load(force=True)` 重建（不能用浅拷贝"恢复"，嵌套 dict 是共享的）。
    cfg = load(force=True)
    cfg['enabled'] = False
    ck('disabled → None', hint('summon', [{'id': 1}, {'id': 2}], {}), None)

    # 2) 白名单：胡说八道必须被拦
    cands = [{'id': 111, 'what': 'a'}, {'id': 222, 'what': 'b'}]
    ck('not_in_whitelist', validate({'choice': 999, 'confidence': 0.9}, cands),
       (False, 'not_in_whitelist'))
    # 3) 低置信
    ck('low_confidence', validate({'choice': 111, 'confidence': 0.3}, cands),
       (False, 'low_confidence'))
    # 4) 合法
    ck('ok', validate({'choice': 111, 'confidence': 0.9}, cands), (True, 'ok'))
    # 5) 解析围栏
    ck('parse fence', _parse('```json\n{"choice":1}\n```'), {'choice': 1})
    # 6) 单候选不触发
    ck('single no call', should_call('summon', [{'id': 1}], {}), None)

    load(force=True)                 # 重建单例，把上面的临时改动冲掉
    print('自检：%d 通过 / %d 失败' % (ok, fail))
    return 0 if fail == 0 else 1


if __name__ == '__main__':
    raise SystemExit(self_test())
