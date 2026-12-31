"""卡用法表（card notes）：逐卡告诉决策层「这张卡怎么用、什么时点发」。

## 为什么要有这一层

`activate_pri` / `summon_pri` 只是「一张卡有多重要」的**一个数字**，说不了：

  · 该在**通招之前**发还是之后发（六武之门/团结必须先摆，否则这次召唤
    不产指示物 —— 真局 #2 实测：手里有门，AI 直接通召影武者）；
  · 同一张卡的**多个起动效果**该选哪一个（六武之门 desc=0 是"2个指示物
    加攻"，desc=1 是"4个指示物检索"；真局 #62/#67 连开两次加攻，把
    攒了 4 个的指示物浪费光）；
  · 这张卡**什么条件下根本不该发**（诸刃的活人剑术是陷阱，对方回合发动
    = 送两只怪 + 结束阶段吃合计攻击力的伤害）。

## 分层（和剧本一致）

    card_notes/generic.json        通用战术层：泛用卡，所有战术包共享
    card_notes/<战术包>.json        战术包层：专属卡，同名卡覆盖通用层

泛用卡（旋风/安全地带/激流葬…）**只在 generic 里写一次**，各战术包不重复
配置；战术包只写自己独有的卡。合并规则是浅覆盖：战术包里有这张卡就整条
换掉，没有就沿用通用层。

## 字段

    name      卡名（给人看的，缺失时用 board.name() 兜底）
    use       一句话用法（写进说明文档，也给排查时看）
    order     'pre'   通招前先摆（**仅当从手卡发动这张卡本身时**生效）
              'post'  通招之后才考虑（默认）
              'never' 一次都不主动发动（主阶段 / 连锁 / "要发动吗"三处都拦）
    target    目标该指向谁：'opp_monster' / 'opp_field' / 'opp_st_hit' / 不写=不限
              🔴 见 target_block_reason()：一批卡的效果是「以场上一只表侧怪
                 为对象」，合法目标**包含自己**。对手场上没有表侧怪时发动，
                 唯一的后果就是拿自己开刀（月之书盖掉自己的同调素材、
                 缘把自己弹回手还赔上 2 张墓地）。
              `opp_st_hit` = 「拆后场」专用（旋风）：只点对手**里侧盖放**的
                 魔陷，或表侧表示的**永续魔法/装备/场地/永续陷阱**；
                 表侧的通常魔法（光之护封剑那种）逐张点名除外。见 st_hittable()。
    when      卡级闸门，条件见 cond_ok() 支持的关键字
    effects   多效果取舍：{'<效果序号>': {'use','when','priority'}}
              效果序号 = Activate 项 desc 的低 4 位（desc = card_id*16 + idx）

    优先级数字越大越先发；effects 里写了 priority 就压过 activate_pri。

## 效果序号的来源（实测，别猜）

    desc = card_id * 16 + effect_index
    例：27970830 * 16 = 447533280 → 六武之门效果 0（加攻）
        447533281                → 六武之门效果 1（检索）

  ⚠️ `desc == 0` 表示「发动这张卡本身」（通常是从手卡里打出来），
     不是「效果 0」——effect_index() 会返回 None。
"""
import io
import json
import os
from combo_skills import tuning as _TU
from combo_skills import card_roles as _R

_DIR = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                    'card_notes')

# 「拆后场」的逐张例外：表侧待着、但**不值得**用旋风点掉的卡。
#   72302403 光之护封剑 —— 通常魔法（type 0x2），靠自身效果在场上留 3 回合；
#   用户 2026-10-29 明确要求排除它（它的攻击封锁对六武众反而是好事，
#   而且它自己会走，拆它等于浪费一张旋风）。
ST_NEVER = frozenset((72302403,))

_CACHE = {}


def _read(fn):
    p = os.path.join(_DIR, fn)
    if not os.path.exists(p):
        return {}
    try:
        with io.open(p, encoding='utf-8') as fh:
            d = json.load(fh)
    except Exception:
        return {}
    if not isinstance(d, dict):
        return {}
    # 下划线开头的是说明/注释键，不是卡
    return {k: v for k, v in d.items()
            if not k.startswith('_') and isinstance(v, dict)}


def _layer_of(raw, layer):
    """给一层的原始条目打上来源标记（每个字段各自记一层）。

    `_src` 是**字段级**来源（A2 溯源面板、priority 例外都靠它）；
    `_from` 是**条目级**来源（= 这一层有没有这张卡的条目），保持旧语义不动。
    """
    out = {}
    for cid, v in raw.items():
        e = dict(v)
        e['_src'] = dict((k, layer) for k in v if not k.startswith('_'))
        e['_from'] = layer
        out[cid] = e
    return out


