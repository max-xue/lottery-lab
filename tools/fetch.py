#!/usr/bin/env python3
"""抓取开奖历史 —— 增量补齐 + 校验。

整体骨架：
  多源适配器 → 归一化成统一结构 → 增量合并 → 校验 → 落 JSON
  失败不中断，把 missing / stale 状态记下来，页面要看得见。

两个源：
  cwl        中国福彩官网（ssq / qlc / kl8 / fc3d）—— 已验证可用
  sporttery  中国体彩官网（dlt / p3 / qx / p5）—— 已验证可用

统一结构（存 data/draws/<id>.json）：
  [{"issue": "2026126", "date": "2026-11-03",
    "numbers": {"red": [9,10,13,22,29,32], "blue": [12]}}, ...]

校验规则（抓下来的每一期都过一遍）：
  期号唯一、号码在范围内、组合型不重复、各区数量对得上。
"""
import argparse
import json
import subprocess
import sys
from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import registry  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
DATA = ROOT / "data" / "draws"

UA = "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0 Safari/537.36"

# 福彩官网的彩种名参数
CWL_NAMES = {"ssq": "ssq", "qlc": "qlc", "kl8": "kl8", "fc3d": "3d"}

# 福彩接口的奖级编号 → 中文奖级名
_CN_TIER = {
    "1": "一等奖", "2": "二等奖", "3": "三等奖", "4": "四等奖",
    "5": "五等奖", "6": "六等奖", "7": "七等奖", "8": "八等奖", "9": "九等奖",
}

# 体彩官网的 gameNo。**实测得出**，不是猜的：
#   85 → 超级大乐透    35 → 排列3    04 → 7星彩    350133 → 排列5
# 排列5 的编号是 6 位（350133），不是 1-2 位，所以之前扫 01-99 全都没命中。
# 来源：官方开奖页 static.sporttery.cn/res_1_0/jcw/default/kj/pl5Kj.js
#       里写着 kjCommonFun.ltType='350133'
SPORTTERY_GAMENO = {"dlt": "85", "p3": "35", "qx": "04", "p5": "350133"}


# ── HTTP ──────────────────────────────────────────────────────────
# 为什么用 curl 子进程而不是 urllib：
# 在开着 TUN 模式代理、DNS 被劫持到保留段（如 198.18.x.x）的环境里，
# curl 一切正常，但 Python 的 urllib 会「TLS 握手成功、请求发出去后挂住」——
# TCP / TLS 握手计时都正常，卡在 HTTP 层。这是环境问题，不是接口问题。
# 用 curl 抓、Python 解析，两边都稳。
def http_json(url, referer):
    try:
        p = subprocess.run(
            ["curl", "-sS", "--max-time", "25", "-H", f"User-Agent: {UA}",
             "-H", f"Referer: {referer}", "-H", "Accept: application/json, text/plain, */*",
             url],
            capture_output=True, text=True, timeout=40,
        )
    except subprocess.TimeoutExpired:
        raise RuntimeError("curl 超时（40 秒）")
    if p.returncode != 0:
        raise RuntimeError(f"curl 失败（code {p.returncode}）：{p.stderr.strip()[:200]}")
    body = p.stdout.strip()
    if not body:
        raise RuntimeError("curl 返回空内容")
    try:
        return json.loads(body)
    except json.JSONDecodeError as e:
        raise RuntimeError(f"返回不是 JSON：{e}；开头是 {body[:120]!r}")


# ── 福彩适配器 ────────────────────────────────────────────────────
def _split_nums(raw, expect=None):
    """把官网的号码字符串拆成整数列表。

    福彩官网三种格式都实测到了：
      双色球/七乐彩  "09,10,13,22,29,32"          逗号分隔
      福彩3D        "185"                        3 位连写（百/十/个位）
      快乐8         "192325...7778"              20 个号连写，每 2 位一组

    所以不能只判断「有没有逗号」。用 expect（该区应选几个号）来反推切法：
      有逗号 → 按逗号切
      无逗号 + expect 已知 → 按 len/expect 定位宽，再按位切
      无逗号 + expect 未知 → 退回每 2 位一组
    """
    s = str(raw or "").strip()
    if not s:
        return []
    if "," in s:
        return [int(x) for x in s.split(",") if x.strip().isdigit()]

    digits = "".join(ch for ch in s if ch.isdigit())
    if not digits:
        return []

    width = 2
    if expect and len(digits) % expect == 0:
        width = len(digits) // expect
    elif len(digits) == 3:
        width = 1

    return [int(digits[i:i + width]) for i in range(0, len(digits), width)]


def _to_int(raw):
    """接口里的数字带千分位逗号（"7,558,337"），转 int，失败返回 None。"""
    s = str(raw or "").replace(",", "").strip()
    if not s:
        return None
    try:
        return int(float(s))
    except ValueError:
        return None


