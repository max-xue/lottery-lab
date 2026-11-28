#!/usr/bin/env python3
"""人群选号偏好 —— 从「头奖注数」反解出别人爱怎么选号。

这是整个彩票台里**唯一被数据验证过的正期望杠杆**。

## 为什么是它

开奖号本身不可预测（见 era.py：当前所有彩种都查不出偏差）。
但另一件事是可预测的：**有多少人和你选了同一组号**。
它决定你中了一等奖能分到多少——同样 2 块钱、同样 1/2143 万的中奖概率，
分到 1000 万和分到 300 万是两回事。

前提是**头奖要求精确匹配**（双色球 6+1、大乐透 5+2）。
如果奖金取决于「10 个号里中几个」（快乐8），分摊人数就由开奖决定、
跟你的选择无关，没有杠杆可占。见 profiles.py 的 SKIP_REASONS。

## 模型

    y_i   响应奖级的注数
    T_i   本期总注数（由「宽条件奖级」反推，见下）
    x_i   中奖组合的结构特征
    y_i ~ Poisson(T_i × p_响应 × exp(θ·x_i))

θ 就是「这组号有多招人喜欢」。exp(θ) 是相对被选倍数。

**响应奖级和决策奖级可以不是同一个**：
拟合用注数多、噪声小的奖级（三等奖，上千注），系数估得准；
做决策时看头奖注数（一等奖，精确匹配）。系数在两者之间可迁移，
因为头奖注数 ∝ exp(该组合的偏好分)，两者只差一个常数。

## 曝光量怎么还原

各奖级的匹配条件在十几年里改过好几次（三等奖的条件就变过），
拿改过规则的奖级当响应会把规则变更误读成信号。
所以用**最宽的那个固定奖级**反推总注数 T——它对规则变更最不敏感。

实测（隐含 T 与销售额/2 的比值，各时代）：

    大乐透 5 元奖  0.83–0.98
    双色球 六等奖  0.91–0.95

## 结论（实测）

  双色球：含 >31 的号每多一个，同号人数少约 17%；和值越高人越少；
          偶数蓝球反而更招人喜欢
  大乐透：含 >32 的号每多一个，同号人数少约 7.5%；三连号多 22.8%

样本外（严格滚动）：避开热门组合，同号人数少 9%–14%。

## 用法

    python3 tools/preference.py dlt --cv
    python3 tools/preference.py ssq --cv
"""
import json
import math
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DATA = ROOT / "data" / "draws"

sys.path.insert(0, str(Path(__file__).resolve().parent))
import profiles  # noqa: E402
import registry  # noqa: E402


# ── Poisson 回归（IRLS + 岭惩罚，纯标准库）────────────────────────
def poisson_fit(X, y, offset, ridge=1e-4, iters=200):
    """带 offset 的 Poisson GLM。返回 beta。

    offset 是 log(μ) 的已知部分（曝光量 × 基础概率）。
    岭惩罚只作用在非截距列上，用来稳住稀有事件的系数。
    """
    p = len(X[0])
    beta = [0.0] * p
    pen = [0.0] + [ridge] * (p - 1)
    for _ in range(iters):
        A = [[0.0] * p for _ in range(p)]
        rhs = [0.0] * p
        for i in range(len(X)):
            eta = offset[i]
            for j in range(p):
                eta += X[i][j] * beta[j]
            eta = min(max(eta, -30.0), 30.0)
            mu = math.exp(eta)
            z = eta - offset[i] + (y[i] - mu) / mu if mu > 1e-12 else eta - offset[i]
            xi = X[i]
            for j in range(p):
                wj = mu * xi[j]
                row = A[j]
                for k in range(j, p):
                    row[k] += wj * xi[k]
                rhs[j] += wj * z
        for j in range(p):
            for k in range(j):
                A[j][k] = A[k][j]
            A[j][j] += pen[j]
        new = _solve(A, rhs)
        if new is None:
            break
        delta = max(abs(new[j] - beta[j]) for j in range(p))
        beta = new
        if delta < 1e-11:
            break
    return beta