def _global_on():
    """用户 2026-11-01 的架构：卡用法全局唯一。默认开；YGO_CARD_NOTES_GLOBAL=0 回退旧分层。"""
    v = os.environ.get('YGO_CARD_NOTES_GLOBAL', '1')
    return str(v).strip().lower() not in ('0', 'false', 'off', 'no')


def pack_cards(skill_key):
    """某个战术包「包含哪些卡」的名单（packs/<包>.json）。兼容旧包层 {cid:{...}}。"""
    p = os.path.join(_DIR, 'packs', '%s.json' % skill_key)
    if os.path.exists(p):
        try:
            with io.open(p, encoding='utf-8') as fh:
                d = json.load(fh)
            return set(str(c) for c in (d.get('cards') or []))
        except Exception:
            return set()
    return set(_read('%s.json' % skill_key).keys())


def _load_global(skill_key=None):
    """全局单档案：一张卡一条，**任何战术包都读到同一份**。

    🔴🔴 这里**绝不能**按包名单过滤。踩过一次：
       六武众名单里没有「旋风」，过滤后 `get(旋风,'six_samurai')` 返回 {}
       ⇒ 拆后场闸门整条失效，AI 开始拿旋风吹对手表侧速攻魔法
       （test_anti_waste「月之书 → 不吹」当场挂）。
       名单只用来决定**界面上显示哪些卡**（kb_panel/kb_store 负责），
       不参与决策 —— AI 抽到什么卡就得会用什么卡。
    """
    raw = _read('all.json')
    if not raw:
        return _load_legacy(skill_key)
    table = {}
    for cid, v in raw.items():
        e = dict(v)
        e['_src'] = dict((k, 'global') for k in v if not k.startswith('_'))
        e['_from'] = 'global'
        table[cid] = e
    return table


def _load_legacy(skill_key=None):
    table = _layer_of(_read('generic.json'), 'generic')
    if skill_key:
        over = _read('%s.json' % skill_key)
        for cid, ov in over.items():
            src = dict((k, skill_key) for k in ov if not k.startswith('_'))
            if cid not in table:
                e = dict(ov)
                e['_src'] = src
                e['_from'] = skill_key
                table[cid] = e
                continue
            e = table[cid]
            e.update(dict((k, v) for k, v in ov.items()
                          if not k.startswith('_')))
            e['_src'].update(src)
            e['_from'] = skill_key
    return table


def load(skill_key=None):
    """加载合并后的卡表。skill_key=None 只返回通用层。

    结果按 skill_key 缓存 —— 决策层每一步都会问，不能每次都读盘。

    🔴 合并粒度是**字段级**，不是整条替换。战术包里只写要改的字段，
       其余自动继承通用层。以前 `table.update(over)` 是整条顶掉，包作者
       必须把 `use` 也重抄一遍（实测 meta_beat 的 黑洞/安全地带/死者苏生/
       强欲而谦虚之壶 四张就是这么被整条重写的）。

       🔴 为什么这不会改变现有行为：那 4 条现在每个字段都有值，字段级合并
          结果和整条替换完全一致。改的是**以后新增条目**的手感。
       🔴 但顺手修掉一个潜伏的坑：以后若包里只为某张卡改了 `use`（没写
          priority），旧逻辑下 `_from=包` 会让**通用层的 priority** 去压
          卡组优先级表 —— 这正是 9.7% vs 41.9% 那次事故的形状。现在
          `from_pack(..., field='priority')` 只看 priority 字段自己的来源。

    `YGO_CARD_NOTES=0` 可以整体关掉这一层（A/B 对比、以及怀疑这层
    在某个卡组上帮倒忙时的急救开关）。关掉后所有调用返回空表，
    决策完整退回改动前的行为。
    """
    if not _TU.flag('YGO_CARD_NOTES'):
        return {}
    ck = ('g' if _global_on() else 'l') + (skill_key or '')
    if ck in _CACHE:
        return _CACHE[ck]
    table = _load_global(skill_key) if _global_on() else _load_legacy(skill_key)
    _CACHE[ck] = table
    return table


