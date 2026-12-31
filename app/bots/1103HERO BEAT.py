BOT = {'id': 'bot_hero_beat',
 'name': 'HERO BEAT（1103）',
 'priority': 30,
 'match': [(1, [69884162]),
           (1, [33846209, 37412656]),
           (6, [69884162, 40044918, 79979666, 213326, 45906428])],
 'plan': '先检索再下雷王。次新宇侠配二重电光和英雄爆破，奇迹融合优先用墓地资源。'}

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
            if source in (STRATOS, CALL, ROTA):
                order = [STRATOS, NEOS, BUBBLE] if STRATOS not in hand + own else [NEOS, BUBBLE, STRATOS]
        elif zones == {64} and source in (MIRACLE, SUPER):
            order = [ZERO, SHINING] if len(b.opp_mzone()) >= 2 else [SHINING, ZERO]
        elif source == MIRACLE and zones <= {4, 16}:
            # Prefer graveyard materials when the engine offers both zones.
            grave = [c for c in cards if c['loc'] == 16]
            if grave:
                return P.enc_select_indices([grave[0]['index']])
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
    if not locked and STRATOS not in hand and (NEOS not in hand or SPARK not in hand):
        priorities.append((activate, ROTA, CALL))
    if SPARK in hand and NEOS in hand and b.has_opp_pressure():
        priorities.append((summon, NEOS))
    priorities.append((summon, STRATOS))
    if sum(cid in (STRATOS, NEOS, BUBBLE, RAI, 37742478) for cid in b.my_grave()) >= 2:
        priorities.append((activate, MIRACLE))
    if not locked:
        priorities.append((activate, POT))
    priorities.append((summon, NEOS, RAI))
    if (b.opp_threat() or 0) > 1900:
        priorities.append((activate, SPARK))
        priorities.append((special, 71594310, 84013237))
    blocked.update((CALL, ROTA, SPARK, SUPER, MIRACLE))
    normal = {STRATOS: 100, NEOS: 95, RAI: 85, BUBBLE: 30, 37742478: 0}
    for step in priorities:
        response = pick(*step)
        if response is not None:
            return response
    groups[activate] = [c for c in groups[activate] if c['id'] not in blocked]
    groups[special] = [c for c in groups[special] if c['loc'] != 64]
    return T.choose_idle(dict(parsed, groups=groups), state, summon_pri=normal,
                         set_pri={SPARK: 14, BLAST: 11, SUPER: 8, 84749824: 13, 41420027: 12})
