# 历史回测的中心读口

下列入口使用项目的 Alpha 只读命令。Alpha 私有发布对其他项目不可见。固定版本限定一次回放使用的文件，来源回执另行限定原件和当时的收件时刻。后补归档只有中心入库时间时，仍只能重建历史数据，当时可见性须有原始回执。

## 可直接运行的入口

| 研究入口 | 默认原件 | 显式原库及依赖 |
| --- | --- | --- |
| 英超 `epl_scores`、让球天花板 `handicap_ceiling` | `alpha-football-data-history` 的五季登记 CSV。英超回放重新计算来源回执摘要。 | 英超可传 `--study-root` 或 `--csv-dir`，让球测量可传 `--study`。 |
| 阶段一 `strategy_tables` | `alpha-repository-sports-history` 的英超逐场、七联赛比较或已发布开发集 v2，逐一核对登记路径及 SHA-256。 | `--origin` 读仓内发布原件。三个队列都只需要项目代码和登记，不需要运行库。 |
| 七联赛 `football_archives` | 同一批次的七联赛逐场文件。冻结评分程序重建 `summary.json` 后逐字节比较。 | `--origin --seven-only` 只用原归档复算七联赛。`--origin` 单独使用会选择原有的多联赛全套。 |
| 欧冠、欧联 `european_cups OUTPUT` | 批次 59 的 ESPN 赛果、批次 12 的固定俱乐部输入和逐日拟合缓存、批次 17 的已发布基准。空目录重算 396 场并核对整份输出。 | `--origin ARCHIVE OUTPUT` 或旧参数 `ARCHIVE OUTPUT` 使用原本地档案。 [普通读口回执](../../research/closed-sports-seasons-20261202/uefa-center-replay.json) |
| 欧洲篮球 `basketball OUTPUT` | `alpha-repository-official-basketball` 中 EuroLeague、EuroCup 的 2018 至 2024 各七个赛季。先选路径，再读正文，逐个核对联盟、赛季、官方来源、比赛总数、字节及原归档摘要。 | `--origin OUTPUT` 在原归档中只选择同样的 14 份文件。使用冻结程序、2018/19 热身、比赛日 UTC 零点截断、成绩延迟六小时，复算其胜负和总分基线。此入口不需要恢复旧运行脚本、NBA 或 NCAA 文件。 |

以下命令从项目根目录运行，`out` 指向已创建的输出目录。

```bash
python -m tools.historical_replay.strategy_tables seven --output "$out"
python -m tools.historical_replay.football_archives "$out/seven.json"
python -m tools.historical_replay.basketball "$out/europe-basketball.json"
```

欧洲篮球和冻结的七联赛程序使用项目的 `historical-replay` 可选依赖。当前测真在 Python 3.12 与 NumPy 2.4.6 上完成。欧洲篮球中心版和原库版沿用同一份冻结基线，输出只含热身期以后的赛季分数。旧的四路径调用直接选用使用者提供的 NBA、NCAA 和欧洲篮球全量原档案，也接受 `--origin`。全量输入混有留出资料，本轮只用模拟函数验证四路径分派。

## 部分输入已接入的入口

- `epl_production_scoring` 默认从中心读五份英超赔率，`--csv-source study` 指定原库。十变体所需的 2020/21 热身及五个评分季仍依赖 Alpha 研究库的六份已登记 Understat 逐场 xG 原件及回执。中心另有旧轮次的汇总 xG，其数据身份和收件证据不同。任一登记赛季缺失时，此入口报告缺季并停在评分前。
- `football_development_set replay --updated-names --league por --league scop --league bel1 --league tur` 从中心取四份 2024/25 开发赔率、八份 2023/24 和 2024/25 赛历、十二份原收件回执，不需要本地研究实例。单独提供已有研究检出路径会使用原库，也可显式选择 `--source study`。挪超赔率文件混有留出赛季，中心清单没有这一项。四联赛子集使用独立的输出标识；完整已发布 v2 仍可从 `strategy_tables development` 评分。
- `football domestic` 与 `football totals` 可从中心读取同一份七联赛比较输入。国内足球另从中心读取带独立清单摘要的参考输出。两者仍需冻结的运行脚本及对应时点的项目数据。旧大小球全套另需五份收盘 CSV，包含登记的 399 场切分留出，本轮仅验证其共用输入。另五项登记研究、赛前观察和缺口诊断仍使用原库。
- `entry_closing_marks --runtime-books center` 可按原库的收件时刻选择 `alpha-runtime-orderbook-responses` 中整批 CLOB 响应。重叠持仓只取一次原件，各自按已登记代币、条件、交易所时刻及开赛时间单独验证。
- `entry_closing_marks --study-books center` 和 `sealed_book_ceiling --study-books center` 可按 Alpha 封存的请求回执摘要从 `alpha-research-polymarket` 读取 Gamma 或 CLOB 的原始回执和响应。校验根请求、正文摘要、原收件时刻和具体响应路径。赛历、窗口索引、项目独有的模型观察、账本与旧原型归档仍用原库。两个订单簿读口默认均为 `center`。源方复核时可显式传入 `--study-books origin` 或 `--runtime-books origin`。采集和生产结算继续沿用原路径。

## 发布版本与复现结果

