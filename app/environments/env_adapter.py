# -*- coding: utf-8 -*-
"""环境适配层 EnvAdapter —— Phase 0 核心。

让"构筑 Agent"明确知道要在哪个环境里构筑。两种模式：

  模式 A 历史环境(historical)：以"禁卡表更新"为环境分界点。
    选定环境名称(=禁卡表代码, 如 201203) 后解析出：
      * 禁卡表      = 该代码对应的 lflist.conf
      * 总卡池截止  = 下一张禁卡表生效日 - 1 天（本环境窗口内发售的所有 OCG 卡）
      * 游戏规则    = 【环境最后一天】所适用的大师规则
        （MR 生效日在月中、禁卡表在月初，两者不契合，一个环境内可能前半段旧规则后半段新规则；
         统一以最后一天为准。例：201103 最后一天 2011-08-31 为 MR2 → 该环境只考虑 MR2）
    区域默认 OCG（本 agent 默认以 OCG 最早发行为起点）。

  模式 B 自定义环境(custom)：用户导入自制的 cards.cdb + lflist.conf，
    卡池 = 该 cdb 全集，禁卡表 = 该 conf，规则由用户指定(或留空)。

用法：
    from env_adapter import resolve_environment, list_historical_environments
    env = resolve_environment({"mode":"historical","code":"201203"})
    env = resolve_environment({"mode":"custom","cards_cdb":r"X:/a.cdb","lflist_conf":r"X:/b.conf","master_rule":"MR5"})
"""
from __future__ import annotations
import json, os, datetime
from dataclasses import dataclass, field
from typing import Optional

HERE = os.path.dirname(os.path.abspath(__file__))
BANLIST_TIMELINE = os.path.join(HERE, "banlist_timeline.json")
MASTER_RULE_TIMELINE = os.path.join(HERE, "master_rule_timeline.json")
RELEASE_DATES = os.path.join(HERE, "ocg_release_dates.json")

# 历史环境共用本机 OCG 卡库；自定义环境由用户指定自己的 cards.cdb
DEFAULT_CARDS_DB = r"./ygopro/cards.cdb"


def _load(p):
    with open(p, encoding="utf-8") as f:
        return json.load(f)


def _date(s: str) -> datetime.date:
    return datetime.date.fromisoformat(s)


def parse_lflist_conf(path: Optional[str]) -> dict:
    """解析 YGOPRO lflist.conf -> {card_id(int): 0禁止/1限制/2准限}。"""
    ban: dict = {}
    if not path or not os.path.exists(path):
        return ban
    with open(path, encoding="utf-8", errors="ignore") as f:
        for line in f:
            line = line.strip()
            if not line or line.startswith("#") or line.startswith("!"):
                continue
            # 形如 "7391448 0 --御用守护者" 或 "7391448 0"
            parts = line.split("--", 1)[0].split()
            if len(parts) < 2:
                continue
            try:
                cid, status = int(parts[0]), int(parts[1])
            except ValueError:
                continue
            if status in (0, 1, 2):
                ban[cid] = status
    return ban


def rule_at(date: datetime.date):
    """返回 date 当日生效的大师规则 (rule, name)。"""
    tl = _load(MASTER_RULE_TIMELINE)["periods"]
    for p in tl:
        start = _date(p["effective"])
        end = _date(p["end"]) if p.get("end") else datetime.date(9999, 1, 1)
        if start <= date < end:
            return p["rule"], p.get("name", p["rule"])
    return None, None


@dataclass
class Environment:
    mode: str                                   # "historical" | "custom"
    name: str
    banlist: dict = field(default_factory=dict)  # id -> 0/1/2 (空=未加载)
    banlist_path: Optional[str] = None
    card_pool_cutoff: Optional[str] = None       # "YYYY-MM-DD" 或 None(=全集)
    region: Optional[str] = None                 # "OCG" / None(全集)
    master_rule: Optional[str] = None
    master_rule_name: Optional[str] = None
    cards_db_path: Optional[str] = None
    notes: list = field(default_factory=list)

    def summary(self) -> str:
        lines = [f"环境: {self.name}  [模式: {self.mode}]",
                 f"  禁卡表: {self.banlist_path or '(未指定)'}  限制条目 {len(self.banlist)}",
                 f"  总卡池: 区域={self.region or '全集(自定义)'}  截止={self.card_pool_cutoff or '无(全卡库)'}",
                 f"  游戏规则: {self.master_rule_name or self.master_rule or '(自定义环境需另行指定)'}"]
        if self.notes:
            lines.append("  备注: " + " | ".join(self.notes))
        return "\n".join(lines)


def list_historical_environments() -> list:
    """生成历史环境『环境名称』下拉列表（选择 UI 的数据源）。"""
    tl = _load(BANLIST_TIMELINE)
    return [{"code": p["code"], "label": p.get("label", p["code"]),
             "effective": p["effective"], "banlist_file": p.get("banlist_file")}
            for p in tl["periods"]]


