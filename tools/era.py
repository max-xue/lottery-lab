#!/usr/bin/env python3
"""世代探测 —— 找出摇奖机/球组级别的偏差区间。

## 为什么不能只看全历史

一个真实存在的机器偏差只存在于**某一代球 + 某一代机**。
把 20 年数据池化，信号会被稀释到看不见：

  大乐透前区（35 球机）2007–2013 全历史 χ²=89（p=7.7e-7），
  但 2014 年换机之后完全干净（χ²=30.4，p=0.64）。

反过来，早年那段的偏差是真的还是抓取错位？
分半检验给出答案：2007–2010 与 2010–2013 两段的「偏热号」相关系数
r=+0.818（置换 p<1e-4），同期后区（另一台 12 球机）完全正常——
只有 35 球机偏，所以是那台机器的物理缺陷，不是数据错位。

## 本模块做什么

对每个区做「滑窗卡方最大值」扫描，找最可能存在偏差的时段，
并用纯随机模拟给出零假设分布，算 z 分数。

  z > 3   该时段确有偏差（这是真信号）
  z < 3   该时段与随机无异（这是常态，也是诚实结论）

## 用法

    python3 tools/era.py dlt            # 全部区
    python3 tools/era.py dlt front      # 指定区
"""
import json
import math
import random
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DATA = ROOT / "data" / "draws"

sys.path.insert(0, str(Path(__file__).resolve().parent))
import registry  # noqa: E402

SEED = 20261104
DEFAULT_WINDOWS = (150, 300, 600, 1000)


# ── 卡方 ──────────────────────────────────────────────────────────
def chi2_uniform(counts, expected_each):
    """等概率期望下的卡方统计量。"""
    stat = 0.0
    for c in counts:
        d = c - expected_each
        stat += d * d / expected_each
    return stat


def _sim_draws(rng, pool, k, n, unique, vmin=1):
    """模拟 n 期随机开奖。"""
    pop = range(vmin, vmin + pool)
    if unique:
        return [set(rng.sample(list(pop), k)) for _ in range(n)]
    return [[rng.choice(list(pop)) for _ in range(k)] for _ in range(n)]


def _counts_of(draws, lo, hi):
    """第 [lo,hi) 期各号码出现次数。"""
    c = {}
    for i in range(lo, hi):
        for v in draws[i]:
            c[v] = c.get(v, 0) + 1
    return c


def _cells(c, vmin, pool):
    """把计数摊成 vmin..vmin+pool-1 的格子。

    **vmin 必须传对**：组合型号码从 1 开始，数字型从 0 开始。
    写成 range(1, pool+1) 会把 0 漏掉，格子总数不变但观测少了 0 这一格，
    卡方会凭空变大——实测七星彩特别号会算出 z=+3.09 的假信号。
    """
    return [c.get(v, 0) for v in range(vmin, vmin + pool)]


def _window_max(draws, pool, k, W, step, vmin=1):
    """所有宽度 W 的窗口里，卡方最大的那个。"""
    n = len(draws)
    best = (0.0, 0, 0)
    e = W * k / pool
    for lo in range(0, n - W + 1, step):
        c = _counts_of(draws, lo, lo + W)
        stat = chi2_uniform(_cells(c, vmin, pool), e)
        if stat > best[0]:
            best = (stat, lo, lo + W)
    return best


