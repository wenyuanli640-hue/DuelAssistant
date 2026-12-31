"""Player-side practice ledger. No action encoder or bot policy."""
from collections import Counter
from threading import Thread
import socket
import struct
from spirit_six import SixGuide, opening, PROMPTS, SHIEN, UNITED, GATE, KIZAN

H,S,R,M,F,G=13332685,18176525,81560239,19899073,55397172,49721684
FULL=[
 ('展示天羽羽斩，特召并解放佐士',16,S),
 ('佐士检索巳剑降临',2,R),
 ('降临选第二项，解放卡组的麁正和草那艺，仪式召唤天羽羽斩',4,H),
 ('草那艺回收降临，麁正检索天丛云',2,M),
 ('降临选第一项，解放天丛云，仪式召唤布都御魂',4,F),
 ('天丛云检索巳剑之神镜',2,G),
 ('神镜解放天羽羽斩，从墓地仪式召唤天丛云',4,M),
 ('天羽羽斩检索大祓，并复活自身',4,H),
 ('盖放巳剑大祓',8,17954937)]
SHORT=[('通常召唤佐士，尝试检索巳剑降临',4,S),('确认降临已入手',2,R),
       ('降临选第一项，解放手中的天丛云，从卡组仪式召唤天羽羽斩',4,H)]
