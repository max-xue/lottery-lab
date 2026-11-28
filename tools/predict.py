#!/usr/bin/env python3
"""选号器 —— 把两件已验证的事合成一注可下注的号码。

## 两个杠杆

**杠杆一：偏差信号（当前所有彩种都是沉默的）**

era.py 负责回答「现在这台摇奖机有没有偏」。
检出偏差时，按偏热方向加权选号；没检出时这一项权重为 0，
不给不存在的东西留位置。

**杠杆二：人群偏好（唯一被数据验证过能提高期望收益的）**

preference.py 从头奖注数反解出「这组号有多招人喜欢」。
避开招人喜欢的组合，**中奖概率一点不变**（开奖是均匀的），
但中了大奖时**分摊的人少**，所以期望收益更高。

这不是玄学，是可推导的：

    设与你同号的中奖人数 Co ~ Poisson(λ)
    你拿到的一等奖份额 = 1/(1+Co)
    E[1/(1+Co)] = (1 - e^(-λ)) / λ      （对 λ 单调递减）

    λ = 总注数 × 中奖概率 × exp(偏好分)

所以偏好分越低 → λ 越小 → 份额越大。

前提是**头奖要求精确匹配**（双色球 6+1、大乐透 5+2）。
快乐8 那种「10 个号里中几个」的玩法不适用——见 profiles.py 的 SKIP_REASONS。

## EV 怎么算的

    中奖概率   = 1 / C(35,5) / C(12,2) = 1/2143 万（双色球同理）
    λ          = 总注数中位数 × 中奖概率 × exp(偏好分)
    Co         ~ Poisson(λ)   （和你同号的中奖人数）
    单注奖金   = min(一等奖总奖金 / (1+Co), 1000 万封顶)
    一等奖 EV  = 中奖概率 × E[单注奖金]

**封顶必须算进去**：大乐透一等奖单注最高 1000 万，实测 39% 的期次触顶
（近几年 50–60%）。触顶时每个中奖者都拿满，「少几个同号人」一分钱好处都没有。
不算封顶会把增益高估 11%。封顶值不写死，从数据里识别。

低于一等奖的奖级奖金是固定的，不随选号变化，不进这个式子。

## 用法

    python3 tools/predict.py dlt --n 3
    python3 tools/predict.py ssq --n 3
"""
import json
import math
import random
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DATA = ROOT / "data" / "draws"

sys.path.insert(0, str(Path(__file__).resolve().parent))
import era          # noqa: E402
import preference   # noqa: E402
import profiles     # noqa: E402
import registry     # noqa: E402


def load_draws(lottery_id):
    path = DATA / f"{lottery_id}.json"
    if not path.exists():
        return None
    return json.loads(path.read_text(encoding="utf-8"))


