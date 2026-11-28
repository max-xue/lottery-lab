#!/usr/bin/env python3
"""彩票台 · Web 服务

结构：单页应用（hash 路由）+ 只读 JSON + 少量写接口。

页面：
  #/dashboard  总览     —— 下期开奖、最新一期、今日推荐
  #/draws      数据     —— 历史开奖表、频次/遗漏
  #/generate   选号     —— 按规则生成、存记录
  #/analysis   分析     —— 因子打分排行
  #/backtest   回测     —— 策略 vs 随机基线
  #/picks      记录     —— 我的选号 + 中奖回填
  #/rules      知识     —— 彩种规则速查

数据落在 data/ 下：
  draws/<id>.json   历史开奖（tools/fetch.py 生成）
  picks.json        选号记录（网页写入）

默认只监听 127.0.0.1，不做鉴权——**不要直接暴露到公网**。
需要外部访问请套一层带鉴权的反向代理（或只在本机 / 内网使用）。
"""
import json
import os
import sys
import threading
from datetime import datetime
from pathlib import Path

from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles

ROOT = Path(__file__).resolve().parent.parent
TOOLS_DIR = ROOT / "tools"
DATA = ROOT / "data"
# 页面上提示「怎么抓数据」用的命令行。默认按独立仓库（应用根 = 仓库根）算；
# 嵌在别的仓库里时用 LOTTERY_FETCH_CMD 覆盖成正确的相对路径。
FETCH_CMD = os.environ.get("LOTTERY_FETCH_CMD", "python3 tools/fetch.py")
DRAWS = DATA / "draws"
WEB = Path(__file__).resolve().parent

sys.path.insert(0, str(TOOLS_DIR))
import backtest  # noqa: E402
import era  # noqa: E402
import features  # noqa: E402
import generate  # noqa: E402
import preference  # noqa: E402
import predict  # noqa: E402
import profiles  # noqa: E402
import probe  # noqa: E402
import registry  # noqa: E402
import scheduler  # noqa: E402

PICKS = DATA / "picks.json"

app = FastAPI(title="彩票台")
app.mount("/static", StaticFiles(directory=WEB / "static"), name="static")


@app.middleware("http")
async def _revalidate_assets(request, call_next):
    """首页和静态资源每次都要回源校验。

    StaticFiles 默认只给 ETag/Last-Modified，没有 Cache-Control；
    手机浏览器（尤其 Safari）会按启发式规则长时间直接用本地副本，
    代码更新后页面还跑着旧 JS/CSS。no-cache 仍会带 ETag 协商，
    内容没变就是 304，不会多传流量。
    """
    resp = await call_next(request)
    if request.url.path == "/" or request.url.path.startswith("/static/"):
        resp.headers["Cache-Control"] = "no-cache"
    return resp


@app.on_event("startup")
def _start_scheduler():
    """服务起来就把定时抓取拉起来 —— 不用 cron/systemd。"""
    scheduler.start()

# 写 picks.json 的锁：两个浏览器同时保存会「读-改-写」互相覆盖
_WRITE_LOCK = threading.Lock()


def read_json(path, default):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (FileNotFoundError, json.JSONDecodeError):
        return default


