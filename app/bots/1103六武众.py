BOT = {'id': 'bot_six_samurai',
 'name': '六武众（1103 荒行）',
 'priority': 40,
 'match': [(9, [1498130, 2511717, 49721904, 61737116, 64398890, 75116619, 83039729, 95519486]),
           (2, [2511717, 1498130], 'distinct'),
           (1, [27821104, 54031490, 72345736])],
 'plan': '门和团结应在本家铺场前落地。有阴鬼和影武者时优先考虑紫炎。荒行和诸刃优先用在能转化为额外卡组终端的局面。'}

from combo_skills import board as B, protocol as P, tactics as T
from combo_skills import skills as S, asceticism as A

SIX_DECK = '1103-sample-Asceticism Six Samurai.ydk'
KAGEKI, KAGEMUSHA, KIZAN, ELDER = 2511717, 1498130, 49721904, 61737116
GRANDMASTER, SHI_EN, GATE, UNITED = 83039729, 29981921, 27970830, 72345736
SMOKE_SIGNAL, REINFORCEMENT, REBORN, DOUBLE_EDGE = 54031490, 32807846, 83764718, 21007444
ASCETICISM = A.CARD
DOJO = 47436247
SEARCH = {SMOKE_SIGNAL, REINFORCEMENT, GATE}
EXTENDERS = {KIZAN, GRANDMASTER}
CORE = {KAGEKI, KAGEMUSHA, KIZAN, ELDER, GRANDMASTER, 75116619, 64398890, 95519486}


def decide(self, message, parsed, state, hint=None):
    if message == 'SelectIdleCmd':
        return _six_idle(self, parsed, state)
    if message == 'SelectCard':
        reply = _six_targets(self, parsed, state)
        if reply is not None:
            return reply
    if message == 'SelectChain':
        board = B.Board(state)
        reserved = {32603633}
        if state.get('turnPlayer') != 0 or not _revival_value(board, DOUBLE_EDGE):
            reserved.add(DOUBLE_EDGE)
        if state.get('turnPlayer') != 0 or not A.proof(board).get('ok'):
            reserved.add(ASCETICISM)
        if state.get('lastChainSeat') != 1:
            reserved.add(SHI_EN)
        filtered = dict(parsed, chains=[c for c in parsed['chains']
                                         if c['forced'] or c['id'] not in reserved])
        return T.choose_chain(filtered, state, self.generic._chain_tags.copy())
    if message == 'SelectCounter' and parsed['type'] == 3:
        remaining = parsed['quantity']
        used = [0] * len(parsed['cards'])
        costs = sorted(parsed['cards'],
                       key=lambda c: (c['id'] == UNITED and c['num'] >= 2,
                                      c['id'] in (UNITED, DOJO)))
        for card in costs:
            used[card['index']] = min(remaining, card['num'])
            remaining -= used[card['index']]
        if remaining == 0:
            return P.enc_counter(used)
    if message == 'SelectSum':
        # Favor using the bodies that expire this turn and keep the
        # existing terminal on the field if equivalent materials exist.
        optional = sorted(parsed['optional'],
                          key=lambda c: (c['id'] == SHI_EN, c['id'] != self.ascetic_target,
                                         B.atk(c['id']) or 0))
        parsed = dict(parsed, optional=optional)
    if message == 'SelectEffectYn' and parsed['id'] == KAGEKI:
        hand = B.Board(state).me.get('hand') or []
        return P.enc_int32(int(any(cid in CORE and 0 < (B.level(cid) or 0) <= 4
                                   for cid in hand)))
    return self.generic.decide(message, parsed, state, hint)


