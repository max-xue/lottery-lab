# lottery-lab

一个自托管的彩票数据分析工具，覆盖中国福彩和体彩的 8 个彩种。
后端 FastAPI，前端是原生 JavaScript 单页应用，数据以 JSON 存在本地，不需要数据库。

主要功能：

- 从福彩、体彩官网抓取并增量更新历史开奖
- 按彩种规则校验号码、生成选号，支持约束过滤
- 统计频次、遗漏、均匀性、世代偏差
- 严格滚动回测，并与随机基线对比
- 估计一组号码有多少人和你同选，用于估算中奖后的分摊

> 这是一个数据分析工具，不提高中奖概率，也不构成购彩建议。
> 每注号码的中奖概率是固定的。本项目不售卖号码，不提供收费推荐。

## 安装

需要 Python 3.9 或更新版本。

```bash
git clone https://github.com/max-xue/lottery-lab.git
cd lottery-lab
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt
```

先抓一批开奖数据：

```bash
.venv/bin/python tools/fetch.py ssq --count 300
.venv/bin/python tools/fetch.py dlt --full
```

然后启动服务，打开 http://127.0.0.1:8767 ：

```bash
bash web/run.sh
```

`run.sh` 默认开启热重载，改代码不用手动重启。开奖数据变化不需要重启，
服务每次请求都会重新读取 `data/`。

分析模块也可以直接跑：

```bash
.venv/bin/python tools/probe.py p3               # 数字型彩种的结构检验
.venv/bin/python tools/backtest.py ssq           # 策略 vs 随机基线
.venv/bin/python tools/predict.py ssq --n 3      # 选号与期望收益
```

服务只监听 `127.0.0.1`，且没有鉴权。需要远程访问时，请在前面加一层
带 HTTPS 和认证的反向代理，不要把端口直接暴露到公网。

## 页面

| 路径 | 内容 |
|---|---|
| `#/dashboard` | 下期开奖时间、最新一期、今日推荐、数据量 |
| `#/draws` | 历史开奖、频次热力图 |
| `#/predict` | 综合考虑偏差信号和人群偏好的选号 |
| `#/generate` | 按规则生成、约束过滤、保存记录 |
| `#/analysis` | 单号因子排行 |
| `#/backtest` | 滚动回测 |
| `#/probe` | 信号探针 |
| `#/picks` | 保存的选号及中奖回填 |
| `#/rules` | 各彩种规则速查 |

## 数据来源

| 来源 | 彩种 |
|---|---|
| 中国福彩官网 `cwl.gov.cn` | 双色球、七乐彩、快乐8、福彩3D |
| 中国体彩官网 `sporttery.cn` | 大乐透、排列三、七星彩、排列五 |

两个接口都能抓到历史全量，以及各奖级中奖注数、奖池、销售额和出球顺序。
体彩的接口用 `gameNo` 区分彩种，排列五的编号是 6 位的 `350133`，
不是常见的 1 至 2 位。

接口异常时 `fetch.py` 会直接失败并列出受影响的彩种，不会补假数据。
页面会显示“还没有数据”并提示重新抓取。

几个已经处理过的数据格式问题，改抓取逻辑前值得先看：

- 福彩的号码有三种写法：逗号分隔、逐位连写、每两位一组。
  `_split_nums()` 根据该区应选个数反推位宽。
- 快乐8 每期开 20 个号，但投注只选 10 个，两个数字分开校验。
- 七星彩第 7 位是特别号，2020 年前范围是 0–9，之后是 0–14。
  跨年做统计时必须按规则变更分段，否则会算出虚假偏差。

细节都在 `tools/fetch.py` 和 `tools/registry.py` 的注释里。

## 定时更新

定时抓取跑在 Web 服务进程里，不需要 cron 或 systemd 单元。服务启动时
`scheduler.py` 会拉起一个后台线程，按 `data/schedule.json` 的配置定时抓取。

打开 `#/schedule` 可以开关定时抓取、调整间隔和每次抓取的期数，
也可以手动触发一次。配置改完立即生效，不用重启。

抓取状态记录在 `data/fetch_state.json`。单个彩种失败只记录错误，
不会影响已有的数据文件。

不想开服务时，也可以用命令行或 `tools/fetch-cron.sh` 手动更新。

## 分析结论

开奖号码本身没有发现可利用的偏差。数字型彩种（3D、排列三、排列五）做过
均匀性、转移独立性、和值分布、分段同质等检验，Bonferroni 校正后均不显著；
组合型彩种的边际分布也接近均匀。大乐透前区在 2007 至 2013 年确实存在
真实偏斜，但随摇奖机更换消失，当前数据是干净的。

唯一稳定可测的差异在“人”这一侧。含大号较多的组合、三连号、奇数蓝球等
特征会影响一组号被多少人选中，样本外验证的冷热差约为 1.09 至 1.24 倍。
这改变的是中奖后的分摊，不是中奖概率；按返奖率折算，期望收益的增益
大约在 1% 到 3% 之间。

每个彩种的预测评级写在 `tools/registry.py` 的 `predictability` 字段里，
目前 8 个彩种全部是 `none`。

## 开发约定

- 选号使用 `secrets`，不使用 `random`
- 回测一律严格滚动，只用当期之前的数据
- 统计结论必须配回测，否则标注未验证
- 探测阈值固定为 z > 3，不因为结果不理想而下调
- 数据抓不到就留空，不编造

## 部署

`tools/systemd/` 下有两个可选单元：`lottery-web.service` 用于常驻服务，
`lottery-fetch.{service,timer}` 用于不运行 Web 服务时单独定时抓取。
使用前把 `User=` 和 `WorkingDirectory=` 改成自己的用户名和仓库路径。

也可以不用 systemd，直接 `bash web/run.sh`，配合 screen、tmux 或 supervisor。

## 许可证

MIT，见 [LICENSE](LICENSE)。