def from_pack(note, skill_key=None, field=None):
    """这条说明是不是**战术包自己**写的（而不是继承自通用层）？

    field=None（默认）→ 旧的**条目级**判断：这个包有没有这张卡的条目。
    field='priority'  → **字段级**判断：priority 这个值本身是不是包写的。

    🔴 用途：只有战术包自己写的 `priority` 才有权覆盖卡组的 activate_pri 表。
       通用层里的 priority 只用来给「没有优先级表的卡组」兜底 —— 否则
       40 盘实测 9.7% vs 41.9%：通用层把旋风/地碎/月之书/黑洞全放开了，
       而这套牌本来就不主动发它们。

    🔴 优先用 field= 版本。条目级判断有个坑：包里只为某张卡改了 `use`
       却没写 priority 时，条目级会返回 True，于是**通用层的 priority**
       被拿去压卡组优先级表 —— 事故形状同上。
    """
    if field == 'priority' and _global_on():
        # 全局单档案下：priority 是否由用户/包显式写过（迁移时记的 _pri_active）。
        return bool((note or {}).get('_pri_active'))
    if field:
        return field_from(note, field, skill_key)
    src = (note or {}).get('_from')
    if not src:
        return False
    return src != 'generic' and src == skill_key


def field_from(note, field, skill_key=None):
    """`note[field]` 这个值来自战术包自己（而不是继承通用层）吗？"""
    src = (note or {}).get('_src') or {}
    got = src.get(field)
    if got is None or got == 'generic':
        return False
    return True if skill_key is None else got == skill_key


def explain(cid, skill_key=None):
    """溯源：这张卡每个字段各来自哪一层。给「打法」页的来源列用。

    返回 {'use': 'meta_beat', 'order': 'generic', ...}；没这条卡返回 {}。
    """
    return dict(load(skill_key).get(str(int(cid)), {}).get('_src') or {})


def origin(cid, skill_key=None):
    """这张卡的条目在**哪几层**出现过：'包覆盖' / '包新增' / '通用' / '未配置'。

    给「打法」页的来源列用 —— 用户一眼看到这张卡到底以哪层为准。
    """
    if _global_on():
        return '已配置' if get(cid, skill_key) else '未配置'
    try:
        k = str(int(cid))
    except (TypeError, ValueError):
        return '未配置'
    in_gen = k in _read('generic.json')
    in_pack = bool(skill_key) and k in _read('%s.json' % skill_key)
    if in_pack and in_gen:
        return '包覆盖'
    if in_pack:
        return '包新增'
    return '通用' if in_gen else '未配置'


def reload_all():
    """测试用：清缓存（改了 json 不必重启进程）。"""
    _CACHE.clear()


def get(cid, skill_key=None):
    """取一张卡的说明；没配置返回空 dict（= 完全沿用旧行为）。"""
    try:
        return load(skill_key).get(str(int(cid))) or {}
    except (TypeError, ValueError):
        return {}


def order_of(cid, skill_key=None):
    return (get(cid, skill_key).get('order') or 'post').lower()


def no_chain_of(cid, skill_key=None):
    """这张卡在**连锁时点 / "要发动吗"确认**时也不许发？

    🔴 为什么不能拿 `order: never` 顶替：`never` 的原意是「别主动发」——
       手坑（D.D.乌鸦 / 效果遮蒙者）写的正是这个，而它们唯一的正确用法
       恰恰是**在对手的连锁里丢出去**。2026-10-25 实测踩过：把 `never`
       一并用在连锁闸门上，meta_beat 40 局里 `blk_note_order` 143 次
       （3.58/局）—— 等于把两个手坑全废了。

       所以要另立一个字段：只有「代价大到任何时候都不该付」的卡才写
       `no_chain: true`（究极·背水之阵：PayLPCost(lp-100)）。
    """
    return bool(get(cid, skill_key).get('no_chain'))


def target_of(cid, skill_key=None):
    """这张卡的**目标该指向谁**（'opp_monster' / 'opp_field' / 'opp_st_hit' / None）。

    为什么要单独一个字段：`when` 管的是"局面值不值得发"，管不了
    "目标是谁"。一批卡的效果是「以场上 1 只表侧怪为对象」，合法目标
    **包含自己** —— 对手场上没有表侧怪时，发动的唯一后果就是拿自己
    开刀：

      · 月之书 14087893 —— 开局对手只盖了一只怪（里侧，不是合法目标），
        AI 却发了，把自己刚通召的阴鬼盖上 → 2+3 出紫炎的同调直接断。
      · 真六武众-缘 75116619 —— 除外墓地 2 只六武众，把**自己**弹回手。
        一只 1900 的怪换 2 张墓地，还顺手把诸刃/背水的素材掏空。

    `when.min_opp_monsters` 拦不住这两种：里侧盖放的怪在 state 里
    也算"怪兽"（`opp_monsters()` 不区分表里），必须查表侧。
    """
    t = (get(cid, skill_key).get('target') or '').lower()
    return t or None