def _solve(A, b):
    """高斯消元解线性方程组。奇异返回 None。"""
    n = len(b)
    M = [row[:] + [b[i]] for i, row in enumerate(A)]
    for col in range(n):
        piv = max(range(col, n), key=lambda r: abs(M[r][col]))
        if abs(M[piv][col]) < 1e-14:
            return None
        M[col], M[piv] = M[piv], M[col]
        pv = M[col][col]
        for r in range(n):
            if r == col:
                continue
            fac = M[r][col] / pv
            if fac == 0.0:
                continue
            for c in range(col, n + 1):
                M[r][c] -= fac * M[col][c]
    return [M[i][n] / M[i][i] for i in range(n)]


def _inv_t(A):
    """对称正定矩阵求逆（用于协方差与 Wald z）。"""
    n = len(A)
    M = [A[i][:] + [1.0 if i == j else 0.0 for j in range(n)] for i in range(n)]
    for col in range(n):
        piv = max(range(col, n), key=lambda r: abs(M[r][col]))
        if abs(M[piv][col]) < 1e-14:
            return None
        M[col], M[piv] = M[piv], M[col]
        pv = M[col][col]
        for r in range(n):
            if r == col:
                continue
            fac = M[r][col] / pv
            if fac == 0.0:
                continue
            for c in range(2 * n):
                M[r][c] -= fac * M[col][c]
    out = []
    for i in range(n):
        row = []
        for j in range(n):
            row.append(M[j][n + i] / M[j][j])
        out.append(row)
    return out


def poisson_deviance(y, mu):
    """Poisson 偏差。"""
    s = 0.0
    for yi, mi in zip(y, mu):
        mi = max(mi, 1e-12)
        if yi > 0:
            s += yi * math.log(max(yi, 1e-12) / mi) - (yi - mi)
        else:
            s += mi
    return 2 * s


# ── 取奖级注数 ────────────────────────────────────────────────────
def tier_count(draw, tier):
    """某奖级的注数。"""
    v = (draw.get("prize") or {}).get(tier)
    if not v:
        return None
    return v.get("count")


def tier_by_amount(draw, amount):
    """按**单注奖金金额**找奖级，返回注数。

    为什么不用奖级名：大乐透最底层那个固定奖（单注 5 元）的名字
    随规则变过——六等奖 → 九等奖 → 七等奖，跨越十几年。
    但「单注 5 元」这件事本身从没变。按金额认最稳。
    """
    for name, v in (draw.get("prize") or {}).items():
        if "追加" in name:
            continue
        if v.get("amount") == amount and v.get("count"):
            return v["count"]
    return None


def _numbers(draw):
    """把一期开奖号按画像的区名整理成 dict。"""
    lot_zones = draw["numbers"]
    return lot_zones


