# -*- coding: utf-8 -*-
"""MATCH 盘间「换备牌」的 AI 辅助顾问（2026-11-01）。

用户定的规则：
  · 换备牌的依据**统一是「AI辅助」**；AI辅助没开就一张都不换。
  · 一局结束要换备牌时，把上一局的对手信息（场上 / 墓地 / 除外，
    退而求其次 = 本场日志里记录过的全部对手卡）+ 我方卡组发给大模型，
    让它判断对手是什么卡组、我方该怎么换 SIDE。
  · 明确告诉模型：换出张数 == 换入张数，**主卡组和副卡组总张数都不变**，
    额外卡组不许动。
  · 拿到建议后按建议换；拿不到 / 建议不合法，一律**不换**（原样重交）。

🔴 这条链路绝不能影响连接：任何异常都吞掉返回 None，代理照样交原卡组。
🔴 与对局中的「智能参谋」共用同一个开关（advisor.json 的 enabled +
   `YGO_LLM_ADVISOR` 总闸），但**不走** `hint()` —— 那个只负责从候选里挑
   一个 cid，这里是自由文本问答，需要自己的 prompt / 解析 / 校验。
"""
import json
import os
import re

from combo_skills import llm_advisor as A

HERE = os.path.dirname(os.path.abspath(__file__))
BASE = os.path.dirname(HERE)
NAME_INDEX = os.path.join(BASE, 'environments', 'card_name_index.json')

# 融合/同调/超量/连接，换进主卡组会让服务器判非法（与 proxy_server 一致）
EXTRA_BITS = 0x40 | 0x2000 | 0x800000 | 0x4000000
MAX_SWAP = 10                 # 一次最多换 10 张，防止模型一口气把副卡组搬空

_NAME_MAP = None
_LAST_ERROR = ''          # 上次没换来牌的原因（给代理日志用，排查全靠它）


def last_error():
    """上次 suggest() 没给出建议的原因；空串 = 没失败过。"""
    return _LAST_ERROR


def enabled():
    """AI辅助开了吗？跟「智能参谋」同一个开关。"""
    try:
        if os.environ.get('YGO_ADAPTIVE_SIDE') == '1':
            from engine.deck_bots import ai_enabled
            return ai_enabled()
        return bool(A.enabled())
    except Exception:                                    # noqa: BLE001
        return False


def card_name(cid):
    """卡号 → 中文名（本地索引，查不到就只给卡号，不联网）。"""
    global _NAME_MAP
    if _NAME_MAP is None:
        try:
            with open(NAME_INDEX, encoding='utf-8') as f:
                _NAME_MAP = (json.load(f).get('by_id') or {})
        except Exception:                                # noqa: BLE001
            _NAME_MAP = {}
    e = _NAME_MAP.get(str(cid)) or {}
    return e.get('zh') or ('卡号%s' % cid)


def is_extra(cid):
    """这张卡是不是额外卡组怪（查得到才判，查不到不拦）。"""
    try:
        from combo_skills import board as B
        t = int((B.card_info(int(cid)) or {}).get('type') or 0)
        return bool(t & EXTRA_BITS)
    except Exception:                                    # noqa: BLE001
        return False


def _fmt(ids, with_name=True):
    """把一组卡号写成「卡号 卡名 ×N」，控制篇幅。"""
    cnt = {}
    for c in ids:
        try:
            k = int(c)
        except (TypeError, ValueError):
            continue
        if k <= 0:
            continue
        cnt[k] = cnt.get(k, 0) + 1
    out = []
    for k, n in sorted(cnt.items(), key=lambda kv: (-kv[1], kv[0])):
        s = str(k)
        if with_name:
            s += ' ' + card_name(k)
        if n > 1:
            s += ' ×%d' % n
        out.append(s)
    return out


