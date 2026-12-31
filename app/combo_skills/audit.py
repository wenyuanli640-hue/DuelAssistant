# -*- coding: utf-8 -*-
"""失误审计 —— 把「AI 到底会不会打牌」变成一个可数的数字。

## 为什么需要它

以前评估一版 skill 好坏，唯一的标尺是**对胜率**。这在统计上站不住：

  · 单局胜负方差极大。30 局的标准误约 8.9pp，比我们想量的效应还大一个数量级。
    历史教训：六武众某改动 30 盘 +16.7pp，200 盘跑成 −3.8pp。
  · 自对弈双方用同一策略 ⇒ 胜率恒在 50% 附近，**信号约等于零**。
  · 赢了一个不会打牌的对手，说明不了自己会打牌。

真正可信的度量是**每局重大失误数**：二值判定、方差小、不依赖对手强弱，
而且每一项都直接对应「人看着觉得傻」的那种手。

## 两条计数线（这是本模块的关键设计）

    blocked = 闸门**拦下**的失误（本来会犯，被规则挡住了）
    miss    = 真的**犯出去**的失误（闸门没拦 / 没覆盖）

只看 miss 是不够的：闸门生效时 miss 恒为 0，于是「改了跟没改一样」。
p13~p17 那批判定「守卫无效 / 负收益」就是这么来的 —— 当时 STAT 全 0，
我们以为是守卫没用，实际是 duel_state 解析错导致棋盘读不到，
闸门**从头到尾没被触发过一次**。

所以规则是：`blocked` 高 + `miss` 低 = 闸门真在工作；
`blocked` 也接近 0 = 闸门没被触发，结论不可用。

## 用法

    from combo_skills import audit
    audit.enable('logs/audit/xxx.jsonl')   # 不调用则全部是 no-op
    audit.new_game()
    audit.record('blk_attack_suicide', cid=12345, atk=800, threat=2500)
    print(audit.format_report())

JSONL 一行一个事件，便于事后用 audit_report.py 汇总/对比两批实验。
"""
import json
import os
import threading
from collections import Counter, OrderedDict

_lock = threading.Lock()
_fp = None
_path = None
_enabled = False

_counts = Counter()        # (bucket, kind) -> 全局累计
_cur = Counter()           # (bucket, kind) -> 当前局
_games = 0
_details = []              # 前若干条明细，"id" 便于人肉复核

