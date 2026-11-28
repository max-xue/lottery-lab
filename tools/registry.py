#!/usr/bin/env python3
"""彩种注册表 —— 整个系统的定义层。

设计思路：页面里不写死任何一个彩种，
一个彩种 = 一条定义，抓数脚本按定义去抓，生成器和校验器按定义去算。

两种规则形态，用 zones 里的 unique 字段区分：

  组合型（unique=True）  红球 33 选 6 —— 同一注里号码不重复
  数字型（unique=False） 3D 的百/十/个位 —— 每一位独立，可以重复

生成器、校验器、回测器共用同一份定义，所以「生成出不合法的号」
这类 bug 在结构上就不可能出现——校验器就是拿定义去验的。

长期目标（见 README「长期目标」一节）：从「规则选号」走到「概率预测」。
这个文件里的 `predictability` 字段就是那个目标的账本——
每个彩种现在能预测到什么程度，写在定义里，不靠嘴说。
"""

import re

# 彩种定义。
#
# zones 里每条：
#   key      内部键名（red / blue / front / back / d1...）
#   label    中文名（页面显示用）
#   pick     这一区选几个号
#   min/max  号码取值区间（闭区间）
#   unique   True=同区不重复（组合型）；False=可以重复（数字型）
#
# combos      组合总数（算中奖概率的分母）
# jackpot     头奖概率 = 1 / combos
# payout      奖级表，回测算期望收益要用；暂时留空的是还没整理
# predictability  可预测性评级：none / low / medium / market
#                 这是「长期目标」的进度账本，不是营销话术
LOTTERIES = {
    "ssq": {
        "name": "双色球",
        "org": "福彩",
        "schedule": "每周二、四、六 21:30",
        "zones": [
            {"key": "red", "label": "红球", "pick": 6, "min": 1, "max": 33, "unique": True},
            {"key": "blue", "label": "蓝球", "pick": 1, "min": 1, "max": 16, "unique": True},
        ],
        "combos": 17_721_088,
        "jackpot": "1/17,721,088",
        "payout": [],
        "predictability": "none",
        "ev_lever": "分摊（已验证）",
        "note": "双区组合型，主力彩种。红球 6/33 + 蓝球 1/16，头奖要求 6+1 精确匹配，"
                "所以「多少人和你同号」完全由你的选择决定——分摊杠杆成立。"
                "号码层面当前无信号（世代扫描 z 全部 <3）。"
                "偏好模型实测：含 >31 的号每多一个，同号人数少约 16%（z=-4.99），"
                "三连号多 12%，奇数蓝球少 8%。",
    },
    "dlt": {
        "name": "大乐透",
        "org": "体彩",
        "schedule": "每周一、三、六 21:25",
        "zones": [
            {"key": "front", "label": "前区", "pick": 5, "min": 1, "max": 35, "unique": True},
            {"key": "back", "label": "后区", "pick": 2, "min": 1, "max": 12, "unique": True},
        ],
        "combos": 21_425_712,
        "jackpot": "1/21,425,712",
        "payout": [],
        "predictability": "none",
        "ev_lever": "分摊（已验证）",
        "note": "双区组合型，组合空间比双色球还大。"
                "**前区（35 球机）在 2008–2013 存在过真实物理偏差**——"
                "分半一致性 r=+0.83（置换 p<1e-4），同期后区（另一台机）完全正常，"
                "是那台摇奖机的缺陷；2014 换机后偏差归零（当前 z=-0.21）。"
                "号码层面当前无信号，但有一条已验证的期望收益杠杆：避开人群热门组合。",
    },
    "qlc": {
        "name": "七乐彩",
        "org": "福彩",
        "schedule": "每周一、三、五 21:15",
        "zones": [
            {"key": "main", "label": "基本号", "pick": 7, "min": 1, "max": 30, "unique": True},
        ],
        "combos": 2_035_800,
        "jackpot": "1/2,035,800",
        "payout": [],
        "predictability": "none",
        "note": "单区组合型，组合空间最小，做统计最舒服。",
    },
    "kl8": {
        "name": "快乐8",
        "org": "福彩",
        "schedule": "每天 21:30",
        "zones": [
            {"key": "main", "label": "选号", "pick": 10, "min": 1, "max": 80, "unique": True,
             "draw_count": 20},
        ],
        "combos": 1_646_492_110_120,
        "jackpot": "1/891万（选十中十 = C(20,10)/C(80,10)，组合空间是 C(80,10)）",
        "payout": [],
        "predictability": "none",
        "note": "大池单区，投注选 10 个号，但开奖时开出 20 个号。"
                "draw_count=20 表示开奖号个数，pick=10 是投注选号个数——两者不能混。",
    },
    "fc3d": {
        "name": "福彩3D",
        "org": "福彩",
        "schedule": "每天 20:30",
        "zones": [
            {"key": "d1", "label": "百位", "pick": 1, "min": 0, "max": 9, "unique": False},
            {"key": "d2", "label": "十位", "pick": 1, "min": 0, "max": 9, "unique": False},
            {"key": "d3", "label": "个位", "pick": 1, "min": 0, "max": 9, "unique": False},
        ],
        "combos": 1_000,
        "jackpot": "1/1,000（直选）",
        "payout": [],
        "predictability": "none",
        "note": "数字型，三位可重复。组合空间只有 1000，样本/空间比最高。",
    },
    "p3": {
        "name": "排列三",
        "org": "体彩",
        "schedule": "每天 20:30",
        "zones": [
            {"key": "d1", "label": "百位", "pick": 1, "min": 0, "max": 9, "unique": False},
            {"key": "d2", "label": "十位", "pick": 1, "min": 0, "max": 9, "unique": False},
            {"key": "d3", "label": "个位", "pick": 1, "min": 0, "max": 9, "unique": False},
        ],
        "combos": 1_000,
        "jackpot": "1/1,000（直选）",
        "payout": [],
        "predictability": "none",
        "note": "数字型，三位可重复。组合空间只有 1000，样本/空间比最高。"
                "probe.py 已做全套检验（2026-11）：单位置均匀性、转移独立性、"
                "位间配对、和值、整注分布、分段同质、样本外兑现，"
                "Bonferroni 校正后全部不显著。"
                "唯一边缘项是百位-个位配对（V=0.037，4 折留出命中 0.1079 vs 基线 0.10），"
                "但直选回本需单位命中率 0.1923，差距过大，不具实用价值。",
    },
    "p5": {
        "name": "排列五",
        "org": "体彩",
        "schedule": "每天 20:30",
        "zones": [
            {"key": "d1", "label": "万位", "pick": 1, "min": 0, "max": 9, "unique": False},
            {"key": "d2", "label": "千位", "pick": 1, "min": 0, "max": 9, "unique": False},
            {"key": "d3", "label": "百位", "pick": 1, "min": 0, "max": 9, "unique": False},
            {"key": "d4", "label": "十位", "pick": 1, "min": 0, "max": 9, "unique": False},
            {"key": "d5", "label": "个位", "pick": 1, "min": 0, "max": 9, "unique": False},
        ],
        "combos": 100_000,
        "jackpot": "1/100,000",
        "payout": [],
        "predictability": "none",
        "note": "五位数字型，可重复。",
    },
    "qx": {
        "name": "七星彩",
        "org": "体彩",
        "schedule": "每周二、五、日 21:00",
        "zones": [
            {"key": "d1", "label": "第1位", "pick": 1, "min": 0, "max": 9, "unique": False},
            {"key": "d2", "label": "第2位", "pick": 1, "min": 0, "max": 9, "unique": False},
            {"key": "d3", "label": "第3位", "pick": 1, "min": 0, "max": 9, "unique": False},
            {"key": "d4", "label": "第4位", "pick": 1, "min": 0, "max": 9, "unique": False},
            {"key": "d5", "label": "第5位", "pick": 1, "min": 0, "max": 9, "unique": False},
            {"key": "d6", "label": "第6位", "pick": 1, "min": 0, "max": 9, "unique": False},
            {"key": "d7", "label": "第7位(特别号)", "pick": 1, "min": 0, "max": 14, "unique": False,
             "changed_at": "2020-01-01", "max_before": 9},
        ],
        "combos": 15_000_000,
        "jackpot": "1/15,000,000",
        "payout": [],
        "predictability": "none",
        "note": "前六位各 0-9，第七位是特别号。**特别号的范围改过**："
                "2020 年之前是 0-9，2020 年起才是 0-14（实测开奖号出现过 11/13/14 才确认）。"
                "所以历史数据不能整个池子一起做均匀性检验——按 15 个格子算期望，"
                "2011–2018 那段会算出 χ²=520（z=+105）的假信号。"
                "zone 里的 changed_at / max_before 就是给这个用的。",
    },
}

