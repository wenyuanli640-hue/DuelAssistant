# -*- coding: utf-8 -*-
"""卡组原型 → 中文名（**超轻模块，不许 import 任何东西**）。

🔴 为什么单独拆出来：启动器要列出「自动生成的战术包」，只需要这几个中文词。
   原来它只能 `import combo_skills.skill_gen`，而 skill_gen 顶层又拖着
   tactics + card_roles + card_triggers + board —— 实测 0.22s。
   拆成纯 dict 后，界面读列表 = 读 1 个 json + 查 6 个 key。
"""
ARCH_LABEL = {
    'synchro': '同调展开', 'fusion': '融合', 'combo': '展开 combo',
    'control': '对策型控制', 'engine': '资源型', 'beat': '打手 beat',
}
