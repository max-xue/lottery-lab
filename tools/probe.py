#!/usr/bin/env python3
"""信号探针 —— 在单一彩种上做严格统计检验。

目的不是找「必中公式」，而是先回答一个更基础的问题：
**这个彩种的历史里，到底有没有超出随机波动的结构？**

和 backtest.py 的分工：
  probe.py   查「数据里有没有信号」——卡方、转移矩阵、自相关、和值分布
  backtest.py 查「策略能不能把信号换成命中」——滚动回测 + 随机基线

先 probe 后 backtest。probe 都没查出信号，就别急着调策略，
否则调出来的「优势」只是过拟合噪声。

检验清单（以数字型 p3 为例）：
  uniform     单位置数字分布是否均匀（卡方 df=9）
  transition  当前位是否受上期同位置影响（10x10 转移矩阵，df=81）
  pair        同期内两位是否相关（df=81）
  repeat      相邻两期同位置重复率是否偏离 1/10
  digit_sum   和值分布是否偏离理论分布
  autocorr    数字序列的一阶/高阶自相关
  whole       整注（三位拼成 000-999）的分布（df=999，仅探索性）

多重比较一律用 Bonferroni 校正：把单次检验的 alpha 除以检验次数。
「我测了 30 个假设，有 2 个 p<0.05」——这在纯随机数据里也会发生，
不校正就会把噪声当成发现。

用法：
  python3 tools/probe.py p3
  python3 tools/probe.py fc3d
"""
import json
import math
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import registry  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
DATA = ROOT / "data" / "draws"

_EPS = 1e-14
_ITMAX = 500


# ── 卡方分布（纯 stdlib，不依赖 scipy）────────────────────────────
def _gser(a, x):
    """下不完全伽马 P(a,x) 的级数展开。"""
    ap = a
    total = 1.0 / a
    delta = total
    for _ in range(_ITMAX):
        ap += 1.0
        delta *= x / ap
        total += delta
        if abs(delta) < abs(total) * _EPS:
            break
    return total * math.exp(-x + a * math.log(x) - math.lgamma(a))


def _gcf(a, x):
    """上不完全伽马 Q(a,x) 的连分式展开。"""
    tiny = 1e-300
    b = x + 1.0 - a
    c = 1.0 / tiny
    d = 1.0 / b
    h = d
    for i in range(1, _ITMAX):
        an = -i * (i - a)
        b += 2.0
        d = an * d + b
        if abs(d) < tiny:
            d = tiny
        c = b + an / c
        if abs(c) < tiny:
            c = tiny
        d = 1.0 / d
        delta = d * c
        h *= delta
        if abs(delta - 1.0) < _EPS:
            break
    return math.exp(-x + a * math.log(x) - math.lgamma(a)) * h


def gammaincc(a, x):
    """上不完全伽马函数 Q(a,x)。"""
    if x <= 0:
        return 1.0
    if x < a + 1.0:
        return 1.0 - _gser(a, x)
    return _gcf(a, x)


def chi2_sf(x, df):
    """卡方分布上尾概率 P(X > x)，df 为自由度。"""
    if x <= 0:
        return 1.0
    return gammaincc(df / 2.0, x / 2.0)


def chi2_crit(df, alpha=0.05):
    """卡方临界值：P(X > c) = alpha。二分求解。"""
    lo, hi = 0.0, df * 10.0 + 200.0
    for _ in range(200):
        mid = (lo + hi) / 2.0
        if chi2_sf(mid, df) > alpha:
            lo = mid
        else:
            hi = mid
    return (lo + hi) / 2.0


def min_detectable_bias(df, expected_per_cell, power=0.8, alpha=0.05):
    """在给定自由度/期望计数下，80% 功效能检出的最小相对偏差。

    非中心卡方近似：均值 df+λ，方差 2(df+2λ)。
    要求 P(X > 临界值) = power → df+λ − z_power·sqrt(2(df+2λ)) = crit。
    解出 λ 后，相对偏差 r ≈ sqrt(λ / 期望计数)。
    """
    crit = chi2_crit(df, alpha)
    z = 0.8416  # 80% 功效对应的标准正态分位
    lo, hi = 0.0, df * 5.0 + 300.0
    for _ in range(200):
        mid = (lo + hi) / 2.0
        f = df + mid - z * math.sqrt(2.0 * (df + 2.0 * mid)) - crit
        if f < 0:
            lo = mid
        else:
            hi = mid
    lam = (lo + hi) / 2.0
    return math.sqrt(lam / expected_per_cell) if expected_per_cell > 0 else float("inf")


# ── 数据 ──────────────────────────────────────────────────────────
def load_draws(lottery_id):
    path = DATA / f"{lottery_id}.json"
    if not path.exists():
        return None
    return json.loads(path.read_text(encoding="utf-8"))


def zone_series(draws, zone_key):
    """把某区的开奖号摊平成「每期一个整数」的序列（数字型专用）。"""
    out = []
    for d in draws:
        v = d["numbers"].get(zone_key, [])
        out.append(v[0] if len(v) == 1 else None)
    return out


# ── 检验 ──────────────────────────────────────────────────────────
def test_uniform(series, lo, hi):
    pool = hi - lo + 1
    counts = {v: 0 for v in range(lo, hi + 1)}
    n = 0
    for v in series:
        if v is None:
            continue
        counts[v] += 1
        n += 1
    e = n / pool
    chi2 = sum((c - e) ** 2 / e for c in counts.values())
    df = pool - 1
    sd = math.sqrt(e * (1 - 1.0 / pool))
    z = {v: (counts[v] - e) / sd for v in counts}
    worst = max(z, key=lambda k: abs(z[k]))
    return {
        "test": "uniform",
        "n": n,
        "df": df,
        "chi2": chi2,
        "p": chi2_sf(chi2, df),
        "worst": worst,
        "z": z[worst],
        "counts": counts,
        "expected": e,
    }