PRIZE_RULES = {
    "ssq": [
        ("一等奖", (6, 1)),
        ("二等奖", (6, 0)),
        ("三等奖", (5, 1)),
        ("四等奖", (5, 0)),
        ("四等奖", (4, 1)),
        ("五等奖", (4, 0)),
        ("五等奖", (3, 1)),
        ("六等奖", (2, 1)),
        ("六等奖", (1, 1)),
        ("六等奖", (0, 1)),
    ],
    "dlt": [
        ("一等奖", (5, 2)),
        ("二等奖", (5, 1)),
        ("三等奖", (5, 0)),
        ("四等奖", (4, 2)),
        ("五等奖", (4, 1)),
        ("六等奖", (3, 2)),
        ("七等奖", (4, 0)),
        ("八等奖", (3, 1)),
        ("八等奖", (2, 2)),
        ("九等奖", (3, 0)),
        ("九等奖", (1, 2)),
        ("九等奖", (2, 1)),
        ("九等奖", (0, 2)),
    ],
    "qlc": [
        ("一等奖", (7,)),
        ("三等奖", (6,)),
        ("五等奖", (5,)),
        ("七等奖", (4,)),
    ],
    "kl8": [
        ("x10z10", (10,)),
        ("x10z9", (9,)),
        ("x10z8", (8,)),
        ("x10z7", (7,)),
        ("x10z6", (6,)),
        ("x10z5", (5,)),
        ("x10z0", (0,)),
    ],
    "fc3d": [("直选", (1, 1, 1))],
    "p3": [("直选", (1, 1, 1))],
    "p5": [("直选", (1, 1, 1, 1, 1))],
    "qx": [("直选", (1, 1, 1, 1, 1, 1, 1))],
}

