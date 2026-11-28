#!/usr/bin/env python3
"""选号引擎 —— 按 registry.py 的彩种定义生成号码。

三层结构，层层可解释：

  L0 基线    secrets 均匀随机。唯一作用是当对照组，回测里所有策略都要跟它比。
  L1 约束    和值/奇偶/大小/区间/连号——缩窄候选空间，控制多注之间的重叠度。
  L2 打分    外部传入的分数（来自 features.py），按分数优先取号。

随机源用 secrets 不用 random：random 是可预测的伪随机（Mersenne Twister，
知道种子就能重放），彩票场景哪怕是自用也不该用它。

注意 L1 约束改的是「选号的分布」，不是「中奖概率」。
和值落在中位区、奇偶 3:3 这些条件不提高命中率——它们只是让号码
看起来更接近典型开奖结果，并避免 10 注全挤在同一个角落。
"""
import argparse
import json
import secrets
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import registry  # noqa: E402


# ── 随机源 ────────────────────────────────────────────────────────
def rng_pick(pool, k):
    """从 pool 里不放回地取 k 个（secrets 版，不用 random.sample）。"""
    pool = list(pool)
    out = []
    for _ in range(k):
        i = secrets.randbelow(len(pool))
        out.append(pool.pop(i))
    return out


def rng_pick_with_repeat(pool, k):
    """从 pool 里放回地取 k 个（数字型用，可以重复）。"""
    pool = list(pool)
    return [pool[secrets.randbelow(len(pool))] for _ in range(k)]


def rng_shuffle(seq):
    """Fisher-Yates，随机源用 secrets。"""
    a = list(seq)
    for i in range(len(a) - 1, 0, -1):
        j = secrets.randbelow(i + 1)
        a[i], a[j] = a[j], a[i]
    return a


# ── 单注生成 ──────────────────────────────────────────────────────
def gen_plain(lottery_id):
    """单式：每区按定义随机取号。"""
    lot = registry.lottery_by_id(lottery_id)
    ticket = {}
    for z in lot["zones"]:
        pool = list(range(z["min"], z["max"] + 1))
        if z["unique"]:
            nums = rng_pick(pool, z["pick"])
        else:
            nums = rng_pick_with_repeat(pool, z["pick"])
        ticket[z["key"]] = sorted(nums)
    return ticket


def gen_dantuo(lottery_id, zone_key, dan, tuo):
    """胆拖：dan（胆码）每注必含，tuo（拖码）里补足剩余位数。

    胆拖只对组合型有意义（数字型每位就 1 个号，没有「胆」的概念）。
    dan 数量 + 需要的拖码数量 = 该区 pick。
    """
    lot = registry.lottery_by_id(lottery_id)
    z = registry.zone_by_key(lot, zone_key)
    if not z or not z["unique"]:
        raise ValueError(f"{lottery_id} 的 {zone_key} 区不支持胆拖")

    dan = sorted(set(dan))
    tuo = sorted(set(tuo))
    if len(dan) >= z["pick"]:
        raise ValueError(f"胆码 {len(dan)} 个已不少于该区选号数 {z['pick']}")
    if any(not (z["min"] <= n <= z["max"]) for n in dan + tuo):
        raise ValueError("胆码或拖码超出号码范围")
    if set(dan) & set(tuo):
        raise ValueError("胆码和拖码有重叠")
    need = z["pick"] - len(dan)
    if len(tuo) < need:
        raise ValueError(f"拖码不够：还需 {need} 个，只有 {len(tuo)} 个")

    picked = dan + rng_pick(tuo, need)
    ticket = {}
    for zz in lot["zones"]:
        if zz["key"] == zone_key:
            ticket[zz["key"]] = sorted(picked)
        else:
            pool = list(range(zz["min"], zz["max"] + 1))
            if zz["unique"]:
                ticket[zz["key"]] = sorted(rng_pick(pool, zz["pick"]))
            else:
                ticket[zz["key"]] = sorted(rng_pick_with_repeat(pool, zz["pick"]))
    return ticket