def stack_of(cid, skill_key=None):
    """这张卡对**同一目标**重复施加时，效果会不会叠加（'no' / 'yes' / None）。

    用户 2026-10-29 的规则：「如果效果叠加后没有变化则不要重复选择同一个对象」。
    两类卡必须分开：

      · 安全地带 38296564 —— 同一只怪装第二张，保护范围一点没变 ⇒ `stack: no`。
      · 恶魔之斧 40619825 —— 同一只怪装两张，攻击力 +1000 叠一次 ⇒ `stack: yes`。

    不填 = 不知道 = **不限制**（新规则只在知识库明确写了 no 的卡上生效，
    和"新代码一律并行旧代码"的约定一致）。
    """
    v = (get(cid, skill_key).get('stack') or '').strip().lower()
    return v or None


def dup_block_reason(cid, board, skill_key=None):
    """「再发一次也不会有任何变化」→ 返回原因；否则 None。

    🔴 判据（在没有装备关系的情况下能做到的最准的版本）：
       假设**同名卡都铺在不同的怪上**（对 AI 最有利的解释），
       只有当「我方场上同名表侧卡数 >= 可作为目标的怪兽数」时，
       才断言"再发必然重复"。

       1 只怪 + 场上 1 张安全地带 → 1>=1 拦（正是用户抱怨的情况）
       2 只怪 + 场上 1 张安全地带 → 放行（保护第二只，有意义）
       2 只怪 + 场上 2 张安全地带 → 拦

    ⚠️ 为什么拿不到"它到底挂在谁身上"：`MSG_UPDATE_DATA` 的 query_flags
       是 `0x00e81fff`，**不含 QUERY_EQUIP_CARD(0x4000)**，引擎也不发
       独立的 MSG_EQUIP（实测 40+ 局，msg 93 一次都没出现）。协议层按铁律
       不动，所以只能退到上面这个保守判据 —— 它只会**少拦**，不会误拦。
    """
    if stack_of(cid, skill_key) != 'no':
        return None
    try:
        cid = int(cid)
    except (TypeError, ValueError):
        return None
    try:
        same = [c for c in board.my_faceup('szone') if c == cid]
        if not same:
            return None
        tg = board.my_faceup('mzone')
        if tg and len(same) >= len(tg):
            return 'dup_same_target'
    except Exception:
        # 局面读不到 → 不插手
        return None
    return None


def st_hittable(cid, pos=0):
    """「拆后场」这一击**该不该点这张卡**（旋风，2026-10-29 用户指定）。

    用户的规则（原话）：
      「旋风这张卡仅选择对方场上的背面覆盖的魔法陷阱卡以及正面表示的：
        永续魔法卡、装备卡、场地魔法卡、永续陷阱卡使用（光之护封剑除外）」

    ⇒ 里侧盖卡**一律**可拆（不知道是什么，但拆了不亏）；
      表侧只拆**会一直留场**的那四类（`card_roles.is_permanent_st`）；
      表侧通常魔法里唯一值得点的是光之护封剑，而它被点名**排除**。

    ⚠️ `pos` 缺失（0）时按**卡号**判断、判不出来就不点 —— 这里和
       `Board._faceup_ids()` 的"不知道就当表侧"相反：那条是防止闸门
       静默失效，这条是防止**主动多杀一张不该杀的**。
    """
    try:
        pos = int(pos or 0)
    except (TypeError, ValueError):
        pos = 0
    if pos & 0xA:                      # POS_FACEDOWN_ATTACK 0x2 / _DEFENSE 0x8
        return True
    try:
        cid = int(cid or 0)
    except (TypeError, ValueError):
        cid = 0
    if not cid:
        return False
    if cid in ST_NEVER:
        return False
    return _R.is_permanent_st(cid)


def opp_st_targets(board):
    """对手后场里**现在就能拆**的卡有几张：[(seq, cid, pos)]。

    给 `target='opp_st_hit'` 的闸门用（没有合法目标就别发动，别炸自己）。

    🔴 里侧的主判据是 **`cid == 0`**：对手盖放的魔陷，服务器下发的卡号
       就是 0（`duel_state._ids` 的注释写着这条规则，`Board.opp_hidden()`
       也是这么数里侧怪的）。
    ⚠️ 姿势表只作补充：① 有些报文拿不到 `zone_pos`（那边没有也正常）；
       ② `szone` 里有空格子时 `p1['szone']` 是**压过的列表**，和 `zone_pos`
       的真 seq 对不齐 —— 所以只在"数量对得上"时才按 seq 取姿势。
       对不齐但姿势表里确实有里侧 ⇒ 仍然算"有目标"（宁可多看一眼）。
    """
    try:
        ids = board.opp_szone()
        pm = board._pos_map('opp', 'szone')
        aligned = bool(pm) and len(pm) == len(ids)
        out = []
        for seq, cid in enumerate(ids):
            pos = (pm.get(seq) or 0) if aligned else 0
            try:
                down = bool(int(pos) & 0xA)
            except (TypeError, ValueError):
                down = False
            if down or not cid:
                out.append((seq, 0, 0x8))          # 里侧盖卡：一律可拆
            elif _R.is_permanent_st(cid) and cid not in ST_NEVER:
                out.append((seq, cid, 0x5))        # 表侧永续/装备/场地
        if out:
            return out
        if any(int(v or 0) & 0xA for v in pm.values()):
            # 姿势表说有里侧，但和卡号列表对不齐（有空格子）：仍算有目标
            return [(0, 0, 0x8)]
    except Exception:
        return []
    return out