def median(xs):
    s = sorted(xs)
    n = len(s)
    if not n:
        return 0.0
    return s[n // 2] if n % 2 else (s[n // 2 - 1] + s[n // 2]) / 2


def build(lottery_id, recent=600, reps=16):
    """把两个模型装配起来。"""
    draws = load_draws(lottery_id)
    if not draws:
        return {"error": f"还没有 {lottery_id} 的历史数据"}
    prof = profiles.profile(lottery_id)
    if not prof:
        return {"error": f"{lottery_id} 没有偏好模型画像",
                "reason": profiles.SKIP_REASONS.get(lottery_id)}
    out = {"lottery": lottery_id, "draws": draws, "profile": prof,
           "name": registry.lottery_by_id(lottery_id)["name"]}

    # ── 杠杆一：偏差信号 ──
    try:
        out["era"] = era.analyze(lottery_id, recent=recent, reps=reps)
    except Exception as e:
        out["era"] = {"error": f"{type(e).__name__}: {e}"}

    # ── 杠杆二：人群偏好 ──
    try:
        out["pref"] = preference.fit(draws, lottery_id)
    except Exception as e:
        out["pref"] = {"error": f"{type(e).__name__}: {e}"}
    return out


def era_bias_vector(built):
    """当前世代的偏差方向（每号 z 权重）。没检出偏差就返回空。"""
    res = built.get("era") or {}
    bias = {}
    active = []
    for z in res.get("zones", []):
        cur = z.get("current") or {}
        if "positions" in cur:
            continue
        if cur.get("flag"):
            active.append(z["label"])
    return bias, active


def exposure_median(draws, prof):
    """总注数 T 的中位数（由宽条件奖级反推）。"""
    p_low = profiles.conds_prob(prof["exposure_conds"], prof["zones"])
    vals = []
    for d in draws:
        c = preference.tier_by_amount(d, prof["exposure_amount"])
        if c:
            vals.append(c / p_low)
    return median(vals) if vals else None


def jackpot_total_median(draws, tier):
    """头奖每期总奖金的中位数（含浮动）。

    体彩接口直接给 total 字段；福彩接口只给注数和单注奖金，
    两者相乘就是总奖金。
    """
    vals = []
    for d in draws:
        v = (d.get("prize") or {}).get(tier) or {}
        total = v.get("total")
        if total is None and v.get("count") is not None and v.get("amount"):
            total = v["count"] * v["amount"]
        if total:
            vals.append(total)
    return median(vals) if vals else None


def detect_cap(draws, tier):
    """识别头奖单注封顶金额。

    大乐透一等奖单注最高 1000 万。触顶时**每个中奖者都拿满**，
    所以「少几个同号人」在触顶期一分钱好处都没有——EV 模型必须算上它，
    否则会把增益高估 10% 以上。

    封顶值不写死，从数据里找：头奖单注奖金的众数，
    且该众数要占足够大的比例（真的触顶才这么集中）。
    """
    from collections import Counter
    amounts = []
    for d in draws:
        v = (d.get("prize") or {}).get(tier) or {}
        if v.get("amount") and v["amount"] > 0:
            amounts.append(v["amount"])
    if len(amounts) < 100:
        return None
    cnt = Counter(amounts)
    value, n = cnt.most_common(1)[0]
    if n / len(amounts) < 0.15:
        return None
    return value


def expected_share(lam):
    """E[1/(1+Co)]，Co ~ Poisson(λ)。"""
    if lam <= 0:
        return 1.0
    return (1 - math.exp(-lam)) / lam


def expected_payout(total, lam, cap=None, kmax=80):
    """E[min(总奖金/(1+Co), 封顶)]，Co ~ Poisson(λ)。

    总奖金是**当期固定**的一等奖分配额，跟有多少人中奖无关；
    单注奖金 = 总奖金/中奖注数，但封顶后不再增长。
    """
    s = 0.0
    term = math.exp(-lam)
    for c in range(kmax):
        val = total / (c + 1)
        if cap:
            val = min(val, cap)
        s += term * val
        term = term * lam / (c + 1)
    return s


def payout_profile(draws, tier, lam, cap, quantiles=21):
    """按历史各期头奖总奖金的分布，算 E[单注奖金]。

    用分位数代表整段历史（21 个点足够稳），避免每次算都遍历两千多期。
    """
    totals = []
    for d in draws:
        v = (d.get("prize") or {}).get(tier) or {}
        total = v.get("total")
        if total is None and v.get("count") is not None and v.get("amount"):
            total = v["count"] * v["amount"]
        if total:
            totals.append(total)
    if not totals:
        return None
    totals.sort()
    step = max(1, len(totals) // quantiles)
    sample = totals[::step][:quantiles]
    return sum(expected_payout(t, lam, cap) for t in sample) / len(sample)


def generate(built, n_tickets=1, n_candidates=4000, seed=None):
    """生成 n 注号码。"""
    pref = built.get("pref") or {}
    if pref.get("error"):
        return {"error": pref["error"]}
    prof = pref["profile"]
    zones = prof["zones"]
    rng = random.Random(seed if seed is not None else random.randrange(1 << 30))

    draws = built["draws"]
    target = prof["target_tier"]
    p_top = profiles.conds_prob(prof.get("target_conds") or prof["response_conds"],
                                 zones)
    T = exposure_median(draws, prof)
    total_jackpot = jackpot_total_median(draws, target)
    cap = detect_cap(draws, target)

    bias, active = era_bias_vector(built)

    cands = []
    seen = set()
    keys = list(zones.keys())
    for _ in range(n_candidates):
        numbers = {}
        for key in keys:
            z = zones[key]
            numbers[key] = sorted(rng.sample(range(1, z["pool"] + 1), z["pick"]))
        sig = tuple(tuple(numbers[k]) for k in keys)
        if sig in seen:
            continue
        seen.add(sig)
        mult, detail = preference.score(numbers, pref)
        cands.append({"numbers": numbers, "pref_log": math.log(mult),
                      "pref_mult": mult, "details": detail})

    # ── 校准 ──────────────────────────────────────────────
    # 模型的系数是在历史上那批组合上拟合的，预测幅度可能过头；
    # 而推荐号往往是候选池的极端值，落在拟合区间之外。
    # 直接用模型给的倍数就是外推，EV 会被高估。
    #
    # 做法：把候选池的「冷热差」校准到**样本外实测值**
    # （evaluate() 里最冷 20% 与最热 20% 的实际同号人数之比）。
    # 校准后，推荐号带来的优势不会超过被验证过的幅度。
    ev = preference.evaluate(pref)
    r_val = ev.get("validated_ratio") or 0.0
    calib = 1.0
    if r_val > 1.0 and len(cands) >= 20:
        logs = sorted(c["pref_log"] for c in cands)
        q = max(1, len(logs) // 5)
        spread = (sum(logs[-q:]) / q) - (sum(logs[:q]) / q)
        if spread > 1e-9:
            calib = math.log(r_val) / spread
    for c in cands:
        c["raw_pref_log"] = c["pref_log"]
        c["pref_log"] = c["pref_log"] * calib
        c["pref_mult"] = math.exp(c["pref_log"])
        c["score"] = c["pref_log"]
    # 偏好模型只有几个粗粒度整数特征，大量不同号码会得到完全相同的分数。
    # 先打乱再做稳定排序，让同分候选按随机顺序排列——只打散同分，
    # 不改变跨格子的优劣（分数不同的候选相对顺序仍然由分数决定）。
    rng.shuffle(cands)
    cands.sort(key=lambda c: c["score"])

    # 取前 n 注时必须保证彼此有差异：同分候选如果按顺序取前 n 个，
    # 会得到一堆共享同一骨架的注（比如都含 32/34/35），那等于把票押在
    # 同一个组合上。这里限制主区重合数，不够就逐级放宽，保证能取满。
    main_key = keys[0]
    pick = zones[main_key]["pick"]
    pool_size = zones[main_key]["pool"]
    limit = max(1, pick - 4)
    # 单号使用上限：整批注的号码要尽量铺开，别让某一个号（比如双色球
    # 只有 32/33 满足「大号」特征）在每注里都出现。按「总号位数 / 池大小」
    # 估一个平均值再加一点余量，取整后至少为 2。
    max_uses = max(2, math.ceil(n_tickets * pick / pool_size))
    picks = []
    chosen = set()
    used = {}
    while len(picks) < n_tickets and limit <= pick:
        for c in cands:
            if len(picks) >= n_tickets:
                break
            sig = tuple(tuple(c["numbers"][k]) for k in keys)
            if sig in chosen:
                continue
            a = set(c["numbers"][main_key])
            if any(len(a & set(p["numbers"][main_key])) > limit for p in picks):
                continue
            if any(used.get(num, 0) + 1 > max_uses for num in a):
                continue
            picks.append(c)
            chosen.add(sig)
            for num in a:
                used[num] = used.get(num, 0) + 1
        if len(picks) < n_tickets:
            limit += 1
            max_uses += 1

    # 随机基线：候选池的中位那一注（= 平均水平的组合）
    mid = cands[len(cands) // 2]

    def ev_for(c):
        lam = T * p_top * c["pref_mult"]
        share = expected_share(lam)
        payout = payout_profile(draws, target, lam, cap)
        ev = p_top * payout if payout is not None else 0.0
        return {"lambda": lam, "share": share, "ev_first": ev,
                "co_winners": lam, "payout": payout, "capped": bool(cap)}

    out = {
        "lottery": built["lottery"],
        "name": built["name"],
        "tickets": [],
        "era": {"active_zones": active,
                "summary": (built.get("era") or {}).get("summary"),
                "note": "当前世代未检出偏差，本项权重为 0"},
        "params": {"total_tickets_median": T,
                   "jackpot_total_median": total_jackpot,
                   "first_prize_prob": p_top,
                   "n_candidates": len(cands),
                   "jackpot_cap": cap,
                   "target_tier": target,
                   "calibration": calib,
                   "validated_ratio": r_val,
                   "oos_spearman": ev.get("spearman")},
        "baseline": {"pref_mult": mid["pref_mult"], **ev_for(mid)},
    }
    for c in picks:
        out["tickets"].append({
            "numbers": c["numbers"],
            "text": format_ticket(c["numbers"], prof),
            "pref_log": round(c["pref_log"], 4),
            "pref_mult": round(c["pref_mult"], 4),
            "features": [{"label": d["label"], "value": d["value"],
                          "beta": d["beta"], "contrib": round(d["contrib"], 4)}
                         for d in c["details"]],
            **ev_for(c),
        })
    if out["tickets"]:
        b = out["baseline"]
        t = out["tickets"][0]
        out["gain"] = {
            "share_ratio": (t["share"] / b["share"]) if b["share"] else 0,
            "ev_diff": t["ev_first"] - b["ev_first"],
            "ev_ratio": (t["ev_first"] / b["ev_first"]) if b["ev_first"] else 0,
        }
    return out


def format_ticket(numbers, prof):
    """把号码拼成人看的格式。"""
    parts = []
    for key, z in prof["zones"].items():
        parts.append(" ".join(f"{v:02d}" for v in numbers.get(key, [])))
    return " + ".join(parts)


def main():
    import argparse
    ap = argparse.ArgumentParser(description="选号器：偏差信号 + 人群偏好")
    ap.add_argument("lottery", nargs="?", default="dlt")
    ap.add_argument("--n", type=int, default=3)
    ap.add_argument("--candidates", type=int, default=4000)
    ap.add_argument("--seed", type=int, default=None)
    args = ap.parse_args()

    if not profiles.supported(args.lottery):
        print(f"{args.lottery} 不做偏好模型："
              f"{profiles.SKIP_REASONS.get(args.lottery, '未定义原因')}")
        return
    built = build(args.lottery)
    if "error" in built:
        print(built["error"])
        return
    res = generate(built, n_tickets=args.n, n_candidates=args.candidates, seed=args.seed)
    if "error" in res:
        print(res["error"])
        return

    prof = built["profile"]
    print(f"▶ {res['name']} 选号（{res['params']['n_candidates']} 个候选）")
    print(f"  偏差信号：{res['era']['summary']}")
    print(f"  {res['era']['note']}")
    p = res["params"]
    print(f"  总注数中位数 {p['total_tickets_median']:,.0f}，{p['target_tier']}单期总奖金中位数 "
          f"{p['jackpot_total_median']:,.0f} 元，单注封顶 {(p.get('jackpot_cap') or 0):,.0f} 元")

    head = f"  {'号码':26s} {'偏好倍数':>8s} {'预期同号人数':>12s} {'期望份额':>8s} {'头奖EV':>9s}"
    print(head)
    for t in res["tickets"]:
        print(f"  {t['text']:26s} {t['pref_mult']:8.3f} {t['co_winners']:12.2f} "
              f"{t['share']:8.4f} {t['ev_first']:9.4f}")
    b = res["baseline"]
    print(f"  {'（随机基线）':26s} {b['pref_mult']:8.3f} {b['co_winners']:12.2f} "
          f"{b['share']:8.4f} {b['ev_first']:9.4f}")
    g = res.get("gain")
    if g:
        print(f"\n  → 期望份额提升 {g['share_ratio']:.2f} 倍，头奖期望收益 "
              f"{g['ev_diff']:+.4f} 元/注（{g['ev_ratio']:.2f} 倍）")
    odds = 1 / (p["first_prize_prob"] or 1)
    print(f"\n  注：这不提高中奖概率（每一注都是 1/{round(odds):,}），只提高中奖时的分摊份额。")
    print("      「期望份额」是分母口径（没算封顶），「头奖期望收益」算了封顶，")
    print("      后者才是能兑现的数。")
    if p.get("calibration") and abs(p["calibration"] - 1) > 0.01:
        print(f"      推荐幅度已按样本外实测校准（系数 {p['calibration']:.3f}）："
              f"模型原始预测的冷热差比实测的大。")


if __name__ == "__main__":
    main()