def test_transition(series, lo, hi):
    """转移独立性检验：给定上期同位置的数字，本期分布是否与边缘分布无关。

    期望用行边缘 × 列边缘 / 总数，不是 n/pool²。
    这一点很关键：如果某个数字本身出现得偏多（边缘不均），
    用均匀期望会把「边缘不均」误报成「转移依赖」，得出假信号。
    我们要问的是「上期数字提供了关于下期的额外信息吗」，
    这只能是独立性检验，不是均匀性检验。
    """
    pool = hi - lo + 1
    mat = [[0] * pool for _ in range(pool)]
    n = 0
    for a, b in zip(series, series[1:]):
        if a is None or b is None:
            continue
        mat[a - lo][b - lo] += 1
        n += 1
    rows = [sum(r) for r in mat]
    cols = [sum(mat[i][j] for i in range(pool)) for j in range(pool)]
    chi2 = 0.0
    cells = 0
    for i in range(pool):
        if rows[i] == 0:
            continue
        for j in range(pool):
            e = rows[i] * cols[j] / n
            if e <= 0:
                continue
            chi2 += (mat[i][j] - e) ** 2 / e
            cells += 1
    df = (pool - 1) ** 2
    return {
        "test": "transition",
        "n": n,
        "df": df,
        "chi2": chi2,
        "p": chi2_sf(chi2, df),
        "mat": mat,
    }


def test_homogeneity(mat1, mat2):
    """两段同质性：前半段和后半段的条件分布是否一致。

    H0：两段来自同一个条件分布。
    期望 = n_t × 池化单元格概率，即 e_t = n_t × (O1 + O2) / (n1 + n2)。

    这里有个容易写错的坑：不能拿「池化行列独立期望 R_i·C_j/N」当期望。
    那个值约等于半段期望的 2 倍，每个格子都会系统性偏小，
    chi2 会被放大到几十倍，把「无差异」误判成「强差异」。
    同理 df = rc − 1，不是 (r−1)(c−1)。
    """
    r = len(mat1)
    c = len(mat1[0])
    n1 = sum(sum(row) for row in mat1)
    n2 = sum(sum(row) for row in mat2)
    n = n1 + n2
    if n == 0:
        return {"test": "homogeneity", "n": 0, "chi2": 0.0, "p": 1.0, "df": 0}

    chi2 = 0.0
    nonempty = 0
    for i in range(r):
        for j in range(c):
            o1 = mat1[i][j]
            o2 = mat2[i][j]
            pooled = (o1 + o2) / n
            if pooled <= 0:
                continue
            nonempty += 1
            e1 = n1 * pooled
            e2 = n2 * pooled
            if e1 > 0:
                chi2 += (o1 - e1) ** 2 / e1
            if e2 > 0:
                chi2 += (o2 - e2) ** 2 / e2
    df = max(nonempty - 1, 1)
    return {"test": "homogeneity", "n": n, "df": df, "chi2": chi2, "p": chi2_sf(chi2, df)}


def oos_predict(s_train, s_test, lo, hi):
    """样本外预测：用前半段估计转移矩阵，对后半段做 argmax 预测。

    对每个前驱数字 a，取 P(b|a) 最大的 b 作为预测值。
    后半段统计命中率，跟随机基线 1/pool 比。
    这是唯一能证明「转移依赖可兑现」的检验——
    若前半段的依赖在后半段兑现不了，那它就不是信号。
    """
    pool = hi - lo + 1
    mat = [[0] * pool for _ in range(pool)]
    for a, b in zip(s_train, s_train[1:]):
        if a is None or b is None:
            continue
        mat[a - lo][b - lo] += 1
    pred = {}
    for i in range(pool):
        row = mat[i]
        if sum(row) == 0:
            continue
        pred[i + lo] = lo + max(range(pool), key=lambda j: row[j])

    n = 0
    hit = 0
    for a, b in zip(s_test, s_test[1:]):
        if a is None or b is None or a not in pred:
            continue
        n += 1
        if pred[a] == b:
            hit += 1
    base = 1.0 / pool
    p = hit / n if n else 0
    se = math.sqrt(base * (1 - base) / n) if n else 0
    z = (p - base) / se if se else 0
    return {
        "test": "oos_predict",
        "n": n,
        "hit_rate": p,
        "baseline": base,
        "z": z,
        "pred": pred,
    }


def test_pair(s1, s2, lo, hi):
    pool = hi - lo + 1
    mat = [[0] * pool for _ in range(pool)]
    n = 0
    for a, b in zip(s1, s2):
        if a is None or b is None:
            continue
        mat[a - lo][b - lo] += 1
        n += 1
    e = n / (pool * pool)
    chi2 = sum((mat[i][j] - e) ** 2 / e for i in range(pool) for j in range(pool))
    df = (pool - 1) ** 2
    return {
        "test": "pair",
        "n": n,
        "df": df,
        "chi2": chi2,
        "p": chi2_sf(chi2, df),
    }


def test_repeat(series, lo, hi):
    pool = hi - lo + 1
    n = 0
    same = 0
    for a, b in zip(series, series[1:]):
        if a is None or b is None:
            continue
        n += 1
        if a == b:
            same += 1
    p = same / n if n else 0
    p0 = 1.0 / pool
    se = math.sqrt(p0 * (1 - p0) / n) if n else 0
    z = (p - p0) / se if se else 0
    return {"test": "repeat", "n": n, "observed": p, "expected": p0, "z": z}


