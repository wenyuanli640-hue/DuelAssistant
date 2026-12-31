# -*- coding: utf-8 -*-
"""人工标定端口（card overrides）—— 让"这张卡值多少"能被你直接改。

## 为什么需要它（诚实版）

`card_value.py` 的价值标准（role 定档 + 数值微调）是**代码里的先验**：
角色来自 `card_kb` 的中文文本关键词匹配，档位分是手填的常数。
它不是从对局数据里学出来的，也不是和你一起标出来的。
实测证据：本家 45 种卡里 **16 种角色明显错标或过粗**（荒行/团结/诸刃/紫炎/
神宣全被归成 removal，removal 一类吃掉全卡组 51% 的张数）。
在这个噪声下去调 `YGO_NEG_MIN` 之类的阈值，等于在坏尺子上刻更细的线。

所以这里给一个**最小的、可执行的标定入口**：
你在 `card_overrides.json` 里写一行，运行时就按你写的算，优先级**高于**
`card_roles` 的自动推断。

## 优先级

    card_overrides.json  >  card_roles.runtime_role（自动）
                         >  数值微调（card_value 里的 atk/tuner/extra 加成）

## 字段（全部可省略，省了就沿用自动推断）

    name           卡名（只给人看，不参与决策）
    role           engine / extender / boss / interaction / removal /
                   protection / resource / beater / utility
    value          1.5~8 的绝对分。写了就**直接当最终 value**，
                   不再加 atk/tuner/extra 的微调（你就是最终裁判）
    threat         只影响「对手场上该先解哪只」，不写就用 value + 打点
    sacrifice_cost 只影响「该不该把这张当成本丢掉」，不写就用 value − 进墓收益
    note           一句话理由（写给人看，也是三个月后你自己能看懂的原因）

## 🔴 几条使用纪律

1. **只写你确定的卡**。没写 = 走自动推断，不会变差。
2. **不要为了单个对局写**。一张卡的分数要能解释同一类局面，不能只解释那一盘。
3. **role 和 value 只写一个就够**：写 role 走档位分 + 微调，写 value 走绝对值。
   两个都写 = value 生效、role 只影响 `CV.role()` 的查询方（如选卡方向）。
4. 文件坏了（JSON 语法错）不会让引擎崩，只是全部退回自动推断，
   错误写在 `error()` 里，`python tuning_report.py overrides` 能看到。

开关：`YGO_CARD_OVERRIDE=0` 整体关闭。与 tuning.py 一样，**重启才生效**。
"""

import json
import os

from combo_skills import tuning as _TU

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
FILE = os.path.join(_ROOT, 'card_overrides.json')

ROLES = ('engine', 'extender', 'boss', 'interaction', 'removal',
         'protection', 'resource', 'beater', 'utility')

_ON = _TU.flag('YGO_CARD_OVERRIDE')

_LOADED = False
_TABLE = {}
_ERROR = ''


def _ensure():
    global _LOADED, _TABLE, _ERROR
    if _LOADED:
        return bool(_TABLE)
    _LOADED = True
    if not _ON:
        return False
    try:
        with open(FILE, encoding='utf-8') as f:
            raw = json.load(f)
    except FileNotFoundError:
        return False
    except Exception as e:
        _ERROR = '%s: %s' % (type(e).__name__, e)
        return False
    if not isinstance(raw, dict):
        _ERROR = '顶层必须是对象 { "<卡号>": {...} }'
        return False

    bad = []
    for k, v in raw.items():
        if str(k).startswith('_'):
            continue
        try:
            cid = int(k)
        except (TypeError, ValueError):
            bad.append('%s(卡号不是整数)' % k)
            continue
        if not isinstance(v, dict):
            bad.append('%s(值必须是对象)' % k)
            continue
        e = {}
        role = v.get('role')
        if role is not None:
            if role in ROLES:
                e['role'] = role
            else:
                bad.append('%s(未知 role=%r)' % (k, role))
        for key in ('value', 'threat', 'sacrifice_cost'):
            if v.get(key) is None:
                continue
            try:
                e[key] = float(v[key])
            except (TypeError, ValueError):
                bad.append('%s(%s 不是数字)' % (k, key))
        if v.get('name'):
            e['name'] = str(v['name'])
        if v.get('note'):
            e['note'] = str(v['note'])
        if e:
            _TABLE[cid] = e
    if bad:
        _ERROR = '忽略 %d 条：%s' % (len(bad), '; '.join(bad[:5]))
    return bool(_TABLE)


# ---------------------------------------------------------------- 查询
def entry(cid):
    """这张卡的人工标定条目，没有就返回 None。"""
    if not _ensure():
        return None
    try:
        return _TABLE.get(int(cid))
    except (TypeError, ValueError):
        return None


def role(cid):
    """人工指定的角色；没指定返回 None（= 交给自动推断）。"""
    e = entry(cid)
    return e.get('role') if e else None


def value(cid):
    """人工指定的绝对价值；没指定返回 None（注意 0.0 是合法值，别用 falsy 判断）。"""
    e = entry(cid)
    return e.get('value') if e else None


def threat(cid):
    e = entry(cid)
    return e.get('threat') if e else None


def sacrifice_cost(cid):
    e = entry(cid)
    return e.get('sacrifice_cost') if e else None


def count():
    return len(_TABLE) if _ensure() else 0


def error():
    _ensure()
    return _ERROR


def reload():
    """重新读文件（主要给测试用；决策热路径上不要调）。"""
    global _LOADED, _TABLE, _ERROR
    _LOADED = False
    _TABLE = {}
    _ERROR = ''
    _ensure()
    return count()
