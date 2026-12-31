import random

from combo_skills import protocol as P
from combo_skills import board as B
from combo_skills import tactics as T
from combo_skills import card_notes as CN
from combo_skills import card_triggers as CT
from combo_skills import effect_ledger as EL
from combo_skills import audit
from combo_skills import yesno as Y

# 卡牌能指向的目标类型 → 允许的区域 LOC。DECK=1 HAND=2 MZONE=4 SZONE=8 GRAVE=16
# 🔴 SelectCard 的源卡归属照妖镜：`_last_card` 是粘性的（会留到下次激活），
#    拿它当源卡会把「卡组检索」记成「月之书→卡组」、把「荒行选自己的六武众」
#    记成「旋风→影武者」（旋风只炸魔陷，规则上不可能）。类型对不上就一律不记。
_TGT_LOC = {'st': (0x08,), 'monster': (0x04,), 'grave': (0x10,),
            'hand': (0x02,), 'any': (0x04, 0x08)}


class GenericPolicy:
    def __init__(self):
        # 同一次连锁里已经发动过的"功能类别"（抽卡/加攻/检索…）。
        # 🔴 只在**这一条连锁打完**时清空（见 `decide`）。旧代码"收到任何
        #    别的决策就清空"是错的：选目标/选效果夹在两张卡中间是常态。
        self._chain_tags = set()
        # 🔴 「当前正在互动的是哪张卡」。SelectYesNo / SelectOption 这两个包
        #    自身**不带卡号**（只有字符串 id），但它们总是在某个效果处理过程中
        #    被问到。把上一条 SelectEffectYn / SelectChain 的卡号记下来，
        #    这两个盲答消息才有恢复成"评估式"的可能。见 yesno.py 文件头。
        self._last_card = None
        # 🔴 与 `_last_card` 分开的"一次性"槽：只存**刚被我们决定发动/连锁**的
        #    那张卡，给下一次 SelectCard 用，用完即作废。
        #    `_last_card` 是粘性的（为了 SelectYesNo/SelectOption 能在目标选择
        #    之后仍找回卡号），拿它当 SelectCard 的源卡会把别卡的目标记到它头上
        #    —— 实测「旋风→六武众的影武者」这种规则上不可能的组合就是这么来的。
        self._pending_src = None

    # ------------------------------------------------------------ 卡上下文追踪
    # SelectYesNo / SelectOption 自身不带卡号，只能在**这里**把线索攒下来。
    # 见 combo_skills/yesno.py 文件头的完整说明。
    def _note_chain_choice(self, resp, parsed):
        """SelectChain 挑了哪张卡 → 记进 _last_card。"""
        try:
            v = int.from_bytes(bytes(resp)[:4], 'little', signed=True)
            chs = (parsed or {}).get('chains') or []
            self._last_card = (int(chs[v].get('id') or 0) or None
                               if 0 <= v < len(chs) else None)
            self._pending_src = self._last_card
        except Exception:
            pass

    def _note_idle_choice(self, resp, parsed):
        """主阶段选了"发动某张卡" → 记下它的 id；其它动作则清空上下文。

        enc_idle 格式 `(index << 16) | action`，据此反解出索引，
        再到 groups['Activate'] 里查真实卡号 —— 不用去猜后续的 desc。
        """
        try:
            v = int.from_bytes(bytes(resp)[:4], 'little', signed=True)
            action, idx = v & 0xFFFF, v >> 16
            acts = (((parsed or {}).get('groups') or {}).get('Activate') or [])
            if action == P.IDLE['Activate'] and 0 <= idx < len(acts):
                self._last_card = int(acts[idx].get('id') or 0) or None
                # 🔴 主阶段发动的这张卡就是**这条链的第 1 环**。不把它记进
                #    seen，下一环 SelectChain 就会再开一张同功能的卡 ——
                #    用户 2026-10-29 报的正是「死者苏生指定墓地 A，又连锁
                #    活死人的呼声也选 A，结果呼声先处理，苏生白发」。
                #    它自己还没进 `seen`，因为 `seen` 只在 choose_chain 里写。
                try:
                    _t = T.chain_tag(self._last_card)
                    if _t:
                        self._chain_tags.add(_t)
                        audit.record('idle_chain_tag', cid=self._last_card,
                                     name=B.name(self._last_card), tag=_t)
                except Exception:
                    pass
            else:
                self._last_card = None  # 召唤/盖放/结束都不是"效果处理中"
            self._pending_src = self._last_card
        except Exception:
            pass

    @staticmethod
    def _chain_over(state):
        """这条连锁是不是已经打完了（可以清空去重集合了）。

        判据 = `lastChainSeat` 为 None。它由 `MSG_CHAINING(70)` 写入、
        `MSG_CHAIN_END(74)` 清空（`NEW_TURN` 也会清）⇒ None = 现在不在
        任何连锁里。拿不到 state 时按"打完了"处理（退回旧行为，宁可多清）。
        """
        try:
            return (state or {}).get('lastChainSeat') is None
        except Exception:
            return True

    def decide(self, message, parsed, state, hint):
        try:
            # 🔴 `seen`（本条连锁已发过的功能）必须**按连锁**清，不能按消息清。
            #    旧代码是「只要不是 SelectChain 就清空」——而选目标(SelectCard)
            #    / 选效果(SelectEffectYn) 都是别的消息，夹在两张卡中间必然
            #    把集合清掉。后果就是用户 2026-10-29 报的「后场两张诸刃连开，
            #    选了墓地同一组怪，其中一张白发」。
            #    `lastChainSeat` 由 MSG_CHAINING(70) 写、MSG_CHAIN_END(74)
            #    清空 ⇒ 它 None 就代表"这条链已经打完了"，那时候才该清。
            if message != 'SelectChain' and self._chain_over(state):
                self._chain_tags.clear()

            if message == 'SelectIdleCmd':
                # 通用兜底也走战术守卫：会盖放守备、会避开自残魔陷、后场满了不盖
                r = (T.choose_idle(parsed, state)
                     or P.enc_idle(0, P.IDLE['ToEnd']))
                self._note_idle_choice(r, parsed)
                return r

            if message == 'SelectBattleCmd':
                return T.choose_battle(parsed, state)

            if message == 'SelectTribute':
                # 🔴 解放/祭品：候选全是**自己的**怪兽，必须按"低攻 / 无效果 /
                #    非调整"来挑。以前它和 SelectCard 共用 choose_targets，
                #    而那个函数只按归属（对手优先）排序 ⇒ 全是我方时顺序不变
                #    ⇒ 相当于随机解放，经常把大怪献掉、留下杂鱼。
                cards = parsed['cards']
                if not cards:
                    return P.enc_select_indices([])
                mn = parsed['min']
                mx = parsed.get('max') or len(cards)
                if mn <= 0 and parsed['cancelable']:
                    return P.enc_cancel()
                return T.choose_tribute(cards, state, mn, mx,
                                        parsed['cancelable'],
                                        skill_key=parsed.get('_skill_key'))

            if message == 'SelectCard' or message == 'SelectUnselect':
                cards = parsed['cards']
                if not cards:
                    return P.enc_select_indices([])
                mn = parsed['min']
                mx = parsed.get('max') or len(cards)
                if mn <= 0 and parsed['cancelable']:
                    return P.enc_cancel()
                # 目标选择：优先挑对手的卡。
                # 归属用包里的 con 字段 + mySeat 精确换算（tactics.owner_of），
                # 不再靠"卡名出现在哪边"猜 —— 镜像对局两边同名会猜错，把自己炸了。
                # 张数仍严格夹在 [min, max] 内，否则服务器 RETRY。
                _resp = T.choose_targets(cards, state, mn, mx,
                                         parsed['cancelable'], hint=hint,
                                         skill_key=parsed.get('_skill_key'))
                # 🔴 事后审计：这张卡的目标**本该在对手**，结果选了自己的卡。
                #    这是「月之书盖自己的怪 / 旋风吹自己的卡」的**唯一权威计数** ——
                #    光看"候选全是我方"会把紫炎/狼烟/增援这些本来就该选自己的卡
                #    一起算进来（实测六武众 67+43+17 次全是假警报）。
                # 🔴 源卡取**一次性槽**（刚决定发动/连锁的那张），用完即作废。
                #    `_last_card` 是粘性的，会一直留到下次激活，拿它当源卡会把
                #    卡组检索记成「月之书→卡组」、把荒行选自己的六武众记成
                #    「旋风→影武者」—— 后者规则上根本不可能（旋风只炸魔陷）。
                _src = getattr(self, '_pending_src', None)
                if _src:
                    self._pending_src = None
                # ---- 效果账本：把这次命中的**对手卡**记下来（用户方案 §2.2）----
                # 为什么记在这里：这是全项目唯一"知道源卡 + 知道目标"的时刻
                # （发动在 `choose_idle`，选目标在这里）。只记对手的卡 ——
                # 六武众那种"反复指定自己人"的展开本来就有剧本管，
                # 记进来只会让账本误拦自己的连招。
                if _src and EL.on():
                    try:
                        _kn = CT.target_kind(int(_src)) or 'any'
                        _ok = _TGT_LOC.get(_kn) or ()
                        _n2 = int(_resp[0] or 0)
                        for _i in ([int(x) for x in _resp[1:1 + _n2]]
                                   if _n2 > 0 else []):
                            if not (0 <= _i < len(cards)):
                                continue
                            _c = cards[_i]
                            if T.owner_of(_c, state) != 'opp':
                                continue
                            if _ok and int(_c.get('loc') or 0) not in _ok:
                                continue      # 区域对不上 = 串台，不记
                            EL.mark(state, _c, _kn)
                    except Exception:
                        pass
                if _src and CT.loaded() and CT.needs_enemy_target(_src):
                    try:
                        # 目标区域必须与这张卡能指的类型对得上，否则是串台
                        _locs = _TGT_LOC.get(CT.target_kind(int(_src))) or ()
                        _n = _resp[0]
                        _sel = [int(x) for x in _resp[1:1 + _n]] if _n else []
                        _mine = [i for i in _sel if i < len(cards)
                                 and T.owner_of(cards[i], state) == 'me'
                                 and (not _locs
                                      or int(cards[i].get('loc') or 0) in _locs)]
                        if _mine:
                            audit.record(
                                'miss_tgt_enemy_card', turn=(state or {}).get('turn'),
                                cid=int(_src), name=B.name(_src),
                                picked=[B.name(cards[i]['id']) for i in _mine])
                    except Exception:
                        pass
                return _resp

            if message == 'SelectChain':
                # 🔴 以前恒 `enc_int32(0)`（无脑发第一条），于是同一连锁里
                #    抽卡/加攻这类功能重复的效果会被连着全开出去，资源一次打光，
                #    还会顺手开掉"降低我方攻击力"的自残效果。
                #    现在：自残的先排除、同类第二次不发、无效化最优先，
                #    全都不值就回 -1（不发动）。强制发动那一条仍然必须发。
                r = T.choose_chain(parsed, state, self._chain_tags)
                self._note_chain_choice(r, parsed)
                return r

            if message == 'SelectEffectYn':
                # 效果是否发动：先过原有条件表（黑洞/月之书等），
                # 再过战术守卫的"自残"判定（全场破坏类在自己不亏时别开）。
                b = B.Board(state)
                cid = parsed.get('id')
                sk = parsed.get('_skill_key')
                if cid:
                    self._last_card = int(cid)
                # 🔴 卡说明层必须也管这条路径。`SelectEffectYn` 是"这张卡
                #    的效果要不要发动"的 Y/N，以前**完全绕过 card_notes** ——
                #    结果是 `order: never` 的究极·背水之阵（代价把 LP 付到
                #    只剩 100）照样在这里被答"是"，月之书/缘也照样把目标
                #    指向自己。三条闸门和主阶段保持同一套，别再分叉。
                #    🔴 判的是 `no_chain`（不是 `order: never`）：手坑的
                #       never 表示"别主动发"，但它们就是要在这里发。
                if CN.no_chain_of(cid, sk):
                    return P.enc_int32(0)
                if CN.target_block_reason(cid, b, sk):
                    return P.enc_int32(0)
                if not CN.cond_ok(CN.get(cid, sk).get('when'), b, None, sk):
                    return P.enc_int32(0)
                if not B.should_activate(cid, b):
                    return P.enc_int32(0)
                if T.activate_is_bad(cid, b):
                    return P.enc_int32(0)
                return P.enc_int32(1)  # 默认发动

            if message == 'SelectYesNo':
                # 🔴 以前恒 1（一律答应）。现在交给 yesno 模块做评估式应答：
                #    靠 _last_card 恢复"是哪张卡在问"，只有**明确有害**
                #    （代价自残 / 白白炸自己场 / 目标只能选自己）才答否；
                #    定位不到卡就维持旧的答应（宁可漏拦，不可白白作废一张牌）。
                return P.enc_int32(Y.choose_yesno(
                    parsed, state, hint, parsed.get('_skill_key'),
                    self._last_card))

            if message == 'SelectOption':
                # 🔴 以前恒 0（永远第一个）。现在：选项下标做越界兜底（防 RETRY
                #    断线），卡说明层显式声明了 option_order 时按偏好挑；
                #    其余仍选第一个 —— 因为选项 desc 的字符串 id 本项目尚无
                #    实证映射到效果文本，猜等于把盲答换成乱选（更糟）。
                return P.enc_int32(Y.choose_option(
                    parsed, state, hint, parsed.get('_skill_key'),
                    self._last_card))

            if message == 'SelectPosition':
                # 🔴 以前恒选 0x1（表侧攻击）。500/2000 这种墙怪被攻击表示
                #    召唤出来，打不过任何东西还要吃战斗伤害，等于白送。
                #    现在按攻/守比较选（守备力明显更高、或打不过对面前场→守备）。
                return T.choose_position(parsed.get('id'), parsed['allowed'], state)

            if message == 'SelectSum':
                m = parsed['mandatory']
                opt = parsed['optional']
                chosen = P.select_sum_solve(m, opt, parsed['sumval'],
                                           parsed['min'], parsed['max'],
                                           parsed['mode'])
                sel = [c['select_seq'] for c in chosen]
                return P.enc_sum(m, sel)

            if message == 'SelectPlace':
                p = parsed
                loc = p['loc']
                f = p['f']
                # 响应首字节 = 【本地视角的玩家号】，不是包里那个原始座位号！
                # 源码实证（GameBehavior.cs:1566 resp[0] = GetLocalPlayer(player)，
                # Duel.cs:176 GetLocalPlayer(p) = IsFirst ? p : 1 - p）：
                #   WindBot 先从 field 掩码推出"这块地属于服务器座位几"（低半区=0号位，
                #   高半区=1号位），再换算成本地视角：自己的地盘 → 0，对手的地盘 → 1。
                # 之前直接填包里的 player，只在"我是0号位且放自己地盘"或"我是1号位且放
                # 对手地盘"时才对，其余情况服务器判非法 → MSG_RETRY。
                # SelectPlace/SelectDisfield 的 body[0] 就是"必须放置的人"= 我自己，
                # 所以拿它当 mySeat 的兜底，两条链路（代理 / 外部策略）都成立。
                my_seat = state.get('mySeat')
                if my_seat is None:
                    my_seat = p['player']
                resp_player = 0 if p['zplayer'] == my_seat else 1
                if loc in (0x4, 0x8):  # Monster / Spell
                    # 取最低「置位」的 bit（必须是允许区，否则服务器 RETRY）
                    zone = 0
                    while zone < 8 and not (f & (1 << zone)):
                        zone += 1
                    if zone >= 8:
                        zone = 0
                    return P.enc_place(resp_player, loc, zone)
                elif loc == 0x200:  # FieldZone -> 位置字节强制 SpellZone(0x8)，区号 5
                    return P.enc_place(resp_player, 0x8, 5)
                else:  # PendulumZone(0x400) -> 位置字节强制 SpellZone(0x8)，区号 6/7
                    if f & 0x1:       # 左灵摆 z0
                        zone = 6
                    elif f & 0x2:     # 右灵摆 z1
                        zone = 7
                    else:
                        zone = 6
                    return P.enc_place(resp_player, 0x8, zone)

            if message == 'SelectCounter':
                # 照搬 WindBot GameAI.OnSelectCounter 的默认贪心逻辑（GameAI.cs:420-440）：
                # 从第一张卡开始拿，能一次拿够就停，否则拿光这张再拿下一张。
                counters = [c['num'] for c in parsed['cards']]
                used = [0] * len(counters)
                q = parsed['quantity']
                i = 0
                while q > 0 and i < len(counters):
                    if counters[i] >= q:
                        used[i] = q
                        q = 0
                    else:
                        used[i] = counters[i]
                        q -= counters[i]
                    i += 1
                return P.enc_counter(used)

            if message == 'SelectDisfield':
                # 与 SelectPlace 同一套响应格式（3 字节），只是掩码判读顺序相反
                p = parsed
                my_seat = state.get('mySeat')
                if my_seat is None:
                    my_seat = p['player']
                resp_player = 0 if p['zplayer'] == my_seat else 1
                loc = p['loc']
                f = p['f']
                if loc in (0x4, 0x8):
                    zone = 0
                    while zone < 8 and not (f & (1 << zone)):
                        zone += 1
                    if zone >= 8:
                        zone = 0
                    return P.enc_place(resp_player, loc, zone)
                elif loc == 0x200:
                    return P.enc_place(resp_player, 0x8, 5)
                else:
                    zone = 6 if (f & 0x1) else 7
                    return P.enc_place(resp_player, 0x8, zone)

            if message == 'SortCard':
                # 默认 OnCardSorting 原样返回 → 恒等排列（GameAI.cs:455）
                return P.enc_sortcard(len(parsed['cards']))

            if message == 'SortChain':
                return P.enc_sortchain()

            if message == 'AnnounceAttrib':
                avail = parsed['avail']
                take = min(parsed['count'], len(avail))
                return P.enc_int32(sum(avail[:take]))

            if message == 'AnnounceRace':
                avail = parsed['avail']
                take = min(parsed['count'], len(avail))
                return P.enc_int32(sum(avail[:take]))

            if message == 'AnnounceNumber':
                # ⚠️ 应答是【下标】不是数字本身！源码实证 GameAI.OnAnnounceNumber：
                #     return numbers.IndexOf(m_number)   →   0..count-1
                # 之前回 nums[0]（真实数字），数字一超出 count 就被判非法 → MSG_RETRY。
                return P.enc_int32(0)

            if message == 'AnnounceCard':
                avail = B.announce_cards(parsed['opcodes'])
                if avail:
                    return P.enc_int32(avail[0])
                # 筛不出（卡库缺失等）时不能回 0 —— 回个常见卡也比非法值好
                return P.enc_int32(0)

            if message == 'RockPaperScissors':
                return P.enc_rps(random.randint(1, 3))

            # 其它未识别消息：无害默认
            return P.enc_int32(0)
        except Exception:
            # 兜底兜底：绝不让单步决策炸掉整场
            return P.enc_int32(0)
