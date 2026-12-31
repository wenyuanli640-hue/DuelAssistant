# -*- coding: utf-8 -*-
"""外部策略 TCP 服务：承接 WindBot 的 YGOFTKExternal 决策请求。

WindBot 在 `--deck YGOFTKExternal` 时，把每一手的局面(PolicyRequest)发到
AgentHost:AgentPort(默认 127.0.0.1:23991)，本服务回 PolicyResponse(responseBase64)。
响应字节就是 WindBot 原本要发回服务器的内容（见 combo_skills/protocol.py）。

用法:
  # 通用兜底（任何卡组都能实时打）
  python external_policy_server.py --port 23991

  # 六武众专属 combo skill
  python external_policy_server.py --port 23991 --skill six_samurai

配合 WindBot 启动（让 WindBot 把决策交给我们）:
  WindBot.exe Name=Bot Deck=YGOFTKExternal DeckFile=<你的.ydk> \
      AgentHost=127.0.0.1 AgentPort=23991 Host=<服务器> Port=<端口> ...
"""
import argparse
import os
import base64
import json
import socket
import threading

from combo_skills import protocol as P
from combo_skills import skills as S
from combo_skills import tactics as T
from combo_skills import planner as PL


class Policy:
    """分层策略：专属 skill 在上，通用兜底恒在最下。

    🔴 分工（用户视角的说法，也是代码的真实结构）：
      · 通用兜底 = "懂规则、不会把牌打崩"的那一层。它处理 21 种决策消息，
        保证每一手都有合法应答。**它不是一个可选项**：无论 --skill 选了什么，
        这个类都会在 __init__ 里建一层，选错 skill 名也一样有。
      · skill（含 combo 剧本）= "会玩某套卡组"的那一层。它只在它熟悉的
        消息/局面上接管，返回 None 就立刻掉回通用兜底。

    以前 `combos/generic.json` 写了却完全不生效：SKILLS['generic'] 是 None，
    skills.py 里那圈 wrap 遇到 None 直接跳过。现在单独给通用兜底也包一层剧本
    （generic_layer），所以"只在通用兜底上加 combo 剧本、不另建 skill"这条路
    也能走通。
    """

    def __init__(self, skill):
        self.skill = skill
        # 当前战术包名（'generic' 时为 None）。card_notes 靠它决定读哪一层
        # 卡说明；只影响"读哪份 JSON"，不影响分层调度。
        self.skill_key = None
        self.generic = S.GenericPolicy()
        self.generic_layer = S.wrap_generic_layer(self.generic)
        # 通用兜底上的剧本（combos/generic.json）要压在最前面：
        # 剧本是"这套牌就这么打"的顺序知识，比 skill 的优先级表更具体。
        # 之前它排在 skill 后面，而 skill 对 SelectIdleCmd 永远会自己作答，
        # 于是挂在 generic 上的剧本一次都轮不到 —— 等于白写。
        self.generic_scripts = (self.generic_layer
                                if getattr(self.generic_layer, 'scripts', None)
                                else None)
        # 所有剧本汇总一份：选卡偏好（prefer）不分层，哪本的剧本命中就用哪本的
        self.all_scripts = []
        for _layer in (skill, self.generic_layer):
            _sc = getattr(_layer, 'scripts', None)
            if _sc:
                self.all_scripts.extend(_sc)

    def _prefer(self, message, parsed, state):
        """选卡偏好（剧本声明"我要用某张卡"时优先选它）。"""
        if message not in ('SelectCard', 'SelectUnselect'):
            return None
        if not self.all_scripts:
            return None
        try:
            from combo_skills import combos as _C
            return _C.pick_preferred(self.all_scripts, parsed, state)
        except Exception:
            return None

    def _hint_pick(self, message, parsed, state, hint):
        """按**引擎提示码**选卡（剧本 `[选卡]` 小节）。

        为什么排在 prefer 前面：prefer 不知道场合（"我要影武者"），
        提示码知道（"请选择要返回手牌的卡"）。同一个 SelectCard 消息，
        提示码命中的那条规则一定更具体，应该先说了算。
        """
        if message not in ('SelectCard', 'SelectTribute', 'SelectUnselect'):
            return None
        if not self.all_scripts:
            return None
        try:
            from combo_skills import combos as _C
            return _C.pick_by_hint(self.all_scripts, parsed, state, hint)
        except Exception:
            return None

    def _battle(self, message, parsed, state):
        """剧本 `[战斗]` 小节：进战斗阶段点名派谁攻击。

        🔴 必须排在 skill 和规则基础前面：规则基础的主旋律是"只派打得过的怪，
           打不过一只都不派"，而这类 combo 恰恰要求拿猎鹰去撞一只打不死的怪
           （为的是把安全地带弹回手）。让规则基础先答，这事永远不发生。
        """
        if message != 'SelectBattleCmd':
            return None
        if not self.all_scripts:
            return None
        try:
            from combo_skills import combos as _C
            return _C.battle_choice(self.all_scripts, parsed, state)
        except Exception:
            return None

    def decide(self, message, body, state, hint):
        parsed = P.PARSERS.get(message)
        if parsed is not None:
            try:
                parsed = parsed(body)
            except Exception:
                parsed = None
        # 把当前战术包喂给下游（choose_chain 这类不接 state 的入口靠它
        # 才能读到 card_notes/<战术包>.json）
        if parsed is not None and self.skill_key:
            try:
                parsed['_skill_key'] = self.skill_key
            except Exception:
                pass
        # ---- 展开前的拆坑闸门（在所有层之前，优先级最高）----
        # 剧本只会"按顺序做动作"，它不知道对手后场有几张；规则基础的主阶段
        # 又是"先通招、后发动魔陷"。两边都会先展开、吃坑、然后才用旋风。
        # 所以这一条必须挡在它们前面，否则哪一层都轮不到它。
        if parsed is not None and message == 'SelectIdleCmd':
            try:
                r = T.clear_backrow_first(parsed, state)
            except Exception:
                r = None
            if r is not None:
                return r
        if parsed is not None and self.generic_scripts is not None:
            try:
                r = self.generic_scripts.decide_scripts(message, parsed, state)
            except Exception:
                r = None
            if r is not None:
                return r
        # ---- 选卡偏好（在 skill 之前）----
        # 阴鬼「召唤成功时从手卡特招哪只」这类 SelectCard，规则基础只会取
        # 手卡第一张；剧本说清楚"我要影武者"才做得成紫炎。放在 skill 之前，
        # 因为这是剧本级的顺序知识，比优先级表更具体。
        # 同一处还有两条：提示码选卡（更具体，排最前）、战斗指令（SelectBattleCmd）。
        r = self._hint_pick(message, parsed, state, hint)
        if r is not None:
            return r
        r = self._prefer(message, parsed, state)
        if r is not None:
            return r
        r = self._battle(message, parsed, state)
        if r is not None:
            return r
        if self.skill is not None and parsed is not None:
            try:
                r = self.skill.decide(message, parsed, state, hint)
            except Exception:
                # skill 内部炸了 → 静默回落通用兜底，绝不上抛给调用方
                # （代理模式下一上抛就会把提示转交客户端弹窗，托管就断了）
                r = None
            if r is not None:
                return r
        if parsed is not None:
            # 通用兜底本体（剧本已经在最前面跑过了，这里只负责"不会崩"）
            if message == 'SelectIdleCmd' and PL.ENABLED:
                # 规划器接管：用「行动评分」替代旧 choose_idle 的写死顺序。
                # 找不到正收益动作时平滑掉回旧逻辑（空场仍会通招，不会空过）。
                return PL.plan_idle(
                    parsed, state, self.skill_key,
                    fallback_fn=lambda: self.generic.decide(
                        message, parsed, state, hint))
            return self.generic.decide(message, parsed, state, hint)
        # 连解析都没有：格式合法的无害默认（长度正确，不会污染字节流）
        return P.safe_default(message)


