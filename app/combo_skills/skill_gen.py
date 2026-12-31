# -*- coding: utf-8 -*-
"""战术包生成器 —— 「学会所有卡组」的临门一脚。

背景（为什么必须有这个模块）
----------------------------
以前的战术包（six_samurai / meta_beat）是**手写**的：一张一张给卡填优先级。
那意味着每多一副牌就要再手写一次，永远只会"我写过的那几套"。
而 card_roles.py 已经把**全卡池**（14440 张）按「发动机/展开件/终端/互动/解场/
保护/资源/打手」分好了类 —— 有了它，战术包就不再需要手写：

    一副 .ydk  +  全卡池角色分类  →  这副牌的战术包（目标 + 优先级表）

产出的是一个普通 dict（可存 JSON），同时也是一个能直接上场的 GeneratedSkill。

🔴 设计原则（别在后续迭代里破坏）
----------------------------------
1. **不许编造没信号的能力**。card_roles 已知的坑（中文卡面省略主语导致
   旋风/黑洞连 removal 都没标、奈落/神宣被"被特殊召唤时"污染成 special）
   说明上游信号有噪声；本模块只做**加权**，不做"我猜它是XX"的断言。
   拿不准的一律给中位分 —— 中位分 = "会用，但不抢"。
2. **战术包不是剧本**。剧本（combos/*.json）管"第几步干什么"，
   这里只输出"这张牌值不值先用"的权重。两者叠加不冲突：剧本优先，
   剧本没命中时规划器/规则基础用这张表挑。
3. **生成是可重放的**：同样的 .ydk 给出同样的包（不随机）。
   改动打分公式时，重生成即可，不要手工改产物 JSON。
4. **永远不炸**：任何一个角色/元信息查不到，就按"未知中位"处理。
   生成失败返回 None，注册失败静默跳过 —— 绝不能让打牌中的进程起不来。
"""
import json
import os
import time

from combo_skills import board as B
from combo_skills import tactics as T
from combo_skills import card_roles as CR
from combo_skills import card_triggers as CT

_HERE = os.path.dirname(os.path.abspath(__file__))
GEN_DIR = os.path.join(_HERE, 'generated')

SCORE_UNKNOWN = 50          # 认不出来的一律中位：会用，但不抢


# ================================================================ 读 .ydk
def read_ydk(path):
    """读 .ydk → 卡号 list（主+备+额外混在一起即可，重复保留）。

    容错很重要：手工编辑过的 ydk 常带注释行、空行、`!side` 之类标记。
    这里一律跳过非纯数字行 —— 空行会被当成 id 0，是以前踩过的坑。
    """
    ids = []
    try:
        with open(path, encoding='utf-8', errors='ignore') as f:
            for ln in f:
                ln = ln.strip()
                if ln.isdigit():
                    ids.append(int(ln))
    except Exception:
        return []
    return ids


def split_zones(ids):
    """把卡号分成 (主+备 magnet main, 额外 extra) —— 靠 type 位判断，不靠 #extra 标记。

    为什么不读 ydk 里的 `#extra` 分段：大量卡组文件根本没写那两行，
    靠标记会在这些文件上静默退化成"全是主卡组"。类型位是 cdb 里的硬事实。
    """
    main, extra = [], []
    for cid in ids:
        (extra if CR.is_extra(cid) else main).append(cid)
    return main, extra