def digit_sum_dist(pool, k):
    dist = {0: 1.0}
    for _ in range(k):
        nd = {}
        for s, pr in dist.items():
            for v in range(pool):
                nd[s + v] = nd.get(s + v, 0.0) + pr / pool
        dist = nd
    return dist


def test_digit_sum(series_list, pool):
    k = len(series_list)
    n = 0
    obs = {}
    for t in range(min(len(s) for s in series_list)):
        vals = [s[t] for s in series_list]
        if any(v is None for v in vals):
            continue
        total = sum(vals)
        obs[total] = obs.get(total, 0) + 1
        n += 1
    theo = digit_sum_dist(pool, k)
    e = {s: n * pr for s, pr in theo.items()}
    chi2 = 0.0
    for s in theo:
        o = obs.get(s, 0)
        chi2 += (o - e[s]) ** 2 / e[s]
    df = len(theo) - 1
    return {"test": "digit_sum", "n": n, "df": df, "chi2": chi2, "p": chi2_sf(chi2, df)}


def autocorr(series, lag):
    xs = [v for v in series if v is not None]
    n = len(xs)
    if n <= lag + 2:
        return 0.0, n
    m = sum(xs) / n
    var = sum((x - m) ** 2 for x in xs)
    if var == 0:
        return 0.0, n
    cov = sum((xs[t] - m) * (xs[t + lag] - m) for t in range(n - lag))
    r = cov / var
    return r, n - lag


def test_whole(draws, zone_keys, lo, hi):
    """整注（三位拼成 000-999）的分布。df=999，期望计数可能 <5，仅探索。"""
    pool = hi - lo + 1
    base = 1
    for _ in zone_keys:
        base *= pool
    counts = {}
    n = 0
    for d in draws:
        vals = []
        ok = True
        for k in zone_keys:
            v = d["numbers"].get(k, [])
            if len(v) != 1:
                ok = False
                break
            vals.append(v[0])
        if not ok:
            continue
        code = 0
        for v in vals:
            code = code * pool + (v - lo)
        counts[code] = counts.get(code, 0) + 1
        n += 1
    e = n / base
    chi2 = 0.0
    for c in range(base):
        o = counts.get(c, 0)
        chi2 += (o - e) ** 2 / e
    df = base - 1
    return {
        "test": "whole",
        "n": n,
        "df": df,
        "chi2": chi2,
        "p": chi2_sf(chi2, df),
        "expected_per_cell": e,
        "zero_cells": base - len(counts),
    }


# ── 选型对比 ──────────────────────────────────────────────────────
def power_table():
    """各彩种主区「能检测多小的偏差」，用来选重点分析对象。"""
    rows = []
    for lid, lot in registry.LOTTERIES.items():
        n_draws = None
        path = DATA / f"{lid}.json"
        if path.exists():
            n_draws = len(json.loads(path.read_text(encoding="utf-8")))
        for z in lot["zones"]:
            pool = z["max"] - z["min"] + 1
            if n_draws is None:
                continue
            if z["unique"]:
                e = n_draws * z["pick"] / pool
                df = pool - 1
            else:
                e = n_draws / pool
                df = pool - 1
            r = min_detectable_bias(df, e)
            rows.append({
                "lottery": lid,
                "name": lot["name"],
                "zone": z["label"],
                "n": n_draws,
                "pool": pool,
                "df": df,
                "expected": e,
                "min_bias": r,
            })
    rows.sort(key=lambda r: r["min_bias"])
    return rows


