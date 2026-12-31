"""Local, explainable priorities, not estimated win probabilities."""
from combo_skills import protocol as P
from combo_skills.board import desc

ASH,MAXX,VEILER,IMPERM=14558127,23434538,97268402,10045474
CALLED,CROSSOUT=24224830,65681983
HAND_TRAPS={ASH,MAXX,VEILER,94145021,59438930,73642296,27204311}
SEARCH={32807846,54031490,18176525,13332685,72345736}
STARTERS={63977008,2511717,18176525,13332685}
SWEEP={53129443,18144506,12580477,19613556}
KEY={27970830,29981921,86066372,27548199,84815190}

def evaluate(state):
    def value(p):
        monsters=p.get('mzone',[])
        spells=p.get('szone',[])
        return (len(p.get('hand',[]))*2 + len(monsters)*3 + len(spells)*2
                + sum(2 for c in monsters+spells if c in KEY))
    mine,opp=[state.get(k) or {} for k in ('p0','p1')]
    lp=state.get('lp') or {}
    return value(mine)-value(opp)+max(-3,min(3,(lp.get('p0',8000)-lp.get('p1',8000))//2000))

def priority(c,s):
    """Return a priority and rationale only when the context supports it."""
    source=s.get('lastChainCode') if s.get('lastChainSeat')==1 else None
    if s.get('lastChainSeat')==0:return
    own,opp=s.get('p0') or {},s.get('p1') or {}
    lp=(s.get('lp') or {}).get('p0',8000)
    if c==53582587 and 'p0' in s:
        delta=len(opp.get('mzone',[]))-len(own.get('mzone',[]))
        if delta>=2:return 88,'对方怪兽至少多两只，清场交换有利。'
        if delta<=-1 and lp>2000:return 12,'我方怪兽更多，避免主动清掉优势场面。'
    if c in (84749824,84749825) and lp<=2000:return 0,'生命值不足以支付神之警告。'
    if c==27204311 and s.get('turnPlayer')==1:
        delta=len(opp.get('mzone',[]))-len(own.get('mzone',[]))
        if delta>=3:return 91,'对手铺场明显领先，在对方建立无效前考虑解场。'
        if delta<0:return 15,'我方场上怪兽更多，先保留尼比鲁。'
    if c==94145021 and s.get('turnPlayer')==1 and not source:
        if MAXX in own.get('hand',[]):return 50,'锁鸟也会限制自己的抽牌，注意与增殖的 G 冲突。'
        return 76,'若对方还需要多次检索，可以封锁后续补牌。'
    if not source:return
    if c==73642296 and source in (CALLED,83764718):
        return 95,'阻断墓地干扰或复活，保护已经投入的资源。'
    if c==59438930 and source in (27970830,29981921):
        return 84,'破坏持续资源点或关键怪兽，注意幽鬼兔本身不无效效果。'
    if c==ASH and source==MAXX and s.get('turnPlayer')==0:
        return 94,'阻止对方在我方连续特召时反复抽牌。'
    if source in HAND_TRAPS and s.get('turnPlayer')==0:
        if c==CALLED and source in opp.get('grave',[]):return 98,'对手手坑已入墓，优先保护自己的展开。'

    if c in (29981921,41420027) and source in SWEEP|{27970830}:
        return (96 if c==29981921 else 82),'优先防止清场或持续资源引擎启动。'
    if c not in (ASH,MAXX,VEILER,IMPERM):return
    text=desc(source) or ''
    summon='特殊召唤' in text
    search=source in SEARCH or '加入手卡' in text or '加入手牌' in text
    if c==ASH:
        if source in SEARCH|STARTERS or summon or search:
            return 92,'阻断这次卡组调度，减少对方后续展开。'
        if '抽' in text and evaluate(s)>4:return 42,'当前资源领先，考虑留给关键检索。'
    if c==MAXX and summon and s.get('turnPlayer')==1:
        return 84,'对方有特召能力，尽量在特召结算前争取抽牌。'
    if c in (VEILER,IMPERM) and source in opp.get('mzone',[]) and s.get('lastChainLoc')==4:
        if source in STARTERS or search or summon:
            return 87,'发动效果的怪兽仍在场，优先尝试无效其展开效果。'

def recommend(message,data,s):
    if message!='SelectChain':return
    options=data['chains']
    if any(o['forced'] for o in options):return
    ranked=[]
    for o in options:
        if o['con']!=s.get('mySeat',0):continue
        result=priority(o['id'],s)
        if result:ranked.append((result[0],o['index'],result[1]))
    if not ranked:return
    score,index,why=max(ranked)
    if score>=80:return P.enc_int32(index),why
    if score<=20 and len(options)==1:return P.enc_cancel(),why

def target(source,data,s):
    if source not in (VEILER,IMPERM,CALLED) or s.get('lastChainSeat')!=1:return
    if data['min']!=1 or data['max']!=1:return
    cards=[c for c in data['cards'] if c['id']==s.get('lastChainCode') and
           c['con']==1-s.get('mySeat',0) and c['loc']==(16 if source==CALLED else 4)
           and (source==CALLED or s.get('lastChainSeq') in (None,c['seq']))]
    if len(cards)==1:return P.enc_select_indices([cards[0]['index']])