def _six_idle(self, parsed, state):
    board = B.Board(state)
    groups = parsed['groups']
    hand = board.me.get('hand') or []
    prep = {GATE: 130, UNITED: 120, DOJO: 116, SMOKE_SIGNAL: 95, REINFORCEMENT: 90}
    positions = (state.get('zone_pos', {}).get('p0', {}).get('mzone', {}))
    attack_power = sum(B.atk(cid) or 0 for seq, cid in enumerate(board.my_mzone())
                       if cid and positions.get(seq) == 1)
    lethal = (parsed['can_battle'] and not board.opp_mzone()
              and 0 < board.opp_lp() <= attack_power)
    if lethal:
        return P.enc_idle(0, P.IDLE['ToBattle'])
    backrow = T.clear_backrow_first(parsed, state)
    if backrow is not None:
        return backrow

    scored = []
    counters = state.get('bushido', {})
    can_extend = bool(groups['Summon'] or any(c['id'] in CORE for c in groups['SpSummon']))
    for card in groups['Activate']:
        cid, loc = card['id'], card['loc']
        if T.activate_block_reason(cid, board, loc=loc):
            continue
        score = prep.get(cid, 0) if loc == 2 else 0
        own_count = counters.get(card.get('seq'))
        if cid == UNITED and loc == 8 and (own_count == 2 or
                (own_count == 1 and not can_extend) or
                (own_count is None and state.get('united') == 2)):
            score = 118
        if cid == DOJO and loc == 8 and (own_count is None or own_count >= 2):
            own = board.my_faceup('mzone')
            if KAGEMUSHA not in own and any(c in CORE and B.level(c) == 3 for c in own):
                if KAGEMUSHA in (A.deck_pool(board) or []):
                    score = 107
        if cid == ASCETICISM and A.proof(board, parsed).get('ok'):
            score = 105
        if cid in (REBORN, DOUBLE_EDGE) and _revival_value(board, cid) > 0:
            score = 87
        if cid == GATE and loc == 8:
            effect = card.get('desc', 0) - GATE * 16
            if effect == 1:
                score = 96
            if effect == 2 and SHI_EN in board.my_grave() and SHI_EN not in board.my_faceup('mzone'):
                score = 109
            if (effect == 0 and parsed['can_battle'] and not board.opp_mzone()
                    and 0 < attack_power < board.opp_lp() <= attack_power + 500):
                score = 140
        if score:
            scored.append((score, 'Activate', card))
    for card in groups['SpSummon']:
        cid = card['id']
        if cid == SHI_EN and SHI_EN not in board.my_faceup('mzone'):
            scored.append((112, 'SpSummon', card))
        if cid == ELDER and ASCETICISM in hand and KAGEMUSHA not in hand:
            scored.append((108, 'SpSummon', card))
        if cid in EXTENDERS and (state.get('united') == 1 or not state.get('myNormalSummoned')):
            scored.append((83, 'SpSummon', card))
    if scored:
        _, action, card = max(scored, key=lambda entry: entry[0])
        return P.enc_idle(card['index'], P.IDLE[action])

    # Let the shared combat and defensive rules handle uncertain positions.
    # Remove effects reserved for a particular window and keep true indexes.
    groups = {action: list(cards) for action, cards in groups.items()}
    groups['Activate'] = [c for c in groups['Activate'] if c['id'] not in
                          {ASCETICISM, 32603633, DOUBLE_EDGE}
                          and not (c['id'] in (GATE, DOJO) and c['loc'] == 8)
                          and not (c['id'] == UNITED and c['loc'] == 8
                                   and counters.get(c['seq']) == 1 and can_extend)]
    groups['SpSummon'] = [c for c in groups['SpSummon'] if c['id'] != SHI_EN
                          or SHI_EN not in board.my_faceup('mzone')]
    if SHI_EN in board.my_faceup('mzone') and not board.opp_mzone() and not lethal:
        groups['SpSummon'] = [c for c in groups['SpSummon'] if c['id'] not in EXTENDERS]
        if not counters and not any(c in (GATE, UNITED, DOJO) for c in board.my_faceup('szone')):
            groups['Summon'] = [c for c in groups['Summon'] if c['id'] not in EXTENDERS]
    groups['SetSpell'] = [c for c in groups['SetSpell'] if T._worth_setting(c['id'])
                          and c['id'] != 32603633]
    summon = {KAGEKI: 112 if KAGEMUSHA in hand or KIZAN in hand else 35,
              ELDER: 94 if KAGEMUSHA in hand else 48,
              KAGEMUSHA: 102 if any(B.level(cid) == 3 for cid in board.my_faceup('mzone')) else 25,
              KIZAN: 92, 95519486: 84, 64398890: 73, 75116619: 55}
    return T.choose_idle(dict(parsed, groups=groups), state, summon_pri=summon,
                         skill_key='six_samurai') or P.enc_idle(0, P.IDLE['ToEnd'])

