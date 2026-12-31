# -*- coding: utf-8 -*-
"""combo_skills 包：协议编解码 + 卡组专属 combo skill。

🔴🔴 顶层**不许** import skills / protocol（2026-11-02 实测）：
    `skills` 会连带 tactics + card_roles + card_notes + effect_ledger +
    llm_advisor（含 urllib.request）一起加载 —— 热盘也要 0.68s。
    而启动器只想查个卡名也要 `from combo_skills import board`，
    一踩就是「打开启动器先卡一秒」。
    这就是用户问的"启动器是不是集成了高占用功能"的真相：
    **不是内存，是把对局决策层整个拖进了 GUI 进程。**

    改成按需 `__getattr__`：`combo_skills.skills` / `combo_skills.protocol`
    这种属性访问照旧可用（第一次访问时才导入），
    `from combo_skills import skills` 本来就会显式走子模块导入。
"""
__all__ = ['protocol', 'skills']


def __getattr__(name):
    """惰性属性：`combo_skills.skills` → 首次访问才 import。"""
    if name in __all__:
        import importlib
        mod = importlib.import_module('combo_skills.' + name)
        globals()[name] = mod          # 缓存，下次不再走 __getattr__
        return mod
    raise AttributeError('combo_skills 没有属性 %r' % name)