# ================================================================ 打分
def score_summon(cid, arch):
    """这张怪**值不值得通招**（0~100）。返回 (分, 理由)。"""
    role = CR.runtime_role(cid)
    tags = CR.tags_of(cid)
    _t, atk, level = CR.meta_of(cid)
    if not CR.is_monster(cid) or CR.is_extra(cid):
        return (0, '不是主卡组怪兽')
    if role is None:
        return (SCORE_UNKNOWN, '卡面没解析出角色 —— 中位分')

    s, why = SCORE_UNKNOWN, []
    # —— 能检索/抽卡：先让它转起来，这几乎永远是第一步
    if 'search' in tags:
        s += 40
        why.append('能检索')
    if 'draw' in tags:
        s += 35
        why.append('能抽卡')
    # —— 自己能特召（展开件）
    if role == 'extender':
        s += 25
        why.append('自带特召')
    # —— 调整：同调体系的钥匙（走 type 位，不用 tags，原因见 count_tuners）
    if _type_of(cid) & 0x1000:
        s += 20 if arch in ('synchro', 'combo') else 8
        why.append('调整怪')
    # —— 打点：能站住才有意义
    if atk and level and level <= 4 and atk >= 1800:
        s += 15
        why.append('4星 %d 打点' % atk)
    elif atk and atk >= 2400 and level and level <= 4:
        s += 10
    # —— 互动类（手坑）别主动通招：它的价值在对手回合。
    #    两级判据： card_kb 的 handtrap 标签（漏抽严重）+ cdb 原文判据（见
    #    looks_handtrap）。缺任一个都不会把它推上去。
    if 'handtrap' in tags or looks_handtrap(cid):
        # 判出来了就压到最低档：不是"绝对不许召"，而是"永远排在最后"——
        # 场上没人站时规则基础仍会把它召唤出来（以前写死 0 会让 choose_idle
        # 直接跳过，等于这类牌一张都上不了场，反而更呆）。
        s = min(s, 20)
        why.append('手坑，留在手牌里才有价值')
    elif role == 'interaction':
        s -= 30
        why.append('打断类，留手更好')
    # —— 高星缺支援就别硬召（要解放两只，容易亏）
    if level and level >= 5:
        s -= 25
        why.append('%d 星需解放' % level)
    # ============================================================
    # 🔴 时机：**这张卡什么时候才有用**（card_triggers 层，来自卡脚本 lua）
    #    这是自动生成能不能超过规则基础的关键。没有它，生成器只能按
    #    "能检索/打点高"排序，于是把三眼怪（送墓才触发）排在雷王
    #    （站场就压制）前面 —— 给重坑牌挑了个站不住的通招。
    # ============================================================
    if CT.loaded():
        tg = CT.triggers(cid)
        if 'summon' in tg:
            s += 35
            why.append('召唤时触发（通招才有用）')
        if 'tograve' in tg:
            s -= 22
            why.append('送墓时才触发（通招白搭）')
        if 'flip' in tg:
            s -= 18
            why.append('反转时才触发')
        if 'onfield' in tg and 'summon' not in tg:
            s += 8
            why.append('站场持续生效')
        if 'oppturn' in tg or 'discard' in tg:
            # 手坑的引擎级判据（EVENT_FREE_CHAIN + SetRange(HAND) + 丢弃）
            s = min(s, 20)
            why.append('对手回合/丢弃才用')
    return (max(0, min(100, s)), '、'.join(why) or '普通怪')


def score_activate(cid, arch):
    """这张魔陷**值不值得在我方主阶段发动**（0~100）。返回 (分, 理由)。"""
    role = CR.runtime_role(cid)
    tags = CR.tags_of(cid)
    if not (CR.is_spell(cid) or CR.is_trap(cid)):
        return (0, '不是魔陷')
    if role is None:
        return (SCORE_UNKNOWN, '卡面没解析出角色 —— 中位分')

    s, why = SCORE_UNKNOWN, []
    if 'search' in tags or 'draw' in tags:
        s += 35
        why.append('检索/抽滤')
    if CR.is_trap(cid):
        # 陷阱要先盖一回合才能发 —— 在主阶段"能发"的是已经翻开or上回合盖的，
        # 这类通常是「神宣/奈落」等即时陷阱被问到要不要连锁，交给 rules 链路。
        # 主阶段主动发动的优先级里，陷阱天然低于魔法。
        s -= 10
        why.append('陷阱，发动时机在后')
    if role == 'removal':
        s += 10
        why.append('解场')
        # 重坑体系里解场是主旋律
        if arch == 'control':
            s += 8
    if role == 'interaction':
        s += 5
        why.append('康/打断')
    if role == 'protection':
        s += 5
        why.append('保护')
    if role == 'resource':
        s += 3
        why.append('资源回收')
    # 🔴 时机：「对方回合才能发动」的卡不该在我方主阶段主动开出去
    if CT.loaded():
        tg = CT.triggers(cid)
        if 'oppturn' in tg:
            s -= 30
            why.append('对手回合才该发')
        if 'free' in tg and CR.is_trap(cid):
            s += 6
            why.append('自由时点可用')
    return (max(0, min(100, s)), '、'.join(why) or '通用后场')