# ── 主流程 ────────────────────────────────────────────────────────
def run(lottery_id):
    lot = registry.lottery_by_id(lottery_id)
    if not lot:
        print(f"未知彩种：{lottery_id}")
        return
    draws = load_draws(lottery_id)
    if not draws:
        print(f"还没有 {lottery_id} 的历史数据，先跑 fetch.py")
        return

    zones = lot["zones"]
    print(f"▶ {lot['name']}（{lottery_id}）  样本 {len(draws)} 期")
    print(f"  首期 {draws[0].get('issue')} / {draws[0].get('date')}   "
          f"末期 {draws[-1].get('issue')} / {draws[-1].get('date')}")

    # 数字型：每个位置一个 0-9（或 0-14）序列
    if not all(not z["unique"] for z in zones):
        print("  ⚠ 探针当前只针对数字型彩种（每位独立、可重复）。")
        return

    series = {z["key"]: zone_series(draws, z["key"]) for z in zones}
    keys = [z["key"] for z in zones]
    n_pairs = len(keys) * (len(keys) - 1) // 2
    n_tests = count_tests(len(zones), n_pairs)
    alpha = 0.05
    alpha_bonf = alpha / n_tests
    print(f"  检验数 {n_tests}，Bonferroni 阈值 alpha = {alpha_bonf:.5f}\n")

    header = f"  {'检验':<11}{'位置':<8}{'n':>6}{'df':>5}{'chi2':>10}{'p值':>9}  结论"
    print(header)
    print("  " + "-" * (len(header) - 2))

    findings = []
    for z in zones:
        s = series[z["key"]]
        lo, hi = z["min"], z["max"]
        u = test_uniform(s, lo, hi)
        flag = "★" if u["p"] < alpha_bonf else ""
        print(f"  {'uniform':<11}{z['label']:<8}{u['n']:>6}{u['df']:>5}"
              f"{u['chi2']:>10.2f}{u['p']:>9.4f}  {flag}"
              f"最偏号 {u['worst']} z={u['z']:+.2f}")
        if flag:
            findings.append((z["label"], "uniform", u["p"], f"号{u['worst']} z={u['z']:+.2f}"))

        t = test_transition(s, lo, hi)
        flag = "★" if t["p"] < alpha_bonf else ""
        print(f"  {'transition':<11}{z['label']:<8}{t['n']:>6}{t['df']:>5}"
              f"{t['chi2']:>10.2f}{t['p']:>9.4f}  {flag}")
        if flag:
            findings.append((z["label"], "transition", t["p"], ""))

        r = test_repeat(s, lo, hi)
        zr = r["z"]
        flag = "★" if abs(zr) > 3.3 else ""
        print(f"  {'repeat':<11}{z['label']:<8}{r['n']:>6}{'-':>5}{'-':>10}"
              f"{'-':>9}  {flag}观测 {r['observed']:.3f} 期望 {r['expected']:.3f} z={zr:+.2f}")
        if flag:
            findings.append((z["label"], "repeat", None, f"z={zr:+.2f}"))

        for lag in (1, 2, 3):
            rho, m = autocorr(s, lag)
            zr = rho * math.sqrt(m)
            flag = "★" if abs(zr) > 3.3 else ""
            print(f"  {'autocorr':<11}{z['label']:<8}{m:>6}{'-':>5}{'-':>10}"
                  f"{'-':>9}  {flag}lag={lag} r={rho:+.4f} z={zr:+.2f}")
            if flag:
                findings.append((z["label"], f"autocorr{lag}", None, f"z={zr:+.2f}"))

    # 同期内两位是否相关
    for i in range(len(keys)):
        for j in range(i + 1, len(keys)):
            p = test_pair(series[keys[i]], series[keys[j]], zones[i]["min"], zones[i]["max"])
            flag = "★" if p["p"] < alpha_bonf else ""
            print(f"  {'pair':<11}{zones[i]['label'] + zones[j]['label']:<8}"
                  f"{p['n']:>6}{p['df']:>5}{p['chi2']:>10.2f}{p['p']:>9.4f}  {flag}")
            if flag:
                findings.append((zones[i]["label"] + zones[j]["label"], "pair", p["p"], ""))

    # 和值分布
    ds = test_digit_sum([series[k] for k in keys], zones[0]["max"] - zones[0]["min"] + 1)
    flag = "★" if ds["p"] < alpha_bonf else ""
    print(f"  {'digit_sum':<11}{'全部':<8}{ds['n']:>6}{ds['df']:>5}"
          f"{ds['chi2']:>10.2f}{ds['p']:>9.4f}  {flag}")
    if flag:
        findings.append(("和值", "digit_sum", ds["p"], ""))

    # 整注分布（探索性）
    w = test_whole(draws, keys, zones[0]["min"], zones[0]["max"])
    print(f"  {'whole':<11}{'整注':<8}{w['n']:>6}{w['df']:>5}"
          f"{w['chi2']:>10.2f}{w['p']:>9.4f}  （探索性，每格期望 {w['expected_per_cell']:.2f}）")

    # ── 交叉验证：分段同质性 + 样本外预测 ──────────────────────
    print()
    print("  ── 交叉验证（区分「真结构」与「时段性巧合」）──")
    print(f"  {'检验':<13}{'位置':<8}{'n':>6}{'df':>5}{'chi2':>10}{'p值':>9}  说明")
    print("  " + "-" * 68)
    half = len(draws) // 2
    for z in zones:
        s = series[z["key"]]
        lo, hi = z["min"], z["max"]
        m1 = test_transition(s[:half], lo, hi)["mat"]
        m2 = test_transition(s[half:], lo, hi)["mat"]
        h = test_homogeneity(m1, m2)
        flag = "★" if h["p"] < alpha_bonf else ""
        print(f"  {'homogeneity':<13}{z['label']:<8}{h['n']:>6}{h['df']:>5}"
              f"{h['chi2']:>10.2f}{h['p']:>9.4f}  {flag}前后段条件分布是否一致")
        if flag:
            findings.append((z["label"], "homogeneity", h["p"], "前后段结构不同"))

        o = oos_predict(s[:half], s[half:], lo, hi)
        flag = "★" if abs(o["z"]) > 3.3 else ""
        print(f"  {'oos_predict':<13}{z['label']:<8}{o['n']:>6}{'-':>5}{'-':>10}"
              f"{'-':>9}  {flag}命中 {o['hit_rate']:.4f} 基线 {o['baseline']:.4f} z={o['z']:+.2f}")
        if flag:
            findings.append((z["label"], "oos_predict", None, f"z={o['z']:+.2f}"))

    # 边缘显著项的多折兑现检验：全样本显著不等于可预测
    print()
    print("  ── 边缘项兑现检验（4 折交叉，命中率 vs 1/10 基线）──")
    for i in range(len(keys)):
        for j in range(i + 1, len(keys)):
            kf = kfold_pair(series[keys[i]], series[keys[j]], zones[i]["min"], zones[i]["max"])
            flag = "★" if abs(kf["z"]) > 3.3 else ""
            fold_str = " ".join(f"{f['rate']:.3f}" for f in kf["folds"])
            print(f"  {'kfold_pair':<13}{zones[i]['label'] + zones[j]['label']:<8}"
                  f"{kf['n']:>6}{'-':>5}{'-':>10}{'-':>9}  {flag}"
                  f"命中 {kf['hit_rate']:.4f} 基线 {kf['baseline']:.4f} "
                  f"z={kf['z']:+.2f}  各折 {fold_str}")
            if flag:
                findings.append((zones[i]["label"] + zones[j]["label"],
                                 "kfold_pair", None, f"z={kf['z']:+.2f}"))

    print()
    if findings:
        print(f"  ⚠ 有 {len(findings)} 项在 Bonferroni 校正后仍显著：")
        for f in findings:
            print(f"    - {f[0]} / {f[1]}  p={f[2] if f[2] is not None else '-'}  {f[3]}")
        print("  下一步：把显著项单独做多折交叉验证，确认不是时段性巧合。")
    else:
        print("  ✓ 全部检验在校正后均不显著 —— 与「独立同分布」的假设一致。")
        print("  这不是失败，是**结论**：该彩种历史里没有可利用的结构。")

    # 功效说明
    z0 = zones[0]
    e0 = len(draws) / (z0["max"] - z0["min"] + 1)
    df0 = z0["max"] - z0["min"]
    r_min = min_detectable_bias(df0, e0)
    print(f"\n  功效参考：单位置 n={len(draws)}、每号期望 {e0:.1f} 次，"
          f"80% 功效只能检出 ≥{r_min * 100:.1f}% 的相对偏差。")
    print("  机械摇奖的真实偏差通常远小于这个量级 —— 检不出是正常，检出才需要怀疑数据。")