# 可预测性等级的中文说明。README 和页面都从这里取，口径只写一处。
#
# 注意口径：这个评级说的是「**能不能预测开奖号码**」。
# 「期望收益能不能提高」是另一回事——大乐透的号码预测评级是 none，
# 但它有一条已验证的分摊杠杆（见各彩种的 ev_lever 字段）。
PREDICTABILITY_LEVELS = {
    "none": {
        "label": "无信号",
        "hint": "开奖是独立同分布的物理随机过程，历史不提供未来信息。"
                "能做的是规则选号和分布控制，不是提高中奖率。",
    },
    "low": {
        "label": "弱信号",
        "hint": "统计上可能有微弱的结构偏差（机械摇奖的物理偏差、数字型的位间相关），"
                "但样本量与组合空间的比例决定了它几乎无法被验证，更无法被利用。",
    },
    "medium": {
        "label": "中等信号",
        "hint": "存在可重复的结构，且样本足够验证。目前清单里没有彩种落在这里。",
    },
    "market": {
        "label": "市场信号",
        "hint": "不是号码，是赔率市场（竞彩足球等）。球队数据、伤停、赔率确实含信息，"
                "但抽水后期望仍为负，且属于另一个形态，不在本系统的号码预测范围。",
    },
}


def lottery_by_id(lid):
    """按 id 取彩种定义。"""
    return LOTTERIES.get(lid)


_SCHEDULE_TIME = re.compile(r"(\d{1,2}):(\d{2})")


def draw_time(lid):
    """开奖时刻 (时, 分)，从 schedule 文案里取；取不到就按 21:30。

    选号记录要跟「加入之后的下一期」比对，光看日期不够：
    开奖当天 21:30 之后才加入的号，其实已经赶不上当期了。
    """
    lot = lottery_by_id(lid) or {}
    m = _SCHEDULE_TIME.search(lot.get("schedule", ""))
    if not m:
        return 21, 30
    return int(m.group(1)), int(m.group(2))


def zone_hits(picked, actual, zone):
    """一注在某一区命中几个号。

    组合型按集合比（红球 6 中 3），数字型按位比（百位 8 对上 8 才算）。
    """
    if zone["unique"]:
        return len(set(picked) & set(actual))
    return sum(1 for a, b in zip(picked, actual) if a == b)


