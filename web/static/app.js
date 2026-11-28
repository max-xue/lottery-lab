
/* 彩票台 · 前端（原生 JS，hash 路由，无框架）
 *
 * 结构：
 *   菜单只写在 MENU 一处，桌面端渲染成左侧树，手机端渲染成底部一级 tab。
 *   每个页面一个 render 函数，从 /api/* 取 JSON 渲染。
 */

const MENU = [
  { group: "总览", items: [
    { id: "dashboard", label: "总览", hash: "#/dashboard" },
  ]},
  { group: "数据", items: [
    { id: "draws", label: "历史开奖", hash: "#/draws" },
    { id: "schedule", label: "定时抓取", hash: "#/schedule" },
  ]},
  { group: "选号", items: [
    { id: "predict", label: "预测出号", hash: "#/predict" },
    { id: "generate", label: "生成号码", hash: "#/generate" },
    { id: "analysis", label: "因子分析", hash: "#/analysis" },
    { id: "backtest", label: "回测", hash: "#/backtest" },
    { id: "probe", label: "信号探针", hash: "#/probe" },
  ]},
  { group: "记录", items: [
    { id: "picks", label: "我的选号", hash: "#/picks" },
  ]},
  { group: "知识", items: [
    { id: "rules", label: "彩种规则", hash: "#/rules" },
  ]},
];

let META = null;
let CURRENT_LOTTERY = localStorage.getItem("lottery.current") || "ssq";

/* ── 工具 ─────────────────────────────────────────────── */
async function api(path) {
  const r = await fetch(path);
  if (!r.ok) throw new Error((await r.json()).detail || r.statusText);
  return r.json();
}

function el(tag, attrs, ...kids) {
  const e = document.createElement(tag);
  if (attrs) for (const [k, v] of Object.entries(attrs)) {
    if (k === "class") e.className = v;
    else if (k === "html") e.innerHTML = v;
    else if (k.startsWith("on")) e.addEventListener(k.slice(2), v);
    else e.setAttribute(k, v);
  }
  for (const kid of kids.flat()) {
    if (kid == null) continue;
    e.append(kid.nodeType ? kid : document.createTextNode(String(kid)));
  }
  return e;
}

function setLottery(id) {
  CURRENT_LOTTERY = id;
  localStorage.setItem("lottery.current", id);
  route();
}

function lotById(id) {
  return (META && META.lotteries ? META.lotteries : []).find(l => l.id === id);
}

/* 加入自选：三个页面共用这一个入口，失败要把按钮还原，不能一直转圈。 */
async function addPick(lottery, numbers, btn, source) {
  const label = btn ? btn.textContent : "";
  if (btn) { btn.disabled = true; btn.textContent = "保存中…"; }
  try {
    const r = await fetch("/api/picks", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ lottery, numbers, source }),
    });
    if (!r.ok) throw new Error((await r.json()).detail || r.statusText);
    if (btn) btn.textContent = "✓ 已加入自选";
    return true;
  } catch (e) {
    if (btn) { btn.disabled = false; btn.textContent = label; }
    alert("加入自选失败：" + (e.message || e));
    return false;
  }
}

function lotterySelect(onChange) {
  const sel = el("select", { class: "select", onchange: e => onChange(e.target.value) });
  for (const l of (META && META.lotteries ? META.lotteries : [])) {
    const o = el("option", { value: l.id }, `${l.name}（${l.org}）`);
    if (l.id === CURRENT_LOTTERY) o.selected = true;
    sel.append(o);
  }
  return sel;
}

/* ── 菜单渲染 ─────────────────────────────────────────── */
function renderMenu() {
  const nav = document.getElementById("nav");
  nav.innerHTML = "";
  for (const g of MENU) {
    const box = el("div", { class: "navgroup" });
    box.append(el("div", { class: "navgroup__title" }, g.group));
    for (const it of g.items) {
      box.append(el("a", { class: "navitem", href: it.hash, "data-id": it.id }, it.label));
    }
    nav.append(box);
  }
  const tabs = document.getElementById("nav-tabs");
  tabs.innerHTML = "";
  for (const g of MENU) {
    tabs.append(el("a", { class: "navtab", href: g.items[0].hash, "data-group": g.group }, g.group));
  }
  placeTools();
  highlightMenu();
}

/* 主题按钮桌面端浮在右上角；手机端顶部被二级菜单占着，
 * 挪进底栏最右边，否则会盖住「信号探针」这类 chip。 */
function placeTools() {
  const tools = document.getElementById("sidebar-tools");
  const narrow = window.matchMedia("(max-width: 720px)").matches;
  const host = narrow
    ? document.getElementById("nav-tabs")
    : document.querySelector(".viz-root");
  if (tools && host && tools.parentElement !== host) host.append(tools);
}

/* 当前 hash 属于哪个一级分组；找不到就落到第一组。 */
function currentGroup(hash) {
  return MENU.find(g => g.items.some(it => it.hash === hash)) || MENU[0];
}

/* 手机端顶部二级菜单：只列当前分组下的页面。
 * 底部 tab 只放一级分组，不铺这层的话「生成号码」「回测」这些二级页在手机上点不到。 */
function renderSubbar() {
  const bar = document.getElementById("nav-sub");
  if (!bar) return;
  const hash = location.hash || "#/dashboard";
  const grp = currentGroup(hash);
  bar.innerHTML = "";
  for (const it of grp.items) {
    const a = el("a", { class: "subchip", href: it.hash }, it.label);
    if (it.hash === hash) a.setAttribute("aria-current", "page");
    bar.append(a);
  }
  document.querySelectorAll(".navtab").forEach(a => {
    if (a.getAttribute("data-group") === grp.group) a.setAttribute("aria-current", "page");
    else a.removeAttribute("aria-current");
  });
}