def score_set(cid, arch):
    """这张牌**值不值得盖到后场**（0~100）。陷阱为主。

    🔴 这张表**必须分出层次**：第一版所有陷阱都算出来 85 分，等于一张
       "同名都并列第一"的清单 —— choose_idle 拿它挑不出先盖哪张，
       优先级表退化成了摆设。所以这里是按"这张坑能挡住什么"拉开档次。
    """
    role = CR.runtime_role(cid)
    tags = CR.tags_of(cid)
    if not (CR.is_spell(cid) or CR.is_trap(cid)):
        return (0, '不是魔陷')
    if role is None:
        return (SCORE_UNKNOWN, '没角色')
    s, why = 50, []
    if CR.is_trap(cid):
        s += 15
        why.append('陷阱，盖着等时机')
    # 能直接把对手的展开摁住的排最前：negate > 群解 > 单体去除 > 保护
    if 'negate' in tags:
        s += 20
        why.append('能康，先盖出来')
    elif role == 'removal':
        s += 12
        why.append('能解场')
    elif role == 'interaction':
        s += 14
        why.append('能打断')
    elif role == 'protection':
        s += 8
        why.append('能保场面')
    if 'protect' in tags or role == 'protection':
        s += 6
    if role in ('engine', 'resource') or 'draw' in tags or 'search' in tags:
        s -= 25
        why.append('该发动攒资源，不该盖着')
    if CR.is_spell(cid) and not CR.is_trap(cid):
        s -= 10                      # 速攻魔法可以盖，但通常当回合就想用
        why.append('速攻魔法')
    return (max(0, min(100, s)), '、'.join(why) or '可盖')


# ================================================================ 牌型推断
def _type_of(cid):
    return (CR.meta_of(cid)[0] or 0)


def extra_kinds(extra):
    """额外卡组的**出场方式**统计。

    🔴 一律用 cdb 的 type 位（硬事实），不用 card_kb 的 tags（有噪声）。
       实测：几乎所有 2011 额外卡组都塞了 1 张「嵌合要塞龙」（融合），
       靠"有没有融合怪"判融合会**把全部卡组误判成融合**。所以要按**张数**排名，
       且至少 3 张才算"这副牌是靠它打的"。
    """
    n = {'synchro': 0, 'fusion': 0, 'xyz': 0, 'link': 0, 'other': 0}
    for c in extra:
        t = _type_of(c)
        if t & 0x2000:
            n['synchro'] += 1
        elif t & 0x40:
            n['fusion'] += 1
        elif t & 0x800000:
            n['xyz'] += 1
        elif t & 0x4000000:
            n['link'] += 1
        else:
            n['other'] += 1
    return n


def count_tuners(main):
    """主卡组里的调整怪张数 —— 也走 type 位 0x1000。

    ⚠️ 别改用 `tuner` 标签：实测 card_kb 漏抽得很厉害 —— 明明是植物同调，
       用标签数出来是 0 张调整，于是"这套牌是同调展开"这件事完全看不见。
       type 位是 cdb 的硬事实，10 张就是 10 张。
    """
    return sum(1 for c in main if _type_of(c) & 0x1000)


def infer_archetype(main, extra, prof):
    """给这副牌定牌型标签。标签决定**加权的方向**（不是它会不会打）。"""
    n_backrow = sum(n for role, items in prof.items()
                    for _cid, n in items if role in ('removal', 'interaction',
                                                     'protection'))
    n_engine = sum(n for r, items in prof.items() if r == 'engine'
                   for _c, n in items)
    n_ext = sum(n for r, items in prof.items() if r == 'extender'
                for _c, n in items)
    kinds = extra_kinds(extra)
    n_tuner = count_tuners(main)

    # 出场方式按张数排：单张 XXX 不算数（嵌合要塞龙那种"人手一张的融合"）
    rank = sorted(((v, k) for k, v in kinds.items()), reverse=True)
    lead_v, lead_k = (rank[0] if rank else (0, 'other'))

    if lead_k == 'synchro' and (n_tuner >= 3 or lead_v >= 4):
        return 'synchro', '同调展开：%d 张调整 + %d 只同调终端' % (n_tuner, lead_v)
    if lead_k == 'fusion' and lead_v >= 3:
        return 'fusion', '融合向：额外卡组靠 %d 只融合终端' % lead_v
    if lead_k == 'xyz' and lead_v >= 3:
        return 'xyz', '超量向：额外卡组靠 %d 只超量终端' % lead_v
    if n_ext + n_engine >= 14:
        return 'combo', '展开 combo：发动机/展开件多，靠串起来滚雪球'
    # 🔴 「重坑」判别要宽容：2011 环境的坑很多是中文卡面省略主语那批，
    #    角色可能被打成 utility / resource，光数 role 会漏。改数"陷阱张数"。
    traps = sum(1 for c in main if CR.is_trap(c))
    if traps >= 10 or n_backrow >= 12:
        return 'control', '对策型控制：%d 张陷阱，靠解场/打断拖住慢慢赢' % traps
    if n_engine >= 6:
        return 'engine', '资源型：检索/抽滤多，靠资源量压人'
    return 'beat', '打手 beat：站场输出为主'