def ticket_hits(lottery_id, ticket, draw_numbers):
    """一注号码对一期开奖的每区命中数，顺序跟 zones 一致。"""
    lot = lottery_by_id(lottery_id)
    if not lot:
        return []
    return [
        zone_hits(ticket.get(z["key"], []), draw_numbers.get(z["key"], []), z)
        for z in lot["zones"]
    ]


def prize_tier(lottery_id, hits):
    """按每区命中数判定奖级，返回 (奖级名, 命中的档位)。

    规则表按「精确命中数」写死：没列出来的组合就是不中奖。
    双色球 6+1 是头奖，5+1 是三等奖——这种「差一个红球就降两级」的
    规则只能查表，算不出来。
    """
    rules = PRIZE_RULES.get(lottery_id)
    if not rules:
        return None, None
    for tier, pattern in rules:
        if tuple(hits) == pattern:
            return tier, pattern
    return None, None


def check_ticket(lottery_id, ticket, draw):
    """把一注号码和一期开奖对上，返回中奖详情。

    draw 是 draws/<id>.json 里的一条记录（含 numbers 与 prize）。
    奖金取当期的**实际**单注奖金，不是理论值——所以这里读 prize 字段，
    拿不到就把 amount 留空，页面显示「奖金未知」而不是编一个数。
    """
    lot = lottery_by_id(lottery_id)
    if not lot or not draw:
        return None
    actual = draw.get("numbers") or {}
    hits = ticket_hits(lottery_id, ticket, actual)
    tier, pattern = prize_tier(lottery_id, hits)

    prize = (draw.get("prize") or {}).get(tier) or {} if tier else {}
    return {
        "issue": draw.get("issue"),
        "date": draw.get("date"),
        "actual": actual,
        "hits": hits,
        "zone_hits": {
            z["key"]: {"label": z["label"], "hit": hits[i], "pick": z["pick"]}
            for i, z in enumerate(lot["zones"])
        },
        "tier": tier,
        "amount": prize.get("amount"),
        "won": bool(tier),
    }


def zone_by_key(lottery, key):
    """在某个彩种里按 key 取分区。"""
    for z in lottery["zones"]:
        if z["key"] == key:
            return z
    return None


def zone_range(zone, date=None):
    """某个区在某期的取值范围 (min, max)。

    有些区的规则改过（七星彩特别号 2020 年从 0-9 变成 0-14）。
    拿今天的范围去校验历史数据、或拿今天的期望去做历史统计，
    都会得出「数据里有巨大偏差」的错误结论——
    实测七星彩特别号会算出 χ²=520、z=+105 的假信号。

    date 传 None 时按当前规则走。
    """
    lo = zone["min"]
    hi = zone["max"]
    changed = zone.get("changed_at")
    if date and changed and date < changed and zone.get("max_before") is not None:
        hi = zone["max_before"]
    return lo, hi


def rule_epochs(lottery):
    """这个彩种有哪些规则变更点。返回 [(日期, 说明)]，没有就空表。"""
    out = []
    for z in lottery["zones"]:
        if z.get("changed_at"):
            out.append((z["changed_at"],
                        f"{z['label']}：{z['min']}-{z.get('max_before', z['max'])} "
                        f"→ {z['min']}-{z['max']}"))
    return sorted(out)


def total_pick(lottery):
    """一注总共几个号（各区 pick 之和）。"""
    return sum(z["pick"] for z in lottery["zones"])


def is_numeric(lottery):
    """是不是数字型（各区都允许重复）。"""
    return all(not z["unique"] for z in lottery["zones"])


def validate_ticket(lottery_id, ticket):
    """校验一注号码是否合法。返回 (ok, 原因列表)。

    ticket 形如 {"red": [1,2,3,4,5,6], "blue": [7]}
    生成器出来的号也要过这一关——不靠「相信生成逻辑」，
    靠拿定义硬验，不靠生成逻辑自证。
    """
    lot = lottery_by_id(lottery_id)
    if not lot:
        return False, [f"未知彩种：{lottery_id}"]
    if not isinstance(ticket, dict):
        return False, ["号码必须是 dict（key=分区名，value=号码列表）"]

    errors = []
    expected_keys = {z["key"] for z in lot["zones"]}
    actual_keys = set(ticket.keys())
    if actual_keys != expected_keys:
        missing = expected_keys - actual_keys
        extra = actual_keys - expected_keys
        if missing:
            errors.append(f"缺少分区：{'、'.join(sorted(missing))}")
        if extra:
            errors.append(f"多余分区：{'、'.join(sorted(extra))}")

    for z in lot["zones"]:
        nums = ticket.get(z["key"])
        if nums is None:
            continue
        if not isinstance(nums, list):
            errors.append(f"{z['label']} 必须是列表")
            continue
        if len(nums) != z["pick"]:
            errors.append(f"{z['label']} 应选 {z['pick']} 个，实际 {len(nums)} 个")
        for n in nums:
            if not isinstance(n, int) or isinstance(n, bool):
                errors.append(f"{z['label']} 含非整数：{n!r}")
            elif not (z["min"] <= n <= z["max"]):
                errors.append(f"{z['label']} 的 {n} 超出范围 {z['min']}-{z['max']}")
        if z["unique"] and len(set(nums)) != len(nums):
            errors.append(f"{z['label']} 有重复号码（该区不允许重复）")

    return (not errors), errors


