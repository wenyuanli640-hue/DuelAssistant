BOT = {'id': 'bot_chaos_mitsu',
 'name': '光暗仪式巳剑（2701）',
 'priority': 10,
 'match': [(2, [33599853, 81560239], 'distinct'),
           (1, [44001993, 70405001]),
           (1, [13332685, 19899073]),
           (1, [98684220, 24749710, 50073633, 97462632])],
 'plan': '对方回合可用栗球兽卫盖放两颗心灵并当回合发动。已有心灵时保留栗球兽卫作八星仪式素材。超魔剑士也能放置心灵，检索后丢骸骨恶魔堆仪式。巳剑解放触发检索，优先保留天丛云与大祓。'}

"""Light & Darkness Ritual / Mitsurugi, OCG January 2027."""
from combo_skills import board as B, protocol as P, tactics as T

SWORD, HEARTS, SKULL, SAGE = 98684220, 24749710, 24088928, 50073633
GRIFF = 97462632
MAGE, KNIGHT, LIGHT = 44001993, 70405001, 33599853
PRE, RECORD, BURIAL = 13048472, 24461358, 81439173
HABA, CLOUD, ARAMA, SAJI, KUSA = 13332685, 19899073, 40543231, 18176525, 82782870
RITE, PRAYER, PURGE = 81560239, 45171524, 17954937
TRIGGERS = {SKULL, SAGE, MAGE, KNIGHT, CLOUD, HABA, ARAMA, SAJI, KUSA, RECORD}