| 数据集 | 版本 | 清单 SHA-256 |
| --- | --- | --- |
| `alpha-football-data-history` | `20261201T234000Z-r2` | `5ac3385f9bac11584eae72a71b1a2c9e23aa22cb8e69d19457282da1ea8e8a46` |
| `alpha-repository-sports-history` | `20261201T234000Z-r3` | `bd70e500881e131def06e7541de64e84c8c6fe13f531e29919aeb3ed4c0106d0` |
| `alpha-repository-official-basketball` | `20261201T234000Z-r3` | `e6c70b195e6bbf95ce50f6ea3609fc88d0ac8c28ad84a895d09c65c351494840` |
| `alpha-research-football-data` | `20261201T234000Z-r2` | `29d29bade43b09e67d81efafdd13419a29e9f51cfe5ddfb4fd3f6d8d14b87bb7` |
| `alpha-research-fotmob` | `20261201T234000Z-r2` | `f902f920e7296b117f3e1d8e8fc80d06ac25bfb79b7c346882f1404c0b66eb2f` |
| `alpha-runtime-orderbook-responses` | `20261201T234000Z` | `b13aa75a0773097464fa472a943e25595dee13571c40245b8e83e63a54f67919` |
| `alpha-research-polymarket` | `20261201T234000Z-r2` | `d5186f69224415b5dedeff79dad33e15c3eb9d6ce5fa43181b6faf95a1d652a9` |

- 2026-12-01 23:58 UTC，用普通 Alpha 读口逐份核对九份 Football-Data 清单记录的 SHA-256、字节、原收件时刻，抽读英超 2021/22 与葡超 2024/25 的完整正文并校验。五季英超完整回放的另一次测真见 [中心读取说明](reading.md)。
- 2026-12-02 01:43 UTC，普通读口一次取回以上九份 CSV 的完整正文，共 1,528,474 字节，每份均核对登记 SHA-256、字节数、原始收件 ID 与时刻。五份英超各 380 行，比甲 312 行、葡超 306 行、苏超 228 行、土超 342 行。
- 2026-12-02 01:18–01:24 UTC，正常读口读回英超、七联赛、开发集三份压缩输入，分别为 146,164、304,281、38,535 字节。三个正常评分命令重建的 `epl-tables.json`、`seven-tables.json`、`development-tables.json`、`development-rows.json.gz` 全部与已发布文件逐字节一致。七联赛的独立冻结评分程序还重建胜平负 369 场、大小球 370 场，16,100 字节的汇总 SHA-256 为 `cbed42762971f55bcdbd4a44a4c022808b83540006632c59a726247423573388`。
- 2026-12-02 01:20 UTC，正常篮球入口从正式批次 18 只读取 14 份原件，共 8,729,359 字节。EuroLeague 共 2,128 场完场、扣除热身后评分 1,868 场。EuroCup 共 1,314 场完场、评分 1,128 场。中心与原归档输出经 `cmp` 逐字节一致，SHA-256 为 `de9410bfee742833dffef78358a46c361fbb8ad7b3e7906b03897d8ab5b03e4e`。两条路径均未请求 2025 留出赛季及 VTB 混合年份。
- 2026-12-02 01:28 UTC，OPT-19a 默认命令从中心重建 1,900 场。汇总 `f801d5b8e3f142aced64e331364c6622e00e476d1f316303bc4821c8f418722d` 和逐场压缩文件 `6b1f7518c3559db684020a104c52c226e061bf98aab6caf4bab540fd630e9cf2` 均与原发布逐字节一致。
- 订单簿的研究与运行输入有独立的传输批次。离线回归覆盖同一响应同时服务两笔持仓、开赛边界、截点、错误的收件时刻，以及相同正文出现在两个不同回执时须按本次回执取件。实际批次可见性以中心普通读口的发布记录为准。
- 2026-12-02 01:32–01:33 UTC，运行库原件在正式批次 19 可见。用 OPT-20 已冻结的 11 笔人民币入场选择并读取 118 份完整响应，10 笔在持有区间内没有该表的响应，1 笔有 118 份，逐笔计数均等于已发布记录。由这批原件取得两条直接较晚双边报价。中心与源方原件的逐笔标记、时刻及响应集合完全相同。此处核验的是运行库原件部分；冻结原型的 71 笔及其他来源的收盘观察未重复扫描。
- 2026-12-02 01:58 UTC，四联赛开发集的正常命令使用批次 3 的赔率原件、批次 24 的赔率收件回执与批次 25 的 FotMob 赛历及收件回执，未传本地研究目录。1,225 场热身、1,187 场开发中的全部逐场字段和四个联赛的覆盖表与已发布 v2 相同。开发场数及其中有 Bet365 收盘价的场数分别为葡超 306/306、苏超 228/228、比甲 312/311、土超 341/341。独立四联赛子集共 33,234 字节，SHA-256 为 `9aa2242fcccf941f890ee94caeed74504c5feb48fe2b09968bf0c1ab90c83e60`。
- 2026-12-02 02:05–02:06 UTC，正式批次 27 发布后，普通 Alpha 读口按已冻结的 8 场、24 个窗口读回 136 个回执和正文成员，共 6,851,539 字节，逐件与原归档相同。24 次 CLOB 请求都绑定原收件时刻，得到 570 条本次请求内的合约订单簿。另有 44 个独立 Gamma 回执和相应正文。按路径排序的路径、成员 SHA-256、原收件时刻表的 SHA-256 为 `50a0c3e2b7be53e2419c7c8833946d6fd7d4e5be7bc2c6464575d36b54936e97`。