class Game:
    def start(self,b):
        # Classic START optionally inserts duel_rule between playertype and LP.
        if len(b) not in (17,18) or b[0] not in (0,1):
            self.error='无法确认开局格式或玩家座位'
            return
        lp0,lp1,n0,e0,n1,e1=struct.unpack_from('<IIHHHH',b,len(b)-16)
        seat=b[0]
        if (n0,n1)[seat]!=len(self.deck[0]) or (e0,e1)[seat]!=len(self.deck[1]):
            self.error='开局主卡或额外张数与卡表不符'
            return
        self.memory.size=(n0,n1)[1-seat]
        self.seat=seat
        self.lp=(lp0,lp1)[seat]

    def hand_snapshot(self,b):
        # Ignore partial updates. Never treat a re-sent hand as a new draw.
        off=2
        hand=Counter()
        while off<len(b):
            length=struct.unpack_from('<I',b,off)[0]
            if length<12 or off+length>len(b):return
            flags,c=struct.unpack_from('<II',b,off+4)
            if not flags&1 or not c:return
            hand[c&0x7fffffff]+=1
            off+=length
        if self.turn==0 and hand and not (hand-Counter(self.deck[0])):
            self.hand=hand
            self.pool=Counter(self.deck[0])
            self.pool.subtract(hand)
            self.unknown=0
        elif hand and self.hand.total()==hand.total():
            self.hand=hand

    def __init__(self,deck):
        self.deck=deck
        self.six=SixGuide(deck)
        self.six_route=False
        self.pool=Counter(deck[0])
        self.hand=Counter()
        self.unknown=0
        self.seat=None
        self.public=set()
        from spirit_memory import Memory
        self.memory=Memory()
        self.turn=0
        self.lp=8000
        self.chain=None
        self.card_name=str
        self.monster_slots=[{},{}]
        self.chain_loc=None
        self.action=self.analysis=''
        self.voice_id=None
        self.tip=self.voice=self.error=''
        self.route=''
        self.step=0
        self.done=False
        self.normal=False
        self.block=False
        self.mine=False
        self.pending=False
        self.blocked_search=False
        self.saji_chain=None
        self.used=set()

    def choices(self):
        if self.error or self.done:return {}
        h=self.hand
        a={}
        if h[H] and H not in self.used and not self.blocked_search and all(self.pool[c]>self.unknown for c in [S,R,40543231,82782870,M,F,G,17954937]):
            a['上限 · 三仪式＋大祓']=FULL
        if h[M] and h[R] and self.pool[H]>self.unknown:
            a['补救 · 天羽羽斩' if self.normal else '保留通召 · 天羽羽斩']=SHORT[-1:]
        if h[S] and h[M] and not self.normal and not self.blocked_search and self.pool[R]>self.unknown and self.pool[H]>self.unknown:
            a['稳健 · 佐士＋天羽羽斩']=SHORT
        if self.six.enabled:
            a.update(opening(self))
        return a

    def choose(self,title):
        self.pending=False
        options=self.choices()
        if title not in options:options=self.six.plans
        self.steps=options[title]
        self.six_route=self.six.enabled and self.steps not in (FULL,SHORT,SHORT[-1:])
        if self.six_route and not self.six.plans:self.six.plans=opening(self)
        self.route=title
        self.step=0
        self.block=False

    def progress(self,loc,c):
        if not self.route or self.step>=len(self.steps):return
        if self.steps[self.step][1:]==(loc,c):
            if loc==2 and c==M and self.steps==FULL and not self.hand[R]:
                self.pending=True
                return
            if self.steps==FULL and self.step==7 and not self.hand[17954937]:return
            self.step+=1
            self.block=False
        if self.pending and loc==2 and c==R and self.hand[M]:
            self.pending=False
            self.step+=1
        if self.route and self.steps==SHORT and self.step==1 and self.hand[R]:
            self.step+=1

    def take(self,c,draw=False):
        if self.pool[c]:
            self.pool[c]-=1
            if draw:
                self.hand[c]+=1
                if not self.six_route:self.progress(2,c)
        elif not c:self.unknown+=1
        else:self.error='卡表与事件不符，请核对本局卡组'
        if self.unknown>self.pool.total():self.error='剩余数量异常，暂停建议'

    def event(self,m,b):
        if self.seat is None:return
        me=self.seat
        self.memory.event(self,m,b)
        if m==50 and len(b)>=12:
            p,z,i,_,q,w,j,pos=b[4:12]
            if p<2 and z==4:self.monster_slots[p].pop(i,None)
            if q<2 and w==4:self.monster_slots[q][j]=(int.from_bytes(b[:4],'little')&0x7fffffff) if pos&5 else 0
        if m==70 and len(b)>5:self.chain_loc=b[5]
        if m in PROMPTS or m in (5,10,13,14,18,19,20,21,24,25,26,40,41,60,62,64,70,72,73,74,110,113):
            self.tip=self.analysis=''
        if m in (5,40,41,70,74,113):self.action=''
        if m in (60,62,64) and len(b)>=8:
            self.action=''
            if b[4]!=me and (m==64 or b[7]&5):
                self.action='对方召唤 · '+self.card_name(int.from_bytes(b[:4],'little')&0x7fffffff)
        if m==110 and b:self.action='对方宣言攻击' if b[0]!=me else ''
        if m in (12,16):
            from spirit_reaction import analyze
            analyze(self,m,b)
        if self.six.enabled:
            try:
                self.six.event(self,m,b)
            except (IndexError,ValueError,struct.error,KeyError,TypeError,AttributeError,ImportError):
                self.six.advice=''
                self.six.reason='当前操作无法识别'
        code=lambda i:struct.unpack_from('<I',b,i)[0]&0x7fffffff
        if m==6 and b[:2]==bytes([me,2]):
            self.hand_snapshot(b)
        elif m==90 and b[0]==me:
            if len(b)!=2+4*b[1]:raise ValueError('draw')
            before=self.choices()
            for j in range(b[1]):self.take(code(2+4*j),True)
            self.six.revise_after_draw(self)
            if self.turn and not before and self.choices():
                self.voice_id=1
                self.voice='这次抽牌补上了启动件，看看新路线。'
        elif m==50:
            c=code(0)
            pc,pl,_,old,cc,cl,_,pos=b[4:12]
            if pc==me and pl==1 and not (cc==me and cl==1):
                self.take(c if cc==me and cl in (2,4,8,16) or cl in (4,8,32) and pos&5 or cl==16 else 0)
            if cc==me and cl==1 and not(pc==me and pl==1):
                if c and (pc==me or pl==16 or old&5):self.pool[c]+=1
                else:self.error='有未知牌回卡组，需重新核对'
            if pc==me and pl==2:
                if self.hand[c]:self.hand[c]-=1
                else:self.error='手牌发生未知移动，暂停建议'
            if cc==me and c:
                if cl==2:self.hand[c]+=1
                if cl in (2,8,16) and not (cl==8 and self.six_route):self.progress(cl,c)
            if cc==1-me and pc==cc and c and (cl==16 or cl in (4,8,32) and pos&5):
                self.public.add(c)
        elif m in (60,62):
            self.summon=(b[4],code(0),b[8] if len(b)>=9 else b[7])
            if m==60 and b[4]==me:self.normal=True
        elif m in (61,63) and getattr(self,'summon',None):
            owner,c,p=self.summon
            if p&5 and owner==me:
                self.progress(4,c)
                if c==SHIEN:self.six.revise_after_draw(self)
            self.summon=None
        elif m==40:
            self.turn+=1
            self.mine=b[0]==me
            self.normal=False
            self.route=''
            self.six_route=False
            self.step=0
            self.pending=self.block=self.blocked_search=False
            self.saji_chain=self.chain=None
            self.tip=''
        elif m==70:
            self.tip=''
            self.chain=(b[4],code(0))
            if b[4]==me:self.used.add(code(0))
            if self.chain==(me,S) and len(b)>=16:self.saji_chain=b[15]
        elif m==74:
            if self.six_route and self.route and not self.block:
                while self.step<len(self.steps):
                    _,loc,card=self.steps[self.step]
                    if loc!=8 or self.six.count(card)<=sum(s[1:]==(8,card) for s in self.steps[:self.step]):break
                    self.progress(loc,card)
            self.tip=''
            self.chain=self.saji_chain=None
        elif m in (75,76) and self.route:
            self.block=True
            if b and b[0]==self.saji_chain:
                self.blocked_search=True
                self.route=''
                self.voice_id=None
                self.voice='佐士受到干扰，检查手中是否已有降临。'
        elif m in (91,92,94,100) and b[0]==me:
            n=code(1)
            old=self.lp
            self.lp=n if m==94 else max(0,old+(n if m==92 else -n))
            if 0<self.lp<=1500<old:
                self.voice_id=2
                self.voice='还有机会，先保住下一回合的资源。'
        elif m==5:
            self.done=True
            self.voice_id=3 if b[0]==me else 4 if b[0]>1 else 5
            self.voice='漂亮，搭档！' if b[0]==me else '平局，歇一口气。' if b[0]>1 else '这一局辛苦了，看看哪里还能留一手。'