# kind -> 中文说明。前缀决定 bucket：blk_ = 拦下，miss_ = 犯出去。
KINDS = OrderedDict([
    # ---- 闸门拦下的（好事，说明规则在工作）----
    ('blk_self_atk_down',   '拦：会降低我方攻击力的卡'),
    ('blk_aoe_self',        '拦：只炸自己的清场卡'),
    ('blk_aoe_waste',       '拦：全场破坏但我方不赚'),
    ('blk_act_waste',       '拦：对手空场还发动定向卡'),
    ('blk_summon_suicide',  '拦：打不过的通招（改盖放守备）'),
    ('blk_wall_atk_pos',    '拦：墙怪用攻击表示（改守备表示）'),
    ('blk_attack_suicide',  '拦：低攻打高攻（自杀式攻击）'),
    ('blk_attack_blind',    '拦：看不见对手场面就不出手'),
    ('blk_safezone',        '拦：安全地带不在三个窗口里（主阶段 / 对面没在打我方怪）'),
    ('sz_chain',            '安全地带连锁发动（protect=保护我方 / opp=指向对手）'),
    ('sz_activate',         '安全地带战斗阶段发动（优先，选对手最高权重）'),
    ('sz_pick',             '安全地带选目标（权重最高；复数张不重复保护同一只）'),
    ('sz_falcon_attack',    '猎鹰按引爆线攻击（这一拳的价值是弹回安全地带）'),
    ('sz_bounce',           '猎鹰攻击代价：把指向对手的安全地带弹回手'),
    ('blk_chain_dup',       '拦：同连锁重复发动同类卡'),
    ('blk_chain_bad',       '拦：连锁里发动自残卡'),
    ('blk_note_when',       '拦：卡说明写了此时不该发'),
    ('chain_use',           '连锁里发动的卡（含手坑）'),
    ('mirror_target',       '选目标：跟着对手指定的那张走'),
    ('st_filter',           '选目标：剔掉拆不得的后场（旋风）'),
    ('idle_chain_tag',      '主阶段发动：把功能类别记进本条连锁的 seen'),
    ('blk_chain_material',  '拦：墓地素材已被自己这条链预约走了'),
    ('pick_mass',           '同类里挑覆盖面更大的那张（圣防 > 次元幽闭）'),
    ('span_pri_down',       '降权：对手站着的怪全都免疫效果破坏，扫场卡注定空转'),
    ('skip_claimed_material', '改选：这张卡要挑的素材已被自己这条链预约，避开它'),
    ('blk_chain_stale',     '拦：这条链上已经有一张会先结算、把它挤成白发的卡'),
    ('blk_note_effect',     '拦：这张卡的这个效果现在不值（多效果取舍）'),
    ('blk_note_order',      '拦：卡说明标了 never，但连锁时点被列出来'),
    ('blk_note_target',     '拦：只能指向对手，而对手场上没有表侧目标（发了就是自残）'),
    ('blk_note_dup',        '拦：同名卡已经在生效，再对同一目标发一次不会有任何变化'),
    ('idle_activate',       '主阶段发动：记下发了哪张卡、哪个效果'),
    ('idle_set',            '主阶段盖放后场：记下盖了哪张卡（含优先级）'),
    ('idle_set_orphan',     '盖放候选里有卡、但优先级表里一张都没配（白名单漏了它）'),
    # ---- 智能参谋（LLM 决策参考，默认关，见 combo_skills/llm_advisor.py）----
    ('llm_pick',            '参谋：给出的选择被采纳（含 confidence 与是否命中缓存）'),
    ('llm_blk',             '参谋：给出的选择被四道校验拦下（why = not_in_whitelist / low_confidence）'),
    ('llm_applied',         '参谋：选择与规则层不同，真的改掉了这一手'),
    ('llm_miss',            '参谋：这次没赶上（超时/还没返回），已按规则层执行'),
    ('llm_err',             '参谋：请求或解析出错（不影响对局）'),
    ('asc_target',          '荒行选目标：按「卡组有对子 + 能本回合消耗」挑 tc'),
    ('asc_reject',          '荒行拒绝：消耗证明不成立（看 why 字段）'),
    ('idle_repos',          '翻回来：把能打的怪翻回攻击表示'),
    ('miss_tgt_enemy_card', '错：目标该在对手，却选了自己的卡（月之书盖自己/旋风吹自己）'),
    ('blk_chain_self_negate', '拦：我方回合连锁自己的无效特殊召唤'),
    ('blk_united_wait',     '拦：团结还有望贴满 2 个指示物，先别送墓抽 1'),
    ('united_draw',         '团结送墓抽卡：附指示物估算 est（1=抽1张 2=抽2张）'),
    ('blk_backrow_no_target', '拦：只能拆后场的卡，对手后场为空'),
    ('blk_no_enemy_target',  '拦：目标该在对手那边，可对手没有（月之书/旋风乱用自己）'),
    ('blk_ledger_spent',     '拦：本回合所有可能目标都被同类效果打过了（第二张白亏）'),
    ('blk_target_immune',    '拦：目标有抗性/不可取对象，发出去也打不动'),
    ('blk_will_be_negated',  '拦：我方这个效果结算时会被持续无效吞掉（cost 白付）'),
    ('blk_negate_pointless', '拦：对手这个效果本来就会被无效，不值得再贴一张无效卡'),
    ('blk_negate_not_worth', '拦：对手这条链价值太低（检索/抽滤），不值得交一张康'),
    ('cost_bounce_allowed',  '放行：cost_bounce 手术刀豁免（回手己方卡作cost）'),
    ('blk_self_return',      '拦：回手己方卡作cost，但没开 cost_bounce 豁免（默认当自残）'),
    ('blk_tgt_self_only',   '改选：候选全是我方场上，按"最没价值"挑（不再取第一张）'),
    ('blk_tribute_value',   '拦：解放有价值的怪兽'),
    ('keep_plan_piece',     '改选：这卡是唯一还做得出终端的关键件，付代价时避开'),
    ('blk_lethal_skip',     '拦：能斩杀却乱开效果'),
    # ---- 真犯出去的（目标是 0）----
    ('miss_self_atk_down',  '错：把自己攻击力降了'),
    ('miss_aoe_self',       '错：把自己的场炸了'),
    ('miss_summon_suicide', '错：通招了打不过的怪（非空场）'),
    ('miss_attack_suicide', '错：低攻打高攻'),
    ('miss_wall_atk_pos',   '错：墙怪（守>攻）用攻击表示出场'),
    ('miss_chain_dup',      '错：同连锁重复发动'),
    ('miss_bad_tribute',    '错：解放了攻击力更高的怪'),
    ('miss_idle_empty',     '错：空场该通招却不招'),
    ('miss_no_lethal',      '错：能斩杀却不打'),
    # ---- 主动做对的事（不是拦截、也不是失误，用来确认闸门真的在跑）----
    ('pre_clear_backrow',   '先拆后打：对面后场多，先拆一张再展开'),
    ('prefer_pick',         '按剧本选卡：展开要用的那张（如阴鬼特招影武者）'),
    ('combo_step',          '剧本执行：这一步真的按剧本打出去了'),
    ('prefer_terminal',     '兜底特召：选剧本点名的同调终端（不选候选第一个）'),
    ('pick_value_gain',     '选卡（收益侧）：按价值+补缺口挑检索/特召目标，不再取第一张'),
    ('pick_value_cost',     '选卡（成本侧）：按弃子代价挑最便宜的丢，不用引擎顺序'),
    ('pick_spsummon_value', '选特召目标：多只可选时按价值+打点需求挑，不用引擎第一个'),
    ('plan_pick',           '规划器：按打分选出的动作（不是清单里第一个）'),
    ('hint_pick',           '按提示码选卡：引擎说要回手牌/要选表侧攻，就按剧本选'),
    ('battle_pick',         '按剧本派攻击：这一回合点名让哪只怪去打'),
    # ---- 配置/健康度告警（不是失误，但会让审计失真）----
    ('warn_chain_no_seen',  '告警：调用方没传 seen，连锁去重失效'),
    ('warn_no_state',       '告警：拿不到局面，全部守卫降级放行'),
])