def build_prompt(ctx):
    """组装发给大模型的那段话。ctx 由 proxy_server 在盘间提供。"""
    opp_seen = ctx.get('opp_seen') or []
    opp = ctx.get('opp') or {}
    main = ctx.get('main') or []
    extra = ctx.get('extra') or []
    side = ctx.get('side') or []

    lines = [
        '你是游戏王 BO3（MATCH）的换备牌顾问。上一盘刚结束，现在要决定这一盘怎么换 SIDE。',
        '',
        '【对手露过面的卡（本场累积，含上一局）】',
        '（下面是本场日志里记录到的全部对手卡，用来判断对手是什么卡组、怕什么对策卡）',
    ]
    seen = _fmt(opp_seen)
    lines.append('、'.join(seen[:120]) if seen else '（没记录到对手卡，只能凭我方卡组给通用建议）')
    lines += ['', '【上一局结束时对手的公开区域】']
    for key, title in (('mzone', '场上怪兽'), ('szone', '场上魔陷'),
                       ('grave', '墓地'), ('banished', '除外')):
        v = _fmt(opp.get(key) or [])
        lines.append('· %s：%s' % (title, '、'.join(v[:40]) if v else '（空）'))
    lines += [
        '',
        '【卡组换备备注，仅供参考】' + str(ctx.get('side_note') or '')[:1600],
        '【我方卡组】',
        '· 主卡组 %d 张：%s' % (len(main), '、'.join(_fmt(main)[:80])),
        '· 额外卡组 %d 张（**一张都不许动**）：%s'
        % (len(extra), '、'.join(_fmt(extra)[:30])),
        '· 副卡组 %d 张：%s' % (len(side), '、'.join(_fmt(side)[:40])),
        '',
        '【硬性约束，违反就判为无效建议】',
        '1. 只能从「主卡组」里换出、只能从「副卡组」里换入；卡号必须是上面列过的。',
        '2. 换出张数必须**等于**换入张数 —— 换完后主卡组总张数不变、'
        '副卡组总张数也不变（1:1 替换）。',
        '3. 额外卡组不许动；不要把额外卡组怪兽（融合/同调/超量/连接）换进主卡组。',
        '4. 换牌张数由你根据对手卡组决定（0~%d 张）；不需要换就给空列表。' % MAX_SWAP,
        '5. 只回答一个 JSON 对象，不要任何解释文字或代码块：',
        '{"out": [要换出的主卡组卡号, ...], "in": [要换入的副卡组卡号, ...], '
        '"why": "一句话理由"}',
    ]
    return '\n'.join(lines)


def _ask(prompt):
    """发一段文本给大模型，拿回原始文本。失败抛异常由调用方吞掉。"""
    mock = os.environ.get('YGO_SIDE_MOCK_JSON')      # 仅回归测试用
    if mock:
        return mock
    cfg = A.load()
    md = str(cfg.get('mode') or 'mock')
    if md == 'mock':
        return ''                                     # 没接真模型 ⇒ 不换
    # 盘间不是对局中，可以多等一会儿；但上限仍封死，绝不无限等。
    # 下限 12s（原来 8s）：DeepSeek 出 8 条 1:1 建议实测 2~6s，8s 太贴，
    # 偶尔慢一点就变成「莫名其妙不换牌」—— 换备牌界面本身有 60s+ 倒计时，等得起。
    timeout = min(25.0, max(12.0, float(cfg.get('timeout_sec') or 3.0)))
    body = {
        'model': cfg.get('model') or 'qwen2.5:7b',
        'temperature': float(cfg.get('temperature') or 0.2),
    }
    # 🔴 端点必须自己补路径。2026-11-05 实测：用户按「AI辅助」页的提示填
    #    `https://api.deepseek.com/v1`，这里原来直接照发 ⇒ POST /v1 得 404，
    #    异常被 suggest() 吞掉 ⇒ 表现成「开了 AI 辅助也一张都不换」，
    #    而同一个端点在对局参谋 / 帮写 combo 里都能通，极难排查。
    #    llm_advisor.hint() 早就补了，这里漏了 —— 一处补全不算补全。
    if md == 'ollama':
        url = str(cfg.get('endpoint') or '')
        if url and not url.rstrip('/').endswith('/api/generate'):
            url = url.rstrip('/') + '/api/generate'
        body.update({'prompt': prompt, 'stream': False, 'format': 'json',
                     'options': {'num_predict': 600}})
        r = A._post_json(url, body, None, timeout)
        return str(r.get('response') or '')
    if md == 'openai':
        url = str(cfg.get('endpoint') or '')
        if url and not url.rstrip('/').endswith('/chat/completions'):
            url = url.rstrip('/') + '/chat/completions'
        body.update({'messages': [{'role': 'user', 'content': prompt}],
                     'max_tokens': 600})
        r = A._post_json(url, body,
                         str(cfg.get('api_key') or ''), timeout)
        try:
            return str(r['choices'][0]['message']['content'] or '')
        except (KeyError, IndexError, TypeError):
            raise RuntimeError('openai 返回结构不认识: %s' % str(r)[:160])
    return ''