def selftest(reps=30):
    """自检：证明「卡方函数 + 检验代码」本身是对的。

    两件事：
      1. chi2_sf 对已知临界值的准确度（df=1/9/81 的 0.05 分位点）
      2. 假阳性率控制：对**纯随机合成数据**跑整套检验，
         统计被 Bonferroni 判为显著的次数。理论上应接近 0。
         如果这里就频繁报警，说明检验代码有 bug，
         而不是真实数据里有信号。
    """
    print("▶ 自检 1：卡方上尾概率 vs 已知临界值")
    cases = [(3.8415, 1, 0.05), (16.9190, 9, 0.05), (103.0105, 81, 0.05),
             (2.7055, 1, 0.10), (0.0, 9, 1.0)]
    ok = True
    for x, df, expect in cases:
        got = chi2_sf(x, df)
        mark = "✓" if abs(got - expect) < 0.002 else "✗"
        if mark == "✗":
            ok = False
        print(f"  {mark} chi2_sf({x}, df={df}) = {got:.5f}  期望 {expect}")
    if not ok:
        print("  ✗ 卡方函数不准，后续结论不可信，先修这里。")
        return

    print("\n▶ 自检 2：纯随机数据上的假阳性率")
    print(f"  生成 {reps} 组独立同分布的合成开奖（每组 7768 期 × 3 位），"
          "跑同一套检验")
    import random
    rnd = random.Random(20261104)
    n = 7768
    n_pairs = 3
    alpha_bonf = 0.05 / count_tests(3, n_pairs)
    total_flags = 0
    flagged_runs = 0
    for rep in range(reps):
        series = {}
        for k in ("d1", "d2", "d3"):
            series[k] = [rnd.randrange(10) for _ in range(n)]
        flags = 0
        for k in ("d1", "d2", "d3"):
            s = series[k]
            if test_uniform(s, 0, 9)["p"] < alpha_bonf:
                flags += 1
            if test_transition(s, 0, 9)["p"] < alpha_bonf:
                flags += 1
        for a, b in (("d1", "d2"), ("d1", "d3"), ("d2", "d3")):
            if test_pair(series[a], series[b], 0, 9)["p"] < alpha_bonf:
                flags += 1
        half = n // 2
        for k in ("d1", "d2", "d3"):
            s = series[k]
            m1 = test_transition(s[:half], 0, 9)["mat"]
            m2 = test_transition(s[half:], 0, 9)["mat"]
            if test_homogeneity(m1, m2)["p"] < alpha_bonf:
                flags += 1
        total_flags += flags
        if flags:
            flagged_runs += 1

    tests_per_rep = 3 * 2 + 3 + 3
    rate = total_flags / (reps * tests_per_rep)
    print(f"  合计 {reps * tests_per_rep} 次检验，报警 {total_flags} 次，"
          f"假阳性率 {rate * 100:.2f}%")
    print(f"  有报警的组数 {flagged_runs}/{reps}")
    if rate > 0.02:
        print("  ✗ 假阳性率明显高于名义 alpha，检验代码有问题，先修。")
    else:
        print("  ✓ 假阳性率符合预期 —— 检验代码可信。")


def kfold_pair(s1, s2, lo, hi, k=4):
    """位间配对的多折交叉验证。

    做法：把样本切成 k 段，每一折用其余 k-1 段估计条件分布 P(第二位|第一位)，
    在留出段上用 argmax 预测，统计命中率。
    基线 = 1/pool（完全独立时的期望命中率）。

    这是「同期相关」能否兑现的唯一硬检验：
    全样本 chi2 显著只说明「有偏离」，多折兑现才说明「偏离可预测」。
    如果 k 折的合计命中率仍然等于基线，那全样本的显著就是噪声。
    """
    pool = hi - lo + 1
    n = min(len(s1), len(s2))
    folds = []
    for f in range(k):
        start = f * n // k
        end = (f + 1) * n // k
        mat = [[0] * pool for _ in range(pool)]
        for t in range(n):
            if start <= t < end:
                continue
            a, b = s1[t], s2[t]
            if a is None or b is None:
                continue
            mat[a - lo][b - lo] += 1
        pred = {}
        for i in range(pool):
            row = mat[i]
            if sum(row) == 0:
                continue
            pred[i + lo] = lo + max(range(pool), key=lambda j: row[j])

        hit = 0
        tested = 0
        for t in range(start, end):
            a, b = s1[t], s2[t]
            if a is None or b is None or a not in pred:
                continue
            tested += 1
            if pred[a] == b:
                hit += 1
        folds.append({"fold": f, "tested": tested, "hit": hit,
                      "rate": hit / tested if tested else 0})

    total_tested = sum(f["tested"] for f in folds)
    total_hit = sum(f["hit"] for f in folds)
    rate = total_hit / total_tested if total_tested else 0
    base = 1.0 / pool
    se = math.sqrt(base * (1 - base) / total_tested) if total_tested else 0
    z = (rate - base) / se if se else 0
    return {"test": "kfold_pair", "k": k, "n": total_tested,
            "hit_rate": rate, "baseline": base, "z": z, "folds": folds}