# 🔴 中文原型名搬到 arch_labels.py：启动器列「自动生成的战术包」只要这几个词，
#    不该为此 import 整个 skill_gen（tactics + card_roles + board，0.22s）。
#    这里 re-export，旧代码 `SG.ARCH_LABEL` 照旧可用。
from combo_skills.arch_labels import ARCH_LABEL      # noqa: E402


# ================================================================ 主流程
def generate(deck_ids, key='auto', display=None, deck_code='', source=''):
    """一副牌 → 战术包 dict。

    deck_ids: 卡号 list（主+备+额外混合）
    返回 dict（可直接 save / 注册）；卡总线角色层没加载时返回 None。
    """
    if not CR.loaded():
        return None
    ids = [int(c) for c in deck_ids if str(c).lstrip('-').isdigit()]
    if not ids:
        return None
    main, extra = split_zones(ids)
    prof = CR.deck_profile(ids)
    arch, arch_why = infer_archetype(main, extra, prof)

    summon, note, spri, setpri, hand = {}, {}, {}, {}, {}
    for cid in sorted(set(main)):
        s, why = score_summon(cid, arch)
        a, awhy = score_activate(cid, arch)
        st, swhy = score_set(cid, arch)
        if CR.is_monster(cid) and not CR.is_extra(cid):
            if s > 0:
                summon[cid] = s
            # 手坑不给主阶段分，但要让决策层知道"别浪费它"
            if (CR.runtime_role(cid) == 'interaction'
                    or 'handtrap' in CR.tags_of(cid)
                    or looks_handtrap(cid)):
                hand[cid] = 10
        else:
            if a > 0:
                spri[cid] = a
            if st > 0:
                setpri[cid] = st
        why = why.strip()
        if why:
            note[cid] = why + (('；' + awhy) if awhy else '')

    # 终端偏好：额外卡组按打点降序（决策时把它交给 tactics 的同调终端兜底）
    boss = []
    for cid in extra:
        _t, atk, _lv = CR.meta_of(cid)
        boss.append((atk or 0, cid))
    boss.sort(reverse=True)

    prof_line = {}
    for role, items in prof.items():
        prof_line[role] = sum(n for _c, n in items)

    return {
        'key': key,
        'name': key,
        'display': display or (deck_code or key),
        'deck': deck_code,
        'source': source,
        'generated_by': 'skill_gen/1.0',
        'generated_at': time.strftime('%Y%m%d_%H%M%S'),
        'archetype': arch,
        'archetype_why': arch_why,
        'profile': prof_line,
        'n_main': len(main),
        'n_extra': len(extra),
        'summon_pri': summon,
        'spell_pri': spri,
        'set_pri': setpri,
        'hand_pri': hand,
        'spsummon_prefer': [cid for _a, cid in boss],
        'notes': note,
    }


def generate_from_ydk(path, key=None, **kw):
    """从 .ydk 文件生成。返回 (pack, err) —— err 是空串表示成功。"""
    ids = read_ydk(path)
    if not ids:
        return None, '读不到卡：%s（文件为空或不是 .ydk）' % path
    code = os.path.splitext(os.path.basename(path))[0]
    if not key:
        key = 'auto_' + _safe_key(code)
    pack = generate(ids, key=key, deck_code=code, source=path, **kw)
    if pack is None:
        return None, '角色层没加载好（缺 combo_skills/data/card_roles.json？）'
    miss = [c for c in set(ids) if CR.runtime_role(c) is None]
    pack['n_unknown'] = len(miss)
    return pack, ''