def fetch_cwl(lottery_id, count=100):
    """抓福彩官网。返回统一结构的期次列表。

    除开奖号外，一并存下**中奖注数、单注奖金、本期销售额、奖池**——
    这四项是后面算「期望收益」和「分摊风险」必需的数据：

      sales     本期总销售额 ≈ 参与人数的代理变量
      pool      奖池滚存
      prize     各奖级 {注数, 单注奖金, 该奖级总奖金}
                一等奖注数 = 有多少人和你选了同一组号 → 直接决定分摊
    """
    name = CWL_NAMES[lottery_id]
    url = (f"https://www.cwl.gov.cn/cwl_admin/front/cwlkj/search/kjxx/"
           f"findDrawNotice?name={name}&issueCount={count}")
    d = http_json(url, "https://www.cwl.gov.cn/")
    if d.get("state") != 0:
        raise RuntimeError(f"福彩接口返回 state={d.get('state')} {d.get('message')}")

    out = []
    lot = registry.lottery_by_id(lottery_id)
    zones = lot["zones"]
    for r in d.get("result", []):
        numbers = {}
        if len(zones) == 1:
            # 单区（快乐8）：red 装全部开奖号，按 draw_count 切
            z = zones[0]
            n = z.get("draw_count", z["pick"])
            numbers[z["key"]] = _split_nums(r.get("red"), expect=n)
        elif len(zones) == 2:
            # 双区（双色球/七乐彩）：red 一个区，blue 另一个区
            z0, z1 = zones
            numbers[z0["key"]] = _split_nums(r.get("red"), expect=z0["pick"])
            numbers[z1["key"]] = _split_nums(r.get("blue"), expect=z1["pick"])
        else:
            # 3 区以上（福彩3D）：red 是连写的整串（"185"），
            # 合并所有数字后按总需求定位宽，再顺序分给百/十/个位
            digits = "".join(
                ch for f in (r.get("red"), r.get("blue")) if f
                for ch in str(f) if ch.isdigit()
            )
            total = sum(z.get("draw_count", z["pick"]) for z in zones)
            width = (len(digits) // total
                     if total and len(digits) % total == 0 else 1)
            allnums = [int(digits[i:i + width]) for i in range(0, len(digits), width)]
            cursor = 0
            for z in zones:
                n = z.get("draw_count", z["pick"])
                numbers[z["key"]] = allnums[cursor:cursor + n]
                cursor += n
        date = str(r.get("date", ""))[:10]
        rec = {"issue": str(r.get("code", "")), "date": date, "numbers": numbers}

        # 附加：中奖注数 / 销售额 / 奖池
        #
        # 奖级名统一成中文（"1" → "一等奖"），跟体彩那边口径一致。
        # 福彩的 prizegrades 里 type 是数字编号，跟体彩的 prizeLevel 名字对不上，
        # 统一之后分析层就能按名字引用，不用到处记「福彩的 3 等 = 三等奖」。
        # 快乐8 的 key 本身就是「选n中m」（x10z7），不是数字，原样保留。
        prize = {}
        for g in r.get("prizegrades") or []:
            raw = str(g.get("type") or "")
            if raw.isdigit():
                tier = _CN_TIER.get(raw) or f"{raw}等奖"
            else:
                tier = raw
            cnt = _to_int(g.get("typenum"))
            money = _to_int(g.get("typemoney"))
            if tier and (cnt is not None or money is not None):
                prize[tier] = {"count": cnt, "amount": money}
        if prize:
            rec["prize"] = prize
        sales = _to_int(r.get("sales"))
        if sales is not None:
            rec["sales"] = sales
        pool = _to_int(r.get("poolmoney"))
        if pool is not None:
            rec["pool"] = pool
        out.append(rec)
    return out


# ── 体彩适配器 ────────────────────────────────────────────────────
def _normalize_issue(raw, date):
    """体彩期号是 5 位（"26125" = 2026 年第 125 期），福彩是 7 位（"2026126"）。

    统一成 7 位，方便跨彩种排序和比较。年份从期号前 2 位取，
    取不到就退回用开奖日期的年份。
    """
    s = str(raw or "").strip()
    if not s:
        return ""
    if len(s) == 5:
        yy = s[:2]
        year = f"20{yy}" if yy.isdigit() else str(date)[:4]
        return year + s[2:]
    if len(s) == 7:
        return s
    return s