def filter_st_candidates(cards, state, cid, skill_key=None):
    """『拆后场』的**选目标**过滤：只留对手后场里拆得掉的卡。

    闸门（`target_block_reason`）管"该不该发"，这里管"点哪一张" ——
    两件事必须都做：旋风的效果范围是**双方**的魔陷，SelectCard 的候选
    里一定有自家后场（2026-10-25 实测就是这么炸掉自己荒行的），
    光有闸门拦不住选目标。

    返回 `(候选, 剔掉的张数)`。**剔完是空的就原样返回** —— 这时卡已经
    发动了，硬塞一张非法目标只会让引擎拒收；交回旧排序至少还能走完流程。
    """
    if not cards or target_of(cid, skill_key) != 'opp_st_hit':
        return cards, 0
    me = (state or {}).get('mySeat')
    keep = []
    for c in cards:
        con = c.get('con')
        loc = c.get('loc')
        # 只要对手的卡（con 是服务器座位号，和 mySeat 同轴）
        if me is not None and con is not None and (int(con) & 1) == (int(me) & 1):
            continue
        # 只认魔陷区（0x08）；其它区域的候选不该出现在这个效果里
        if loc is not None and int(loc) != 0x08:
            continue
        if not st_hittable(c.get('id'), c.get('pos')):
            continue
        keep.append(c)
    if not keep:
        return cards, 0
    return keep, len(cards) - len(keep)


def target_block_reason(cid, board, skill_key=None, chain=False):
    """目标约束不满足时返回原因（字符串），满足返回 None。

    只做**目标有没有**的判断，不做"值不值得"（那是 when 的事）。

    🔴 `chain=True`（连锁时点）只判 `opp_st_hit` 这一类：
       连锁的瞬间 `opp_mzone` 是**旧的**（`MSG_UPDATE_DATA` 还没来），
       真要按"对手有没有表侧怪"判，月之书会把「盖掉对手刚同调出来的怪」
       这条标准用法整条废掉（实测这一条就挂）。后场不受召唤影响，
       而且旋风这类卡正是要在连锁里用的，所以单独给它开。
    """
    t = target_of(cid, skill_key)
    if not t:
        return None
    if chain and t != 'opp_st_hit':
        return None
    try:
        if t == 'opp_monster':
            # 效果只认表侧怪兽 ⇒ 对手没有表侧怪时，目标只能是自己
            if not board.opp_faceup_monsters():
                return 'no_opp_faceup_monster'
        elif t == 'opp_field':
            # 怪兽区或魔陷区任一有表侧卡就算有目标（银河旋风这类）
            if not (board.opp_faceup('mzone') or board.opp_faceup('szone')):
                return 'no_opp_faceup'
        elif t == 'opp_st_hit':
            # 只认"拆得掉"的后场：里侧盖卡 / 表侧永续·装备·场地·永续陷阱
            if not opp_st_targets(board):
                return 'no_opp_st_target'
    except Exception:
        # 拿不到局面（state 缺字段）→ 不插手，交回原来的闸门
        return None
    return None


def effect_index(c, cid=None):
    """Activate 项对应这张卡的第几个起动效果；不是「卡的效果」返回 None。

    desc 编码见模块开头。用 cid 校验高位——防止把别的编码（某些 lua 用
    自定义 description 字符串）误读成效果序号。
    """
    try:
        d = int(c.get('desc') or 0)
    except (TypeError, ValueError):
        return None
    if d <= 0:
        return None
    cid = int(cid if cid is not None else c.get('id') or 0)
    if cid and (d >> 4) != cid:
        return None
    return d & 0xF


def effect_spec(cid, eff, skill_key=None):
    """取某个效果的配置；没配置返回空 dict。"""
    if eff is None:
        return {}
    return (get(cid, skill_key).get('effects') or {}).get(str(eff)) or {}


# ---- 条件求值 ----