def _safe_key(s):
    """文件名安全化：中文/空格会导致写盘失败（以前挂 Assets 目录踩过）。"""
    out = []
    for ch in str(s or ''):
        if ch.isalnum() or ch in '_-':
            out.append(ch)
        elif ch == ' ':
            out.append('_')
    return ''.join(out)[:48] or 'deck'


# ================================================================ 落盘 / 加载
def ensure_dir():
    os.makedirs(GEN_DIR, exist_ok=True)
    return GEN_DIR


def save(pack, dirpath=None):
    """写盘。同名覆盖。返回文件路径。"""
    d = dirpath or ensure_dir()
    os.makedirs(d, exist_ok=True)
    p = os.path.join(d, _safe_key(pack.get('key') or pack.get('name')) + '.json')
    with open(p, 'w', encoding='utf-8') as f:
        json.dump(pack, f, ensure_ascii=False, indent=1)
    return p


def load_all(dirpath=None):
    """扫描目录 → {key: GeneratedSkill}。坏文件跳过，不影响其它。"""
    d = dirpath or GEN_DIR
    out = {}
    if not os.path.isdir(d):
        return out
    for fn in sorted(os.listdir(d)):
        if not fn.endswith('.json'):
            continue
        try:
            with open(os.path.join(d, fn), encoding='utf-8') as f:
                pack = json.load(f)
        except Exception:
            continue
        key = str(pack.get('key') or fn[:-5])
        out[key] = GeneratedSkill(pack, key)
    return out


def list_packs(dirpath=None):
    """给界面用：[(key, display, archetype, deck, file)]，坏的跳过。"""
    d = dirpath or GEN_DIR
    rows = []
    if not os.path.isdir(d):
        return rows
    for fn in sorted(os.listdir(d)):
        if not fn.endswith('.json'):
            continue
        p = os.path.join(d, fn)
        try:
            with open(p, encoding='utf-8') as f:
                pk = json.load(f)
        except Exception:
            continue
        rows.append((str(pk.get('key') or fn[:-5]),
                     str(pk.get('display') or pk.get('key') or fn[:-5]),
                     str(pk.get('archetype') or '?'),
                     str(pk.get('deck') or ''), p))
    return rows


def describe(pack):
    """给界面/日志用的一段人话总结。"""
    if not pack:
        return '（没生成出来）'
    lines = []
    lines.append('牌型：%s —— %s' % (ARCH_LABEL.get(pack.get('archetype'), '?'),
                                     pack.get('archetype_why') or ''))
    prof = pack.get('profile') or {}
    order = ['engine', 'extender', 'boss', 'interaction', 'removal',
             'protection', 'resource', 'beater', 'backrow', 'utility']
    groups = ['%s×%d' % (r, prof[r]) for r in order if prof.get(r)]
    lines.append('画像：%s' % (' '.join(groups) or '无'))
    top = sorted((pack.get('summon_pri') or {}).items(),
                 key=lambda x: -x[1])[:5]
    if top:
        lines.append('优先通招：%s' % '、'.join(
            '%s(%d)' % (_name(c), s) for c, s in top))
    top2 = sorted((pack.get('spell_pri') or {}).items(),
                  key=lambda x: -x[1])[:5]
    if top2:
        lines.append('优先发动：%s' % '、'.join(
            '%s(%d)' % (_name(c), s) for c, s in top2))
    if pack.get('n_unknown'):
        lines.append('⚠️ 有 %d 张卡没解析出角色（按中位分处理）'
                     % pack['n_unknown'])
    return '\n'.join(lines)


_NAME_CACHE = {}


def _name(cid):
    """卡名。board.name 内部会自己读 cdb，读不到就退回卡号 —— 界面上
    显示 8 位数字不好看，但**绝不因此失败**，生成器不能因为缺卡库崩。"""
    if cid in _NAME_CACHE:
        return _NAME_CACHE[cid]
    try:
        n = B.name(int(cid))
    except Exception:
        n = None
    if not n or n == str(cid):
        n = str(cid)
    _NAME_CACHE[cid] = n
    return n


_HANDTRAP_CACHE = {}