# ── 拟合 ──────────────────────────────────────────────────────────
def fit(draws, lottery_id, ridge=1e-4):
    """拟合偏好模型。返回参数字典。"""
    prof = profiles.profile(lottery_id)
    if not prof:
        return {"error": f"{lottery_id} 没有偏好模型画像"}
    zones = prof["zones"]
    p_exp = profiles.conds_prob(prof["exposure_conds"], zones)
    p_resp = profiles.conds_prob(prof["response_conds"], zones)
    p_tgt = profiles.conds_prob(prof["target_conds"], zones) \
        if prof.get("target_conds") else p_resp

    exp_amt = prof["exposure_amount"]
    usable = [d for d in draws
              if tier_by_amount(d, exp_amt) is not None
              and tier_count(d, prof["response_tier"]) is not None]
    if len(usable) < 30:
        return {"error": f"可用期数太少（{len(usable)}）：需要同时含"
                         f"单注 {exp_amt} 元奖级和{prof['response_tier']}的注数",
                "n": len(usable)}

    # 特征只算一次（按年均值去中心化要用到同年其它期的特征）
    feats_all = {}
    for d in usable:
        feats_all[id(d)] = profiles.feature_row(prof, d["numbers"])
    nf = len(feats_all[id(usable[0])])
    by_year = {}
    for d in usable:
        by_year.setdefault(d["date"][:4], []).append(d)
    year_means = {}
    for yr, grp in by_year.items():
        year_means[yr] = [sum(feats_all[id(g)][j] for g in grp) / len(grp)
                           for j in range(nf)]

    X, y, off, years, tgt = [], [], [], [], []
    for d in usable:
        T = tier_by_amount(d, exp_amt) / p_exp
        f = feats_all[id(d)]
        mus = year_means[d["date"][:4]]
        # 按年去中心化：识别纯年内变化，剔除年际趋势与规则变更
        X.append([1.0] + [f[j] - mus[j] for j in range(nf)])
        y.append(tier_count(d, prof["response_tier"]))
        off.append(math.log(T * p_resp))
        years.append(d["date"][:4])
        tc = tier_count(d, prof["target_tier"])
        tgt.append(tc / (T * p_tgt) if tc is not None and T > 0 else None)

    beta = poisson_fit(X, y, off, ridge=ridge)
    mu = []
    for i in range(len(X)):
        eta = off[i]
        for j in range(len(beta)):
            eta += X[i][j] * beta[j]
        mu.append(math.exp(min(max(eta, -30), 30)))
    dev = poisson_deviance(y, mu)
    dof = max(1, len(y) - len(beta))
    disp = dev / dof          # 过离散因子：Poisson 标准误会低估它

    means = [sum(feats_all[id(d)][j] for d in usable) / len(usable) for j in range(nf)]

    return {
        "lottery": lottery_id,
        "profile": prof,
        "beta": beta,
        "deviance": dev,
        "features": [f.get("key", f["kind"]) + ":" + f["zone"] for f in prof["features"]],
        "labels": [f["label"] for f in prof["features"]],
        "means": means,
        "n": len(y),
        "years": years,
        "X": X, "y": y, "off": off, "target": tgt,
        "dispersion": disp,
        "p_resp": p_resp,
        "p_exp": p_exp,
        "usable": usable,
    }


def score(numbers, params):
    """一组号的「相对被选倍数」（群体偏好），以及各特征分解。

    倍数 = exp(β·(x - 均值))，即「比平均水平招人多/少多少倍」。
    """
    prof = params["profile"]
    feats = profiles.feature_row(prof, numbers)
    means = params.get("means") or [0.0] * len(feats)
    beta = params["beta"]
    detail = []
    total = 0.0
    for j, f in enumerate(prof["features"]):
        b = beta[j + 1]
        contrib = (feats[j] - means[j]) * b
        total += contrib
        detail.append({"feature": f.get("key", f["kind"]), "label": f["label"],
                       "value": feats[j], "mean": means[j], "beta": b,
                       "contrib": contrib})
    return math.exp(total), detail