def cramers_v(chi2, n, k):
    """Cramér's V：把 chi2 换成 0-1 的关联强度，便于跨样本比较。

    V = sqrt(chi2 / (n * (k - 1)))
    注意：样本越大 chi2 越容易显著，但 V 不会跟着膨胀。
    「显著」和「有实际强度」是两件事，V 才是后者。
    """
    if n <= 0 or k <= 1:
        return 0.0
    return math.sqrt(chi2 / (n * (k - 1)))


def deep_pair(s1, s2, lo, hi, label, quarters=4):
    """对一对位置做深度分析：效应量、残差定位、时间稳定性、经济价值。"""
    pool = hi - lo + 1
    n = min(len(s1), len(s2))

    mat = [[0] * pool for _ in range(pool)]
    for t in range(n):
        a, b = s1[t], s2[t]
        if a is None or b is None:
            continue
        mat[a - lo][b - lo] += 1
    rows = [sum(r) for r in mat]
    cols = [sum(mat[i][j] for i in range(pool)) for j in range(pool)]
    total = sum(rows)

    chi2 = 0.0
    resid = []
    for i in range(pool):
        if rows[i] == 0:
            continue
        for j in range(pool):
            e = rows[i] * cols[j] / total
            if e <= 0:
                continue
            chi2 += (mat[i][j] - e) ** 2 / e
            resid.append(((mat[i][j] - e) / math.sqrt(e), i + lo, j + lo,
                          mat[i][j], e))
    resid.sort(key=lambda x: -abs(x[0]))

    print(f"\n▶ 深度分析：{label}（n={total}，df={(pool - 1) ** 2}）")
    print(f"  chi2 = {chi2:.2f}   p = {chi2_sf(chi2, (pool - 1) ** 2):.4f}")
    v = cramers_v(chi2, total, pool)
    print(f"  Cramér's V = {v:.4f}   （0 = 完全独立，1 = 完全关联）")
    print(f"  效应量解读：V² = {v * v * 100:.2f}% 的变异可被解释——"
          f"{'微弱' if v < 0.1 else '中等' if v < 0.3 else '较强'}")

    print("\n  偏离最大的 8 个格子（观测 / 期望 / 标准化残差）：")
    print(f"    {'前位':>4}{'后位':>5}{'观测':>6}{'期望':>9}{'残差':>8}")
    for r, i, j, o, e in resid[:8]:
        print(f"    {i:>4}{j:>5}{o:>6}{e:>9.1f}{r:>+8.2f}")

    print("\n  时间稳定性（切成 4 段，每段单独检验 + 单独兑现）：")
    print(f"    {'段':<4}{'n':>6}{'chi2':>9}{'p值':>8}   留出命中率 / 基线")
    hit_all = 0
    test_all = 0
    for q in range(quarters):
        start = q * n // quarters
        end = (q + 1) * n // quarters
        m = [[0] * pool for _ in range(pool)]
        for t in range(n):
            if start <= t < end:
                continue
            a, b = s1[t], s2[t]
            if a is None or b is None:
                continue
            m[a - lo][b - lo] += 1
        mr = [sum(row) for row in m]
        mc = [sum(m[i][j] for i in range(pool)) for j in range(pool)]
        mt = sum(mr)
        c2 = 0.0
        for i in range(pool):
            if mr[i] == 0:
                continue
            for j in range(pool):
                ee = mr[i] * mc[j] / mt if mt else 0
                if ee > 0:
                    c2 += (m[i][j] - ee) ** 2 / ee
        pred = {}
        for i in range(pool):
            if sum(m[i]) == 0:
                continue
            pred[i + lo] = lo + max(range(pool), key=lambda j: m[i][j])
        hit = 0
        tested = 0
        for t in range(start, end):
            a, b = s1[t], s2[t]
            if a is None or b is None or a not in pred:
                continue
            tested += 1
            if pred[a] == b:
                hit += 1
        hit_all += hit
        test_all += tested
        rate = hit / tested if tested else 0
        mark = "★" if chi2_sf(c2, (pool - 1) ** 2) < 0.05 / quarters else ""
        print(f"    {q + 1:<4}{tested:>6}{c2:>9.2f}{chi2_sf(c2, (pool - 1) ** 2):>8.3f}   "
              f"{rate:.4f} / {1 / pool:.4f}  {mark}")

    rate_all = hit_all / test_all if test_all else 0
    print(f"    合计留出命中率 {rate_all:.4f}，基线 {1 / pool:.4f}，"
          f"相对提升 {(rate_all * pool - 1) * 100:+.1f}%")

    # 经济价值：把「相对提升」换算成能不能回本
    print("\n  经济价值换算（以 p3 直选为例：2 元一注，中奖 1040 元）：")
    print(f"    直选要求三位全对。若只有这一位可预测、另两位仍是 1/10：")
    p_win = rate_all * (1 / pool) * (1 / pool)
    print(f"    中奖概率 ≈ {rate_all:.4f} × {1 / pool:.3f} × {1 / pool:.3f} = {p_win:.6f}")
    ev = p_win * 1040 - 2
    print(f"    单注期望收益 = {p_win:.6f} × 1040 − 2 = {ev:+.3f} 元"
          f"（回报率 {ev / 2 * 100:+.1f}%）")
    be = (1 / 520) / ((1 / pool) * (1 / pool))
    print(f"    回本所需的单位命中率 = {be:.4f}（随机是 {1 / pool:.4f}，"
          f"需提升 {(be * pool - 1) * 100:+.1f}%）")
    verdict = "可回本" if rate_all >= be else "仍亏，不可用"
    print(f"    结论：观测 {rate_all:.4f} vs 需要 {be:.4f} → {verdict}")