def swap(deck,seen,first):
    main,_,side=map(Counter,deck)
    grave=seen.intersection({63977008,53855409,11747708})
    ritual=seen.intersection({S,H,M,R})
    if not grave and not ritual:return '证据不足，建议维持当前卡组。'
    if grave and first:
        ins=[81674782]; outs=[21007444]
        why='限制后续送墓，同时减少依赖墓地的诸刃。注意己方苏生也受影响。'
    elif not first:
        ins=[53129443,54693926];outs=[21007444,44095762]
        why='后手优先处理已经建立的怪兽场，减少慢速陷阱。'
    else:
        ins=[10045474,14558127];outs=[53129443,54693926]
        why='对方展示过仪式轴，先手增加可阻止检索的干扰。'
    i=next((c for c in ins if side[c]),None)
    o=next((c for c in outs if main[c]),None)
    if i and o:return i,o,why
    return '观察到相关展开，但现有主副卡组没有匹配的安全交换方案。'

class Relay:
    """Loopback-only, forward unchanged. The UI cannot send responses."""
    def __init__(self,port,target,post):
        self.sock=socket.create_server(('127.0.0.1',port))
        self.post=post
        self.target=target
        self.connected=False
        self.sock.settimeout(.4)
        Thread(target=self.run,daemon=True).start()

    def run(self):
        try:
            while True:
                try:client,_=self.sock.accept();break
                except socket.timeout:continue
            self.connected=True
            self.sock.close()
            with client,socket.create_connection(self.target,timeout=6) as server:
                server.settimeout(None)
                self.post('status','已连接 · 等待本局开始')
                Thread(target=self.pump,args=(client,server,False),daemon=True).start()
                self.pump(server,client,True)
        except OSError as e:
            if self.connected:self.post('status',str(e))
        finally:
            self.connected=False
            self.post('end',None)

    def pump(self,src,dst,inbound):
        buf=bytearray()
        try:
            while data:=src.recv(65536):
                buf.extend(data)
                while len(buf)>=2:
                    size=int.from_bytes(buf[:2],'little')
                    if len(buf)<size+2:break
                    p=bytes(buf[2:2+size])
                    del buf[:2+size]
                    if not p:continue
                    if inbound and p[0]==1 and len(p)>1 and (p[1] in PROMPTS or p[1] in (1,4,5,6,10,13,14,18,19,20,21,24,25,26,30,31,32,33,34,35,36,37,38,39,40,41,42,50,53,60,61,62,63,64,70,72,73,74,75,76,90,91,92,94,100,101,102,110,113)):
                        if p[1]==6 and (len(p)<4 or p[3]!=2):continue
                        self.post('game',p[1:])
                    elif inbound and p[0]==7:self.post('side',None)
                    elif not inbound and p[0]==2:self.post('deck',p[1:])
                    elif not inbound and p[0]==1:self.post('response',None)
                # Queue the local submission before forwarding its final bytes.
                # Otherwise the other thread can receive START ahead of the deck.
                dst.sendall(data)
        except OSError:pass
        finally:
            for s in (src,dst):
                try:s.shutdown(socket.SHUT_RDWR)
                except OSError:pass
