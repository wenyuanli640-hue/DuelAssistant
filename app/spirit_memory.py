"""Track only identities exposed to the player. Deck indices run bottom to top."""
from dataclasses import dataclass

@dataclass
class Record:
    code:int
    zones:set
    index:int|None=None

class Memory:
    def __init__(self):
        self.size=0
        self.extra_seen=set()
        self.top={}
        self.records=[]
        self.grave=[]
        self.field={}

    def remember(self,c,z,i=None,repeat=False):
        if not c:return
        if not repeat:
            for r in self.records:
                if r.code==c and z in r.zones and (r.index is None or r.index==i):
                    r.zones={z}
                    r.index=i
                    return
        self.records.append(Record(c,{z},i))

    def leave(self,z,i,c,dest):
        # A hidden hand pick does not identify a displayed card by client slot.
        if z==2 and not c:i=None
        matches=[r for r in self.records if z in r.zones and (i is None or r.index is None or r.index==i)]
        known=next((r for r in matches if r.index==i and i is not None and (not c or r.code==c)),None)
        if c and not known:
            # Hand order can change without an observable permutation.
            if z==2:matches=[r for r in self.records if z in r.zones]
            known=next((r for r in matches if r.code==c),None)
        if known:
            self.records.remove(known)
            c=known.code
        elif not c:
            for r in matches:
                r.index=None
                r.zones.add(dest or 0)
        for r in self.records:
            if z not in (4,8) and z in r.zones and r.index is not None and i is not None and r.index>i:r.index-=1
        if z==1:self.size=max(0,self.size-1)
        return c

    def event(self,g,m,b):
        me=g.seat
        other=1-me
        code=lambda i:int.from_bytes(b[i:i+4],'little')&0x7fffffff
        if m in (30,31,42) and len(b)>=2 and len(b)==2+7*b[1]:
            for j in range(b[1]):
                k=2+7*j
                c=code(k)
                p,z,i=b[k+4:k+7]
                if not c:continue
                if p==me and z==1:
                    depth=j if m==30 else g.pool.total()-g.unknown-1-i
                    if depth>=0:self.top[depth]=c
                if p!=other:continue
                g.public.add(c)
                if z==64:self.extra_seen.add(c)
                if z in (1,2,32,64):
                    self.remember(c,z,self.size-1-j if m==30 else i)
                elif z in (4,8):self.field[z,i]=c
        elif m==38 and len(b)==6:
            if b[0]==me:
                if code(2):self.top[b[1]]=code(2)
                else:self.top.pop(b[1],None)
            elif code(2):
                g.public.add(code(2))
                self.remember(code(2),1,self.size-1-b[1])
        elif m in (32,33,39) and b:
            z={32:1,33:2,39:64}[m]
            if b[0]==me and z==1:self.top.clear()
            elif b[0]==other:
                for r in self.records:
                    if z in r.zones:r.index=None
        elif m in (34,35,36,37):
            self.top.clear()
            for r in self.records:
                r.index=None
                if m==35 and 1 in r.zones:r.zones.update((16,64))
            if m==35:self.grave.clear()
            if m==36:self.field.clear()
        elif m==90 and len(b)>=2:
            n=b[1]
            if b[0]==me:self.top={d-n:c for d,c in self.top.items() if d>=n}
            else:
                for j in range(n):
                    # Ordinary opponent draws are private, even if a code is supplied.
                    shown=code(2+4*j) if len(b)>5+4*j and b[5+4*j]&128 else 0
                    c=self.leave(1,self.size-1,shown,2)
                    if c:
                        g.public.add(c)
                        self.remember(c,2,repeat=True)
        elif m in (53,60,62,64,70) and len(b)>=7 and b[4]==other:
            c=code(0)
            if c and (m in (64,70) or len(b)>7 and b[-1]&5):
                g.public.add(c)
                if b[5] in (4,8):
                    self.field[b[5],b[6]]=c
                    for r in self.records:
                        if b[5] in r.zones and r.code==c and r.index in (None,b[6]):
                            self.records.remove(r)
                            break
                if b[5]==2:self.remember(c,2,b[6])
        elif m==50 and len(b)>=12:
            c=code(0)
            p,z,i,old,q,w,j,pos=b[4:12]
            if p==me and z==1:
                d=g.pool.total()-g.unknown-1-i
                self.top={k-(k>d):v for k,v in self.top.items() if k!=d}
            if q==me and w==1:
                d=g.pool.total()-g.unknown-int(p==me and z==1)-j
                self.top={k+(k>=d):v for k,v in self.top.items()}
                if c and d>=0 and (p==me or z==16 or old&5):self.top[d]=c
            visible=w==16 or w in (4,8,32,64) and pos&5
            was=z==16 or z in (4,8,32,64) and old&5
            identity=c if visible or was else 0
            if p==other:
                if z in (4,8):identity=self.field.pop((z,i),0) or identity
                if z==16 and i<len(self.grave):identity=self.grave.pop(i) or identity
                if z in (1,2,4,8,32,64):identity=self.leave(z,i,identity,w)
                if identity:g.public.add(identity)
                if z==64 and identity:self.extra_seen.add(identity)
            if q!=other:return
            if w==64 and identity:self.extra_seen.add(identity)
            if w==1:
                self.size+=1
                for r in self.records:
                    if 1 in r.zones and r.index is not None and r.index>=j:r.index+=1
            if w==16:self.grave.insert(j,identity)
            if visible and identity:
                g.public.add(identity)
                if w in (4,8):self.field[w,j]=identity
            elif identity and w in (1,2,4,8,32,64):
                self.remember(identity,w,j,True)
            if w in (4,8) and identity:self.field[w,j]=identity

    def lines(self,name):
        labels={0:'未知',1:'卡组',2:'手牌',4:'怪兽区',8:'魔陷区',16:'墓地',32:'里侧除外',64:'额外'}
        for r in self.records:
            where=' / '.join(labels.get(z,'未知') for z in sorted(r.zones))
            if len(r.zones)>1:where='可能在 '+where
            elif r.index is not None:
                if 1 in r.zones:where+=f' · 顶起第 {self.size-r.index} 张'
                elif 2 not in r.zones:where+=f' · 第 {r.index+1} 位'
            yield where,name(r.code)+('（拟）' if len(r.zones)>1 else '')
        for c in sorted(self.extra_seen):
            if not any(r.code==c and 64 in r.zones for r in self.records):
                yield '曾公开的额外卡',name(c)
        if self.grave and self.grave[0]:yield '墓地最底',name(self.grave[0])
