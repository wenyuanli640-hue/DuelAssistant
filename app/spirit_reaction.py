"""Local advice for the current player prompt. Never encode a response."""
from combo_skills.protocol import parse_chain, parse_effect_yn

def analyze(g,m,b):
    if not b or b[0]!=g.seat or g.done or g.error:return
    if g.chain and g.chain[0]==g.seat:return
    if not g.chain and not g.action and (g.mine or not g.turn):return
    if m==16:
        if len(b)<11 or len(b)!=11+14*b[1]:return
        options=parse_chain(b)['chains']
    else:
        if len(b)!=13:return
        options=[parse_effect_yn(b)]
    options=[o for o in options if o['con']==g.seat and o['id']]
    if not options:return
    def name(c):
        return g.card_name(c&0x7fffffff)
    source=g.chain[1] if g.chain else 0
    context=('对方发动 · '+name(source)) if source else g.action or '对方回合 · 响应窗口'
    key=source in (13332685,18176525,63977008,2511717,54031490,32807846,27970830,72345736)
    from engine.response_model import priority
    state=dict(turnPlayer=int(not g.mine),lastChainSeat=1 if source else None,
               lastChainCode=source,lastChainLoc=g.chain_loc,lp={'p0':g.lp},
               p0=dict(mzone=list(g.monster_slots[g.seat].values()),hand=list(g.hand.elements())),
               p1=dict(mzone=list(g.monster_slots[1-g.seat].values()),grave=g.memory.grave))
    def rank(o):
        c=o['id']&0x7fffffff
        if o.get('forced'):return 100,'必须发动','如有多个必发效果，先确认连锁顺序。'
        rated=priority(c,state)
        if rated:
            score,why=rated
            return score,('建议发动' if score>=80 else '建议保留'),why
        if c==14558127:
            return (92,'建议发动','阻断这次卡组调度，留意对手手中已有的替代启动件。') if key else (56,'视情况保留','若只是补充资源，可留给从卡组特召或关键检索。')
        if c==29981921:
            if source in (27970830,53129443,18144506,12580477,19613556):
                return 96,'建议发动','优先阻止持续赚牌或清场，保住场上资源。'
            return 61,'谨慎发动','紫炎每回合只能无效一次魔陷。低收益试探可放行。'
        if c==23434538:
            return 85,'考虑现在发动','尽量在对手特召结算前使用，避免错过抽牌。'
        if c in (97268402,10045474):
            return (89,'优先考虑','若能选中当前发动的怪兽，优先阻断初动。') if key else (55,'先看目标','确认关键怪兽仍表侧在场，避免交给已离场的效果来源。')
        if c in (84749824,84749825):
            return 72,'考虑发动','可阻断召唤。需支付 2000 LP，优先拦截关键终端。'
        if c==41420027:
            return 60,'谨慎发动','需支付一半 LP，优先防清场或决定胜负的召唤。'
        if c==29401950:return 80,'优先考虑','可除外符合条件的召唤怪兽，但不能无效已发动的效果。'
        if c==53582587:return 65,'先比较双方场值','激流葬也会破坏己方怪兽。对方铺场更多时收益较高。'
        if c==14087893:return 62,'考虑发动','优先盖住即将作为同调或超量素材的怪兽。'
        if c in (70342110,44095762):
            return 83,'考虑发动','优先避免致命伤害；若能安全承受，可留给更大的威胁。'
        return 30,'暂缓判断','尚未匹配专用策略。若不影响关键资源或生存，建议保留。'
    best=max(options,key=lambda o:rank(o)[0])
    _,choice,reason=rank(best)
    names=list(dict.fromkeys(name(o['id']) for o in options if o['id']!=best['id']))
    g.tip=choice+' · '+name(best['id'])
    g.analysis=context+'\n'+reason+('\n其他可选：'+'、'.join(names) if names else '')
