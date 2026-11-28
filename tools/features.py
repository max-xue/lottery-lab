#!/usr/bin/env python3
"""统计因子 —— 从历史开奖里算出的号码分数。

设计原则：**这里算的是「统计特征」，不是「预测信号」。**

每个因子都能算出来，但算得出 ≠ 有用。features 只负责把数字摆出来，
「它到底有没有预测力」交给 backtest.py 用滚动回测去判——
这是两个模块分开的理由，也是整个项目不自欺的结构保证。

因子清单：

  freq        出现频次 z-score（热号/冷号）
  gap         遗漏值：距上次出现的期数，以及它在历史遗漏分布里的百分位
  interval    间隔稳定性：出现间隔的均值 / 标准差
  cooccur     共现：两两号码同期出现的次数

输入是 draws 列表，每期形如：
  {"issue": "2024001", "date": "2024-01-02", "numbers": {"red": [...], "blue": [...]}}
"""
import math
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import registry  # noqa: E402


def _zone_numbers(draws, zone_key):
    """把所有期某一区的号码摊平成一个列表的列表。"""
    return [d["numbers"].get(zone_key, []) for d in draws]


def compute_freq(draws, zone_key, lottery_id):
    """频次 z-score。

    期望出现次数 = 总期数 × pick / 池大小。
    z = (实际出现次数 − 期望) / sqrt(期望 × (1 − pick/池大小))
    这是二项分布的正态近似，z 的绝对值大说明偏离期望明显。
    """
    lot = registry.lottery_by_id(lottery_id)
    z = registry.zone_by_key(lot, zone_key)
    pool = z["max"] - z["min"] + 1
    p = z["pick"] / pool
    n = len(draws)
    counts = {num: 0 for num in range(z["min"], z["max"] + 1)}
    for nums in _zone_numbers(draws, zone_key):
        for num in nums:
            if num in counts:
                counts[num] += 1
    expected = n * p
    sd = math.sqrt(expected * (1 - p)) if expected > 0 else 0
    out = {}
    for num, c in counts.items():
        out[num] = {
            "count": c,
            "expected": round(expected, 2),
            "z": round((c - expected) / sd, 3) if sd > 0 else 0.0,
        }
    return out


def compute_gap(draws, zone_key, lottery_id):
    """遗漏值：距上次出现过了多少期，以及历史遗漏分布的百分位。

    gap=0 表示上一期就出现过。百分位高说明「已经很久没出」——
    注意这**不是**「该出了」的证据，球没有记忆，只是记录一个状态。
    """
    lot = registry.lottery_by_id(lottery_id)
    z = registry.zone_by_key(lot, zone_key)
    pool = list(range(z["min"], z["max"] + 1))
    history = {num: [] for num in pool}
    last_seen = {num: None for num in pool}
    for i, nums in enumerate(_zone_numbers(draws, zone_key)):
        for num in nums:
            if num not in history:
                continue
            if last_seen[num] is not None:
                history[num].append(i - last_seen[num] - 1)
            last_seen[num] = i
    total = len(draws)
    out = {}
    for num in pool:
        if last_seen[num] is None:
            cur = total
        else:
            cur = total - last_seen[num] - 1
        hist = sorted(history[num])
        if hist:
            pct = sum(1 for h in hist if h <= cur) / len(hist) * 100
        else:
            pct = None
        out[num] = {
            "gap": cur,
            "gap_pct": round(pct, 1) if pct is not None else None,
            "max_gap": max(hist) if hist else None,
        }
    return out


def compute_interval(draws, zone_key, lottery_id):
    """间隔稳定性：出现间隔的均值 / 标准差。

    标准差小说明这个号「出得有节奏」；但节奏是观察者的错觉，
    随机序列的间隔本来就服从几何分布，波动是正常的。
    """
    lot = registry.lottery_by_id(lottery_id)
    z = registry.zone_by_key(lot, zone_key)
    pool = list(range(z["min"], z["max"] + 1))
    gaps = {num: [] for num in pool}
    last = {num: None for num in pool}
    for i, nums in enumerate(_zone_numbers(draws, zone_key)):
        for num in nums:
            if num not in gaps:
                continue
            if last[num] is not None:
                gaps[num].append(i - last[num])
            last[num] = i
    out = {}
    for num in pool:
        g = gaps[num]
        if len(g) >= 2:
            mean = sum(g) / len(g)
            var = sum((x - mean) ** 2 for x in g) / (len(g) - 1)
            out[num] = {"mean": round(mean, 2), "sd": round(math.sqrt(var), 2), "n": len(g)}
        else:
            out[num] = {"mean": None, "sd": None, "n": len(g)}
    return out


def compute_cooccur(draws, zone_key, lottery_id):
    """共现矩阵：两两号码在同一期出现的次数。"""
    lot = registry.lottery_by_id(lottery_id)
    z = registry.zone_by_key(lot, zone_key)
    pool = list(range(z["min"], z["max"] + 1))
    mat = {a: {b: 0 for b in pool} for a in pool}
    for nums in _zone_numbers(draws, zone_key):
        s = [n for n in nums if n in mat]
        for i, a in enumerate(s):
            for b in s[i + 1:]:
                mat[a][b] += 1
                mat[b][a] += 1
    return mat


def build_scores(draws, zone_key, lottery_id, weights=None):
    """把几个因子合成一个分数：{号码: 分数}。

    默认只用 freq 的 z 和 gap 的百分位，权重可调。
    分数高低**不代表**中奖概率高低，它只是「这个号在当前统计画像里
    是偏热还是偏冷」的一个连续读数。真正有没有用，backtest 会说话。
    """
    weights = weights or {"freq": 1.0, "gap": 0.5}
    freq = compute_freq(draws, zone_key, lottery_id)
    gap = compute_gap(draws, zone_key, lottery_id)
    scores = {}
    for num in freq:
        s = 0.0
        if "freq" in weights:
            s += weights["freq"] * freq[num]["z"]
        if "gap" in weights and gap[num]["gap_pct"] is not None:
            s += weights["gap"] * (gap[num]["gap_pct"] - 50) / 50
        scores[num] = round(s, 4)
    return scores


def summarize(draws, lottery_id):
    """给前端用的一份总览：每区每个号的关键数字。"""
    lot = registry.lottery_by_id(lottery_id)
    out = {"lottery": lottery_id, "draws": len(draws), "zones": {}}
    for z in lot["zones"]:
        freq = compute_freq(draws, z["key"], lottery_id)
        gap = compute_gap(draws, z["key"], lottery_id)
        out["zones"][z["key"]] = {
            "label": z["label"],
            "numbers": [
                {
                    "num": num,
                    "count": freq[num]["count"],
                    "z": freq[num]["z"],
                    "gap": gap[num]["gap"],
                    "gap_pct": gap[num]["gap_pct"],
                }
                for num in sorted(freq)
            ],
        }
    return out


if __name__ == "__main__":
    import json

    from pathlib import Path
    root = Path(__file__).resolve().parent.parent
    path = root / "data" / "draws" / "ssq.json"
    if not path.exists():
        print(f"还没有历史数据：{path}")
        print("先跑 tools/fetch.py ssq")
        raise SystemExit(1)
    draws = json.loads(path.read_text(encoding="utf-8"))
    print(json.dumps(summarize(draws, "ssq"), ensure_ascii=False, indent=2)[:2000])