function highlightMenu() {
  const hash = location.hash || "#/dashboard";
  document.querySelectorAll(".navitem").forEach(a => {
    const on = a.getAttribute("href") === hash;
    a.classList.toggle("is-active", on);
  });
  renderSubbar();
}

/* ── 页面：总览 ───────────────────────────────────────── */
async function viewDashboard() {
  const lot = lotById(CURRENT_LOTTERY);
  const view = document.getElementById("view");
  view.innerHTML = "";
  view.append(
    el("div", { class: "pagehead" },
      el("h1", null, "总览"),
      el("div", { class: "row" }, el("span", { class: "muted" }, "当前彩种 "), lotterySelect(setLottery)),
    ),
  );

  if (!lot) return;
  if (lot.draw_count === 0) {
    view.append(el("div", { class: "card warn" },
      el("h3", null, `${lot.name} 还没有历史数据`),
      el("p", null, "先在终端跑："),
      el("pre", null, `python3 tools/fetch.py ${lot.id} --count 300`),
    ));
    return;
  }

  const latest = lot.latest;
  const nums = latest.numbers;
  const zoneText = lot.zones.map(z =>
    `${z.label} ${(nums[z.key] || []).map(n => String(n).padStart(String(z.max).length, "0")).join(" ")}`
  ).join("  |  ");

  const level = META.predictability_levels[lot.predictability] || { label: lot.predictability, hint: "" };

  view.append(
    el("div", { class: "grid" },
      el("div", { class: "card" },
        el("h3", null, "最新一期"),
        el("div", { class: "big" }, `第 ${latest.issue} 期`),
        el("div", { class: "numbers" }, zoneText),
        el("div", { class: "muted" }, latest.date),
      ),
      el("div", { class: "card" },
        el("h3", null, "下期开奖"),
        el("div", { class: "muted" }, lot.schedule),
        el("div", { class: "kv" }, el("span", null, "头奖概率"), el("b", null, lot.jackpot)),
        el("div", { class: "kv" }, el("span", null, "组合总数"), el("b", null, lot.combos.toLocaleString())),
      ),
      el("div", { class: "card" },
        el("h3", null, "数据量"),
        el("div", { class: "kv" }, el("span", null, "历史期数"), el("b", null, lot.draw_count)),
        el("div", { class: "kv" }, el("span", null, "可预测性"), el("b", null, level.label)),
        el("p", { class: "muted small" }, level.hint),
      ),
    ));

  const gen = await api(`/api/generate?lottery=${CURRENT_LOTTERY}&n=3`);
  view.append(el("div", { class: "card" },
    el("h3", null, "今日推荐（规则生成）"),
    el("div", { class: "muted small" }, "按统计因子加权生成，附理由标签。不提高中奖率。"),
    el("div", { class: "tickets" },
      gen.tickets.map(t => {
        const btn = el("button", { class: "btn small pickbtn" }, "加入自选");
        btn.addEventListener("click", () => addPick(CURRENT_LOTTERY, t.numbers, btn, "dashboard"));
        return el("div", { class: "ticket ticket--row" },
          el("div", { class: "ticket__main" },
            el("div", { class: "ticket__num" }, t.text),
            el("div", { class: "tags" }, t.tags.map(x => el("span", { class: "tag" }, x))),
          ),
          btn,
        );
      }),
    )));
}

/* ── 页面：历史开奖 ───────────────────────────────────── */
async function viewDraws() {
  const view = document.getElementById("view");
  view.innerHTML = "";
  view.append(
    el("div", { class: "pagehead" },
      el("h1", null, "历史开奖"),
      el("div", { class: "row" }, el("span", { class: "muted" }, "彩种 "), lotterySelect(setLottery)),
    ));

  const d = await api(`/api/draws?lottery=${CURRENT_LOTTERY}&limit=100`);
  if (!d.draws.length) {
    view.append(el("div", { class: "card warn" }, el("p", null, d.hint)));
    return;
  }
  const lot = lotById(CURRENT_LOTTERY);

  view.append(el("div", { class: "card" },
    el("h3", null, `共 ${d.total} 期，显示最近 ${d.draws.length} 期`),
    el("div", { class: "tablewrap" },
      el("table", { class: "table" },
        el("thead", null, el("tr", null,
          el("th", null, "期号"), el("th", null, "日期"),
          lot.zones.map(z => el("th", null, z.label))
        )),
        el("tbody", null, d.draws.map(row => el("tr", null,
          el("td", null, row.issue),
          el("td", null, row.date),
          lot.zones.map(z => el("td", { class: "num" },
            (row.numbers[z.key] || []).map(n => String(n).padStart(String(z.max).length, "0")).join(" ")
          ))
        )))
      ))));

  // 频次热力
  if (d.stats) {
    for (const [zk, zs] of Object.entries(d.stats.zones)) {
      const maxCount = Math.max(...zs.numbers.map(n => n.count), 1);
      view.append(el("div", { class: "card" },
        el("h3", null, `${zs.label} 出现频次`),
        el("div", { class: "muted small" }, "颜色越深出现越多。频次高低不代表下期概率——球没有记忆。"),
        el("div", { class: "heat" },
          zs.numbers.map(n => el("div", {
            class: "heat__cell",
            style: `--i:${(n.count / maxCount) * 100}%`,
            title: `${n.num}：${n.count} 次，z=${n.z}，遗漏 ${n.gap} 期`,
          }, el("span", null, n.num), el("small", null, n.count)),
        ))));
    }
  }
}