def resolve_historical(code: str) -> Environment:
    tl = _load(BANLIST_TIMELINE)
    period = next((p for p in tl["periods"] if p["code"] == code), None)
    if not period:
        raise KeyError(f"未知历史环境代码: {code}（可用: "
                       f"{[p['code'] for p in tl['periods']]}）")
    notes: list = []

    # 1) 禁卡表
    ban_path = period.get("banlist_file")
    if ban_path and not os.path.isabs(ban_path):
        ban_path = os.path.join(HERE, ban_path)
    ban = parse_lflist_conf(ban_path)
    if not ban:
        notes.append("禁卡表文件未找到，banlist 为空——需补齐 lflist_<code>.conf")

    # 2) 环境最后一天 = 下一张禁卡表生效日 - 1 天
    #    （若无下一张，说明是进行中的最新环境，"最后一天"按今天计算）
    #
    # 🔴 修正（2026-10-06）：进行中的环境**不能**把 cutoff 设为 None。
    #    `card_pool_cutoff=None` 在下游表示「**全卡库，不过滤**」
    #    （`CardKB` 会跳过发售日判断），于是未来发售的卡也会进池。
    #    实测 202610（最新环境）本应只到今天，却因 None 而把
    #    2026-11 之后的卡也算了进来。
    #    项目约定「进行中环境最后一天 = 今天」，所以这里就取 today。
    nxt = period.get("next")
    if nxt:
        nxt_p = next((p for p in tl["periods"] if p["code"] == nxt), None)
        last_day = _date(nxt_p["effective"]) - datetime.timedelta(days=1)
    else:
        last_day = datetime.date.today()
        notes.append("进行中的最新环境：卡池截止=今日，规则按今日计算")
    cutoff_str = last_day.isoformat()

    # 3) 规则 = 环境【最后一天】所适用的大师规则（统一口径）
    #    说明：MR 各代生效日与禁卡表启用日并不契合，同一环境窗口内可能前半段用旧规则、
    #    后半段用新规则。此处统一以环境最后一天适用的规则作为整个环境的标准规则。
    #    例：201103 环境最后一天 2011-08-31 适用 MR2 → 该环境只考虑 MR2。
    mr, mr_name = rule_at(last_day)
    if not mr:
        notes.append("大师规则边界日期需核实")

    return Environment(mode="historical", name=period.get("label", code),
                       banlist=ban, banlist_path=ban_path,
                       card_pool_cutoff=cutoff_str, region="OCG",
                       master_rule=mr, master_rule_name=mr_name,
                       cards_db_path=DEFAULT_CARDS_DB, notes=notes)


def resolve_custom(cards_cdb: str, lflist_conf: str,
                  master_rule: Optional[str] = None,
                  name: str = "自定义环境") -> Environment:
    ban = parse_lflist_conf(lflist_conf)
    notes: list = []
    if not os.path.exists(cards_cdb):
        notes.append(f"cards.cdb 不存在: {cards_cdb}")
    if not ban:
        notes.append("lflist.conf 未解析到限制条目")
    return Environment(mode="custom", name=name, banlist=ban, banlist_path=lflist_conf,
                       card_pool_cutoff=None, region=None,
                       master_rule=master_rule, master_rule_name=master_rule,
                       cards_db_path=cards_cdb, notes=notes)


def resolve_environment(spec: dict) -> Environment:
    """spec:
       {"mode":"historical","code":"201203"}
       {"mode":"custom","cards_cdb":..,"lflist_conf":..,"master_rule":..,"name":..}
    """
    mode = spec.get("mode")
    if mode == "historical":
        return resolve_historical(spec["code"])
    if mode == "custom":
        return resolve_custom(spec["cards_cdb"], spec["lflist_conf"],
                              spec.get("master_rule"), spec.get("name", "自定义环境"))
    raise ValueError("spec.mode 必须是 'historical' 或 'custom'")


def filter_available_cards(cards: list, env: Environment,
                           release_dates: Optional[dict] = None) -> list:
    """返回 env 下可用的卡（按区域 + 发售日截止）。cards 取自 ygo_db.load_cards()。"""
    if release_dates is None and os.path.exists(RELEASE_DATES):
        release_dates = _load(RELEASE_DATES)
    out, undated = [], []
    cutoff = _date(env.card_pool_cutoff) if env.card_pool_cutoff else None
    for c in cards:
        # 区域过滤（仅历史 OCG 环境需要；自定义环境不过滤）
        if env.region == "OCG" and c.get("ot") == 1:   # TCG only
            continue
        # 发售日过滤（历史环境按卡池截止；缺发售日则保守排除）
        if cutoff is not None:
            rd = (release_dates or {}).get(str(c["id"]))
            if rd is None:
                undated.append(c["id"])
                continue
            if _date(rd) > cutoff:
                continue
        out.append(c)
    if undated:
        env.notes.append(f"缺少发售日的卡 {len(undated)} 张已在历史环境被排除"
                         f"（需补齐 ocg_release_dates.json）")
    return out


if __name__ == "__main__":
    print("=== 可选历史环境（前 6 个）===")
    envs = list_historical_environments()
    for e in envs[:6]:
        print(f"  {e['code']}  {e['label']}  生效 {e['effective']}")
    print(f"  ... (共 {len(envs)} 个历史环境)")

    print("\n=== 解析历史环境 201203 ===")
    e1 = resolve_historical("201203")
    print(e1.summary())

    print("\n=== 解析历史环境 201103（锚点，应有 lflist）===")
    e2 = resolve_historical("201103")
    print(e2.summary())

    print("\n=== 解析自定义环境（用本机 201103 文件演示）===")
    e3 = resolve_custom(DEFAULT_CARDS_DB,
                        os.path.join(HERE, "..", "lflist_201103.conf"),
                        master_rule="MR2", name="演示-自定义(201103文件)")
    print(e3.summary())