def decide(bot, message, p, state, hint=None):
    b = B.Board(state)
    hand, grave = b.me.get('hand') or [], b.my_grave()
    field = b.my_faceup_field()
    enemy = b.opp_mzone() or b.opp_szone()
    source = bot.source or state.get('lastChainCode')
    # This list's only Griffoh set target is Two Hearts. Use the submitted
    # list so siding a copy out does not turn a search into damage prevention.
    main = (state.get('submitted_deck') or {}).get('main')
    copies = main.count(HEARTS) if main is not None else 2
    back = b.my_szone()
    seen = hand.count(HEARTS) + grave.count(HEARTS) + (b.me.get('banished') or []).count(HEARTS)
    setup = HEARTS not in back and len(back) < 5 and copies > seen
    if message == 'SelectIdleCmd':
        g = {a: list(cards) for a, cards in p['groups'].items()}
        actions = [('Activate', cid) for cid in (MAGE, SWORD, PRE, BURIAL, RECORD, HEARTS, LIGHT, HABA, PRAYER)]
        if setup:
            actions.insert(2, ('Activate', GRIFF))
        for action in ('Summon', 'SetMonster'):
            g[action] = [c for c in g[action] if c['id'] != GRIFF]
        if HABA not in hand:
            actions.append(('Summon', ARAMA))
        if RITE not in hand and (HABA in hand or CLOUD in hand):
            actions.append(('Summon', SAJI))
        actions += [('Activate', RITE), ('Summon', SAGE), ('Activate', SAGE),
                    ('Summon', ARAMA), ('Summon', SAJI), ('SpSummon', SWORD)]
        for action, cid in actions:
            for c in g[action]:
                if c['id'] != cid:
                    continue
                if action == 'Activate':
                    if cid == SWORD and ((c['loc'] == 2 and (HEARTS in field or hand.count(HEARTS) >= 2))
                                         or (c['loc'] == 4 and len(b.opp_mzone()+b.opp_szone()) < 2)):
                        continue
                    if cid == BURIAL and SKULL in grave + hand:
                        continue
                    if cid == HEARTS and c['loc'] == 8 and c.get('desc') == HEARTS*16+1:
                        continue
                return P.enc_idle(c['index'], P.IDLE[action])
        g['Activate'] = [c for c in g['Activate'] if c['id'] not in (SWORD, BURIAL, HEARTS, PURGE, SKULL, GRIFF)]
        # Avoid converting live ritual interaction into a generic Rank 8.
        g['SpSummon'] = [c for c in g['SpSummon'] if c['loc'] != 64 or
                         (enemy and CLOUD not in field and len(b.my_mzone()) >= 2)]
        return T.choose_idle(dict(p, groups=g), state, summon_pri={KUSA: 60, SKULL: 0},
                             set_pri={HEARTS: 16, PURGE: 18, 10045474: 13, 65681983: 10})
    if message == 'SelectOption':
        opts = p['options']
        if GRIFF*16+2 in opts:
            return P.enc_int32(opts.index(GRIFF*16+2))
        wanted = RITE*16 + (2 if HABA in hand or CLOUD in hand else 1)
        if wanted in opts:
            return P.enc_int32(opts.index(wanted))
    if message == 'SelectYesNo':
        desc = p.get('desc')
        if desc in (SAGE*16+2, HABA*16+3, CLOUD*16+3, PRAYER*16+2):
            return P.enc_int32(1)
        if desc == PRAYER*16+1:
            return P.enc_int32(int(any(cid in field+hand for cid in (CLOUD, HABA))))
    if message == 'SelectEffectYn' and p['id'] == GRIFF:
        return P.enc_int32(int(setup))
    if message == 'SelectEffectYn' and p['id'] in TRIGGERS:
        return P.enc_int32(1)
    if message == 'SelectChain' and not any(c['forced'] for c in p['chains']):
        own = [c for c in p['chains'] if T.chain_owner_known(c, state) is True]
        opponent = state.get('lastChainSeat') == 1
        for cid in [PURGE, CLOUD, SKULL, ARAMA, SAJI, KUSA, MAGE, KNIGHT, HABA, SAGE, RECORD]:
            for c in own:
                if c['id'] != cid or (cid == PURGE and not opponent):
                    continue
                if cid == CLOUD and c.get('desc') == CLOUD*16 and not b.opp_mzone():
                    continue
                if cid == SKULL and c['loc'] == 16 and c.get('desc') == SKULL*16:
                    continue
                return P.enc_int32(c['index'])
        # Preserve reactive hand traps before starting our own setup chain.
        keep = [c for c in own if c['id'] not in (PURGE, CLOUD, SKULL, HEARTS, GRIFF)]
        if opponent and keep:
            response = T.choose_chain(dict(p, chains=keep), state, bot.generic._chain_tags.copy())
            if response is not None and response != P.enc_cancel():
                return response
        for c in own:
            if c['id'] == HEARTS:
                if c.get('desc') == HEARTS*16+1:
                    if opponent and KNIGHT in hand and enemy:
                        return P.enc_int32(c['index'])
                    continue
                return P.enc_int32(c['index'])
        for c in own:
            if c['id'] == GRIFF and setup:
                return P.enc_int32(c['index'])
        return T.choose_chain(dict(p, chains=keep), state, bot.generic._chain_tags.copy())
    if message == 'SelectSum' and source == LIGHT and p['sumval'] == 8 and not p['mandatory']:
        if p['min'] <= 1 <= p['max']:
            for c in p['optional']:
                if c['id'] == GRIFF and 8 in (c['val1'], c['val2']):
                    return P.enc_sum([], [c['select_seq']])
    if message not in ('SelectCard', 'SelectUnselect') or not p['cards']:
        return None
    if p.get('finishable'):
        return P.enc_cancel()
    cards = p['cards']
    zones = {c['loc'] for c in cards}
    if source in (MAGE, KNIGHT, SWORD) and zones <= {4, 8}:
        targets = [c for c in cards if T.owner_of(c, state) == 'opp']
        if len(targets) >= p['min'] > 0:
            best = sorted(targets, key=lambda c: B.atk(c['id']) or 0, reverse=True)
            return P.enc_select_indices(sorted(c['index'] for c in best[:p['min']]))
    if not all(T.owner_of(c, state) == 'me' for c in cards):
        return None
    order = []
    if source == GRIFF:
        order = [HEARTS]
    elif source in (SAGE, HEARTS) and zones == {2} and p['min'] > 0:
        # Distinguish the trap's hand summon from the search-and-discard effect.
        if source == HEARTS and bot.source_desc == HEARTS*16+1:
            order = [KNIGHT, MAGE] if enemy else [MAGE, KNIGHT]
        else:
            order = [SKULL, LIGHT, *[x for x in hand if hand.count(x)>1], RECORD, SWORD]
    elif source in (HEARTS, BURIAL, RECORD, SKULL, SAGE, PRE, LIGHT, MAGE):
        order = [SKULL, SWORD, MAGE, KNIGHT] if source == BURIAL else [LIGHT, MAGE, KNIGHT]
        if source == HEARTS:
            order = [SKULL, SWORD, MAGE] if SKULL not in hand+grave else [SWORD, MAGE, KNIGHT]
        elif source == RECORD:
            order = [LIGHT, SWORD, MAGE, SKULL]
        elif source == MAGE:
            order = [PRE, PRAYER, RITE, RECORD, LIGHT]
        elif source == LIGHT and message == 'SelectUnselect':
            order = [GRIFF, SKULL, SWORD, HABA, CLOUD, ARAMA, SAJI]
    elif source == HABA and zones == {4}:
        order = [SAJI, ARAMA, KUSA, CLOUD]
    elif source == HABA and bot.source_desc == HABA*16:
        order = [SAJI, ARAMA, KUSA]
    elif source == RITE:
        if message == 'SelectUnselect':
            order = [CLOUD, HABA, ARAMA, SAJI, KUSA]
        else:
            order = [CLOUD, HABA]
    elif source in (PRAYER, ARAMA, SAJI, KUSA, CLOUD, HABA, PURGE):
        order = [HABA, RITE, PURGE, CLOUD, SAJI, PRAYER, ARAMA]
        if source in (HABA, CLOUD) and RITE in grave:
            order = [PURGE, PRAYER, RITE, HABA]
        order.sort(key=lambda cid: cid in hand + field)
    if not order or p['min'] < 1:
        return None
    def score(c):
        cid = c['id']
        if source == LIGHT and message == 'SelectUnselect' and cid == GRIFF:
            return (-1, 0, 0)
        return (0 if source == LIGHT and c['loc'] == 16 else 1,
                order.index(cid) if cid in order else len(order), B.atk(cid) or 0)
    chosen = sorted(cards, key=score)[:p['min']]
    return P.enc_select_indices(sorted(c['index'] for c in chosen))