def _bucket(kind):
    if kind.startswith('blk_'):
        return 'blocked'
    if kind.startswith('miss_'):
        return 'miss'
    return 'warn'


def enable(path, append=False):
    """开启审计并写 JSONL。传 None / 空 = 关闭。失败时静默降级为关闭。"""
    global _fp, _path, _enabled
    close()
    if not path:
        return False
    try:
        d = os.path.dirname(os.path.abspath(path))
        if d and not os.path.isdir(d):
            os.makedirs(d, exist_ok=True)
        _fp = open(path, 'a' if append else 'w', encoding='utf-8')
        _path = path
        _enabled = True
        return True
    except Exception:
        _fp = None
        _path = None
        _enabled = False
        return False


def is_enabled():
    return _enabled


def close():
    global _fp, _enabled
    try:
        if _fp:
            _fp.flush()
            _fp.close()
    except Exception:
        pass
    _fp = None
    _enabled = False


def reset():
    """清零全部计数（不关文件）。换一批实验时用。"""
    with _lock:
        _counts.clear()
        _cur.clear()
        _details.clear()
        globals()['_games'] = 0


def new_game():
    """标记新一局开始：本局计数清零，全局累计保留。"""
    global _games
    with _lock:
        _cur.clear()
        _games += 1
    _write({'t': 'game_start', 'game': _games})


_seen = set()              # (game, turn, kind, cid) —— 同一回合同一件事只记一次

_local = threading.local()  # 每个线程（headless 双 bot）各自的座位标记


def set_seat(seat):
    """标记当前线程产生的审计事件属于哪个座位。

    headless 双 bot 在同一进程里共享这个模块，不标记就会把两个座位的事件
    混在一起（同进程里各记一份 game_start，局数会翻倍、计数会叠加两方）。
    在 bot_client.run() 开头按 bot 名字调一次即可；不调用则事件不带 seat
    字段（兼容旧日志 / 真实客户端单进程）。"""
    _local.seat = seat


