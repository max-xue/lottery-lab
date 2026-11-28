#!/usr/bin/env python3
"""滚动回测 —— 判断「策略到底有没有比随机好」。

这是整个项目里最重要的模块，作用不是「证明能预测」，而是**防止自欺**。
设计原则：所有策略都必须跟随机基线摆在一起看，
没有对比就没有结论。

回测口径（严格）：
  第 t 期只用 t 期之前的数据算分数 → 生成 t 期的号 → 对比真实开奖。
  任何用到 t 期及以后数据的算法，都算数据泄漏，结论作废。

输出三条线：
  strategy  你的策略命中的号码个数
  random    同样注数、纯随机生成，命中个数
  expected  理论期望命中个数 = pick × pick / 池大小

判断标准：strategy 的均值必须落在 expected 的 95% 置信区间内，
否则先怀疑代码写错了（数据泄漏 / 生成器串了期），而不是先高兴。
"""
import json
import math
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import features  # noqa: E402
import generate  # noqa: E402
import registry  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
DATA = ROOT / "data" / "draws"


def load_draws(lottery_id):
    path = DATA / f"{lottery_id}.json"
    if not path.exists():
        return None
    return json.loads(path.read_text(encoding="utf-8"))


def hits_in_zone(picked, actual, zone):
    """一注在某一区命中几个号（数字型按位比，组合型按集合比）。"""
    if zone["unique"]:
        return len(set(picked) & set(actual))
    return sum(1 for a, b in zip(picked, actual) if a == b)


def expected_hits(lottery_id):
    """理论期望命中：每个区 pick × pick/池大小 之和。"""
    lot = registry.lottery_by_id(lottery_id)
    total = 0.0
    for z in lot["zones"]:
        pool = z["max"] - z["min"] + 1
        if z["unique"]:
            total += z["pick"] * z["pick"] / pool
        else:
            total += z["pick"] * (1 / pool)
    return total


def backtest(draws, lottery_id, strategy="freq", n_tickets=1, warmup=200, step=1):
    """滚动回测。

    warmup: 前多少期只用来建统计，不参与评估（样本太少分数没意义）。
    strategy: freq（按频次 z 排序取号）/ random（纯随机基线）
    """
    if len(draws) <= warmup:
        return {"error": f"数据不够：{len(draws)} 期，至少要 warmup({warmup})+1 期"}

    lot = registry.lottery_by_id(lottery_id)
    results = []
    for i in range(warmup, len(draws), step):
        train = draws[:i]
        actual = draws[i]
        for k in range(n_tickets):
            if strategy == "random":
                ticket = generate.gen_plain(lottery_id)
            else:
                scores = {}
                for z in lot["zones"]:
                    if z["unique"]:
                        scores[z["key"]] = features.build_scores(train, z["key"], lottery_id)
                ticket = generate._gen_with_scores(lot, scores)
            hit = 0
            for z in lot["zones"]:
                hit += hits_in_zone(ticket[z["key"]], actual["numbers"].get(z["key"], []), z)
            results.append(hit)
    return {
        "lottery": lottery_id,
        "strategy": strategy,
        "n_tickets": n_tickets,
        "evaluated_draws": len(range(warmup, len(draws), step)),
        "mean_hits": round(sum(results) / len(results), 3) if results else 0,
        "expected_hits": round(expected_hits(lottery_id), 3),
        "distribution": {str(k): results.count(k) for k in sorted(set(results))},
    }


def judge(result):
    """给回测结果一句话判定。

    用二项分布的正态近似算 95% 置信区间：mean ± 1.96 × sd/sqrt(n)。
    策略均值落在区间内 = 和随机没有显著差别（这才是预期结果）。
    """
    if "error" in result:
        return result["error"]
    n = result["evaluated_draws"] * result["n_tickets"]
    dist = result["distribution"]
    total = sum(dist.values())
    mean = result["mean_hits"]
    if total == 0:
        return "没有有效样本"
    var = sum((int(k) - mean) ** 2 * v for k, v in dist.items()) / total
    sd = math.sqrt(var)
    se = sd / math.sqrt(total) if total > 0 else 0
    lo, hi = mean - 1.96 * se, mean + 1.96 * se
    exp = result["expected_hits"]
    if lo <= exp <= hi:
        return (f"✓ 与随机基线无显著差异（策略 {mean:.2f}，理论 {exp:.2f}，"
                f"95%CI [{lo:.2f}, {hi:.2f}]）——这是正常结果")
    return (f"⚠ 偏离理论值（策略 {mean:.2f}，理论 {exp:.2f}，"
            f"95%CI [{lo:.2f}, {hi:.2f}]）——先查数据泄漏或过拟合，不要先高兴")


