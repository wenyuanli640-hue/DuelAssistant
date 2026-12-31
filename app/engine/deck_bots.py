"""Deck executors shared by the proxy and the standalone opponent."""

from itertools import combinations
import json
import math
import os
import struct
import threading
import time

from bot_profiles import BOT_NAMES, suggested_bot, policy, REGISTRY

from combo_skills import asceticism as A, audit, board as B, llm_advisor as L
from combo_skills import protocol as P, skills as S, tactics as T


SIX_DECK = '1103-sample-Asceticism Six Samurai.ydk'
KAGEKI, KAGEMUSHA, KIZAN, ELDER = 2511717, 1498130, 49721904, 61737116
GRANDMASTER, SHI_EN, GATE, UNITED = 83039729, 29981921, 27970830, 72345736
SMOKE_SIGNAL, REINFORCEMENT, REBORN, DOUBLE_EDGE = 54031490, 32807846, 83764718, 21007444
ASCETICISM = A.CARD
DOJO = 47436247
SEARCH = {SMOKE_SIGNAL, REINFORCEMENT, GATE}
EXTENDERS = {KIZAN, GRANDMASTER}
CORE = {KAGEKI, KAGEMUSHA, KIZAN, ELDER, GRANDMASTER, 75116619, 64398890, 95519486}
FALCON, RAI_OH, WANGHU, BREAKER = 82199284, 71564252, 83986578, 71413901
SAFE_ZONE, MACRO, EMPTINESS, OPPRESSION, SKILL_DRAIN = 38296564, 30241314, 5851097, 93016201, 82732705
DUALITY, BURDEN, DARK_HOLE, MST = 98645731, 44947065, 53129443, 5318639
FOSSIL_DYNA, BARBAROS = 42009836, 78651105

def ai_enabled():
    control = os.environ.get('YGO_DECK_BOT_AI_FILE')
    if control:
        try:
            with open(control, 'rb') as flag:
                return flag.read(1) == b'1'
        except OSError:
            return False
    choice = os.environ.get('YGO_DECK_BOT_AI')
    return L.enabled() if choice is None else choice == '1'


def _label(card):
    cid = card.get('id')
    text = B.name(cid) if cid else '未知卡'
    return f'{text}（玩家 {card.get("con", "?")}，区域 {card.get("loc", "?")}，位置 {card.get("seq", "?")}）'


def engine_choices(message, parsed, state):
    """Enumerate encodable replies for prompts whose legality we can establish."""
    if message == 'SelectIdleCmd':
        choices = [(P.enc_idle(c['index'], P.IDLE[action]), f'{action} {_label(c)} 描述 {c.get("desc", "")}')
                   for action, cards in parsed['groups'].items() for c in cards]
        for flag, action in (('can_battle', 'ToBattle'), ('can_end', 'ToEnd')):
            if parsed[flag]:
                choices.append((P.enc_idle(0, P.IDLE[action]), action))
        return choices
    if message == 'SelectBattleCmd':
        choices = [(P.enc_battle(c['index'], P.BATTLE[action]),
                    f'{action} {_label(c)} 描述 {c.get("desc", "")}'
                    + ('，可直击' if c.get('direct') else ''))
                   for action, key in (('Activate', 'activable'), ('Attack', 'attackable'))
                   for c in parsed[key]]
        for flag, action in (('can_main2', 'ToMain2'), ('can_end', 'ToEnd')):
            if parsed[flag]:
                choices.append((P.enc_battle(0, P.BATTLE[action]), action))
        return choices
    if message == 'SelectChain':
        cards = [c for c in parsed['chains'] if T.chain_owner_known(c, state) is not False]
        forced = [c for c in cards if c['forced']]
        choices = [(P.enc_int32(c['index']), f'连锁 {_label(c)} 描述 {c["desc"]}')
                   for c in (forced or cards)]
        if not forced:
            choices.append((P.enc_cancel(), '不连锁'))
        return choices
    if message in ('SelectEffectYn', 'SelectYesNo'):
        detail = f'{_label(parsed)} 描述 {parsed["desc"]}'
        return [(P.enc_int32(0), f'拒绝 {detail}'), (P.enc_int32(1), f'接受 {detail}')]
    if message == 'SelectOption':
        return [(P.enc_int32(i), f'选项描述 {desc}') for i, desc in enumerate(parsed['options'])]
    if message == 'SelectPosition':
        names = {1: '表侧攻击', 2: '里侧攻击', 4: '表侧守备', 8: '里侧守备'}
        return [(P.enc_int32(pos), f'{_label(parsed)} {name}')
                for pos, name in names.items() if parsed['allowed'] & pos]
    if message == 'SelectCard':
        cards = parsed['cards']
        choices = [(P.enc_cancel(), '取消选择')] if parsed['cancelable'] else []
        for count in range(parsed['min'], min(parsed['max'], len(cards)) + 1):
            for group in combinations(cards, count):
                if len(choices) >= 64:
                    return None
                choices.append((P.enc_select_indices([c['index'] for c in group]),
                                '选择 ' + '、'.join(map(_label, group))))
        return choices
    return None