def fetch_sporttery(lottery_id, page_size=100, max_pages=None):
    """抓体彩官网，自动翻页。

    实测结构：
      value.list[]  每期一条
      lotteryDrawNum    期号（5 位，如 "26125"）
      lotteryDrawResult 号码，空格分隔（"12 13 23 25 29 07 10"）
      lotteryDrawTime   开奖日期
    号码按 registry 里的 zones 依次切分：大乐透 5+2、排列三 1+1+1、七星彩 1×7。

    翻页上限：
      接口 pageSize 实测封顶 100（传 200/500 都只回 100 条）。
      max_pages=None 表示「翻到接口说没有下一页为止」——全量模式。
      大乐透 total=2943 → 30 页，能一直追到 2007 年首期。
      排列五 total=7768 → 78 页，追到 2004-11-14 上市首期。
    """
    game_no = SPORTTERY_GAMENO[lottery_id]
    lot = registry.lottery_by_id(lottery_id)
    out = []
    seen_issues = set()

    page = 1
    while True:
        if max_pages is not None and page > max_pages:
            break
        url = ("https://webapi.sporttery.cn/gateway/lottery/getHistoryPageListV1.qry"
               f"?gameNo={game_no}&provinceId=0&pageSize={page_size}"
               f"&isVerify=1&pageNo={page}")
        d = http_json(url, "https://www.sporttery.cn/")
        v = d.get("value") or {}
        lst = v.get("list") or []
        if not lst:
            break

        for r in lst:
            raw_nums = str(r.get("lotteryDrawResult") or "").split()
            nums = [int(x) for x in raw_nums if x.isdigit()]
            if not nums:
                continue

            # 按 zones 顺序切分，每区取 pick 个号
            numbers = {}
            cursor = 0
            ok = True
            for z in lot["zones"]:
                chunk = nums[cursor:cursor + z["pick"]]
                if len(chunk) < z["pick"]:
                    ok = False
                    break
                numbers[z["key"]] = chunk
                cursor += z["pick"]
            if not ok or cursor != len(nums):
                # 号码个数对不上定义，这一期跳过（校验阶段还会再拦一次）
                continue

            date = str(r.get("lotteryDrawTime") or "")[:10]
            issue = _normalize_issue(r.get("lotteryDrawNum"), date)
            if not issue or issue in seen_issues:
                continue
            seen_issues.add(issue)
            rec = {"issue": issue, "date": date, "numbers": numbers}

            # 附加：中奖注数 / 销售额 / 奖池 / 出球顺序
            prize = {}
            for g in r.get("prizeLevelList") or []:
                tier = str(g.get("prizeLevel") or "")
                cnt = _to_int(g.get("stakeCount"))
                money = _to_int(g.get("stakeAmountFormat") or g.get("stakeAmount"))
                total = _to_int(g.get("totalPrizeamount"))
                if tier and (cnt is not None or money is not None):
                    prize[tier] = {"count": cnt, "amount": money, "total": total}
            if prize:
                rec["prize"] = prize
            sales = _to_int(r.get("totalSaleAmount"))
            if sales is not None:
                rec["sales"] = sales
            pool = _to_int(r.get("poolBalanceAfterdraw"))
            if pool is not None:
                rec["pool"] = pool

            # 出球顺序：lotteryUnsortDrawresult 是摇奖机吐球的原始顺序，
            # lotteryDrawResult 是排序后的。顺序信息能测「第几个出的球有偏」，
            # 排序后就没了，所以单独存一份。
            unsort = str(r.get("lotteryUnsortDrawresult") or "").split()
            if unsort:
                raw_order = [int(x) for x in unsort if x.isdigit()]
                cursor = 0
                order = {}
                for z in lot["zones"]:
                    chunk = raw_order[cursor:cursor + z["pick"]]
                    if len(chunk) == z["pick"]:
                        order[z["key"]] = chunk
                    cursor += z["pick"]
                if order:
                    rec["order"] = order

            out.append(rec)

        # 翻到最后一页就停
        pages = v.get("pages")
        if isinstance(pages, int) and page >= pages:
            break
        page += 1

    if not out:
        raise RuntimeError("体彩接口没有返回可用的开奖记录")
    return out


# ── 校验 ──────────────────────────────────────────────────────────
def verify_draws(lottery_id, draws):
    """逐期校验，返回 (干净列表, 问题列表)。"""
    lot = registry.lottery_by_id(lottery_id)
    seen = set()
    clean = []
    problems = []
    for d in draws:
        issue = d.get("issue")
        if not issue:
            problems.append("有一期没有期号，已丢弃")
            continue
        if issue in seen:
            problems.append(f"期号重复：{issue}")
            continue
        ok, errs = registry.validate_draw(lottery_id, d.get("numbers", {}), d.get("date"))
        if not ok:
            problems.append(f"第 {issue} 期号码不合法：{'；'.join(errs)}")
            continue
        seen.add(issue)
        clean.append(d)
    return clean, problems


# ── 合并 ──────────────────────────────────────────────────────────
def load_existing(lottery_id):
    path = DATA / f"{lottery_id}.json"
    if not path.exists():
        return []
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError:
        return []


