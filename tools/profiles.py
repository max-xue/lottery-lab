#!/usr/bin/env python3
"""彩种画像 —— 奖级条件 + 特征定义。

偏好模型（preference.py）本来是照着大乐透写死的：奖级叫「一等奖」、
曝光量取「5 元奖」、特征算前区的三连号和奇偶。
换到双色球就全对不上了——奖级叫「六等奖」、条件是「中蓝球」、还要多算蓝球。

所以把「这个彩种的奖级长什么样」抽到这个文件里，
模型层只管按画像算，不再认具体彩种。

## 画像里有什么

    zones        各区的池大小和选号个数
    exposure     用哪个奖级反推总注数 T，以及它的匹配条件
    response     拟合偏好系数时用哪个奖级的注数当响应（要选噪声小的）
    target       做决策时看哪个奖级的注数（「有多少人和我选了同一组号」）
    cap          头奖单注封顶（触顶时分摊再少也拿不到更多）
    features     算哪些结构特征

## 匹配条件怎么写

一个条件是一个 dict：区名 → **恰好**中几个。没提到的区表示「不限」。

    {"red": 5, "blue": 1}      前区恰好中 5 个、蓝球恰好中 1 个
    {"blue": 1}                蓝球中 1 个（红球几个都行）——双��球的六等奖
    [{"front": 3, "back": 0}, ...]   多个条件是「或」——大乐透的 5 元奖

## 各彩种的条件都验过

不是照抄规则表，是用**销售额/2 反查**确认的：
各奖级反推出的总注数应当一致（彩票销售额含追加、复式，比纯注数略高）。
实测（各时代比值）：

  大乐透  一等奖 ~0.60  五元奖 0.83–0.98      ← 5 元奖口径最稳
  双色球  六个奖级全部 0.85–1.14              ← 条件与规则表完全一致
"""
import math
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import registry  # noqa: E402


def zone_probs(pool, pick):
    """组合型区「恰好中 a 个」的概率。"""
    total = math.comb(pool, pick)
    return {a: math.comb(pick, a) * math.comb(pool - pick, pick - a) / total
            for a in range(pick + 1)}


def match_prob(cond, zones):
    """一个匹配条件的概率。

    cond: {区名: 恰好中几个}，没提到的区不限。
    zones: {区名: {"pool":.., "pick":..}}
    """
    p = 1.0
    for key, exact in cond.items():
        z = zones[key]
        if z.get("unique", True):
            probs = zone_probs(z["pool"], z["pick"])
            if exact not in probs:
                raise ValueError(f"{key} 中 {exact} 个不可能（池 {z['pool']} 取 {z['pick']}）")
            p *= probs[exact]
        else:
            # 数字型：每位独立，取 1/池
            p *= (1.0 / z["pool"]) ** exact
    return p


def conds_prob(conds, zones):
    """多个条件「或」的概率。"""
    return sum(match_prob(c, zones) for c in conds)


# ── 特征定义 ──────────────────────────────────────────────────────
# kind:
#   n_gt       某区里 > value 的号有几个（生日号效应：>31 的号不能当生日）
#   run_ge     某区里有没有 value 个以上的连号
#   odd_count  某区奇数个数
#   odd_flag   某区奇数个数是否为奇（用于单号区）
def feature_value(kind, nums, zone, value=None):
    if kind == "n_gt":
        return float(sum(1 for v in nums if v > value))
    if kind == "run_ge":
        v = sorted(nums)
        best = cur = 1
        for a, b in zip(v, v[1:]):
            cur = cur + 1 if b - a == 1 else 1
            best = max(best, cur)
        return 1.0 if best >= value else 0.0
    if kind == "odd_count":
        return float(sum(1 for v in nums if v % 2))
    if kind == "odd_flag":
        return float(sum(1 for v in nums if v % 2) % 2)
    raise ValueError(f"未知特征类型：{kind}")