/* ── 页面：生成号码 ───────────────────────────────────── */
async function viewGenerate() {
  const view = document.getElementById("view");
  view.innerHTML = "";
  const lot = lotById(CURRENT_LOTTERY);
  const out = el("div", { class: "tickets" });

  const sumMin = el("input", { class: "input", type: "number", placeholder: "和值下限" });
  const sumMax = el("input", { class: "input", type: "number", placeholder: "和值上限" });
  const oddMax = el("input", { class: "input", type: "number", placeholder: "奇数个数上限" });
  const runMax = el("input", { class: "input", type: "number", placeholder: "最长连号上限" });
  const overlap = el("input", { class: "input", type: "number", placeholder: "注间最大重合" });
  const numIn = el("input", { class: "input", type: "number", value: "5", min: "1", max: "50" });

  async function run() {
    const q = new URLSearchParams({ lottery: CURRENT_LOTTERY, n: numIn.value || "5" });
    if (sumMin.value) q.set("sum_min", sumMin.value);
    if (sumMax.value) q.set("sum_max", sumMax.value);
    if (oddMax.value) q.set("odd_max", oddMax.value);
    if (runMax.value) q.set("run_max", runMax.value);
    if (overlap.value) q.set("overlap_max", overlap.value);
    const g = await api(`/api/generate?${q}`);
    out.innerHTML = "";
    for (const t of g.tickets) {
      const save = el("button", { class: "btn small" }, "加入自选");
      save.addEventListener("click", () => addPick(CURRENT_LOTTERY, t.numbers, save, "generate"));
      out.append(el("div", { class: "ticket" },
        el("div", { class: "ticket__num" }, t.text),
        el("div", { class: "tags" }, t.tags.map(x => el("span", { class: "tag" }, x))),
        el("div", { class: "row" }, save),
      ));
    }
    out.append(el("div", { class: "muted small" },
      `尝试 ${g.tries} 次 · ${g.used_scores ? "已用统计因子加权" : "纯随机"} · 历史 ${g.draw_count} 期`));
  }

  const isNumeric = lot && lot.zones.every(z => !z.unique);
  view.append(
    el("div", { class: "pagehead" },
      el("h1", null, "生成号码"),
      el("div", { class: "row" }, el("span", { class: "muted" }, "彩种 "), lotterySelect(setLottery)),
    ),
    el("div", { class: "card" },
      el("h3", null, "参数"),
      el("div", { class: "formrow" }, el("label", null, "注数"), numIn),
      isNumeric
        ? el("p", { class: "muted small" }, "数字型彩种没有和值/奇偶/连号约束。")
        : el("div", { class: "formrow" }, sumMin, sumMax, oddMax, runMax, overlap),
      el("div", { class: "row" },
        el("button", { class: "btn", onclick: run }, "生成"),
        el("span", { class: "muted small" }, "约束只改变选号分布，不改变中奖概率"),
      ),
    ),
    out,
  );
  run();
}

/* ── 页面：因子分析 ───────────────────────────────────── */
async function viewAnalysis() {
  const view = document.getElementById("view");
  view.innerHTML = "";
  view.append(
    el("div", { class: "pagehead" },
      el("h1", null, "因子分析"),
      el("div", { class: "row" }, el("span", { class: "muted" }, "彩种 "), lotterySelect(setLottery)),
    ));
  const a = await api(`/api/analysis?lottery=${CURRENT_LOTTERY}`);
  if (a.hint) { view.append(el("div", { class: "card warn" }, el("p", null, a.hint))); return; }

  view.append(el("div", { class: "card" },
    el("p", { class: "muted small" },
      "分数 = 频次 z-score × 权重 + 遗漏百分位 × 权重。这是「当前统计画像」，不是概率预测。" +
      "它到底有没有用，看回测页。")));

  for (const [zk, zs] of Object.entries(a.zones)) {
    const sorted = [...zs.rows].sort((x, y) => y.score - x.score);
    view.append(el("div", { class: "card" },
      el("h3", null, `${zs.label} 打分排行`),
      el("div", { class: "tablewrap" },
        el("table", { class: "table" },
          el("thead", null,
            el("tr", null,
              el("th", null, "号码"), el("th", null, "分数"),
              el("th", null, "频次 z"), el("th", null, "出现"), el("th", null, "遗漏")
            )
          ),
          el("tbody", null,
            sorted.map(r => el("tr", null,
              el("td", { class: "num" }, r.num),
              el("td", { class: "num" }, r.score.toFixed(2)),
              el("td", { class: "num" }, r.z),
              el("td", { class: "num" }, r.count),
              el("td", { class: "num" }, `${r.gap}${r.gap_pct != null ? ` (${r.gap_pct}%)` : ""}`)
            ))
          )
        )
      )
    ));
  }
}

