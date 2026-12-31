BOT = {'id': 'bot_agents',
 'name': '代行天使（1103）',
 'priority': 20,
 'match': [(3, [64734921, 39552864, 55794644], 'distinct'),
           (7, [64734921, 91188343, 39552864, 55794644])],
 'plan': '厄斯找维纳斯，球体做二阶或同调。先解场再用克里斯提亚封特召，保留朱光代价。'}

from combo_skills import board as B, protocol as P, tactics as T

BALL, VENUS, EARTH, MASTER, KRISTYA = 39552864, 64734921, 91188343, 55794644, 59509952
ORANGE, SANGAN, GACHI, PHOENIX = 17266660, 26202165, 10002346, 2766877
STRATOS, NEOS, BUBBLE, CALL, ROTA = 40044918, 69884162, 79979666, 213326, 32807846
SPARK, BLAST, MIRACLE, SUPER = 33846209, 37412656, 45906428, 48130397
SHINING, ZERO, RAI, POT, HOLE = 22061412, 40854197, 71564252, 98645731, 53129443


def decide(bot, message, parsed, state, hint=None):
    b = B.Board(state)
    hand = b.me.get('hand') or []
    own = b.my_faceup('mzone')
    enemy = b.opp_mzone() or b.opp_szone()
    locked = RAI in own + b.opp_faceup()
    if message == 'SelectEffectYn':
        if parsed['id'] in (EARTH, STRATOS, SANGAN, SHINING, KRISTYA):
            return P.enc_int32(1)
    if message == 'SelectCard' and parsed['min'] == 1:
        cards = parsed['cards']
        source = bot.source or state.get('lastChainCode')
        zones = {c['loc'] for c in cards}
        order = []
        if source in (MASTER, SPARK) and zones <= {4, 8}:
            targets = [c for c in cards if T.owner_of(c, state) == 'opp']
            if targets:
                best = max(targets, key=lambda c: B.atk(c['id']) or 0)
                return P.enc_select_indices([best['index']])
        if not cards or not all(T.owner_of(c, state) == 'me' for c in cards):
            return None
        if zones == {1}:
            if source in (EARTH, SANGAN):
                order = [VENUS, EARTH, ORANGE] if VENUS not in hand else [EARTH, ORANGE, VENUS]
        elif zones == {16} and source == MASTER:
            order = [BALL, EARTH, VENUS, ORANGE]
        elif zones == {16} and source == KRISTYA:
            order = [ORANGE, 37742478, EARTH, VENUS]
        for cid in order:
            for card in cards:
                if card['id'] == cid:
                    return P.enc_select_indices([card['index']])
    if message == 'SelectChain':
        if any(c['forced'] for c in parsed['chains']):
            return None
        keep = []
        for c in parsed['chains']:
            cid = c['id']
            if T.chain_owner_known(c, state) is not True:
                continue
            if cid in (EARTH, STRATOS, SANGAN, SHINING, KRISTYA):
                return P.enc_int32(c['index'])
            if cid == ORANGE and state.get('lastChainSeat') != 1:
                continue
            if cid in (SPARK, SUPER) and (not enemy or state.get('lastChainSeat') != 1):
                continue
            if cid == SUPER and not b.opp_faceup():
                continue
            keep.append(c)
        return T.choose_chain(dict(parsed, chains=keep), state, bot.generic._chain_tags.copy())
    if message != 'SelectIdleCmd':
        return None
    groups = {k: list(v) for k, v in parsed['groups'].items()}
    def pick(action, *ids):
        for cid in ids:
            for c in groups[action]:
                if c['id'] == cid:
                    return P.enc_idle(c['index'], P.IDLE[action])
        return None

    activate, special, summon = 'Activate', 'SpSummon', 'Summon'
    priorities = []
    if len(b.opp_mzone()) > len(b.my_mzone()) and not own:
        priorities.append((activate, HOLE))
    blocked = {HOLE, POT}
    balls = own.count(BALL)
    if enemy:
        priorities.append((activate, MASTER))
    if b.opp_backrow() and not b.my_szone():
        priorities.append((activate, 42703248))
    priorities.append((special, 52687916, MASTER))
    if balls >= 2:
        priorities.append((special, PHOENIX if not enemy and b.turn > 1 else GACHI, GACHI, PHOENIX))
    if balls < 2 and (b.my_lp() or 8000) > 1000 and len(own) < 5:
        priorities.append((activate, VENUS))
    if VENUS in hand and (b.my_lp() or 8000) > 1500:
        priorities.append((summon, VENUS))
    priorities.append((special, KRISTYA))
    if not locked:
        priorities.append((activate, POT))
    priorities.append((summon, EARTH, VENUS, SANGAN))
    blocked.update((MASTER, VENUS, 42703248))
    normal = {EARTH: 95, VENUS: 90, SANGAN: 70, BALL: 0, ORANGE: 0, 97268402: 0}
    for step in priorities:
        response = pick(*step)
        if response is not None:
            return response
    groups[activate] = [c for c in groups[activate] if c['id'] not in blocked]
    return T.choose_idle(dict(parsed, groups=groups), state, summon_pri=normal,
                         set_pri={SPARK: 14, BLAST: 11, SUPER: 8, 84749824: 13, 41420027: 12})