# ── 画像 ──────────────────────────────────────────────────────────
PROFILES = {
    "dlt": {
        "name": "大乐透",
        "zones": {"front": {"pool": 35, "pick": 5, "unique": True},
                  "back": {"pool": 12, "pick": 2, "unique": True}},
        # 曝光量：最底层那个固定奖级（单注 5 元）。
        # **按奖金金额认，不按奖级名**——奖级名换过（六等→九等→七等），
        # 但「单注 5 元」这个特征从头到尾没变。
        "exposure_amount": 5,
        "exposure_conds": [{"front": 3, "back": 0}, {"front": 2, "back": 1},
                           {"front": 1, "back": 2}, {"front": 0, "back": 2}],
        # 拟合响应：一等奖（语义从头到尾没变过）
        "response_tier": "一等奖",
        "response_conds": [{"front": 5, "back": 2}],
        # 决策目标：头奖注数 = 有多少人和你选了完全相同的一组号
        "target_tier": "一等奖",
        "cap": 10_000_000,
        "features": [
            {"kind": "n_gt", "zone": "front", "value": 31, "label": "含大号个数（>31）"},
            {"kind": "run_ge", "zone": "front", "value": 3, "label": "三连号"},
            {"kind": "odd_count", "zone": "front", "label": "奇数个数"},
        ],
        "note": "前区 5/35 + 后区 2/12。头奖要求前区全中 + 后区全中，"
                "所以「多少人和你同号」完全由你的选择决定——分摊杠杆成立。",
    },
    "ssq": {
        "name": "双色球",
        "zones": {"red": {"pool": 33, "pick": 6, "unique": True},
                  "blue": {"pool": 16, "pick": 1, "unique": True}},
        # 曝光量：六等奖「中蓝球」（红球中几个都行）——最宽的条件，隐含注数最稳
        "exposure_amount": 5,
        "exposure_conds": [{"blue": 1}],
        # 拟合响应：一等奖（6 红 + 蓝，精确匹配）。
        # 试过三等奖（5+1，注数多噪声小）和二等奖（6+0，只测红球）：
        # 样本外指标三者接近（ρ 0.12–0.13、冷/热 1.12–1.18），
        # 但只有头奖满足 E[y] = T·p·exp(θ·x) 这个模型形式
        # （三等奖是 6 个子集的聚合，偏好被稀释，形式不成立），
        # 而且头奖同时含红球和蓝球，决策需要的就是这个联合分数。
        "response_tier": "一等奖",
        "response_conds": [{"red": 6, "blue": 1}],
        # 决策目标：一等奖（6 红 + 蓝）——精确匹配，分摊由选择决定
        "target_tier": "一等奖",
        "cap": 10_000_000,
        "features": [
            {"kind": "n_gt", "zone": "red", "value": 31, "label": "含大号个数（>31）"},
            {"kind": "run_ge", "zone": "red", "value": 3, "label": "三连号"},
            {"kind": "odd_count", "zone": "red", "label": "奇数个数"},
            {"kind": "odd_flag", "zone": "blue", "label": "蓝球为奇"},
        ],
        "note": "红球 6/33 + 蓝球 1/16。头奖要求 6+1 精确匹配，"
                "分摊由选择决定——分摊杠杆成立。",
    },
}

# 为什么某些彩种不做这个模型
SKIP_REASONS = {
    "kl8": "快乐8 的奖金取决于「10 个号里中几个」，分摊人数由开奖决定、"
           "跟你选哪 10 个号无关（选热门还是冷门，命中分布完全一样）。"
           "所以没有可利用的分摊杠杆。",
    "qlc": "七乐彩销量只有双色的十分之一，头奖注数常年 0–3 注，"
           "同号人数的噪声远大于偏好效应，测不出来。",
    "fc3d": "福彩3D 是数字型，奖级固定（直选 1040 元），"
            "奖金不随中奖人数分摊——没有分摊杠杆。",
    "p3": "同福彩3D，固定奖不分摊。",
    "p5": "同福彩3D，固定奖不分摊。",
    "qx": "七星彩前六位奖金固定，头奖要 6 位全中，但销量小、"
          "同号人数噪声大，且特别号规则 2020 年变过。",
}


def profile(lottery_id):
    """取画像。没有画像的彩种返回 None。"""
    return PROFILES.get(lottery_id)


def supported(lottery_id):
    return lottery_id in PROFILES


def zone_list(profile_):
    """画像里的区，按稳定顺序返回 [(key, zone_dict)]。"""
    return list(profile_["zones"].items())


def feature_row(profile_, numbers):
    """按画像算一组号码的特征向量。"""
    out = []
    for f in profile_["features"]:
        nums = numbers.get(f["zone"], [])
        out.append(feature_value(f["kind"], nums, profile_["zones"][f["zone"]],
                                 f.get("value")))
    return out