/* ── 页面：回测 ───────────────────────────────────────── */
async function viewBacktest() {
  const view = document.getElementById("view");
  view.innerHTML = "";
  view.append(
    el("div", { class: "pagehead" },
      el("h1", null, "回测"),
      el("div", { class: "row" }, el("span", { class: "muted" }, "彩种 "), lotterySelect(setLottery)),
    ));

  const warm = el("input", { class: "input", type: "number", value: "100" });
  const btn = el("button", { class: "btn" }, "跑回测");
  const out = el("div");
  btn.addEventListener("click", async () => {
    out.innerHTML = "计算中…";
    const r = await api(`/api/backtest?lottery=${CURRENT_LOTTERY}&warmup=${warm.value}`);
    out.innerHTML = "";
    if (r.hint) { out.append(el("div", { class: "card warn" }, el("p", null, r.hint))); return; }
    out.append(el("div", { class: "card" },
      el("p", { class: "muted small" },
        `共 ${r.total} 期，前 ${r.warmup} 期只用来建统计，之后逐期滚动评估。`),
      el("div", { class: "grid2" },
        ["freq", "random"].map(k => el("div", { class: "card sub" },
          el("h3", null, k === "freq" ? "统计因子策略" : "纯随机基线"),
          el("div", { class: "kv" }, el("span", null, "平均命中"), el("b", null, r[k].mean_hits)),
          el("div", { class: "kv" }, el("span", null, "理论期望"), el("b", null, r[k].expected_hits)),
          el("div", { class: "kv" }, el("span", null, "评估期数"), el("b", null, r[k].evaluated_draws)),
          el("p", { class: "judge" }, r[k].judgement),
        )),
      )));
  });

  view.append(el("div", { class: "card" },
    el("h3", null, "滚动回测"),
    el("p", { class: "muted small" },
      "第 t 期只用 t 期之前的数据生成，对比真实开奖。策略均值落在理论期望的 95% 置信区间内 = 与随机无显著差异，这是预期结果。"),
    el("div", { class: "formrow" }, el("label", null, "warmup"), warm, btn),
  ), out);
  btn.click();
}

/* ── 页面：信号探针 ───────────────────────────────────── */
async function viewProbe() {
  const view = document.getElementById("view");
  view.innerHTML = "";
  view.append(
    el("div", { class: "pagehead" },
      el("h1", null, "信号探针"),
      el("div", { class: "row" }, el("span", { class: "muted" }, "彩种 "), lotterySelect(setLottery)),
    ));

  const kIn = el("input", { class: "input", type: "number", value: "4", min: "2", max: "10" });
  const btn = el("button", { class: "btn" }, "跑检验");
  const out = el("div");

  btn.addEventListener("click", async () => {
    out.innerHTML = "检验中…（样本越大越慢）";
    let r;
    try {
      r = await api(`/api/probe?lottery=${CURRENT_LOTTERY}&k=${kIn.value}`);
    } catch (e) {
      out.innerHTML = "";
      out.append(el("div", { class: "card warn" }, el("p", null, "检验失败：" + (e.message || e))));
      return;
    }
    out.innerHTML = "";

    if (r.error) {
      out.append(el("div", { class: "card warn" }, el("p", null, r.error)));
      return;
    }

    if (!r.supported) {
      out.append(
        el("div", { class: "card warn" },
          el("h3", null, `${r.name} 不适用单位置探针`),
          el("p", null, r.reason)),
        el("div", { class: "card" },
          el("h3", null, "统计功效"),
          el("p", { class: "muted small" },
            `样本 ${r.n} 期。功效 = 在 80% 把握下能检出的最小相对偏差，数值越小越有检测能力。`),
          el("div", { class: "tablewrap" },
            el("table", { class: "table" },
              el("thead", null, el("tr", null,
                el("th", null, "区"), el("th", null, "池大小"),
                el("th", null, "每号期望次数"), el("th", null, "最小可检偏差"))),
              el("tbody", null, r.power.map(p => el("tr", null,
                el("td", null, p.zone),
                el("td", null, p.pool),
                el("td", null, p.expected),
                el("td", null, p.min_bias + "%")))
              )))
        ));
      return;
    }

    const verdictCard = el("div", { class: r.findings.length ? "card warn" : "card" },
      el("h3", null, r.findings.length ? "⚠ 有显著项" : "✓ 无可用信号"),
      el("p", null, r.verdict),
      el("p", { class: "muted small" },
        `${r.name}，${r.n} 期（${r.first.date} → ${r.last.date}）。`
        + `共 ${r.n_tests} 项检验，Bonferroni 校正阈值 alpha = ${r.alpha_bonf}。`),
      el("p", { class: "muted small" },
        `功效参考：每号期望 ${r.power[0].expected} 次，`
        + `80% 功效只能检出 ≥${r.min_bias}% 的相对偏差。机械摇奖的真实偏差通常远小于这个量级。`)
    );
    out.append(verdictCard);

    const rows = r.tests.map(t => el("tr", { class: t.flag ? "is-flag" : "" },
      el("td", null, t.test),
      el("td", null, t.label),
      el("td", null, t.n),
      el("td", null, t.df == null ? "-" : t.df),
      el("td", null, t.chi2 == null ? "-" : t.chi2),
      el("td", null, t.p == null ? "-" : t.p),
      el("td", null, t.flag ? "★" : ""),
      el("td", { class: "muted small" }, t.note)
    ));

    out.append(el("div", { class: "card" },
      el("h3", null, "检验明细"),
      el("p", { class: "muted small" },
        "uniform 分布均匀 · transition 上期影响 · repeat 相邻重复 · autocorr 自相关 · "
        + "pair 同期相关 · digit_sum 和值 · homogeneity 前后段一致 · oos_predict 样本外兑现 · kfold 多折兑现"),
      el("div", { class: "tablewrap" },
        el("table", { class: "table" },
          el("thead", null, el("tr", null,
            el("th", null, "检验"), el("th", null, "位置"), el("th", null, "n"),
            el("th", null, "df"), el("th", null, "chi2"), el("th", null, "p值"),
            el("th", null, "显著"), el("th", null, "说明"))),
          el("tbody", null, rows))
      )));

    if (r.kfolds.length) {
      out.append(el("div", { class: "card" },
        el("h3", null, "位间兑现检验（多折交叉）"),
        el("p", { class: "muted small" },
          "全样本显著不等于可预测。每一折用其余样本估条件分布，在留出段上兑现，"
          + "命中率对比 1/池大小 基线。各折方向一致才算真结构。"),
        el("div", { class: "tablewrap" },
          el("table", { class: "table" },
            el("thead", null, el("tr", null,
              el("th", null, "位置对"), el("th", null, "命中率"),
              el("th", null, "基线"), el("th", null, "z"), el("th", null, "各折"))),
            el("tbody", null, r.kfolds.map(k => el("tr", { class: k.flag ? "is-flag" : "" },
              el("td", null, k.label),
              el("td", null, k.hit_rate),
              el("td", null, k.baseline),
              el("td", null, k.z),
              el("td", { class: "muted small" }, k.folds.join(" / ")))
            )))
        )));
    }

    out.append(el("div", { class: "card" },
      el("h3", null, "探索性检验（不计入校正）"),
      el("p", { class: "muted small" },
        `${r.whole.label}：chi2 = ${r.whole.chi2}，p = ${r.whole.p}，`
        + `每格期望 ${r.whole.expected_per_cell} 次（不足 5，结论仅供参考）。`)));
  });

  view.append(el("div", { class: "card" },
    el("h3", null, "历史里到底有没有信号"),
    el("p", { class: "muted small" },
      "探针查的是「数据里有没有超出随机波动的结构」，不是「怎么选号能中」。"
      + "先 probe 后 backtest：探针都查不出信号，调策略只会调出过拟合噪声。"),
    el("div", { class: "formrow" }, el("label", null, "折数 k"), kIn, btn),
  ), out);
  btn.click();
}