def make_policy(skill_name):
    if skill_name.startswith('bot_'):
        from combo_skills.deck_bots import BOT_NAMES, DeckBot
        if skill_name not in BOT_NAMES:
            raise ValueError('未知 Bot：%s' % skill_name)
        return DeckBot(skill_name)
    skill = S.SKILLS.get(skill_name)
    if skill_name != 'generic' and skill_name not in S.SKILLS:
        print('[warn] 未识别卡组战术包 %s，只用「规则基础」' % skill_name)
    pol = Policy(skill)
    pol.skill_key = None if skill_name == 'generic' else skill_name
    # 让调用方（启动器/日志）能一句话说清当前是几层，顺序 = 实际尝试顺序
    pol.layers = []
    if T.CLEAR_BACKROW_ENABLED:
        pol.layers.append('clear_backrow')
    if pol.generic_scripts is not None:
        pol.layers.append('generic+combo')
    if skill is not None and skill_name != 'generic':
        pol.layers.append(skill_name)
    pol.layers.append('generic')
    return pol


def handle_client(conn, addr, policy, verbose=False, trace_fp=None):
    buf = b''
    try:
        f = conn.makefile('rwb')
        while True:
            line = f.readline()
            if not line:
                break
            line = line.strip()
            if not line:
                continue
            try:
                req = json.loads(line.decode('utf-8'))
            except Exception:
                continue
            typ = req.get('type')
            if typ == 'terminal':
                print('[terminal] episode=%s result=%s' % (
                    req.get('episodeId'), req.get('result')))
                if trace_fp is not None:
                    _trace(trace_fp, {'t': 'terminal', 'ep': req.get('episodeId'),
                                      'result': req.get('result'),
                                      'state': req.get('state')})
                continue
            if typ != 'decision':
                continue
            message = req.get('message', '')
            state = req.get('state', {})
            hint = req.get('selectHint', 0)
            raw = base64.b64decode(req.get('messageBase64', ''))
            body = raw[1:] if len(raw) > 1 else b''
            if verbose:
                print('[decision] %s ep=%s' % (message, req.get('episodeId')))
            try:
                resp = policy.decide(message, body, state, hint)
                surrender = False
            except Exception as ex:
                print('[decide-error] %s: %s' % (message, ex))
                resp = P.enc_int32(0)
                surrender = False
            if trace_fp is not None:
                _trace(trace_fp, {'t': 'decision', 'ep': req.get('episodeId'),
                                  'm': message, 'body': body.hex(),
                                  'resp': bytes(resp).hex(), 'hint': hint,
                                  'state': state})
            out = json.dumps({'responseBase64': base64.b64encode(resp).decode('ascii'),
                              'surrender': surrender})
            f.write((out + '\n').encode('utf-8'))
            f.flush()
    except Exception as ex:
        print('[client-error] %s: %s' % (addr, ex))
    finally:
        try:
            conn.close()
        except Exception:
            pass