# ── 评估 ──────────────────────────────────────────────────────────
def evaluate(params, folds=4):
    """样本外评估（**前向链式**，不是普通 K 折）。

    普通 K 折的训练集会包含测试段之后的数据。这里不能这么干：
    人群偏好本身会随时间漂移，用后面的数据去预测前面，等于偷看。
    所以每一折只用**它之前**的所有数据训练。

    对比对象是**决策奖级**的注数（一等奖 = 有多少人和你选了同一组号），
    不是响应奖级——响应奖级是拟合用的，决策才看头奖。
    """
    X, y, off, tgt = params["X"], params["y"], params["off"], params["target"]
    n = len(y)
    per = n // folds
    pred, actual = [], []
    for k in range(folds):
        tr_idx = list(range(0, k * per))
        te_idx = list(range(k * per, min((k + 1) * per, n)))
        if len(tr_idx) < 200 or not te_idx:
            continue
        beta = poisson_fit([X[i] for i in tr_idx], [y[i] for i in tr_idx],
                           [off[i] for i in tr_idx], ridge=1e-4)
        for i in te_idx:
            if tgt[i] is None:
                continue
            eta = off[i]
            for j in range(len(beta)):
                eta += X[i][j] * beta[j]
            # 只取**偏好分量**。曝光量项 off[i] 同时出现在预测和实际里，
            # 留着它等于拿曝光量预测曝光量，秩相关会凭空虚高。
            pred.append(eta - off[i])
            actual.append(math.log(max(tgt[i], 1e-6)))
    if len(pred) < 100:
        return {"error": "样本不足", "n": len(pred)}
    rho = _spearman(pred, actual)

    # 钱指标：按模型预测的「有多招人喜欢」排序，
    # 看最冷 20% 与最热 20% 的实际同号人数差多少倍。
    order = sorted(range(len(pred)), key=lambda i: pred[i])
    q = max(1, len(order) // 5)
    cold = [math.exp(actual[i]) for i in order[:q]]
    hot = [math.exp(actual[i]) for i in order[-q:]]
    cold_m = sum(cold) / len(cold)
    hot_m = sum(hot) / len(hot)

    # 校准斜率：模型预测的偏好幅度 vs 实际幅度。
    # 模型的系数是在**历史上那批组合**上拟合的，预测幅度可能过头。
    # 推荐号往往是候选池的极端值，落在拟合区间之外，直接用就是外推。
    # 用样本外「冷五分位 vs 热五分位」的实测幅度校准模型，
    # 让 EV 估计锚定在验证过的范围上，而不是外推。
    p_cold = sum(pred[i] for i in order[:q]) / q
    p_hot = sum(pred[i] for i in order[-q:]) / q
    a_cold = sum(math.log(v) for v in cold) / q
    a_hot = sum(math.log(v) for v in hot) / q
    calib = (a_hot - a_cold) / (p_hot - p_cold) if abs(p_hot - p_cold) > 1e-9 else 1.0

    return {"spearman": rho, "folds": folds, "n": len(pred),
            "cold_mean": cold_m, "hot_mean": hot_m,
            "split_ratio": hot_m / cold_m if cold_m > 0 else 0.0,
            "cold_frac": q / len(order),
            "cold_z": _two_sample_z(cold, hot),
            "pred_cold": p_cold, "pred_hot": p_hot,
            "act_cold": a_cold, "act_hot": a_hot,
            "model_spread": p_hot - p_cold,
            "validated_ratio": (hot_m / cold_m) if cold_m > 0 else 0.0,
            "scheme": "前向链式（每折只用它之前的数据）"}


def _two_sample_z(a, b):
    """两组均值的 z 检验（近似正态）。"""
    if len(a) < 5 or len(b) < 5:
        return 0.0
    ma, mb = sum(a) / len(a), sum(b) / len(b)
    va = sum((x - ma) ** 2 for x in a) / (len(a) - 1)
    vb = sum((x - mb) ** 2 for x in b) / (len(b) - 1)
    se = math.sqrt(va / len(a) + vb / len(b))
    return (mb - ma) / se if se > 0 else 0.0


def _rank(v):
    order = sorted(range(len(v)), key=lambda i: v[i])
    r = [0.0] * len(v)
    i = 0
    while i < len(order):
        j = i
        while j + 1 < len(order) and v[order[j + 1]] == v[order[i]]:
            j += 1
        avg = (i + j) / 2.0 + 1
        for t in range(i, j + 1):
            r[order[t]] = avg
        i = j + 1
    return r


def _spearman(a, b):
    ra, rb = _rank(a), _rank(b)
    n = len(a)
    ma, mb = sum(ra) / n, sum(rb) / n
    num = sum((ra[i] - ma) * (rb[i] - mb) for i in range(n))
    da = math.sqrt(sum((x - ma) ** 2 for x in ra))
    db = math.sqrt(sum((x - mb) ** 2 for x in rb))
    if da == 0 or db == 0:
        return 0.0
    return num / (da * db)


def significance(params):
    """各特征的 Wald z（用过离散因子修正标准误）。"""
    X, y, off = params["X"], params["y"], params["off"]
    beta = params["beta"]
    p = len(beta)
    mu = []
    for i in range(len(X)):
        eta = off[i]
        for j in range(p):
            eta += X[i][j] * beta[j]
        mu.append(math.exp(min(max(eta, -30), 30)))
    A = [[0.0] * p for _ in range(p)]
    for i in range(len(X)):
        xi = X[i]
        for j in range(p):
            wj = mu[i] * xi[j]
            for k in range(j, p):
                A[j][k] += wj * xi[k]
    for j in range(p):
        for k in range(j):
            A[j][k] = A[k][j]
    inv = _inv_t(A)
    if inv is None:
        return []
    out = []
    scale = math.sqrt(params["dispersion"])
    for j in range(p):
        se = math.sqrt(max(inv[j][j], 0.0)) * scale
        z = beta[j] / se if se > 0 else 0.0
        out.append({"feature": "截距" if j == 0 else params["features"][j - 1],
                    "label": "截距" if j == 0 else params["labels"][j - 1],
                    "beta": beta[j], "se": se, "z": z,
                    "mult": math.exp(beta[j])})
    return out


def main():
    import argparse
    ap = argparse.ArgumentParser(description="人群选号偏好模型")
    ap.add_argument("lottery", nargs="?", default="dlt")
    ap.add_argument("--cv", action="store_true", help="跑样本外验证")
    args = ap.parse_args()

    path = DATA / f"{args.lottery}.json"
    if not path.exists():
        print(f"还没有 {args.lottery} 的历史数据。")
        return
    if not profiles.supported(args.lottery):
        print(f"{args.lottery} 不做偏好模型：{profiles.SKIP_REASONS.get(args.lottery, '未定义原因')}")
        return
    draws = json.loads(path.read_text(encoding="utf-8"))
    params = fit(draws, args.lottery)
    if params.get("error"):
        print(params["error"])
        return
    prof = params["profile"]

    print(f"▶ 人群选号偏好模型（{prof['name']}）")
    print(f"  样本 {params['n']} 期，响应奖级「{prof['response_tier']}」，"
          f"决策奖级「{prof['target_tier']}」，过离散因子 {params['dispersion']:.2f}")
    print("\n  各特征对「有多少人和你选同一组号」的影响：")
    for row in significance(params):
        if row["feature"] == "截距":
            continue
        star = "★" if abs(row["z"]) > 2 else " "
        print(f"    {row['label']:22s} 系数={row['beta']:+.4f}  z={row['z']:+6.2f}  "
              f"相对被选倍数={row['mult']:.3f} {star}")

    if args.cv:
        ev = evaluate(params)
        print(f"\n  样本外（{ev.get('scheme')}）：")
        print(f"    预测流行度 vs 实际同号人数 秩相关 = {ev['spearman']:+.4f}")
        print(f"    最不热 20% 组合：实际同号人数均值 {ev['cold_mean']:.3f}")
        print(f"    最热   20% 组合：实际同号人数均值 {ev['hot_mean']:.3f}")
        print(f"    → 避开热门组合，同号人数少到 "
              f"{ev['cold_mean'] / ev['hot_mean'] * 100:.0f}%（差 {ev['split_ratio']:.2f} 倍）")

        y, off = params["y"], params["off"]
        mu_null = [math.exp(off[i]) for i in range(len(y))]
        b0 = math.log(sum(y) / sum(mu_null))
        mu0 = [m * math.exp(b0) for m in mu_null]
        d_null = poisson_deviance(y, mu0)
        lrt = max(d_null - params["deviance"], 0.0) / params["dispersion"]
        dof = len(params["beta"]) - 1
        print(f"\n    整体似然比检验（过离散修正后）：χ²={lrt:.1f}  dof={dof}  "
              f"p≈{_chi2_sf(lrt, dof):.4f}")


def _chi2_sf(x, df):
    """卡方分布上尾概率（复用 probe.py 的实现口径）。"""
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    try:
        import probe
        return probe.chi2_sf(x, df)
    except Exception:
        if x <= 0:
            return 1.0
        z = ((x / df) ** (1 / 3) - (1 - 2 / (9 * df))) / math.sqrt(2 / (9 * df))
        return 0.5 * math.erfc(z / math.sqrt(2))


if __name__ == "__main__":
    main()
