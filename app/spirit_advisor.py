"""Optional, non-blocking second opinion. No gameplay or reply encoder."""
import json,queue,threading,time
from combo_skills import llm_advisor as llm,protocol as P

def snapshot(g,m,b,name):
    if g.done or g.error or not b or b[0]!=g.seat:return
    if m==11:
        groups=P.parse_idle(b)['groups']
        actions=[f"{key} {name(c['id'])} #{c.get('desc',0)}" for key,cards in groups.items() for c in cards]
    elif m in (12,16):
        cards=P.parse_chain(b)['chains'] if m==16 else [P.parse_effect_yn(b)]
        actions=[('必发 ' if c.get('forced') else '响应 ')+name(c['id']) for c in cards if c['con']==g.seat]
    else:return
    if not actions:return
    return {'回合':g.turn,'我方回合':g.mine,'我方LP':g.lp,'我方手牌':list(map(name,g.hand.elements())),
            '双方怪兽区（己方在前）':[[name(c) if c else '未知' for c in g.monster_slots[p].values()] for p in (g.seat,1-g.seat)],
            '对方本局曾公开':list(map(name,sorted(g.public)))[:45],
            '连锁来源':name(g.chain[1]) if g.chain else None,
            '本地提示':g.tip or g.six.advice or g.route,'可选动作':actions[:40]}

class Advisor:
    def __init__(self):
        self.q=queue.Queue()
        self.busy=False
        self.next_at=0
        self.seq=0
        self.clear()

    def clear(self):
        self.seq+=1
        self.pending=None
        self.text=''

    def submit(self,data):
        self.clear()
        if data:self.pending=(self.seq,time.monotonic(),data)

    def poll(self):
        now=time.monotonic()
        changed=False
        if not self.q.empty():
            seq,start,text=self.q.get()
            self.busy=False
            if seq==self.seq and now-start<6:
                self.text=text
                changed=True
        if self.pending and not self.busy and now>=self.next_at:
            seq,start,data=self.pending
            self.pending=None
            if now-start>2:return changed
            self.next_at=now+1.5
            self.busy=True
            def ask():
                try:
                    prompt='你是游戏王决斗教练。仅根据可见信息，从可选动作建议一手或保留，勿猜盖牌。只返回 JSON {"advice":"理由和建议，限60字"}。局面数据 '+json.dumps(data,ensure_ascii=False)
                    answer=json.loads(llm._call(prompt))['advice']
                    if not isinstance(answer,str) or not answer.strip():raise ValueError()
                    text='AI 参考 · '+answer.strip()[:90]
                except Exception:text='AI 暂不可用，保留本地建议。'
                self.q.put((seq,start,text))
            threading.Thread(target=ask,daemon=True).start()
        return changed