def count_tests(n_zones, n_pairs):
    """Bonferroni 的检验次数。口径只写一处，run() 和 analyze() 共用。

    每位置 6 项（uniform / transition / repeat / autocorr×3）
    加 C(k,2) 个 pair、1 个 digit_sum、
    再加交叉验证的 k 个 homogeneity + k 个 oos、C(k,2) 个 kfold。
    whole 是探索性检验，每格期望 <5，不计入校正。
    """
    return n_zones * 6 + n_pairs + 1 + n_zones * 2 + n_pairs


def _zone_power(lottery_id, n_draws, z):
    """单个区的统计功效：期望计数与 80% 功效能检出的最小相对偏差。"""
    pool = z["max"] - z["min"] + 1
    e = n_draws * z["pick"] / pool if z["unique"] else n_draws / pool
    return {
        "pool": pool,
        "df": pool - 1,
        "expected": round(e, 2),
        "min_bias": round(min_detectable_bias(pool - 1, e) * 100, 1),
    }


def analyze(lottery_id, k_folds=4):
    """给 Web 用的结构化探针结果。不打印，只返回 dict。

    和 run() 的检验口径完全一致，区别只是输出形态：
    run() 打印给人看，analyze() 返回 JSON 给页面渲染。
    """
    lot = registry.lottery_by_id(lottery_id)
    if not lot:
        return {"error": f"未知彩种：{lottery_id}"}
    draws = load_draws(lottery_id)
    if not draws:
        return {"error": f"{lot['name']} 还没有历史数据，先跑 fetch.py {lottery_id}"}

    zones = lot["zones"]
    n_draws = len(draws)
    base = {
        "lottery": lottery_id,
        "name": lot["name"],
        "org": lot["org"],
        "n": n_draws,
        "first": {"issue": draws[0].get("issue"), "date": draws[0].get("date")},
        "last": {"issue": draws[-1].get("issue"), "date": draws[-1].get("date")},
        "predictability": lot["predictability"],
    }

    numeric = all(not z["unique"] for z in zones)
    if not numeric:
        # 组合型彩种：探针不适用，但把「为什么检测不了」讲清楚
        return {**base,
                "supported": False,
                "reason": "组合型彩种（同一注内号码不重复）无法用单位置序列检验，"
                          "且样本量远小于组合空间，统计功效不足。",
                "power": [{"zone": z["label"], **_zone_power(lottery_id, n_draws, z)}
                          for z in zones]}

    series = {z["key"]: zone_series(draws, z["key"]) for z in zones}
    keys = [z["key"] for z in zones]
    n_pairs = len(keys) * (len(keys) - 1) // 2
    n_tests = count_tests(len(zones), n_pairs)
    alpha_bonf = 0.05 / n_tests

    tests = []
    findings = []

    def add(rec, flag):
        tests.append(rec)
        if flag:
            findings.append(rec)

    for z in zones:
        s = series[z["key"]]
        lo, hi = z["min"], z["max"]
        u = test_uniform(s, lo, hi)
        f = u["p"] < alpha_bonf
        add({"test": "uniform", "zone": z["key"], "label": z["label"],
             "n": u["n"], "df": u["df"], "chi2": round(u["chi2"], 2),
             "p": round(u["p"], 4), "flag": f,
             "note": f"最偏号 {u['worst']} z={u['z']:+.2f}"}, f)

        t = test_transition(s, lo, hi)
        f = t["p"] < alpha_bonf
        add({"test": "transition", "zone": z["key"], "label": z["label"],
             "n": t["n"], "df": t["df"], "chi2": round(t["chi2"], 2),
             "p": round(t["p"], 4), "flag": f,
             "note": "上期同位置是否影响本期"}, f)

        r = test_repeat(s, lo, hi)
        f = abs(r["z"]) > 3.3
        add({"test": "repeat", "zone": z["key"], "label": z["label"],
             "n": r["n"], "p": None, "flag": f,
             "note": f"观测 {r['observed']:.3f} 期望 {r['expected']:.3f} z={r['z']:+.2f}"}, f)

        for lag in (1, 2, 3):
            rho, m = autocorr(s, lag)
            zr = rho * math.sqrt(m)
            f = abs(zr) > 3.3
            add({"test": f"autocorr{lag}", "zone": z["key"], "label": z["label"],
                 "n": m, "p": None, "flag": f,
                 "note": f"r={rho:+.4f} z={zr:+.2f}"}, f)

    for i in range(len(keys)):
        for j in range(i + 1, len(keys)):
            p = test_pair(series[keys[i]], series[keys[j]], zones[i]["min"], zones[i]["max"])
            f = p["p"] < alpha_bonf
            add({"test": "pair", "zone": keys[i] + keys[j],
                 "label": zones[i]["label"] + "-" + zones[j]["label"],
                 "n": p["n"], "df": p["df"], "chi2": round(p["chi2"], 2),
                 "p": round(p["p"], 4), "flag": f,
                 "note": "同期内两位是否相关"}, f)

    ds = test_digit_sum([series[k] for k in keys], zones[0]["max"] - zones[0]["min"] + 1)
    f = ds["p"] < alpha_bonf
    add({"test": "digit_sum", "zone": "all", "label": "和值",
         "n": ds["n"], "df": ds["df"], "chi2": round(ds["chi2"], 2),
         "p": round(ds["p"], 4), "flag": f, "note": "和值分布是否偏离理论"}, f)

    half = n_draws // 2
    for z in zones:
        s = series[z["key"]]
        lo, hi = z["min"], z["max"]
        m1 = test_transition(s[:half], lo, hi)["mat"]
        m2 = test_transition(s[half:], lo, hi)["mat"]
        h = test_homogeneity(m1, m2)
        f = h["p"] < alpha_bonf
        add({"test": "homogeneity", "zone": z["key"], "label": z["label"],
             "n": h["n"], "df": h["df"], "chi2": round(h["chi2"], 2),
             "p": round(h["p"], 4), "flag": f,
             "note": "前后半段条件分布是否一致"}, f)

        o = oos_predict(s[:half], s[half:], lo, hi)
        f = abs(o["z"]) > 3.3
        add({"test": "oos_predict", "zone": z["key"], "label": z["label"],
             "n": o["n"], "p": None, "flag": f,
             "note": f"命中 {o['hit_rate']:.4f} 基线 {o['baseline']:.4f} z={o['z']:+.2f}"}, f)

    kfolds = []
    for i in range(len(keys)):
        for j in range(i + 1, len(keys)):
            kf = kfold_pair(series[keys[i]], series[keys[j]],
                            zones[i]["min"], zones[i]["max"], k=k_folds)
            f = abs(kf["z"]) > 3.3
            rec = {"test": "kfold_pair",
                   "zone": keys[i] + keys[j],
                   "label": zones[i]["label"] + "-" + zones[j]["label"],
                   "n": kf["n"], "p": None, "flag": f,
                   "hit_rate": round(kf["hit_rate"], 4),
                   "baseline": round(kf["baseline"], 4),
                   "z": round(kf["z"], 2),
                   "folds": [round(x["rate"], 4) for x in kf["folds"]],
                   "note": f"命中 {kf['hit_rate']:.4f} 基线 {kf['baseline']:.4f} z={kf['z']:+.2f}"}
            kfolds.append(rec)
            add(rec, f)

    w = test_whole(draws, keys, zones[0]["min"], zones[0]["max"])
    whole = {"test": "whole", "label": "整注", "n": w["n"], "df": w["df"],
             "chi2": round(w["chi2"], 2), "p": round(w["p"], 4),
             "expected_per_cell": round(w["expected_per_cell"], 2),
             "note": "探索性检验，每格期望不足 5，不计入校正"}

    z0 = zones[0]
    e0 = n_draws / (z0["max"] - z0["min"] + 1)
    r_min = min_detectable_bias(z0["max"] - z0["min"], e0)

    return {**base,
            "supported": True,
            "n_tests": n_tests,
            "alpha_bonf": round(alpha_bonf, 5),
            "tests": tests,
            "whole": whole,
            "findings": findings,
            "kfolds": kfolds,
            "power": [{"zone": z["label"], **_zone_power(lottery_id, n_draws, z)}
                      for z in zones],
            "min_bias": round(r_min * 100, 1),
            "verdict": ("全部检验在校正后不显著，与独立同分布假设一致"
                        if not findings else
                        f"有 {len(findings)} 项显著，需交叉验证确认")}