def looks_handtrap(cid):
    """这张牌是不是**手坑**（它的价值在对手回合，而不是被通招出来）。

    为什么不能只看 `handtrap` 标签：card_kb 是从卡面关键词抽的，实测严重漏抽
    —— 灰流丽(14558127) 一张手坑都没标出来，反而因为卡面写了"从卡组把卡加入
    手卡"被标成 `search` ⇒ 角色 engine ⇒ 通招分 98，等于让 ai 把手坑当起手件打出去。

    所以这里补一条**硬文本**判据：cdb 的 desc 里明写
    「把这张卡从手卡丢弃才能发动」且连带「无效/对方」字样。这是卡面原文，不是猜的。

    🔴 为什么不写成"能从手卡丢弃"就判手坑：暗黑界那类牌是"**被**效果从手卡丢弃"
    才触发的发动机，它们是自己的展开件，降它们的优先级会把整套牌带偏。两条说法在
    中文卡面里差一个"被"字，必须区分。

    🔴 cdb 不在（便携/干净环境）时 card_info 返回 None ⇒ 判不出来 ⇒ 不惩罚。
       宁可漏判，不许硬猜。
    """
    if cid in _HANDTRAP_CACHE:
        return _HANDTRAP_CACHE[cid]
    res = False
    try:
        desc = (B.card_info(int(cid)) or {}).get('desc') or ''
    except Exception:
        desc = ''
    if desc:
        # 两种卡面写法都要收：效果遮蒙者是「从手卡送去墓地」，灰流丽/幽鬼兔是
        # 「从手卡丢弃才能发动」。实测这条在整个 cdb 里只命中 12 张，
        # 全是名副其实的手坑（精度够，不会误伤展开件）。
        cost = ('从手卡丢弃才能发动' in desc) or ('从手卡送去墓地' in desc)
        res = cost and ('无效' in desc or '对方' in desc or '对手' in desc)
    _HANDTRAP_CACHE[cid] = res
    return res


# ================================================================ 运行时 skill
class GeneratedSkill(object):
    """自动生成出来的卡组战术包。

    🔴 这里**故意不去继承** skills.DeckSkill：那会造成 skill_gen → skills
    的反向依赖，而 skills 又要加载 skill_gen 的产物，形成循环导入。
    决策路由只要求对象有 `.decide(message, parsed, state, hint)` 和
    `.NAME`，duck typing 足够（连 combos.wrap 也只看这两样）。
    """

    def __init__(self, pack, key=None):
        self.pack = pack
        self.NAME = key or str(pack.get('key') or 'generated')
        p = pack or {}
        self.summon_pri = {int(k): v for k, v in (p.get('summon_pri') or {}).items()}
        self.spell_pri = {int(k): v for k, v in (p.get('spell_pri') or {}).items()}
        self.set_pri = {int(k): v for k, v in (p.get('set_pri') or {}).items()}
        self.hand_pri = {int(k): v for k, v in (p.get('hand_pri') or {}).items()}
        self.spsummon_prefer = tuple(int(c) for c in (p.get('spsummon_prefer') or []))
        self.archetype = str(p.get('archetype') or '')
        self.scripts = None       # 没剧本；combos 汇总时会跳过它

    # ------------------------------------------------------------
    def decide(self, message, parsed, state, hint):
        try:
            if message == 'SelectIdleCmd':
                return self._idle(parsed, state)
            if message == 'SelectBattleCmd':
                return self._battle(parsed, state)
        except Exception:
            # 兜底兜底：战术包出错绝不能炸整局，退让给规则基础
            return None
        return None

    def _idle(self, parsed, state=None):
        # 终端偏好：优先把打得过的额外卡组终端先做出来。写在 parsed 上，
        # 让 tactics 的同步 ruler 自己取（不能抢先返回 SpSummon，会打乱顺序）。
        if self.spsummon_prefer and isinstance(parsed, dict):
            try:
                parsed['_spsummon_prefer'] = self.spsummon_prefer
            except Exception:
                pass
        # 决策骨架与手写战术包完全一致 —— 只换"数据"（优先级表），
        # 所以自动生成的包同样享受全部自残闸门 / 清后场 / 盖放守备守卫。
        # 规划器开关与手写战术包走同一个出口（见 skills._idle_smart）。
        from combo_skills.skills import _idle_smart
        return _idle_smart(parsed, state, self.NAME,
                           summon_pri=self.summon_pri,
                           set_pri=self.set_pri,
                           activate_pri=self.spell_pri)

    def _battle(self, parsed, state=None):
        return T.choose_battle(parsed, state)
