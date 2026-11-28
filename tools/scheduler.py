"""定时抓取调度器 —— 跑在 Web 服务进程里，不依赖 cron/systemd

为什么这样做：
  只要把 Web 服务起来，抓取就跟着走。不用 sudo、不用装系统单元、
  不用管 linger。服务活着 = 定时器活着，服务停了也就没有页面可看，逻辑自洽。

设计：
  - 单后台守护线程，按固定间隔（分钟）循环，每次把 8 个彩种增量抓一遍
  - 配置存 data/schedule.json，改完不用重启服务（线程每轮重新读配置）
  - 抓取状态存 data/fetch_state.json，页面随时能查「上次啥时候抓的、抓了多少」
  - 手动「立即抓取」走同一个线程，不并发跑两份（防止同时写同一个 json）
"""
import json
import threading
import time
import traceback
from datetime import datetime, timedelta
from pathlib import Path

LOTTERY = Path(__file__).resolve().parent.parent
DATA = LOTTERY / "data"
CONFIG = DATA / "schedule.json"
STATE = DATA / "fetch_state.json"

DEFAULT_CONFIG = {
    "enabled": True,
    "mode": "daily_at",
    "interval_minutes": 1440,
    "daily_at": "22:10",
    "count": 100,
    "run_on_start": False,
}

_lock = threading.Lock()
_wake = threading.Event()
_started = False
_thread = None


def read_json(path, default):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (FileNotFoundError, json.JSONDecodeError):
        return dict(default)


def write_json(path, obj):
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(obj, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(path)


def load_config():
    cfg = read_json(CONFIG, DEFAULT_CONFIG)
    out = dict(DEFAULT_CONFIG)
    out.update({k: v for k, v in cfg.items() if k in DEFAULT_CONFIG})
    try:
        out["interval_minutes"] = max(1, int(out["interval_minutes"]))
    except (TypeError, ValueError):
        out["interval_minutes"] = DEFAULT_CONFIG["interval_minutes"]
    try:
        out["count"] = max(1, min(500, int(out["count"])))
    except (TypeError, ValueError):
        out["count"] = DEFAULT_CONFIG["count"]
    if out.get("mode") not in ("interval", "daily_at"):
        out["mode"] = DEFAULT_CONFIG["mode"]
    out["daily_at"] = _normalize_hhmm(out.get("daily_at"), DEFAULT_CONFIG["daily_at"])
    out["enabled"] = bool(out["enabled"])
    out["run_on_start"] = bool(out["run_on_start"])
    return out


def _normalize_hhmm(value, fallback):
    """把 "22:10" / "22:1" / "2210" 统一成 "HH:MM"；非法值退回 fallback。"""
    s = str(value or "").strip()
    if ":" in s:
        parts = s.split(":")
    elif s.isdigit() and len(s) in (3, 4):
        parts = [s[:-2], s[-2:]]
    else:
        return fallback
    if len(parts) != 2:
        return fallback
    try:
        h, m = int(parts[0]), int(parts[1])
    except (TypeError, ValueError):
        return fallback
    if not (0 <= h <= 23 and 0 <= m <= 59):
        return fallback
    return f"{h:02d}:{m:02d}"


def save_config(cfg):
    merged = dict(DEFAULT_CONFIG)
    merged.update(cfg)
    write_json(CONFIG, merged)
    _wake.set()
    return load_config()


def load_state():
    return read_json(STATE, {
        "last_run": None,
        "last_status": None,
        "last_summary": None,
        "running": False,
        "next_run": None,
    })


def save_state(state):
    write_json(STATE, state)


def run_once(count=None, trigger="schedule", full=False):
    """跑一轮全彩种抓取。同一时间只允许一个实例在跑。

    trigger: "schedule" 定时触发 / "manual" 页面点「立即抓取」
    full: 全量模式（首次回填或手动补全历史时用）
    """
    if not _lock.acquire(blocking=False):
        return {"ok": False, "error": "上一轮还在跑，本次跳过"}

    state = load_state()
    state["running"] = True
    state["last_trigger"] = trigger
    save_state(state)

    started = datetime.now()
    results = []
    try:
        import fetch
        for lid in fetch.registry.LOTTERIES.keys():
            try:
                r = fetch.update(lid, count or load_config()["count"],
                                 verbose=False, full=full)
                results.append(r)
            except Exception as e:
                results.append({"lottery": lid, "error": f"{type(e).__name__}: {e}"})

        ok = [r for r in results if "error" not in r]
        failed = [r for r in results if "error" in r]
        added = sum(r.get("added", 0) for r in ok)
        summary = {
            "total": len(results),
            "ok": len(ok),
            "failed": len(failed),
            "added": added,
            "failures": [{"lottery": r["lottery"], "error": r["error"]} for r in failed],
            "duration_sec": round((datetime.now() - started).total_seconds(), 1),
        }
        state.update({
            "running": False,
            "last_run": started.strftime("%Y-%m-%d %H:%M:%S"),
            "last_status": "ok" if ok else "failed",
            "last_summary": summary,
        })
        save_state(state)
        return {"ok": True, **summary}
    except Exception as e:
        state.update({
            "running": False,
            "last_run": started.strftime("%Y-%m-%d %H:%M:%S"),
            "last_status": "error",
            "last_summary": {"error": f"{type(e).__name__}: {e}",
                             "trace": traceback.format_exc()[-400:]},
        })
        save_state(state)
        return {"ok": False, "error": f"{type(e).__name__}: {e}"}
    finally:
        _lock.release()


def _next_run_time(cfg, now=None):
    """算出下一次该跑的时刻（epoch 秒）。

    daily_at：今天该时刻还没过就用今天的，过了就用明天的。
    interval：从现在起算 interval_minutes 之后。
    """
    now = now or datetime.now()
    if cfg["mode"] == "daily_at":
        h, m = (int(x) for x in cfg["daily_at"].split(":"))
        target = now.replace(hour=h, minute=m, second=0, microsecond=0)
        if target <= now:
            target += timedelta(days=1)
        return target.timestamp()
    return (now + timedelta(minutes=cfg["interval_minutes"])).timestamp()


def _loop():
    while True:
        cfg = load_config()
        state = load_state()

        if not cfg["enabled"]:
            state["next_run"] = None
            save_state(state)
            _wake.wait(timeout=60)
            _wake.clear()
            continue

        next_at = _next_run_time(cfg)
        state["next_run"] = datetime.fromtimestamp(next_at).strftime("%Y-%m-%d %H:%M:%S")
        save_state(state)

        while True:
            remaining = next_at - time.time()
            if remaining <= 0:
                break
            if _wake.wait(timeout=min(remaining, 60)):
                _wake.clear()
                break

        cfg2 = load_config()
        if not cfg2["enabled"]:
            continue
        if time.time() >= next_at:
            run_once(cfg2["count"], trigger="schedule")


def start(run_on_start=None):
    """在 FastAPI 启动时调用。幂等，重复调用不会起第二个线程。"""
    global _started, _thread
    if _started:
        return
    _started = True
    cfg = load_config()
    if run_on_start is None:
        run_on_start = cfg["run_on_start"]
    _thread = threading.Thread(target=_loop, name="lottery-scheduler", daemon=True)
    _thread.start()
    if run_on_start:
        threading.Thread(target=lambda: run_once(trigger="startup"), daemon=True).start()


def status():
    cfg = load_config()
    st = load_state()
    st["config"] = cfg
    st["thread_alive"] = bool(_thread and _thread.is_alive())
    return st