def write_json(path, obj):
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(obj, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(path)


def load_draws(lottery_id):
    return read_json(DRAWS / f"{lottery_id}.json", [])


def _parse_created_at(raw):
    """选号时间；旧记录只有日期时按当天 0 点算，解析不了返回 None。"""
    raw = (raw or "").strip()
    if not raw:
        return None
    for text in (raw.replace(" ", "T"), raw[:10]):
        try:
            dt = datetime.fromisoformat(text)
            return dt.astimezone().replace(tzinfo=None) if dt.tzinfo else dt
        except ValueError:
            continue
    return None


# ── 页面 ──────────────────────────────────────────────────────────
@app.get("/", response_class=FileResponse)
def index():
    return FileResponse(WEB / "static" / "index.html")


@app.get("/api/schedule")
def api_schedule_get():
    """定时抓取的当前状态 + 配置。"""
    return scheduler.status()


@app.post("/api/schedule")
def api_schedule_set(payload: dict):
    """改定时配置：开关、间隔（分钟）、每次抓多少期。

    改完立刻生效，不用重启服务——调度线程每轮都重新读配置。
    """
    allowed = {}
    if "enabled" in payload:
        allowed["enabled"] = bool(payload["enabled"])
    if "mode" in payload:
        if payload["mode"] not in ("interval", "daily_at"):
            raise HTTPException(400, "mode 只能是 interval 或 daily_at")
        allowed["mode"] = payload["mode"]
    if "daily_at" in payload:
        allowed["daily_at"] = str(payload["daily_at"])
    if "interval_minutes" in payload:
        try:
            allowed["interval_minutes"] = int(payload["interval_minutes"])
        except (TypeError, ValueError):
            raise HTTPException(400, "interval_minutes 必须是整数")
    if "count" in payload:
        try:
            allowed["count"] = int(payload["count"])
        except (TypeError, ValueError):
            raise HTTPException(400, "count 必须是整数")
    if "run_on_start" in payload:
        allowed["run_on_start"] = bool(payload["run_on_start"])
    if not allowed:
        raise HTTPException(400, "没有可更新的字段")

    cfg = scheduler.save_config({**scheduler.load_config(), **allowed})
    return {"ok": True, "config": cfg, "status": scheduler.status()}


@app.post("/api/schedule/run")
def api_schedule_run(payload: dict = None):
    """立即抓取一次（异步，不阻塞页面）。

    payload 里 full=true 表示全量回填（首次使用或想补全历史时用）。
    """
    st = scheduler.status()
    if st.get("running"):
        raise HTTPException(409, "已经有一轮在跑了，等它结束")

    full = bool((payload or {}).get("full"))
    threading.Thread(
        target=lambda: scheduler.run_once(trigger="manual", full=full),
        daemon=True,
    ).start()
    msg = "已开始全量回填，可能要几分钟" if full else "已开始抓取，稍后刷新看结果"
    return {"ok": True, "message": msg, "full": full}


@app.get("/api/meta")
def api_meta():
    """页面启动要的一切：彩种清单、可预测性说明、各彩种数据状态。"""
    lots = []
    for lid, lot in registry.LOTTERIES.items():
        draws = load_draws(lid)
        latest = draws[-1] if draws else None
        lots.append({
            "id": lid,
            "name": lot["name"],
            "org": lot["org"],
            "schedule": lot["schedule"],
            "zones": lot["zones"],
            "rule_epochs": registry.rule_epochs(lot),
            "combos": lot["combos"],
            "jackpot": lot["jackpot"],
            "predictability": lot["predictability"],
            "note": lot["note"],
            "fetch_cmd": FETCH_CMD,
            "draw_count": len(draws),
            "latest": latest,
        })
    return {
        "lotteries": lots,
        "predictability_levels": registry.PREDICTABILITY_LEVELS,
    }


@app.get("/api/draws")
def api_draws(lottery: str = "ssq", limit: int = 100):
    """历史开奖 + 统计总览。"""
    if not registry.lottery_by_id(lottery):
        raise HTTPException(404, f"未知彩种：{lottery}")
    draws = load_draws(lottery)
    if not draws:
        return {"lottery": lottery, "draws": [], "stats": None,
                "hint": f"还没有数据，先跑 {FETCH_CMD} {lottery}"}
    recent = draws[-limit:][::-1]
    stats = features.summarize(draws, lottery)
    return {"lottery": lottery, "draws": recent, "total": len(draws), "stats": stats}


@app.get("/api/generate")
def api_generate(lottery: str = "ssq", n: int = 5, sum_min: int = None,
                 sum_max: int = None, odd_max: int = None, run_max: int = None,
                 overlap_max: int = None, use_scores: bool = True):
    """按规则生成号码。"""
    if not registry.lottery_by_id(lottery):
        raise HTTPException(404, f"未知彩种：{lottery}")
    if n < 1 or n > 50:
        raise HTTPException(400, "注数需在 1-50")

    cons = {k: v for k, v in {
        "sum_min": sum_min, "sum_max": sum_max,
        "odd_max": odd_max, "run_max": run_max,
    }.items() if v is not None}

    scores = None
    draws = load_draws(lottery)
    if use_scores and draws:
        lot = registry.lottery_by_id(lottery)
        scores = {}
        for z in lot["zones"]:
            if z["unique"]:
                scores[z["key"]] = features.build_scores(draws, z["key"], lottery)

    if overlap_max is None and n > 1:
        lot = registry.lottery_by_id(lottery)
        main = lot["zones"][0]
        overlap_max = max(0, main["pick"] - 1)

    tickets, tries = generate.gen_batch(lottery, n, cons, scores=scores,
                                        overlap_max=overlap_max)
    out = []
    for t in tickets:
        ok, errs = registry.validate_ticket(lottery, t)
        out.append({
            "numbers": t,
            "text": generate.format_ticket(lottery, t),
            "tags": generate.describe_constraints(lottery, t, cons),
            "valid": ok,
            "errors": errs,
        })
    return {"lottery": lottery, "tickets": out, "tries": tries,
            "used_scores": bool(scores), "draw_count": len(draws)}


@app.get("/api/analysis")
def api_analysis(lottery: str = "ssq"):
    """因子打分排行。"""
    if not registry.lottery_by_id(lottery):
        raise HTTPException(404, f"未知彩种：{lottery}")
    draws = load_draws(lottery)
    if not draws:
        return {"lottery": lottery, "zones": {}, "hint": "还没有数据"}
    lot = registry.lottery_by_id(lottery)
    out = {}
    for z in lot["zones"]:
        if not z["unique"]:
            continue
        scores = features.build_scores(draws, z["key"], lottery)
        freq = features.compute_freq(draws, z["key"], lottery)
        gap = features.compute_gap(draws, z["key"], lottery)
        rows = [
            {"num": num, "score": scores[num], "z": freq[num]["z"],
             "count": freq[num]["count"], "gap": gap[num]["gap"],
             "gap_pct": gap[num]["gap_pct"]}
            for num in sorted(scores)
        ]
        out[z["key"]] = {"label": z["label"], "rows": rows}
    return {"lottery": lottery, "zones": out, "draw_count": len(draws)}


@app.get("/api/backtest")
def api_backtest(lottery: str = "ssq", warmup: int = 100, n: int = 1):
    """策略 vs 随机基线。"""
    if not registry.lottery_by_id(lottery):
        raise HTTPException(404, f"未知彩种：{lottery}")
    draws = load_draws(lottery)
    if not draws:
        return {"lottery": lottery, "hint": "还没有数据"}
    if len(draws) <= warmup + 10:
        return {"lottery": lottery,
                "hint": f"数据只有 {len(draws)} 期，warmup 需小于 {len(draws)-10}"}
    out = {"lottery": lottery, "total": len(draws), "warmup": warmup}
    for strat in ("freq", "random"):
        r = backtest.backtest(draws, lottery, strat, n, warmup)
        r["judgement"] = backtest.judge(r)
        out[strat] = r
    return out


@app.get("/api/probe")
def api_probe(lottery: str = "p3", k: int = 4):
    """信号探针：这个彩种的历史里到底有没有超出随机波动的结构。

    和 /api/backtest 的区别：
      /api/probe    查「数据里有没有信号」——卡方、转移、位间、样本外兑现
      /api/backtest 查「策略能不能把信号换成命中」——滚动回测 + 随机基线

    先 probe 后 backtest。probe 都查不出信号，就别调策略，
    否则调出来的「优势」只是过拟合噪声。
    """
    if not registry.lottery_by_id(lottery):
        raise HTTPException(404, f"未知彩种：{lottery}")
    if k < 2 or k > 10:
        raise HTTPException(400, "k 折需在 2-10")
    return probe.analyze(lottery, k_folds=k)


@app.get("/api/era")
def api_era(lottery: str = "dlt", reps: int = 16):
    """世代偏差扫描：现在这台摇奖机有没有偏。

    返回里最该看的是每个区的「当前」判定——
    历史上检出过偏差，不等于现在还有。
    """
    if not registry.lottery_by_id(lottery):
        raise HTTPException(404, f"未知彩种：{lottery}")
    reps = max(4, min(reps, 60))
    return era.analyze(lottery, reps=reps)


@app.get("/api/preference")
def api_preference(lottery: str = "dlt"):
    """人群选号偏好模型 + 它的滚动回测。

    这是彩票台里唯一一条「能提高期望收益」的线索：
    不是提高中奖概率，而是降低中奖后的分摊。
    """
    if not registry.lottery_by_id(lottery):
        raise HTTPException(404, f"未知彩种：{lottery}")
    draws = load_draws(lottery)
    if not draws:
        return {"lottery": lottery, "hint": "还没有数据"}
    if not profiles.supported(lottery):
        return {"lottery": lottery,
                "hint": profiles.SKIP_REASONS.get(lottery, "这个彩种没有偏好模型")}
    params = preference.fit(draws, lottery)
    if params.get("error"):
        return {"lottery": lottery, "hint": params["error"]}
    bt = backtest.backtest_split(draws, lottery, refit_every=150, warmup=900)
    ev = preference.evaluate(params)
    return {
        "lottery": lottery,
        "name": params["profile"]["name"],
        "n": params["n"],
        "dispersion": round(params["dispersion"], 2),
        "response_tier": params["profile"]["response_tier"],
        "target_tier": params["profile"]["target_tier"],
        "features": [s for s in preference.significance(params) if s["feature"] != "截距"],
        "out_of_sample": {
            "scheme": ev.get("scheme"),
            "spearman": ev.get("spearman"),
            "cold_mean": round(ev.get("cold_mean", 0), 4),
            "hot_mean": round(ev.get("hot_mean", 0), 4),
            "split_ratio": round(ev.get("split_ratio", 0), 4),
        },
        "backtest": bt,
    }


@app.get("/api/predict")
def api_predict(lottery: str = "dlt", n: int = 3, seed: int = None,
                candidates: int = 4000):
    """出号：偏差信号（若有）+ 人群偏好（已验证）。"""
    if not registry.lottery_by_id(lottery):
        raise HTTPException(404, f"未知彩种：{lottery}")
    if not profiles.supported(lottery):
        return {"lottery": lottery,
                "hint": profiles.SKIP_REASONS.get(lottery, "这个彩种没有偏好模型")}
    if n < 1 or n > 20:
        raise HTTPException(400, "注数需在 1-20")
    built = predict.build(lottery)
    if "error" in built:
        return {"lottery": lottery, "hint": built["error"]}
    res = predict.generate(built, n_tickets=n, n_candidates=candidates, seed=seed)
    if "error" in res:
        return {"lottery": lottery, "hint": res["error"]}
    # 把验证过的分摊倍数一并带上，页面要能对照「模型说的」和「回测验过的」
    draws = load_draws(lottery)
    res["validated"] = backtest.backtest_split(draws, lottery, refit_every=150,
                                                warmup=900)
    return res


@app.get("/api/picks")
def api_picks():
    """我的选号 + 中奖比对。

    每注的「正式比对期」是它加入之后的第一期开奖——同一注号只能对一次开奖，
    拿最新一期反复算，会让旧注看起来一直在中奖。

    还没开奖的注一律 status=pending、check=None，页面只显示「待开奖」。
    以前的判断只比日期：开奖当天 21:30 开完奖、23:00 才加入的号，
    也会被算进当天那一期，等于拿已经开完的号去比还没投的注。
    现在按「加入时刻 vs 开奖时刻」比，加入后真正能赶上的那一期才算数。
    """
    picks = read_json(PICKS, [])
    draws_by_lot = {}
    out = []
    for rec in picks:
        lid = rec.get("lottery")
        if lid not in draws_by_lot:
            draws_by_lot[lid] = load_draws(lid)
        draws = draws_by_lot[lid]

        created_dt = _parse_created_at(rec.get("created_at"))
        hh, mm = registry.draw_time(lid)
        target = None
        for d in draws:
            date = d.get("date") or ""
            if not date:
                continue
            try:
                draw_dt = datetime.fromisoformat(f"{date}T{hh:02d}:{mm:02d}:00")
            except ValueError:
                continue
            if created_dt is None or draw_dt > created_dt:
                target = d
                break

        item = dict(rec)
        if target is None:
            item["status"] = "pending"
            item["check"] = None
        else:
            item["status"] = "drawn"
            item["check"] = registry.check_ticket(
                lid, rec.get("numbers") or {}, target)
        out.append(item)

    won = sum(1 for p in out if p.get("status") == "drawn"
              and p.get("check") and p["check"]["won"])
    pending = sum(1 for p in out if p["status"] == "pending")
    return {
        "picks": out,
        "summary": {"total": len(out), "won": won, "pending": pending},
    }


@app.post("/api/picks")
def api_picks_add(payload: dict):
    """存一条选号记录。"""
    lottery = payload.get("lottery")
    ticket = payload.get("numbers")
    if not registry.lottery_by_id(lottery):
        raise HTTPException(400, f"未知彩种：{lottery}")
    ok, errs = registry.validate_ticket(lottery, ticket)
    if not ok:
        raise HTTPException(400, f"号码不合法：{'；'.join(errs)}")
    rec = {
        "id": datetime.now().strftime("%Y%m%d%H%M%S%f"),
        "lottery": lottery,
        "numbers": ticket,
        "text": generate.format_ticket(lottery, ticket),
        "created_at": datetime.now().isoformat(timespec="seconds"),
        "source": payload.get("source"),
        "target_issue": payload.get("target_issue"),
        "actual": payload.get("actual"),
        "hit": payload.get("hit"),
    }
    with _WRITE_LOCK:
        picks = read_json(PICKS, [])
        picks.append(rec)
        write_json(PICKS, picks)
    return {"ok": True, "record": rec}


@app.delete("/api/picks/{pick_id}")
def api_picks_delete(pick_id: str):
    with _WRITE_LOCK:
        picks = read_json(PICKS, [])
        left = [p for p in picks if p.get("id") != pick_id]
        if len(left) == len(picks):
            raise HTTPException(404, "没有这条记录")
        write_json(PICKS, left)
    return {"ok": True}