def main():
    ap_argv = sys.argv[1:]
    if ap_argv and ap_argv[0] == "--selftest":
        reps = int(ap_argv[1]) if len(ap_argv) > 1 else 30
        selftest(reps)
        return
    if ap_argv and ap_argv[0] == "--deep":
        lid = ap_argv[1] if len(ap_argv) > 1 else "p3"
        draws = load_draws(lid)
        if not draws:
            print(f"还没有 {lid} 的历史数据，先跑 fetch.py")
            return
        lot = registry.lottery_by_id(lid)
        zones = lot["zones"]
        series = {z["key"]: zone_series(draws, z["key"]) for z in zones}
        keys = [z["key"] for z in zones]
        print(f"▶ {lot['name']}（{lid}）深度分析，样本 {len(draws)} 期")
        for i in range(len(keys)):
            for j in range(i + 1, len(keys)):
                deep_pair(series[keys[i]], series[keys[j]],
                          zones[i]["min"], zones[i]["max"],
                          zones[i]["label"] + "-" + zones[j]["label"])
        return
    if ap_argv and ap_argv[0] == "--power":
        print(f"  {'彩种':<12}{'区':<10}{'n':>7}{'池':>5}{'df':>6}{'期望':>9}{'最小可检偏差':>14}")
        print("  " + "-" * 72)
        for r in power_table():
            print(f"  {r['name']:<12}{r['zone']:<10}{r['n']:>7}{r['pool']:>5}"
                  f"{r['df']:>6}{r['expected']:>9.1f}{r['min_bias'] * 100:>13.1f}%")
        return
    lid = ap_argv[0] if ap_argv else "p3"
    run(lid)


if __name__ == "__main__":
    main()