"""Ordered, deck-bound actions. Never treat replay response indices as commands."""
from collections import Counter
import json,re
from pathlib import Path
from combo_skills import protocol as P

IDLE={'发动':'Activate','通常召唤':'Summon','特殊召唤':'SpSummon','盖放魔陷':'SetSpell','盖放怪兽':'SetMonster','改变表示':'Repos'}
PROMPTS={'选择':'SelectCard','连锁发动':'SelectChain','接受':'SelectEffectYn','拒绝':'SelectEffectYn','选项':'SelectOption','表示':'SelectPosition'}

def path(main,extra):
    import bot_designer,paths
    return Path(paths.HOME)/'routes'/(bot_designer.deck_key(main,extra)+'.json')

def compile_steps(lines,main,extra):
    from combo_skills.board import name
    deck=Counter(main+extra)
    names={name(c):c for c in deck}
    def number(t):
        t=t.strip(' 「」【】[]《》')
        return int(t) if t.isdecimal() else names.get(t,0)
    steps=[]
    for i,line in enumerate(lines,1):
        text=re.sub(r'^\s*(?:\d+[、.．)]\s*)?','',line).strip()
        action=next((a for a in (*IDLE,*PROMPTS) if text.startswith(a)),None)
        if not action:raise ValueError(f'第 {i} 行无法识别，请按步骤格式填写。')
        arg,_,desc=text[len(action):].partition('@')
        ids=[number(t) for t in re.split('[、,，]',arg)]
        if not all(ids) or (action!='选择' and len(ids)!=1):
            raise ValueError(f'第 {i} 行卡名或参数不明确，请用卡号。')
        if action in IDLE and ids[0] not in deck:
            raise ValueError(f'第 {i} 行卡片不在当前卡组中。')
        if desc and (not desc.isdecimal() or action not in ('发动','连锁发动','接受','拒绝')):
            raise ValueError(f'第 {i} 行效果编号无效。')
        steps.append((action,ids,int(desc) if desc else None))
    if not steps or steps[0][0] not in IDLE:raise ValueError('首步需为主要阶段操作。')
    return steps

def load(main,extra):
    try:
        return compile_steps(json.loads(path(main,extra).read_text('utf8')),list(main),list(extra))
    except (OSError,ValueError,TypeError,AttributeError):return []

class Cursor:
    def __init__(self,steps):
        self.steps=steps
        self.index=0
        self.stopped=''
        self.turn=None
        self.chains=None

    def propose(self,msg,data,state):
        if self.stopped or self.index>=len(self.steps):return
        if self.index and (self.turn!=state.get('turn') or state.get('lastChainSeat')==1
                           or self.chains!=state.get('opponentChains')):
            self.stopped='回合变化或对手连锁'
            return
        if state.get('turnPlayer')!=0:return
        if not self.index and msg!='SelectIdleCmd':return
        action,ids,desc=self.steps[self.index]
        expected=PROMPTS.get(action,'SelectIdleCmd')
        if msg!=expected:
            if msg in ('SelectIdleCmd','SelectBattleCmd') or (msg=='SelectChain' and any(c.get('forced') for c in data['chains'])):
                self.stopped='未出现预期选择'
            return
        def match(c):
            return c['id']==ids[0] and (desc is None or c.get('desc')==desc)
        reply=None
        if action in IDLE or action=='连锁发动':
            group=data['groups'][IDLE[action]] if action in IDLE else data['chains']
            if any(c.get('forced') for c in group):return
            cards=[c for c in group if match(c)]
            if len(cards)==1:
                n=cards[0]['index']
                reply=P.enc_idle(n,P.IDLE[IDLE[action]]) if action in IDLE else P.enc_int32(n)
        elif action=='选择' and data['min']<=len(ids)<=data['max']:
            cards=[c for c in data['cards'] if c['id'] in ids]
            if Counter(ids)==Counter(c['id'] for c in cards):
                reply=P.enc_select_indices(sorted(c['index'] for c in cards))
        elif action in ('接受','拒绝') and match(data):reply=P.enc_int32(int(action=='接受'))
        elif action=='选项' and data['options'].count(ids[0])==1:reply=P.enc_int32(data['options'].index(ids[0]))
        elif action=='表示' and ids[0] in (1,2,4,8) and data['allowed']&ids[0]:reply=P.enc_int32(ids[0])
        if reply is None:self.stopped='步骤缺失或存在多个目标'
        return reply

    def commit(self,state):
        self.turn=state.get('turn')
        self.chains=state.get('opponentChains')
        self.index+=1