def validate_draw(lottery_id, numbers, date=None):
    """校验一期**开奖数据**（不是投注号码）。

    跟 validate_ticket 的区别有两处：
      1. 数量按 draw_count 而不是 pick
         （快乐8 这类彩种开奖开 20 个号、投注只选 10 个，混用会误杀全部历史数据）
      2. 取值范围按**当期规则**，不是按现在的规则
         （七星彩特别号 2020 年前是 0-9；拿 0-14 去统计那段历史，
           会算出 χ²=520、z=+105 的假偏差）
    """
    lot = lottery_by_id(lottery_id)
    if not lot:
        return False, [f"未知彩种：{lottery_id}"]
    if not isinstance(numbers, dict):
        return False, ["号码必须是 dict"]

    errors = []
    for z in lot["zones"]:
        nums = numbers.get(z["key"])
        if nums is None:
            errors.append(f"缺少分区：{z['key']}")
            continue
        if not isinstance(nums, list):
            errors.append(f"{z['label']} 必须是列表")
            continue
        want = z.get("draw_count", z["pick"])
        if len(nums) != want:
            errors.append(f"{z['label']} 应有 {want} 个开奖号，实际 {len(nums)} 个")
        lo, hi = zone_range(z, date)
        for n in nums:
            if not isinstance(n, int) or isinstance(n, bool):
                errors.append(f"{z['label']} 含非整数：{n!r}")
            elif not (lo <= n <= hi):
                errors.append(f"{z['label']} 的 {n} 超出范围 {lo}-{hi}")
        if z["unique"] and len(set(nums)) != len(nums):
            errors.append(f"{z['label']} 有重复号码")
    return (not errors), errors


def selftest():
    """定义层的自检：组合数算得对不对、校验器判得对不对。

    组合数用 math.comb 重算，跟定义里写死的 combos 比对——
    写死的数字是给人看的，这里验的是它没写错。
    """
    from math import comb

    problems = []
    for lid, lot in LOTTERIES.items():
        total = 1
        for z in lot["zones"]:
            if z["unique"]:
                total *= comb(z["max"] - z["min"] + 1, z["pick"])
            else:
                total *= (z["max"] - z["min"] + 1) ** z["pick"]
        if total != lot["combos"]:
            problems.append(f"{lot['name']} 组合数对不上：定义 {lot['combos']}，实算 {total}")

    ok, errs = validate_ticket("ssq", {"red": [1, 2, 3, 4, 5, 6], "blue": [7]})
    if not ok:
        problems.append(f"双色球合法号码被判错：{errs}")

    ok, errs = validate_ticket("ssq", {"red": [1, 1, 2, 3, 4, 5], "blue": [7]})
    if ok:
        problems.append("双色球重复红球没被判出来")

    ok, errs = validate_ticket("fc3d", {"d1": [1], "d2": [1], "d3": [1]})
    if not ok:
        problems.append(f"3D 的重复位被判错：{errs}")

    return problems


if __name__ == "__main__":
    issues = selftest()
    if issues:
        print("✗ 定义层自检失败：")
        for p in issues:
            print("  -", p)
        raise SystemExit(1)
    print(f"✓ 定义层自检通过：{len(LOTTERIES)} 个彩种，组合数全部对得上")
    for lid, lot in LOTTERIES.items():
        print(f"  {lid:6s} {lot['name']:6s} 组合 {lot['combos']:>15,}  可预测性 {lot['predictability']}")