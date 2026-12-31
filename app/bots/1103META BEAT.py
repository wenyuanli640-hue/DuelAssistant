BOT = {'id': 'bot_meta_beat',
 'name': 'META BEAT（1103）',
 'priority': 50,
 'match': [(7, [7572887, 42009836, 71413901, 71564252, 80344569, 82199284, 83986578]),
           (4, [5851097, 30241314, 38296564, 44947065, 82732705, 93016201])],
 'plan': '先谦虚壶后雷王。用贴纸限制对方，保留后场空位，用猎鹰回收安全地带。'}

from combo_skills import board as B, protocol as P, tactics as T
from combo_skills import skills as S

FALCON, RAI_OH, WANGHU, BREAKER = 82199284, 71564252, 83986578, 71413901
SAFE_ZONE, MACRO, EMPTINESS, OPPRESSION, SKILL_DRAIN = 38296564, 30241314, 5851097, 93016201, 82732705
DUALITY, BURDEN, DARK_HOLE, MST = 98645731, 44947065, 53129443, 5318639
FOSSIL_DYNA, BARBAROS = 42009836, 78651105


def decide(self, message, parsed, state, hint=None):
    if message == 'SelectIdleCmd':
        return _meta_idle(self, parsed, state)
    if message == 'SelectChain':
        return _meta_chain(self, parsed, state)


def _meta_idle(self, parsed, state):
    board = B.Board(state)
    groups = {action: list(cards) for action, cards in parsed['groups'].items()}
    faceup = set(board.my_faceup_field() + board.opp_faceup('szone'))
    monsters = board.my_faceup('mzone')
    threatened = board.has_opp_pressure()
    for card in groups['Activate']:
        cid = card['id']
        if cid == DUALITY and RAI_OH not in faceup:
            return P.enc_idle(card['index'], P.IDLE['Activate'])
    summons = dict(S.MB_SUMMON_PRI)
    if SKILL_DRAIN in faceup:
        summons[BARBAROS] = 140
    summons.update({WANGHU: 96 if not threatened else 70,
                    BREAKER: 108 if board.opp_backrow() else 65,
                    FALCON: 110 if SAFE_ZONE in faceup else 72,
                    FOSSIL_DYNA: 88 if not threatened else 45})
    set_priority = dict(S.MB_SET_PRI)
    set_priority.update({94192409: 14, SKILL_DRAIN: 13, MST: 7})
    for card in groups['SetSpell']:
        if T._worth_setting(card['id']):
            set_priority.setdefault(card['id'], 4)
    for lock in (MACRO, EMPTINESS, OPPRESSION, SKILL_DRAIN):
        if lock in faceup:
            set_priority.pop(lock, None)
    groups['SetSpell'] = [c for c in groups['SetSpell'] if T._worth_setting(c['id'])]
    groups['Activate'] = [c for c in groups['Activate']
                          if c['id'] not in (DUALITY, EMPTINESS, OPPRESSION, SKILL_DRAIN)
                          and not (c['id'] == DARK_HOLE and
                                   len(board.opp_mzone()) <= len(board.my_mzone()))]
    # Preserve two independent threats unless the available Xyz can solve
    # an opposing monster or establish a lock with an existing attack lane.
    ranked = {71594310: 2600, 84013237: 2500, 68597372: 2100, 37926346: 1900}
    threat = board.opp_threat() or 0
    extras = [c for c in groups['SpSummon'] if ranked.get(c['id'], 0) > threat]
    if threat and threat >= max((B.atk(cid) or 0 for cid in monsters), default=0) and extras:
        best = max(extras, key=lambda c: ranked[c['id']])
        return P.enc_idle(best['index'], P.IDLE['SpSummon'])
    groups['SpSummon'] = [c for c in groups['SpSummon'] if c['loc'] != 0x40]
    return (T.choose_idle(dict(parsed, groups=groups), state, summon_pri=summons,
                          set_pri=set_priority, skill_key='meta_beat')
            or P.enc_idle(0, P.IDLE['ToEnd']))

def _meta_chain(self, parsed, state):
    board = B.Board(state)
    my_turn = state.get('turnPlayer') == 0
    opposing_link = state.get('lastChainSeat') == 1
    faceup = set(board.my_faceup_field())
    cards = []
    for card in parsed['chains']:
        cid = card['id']
        if not card['forced']:
            if cid in (MACRO, SKILL_DRAIN, EMPTINESS) and cid in faceup:
                continue
            if cid == EMPTINESS and (not opposing_link or T.chain_tag(state.get('lastChainCode')) != 'revive'):
                continue
            if cid == SKILL_DRAIN and (my_turn or not opposing_link or
                                       state.get('lastChainLoc') != 4):
                continue
        cards.append(card)
    return T.choose_chain(dict(parsed, chains=cards), state, self.generic._chain_tags.copy())