def _revival_value(board, effect=REBORN):
    own = board.my_faceup('mzone')
    grave = board.my_grave()
    if effect == DOUBLE_EDGE and len(grave) >= 2 and len(board.my_mzone()) <= 3:
        if SHI_EN in grave and any(c in CORE for c in grave):
            return 3
        if SHI_EN not in own and KAGEMUSHA in grave and any(
                c in CORE and B.level(c) == 3 for c in grave):
            return 3
    if SHI_EN in grave:
        return 2
    if KAGEMUSHA in grave and any(B.level(cid) == 3 for cid in own):
        return 1
    return int(KAGEMUSHA in own and any(cid in CORE and B.level(cid) == 3 for cid in grave))

def _six_targets(self, parsed, state):
    cards = parsed['cards']
    if not cards or not all(T.owner_of(c, state) == 'me' for c in cards):
        return None
    board = B.Board(state)
    source = self.source or state.get('lastChainCode')
    zones = {c['loc'] for c in cards}
    take = parsed['min']
    if source == ASCETICISM and zones == {4}:
        index = A.pick_target(cards, state, take, parsed['max'], source)
        return P.enc_select_indices([index]) if index is not None else None
    hand, own = board.me.get('hand') or [], board.my_faceup('mzone')
    if source == KAGEKI and zones == {2}:
        priority = {KAGEMUSHA: 120, KIZAN: 70, ELDER: 60}
    elif source == GATE and self.source_desc == GATE * 16 and zones == {4}:
        priority = {c['id']: (B.atk(c['id']) or 0) + 10000 * (c['pos'] == 1) for c in cards}
    elif source in SEARCH and zones <= {1, 16}:
        wants_tuner = KAGEMUSHA not in hand and KAGEMUSHA not in own
        priority = {KAGEMUSHA: 115 if wants_tuner else 48, KAGEKI: 105 if KAGEMUSHA in hand else 82,
                    ELDER: 100 if KAGEMUSHA in hand and ASCETICISM in hand else 58, KIZAN: 92,
                    GRANDMASTER: 72, 95519486: 60}
    elif source == DOJO and zones == {1}:
        priority = {KAGEMUSHA: 125, KAGEKI: 90, ELDER: 85, KIZAN: 75}
    elif source == ASCETICISM and zones == {1} and self.ascetic_target:
        follow = A.proof(board, tc_cid=self.ascetic_target)
        priority = {follow.get('new'): 120, KAGEMUSHA: 95, KIZAN: 80}
    elif source in (REBORN, DOUBLE_EDGE) and zones == {16}:
        priority = {SHI_EN: 125, KAGEMUSHA: 115, KAGEKI: 100, ELDER: 95, KIZAN: 70}
    else:
        return None
    if source == DOUBLE_EDGE and take == 2:
        levels = [c for c in cards if c['id'] in CORE and B.level(c['id']) == 3]
        tuner = next((c for c in cards if c['id'] == KAGEMUSHA), None)
        if levels and tuner and SHI_EN not in own and not any(c['id'] == SHI_EN for c in cards):
            return P.enc_select_indices([tuner['index'], levels[0]['index']])
    picks = sorted(cards, key=lambda c: priority.get(c['id'], min(40, (B.atk(c['id']) or 0) // 100)),
                   reverse=True)[:take]
    return P.enc_select_indices([c['index'] for c in picks])
