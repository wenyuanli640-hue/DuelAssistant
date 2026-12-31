"""1103 Six Samurai advice. Only the player's observed choices advance the game."""
from collections import Counter
from functools import lru_cache
from types import SimpleNamespace
import struct

GATE, UNITED, DOJO = 27970830, 72345736, 47436247
ONI, TUNER, SHIEN = 2511717, 1498130, 29981921
KIZAN, ELDER, MASTER = 49721904, 61737116, 83039729
SMOKE, ROTA = 54031490, 32807846
ROACH, UTOPIA = 37926346, 84013237
SUPPORT = {GATE:'六武之门', UNITED:'六武众的团结', DOJO:'紫炎的道场'}
PROMPTS = {11:'SelectIdleCmd',12:'SelectEffectYn',15:'SelectCard',16:'SelectChain',
           22:'SelectCounter',23:'SelectSum'}


def opening(game):
    hand, pool = game.hand, game.pool
    extra = game.six.extra
    if game.normal or not extra[SHIEN] or game.six.has(SHIEN):
        return {}
    gate = hand[GATE] or game.six.has(GATE)
    steps = []
    for card, name in SUPPORT.items():
        for _ in range(hand[card]):
            steps.append(('先发动'+name, 8, card))
    search = '紫炎的狼烟' if hand[SMOKE] else '增援'
    if gate and hand[ONI] and hand[KIZAN] and not hand[TUNER] and not (hand[SMOKE] or hand[ROTA]) and pool[TUNER]>game.unknown:
        steps.extend([('通常召唤阴鬼',4,ONI),('阴鬼特召辉斩',4,KIZAN)])
        for _ in range(hand[UNITED]+game.six.count(UNITED)):
            steps.append(('团结满2个指示物，送墓抽2张',16,UNITED))
        steps.extend([('门取4个，检索影武者留作下回合',2,TUNER)])
        return {'续航 · 阴鬼＋辉斩':steps}
    if hand[ELDER] and hand[TUNER] and not hand[ONI] and not game.six.monsters() and not game.six.opponent_monsters(game.seat):
        steps.extend([('空场特召隐退者',4,ELDER),('通召影武者',4,TUNER)])
    else:
        for card, name in ((ONI,'阴鬼'), (TUNER,'影武者')):
            if hand[card]:
                continue
            if pool[card]<=game.unknown:
                return {}
            if not (hand[SMOKE] or hand[ROTA]):
                return {}
            if not hand[ONI] and not hand[TUNER]:
                return {}
            steps.append(('发动'+search+'，检索'+name,2,card))
        steps.extend([('通常召唤阴鬼',4,ONI),('发动阴鬼效果，特召影武者',4,TUNER)])
    united = hand[UNITED] + game.six.count(UNITED)
    for _ in range(united):
        steps.append(('团结满2个指示物，送墓抽2张',16,UNITED))
    steps.append(('用3星六武众和影武者同调紫炎',4,SHIEN))
    if not gate:
        return {'六武众 · 紫炎':steps}
    plans = {'稳健 · 紫炎＋留门':steps.copy()}
    if not hand[KIZAN] and pool[KIZAN]>game.unknown:
        plans['稳健 · 紫炎＋留门'].append(('门取4个指示物，检索辉斩留作续航',2,KIZAN))
    extend = steps.copy()
    available = pool[KIZAN] - game.unknown
    if available>0:
        extend.extend([('门取4个指示物，检索辉斩',2,KIZAN),('特召辉斩，门再加2个',4,KIZAN)])
    if available>=2:
        extend.extend([('再用门取4个，检索第二只辉斩',2,KIZAN),('特召第二只辉斩',4,KIZAN)])
    elif (available==1 and hand[KIZAN]) or (available<=0 and hand[KIZAN]>=2):
        for _ in range(2-int(available==1)):
            extend.append(('特召手中辉斩，门再加2个',4,KIZAN))
    if sum(c==KIZAN and loc==4 for _,loc,c in extend)>=2:
        rank = ROACH if ROACH in extra else UTOPIA if UTOPIA in extra else None
        if rank:
            name='侵入魔鬼·蟑蠊' if rank==ROACH else '希望皇 霍普'
            plans['压场 · 紫炎＋'+name]=extend+[('两只辉斩叠放，超量召唤'+name,4,rank)]
    if len(extend)>len(steps) and len(plans)==1:
        plans['追加 · 紫炎＋辉斩']=extend
    return plans


@lru_cache(maxsize=1)
def six_bot():
    from bot_profiles import policy
    return policy('bot_six_samurai')