def _max_atk(board):
    """我方场上最高的原始攻击力。Board.my_monsters() 给的是卡号（不是 dict）。"""
    from . import board as _B
    best = 0
    for c in board.my_monsters():
        cid = c.get('id') if isinstance(c, dict) else c
        v = _B.atk(cid) or 0
        if v > best:
            best = v
    return best


# =====================================================================
# 事件类条件（2026-10-29 用户要求「条件下拉再加更多选择」）
#
# 和 `min_opp_monsters` 这类**场面**条件不同，这几条看的是「刚刚发生了什么」：
# 谁发动的、从哪发动、发的是什么、指定了谁、怎么召唤的、什么阶段。
# 数据全部来自 duel_state 的事件字段（MSG_CHAINING=70 / BECOME_TARGET=83 /
# SUMMONED=61·63·65 / PHASE=41 / DAMAGE_STEP=113·114）。
#
# 🔴 它们必须能**在连锁时点判**（`chain=True`）：手坑（D.D.乌鸦 / 效果遮蒙者）
#    只在 SelectChain 里出现，走不到主阶段那条路。而场面条件在连锁时点是
#    不可信的（对手刚特召的怪还没进 state），所以两组条件分开处理。
# =====================================================================

PHASE_BITS = {'draw': 0x01, 'standby': 0x02, 'main': 0x04,
              'battle': 0x08, 'main2': 0x10, 'end': 0x20}

# 引擎 LOC 位（duel_state 里的常量，这里不 import 是为了不让知识层依赖协议层）
_LOC_HAND, _LOC_FIELD = 0x02, (0x04, 0x08)
_LOC_GRAVE, _LOC_DECK, _LOC_BANISHED, _LOC_EXTRA = 0x10, 0x01, 0x20, 0x40

ACT_FROM_BITS = {
    'hand': (_LOC_HAND,),
    'field': _LOC_FIELD,
    'grave': (_LOC_GRAVE,),
    'deck': (_LOC_DECK,),
    'banished': (_LOC_BANISHED,),
    'extra': (_LOC_EXTRA,),
}
ACT_TARGETS = ('opp_grave', 'my_grave', 'opp_field', 'my_field')
SUMMON_KINDS = ('normal', 'special', 'extra', 'flip')
ACT_KINDS = ('monster', 'spell', 'trap')


def note_declares_chain(cond):
    """这条 `when` 有没有**显式**写"对手正在干什么/什么阶段"？

    用途：用户把条件写死成「只在对手从场上发动怪兽效果时」这种程度，
    就不该再被 `negate_worth`（"这次交康值不值"）之类的启发式否掉 ——
    用户的话优先于我的估值。见 tactics.choose_chain。
    """
    if not isinstance(cond, dict):
        return False
    return any(k in cond for k in
               ('opp_act_from', 'opp_act_kind', 'opp_act_targets',
                'opp_summon_kind', 'phase'))


def note_proves_target(cond):
    """这条 `when` 有没有断言"对手这次具体在干什么"（从而证明目标存在）？

    🔴 和 `note_declares_chain` 的区别：`phase=battle` 也说明不了目标在哪，
    只有 `opp_act_kind` / `opp_act_from` / `opp_act_targets` 才等于
    "刚上链那张是对手的、它就在场上 / 它指定过某张卡"。
    用途见 tactics.activate_block_reason(event_proven=)。
    """
    if not isinstance(cond, dict):
        return False
    return any(k in cond for k in
               ('opp_act_kind', 'opp_act_from', 'opp_act_targets'))