from engine import long_route, response_model

class DeckBot:
    def __init__(self, name):
        self.requested_name = name
        self.name = name
        self.submitted_deck = None
        self.custom_profile = None
        self.initial_profile = None
        self.layers = [name, 'engine']
        self.reset()

    def bind_deck(self, main, extra):
        submitted = {'main': tuple(main), 'extra': tuple(extra)}
        if self.submitted_deck == submitted:
            return None
        from bot_designer import load_profile
        profile = load_profile(main, extra)
        if self.submitted_deck is None:
            self.initial_profile = profile
        self.submitted_deck = submitted
        self.route = long_route.Cursor(long_route.load(main,extra))
        self.custom_profile = profile or self.initial_profile
        detected = suggested_bot(main)
        self.name = self.requested_name
        if self.name != 'bot_generic' and detected != self.name:
            self.name = 'bot_generic'
            return f'卡组与「{BOT_NAMES[self.requested_name]}」核心不匹配，本盘使用通用 Bot。'
        return None

    def reset(self):
        self.route=long_route.Cursor(self.route.steps if hasattr(self,'route') else [])
        self.generic = S.GenericPolicy()
        self.source = None
        self.source_desc = None
        self.ascetic_target = None
        self.turn = None
        self.waited = 0.0
        self.step = 0
        # A pending request may finish after reset. Its result lives in the
        # originating call only, and the worker slot stays occupied until done.
        if not hasattr(self, 'request'):
            self.request = None

    def decide(self, message, body, state, hint):
        parser = P.PARSERS.get(message)
        if parser is None:
            return P.safe_default(message)
        try:
            parsed = parser(body)
        except (ValueError, IndexError, struct.error):
            return P.safe_default(message)
        state = state or {}
        if self.submitted_deck is not None:
            state = dict(state, submitted_deck=self.submitted_deck)
        if self.turn != state.get('turn'):
            self.turn = state.get('turn')
            self.waited = 0.0
            self.source = self.ascetic_target = None
            self.source_desc = None
        if message != 'SelectChain' and state.get('lastChainSeat') is None:
            self.generic._chain_tags.clear()
        if self.name in ('bot_six_samurai', 'bot_meta_beat'):
            parsed['_skill_key'] = self.name.removeprefix('bot_')
        token = L.suppress_hints.set(True)
        previous_tags = self.generic._chain_tags.copy()
        try:
            response = self._default(message, parsed, state, hint)
            if self.custom_profile:
                from bot_designer import choose
                response = choose(self.custom_profile, message, parsed, state) or response
        finally:
            L.suppress_hints.reset(token)
        choices = engine_choices(message, parsed, state)
        ai_status = '未介入'
        locked=False
        allowed={item[0] for item in choices or ()}
        planned=self.route.propose(message,parsed,state)
        if planned is not None:
            if planned in allowed:
                response=planned
                self.route.commit(state)
                ai_status=f'长路线 {self.route.index}/{len(self.route.steps)}'
                locked=True
            else:self.route.stopped='无法确认操作候选'
        if not locked and message=='SelectChain':
            advice=response_model.recommend(message,parsed,state)
            if advice and advice[0] in allowed:
                response,ai_status=advice
        if not locked and message=='SelectCard':
            pick=response_model.target(self.source,parsed,state)
            if pick in allowed:
                response=pick
                locked=True
                ai_status='匹配对方发动来源'

        if choices:
            if message == 'SelectCard' and isinstance(response, bytes) and response:
                if response[0] == len(response) - 1:
                    response = P.enc_select_indices(sorted(response[1:]))
            if response not in {payload for payload, _ in choices}:
                response = choices[0][0]
                audit.record('deck_bot_response_repaired', bot=self.name, message=message)
        default = response
        if not locked and choices and len(choices) > 1 and ai_enabled():
            chosen = self._consult(message, state, hint, choices, response)
            ai_status = '未采用，执行 Bot 首选' if chosen is None else '已采用'
            if chosen is not None:
                response = chosen
        if message in ('SelectIdleCmd', 'SelectChain'):
            self.generic._chain_tags = previous_tags
        self._remember(message, parsed, state, response)
        if audit.is_enabled():
            self.step += 1
            labels = dict(choices or ())
            audit.timeline('decision', step=self.step, turn=state.get('turn'),
                           phase=state.get('phase'), bot=self.name, prompt=message,
                           board_score=response_model.evaluate(state),route_step=self.route.index,
                           route_stop=self.route.stopped,
                           default=labels.get(default, bytes(default or b'').hex()),
                           final=labels.get(response, bytes(response or b'').hex()), ai=ai_status,
                           candidates=list(labels.values()),
                           hand=(state.get('p0') or {}).get('hand', []),
                           my_field=(state.get('p0') or {}).get('mzone', []),
                           opponent_field=(state.get('p1') or {}).get('mzone', []), lp=state.get('lp'))
        return response

    def _consult(self, message, state, hint, choices, default):
        cfg = L.load()
        budget = min(float(cfg.get('wait_ms') or 0),
                     float(cfg.get('wait_budget_ms') or 0) - self.waited)
        if budget <= 0 or (self.request is not None and self.request.is_alive()):
            return None
        candidates = [{'id': i, 'what': label, 'why': 'Bot 首选' if reply == default else ''}
                      for i, (reply, label) in enumerate(choices)]
        side = 'enemy_turn' if state.get('turnPlayer') == 1 else 'own_turn'
        # DuelState has already normalized p0/p1 to the acting seat.
        snapshot = L.snapshot(dict(state, mySeat=0), candidates, message, side)
        snapshot.update(bot=BOT_NAMES[self.name], prompt=message, hint=hint,
                        chain_card=B.name(state['lastChainCode']) if state.get('lastChainCode') else None)
        if self.name in REGISTRY:
            snapshot['卡组计划'] = REGISTRY[self.name]['plan']
        prompt = ('你正在替当前席位打游戏王。只从本次候选中选一个。'
                  '结合展开、代价、可用干扰和连锁时机；可以覆盖 Bot 首选。'
                  '仅返回 JSON {"choice": 候选编号, "confidence": 0到1之间的数字}。\n'
                  + json.dumps(snapshot, ensure_ascii=False))
        done = threading.Event()
        result = []

        def ask():
            try:
                result.append(L._parse(L._call(prompt, candidates)))
            except Exception as exc:
                audit.record('deck_bot_ai_error', bot=self.name, error=type(exc).__name__)
            finally:
                done.set()

        self.request = threading.Thread(target=ask, name='deck-bot-ai', daemon=True)
        started = time.monotonic()
        self.request.start()
        completed = done.wait(budget / 1000)
        self.waited += (time.monotonic() - started) * 1000
        if not completed or not result or not ai_enabled():
            return None
        answer = result[0]
        index = answer.get('choice') if isinstance(answer, dict) else None
        if type(index) is not int or not L.validate(answer, candidates)[0]:
            return None
        confidence = float(answer['confidence'])
        if not math.isfinite(confidence) or not 0 <= confidence <= 1:
            return None
        reply = choices[index][0]
        audit.record('deck_bot_ai_choice', bot=self.name, message=message, choice=index,
                     override=reply != default)
        return reply

    def _remember(self, message, parsed, state, reply):
        if message in ('SelectIdleCmd', 'SelectBattleCmd'):
            command = int.from_bytes(reply, 'little', signed=True)
            index, kind = command >> 16, command & 0xffff
            self.source = self.ascetic_target = None
            self.source_desc = None
            if message == 'SelectIdleCmd':
                activations = parsed['groups']['Activate']
                if kind == P.IDLE['Activate'] and 0 <= index < len(activations):
                    self.source = activations[index]['id']
                    self.source_desc = activations[index].get('desc')
                    T._note_activate(self.source, state.get('turn'))
                self.generic._note_idle_choice(reply, parsed)
            if message == 'SelectBattleCmd':
                if kind == P.BATTLE['Activate'] and index < len(parsed['activable']):
                    self.source = parsed['activable'][index]['id']
                if kind == P.BATTLE['Attack'] and index < len(parsed['attackable']):
                    T._remember_attacker(state.get('turn'), parsed['attackable'][index]['id'])
        elif message == 'SelectChain':
            index = int.from_bytes(reply, 'little', signed=True)
            if 0 <= index < len(parsed['chains']):
                self.source = parsed['chains'][index]['id']
                self.source_desc = parsed['chains'][index].get('desc')
                self.ascetic_target = None
                tag = T.chain_tag(self.source)
                if tag:
                    self.generic._chain_tags.add(tag)
                self.generic._note_chain_choice(reply, parsed)
        elif message == 'SelectEffectYn' and reply == P.enc_int32(1):
            self.source = parsed['id']
            self.source_desc = parsed.get('desc')
        elif message == 'SelectCard' and self.source == ASCETICISM and len(reply) == 2:
            card = parsed['cards'][reply[1]]
            if card['loc'] == 4:
                self.ascetic_target = card['id']

    def _default(self, message, parsed, state, hint):
        if self.name != 'bot_generic':
            try:
                reply = policy(self.name).decide(self, message, parsed, state, hint)
                if reply is not None:
                    return reply
            except Exception as exc:
                audit.record('bot_error', bot=self.name, error=str(exc))
                print(f'Bot {self.name} 出错，改用通用策略：{exc}', flush=True)
                self.name = 'bot_generic'
        return self.generic.decide(message, parsed, state, hint)

    @staticmethod
    def _revival_value(board, effect=REBORN):
        return policy('bot_six_samurai')._revival_value(board, effect)