/* 号码球：把一注/一期号码渲染成一排可换行的小方块。
 * picked 传另一注的号码时，重合的球高亮——未中奖也能一眼看出差哪几个。 */
function numberBalls(lot, numbers, picked) {
  const zones = lot ? lot.zones : Object.keys(numbers || {}).map(k => ({ key: k, max: 99 }));
  const out = [];
  zones.forEach((z, i) => {
    if (i > 0) out.push(el("span", { class: "ballsep" }, "|"));
    const arr = ((numbers || {})[z.key] || []).slice().sort((a, b) => a - b);
    const ref = picked ? new Set(picked[z.key] || []) : null;
    const width = String(z.max).length;
    for (const n of arr) {
      out.push(el("span", {
        class: "ball" + (ref && ref.has(n) ? " ball--hit" : ""),
      }, String(n).padStart(width, "0")));
    }
  });
  return out;
}

/* ── 页面：我的选号 ───────────────────────────────────── */
async function viewPicks() {
  const view = document.getElementById("view");
  view.innerHTML = "";
  view.append(el("div", { class: "pagehead" }, el("h1", null, "我的选号")));

  const p = await api("/api/picks");
  if (!p.picks.length) {
    view.append(el("div", { class: "card" },
      el("p", { class: "muted" }, "还没有自选号码。去「总览」今日推荐、「预测出号」或「生成号码」页点「加入自选」。")));
    return;
  }

  const s = p.summary || {};
  view.append(el("div", { class: "card" },
    el("h3", null, "总览"),
    el("div", { class: "kv" }, el("span", null, "共选号"), el("b", null, `${s.total || 0} 注`)),
    el("div", { class: "kv" }, el("span", null, "已中奖"), el("b", null, `${s.won || 0} 注`)),
    el("div", { class: "kv" }, el("span", null, "待开奖"), el("b", null, `${s.pending || 0} 注`)),
    el("p", { class: "muted small" },
      "每注和「加入自选后的第一期开奖」比对，奖级按彩种规则表判定，奖金取当期实际单注奖金。"),
  ));

  const recent = p.picks.slice().reverse();
  view.append(el("div", { class: "card" },
    el("h3", null, `选号明细（${recent.length} 条）`),
    el("div", { class: "picks" }, recent.map(rec => {
      const c = rec.check;
      const lot = lotById(rec.lottery);
      const lotName = lot ? lot.name : rec.lottery;
      const hitText = c
        ? Object.values(c.zone_hits).map(z => `${z.label} ${z.hit}/${z.pick}`).join(" · ")
        : "—";
      let result;
      if (rec.status === "pending" || !c) {
        result = el("span", { class: "pill pill--wait" }, "待开奖");
      } else if (c.won) {
        result = el("span", { class: "pill pill--win" },
          c.amount ? `${c.tier} · ${c.amount} 元`
            : c.amount === 0 ? `${c.tier} · 本期无人中`
            : `${c.tier} · 奖金未知`);
      } else {
        result = el("span", { class: "pill" }, "未中奖");
      }
      const issueText = c ? `第 ${c.issue} 期（${c.date}）` : "";
      return el("div", { class: "pick" + (c && c.won && rec.status === "drawn" ? " is-win" : "") }, [
        el("div", { class: "pick__head" }, [
          el("span", { class: "pick__lot" }, lotName),
          el("span", { class: "pick__time muted small" }, rec.created_at),
          result,
        ]),
        el("div", { class: "pick__line" }, [
          el("span", { class: "pick__tag" }, "我的"),
          el("div", { class: "balls" }, numberBalls(lot, rec.numbers)),
        ]),
        c
          ? el("div", { class: "pick__line" }, [
              el("span", { class: "pick__tag" }, "开奖"),
              el("div", { class: "balls" }, numberBalls(lot, c.actual, rec.numbers)),
            ])
          : null,
        el("div", { class: "pick__foot" }, [
          el("span", { class: "muted small" },
            c ? `${issueText}　命中 ${hitText}` : "还没开奖，等这注加入后的第一期结果"),
          el("button", { class: "btn small", onclick: async () => {
            await fetch(`/api/picks/${rec.id}`, { method: "DELETE" });
            viewPicks();
          } }, "删"),
        ]),
      ]);
    }))
  ));
}