def _evt_ok(cond, board):
    """事件类条件求值。空 = 满足；任一键信息不足 → 不满足（保守）。"""
    keys = ('phase', 'opp_act_from', 'opp_act_kind', 'opp_act_targets',
            'opp_summon_kind')
    if not any(k in cond for k in keys):
        return True
    st = getattr(board, 'state', None) or {}

    if 'phase' in cond:
        want = str(cond['phase'] or '').lower()
        if want == 'damage':
            # 伤害步骤不是 NEW_PHASE 的一种（只在战斗阶段的子步骤里），
            # 只能靠 113/114 的标记。
            if not st.get('inDamageStep'):
                return False
        else:
            bit = PHASE_BITS.get(want)
            if bit is None:
                return False
            try:
                if not (int(st.get('phase') or 0) & bit):
                    return False
            except (TypeError, ValueError):
                return False

    if 'opp_act_from' in cond:
        # 「对方**发动**的」⇒ 只认刚上链的那张是对手的卡（70 的 ctrl）。
        if st.get('lastChainSeat') != 1:
            return False
        loc = st.get('lastChainLoc')
        if loc is None:
            return False
        try:
            loc = int(loc)
        except (TypeError, ValueError):
            return False
        if not (loc & sum(ACT_FROM_BITS.get(str(cond['opp_act_from']).lower(),
                                           (0,)))):
            # 多个位按位与；用 sum 是因为这些位互不重叠
            return False

    if 'opp_act_kind' in cond:
        if st.get('lastChainSeat') != 1:
            return False
        cid = st.get('lastChainCode')
        if not cid:
            return False
        want = str(cond['opp_act_kind']).lower()
        from . import board as _B
        ci = _B.card_info(int(cid))
        if ci is None:
            return False
        t = ci['type']
        have = 'monster' if t & 0x1 else ('spell' if t & 0x2 else
                                         ('trap' if t & 0x4 else ''))
        if have != want:
            return False

    if 'opp_act_targets' in cond:
        want = str(cond['opp_act_targets']).lower()
        if want not in ACT_TARGETS:
            return False
        seat = 1 if want.startswith('opp') else 0
        locs = (_LOC_GRAVE,) if want.endswith('grave') else _LOC_FIELD
        if not any(t.get('side') == seat and t.get('loc') in locs
                   for t in (st.get('lastTargets') or [])):
            return False

    if 'opp_summon_kind' in cond:
        want = str(cond['opp_summon_kind']).lower()
        if want not in SUMMON_KINDS:
            return False
        if st.get('lastSummonSeat') != 1:
            return False
        kind = (st.get('lastSummonKind') or '').lower()
        if want == 'extra':
            # 从额外卡组特召：62 的 loc 实测恒为 MZONE（卡已经搬过去了），
            # 所以只能按卡的类型位反推（融合/同调/超量/连接）。
            if kind != 'special':
                return False
            from . import card_roles as _CR
            try:
                if not _CR.is_extra(int(st.get('lastSummonCode') or 0)):
                    return False
            except Exception:
                return False
        elif kind != want:
            return False

    return True


def kill_worthy(board, parsed=None, gain=500):
    """加上这 500 攻，能**改变本回合的战斗结果**吗？

    判据是「本来打不过、加了才打得过」，而不是「加了以后打点更高」——
    指示物是稀缺资源（4 个 = 一张检索），只是多打点血远不值。

      · 本回合不能进战阶：加了也没机会用（第一回合就是这个情况）
      · 对方回合：我方不会攻击，加攻毫无意义（真局 #62/#67 就是这么亏的）
      · 对手空场：直击本来就过，多 500 只是多打点血
      · 本来就打得过：这 500 不改变结果
      · 对手威胁算不出来：不敢赌
    """
    if parsed is not None and not parsed.get('can_battle'):
        return False
    if board.turn_player != 0:
        return False
    top = _max_atk(board)
    if not top:
        return False
    if not board.opp_monsters():
        return False
    thr = board.opp_threat()
    if thr is None:
        return False
    # 🔴 关键是这一行：必须"这 500 是从打不过到打得过的那 500"
    return top <= thr < top + gain