def record(kind, turn=None, cid=None, **data):
    """记一条事件。**绝不允许影响决策** —— 任何异常都吞掉。

    `turn` 用于去重：主阶段里每次 idle 决策都会把 Activate 组扫一遍，
    同一张黑洞一回合被拦 10 次，数字就虚高到没法跨局比较。
    传了 turn 之后，同一局·同一回合·同一 kind·同一张卡只记一次
    （战阶的 cid 是攻击者，不同怪天然分开）。
    """
    if not _enabled:
        return
    try:
        b = _bucket(kind)
        if cid is not None:
            data['cid'] = cid
        try:
            if _local.seat is not None:
                data['seat'] = _local.seat
        except Exception:
            pass
        with _lock:
            if turn is not None:
                key = (_games, int(turn), kind, cid)
                if key in _seen:
                    return
                if len(_seen) > 50000:
                    _seen.clear()
                _seen.add(key)
            _counts[(b, kind)] += 1
            _cur[(b, kind)] += 1
            if len(_details) < 400:
                d = dict(data)
                d['t'] = kind
                d['g'] = _games
                _details.append(d)
        _write(dict(data, t=kind, g=_games))
    except Exception:
        pass


def _write(obj):
    if not _fp:
        return
    try:
        _fp.write(json.dumps(obj, ensure_ascii=False) + '\n')
        _fp.flush()
    except Exception:
        pass


def timeline(kind, **data):
    """Write per-action review data without changing the aggregate audit counts."""
    if _enabled:
        with _lock:
            _write(dict(data, t=kind, g=_games))


def stats():
    """返回结构化计数，供报表与回归测试使用。"""
    with _lock:
        return {
            'games': _games,
            'total': dict(_counts),
            'current': dict(_cur),
            'details': list(_details),
        }


def _disp_w(s):
    """终端显示宽度：CJK 字符占 2 列，`%-24s` 直接补会错位。"""
    return sum(2 if ord(ch) > 0x2E7F else 1 for ch in s)


def _pad(s, w):
    return s + ' ' * max(0, w - _disp_w(s))


def _fmt_block(counter, bucket, note, games=1):
    rows = [(k, n) for (b, k), n in counter.items() if b == bucket and n]
    if not rows:
        return []
    rows.sort(key=lambda t: -t[1])
    out = [note]
    for k, n in rows:
        desc = KINDS.get(k, k)
        out.append('    %s %6d   (%.2f/局)' % (_pad(desc, 40), n, n / max(games, 1)))
    return out


def format_report(title=None, per_game=True):
    st = stats()
    tot = st['total']
    games = max(st['games'], 1)
    lines = []
    lines.append('═' * 68)
    lines.append(' 失误审计' + ((' · ' + title) if title else ''))
    lines.append(' 局数 %d' % st['games'])
    lines.append('═' * 68)

    nb = sum(n for (b, _), n in tot.items() if b == 'blocked')
    nm = sum(n for (b, _), n in tot.items() if b == 'miss')
    nw = sum(n for (b, _), n in tot.items() if b == 'warn')

    blk = _fmt_block(tot, 'blocked', '【拦下的失误】闸门生效次数', games)
    if blk:
        lines += blk
        lines.append('    %s %6d   (%.2f/局)' % (_pad('—— 合计', 40), nb, nb / games))
    else:
        lines.append('【拦下的失误】0  ← ⚠ 闸门一次都没被触发，结论不可用')
        lines.append('    常见原因：局面读不到（duel_state）、或这局根本没出现该局面')

    lines.append('')
    ms = _fmt_block(tot, 'miss', '【真犯出去的失误】目标是 0', games)
    if ms:
        lines += ms
        lines.append('    %s %6d   (%.2f/局)' % (_pad('—— 合计', 40), nm, nm / games))
    else:
        lines.append('【真犯出去的失误】0  ✓')

    if nw:
        lines.append('')
        lines += _fmt_block(tot, 'warn', '【健康度告警】会让审计失真', games)
    lines.append('═' * 68)
    return '\n'.join(lines)


def print_report(title=None):
    print(format_report(title), flush=True)


if __name__ == '__main__':
    print('error kinds:', len(KINDS))