def _json_from(raw):
    """从模型回复里抠出 JSON（兼容 ```json 包裹 / 前后废话）。"""
    s = str(raw or '').strip()
    if not s:
        return None
    s = re.sub(r'^```(?:json)?\s*|\s*```$', '', s, flags=re.I).strip()
    try:
        return json.loads(s)
    except Exception:                                    # noqa: BLE001
        pass
    m = re.search(r'\{[\s\S]*\}', s)
    if not m:
        return None
    try:
        return json.loads(m.group(0))
    except Exception:                                    # noqa: BLE001
        return None


def parse_suggestion(raw, ctx):
    """把模型回复校验成可执行的换牌方案，任何不合法都返回 None。"""
    d = _json_from(raw)
    if not isinstance(d, dict):
        return None
    out, inn = d.get('out'), d.get('in')
    if not isinstance(out, list) or not isinstance(inn, list):
        return None
    if len(out) != len(inn) or not out or len(out) > MAX_SWAP:
        return None

    def norm(seq):
        r = []
        for c in seq:
            try:
                k = int(c)
            except (TypeError, ValueError):
                return None
            if k <= 0:
                return None
            r.append(k)
        return r

    out, inn = norm(out), norm(inn)
    if out is None or inn is None:
        return None
    main = [int(c) for c in (ctx.get('main') or [])]
    side = [int(c) for c in (ctx.get('side') or [])]

    # 🔴 只认「真的在主卡组 / 副卡组里、且张数够」的卡号（防模型编卡号）
    need_out, need_in = {}, {}
    for c in out:
        need_out[c] = need_out.get(c, 0) + 1
    for c in inn:
        need_in[c] = need_in.get(c, 0) + 1
    if any(main.count(c) < n for c, n in need_out.items()):
        return None
    if any(side.count(c) < n for c, n in need_in.items()):
        return None
    # 额外卡组怪不能进主卡组
    if any(is_extra(c) for c in inn):
        return None
    # 换完主/副张数必须不变（1:1 已保证，这里再钉死一次）
    if len(main) - len(out) + len(inn) != len(main):
        return None
    if len(side) - len(inn) + len(out) != len(side):
        return None
    return {'out': out, 'in': inn,
            'why': str(d.get('why') or '')[:120]}


def suggest(ctx):
    """对外主入口：返回换牌方案 dict 或 None（None = 一张都不换）。

    失败原因写进 `_LAST_ERROR`，代理会把它打进日志 —— 2026-11-05 之前这里
    只有一句笼统的「未接模型 / 超时 / 建议不合规」，端点 404（功能整个没通）
    就是这样被藏了很久。
    """
    global _LAST_ERROR
    _LAST_ERROR = ''
    try:
        if not enabled():
            _LAST_ERROR = 'AI辅助未开启'
            return None
        raw = _ask(build_prompt(ctx))
        if not str(raw or '').strip():
            _LAST_ERROR = '模型没返回内容（mode=mock 未接真模型，或端点/密钥不对）'
            return None
        sug = parse_suggestion(raw, ctx)
        if sug is None:
            _LAST_ERROR = '模型回复不是合法 1:1 建议：%s' % str(raw)[:120]
        return sug
    except Exception as ex:                                # noqa: BLE001
        _LAST_ERROR = '%s: %s' % (type(ex).__name__, str(ex)[:160])
        return None