def cond_ok(cond, board, parsed=None, skill_key=None, chain=False):
    """条件是否满足。空条件 = 满足。

    支持和 combo `when` 同名的那套关键字，避免再造一套 DSL：
        turn: 'me' | 'opp'
        min_my_monsters / max_my_monsters
        min_opp_monsters / max_opp_monsters
        min_opp_backrow / max_opp_backrow
        min_my_backrow / max_my_backrow
        can_battle: bool
        kill: bool        （见 kill_worthy）
        turn: 'me' | 'opp'
        min_grave_setcode: {'103d': 4}  —— 我方墓地里属于该系列的卡数
                          下限（十六进制 setcode 字符串作键）。用来防
                          「以墓地资源为代价」的效果把素材掏空。
        asceticism_consumable: true  —— 六武众的荒行专用「消耗证明」：
                          场上得有能被同调/叠放消耗掉的目标 +
                          卡组里有同攻不同名的对子。见 asceticism.py

    ---- 事件类（2026-10-29 新增，见 _evt_ok；**连锁时点也生效**）----
        phase: 'draw'|'standby'|'main'|'battle'|'main2'|'end'|'damage'
                         当前阶段（damage = 伤害步骤，靠 113/114 判）。
                         阶段属于回合玩家 ⇒ 「我方/对方某阶段」= turn + phase 两条。
        opp_act_from: 'hand'|'field'|'grave'|'deck'|'banished'|'extra'
                         对手这次**发动**的效果是从哪来的（70 的 loc）
        opp_act_kind: 'monster'|'spell'|'trap'   对手这次发动的是什么
        opp_act_targets: 'opp_grave'|'my_grave'|'opp_field'|'my_field'
                         对手这次的效果**指定了哪个区域的卡**（83）
        opp_summon_kind: 'normal'|'special'|'extra'|'flip'
                         对手这次**召唤**的种类（61/63/65；extra 按类型位判）

        这几条按「能验证才成立」处理：拿不到事件字段（None）一律当**不满足**。
        宁可少发一次（手坑留手里），也不能瞎发一次。

    🔴 `chain=True`（SelectChain 时点）**只检查"回合归属"**，场面类条件
       全部跳过。理由和 `activate_block_reason(chain=True)` 是同一条：
       对手刚特召的怪要等 MSG_UPDATE_DATA 才进 state，而 SelectChain 在
       NEW_CHAIN 时就来了 —— 这时 `opp_n` 恒 0，按它判"对手空场"会把
       激流葬/黑洞这类标准解场全废掉（2026-10-25 实测 14 次误拦）。
       `turnPlayer` 不受这个滞后影响，所以它信得过 —— 诸刃"只能自己回合"
       这条正是靠它生效的。
    """
    if not cond:
        return True
    if not isinstance(cond, dict):
        return True

    t = cond.get('turn')
    if t == 'me' and board.turn_player != 0:
        return False
    if t == 'opp' and board.turn_player == 0:
        return False
    # 🎯 事件类条件（谁发动/从哪/发什么/指定了谁/怎么召唤/什么阶段）在
    #    **连锁时点同样有效** —— 它们来自事件消息，不受"对手刚特召的怪
    #    还没进 state"那个滞后影响。手坑只有这一条路能判。
    if not _evt_ok(cond, board):
        return False
    if chain:
        # 🔴 连锁时点只信「不依赖最新场面」的条件。场上怪兽要等
        #    MSG_UPDATE_DATA 才进 state（见下），但**墓地**是 MSG_MOVE
        #    即时更新的，所以 `min_grave_setcode` 这类资源条件照样可信 ——
        #    这条对真六武众-缘很关键：它除外墓地 2 张六武众，连锁时点
        #    同样要守住"墓地还剩够不够"。
        return _grave_ok(cond, board)

    pairs = (
        ('min_my_monsters', lambda: len(board.my_monsters()), True),
        ('max_my_monsters', lambda: len(board.my_monsters()), False),
        ('min_opp_monsters', lambda: len(board.opp_monsters()), True),
        ('max_opp_monsters', lambda: len(board.opp_monsters()), False),
        ('min_opp_backrow', lambda: board.opp_backrow(), True),
        ('max_opp_backrow', lambda: board.opp_backrow(), False),
        ('min_my_backrow', lambda: len(board.my_szone()), True),
        ('max_my_backrow', lambda: len(board.my_szone()), False),
    )
    for k, fn, is_min in pairs:
        if k not in cond:
            continue
        try:
            want = int(cond[k])
        except (TypeError, ValueError):
            continue
        have = fn()
        if is_min and have < want:
            return False
        if not is_min and have > want:
            return False

    if 'can_battle' in cond:
        got = bool((parsed or {}).get('can_battle'))
        if bool(cond['can_battle']) != got:
            return False

    if 'kill' in cond:
        if bool(cond['kill']) != kill_worthy(board, parsed):
            return False

    # 荒行的「消耗证明」：被选中的 tc 今天必须离场，否则就是白炸一只怪。
    # 判据全部在 asceticism.py（三条事实来自 c27821104.lua：当前攻比较、
    # 排除同名、结束阶段炸的是 tc 而不是新特招那只）。
    if cond.get('asceticism_consumable'):
        from . import asceticism as _ASC
        if not _ASC.gate_ok(board, parsed)[0]:
            return False

    return _grave_ok(cond, board)


def _grave_ok(cond, board):
    """墓地系列计数：{'103d': 4} = 我方墓地至少有 4 张「六武众」。

    🔴 这是「以墓地卡为代价」的效果的护栏。真六武众-缘除外墓地 2 只
       六武众，用户实测出现过"它把墓地掏空 → 背水之阵没怪可特招"。
       这类效果的真实代价不在当回合的场面上，而在把后续翻盘资源花掉，
       所以至少要留够下一次诸刃（2 只）的量。
    """
    spec = cond.get('min_grave_setcode')
    if isinstance(spec, dict) and spec:
        from . import board as _B
        grave = board.my_grave()
        for k, n in spec.items():
            try:
                sc = int(str(k), 16)
                want = int(n)
            except (TypeError, ValueError):
                continue
            have = sum(1 for cid in grave if _B.is_setcode(cid, sc))
            if have < want:
                return False

    return True