def _trace(fp, rec):
    """把一条决策/终局记录追加进 trace 文件（JSONL）。"""
    try:
        fp.write(json.dumps(rec, ensure_ascii=False) + '\n')
        fp.flush()
    except Exception:
        pass


def main():
    ap = argparse.ArgumentParser(description='WindBot 外部决策服务')
    ap.add_argument('--host', default='127.0.0.1')
    ap.add_argument('--port', type=int, default=23991)
    ap.add_argument('--skill', default='generic',
                    help='generic | six_samurai | meta_beat')
    ap.add_argument('--verbose', action='store_true',
                    help='打印每一手决策消息名')
    ap.add_argument('--trace-file', default=None,
                    help='把每一手(提示/选择/局势)与终局结果追加成 JSONL，'
                         '供 replay_learn.py / skill_tuner.py 学习用')
    a = ap.parse_args()

    trace_fp = None
    if a.trace_file:
        os.makedirs(os.path.dirname(os.path.abspath(a.trace_file)), exist_ok=True)
        trace_fp = open(a.trace_file, 'a', encoding='utf-8')
        print('[server] 决策轨迹写入 %s' % a.trace_file)

    policy = make_policy(a.skill)
    srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    srv.bind((a.host, a.port))
    srv.listen(16)
    print('[server] 外部决策服务监听 %s:%d  skill=%s' % (a.host, a.port, a.skill))
    try:
        while True:
            conn, addr = srv.accept()
            t = threading.Thread(target=handle_client,
                                args=(conn, addr, policy, a.verbose, trace_fp),
                                daemon=True)
            t.start()
    except KeyboardInterrupt:
        print('\n[server] 关闭')
    finally:
        srv.close()
        if trace_fp is not None:
            try:
                trace_fp.close()
            except Exception:
                pass


if __name__ == '__main__':
    main()