class SixGuide:
    def __init__(self, deck):
        self.enabled = SHIEN in deck[1] and bool({ONI,TUNER,ELDER,KIZAN} & set(deck[0]))
        self.field = {}
        self.counters = Counter()
        self.grave = Counter()
        self.extra = Counter(deck[1])
        self.phase = 0
        self.source = self.desc = None
        self.advice = ''
        self.reason = ''
        self.opp_lp = 8000
        self.plans = {}
        self.chain = None

    def count(self, card):
        return sum(cid==card and bool(pos&5) for cid,pos in self.field.values())

    def has(self, card):
        return self.count(card)>0

    def monsters(self):
        return [cid for (_,loc,_),(cid,pos) in self.field.items() if loc==4 and pos&5]

    def opponent_monsters(self,me):
        return any(seat!=me and loc==4 for seat,loc,_ in self.field)

    def event(self, game, msg, body):
        if not self.enabled:
            return
        me=game.seat
        if msg==50:
            cid,pc,pl,ps,_,cc,cl,cs,pos=struct.unpack_from('<I8B',body)
            cid &= 0x7fffffff
            if pl in (4,8):
                self.field.pop((pc,pl,ps),None)
                if pc==me and pl==8:self.counters.pop(ps,None)
            if cl in (4,8):
                self.field[cc,cl,cs]=(cid if cc==me or pos&5 else 0,pos)
                if cc==me and cl==8:self.counters[cs]=0
            if pc==me and pl==16 and self.grave[cid]:self.grave[cid]-=1
            if cc==me and cl==16:self.grave[cid]+=1
            if pc==me and pl==64 and self.extra[cid]:
                self.extra[cid]-=1
                if not self.extra[cid]:del self.extra[cid]
            if cc==me and cl==64:self.extra[cid]+=1
        elif msg in (101,102):
            kind,seat,loc,seq,n=struct.unpack('<HBBBH',body)
            if kind==3 and seat==me and loc==8:
                self.counters[seq]=max(0,self.counters[seq]+(n if msg==101 else -n))
        elif msg==53:
            cid,seat,loc,seq,_,pos=struct.unpack_from('<I5B',body)
            self.field[seat,loc,seq]=(cid if seat==me or pos&5 else 0,pos)
        elif msg==41:
            self.phase=int.from_bytes(body[:2],'little')
        elif msg==70:
            self.chain=(body[4],int.from_bytes(body[:4],'little'))
            if body[4]==me and len(body)>=15:
                self.source=self.chain[1]
                self.desc=int.from_bytes(body[11:15],'little')
        elif msg in (40,74):
            self.chain=None
            self.source=self.desc=None
            if msg==40:self.plans={}
        elif msg==94 and body[0]!=me:
            self.opp_lp=int.from_bytes(body[1:5],'little')
        if msg in PROMPTS:
            self.advice=self.reason=''
            if not game.error and not game.done and body[1 if msg==23 else 0]==me:
                self.suggest(game,msg,body)
                self.check_route(game,msg)
        elif msg in (1,5,40,41,50,70,75,76,90):
            self.advice=self.reason=''

    def check_route(self,game,msg):
        if not game.six_route or not game.route or not self.advice:return
        if game.step>=len(game.steps):
            self.reason='已达成所选目标，继续展开是 Bot 的选择。'
        elif msg==11 and not self.reason:
            self.reason='路线 · '+game.steps[game.step][0]
        elif msg==15 and self.source==GATE:
            _,loc,cid=game.steps[game.step]
            if loc==2:
                from combo_skills.board import name
                self.reason='路线 · 选'+name(cid)

    def revise_after_draw(self, game):
        if not game.six_route or not game.route or game.step>=len(game.steps):
            return
        if not self.has(GATE) or not game.hand[KIZAN]:
            return
        remaining=game.steps[game.step:]
        if game.route.startswith('稳健'):
            game.steps=game.steps[:game.step]+[s for s in remaining if s[1:]!=(2,KIZAN)]
        elif game.pool[KIZAN]<=game.unknown:
            summons=sum(s[1:]==(4,KIZAN) for s in remaining)
            if game.hand[KIZAN]>=summons:
                game.steps=game.steps[:game.step]+[s for s in remaining if s[1:]!=(2,KIZAN)]

    def state(self,game):
        sides,positions={},{}
        for key,seat in [('p0',game.seat),('p1',1-game.seat)]:
            sides[key]={}
            positions[key]={}
            for zone,loc,size in [('mzone',4,7),('szone',8,8)]:
                slots=[self.field.get((seat,loc,i),(0,0)) for i in range(size)]
                sides[key][zone]=[cid for cid,_ in slots]
                positions[key][zone]={i:p for i,(_,p) in enumerate(slots) if p}
        sides['p0'].update(hand=list(game.hand.elements()),deck=list(game.pool.elements()) if not game.unknown else [],
                           extra=list(self.extra.elements()),grave=list(self.grave.elements()))
        return dict(**sides,zone_pos=positions,lp={'p0':game.lp,'p1':self.opp_lp},mySeat=game.seat,
                    turn=game.turn,turnPlayer=0 if game.mine else 1,phase=self.phase,
                    myNormalSummoned=game.normal,bushido=dict(self.counters),
                    lastChainCode=self.chain[1] if self.chain else None,
                    lastChainSeat=int(self.chain[0]!=game.seat) if self.chain else None)

    def suggest(self,game,msg,body):
        from combo_skills import protocol as P, board as B, skills
        name=PROMPTS[msg]
        data=P.PARSERS[name](body)
        data['_skill_key']='six_samurai'
        state=self.state(game)
        context=SimpleNamespace(generic=skills.GenericPolicy(),source=self.source,
                                source_desc=self.desc,ascetic_target=None)
        bot=six_bot()
        if msg==11:
            if not game.mine:return
            reply=bot.decide(context,name,data,state,0)
            if not reply or len(reply)!=4:return
            raw=int.from_bytes(reply,'little')
            action=next((k for k,v in P.IDLE.items() if v==raw&65535),None)
            if action not in data['groups']:return
            group=data['groups'][action]
            idx=raw>>16
            if idx>=len(group):return
            card=group[idx]
            cid=card['id']
            if card['con']!=game.seat:return
            labels={'Activate':'发动','Summon':'通召','SpSummon':'特召','SetSpell':'盖放'}
            if action not in labels:return
            self.advice=labels[action]+B.name(cid)
            if action=='Activate' and cid==GATE and card['loc']==8:
                suffix={0:'取2个加攻',1:'取4个检索或回收',2:'取6个苏生紫炎'}.get(card['desc']-16*GATE)
                self.advice='六武之门 · '+suffix if suffix else ''
            elif action=='Activate' and cid==UNITED and card['loc']==8:
                n=self.counters[card['seq']]
                self.advice='送墓团结，抽'+str(n)+'张' if n else ''
            elif cid in SUPPORT and card['loc']==2:
                self.reason='先铺永续，让后续召唤积累指示物。'
            if action=='SpSummon' and cid==SHIEN:self.advice='同调召唤真六武众－紫炎'
        elif msg==12 and data['id']==ONI and data['con']==game.seat:
            if bot.decide(context,name,data,state,0)==P.enc_int32(1):
                self.advice='发动阴鬼效果'
        elif msg==15 and data['min']==1 and self.source:
            reply=bot._six_targets(context,data,state)
            if reply and len(reply)==2 and reply[0]==1 and reply[1]<len(data['cards']):
                card=data['cards'][reply[1]]
                if card['con']==game.seat and card['id']:
                    self.advice='选择'+B.name(card['id'])
        elif msg==22 and data['type']==3:
            reply=bot.decide(context,name,data,state,0)
            cards=data['cards']
            if not reply or len(reply)!=len(cards)*2:return
            amounts=struct.unpack('<'+'H'*len(cards),reply)
            if sum(amounts)==data['quantity'] and all(c['con']==game.seat and n<=c['num'] for c,n in zip(cards,amounts)):
                self.advice='移除'+'、'.join(B.name(c['id'])+' '+str(n)+'个' for c,n in zip(cards,amounts) if n)
        elif msg==23 and data['sumval']==5:
            reply=bot.decide(context,name,data,state,0)
            mandatory=data['mandatory']
            if not reply or reply[0]!=len(reply)-1:return
            cards=mandatory+[data['optional'][i] for i in reply[1+len(mandatory):]]
            if all(c['con']==game.seat and c['id'] for c in cards) and sum(c['val1'] for c in cards)==5:
                self.advice='同调素材 · '+'＋'.join(B.name(c['id']) for c in cards)
        elif msg==16 and data['chains'] and game.mine:
            reply=bot.decide(context,name,data,state,0)
            idx=int.from_bytes(reply,'little',signed=True) if reply else -1
            if 0<=idx<len(data['chains']) and data['chains'][idx]['con']==game.seat:
                self.advice='发动'+B.name(data['chains'][idx]['id'])

    def summary(self,me):
        return '  '.join(f'{SUPPORT[cid]} {self.counters[slot]}' for (seat,loc,slot),(cid,pos) in self.field.items()
                        if seat==me and loc==8 and pos&5 and cid in SUPPORT)