def backtest_split(draws, lottery_id="dlt", refit_every=100, warmup=800):
    """分摊风险回测 —— 偏好模型（tools/preference.py）的滚动样本外检验。

    这类策略的命中数和随机基线**完全一样**——选哪组号不影响它被摇出来的
    概率。所以拿命中数回测它是错的指标，只能自欺。

    正确的指标是**同号分摊人数**：中了之后有多少人和你一样。
    偏好模型的预测是「这组号有多招人喜欢」，
    所以回测看的是：模型说冷门的组合，实际同号人数是不是真的更少。

    严格滚动：第 t 期只用 t 期之前的数据拟合模型，预测第 t 期中奖组合的
    流行度；每 refit_every 期重新拟合一次（中间复用上一轮的系数，
    但那一轮也是用当期之前的数据拟合的，不算泄漏）。

    对照对象是**决策奖级**（头奖）的注数——那才是「有多少人和你同号」。
    """
    import preference
    import profiles

    prof = profiles.profile(lottery_id)
    if not prof:
        return {"error": f"{lottery_id} 没有偏好模型画像："
                         f"{profiles.SKIP_REASONS.get(lottery_id, '未定义原因')}"}
    zones = prof["zones"]
    p_exp = profiles.conds_prob(prof["exposure_conds"], zones)
    p_tgt = profiles.conds_prob(prof.get("target_conds") or prof["response_conds"],
                                zones)
    target = prof["target_tier"]
    exp_amt = prof["exposure_amount"]

    usable = [d for d in draws
              if preference.tier_by_amount(d, exp_amt) is not None
              and preference.tier_count(d, prof["response_tier"]) is not None
              and preference.tier_count(d, target) is not None]
    if len(usable) <= warmup:
        return {"error": f"数据不够：{len(usable)} 期，至少要 {warmup}+1 期"}

    preds, actuals = [], []
    beta = None
    means = None
    for i in range(warmup, len(usable)):
        if (i - warmup) % refit_every == 0:
            params = preference.fit(usable[:i], lottery_id)
            if params.get("error") or params.get("n", 0) < 300:
                continue
            beta = params["beta"]
            means = params["means"]
        if beta is None:
            continue
        d = usable[i]
        low = preference.tier_by_amount(d, exp_amt)
        if not low:
            continue
        T = low / p_exp
        feats = profiles.feature_row(prof, d["numbers"])
        logp = sum((feats[j] - means[j]) * beta[j + 1]
                    for j in range(len(feats)))
        tc = preference.tier_count(d, target)
        if tc is None:
            continue
        preds.append(logp)
        actuals.append(tc / (T * p_tgt))

    if len(preds) < 100:
        return {"error": "可用样本太少"}

    order = sorted(range(len(preds)), key=lambda j: preds[j])
    q = max(1, len(order) // 5)
    cold = [actuals[j] for j in order[:q]]
    hot = [actuals[j] for j in order[-q:]]
    cold_m = sum(cold) / len(cold)
    hot_m = sum(hot) / len(hot)

    # 五分位校准表
    buckets = []
    step = len(order) // 5
    for b in range(5):
        lo = b * step
        hi = len(order) if b == 4 else (b + 1) * step
        seg = order[lo:hi]
        if not seg:
            continue
        buckets.append({
            "quintile": b + 1,
            "n": len(seg),
            "predicted_log_pref": round(sum(preds[j] for j in seg) / len(seg), 4),
            "actual_co_winners": round(sum(actuals[j] for j in seg) / len(seg), 4),
        })

    return {
        "lottery": lottery_id,
        "name": prof["name"],
        "metric": "同号分摊人数（不是命中数——命中数与选号无关）",
        "n": len(preds),
        "spearman": round(preference._spearman(preds, actuals), 4),
        "cold_mean": round(cold_m, 4),
        "hot_mean": round(hot_m, 4),
        "split_ratio": round(hot_m / cold_m, 4) if cold_m > 0 else 0.0,
        "buckets": buckets,
        "note": "最不热 20% 的组合，实际同号人数只有最热 20% 的 "
                f"{cold_m / hot_m * 100:.0f}%——避开热门组合能提高中奖时的分摊份额",
    }


def synthetic_selftest(lottery_id="ssq", n_draws=800):
    """用合成数据自检回测逻辑本身对不对。

    合成数据是「纯随机」开奖，所以 strategy 和 random 都应该落在
    理论期望附近——如果这里就偏了，说明回测代码写错了，不是策略有本事。
    """
    lot = registry.lottery_by_id(lottery_id)
    draws = []
    for i in range(n_draws):
        ticket = generate.gen_plain(lottery_id)
        draws.append({"issue": f"S{i}", "date": "synthetic", "numbers": ticket})
    return {
        "strategy": backtest(draws, lottery_id, "freq", warmup=200),
        "random": backtest(draws, lottery_id, "random", warmup=200),
    }


def main():
    import argparse
    ap = argparse.ArgumentParser(description="滚动回测：策略 vs 随机基线")
    ap.add_argument("lottery", nargs="?", default="ssq")
    ap.add_argument("--n", type=int, default=1, help="每期生成几注")
    ap.add_argument("--warmup", type=int, default=200)
    ap.add_argument("--synthetic", action="store_true", help="用合成随机数据自检回测逻辑")
    args = ap.parse_args()

    if args.synthetic:
        print(f"▶ 合成数据自检（{args.lottery}，纯随机开奖）")
        out = synthetic_selftest(args.lottery, 800)
        for name, r in out.items():
            print(f"\n  [{name}]")
            print(f"    {judge(r)}")
        return

    draws = load_draws(args.lottery)
    if not draws:
        print(f"还没有 {args.lottery} 的历史数据。")
        print(f"先跑 tools/fetch.py {args.lottery}")
        print("或先自检回测逻辑：--synthetic")
        return

    print(f"▶ {registry.lottery_by_id(args.lottery)['name']} 滚动回测（{len(draws)} 期）")
    for strat in ("freq", "random"):
        r = backtest(draws, args.lottery, strat, args.n, args.warmup)
        print(f"\n  [{strat}]")
        print(f"    {judge(r)}")
        print(f"    命中分布：{r.get('distribution')}")


if __name__ == "__main__":
    main()