/* ── 页面：彩种规则 ───────────────────────────────────── */
async function viewRules() {
  const view = document.getElementById("view");
  view.innerHTML = "";
  view.append(el("div", { class: "pagehead" }, el("h1", null, "彩种规则")));

  for (const l of META.lotteries) {
    const level = META.predictability_levels[l.predictability] || {};
    const zoneDesc = l.zones.map(z =>
      `${z.label}：${z.min}-${z.max} 选 ${z.pick}${z.unique ? "，不重复" : "，可重复"}`
    ).join("；");
    view.append(el("div", { class: "card" },
      el("h3", null, `${l.name}（${l.org}）`),
      el("div", { class: "kv" }, el("span", null, "规则"), el("b", null, zoneDesc)),
      el("div", { class: "kv" }, el("span", null, "开奖"), el("b", null, l.schedule)),
      el("div", { class: "kv" }, el("span", null, "组合数"), el("b", null, l.combos.toLocaleString())),
      el("div", { class: "kv" }, el("span", null, "头奖"), el("b", null, l.jackpot)),
      el("div", { class: "kv" }, el("span", null, "可预测性"), el("b", null, level.label)),
      l.rule_epochs && l.rule_epochs.length
        ? el("div", { class: "kv" },
            el("span", null, "规则变更"),
            el("b", null, l.rule_epochs.map(e => `${e[0]} ${e[1]}`).join("；")))
        : null,
      el("p", { class: "muted small" }, l.note),
    ));
  }
}

/* ── 页面：定时抓取 ───────────────────────────────────── */
async function viewSchedule() {
  const view = document.getElementById("view");
  view.innerHTML = "";
  const st = await api("/api/schedule");
  const cfg = st.config || {};

  const intervalOptions = [
    { v: 60, t: "每小时" },
    { v: 360, t: "每 6 小时" },
    { v: 720, t: "每 12 小时" },
    { v: 1440, t: "每天" },
    { v: 10080, t: "每周" },
  ];

  const statusCard = el("div", { class: "card" },
    el("h3", null, "运行状态"),
    el("div", { class: "kv" }, el("span", null, "调度线程"),
      el("b", null, st.thread_alive ? "运行中" : "未启动")),
    el("div", { class: "kv" }, el("span", null, "正在抓取"),
      el("b", null, st.running ? "是（进行中）" : "否")),
    el("div", { class: "kv" }, el("span", null, "上次执行"),
      el("b", null, st.last_run || "从未")),
    el("div", { class: "kv" }, el("span", null, "下次执行"),
      el("b", null, st.next_run || "已关闭")),
  );

  const sum = st.last_summary;
  if (sum && !sum.error) {
    statusCard.append(
      el("div", { class: "kv" }, el("span", null, "上次结果"),
        el("b", null, `${sum.ok}/${sum.total} 成功，新增 ${sum.added} 期，用时 ${sum.duration_sec}s`)),
    );
    if (sum.failures && sum.failures.length) {
      statusCard.append(el("p", { class: "muted small" },
        "未成功：" + sum.failures.map(f => `${lotById(f.lottery) ? lotById(f.lottery).name : f.lottery}（${f.error}）`).join("；")));
    }
  } else if (sum && sum.error) {
    statusCard.append(el("p", { class: "warn small" }, "上次出错：" + sum.error));
  }

  const enabled = el("input", { type: "checkbox" });
  enabled.checked = !!cfg.enabled;

  const modeSel = el("select", { class: "select" });
  modeSel.append(el("option", { value: "daily_at" }, "每天固定时刻"));
  modeSel.append(el("option", { value: "interval" }, "固定间隔"));
  modeSel.value = cfg.mode || "daily_at";

  const dailyAt = el("input", { class: "input", type: "time", value: cfg.daily_at || "22:10" });

  const intervalSel = el("select", { class: "select" });
  for (const o of intervalOptions) {
    const opt = el("option", { value: o.v }, o.t);
    if (o.v === cfg.interval_minutes) opt.selected = true;
    intervalSel.append(opt);
  }

  const countInput = el("input", { class: "input", type: "number", min: "1", max: "500" });
  countInput.value = cfg.count || 100;

  const dailyRow = el("div", { class: "kv" }, el("span", null, "每天几点抓"), dailyAt);
  const intervalRow = el("div", { class: "kv" }, el("span", null, "抓取间隔"), intervalSel);

  function syncMode() {
    const isDaily = modeSel.value === "daily_at";
    dailyRow.style.display = isDaily ? "" : "none";
    intervalRow.style.display = isDaily ? "none" : "";
  }
  modeSel.addEventListener("change", syncMode);
  syncMode();

  const msg = el("p", { class: "muted small" });
  const saveBtn = el("button", { class: "btn", onclick: async () => {
    try {
      const r = await fetch("/api/schedule", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          enabled: enabled.checked,
          mode: modeSel.value,
          daily_at: dailyAt.value || "22:10",
          interval_minutes: Number(intervalSel.value),
          count: Number(countInput.value),
        }),
      });
      if (!r.ok) throw new Error((await r.json()).detail || r.statusText);
      msg.textContent = "已保存，配置立即生效。";
      setTimeout(viewSchedule, 600);
    } catch (e) {
      msg.textContent = "保存失败：" + (e.message || e);
    }
  }}, "保存设置");

  const runBtn = el("button", { class: "btn ghost", onclick: async () => {
    runBtn.disabled = true;
    msg.textContent = "已发起抓取，等待完成……";
    try {
      const r = await fetch("/api/schedule/run", { method: "POST" });
      const d = await r.json();
      if (!r.ok) throw new Error(d.detail || r.statusText);
      msg.textContent = d.message;
      pollUntilDone(msg);
    } catch (e) {
      msg.textContent = "发起失败：" + (e.message || e);
      runBtn.disabled = false;
    }
  }}, "立即抓取一次");

  const fullBtn = el("button", { class: "btn ghost", onclick: async () => {
    if (!confirm("全量回填会翻到接口最后一页，福彩约 2084 期、体彩数千期，耗时数分钟。继续？")) return;
    fullBtn.disabled = true;
    msg.textContent = "全量回填已发起，正在翻页抓取……";
    try {
      const r = await fetch("/api/schedule/run", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ full: true }),
      });
      const d = await r.json();
      if (!r.ok) throw new Error(d.detail || r.statusText);
      msg.textContent = d.message;
      pollUntilDone(msg);
    } catch (e) {
      msg.textContent = "发起失败：" + (e.message || e);
      fullBtn.disabled = false;
    }
  }}, "全量回填历史");

  view.append(
    el("div", { class: "pagehead" },
      el("h1", null, "定时抓取"),
      el("p", { class: "muted" }, "抓取跑在 Web 服务进程里。服务在跑，定时就生效；不依赖 cron 或 systemd。"),
    ),
    el("div", { class: "grid" },
      statusCard,
      el("div", { class: "card" },
        el("h3", null, "抓取设置"),
        el("div", { class: "kv" }, el("span", null, "启用定时抓取"), enabled),
        el("div", { class: "kv" }, el("span", null, "调度模式"), modeSel),
        dailyRow,
        intervalRow,
        el("div", { class: "kv" }, el("span", null, "每彩种抓取期数"), countInput),
        el("div", { class: "row" }, saveBtn, runBtn),
        el("div", { class: "row" }, fullBtn),
        msg,
      ),
    ),
    el("div", { class: "card" },
      el("h3", null, "说明"),
      el("p", { class: "muted small" },
        "每次抓取会遍历全部彩种，按新到旧拉取最近若干期，按期号增量合并——" +
        "已存在的期不会被重复写入，新开奖的期自动补上。"),
      el("p", { class: "muted small" },
        "抓取失败不会污染已有数据：校验不通过的期直接丢弃，原文件保持不动。"),
    ),
  );
}