def null_distribution(n, pool, k, windows, reps=24, unique=True, vmin=1):
    """零假设下各窗宽的最大卡方分布（纯随机模拟）。"""
    rng = random.Random(SEED)
    out = {W: [] for W in windows}
    for _ in range(reps):
        sims = _sim_draws(rng, pool, k, n, unique)
        for W in windows:
            if W >= n:
                continue
            step = max(1, W // 6)
            out[W].append(_window_max(sims, pool, k, W, step, vmin)[0])
    return out


# ── 探测 ──────────────────────────────────────────────────────────
def detect_zone(draws, zone, windows=DEFAULT_WINDOWS, reps=24):
    """对一个区做世代扫描。返回结构化结果。"""
    key = zone["key"]
    unique = zone["unique"]
    k = zone.get("draw_count", zone["pick"])

    # 规则改过的区必须分段看。
    # 七星彩特别号 2020 年从 0-9 变成 0-14：整段一起按 15 个格子算期望，
    # 2011–2018 那段会算出 χ²=520（z=+105）的假信号。
    changed = zone.get("changed_at")
    if changed:
        old = [d for d in draws if d["date"] < changed]
        new = [d for d in draws if d["date"] >= changed]
        segs = []
        for label, part, sub_zone in (
            (f"{changed} 之前", old,
             dict(zone, max=zone.get("max_before", zone["max"]), changed_at=None)),
            (f"{changed} 起", new, dict(zone, changed_at=None)),
        ):
            if len(part) < 200:
                continue
            r = detect_zone(part, sub_zone, windows=windows, reps=reps)
            if "error" in r:
                continue
            r["label"] = f"{zone['label']}（{label}）"
            segs.append(r)
        return {"zone": key, "rule_change": changed, "segments": segs}

    vmin = zone["min"]
    pool = zone["max"] - zone["min"] + 1
    seqs = []
    for d in draws:
        vals = d["numbers"].get(key, [])
        seqs.append(set(vals) if unique else list(vals))
    n = len(seqs)
    if n < 200:
        return {"zone": key, "error": f"数据不够（{n} 期）"}

    # 数字型：每个位置单独看（各区之间不共享池）
    if not unique:
        out = []
        for pos in range(zone["pick"]):
            sub = [[s[0]] for s in seqs]
            out.append(_detect_one(sub, zone, f"{key}[{pos}]", pool, k, windows, reps,
                                   unique=False, vmin=vmin))
        return {"zone": key, "positions": out}

    return _detect_one(seqs, zone, key, pool, k, windows, reps, unique=True, vmin=vmin)


def _detect_one(seqs, zone, label, pool, k, windows, reps, unique, vmin=1):
    n = len(seqs)
    wins = [W for W in windows if W < n]
    nulls = null_distribution(n, pool, k, wins, reps=reps, unique=unique, vmin=vmin)
    out = []
    for W in wins:
        step = max(1, W // 6)
        stat, lo, hi = _window_max(seqs, pool, k, W, step, vmin)
        sims = nulls[W]
        mu = sum(sims) / len(sims)
        sd = math.sqrt(sum((s - mu) ** 2 for s in sims) / len(sims))
        z = (stat - mu) / sd if sd > 0 else 0.0
        out.append({
            "window": W, "chi2": round(stat, 2), "lo": lo, "hi": hi,
            "null_mean": round(mu, 2), "null_sd": round(sd, 2),
            "z": round(z, 2),
            "date_lo": None, "date_hi": None,
            "flag": z > 3,
        })
    # 标上日期
    return {"label": label, "pool": pool, "k": k, "n": n, "windows": out}


def with_dates(result, draws):
    """把窗口下标换成日期，页面要显示。"""
    if "segments" in result:
        for s in result["segments"]:
            with_dates(s, draws)
        return result
    if "positions" in result:
        for p in result["positions"]:
            with_dates(p, draws)
        return result
    for w in result.get("windows", []):
        w["date_lo"] = draws[w["lo"]]["date"] if w["lo"] < len(draws) else None
        w["date_hi"] = draws[w["hi"] - 1]["date"] if w["hi"] > 0 else None
    return result


def current_verdict(draws, zone, recent=600, reps=24):
    """当前世代判定：只看最近 N 期，该区有没有偏差。

    这是整个模块最该看的一句话——历史上有过偏差不等于现在还有。
    """
    key = zone["key"]
    pool = zone["max"] - zone["min"] + 1
    unique = zone["unique"]
    k = zone.get("draw_count", zone["pick"])
    n = len(draws)
    W = min(recent, n)
    if W < 100:
        return {"error": f"数据不够（{n} 期）"}
    vmin = zone["min"]
    seqs = []
    for d in draws:
        vals = d["numbers"].get(key, [])
        seqs.append(set(vals) if unique else list(vals))
    if not unique:
        outs = []
        for pos in range(zone["pick"]):
            sub = [[s[0]] for s in seqs]
            outs.append(_current_one(sub, pool, 1, W, draws, reps, vmin=vmin))
        return {"zone": key, "positions": outs}
    return _current_one(seqs, pool, k, W, draws, reps, vmin=vmin)


def _current_one(seqs, pool, k, W, draws, reps, vmin=1):
    n = len(seqs)
    stat = chi2_uniform(_flat_counts(seqs[n - W:n], pool, vmin), W * k / pool)
    rng = random.Random(SEED + 1)
    sims = []
    for _ in range(reps):
        sim = _sim_draws(rng, pool, k, n, unique=(k > 1 and pool > k), vmin=vmin)
        sims.append(chi2_uniform(_flat_counts(sim[n - W:n], pool, vmin), W * k / pool))
    mu = sum(sims) / len(sims)
    sd = math.sqrt(sum((s - mu) ** 2 for s in sims) / len(sims))
    z = (stat - mu) / sd if sd > 0 else 0.0
    return {
        "chi2": round(stat, 2), "null_mean": round(mu, 2), "null_sd": round(sd, 2),
        "z": round(z, 2), "n": W,
        "date_lo": draws[n - W]["date"], "date_hi": draws[-1]["date"],
        "verdict": "有偏差" if z > 3 else "无偏差",
        "flag": z > 3,
    }


def _flat_counts(seqs, pool, vmin=1):
    c = {}
    for s in seqs:
        for v in s:
            c[v] = c.get(v, 0) + 1
    return [c.get(v, 0) for v in range(vmin, vmin + pool)]


def analyze(lottery_id, recent=600, reps=24, windows=DEFAULT_WINDOWS):
    """完整分析一个彩种，返回给页面用的结构化结果。"""
    path = DATA / f"{lottery_id}.json"
    if not path.exists():
        return {"error": f"还没有 {lottery_id} 的历史数据"}
    draws = json.loads(path.read_text(encoding="utf-8"))
    lot = registry.lottery_by_id(lottery_id)
    out = {
        "lottery": lottery_id,
        "name": lot["name"],
        "n": len(draws),
        "first": draws[0].get("date"),
        "last": draws[-1].get("date"),
        "zones": [],
    }
    for zone in lot["zones"]:
        z = {
            "key": zone["key"],
            "label": zone["label"],
            "unique": zone["unique"],
            "current": current_verdict(draws, zone, recent=recent, reps=reps),
        }
        res = detect_zone(draws, zone, windows=windows, reps=reps)
        if "positions" in res:
            z["history"] = [with_dates(p, draws) for p in res["positions"]]
        elif "error" not in res:
            z["history"] = [with_dates(res, draws)]
        else:
            z["history"] = []
        # 分半一致性：找最可疑的历史窗口，看它是不是物理属性
        z["split_half"] = _best_split_half(draws, zone, z.get("history", []))
        out["zones"].append(z)
    out["summary"] = _summary(out)
    return out


def _best_split_half(draws, zone, history):
    """在历史最可疑的窗口里做分半一致性检验，并测偏差是否延续到现在。"""
    best = None
    for h in history:
        for w in h.get("windows", []):
            if w.get("flag") and (best is None or w["chi2"] > best["chi2"]):
                best = w
    if not best:
        return {"note": "没有检出历史偏差，无需分半检验"}
    # 在这个窗口内部再对半
    mid = (best["lo"] + best["hi"]) // 2
    seg = draws[best["lo"]:best["hi"]]
    r = split_half(seg, zone, mid - best["lo"])
    r["window"] = {"chi2": best["chi2"], "z": best["z"],
                   "date_lo": best["date_lo"], "date_hi": best["date_hi"]}
    r["physical"] = bool(r.get("r", 0) > 0.4 and r.get("p", 1) < 0.01)

    # 偏差还在不在？看当前世代在历史偏差方向上的投影。
    # 这是自由度只有 1 的定向检验，功效最高：
    # 即使残留幅度只有当年的三分之一，也能查出来。
    if r["physical"]:
        vmin = zone["min"]
        pool = zone["max"] - vmin + 1
        k = zone.get("draw_count", zone["pick"])
        c = _counts_of([set(d["numbers"].get(zone["key"], [])) for d in seg], 0, len(seg))
        e = len(seg) * k / pool
        sd = math.sqrt(e * (1 - k / pool))
        direction = {v: (c.get(v, 0) - e) / sd for v in range(vmin, vmin + pool)}
        now = direction_test(draws, zone, len(draws) - 600, len(draws), direction)
        r["persist"] = {
            "t": now.get("t"),
            "verdict": ("偏差仍在延续" if now.get("t", 0) > 2 else "偏差已消失"),
            "date_lo": now.get("date_lo"),
            "date_hi": now.get("date_hi"),
        }
    return r


def _history_flags(z):
    """这个区历史上有没有检出过偏差（含规则分段的情况）。"""
    for h in z.get("history", []):
        for w in h.get("windows", []):
            if w.get("flag"):
                return True
        for seg in h.get("segments", []):
            for w in seg.get("windows", []):
                if w.get("flag"):
                    return True
    return False


def _summary(out):
    """一句话结论。"""
    cur_flags = []
    for z in out["zones"]:
        c = z["current"]
        if "positions" in c:
            for p in c["positions"]:
                cur_flags.append(p.get("flag", False))
        else:
            cur_flags.append(c.get("flag", False))
    hist = any(_history_flags(z) for z in out["zones"])
    physical = any(z.get("split_half", {}).get("physical") for z in out["zones"])
    if any(cur_flags):
        return "当前世代检出偏差，号码层面存在可利用信号"
    if hist and physical:
        return "历史上检出过真实物理偏差（分半一致），但当前世代已无偏差"
    if hist:
        return "历史上有过偏差迹象，但当前世代与随机无异"
    return "全历史与当前世代均与随机无异"


def direction_test(draws, zone, lo, hi, direction):
    """定向检验：已知偏差方向 w，在 [lo,hi) 段是否同向重现。

    direction 是号码 → z 权重的字典（来自训练段的偏热号）。
    这是「偏差是否还在」最灵敏的检验：自由度只有 1。
    """
    key = zone["key"]
    pool = zone["max"] - zone["min"] + 1
    k = zone.get("draw_count", zone["pick"])
    lo_i = max(0, min(lo, hi))
    hi_i = min(len(draws), max(lo, hi))
    if hi_i - lo_i < 50:
        return {"error": "样本太少"}
    c = _counts_of([set(d["numbers"].get(key, [])) for d in draws[lo_i:hi_i]],
                   0, hi_i - lo_i)
    e = (hi_i - lo_i) * k / pool
    sd = math.sqrt(e * (1 - k / pool))
    vmin = zone["min"]
    z = {v: (c.get(v, 0) - e) / sd for v in range(vmin, vmin + pool)}
    w = {v: direction.get(v, 0.0) for v in range(vmin, vmin + pool)}
    norm = math.sqrt(sum(x * x for x in w.values()))
    if norm == 0:
        return {"error": "方向权重为空"}
    t = sum(z[v] * w[v] for v in z) / norm
    return {"t": round(t, 3), "n": hi_i - lo_i,
            "date_lo": draws[lo_i]["date"], "date_hi": draws[hi_i - 1]["date"]}


def split_half(draws, zone, cut):
    """分半一致性：两段的「偏热号」是否同号同向。

    这是判断「偏差是物理属性还是随机波动」的决定性检验。
    随机波动 → 两段相关 ≈ 0；物理偏差 → 两段相关显著为正。
    """
    key = zone["key"]
    pool = zone["max"] - zone["min"] + 1
    k = zone.get("draw_count", zone["pick"])
    n = len(draws)
    a = draws[:cut]
    b = draws[cut:]
    if len(a) < 100 or len(b) < 100:
        return {"error": "样本太少"}
    za = _zvec(a, key, pool, k, zone["min"])
    zb = _zvec(b, key, pool, k, zone["min"])
    if za is None or zb is None:
        return {"error": "数据不足"}
    n_ = len(za)
    ma, mb = sum(za) / n_, sum(zb) / n_
    num = sum((za[i] - ma) * (zb[i] - mb) for i in range(n_))
    da = math.sqrt(sum((x - ma) ** 2 for x in za))
    db = math.sqrt(sum((x - mb) ** 2 for x in zb))
    r = num / (da * db) if da > 0 and db > 0 else 0.0
    t = r * math.sqrt((n_ - 2) / (1 - r * r)) if abs(r) < 1 else 0.0
    # p 值用 t 分布的近似（自由度大时够用）
    p = _t_sf(abs(t), n_ - 2)
    return {"r": round(r, 3), "t": round(t, 2), "p": round(p, 4),
            "n_a": len(a), "n_b": len(b),
            "hot_a": [i + 1 for i in sorted(range(n_), key=lambda i: -za[i])[:6]],
            "hot_b": [i + 1 for i in sorted(range(n_), key=lambda i: -zb[i])[:6]]}


def _zvec(draws, key, pool, k, vmin=1):
    c = _counts_of([set(d["numbers"].get(key, [])) for d in draws], 0, len(draws))
    e = len(draws) * k / pool
    sd = math.sqrt(e * (1 - k / pool))
    if sd == 0:
        return None
    return [(c.get(v, 0) - e) / sd for v in range(vmin, vmin + pool)]


def _t_sf(t, df):
    """双尾 t 检验 p 值（正态近似 + 小 df 修正）。"""
    if df <= 0:
        return 1.0
    z = t / math.sqrt(1 + t * t / (2 * df))
    return math.erfc(abs(z) / math.sqrt(2))


def main():
    import argparse
    ap = argparse.ArgumentParser(description="世代/偏差扫描")
    ap.add_argument("lottery", nargs="?", default="dlt")
    ap.add_argument("zone", nargs="?", default=None, help="只看某个区")
    ap.add_argument("--reps", type=int, default=24)
    args = ap.parse_args()

    path = DATA / f"{args.lottery}.json"
    if not path.exists():
        print(f"还没有 {args.lottery} 的历史数据。")
        return
    draws = json.loads(path.read_text(encoding="utf-8"))
    lot = registry.lottery_by_id(args.lottery)

    print(f"▶ 世代偏差扫描：{lot['name']}（{len(draws)} 期）")
    for zone in lot["zones"]:
        if args.zone and zone["key"] != args.zone:
            continue
        res = detect_zone(draws, zone, reps=args.reps)
        if "error" in res:
            print(f"\n-- {zone['label']}: {res['error']}")
            continue
        groups = res.get("positions") or [res]
        for g in groups:
            print(f"\n-- {lot['name']} / {g['label']}  (池 {g['pool']} 取 {g['k']}, n={g['n']})")
            for w in g["windows"]:
                mark = "★ 有偏差" if w["flag"] else "  正常"
                print(f"   窗 {w['window']:4d}  χ²={w['chi2']:7.2f}  "
                      f"零假设 μ={w['null_mean']:6.2f} sd={w['null_sd']:5.2f}  z={w['z']:+6.2f}  {mark}")


if __name__ == "__main__":
    main()