# ── 约束 ──────────────────────────────────────────────────────────
def check_constraints(lottery_id, ticket, cons):
    """按约束条件判一注是否通过。cons 是一个 dict，键都可缺省。

    只对组合型的主区（第一个区）做和值/奇偶/大小/连号判断——
    数字型没有「和值」这种组合语义。
    """
    lot = registry.lottery_by_id(lottery_id)
    main = lot["zones"][0]
    if not main["unique"]:
        return True
    nums = sorted(ticket[main["key"]])

    total = sum(nums)
    if "sum_min" in cons and total < cons["sum_min"]:
        return False
    if "sum_max" in cons and total > cons["sum_max"]:
        return False

    odd = sum(1 for n in nums if n % 2 == 1)
    even = len(nums) - odd
    if "odd_min" in cons and odd < cons["odd_min"]:
        return False
    if "odd_max" in cons and odd > cons["odd_max"]:
        return False

    mid = (main["min"] + main["max"]) / 2
    big = sum(1 for n in nums if n > mid)
    small = len(nums) - big
    if "big_min" in cons and big < cons["big_min"]:
        return False
    if "big_max" in cons and big > cons["big_max"]:
        return False

    runs = 1
    max_run = 1
    for a, b in zip(nums, nums[1:]):
        if b - a == 1:
            runs += 1
            max_run = max(max_run, runs)
        else:
            runs = 1
    if "run_max" in cons and max_run > cons["run_max"]:
        return False

    span = nums[-1] - nums[0] if nums else 0
    if "span_min" in cons and span < cons["span_min"]:
        return False

    return True


# ── 批量生成 ──────────────────────────────────────────────────────
def gen_batch(lottery_id, n=5, cons=None, scores=None, max_tries=2000, overlap_max=None):
    """生成 n 注，可带约束、可带打分。

    scores: {zone_key: {号码: 分数}}，分数高的优先被选中（L2 打分）。
    overlap_max: 两注之间最多重合几个号（控制多注重叠度）。
    max_tries: 生成上限，防止约束太严时死循环。
    """
    lot = registry.lottery_by_id(lottery_id)
    cons = cons or {}
    scores = scores or {}
    tickets = []
    tries = 0
    while len(tickets) < n and tries < max_tries:
        tries += 1
        ticket = _gen_with_scores(lot, scores)
        if not check_constraints(lottery_id, ticket, cons):
            continue
        if _is_duplicate(ticket, tickets, lot):
            continue
        if overlap_max is not None and _too_similar(ticket, tickets, lot, overlap_max):
            continue
        ok, _ = registry.validate_ticket(lottery_id, ticket)
        if not ok:
            continue
        tickets.append(ticket)
    return tickets, tries


def _gen_with_scores(lot, scores):
    """按分数优先选号；没给分数就退化成均匀随机。

    有分数时不能直接取「前 pick 名」：那是个确定的集合，每注都会一模一样
    （今日推荐曾经因此三注完全相同）。这里改成把分数前 K 名作为候选池，
    再从中随机抽 pick 个——既保留偏好高分号的倾向，又让多注之间有差异。
    K 取 pick 的 3 倍（不超过号码池大小），K >= pick 恒成立。
    """
    ticket = {}
    for z in lot["zones"]:
        pool = list(range(z["min"], z["max"] + 1))
        s = scores.get(z["key"])
        if s:
            ordered = sorted(pool, key=lambda n: (-s.get(n, 0), n))
            k = min(len(pool), z["pick"] * 3)
            head = ordered[:k]
            if z["unique"]:
                ticket[z["key"]] = sorted(rng_pick(head, z["pick"]))
            else:
                ticket[z["key"]] = sorted(rng_pick_with_repeat(head, z["pick"]))
        elif z["unique"]:
            ticket[z["key"]] = sorted(rng_pick(pool, z["pick"]))
        else:
            ticket[z["key"]] = sorted(rng_pick_with_repeat(pool, z["pick"]))
    return ticket