async function pollUntilDone(msg) {
  for (let i = 0; i < 40; i++) {
    await new Promise(r => setTimeout(r, 2000));
    try {
      const st = await api("/api/schedule");
      if (!st.running) {
        const s = st.last_summary || {};
        msg.textContent = `完成：${s.ok || 0}/${s.total || 0} 成功，新增 ${s.added || 0} 期`;
        setTimeout(viewSchedule, 800);
        return;
      }
      msg.textContent = "抓取进行中……";
    } catch (e) {
      msg.textContent = "查询状态失败：" + (e.message || e);
      return;
    }
  }
  msg.textContent = "抓取时间较长，稍后刷新页面看结果。";
}

/* ── 页面：预测出号 ───────────────────────────────────── */
async function viewPredict() {
  const view = document.getElementById("view");
  view.innerHTML = "";
  view.append(
    el("div", { class: "pagehead" },
      el("h1", null, "预测出号"),
      el("div", { class: "row" },
        el("span", { class: "muted" }, "彩种 "),
        lotterySelect(setLottery),
      ),
    ));

  const out = el("div");
  view.append(out);
  out.append(el("div", { class: "card" }, el("p", { class: "muted" }, "读取中…")));

  const nIn = el("input", { class: "input", type: "number", value: "3", min: "1", max: "20" });

  async function run() {
    out.innerHTML = "";
    out.append(el("div", { class: "card" }, el("p", { class: "muted" }, "计算中…")));
    let r;
    try {
      r = await api(`/api/predict?lottery=${CURRENT_LOTTERY}&n=${nIn.value}`);
    } catch (e) {
      out.innerHTML = "";
      out.append(el("div", { class: "card warn" }, el("p", null, "失败：" + (e.message || e))));
      return;
    }
    out.innerHTML = "";
    if (r.hint) {
      const alt = ["dlt", "ssq"].find(x => x !== CURRENT_LOTTERY);
      out.append(el("div", { class: "card warn" },
        el("h3", null, "这个彩种暂时用不了"),
        el("p", null, r.hint),
        alt ? el("button", { class: "btn", onclick: () => setLottery(alt) },
          `切到${alt === "dlt" ? "超级大乐透" : "双色球"}`) : null));
      return;
    }

    /* ── 杠杆一：偏差信号 ── */
    const era = r.era || {};
    const eraCard = el("div", { class: "card" },
      el("h3", null, "杠杆一 · 机器偏差"),
      el("p", null, era.summary || "（无数据）"),
      el("p", { class: "muted small" }, era.note || ""));
    out.append(eraCard);

    /* ── 杠杆二：人群偏好 ── */
    const v = r.validated || {};
    const p = r.params || {};
    const prefCard = el("div", { class: "card" },
      el("h3", null, "杠杆二 · 人群偏好（唯一能提高期望收益的）"),
      el("p", null,
        "开奖是均匀的，所以选哪组号不影响中奖概率。但它影响「有多少人和你选了同一组」——"
        + "这决定你中了一等奖能分到多少。"),
      el("p", { class: "muted small" },
        `严格滚动回测 ${v.n || 0} 期：最不热 20% 的组合，实际同号人数只有最热 20% 的 `
        + `${v.cold_mean != null && v.hot_mean ? (v.cold_mean / v.hot_mean * 100).toFixed(0) + "%" : "—"}`
        + `（差 ${(v.split_ratio || 0).toFixed(2)} 倍）。样本外秩相关 ${(v.spearman || 0).toFixed(3)}。`),
      p.calibration && p.calibration !== 1
        ? el("p", { class: "muted small" },
            `推荐幅度已按实测校准（系数 ${p.calibration.toFixed(3)}）：`
            + `模型原始预测的冷热差比实测的大，校准后才不会把外推当证据。`)
        : null);
    out.append(prefCard);

    /* ── 出号结果 ── */
    const tickets = r.tickets || [];
    const base = r.baseline || {};
    const g = r.gain || {};
    const rows = tickets.map(t => {
      const btn = el("button", { class: "btn small" }, "加入自选");
      btn.addEventListener("click", () => addPick(CURRENT_LOTTERY, t.numbers, btn, "predict"));
      return el("tr", null,
        el("td", { class: "mono" }, t.text || "—"),
        el("td", null, t.pref_mult.toFixed(3)),
        el("td", null, t.co_winners.toFixed(2)),
        el("td", null, t.share.toFixed(4)),
        el("td", null, t.ev_first.toFixed(3)),
        el("td", null, btn),
      );
    });
    if (base.pref_mult != null) {
      rows.push(el("tr", { class: "is-muted" },
        el("td", null, "（随机基线）"),
        el("td", null, base.pref_mult.toFixed(3)),
        el("td", null, base.co_winners.toFixed(2)),
        el("td", null, base.share.toFixed(4)),
        el("td", null, base.ev_first.toFixed(3)),
        el("td", null, ""),
      ));
    }
    out.append(
      el("div", { class: "card" },
        el("h3", null, "推荐号码"),
        el("div", { class: "row" }, el("span", { class: "muted" }, "注数 "), nIn,
          el("button", { class: "btn", onclick: run }, "重新出号")),
        el("div", { class: "tablewrap" },
          el("table", { class: "table" },
            el("thead", null, el("tr", null,
              el("th", null, "号码"),
              el("th", null, "偏好倍数"), el("th", null, "预期同号人数"),
              el("th", null, "期望份额"), el("th", null, "头奖EV(元)"),
              el("th", null, "自选"))),
            el("tbody", null, rows))),
        g.share_ratio ? el("p", { class: "muted small" },
          `相对随机基线：期望份额 ${g.share_ratio.toFixed(2)} 倍，`
          + `一等奖期望收益 ${g.ev_diff >= 0 ? "+" : ""}${g.ev_diff.toFixed(3)} 元/注。`
          + `总注数中位数 ${Math.round(p.total_tickets_median || 0).toLocaleString()}，`
          + `一等奖单期总奖金中位数 ${Math.round(p.jackpot_total_median || 0).toLocaleString()} 元`
          + `，单注封顶 ${Math.round(p.jackpot_cap || 0).toLocaleString()} 元`
          + `（触顶期分摊再少也拿不到更多，所以 EV 已按封顶算）。`) : null,
        el("p", { class: "muted small" },
          `注：这不提高中奖概率（每一注都是 1/${Math.round(1 / (p.first_prize_prob || 1)).toLocaleString()}），`
          + "只提高中奖时的分摊份额。"
          + "推荐幅度已按样本外实测校准，真正被验证过的是「冷 20% vs 热 20%」那一档差距。"),
      ));

    /* ── 回测分桶 ── */
    if (v.buckets && v.buckets.length) {
      out.append(
        el("div", { class: "card" },
          el("h3", null, "滚动回测 · 分桶校准"),
          el("p", { class: "muted small" },
            "按模型预测的「有多招人喜欢」把每一期分五档，看实际同号人数是否单调。"),
          el("div", { class: "tablewrap" },
            el("table", { class: "table" },
              el("thead", null, el("tr", null,
                el("th", null, "档位（1=最不热）"), el("th", null, "期数"),
                el("th", null, "预测偏好分"), el("th", null, "实际同号人数"))),
              el("tbody", null, v.buckets.map(b => el("tr", null,
                el("td", null, b.quintile),
                el("td", null, b.n),
                el("td", null, b.predicted_log_pref),
                el("td", null, b.actual_co_winners)))))),
      ));
    }
  }

  out.innerHTML = "";
  out.append(
    el("div", { class: "card" },
      el("div", { class: "row" },
        el("span", { class: "muted" }, "注数 "), nIn,
        el("button", { class: "btn", onclick: run }, "出号 + 算期望收益")),
    ));
  await run();
}

