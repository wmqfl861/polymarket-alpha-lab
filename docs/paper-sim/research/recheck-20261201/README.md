# 赛历故障、苏超订阅先导和回放复算

12 月 1 日 02:27 UTC，研究现场切换到完成两套全量测试的 `15aaf2e6`。02:28 UTC 欧洲研究和运行盘口均成功，五个联赛的来源缺口全部为空，新闻任务也由现有定时器派发并成功结束。该版本同时会在赛历接口用 HTTP 200 返回 HTML 时暂停来源。[最终版本全量与现场回执](runtime-15aaf2e6/README.md) · [此前基础修复的独立回执](runtime/README.md)

## 12 月 1 日清理后的研究卷和采集

03:28 UTC，研究卷可用 66.57 GB，占 32.01%。运行盘口卷可用 69.06 GB，占 82.26%。两卷均超过 15% 的提醒线。研究快照表最近 24 小时新增 45,657,307 字节压缩正文，运行盘口表同期新增 15,277,532 字节。按各自的表内增量折算，两卷也都超过 30 天的提醒线。按机主决定继续采集并保留每周容量复测。[每周容量规则](../../design/fx-64/retention-20261130.md)

研究卷的可用空间在 02:37 至 03:01 UTC 间净增 40,689,348,608 字节，卷总容量保持 207,929,917,440 字节。逐条核对清理前 69,952 份快照的原始内容、字节长度和元数据，集合摘要前后一致。03:28:10 UTC 的自然调度中，研究和盘口两路均退出 0，五联赛来源缺口为空。按同一时点复算，FX-67 登记后合格 5 场，继续积累至 300 场。[完整性校验、自然调度与前向样本数](post-cleanup-20261201.json)

## 11 月 30 日赛历故障

现场定时器于 11:52:11 UTC 成功。11:53:11 开始，119 次一分钟周期的欧洲研究均退出 1。13:52:12 首次恢复，五联赛的缺口全部为空，两路均退出 0，新闻已派发。这个区间的运行盘口任务 119 次均退出 0，每次实际待处理清单为空；该任务的范围不包含这五个研究联赛，无法由这些退出码推断来源方当时健康。原程序丢弃了 HTTP 状态码，上游故障类别未知。[现场与十份赛历回执](calendar-outage.json)

| 联赛 | 报当前赛历缺口的轮次 | 错过前向窗口 | 错过收盘窗口 |
| --- | ---: | ---: | ---: |
| 葡超 | 118 | 0 | 0 |
| 苏超 | 119 | 0 | 0 |
| 比甲 | 115 | 0 | 0 |
| 挪超 | 110 | 0 | 0 |
| 土超 | 113 | 0 | 0 |

分母逐场取缺口前后两份归档赛历的并集，与该联赛从首次失败到恢复的区间求交。前向为开球前 20 至 30 分钟，收盘为开球前 0 至 3 分钟。该区间内，全部五个联赛的两个窗口都没有到期。截至 22:42 UTC，FX-67 登记之后有 5 场合格；正式判定需要 300 场。[登记口径的逐场读回](fx67-20261130T2242Z.json)

修复版本 `c25536c4` 在 PostgreSQL 保存失败的类别、状态码及下次允许时间。暂时性失败依次等待 5、10、20、40、60 分钟，上限为一小时；成功后重置。401、403、429 暂停 FotMob 五联赛研究赛历并保留一次明确拒绝记录，供机主决定该来源的后续处理。两路研究读取同一份已验证的赛历。失败响应的正文不进入研究库。成功周期沿用原有新闻后置钩子，失败周期通过同一钩子、同一限额和五分钟去重派发；只有已启用新闻钩子的这项服务可触发。

隔离回归测试中的一条拒绝样例为 `{"category":"http_refused","http_status":429}`。下一次调用切换到不同联赛、时钟推进三天，网络请求数仍保持原值。另一条测试向临时 PostgreSQL 提供格式错误的赛历，连续读取两次只请求一次，失败响应正文和成功回执的入库数均为 0。11 月 30 日现场的上游状态码无记录。[回归用例](../../../../tests/test_papersim_euro_soccer_store.py)

## OPT-14 首日先导

截至 22:42 UTC，邓迪 10 个、哈茨 30 个版本均属登记前存量。恢复后的自然周期中有 16 份「无新文」记录，没有当天合格的新稿或提取回执。库内留存的 40 个版本正文共有 36 处人员关键词命中，截取范围内有 20 处，范围外 16 处。已有赛历中，两场邓迪比赛开球前 24 小时分别发布过 2 篇和 1 篇，均在开球后作为初始存量收到；另一场哈茨比赛为 0 篇。首日不能据此估计常规采集延迟或模型准确率。按版本的发布至收件延迟、关键词覆盖、按比赛的赛前收件和每日状态均可从原件重算。[首日先导表](opt14-20261130T2242Z.json) · [采集钟点、摘录与读法](registration.md)

12 月 1 日 00:03 至 00:04 UTC，现场仍运行 `4f8e1367`。定时器自然派发了登记后的首次真实提取。邓迪收到 1 个新版本，哈茨收到 2 个。00:03:16 封存提取包，其中 2 个版本符合发送条件，1 个标记为 `excerpt_unavailable`。00:03:17 预约调用一次，00:04:45 封存成功回执，两篇合计返回 0 条符合定义的人员事实，准确率分母为 0。截至 00:18 UTC，当天成功 1 次，分类失败 0 次。维持 12 月 7 日 00:00 UTC 的正式起点与已批准的摘录范围。[自然任务、预约与成功回执](opt14-first-extraction.json) · [12 月 1 日 00:18 UTC 可复算先导表](opt14-20261201T0018Z.json)

## 开发集与早窗报价