def save(lottery_id, draws):
    DATA.mkdir(parents=True, exist_ok=True)
    path = DATA / f"{lottery_id}.json"
    draws = sorted(draws, key=lambda d: d["issue"])
    tmp = path.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(draws, ensure_ascii=False, indent=1), encoding="utf-8")
    tmp.replace(path)


def merge(existing, incoming):
    """按期号合并，新抓的优先（覆盖同期的旧数据）。"""
    by_issue = {d["issue"]: d for d in existing}
    for d in incoming:
        by_issue[d["issue"]] = d
    return sorted(by_issue.values(), key=lambda d: d["issue"])


# ── 主流程 ────────────────────────────────────────────────────────
def update(lottery_id, count=100, verbose=True, full=False):
    """抓一个彩种并增量合并。返回状态 dict。

    count=None 或 full=True 表示全量模式：尽量抓到该源能提供的全部历史。
      福彩：issueCount 实测封顶 2084 期（2013 年至今），传更大也只回这么多。
      体彩：翻页到底，大乐透能追到 2007 年首期（2943 期）。
    """
    lot = registry.lottery_by_id(lottery_id)
    if not lot:
        return {"lottery": lottery_id, "error": "未知彩种"}

    if lottery_id in CWL_NAMES:
        source = "cwl"
    elif lottery_id in SPORTTERY_GAMENO:
        source = "sporttery"
    else:
        # 没有可用数据源，明确说清楚，不编造
        msg = "没有找到可用的数据源（该彩种的接口编号未知）"
        if verbose:
            print(f"  ✗ {lot['name']}：{msg}")
        return {"lottery": lottery_id, "source": "none", "error": msg,
                "kept_existing": len(load_existing(lottery_id))}

    full_mode = full or count is None
    try:
        if source == "cwl":
            incoming = fetch_cwl(lottery_id, 2084 if full_mode else count)
        else:
            # 体彩接口 pageSize 封顶 100，按 count 换算需要翻几页，最少 1 页。
            # 不能固定翻 12 页——那样「每彩种抓 100 期」的设置形同虚设，还白跑请求。
            if full_mode:
                pages = None
            else:
                pages = max(1, -(-int(count) // 100))
            incoming = fetch_sporttery(lottery_id, max_pages=pages)
    except Exception as e:
        msg = f"{type(e).__name__}: {e}"
        if verbose:
            print(f"  ✗ {lot['name']}（{source}）抓取失败：{msg}")
        return {"lottery": lottery_id, "source": source, "error": msg,
                "kept_existing": len(load_existing(lottery_id))}

    clean, problems = verify_draws(lottery_id, incoming)
    existing = load_existing(lottery_id)
    merged = merge(existing, clean)
    save(lottery_id, merged)

    if verbose:
        added = len(merged) - len(existing)
        print(f"  ✓ {lot['name']}（{source}）新增 {added} 期，共 {len(merged)} 期")
        for p in problems[:5]:
            print(f"    ⚠ {p}")
    return {"lottery": lottery_id, "source": source, "total": len(merged),
            "added": len(merged) - len(existing), "problems": problems}


def main():
    ap = argparse.ArgumentParser(description="抓取彩票历史开奖")
    ap.add_argument("lotteries", nargs="*", help="彩种 id，缺省=全部")
    ap.add_argument("--count", type=int, default=100, help="每个彩种抓多少期")
    ap.add_argument("--full", action="store_true",
                    help="全量模式：尽量抓该源能提供的全部历史（福彩上限 2084 期，体彩翻到底）")
    ap.add_argument("--quiet", action="store_true", help="只打摘要（cron 用）")
    args = ap.parse_args()

    targets = args.lotteries or list(registry.LOTTERIES.keys())
    stamp = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    mode = "全量" if args.full else f"每源最多 {args.count} 期"
    print(f"[{stamp}] ▶ 抓取 {len(targets)} 个彩种（{mode}）")
    ok, failed = [], []
    for lid in targets:
        r = update(lid, args.count, verbose=not args.quiet, full=args.full)
        (failed if "error" in r else ok).append(r)

    total_added = sum(r.get("added", 0) for r in ok)
    print(f"[{stamp}] 完成：成功 {len(ok)}，失败 {len(failed)}，新增共 {total_added} 期")
    if failed:
        print("失败的：")
        for r in failed:
            print(f"  - {r['lottery']}: {r['error']}")

    # 退出码给 cron 判断用：
    #   0 = 全部成功（含「本来就没数据源」这种已知情况）
    #   1 = 一个都没抓到（网络/接口整体挂了，值得报警）
    # 部分失败仍返回 0 —— 排列五没数据源是常态，不该天天报错。
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())