/* ── 路由 ─────────────────────────────────────────────── */
const VIEWS = {
  "#/dashboard": viewDashboard,
  "#/draws": viewDraws,
  "#/schedule": viewSchedule,
  "#/predict": viewPredict,
  "#/generate": viewGenerate,
  "#/analysis": viewAnalysis,
  "#/backtest": viewBacktest,
  "#/probe": viewProbe,
  "#/picks": viewPicks,
  "#/rules": viewRules,
};

async function route() {
  const hash = location.hash || "#/dashboard";
  highlightMenu();
  const fn = VIEWS[hash] || viewDashboard;
  try {
    await fn();
  } catch (e) {
    document.getElementById("view").innerHTML = "";
    document.getElementById("view").append(
      el("div", { class: "card warn" }, el("h3", null, "出错了"), el("p", null, String(e.message || e))));
  }
}

async function boot() {
  META = await api("/api/meta");
  renderMenu();
  document.getElementById("foot-meta").textContent =
    `${META.lotteries.length} 个彩种 · 规则引擎 + 回测 · 仅自用`;
  const theme = localStorage.getItem("lottery.theme");
  if (theme) document.documentElement.dataset.theme = theme;
  document.getElementById("btn-theme").addEventListener("click", () => {
    const cur = document.documentElement.dataset.theme === "dark" ? "light" : "dark";
    document.documentElement.dataset.theme = cur;
    localStorage.setItem("lottery.theme", cur);
  });
  window.addEventListener("hashchange", route);
  window.addEventListener("resize", placeTools);
  route();
}

boot();