按补充登记添加 4 对名称后，在同一批原件的 1,427 场开发季比赛中，1,186 场具有严格匹配的 Bet365 三向收盘报价，原版为 1,082 场。比甲 311/312，土超 341/341，葡超 306/306，苏超 228/228。比甲唯一未匹配的比赛为 2025-05-29 安特卫普对沙勒罗瓦（4793332）；登记的 CSV 在 05-25 结束。挪超 240 场现已全部匹配比赛身份，Bet365 三个字段仍全部为空。该来源 242 行均有平均收盘三列，但补充登记沿用 Bet365 比较基准。新版单独保存，原开发集、原覆盖表和留出季台账前两行均可逐字节复算。新的留出季预约核对 v2 数据摘要。[开发集 v2](opt15-development-v2.json.gz) · [覆盖表](opt15-coverage-v2.json)

OPT-16 截止 22:42 UTC 有 37 场配齐两个观察窗，27 场能绑定同一组完整可成交的三向合约和原始订单簿。预览卖一买入，前向买一卖出并扣入场费，事后总能选对方向的每份平均净变动为 **0.1783 美分**；允许放弃交易时上限为 **0.7618 美分**。主胜阵容调整与市场移动同号 10 场、异号 13 场，另有 2 场零变动和 2 场没有成对的阵容预测。样本集中于少量比赛日，结果仅作描述。全部 27 场列出了原始订单簿、回执和观察文档的摘要。[三向变动、各联赛和时间段的分母](preview-prices.json)

## 12 月 14 日的两周报告

两周分别从 11 月 30 日和 12 月 7 日的 UTC 周一开始。12 月 14 日 00:00 UTC 两周都结束后，从研究库导出每周的 `archive`（31 个联赛）和 `focus-archive`（14 个重点联赛）。若导出时显示 `week has not been sealed`，等现有采集定时器完成封存。用 `replay_focus_sample --verify-sealed-week` 核验两周的赛历和窗口原件。各周重点表的 `legacy_week_sha256` 应与同周复算输出的 `week_sha256` 一致，第二周的 `two_complete_weeks.first_week_sha256` 应与研究库内第一周重点表的原件摘要一致。[封存字段、覆盖门槛和原件核验命令](../fx63-20261130/README.md)

逐周列 14 个重点联赛的分母、齐全场数、缺边、旧报价、无效报价及有凭证的盘口未变数，并附 31 个联赛的旧表。重点合计须达到 90%，每个有挂牌场次的重点联赛须达到 75%，两周分别判定。[逐周导表命令](../../../../DELIVERY_PLAN.md#941-六项决定与后续读回)

每周的新旧两种表都列 **FX-67 自登记起截至该周末的累计合格场数**。在仓库根目录用项目 Python 环境执行以下命令，分别保存各周输出的 JSON，并与同周的两张表核对。缺少该周回执时标为待核。[FX-67 样本登记](../news-forward-fx67-20261130/registration.md)

```bash
export PYTHONPATH=src:.
python -m tools.analysis.news_forward_fx67 report --study "$RESEARCH_CHECKOUT" --as-of 2026-12-06T23:59:59.999999+00:00
python -m tools.analysis.news_forward_fx67 report --study "$RESEARCH_CHECKOUT" --as-of 2026-12-13T23:59:59.999999+00:00
```

用导出的文件复算旧表时，给 `assess --archives` 按周顺序传入 `--fx67-reports` 并选择 `--format markdown`。旧口径未达标和证据不足均返回退出码 1，具体判定见 Markdown 表头或默认 JSON 输出中的 `status`。

在原会话向机主提交两周表、原件索引、可复算命令和实测结果。核对两组 FX-65 全量测试的原件与退出码，附上两组结果及第十二轮最终部署版本的回执。苏超四周的统计截止为 2027 年 1 月 4 日 00:00 UTC。[FX-65 第一组](../fx65-20261130/full-tests-144357b5/summary.json) · [FX-65 第二组](../fx65-20261130/full-tests-4f8e1367/summary.json) · [最终部署版本](runtime-15aaf2e6/README.md) · [苏超测量登记](../opt14-20261130/registration.md)

## 复算

在仓库根目录运行。使用项目的 PostgreSQL Python 环境，令 `RESEARCH_CHECKOUT` 指向现有欧洲研究检出。以下分析均只读既有原件；故障复算另需同一台机器保留的 systemd 日志。

```bash
set -euo pipefail
export PYTHONPATH=src:.
evidence=docs/paper-sim/research/recheck-20261201
python "$evidence/outage_readback.py" "$RESEARCH_CHECKOUT" | cmp - "$evidence/calendar-outage.json"
python -m tools.analysis.news_forward_fx67 report --study "$RESEARCH_CHECKOUT" --as-of 2026-11-30T22:42:00Z | cmp - "$evidence/fx67-20261130T2242Z.json"
python -m tools.analysis.scottish_news_facts --study "$RESEARCH_CHECKOUT" --as-of 2026-11-30T22:42:00Z --measurement-details | cmp - "$evidence/opt14-20261130T2242Z.json"
python -m tools.analysis.scottish_news_facts --study "$RESEARCH_CHECKOUT" --as-of 2026-12-01T00:18:00Z --measurement-details | cmp - "$evidence/opt14-20261201T0018Z.json"
python "$evidence/preview_prices.py" "$RESEARCH_CHECKOUT" | cmp - "$evidence/preview-prices.json"
corpus=$(mktemp)
python -m tools.historical_replay.football_development_set replay "$RESEARCH_CHECKOUT" --updated-names --corpus "$corpus" | cmp - "$evidence/opt15-coverage-v2.json"
cmp "$corpus" "$evidence/opt15-development-v2.json.gz"
rm "$corpus"
```