def _is_duplicate(ticket, existing, lot):
    """新注和已生成的注是否完全相同（所有区逐区比）。"""
    keys = [z["key"] for z in lot["zones"]]
    for t in existing:
        if all(ticket[k] == t[k] for k in keys):
            return True
    return False


def _too_similar(ticket, existing, lot, overlap_max):
    """新注和已生成的注是否重叠过多（只比第一个区）。"""
    main = lot["zones"][0]
    a = set(ticket[main["key"]])
    for t in existing:
        if len(a & set(t[main["key"]])) > overlap_max:
            return True
    return False


# ── 展示 ──────────────────────────────────────────────────────────
def format_ticket(lottery_id, ticket):
    """把一注格式化成可读字符串。"""
    lot = registry.lottery_by_id(lottery_id)
    parts = []
    for z in lot["zones"]:
        nums = ticket[z["key"]]
        width = len(str(z["max"]))
        parts.append(f"{z['label']} " + " ".join(f"{n:0{width}d}" for n in nums))
    return " | ".join(parts)


def describe_constraints(lottery_id, ticket, cons):
    """给一注附上「为什么是它」的理由标签。"""
    lot = registry.lottery_by_id(lottery_id)
    main = lot["zones"][0]
    if not main["unique"]:
        return []
    nums = sorted(ticket[main["key"]])
    total = sum(nums)
    odd = sum(1 for n in nums if n % 2 == 1)
    mid = (main["min"] + main["max"]) / 2
    big = sum(1 for n in nums if n > mid)
    tags = [f"和值 {total}", f"奇偶 {odd}:{len(nums)-odd}", f"大小 {big}:{len(nums)-big}"]
    runs = 1
    max_run = 1
    for a, b in zip(nums, nums[1:]):
        if b - a == 1:
            runs += 1
            max_run = max(max_run, runs)
        else:
            runs = 1
    tags.append("无连号" if max_run == 1 else f"最长连号 {max_run}")
    return tags


# ── CLI ───────────────────────────────────────────────────────────
def main():
    ap = argparse.ArgumentParser(description="按彩种规则生成号码")
    ap.add_argument("lottery", nargs="?", default="ssq", help="彩种 id，默认 ssq")
    ap.add_argument("-n", "--num", type=int, default=5, help="生成几注")
    ap.add_argument("--sum-min", type=int)
    ap.add_argument("--sum-max", type=int)
    ap.add_argument("--odd-max", type=int)
    ap.add_argument("--run-max", type=int, help="最长连号上限")
    ap.add_argument("--overlap-max", type=int, help="两注之间最多重合几个号")
    ap.add_argument("--json", action="store_true", help="输出 JSON")
    args = ap.parse_args()

    cons = {k: v for k, v in {
        "sum_min": args.sum_min, "sum_max": args.sum_max,
        "odd_max": args.odd_max, "run_max": args.run_max,
    }.items() if v is not None}

    tickets, tries = gen_batch(args.lottery, args.num, cons, overlap_max=args.overlap_max)
    lot = registry.lottery_by_id(args.lottery)

    if args.json:
        print(json.dumps({"lottery": args.lottery, "tickets": tickets, "tries": tries},
                         ensure_ascii=False, indent=2))
        return

    print(f"▶ {lot['name']}（{lot['org']}）· 生成 {len(tickets)} 注 · 尝试 {tries} 次")
    if cons:
        print(f"  约束：{cons}")
    print()
    for i, t in enumerate(tickets, 1):
        print(f"  {i:2d}. {format_ticket(args.lottery, t)}")
        tags = describe_constraints(args.lottery, t, cons)
        if tags:
            print(f"      {' / '.join(tags)}")
    print()
    print(f"  注意：这些约束只改变选号分布，不改变中奖概率（{lot['jackpot']}）。")


if __name__ == "__main__":
    main()