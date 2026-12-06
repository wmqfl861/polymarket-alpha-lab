# 足篮球逐场预测的通知端接入

每分钟现有通知任务先安排原有复核、检查首发，再调用项目包的 `fixture_predictions.reconcile`。该次本地事务最多使用 5 秒，接近原任务截止时下轮再补。日常状态与逐场查询都调用同一个 `fixture_predictions.report`。

仍缺球队概率的参考场次优先复用已封存的同批公开盘口原件。如需更新，任务在尚余至少 15 秒时每分钟最多发一次同源 Gamma 请求，每次最多八个主赛事。盘口最老更新时间至多五分钟，保留买卖一、时点和原始响应摘要，产出市场隐含概率。来源拒绝或返回网页时该项暂停。市场参考仅用于零元预测记录。

## 逐场结果

机主要求“所有纳入参考和建模的比赛都需要有预测结果，结果可以是不推荐，但不能没结果，遇到没有推荐的，自己主动修复”。

逐场查询从足篮赛程总表出发。登记联赛、已列入关注以及附有模型或研究输入的比赛均进入参考范围，大学篮球按比赛编号、修订和开球时间关联其独立预测表。其余已发现的对阵也有一行。每行分别显示预测依据、概率、正式模拟结论和原因。此前选为零元重点的比赛另列当时方向、报价有效期及平台回执状态。

球队概率优先采用可核对的原模型。用封存资料恢复的预测列明原输入时刻及模型版本。市场隐含概率列明同批盘口最老的更新时间和有效期。缺模型、缺赛历、来源拒绝或评估未完成时，逐场状态明确显示数据不足、流程阻塞、证据不完整、待评估或评估未完成，不再写成“不推荐”。正式“不推荐”只用于有可评估的球队模型预测、且策略评估明确完成并判为低于现行入场门槛的场次。取消、延期和已开赛赛事标为赛事不可用。仅在登记范围之外发现的赛事标为未纳入模型范围，不代表策略结论。比赛改期或身份修订后按新修订单独核验。已开赛场次的回溯只使用能证明取得时间早于开赛的模型或盘口记录。封存赛前数据的赛后整理另有标识。

正式复核实际写入 `thresholds_unmet`，部分记录使用 `below_gate`。两种结果都要求覆盖为 `evaluated`、复核时已有同场有效的模型概率、阵容和盘口证据齐全，才显示“不推荐”。`stage=formal_model_decision` 表示正式结论，`review_stage` 保留赛前 90 分钟或 30 分钟的复核窗口。原记录里的次级原因（例如首发未确认）随逐场结果返回。研究模型另列预测依据。含 PitchAPI 射门 xG 的十变体概率标为零元研究，逐场模型记录保留两类历史输入的数量、原件摘要及收件时间。

当前结果和每次变化的快照按比赛编号及修订分别存入本机 PostgreSQL。查询可见刚发现、尚待写入的比赛，`stats.pending_persistence` 给出待补数。每分钟对账也会分批补齐较早的遗漏。大学篮球的逐场缺项用既有登记模型和已封存的官方赛历复核，复核结果带有查证时刻。

英超现役 xG 缺项时，字段 `forecast.score_reference` 给出独立的比分研究、发布时间、联赛基线和输入摘要。查询与 CSV 展示主胜、平、客胜、大 2.5 和小 2.5。赛果有冲突或未获终场时，可以查到涉及的历史对阵。当时仍有效的盘口报价单列在 `market_reference`。这项研究金额为 0 元，只供查询和复盘。[英超持续研究登记](../../../docs/paper-sim/research/epl-score-reference-20261206/protocol.md)

德甲、荷甲的 `verified_domestic_team_model` 表示独立赛历与已留存的 xG 能共同复现现役十变体。其 `lineage` 记录赛历原件、xG 输入和此前发布的摘要。重点筛选使用它重算原有盘口价格门槛；数值通过后如果人员来源仍暂停，逐场状态为 `lineup_source_paused`。赛历过期或修订后重新核验。

## 部署与核对

[部署补丁](daily-coverage.patch) 适用于本地安装的通知技能。在它的根目录，使用 `git apply --check` 核对补丁后再安装。安装前运行脚本的 SHA-256 为 `e628e212d3da3235c6defeb17eec4ba58630b05a6f37adc4f5d4cc204b685566`，安装后为 `995295bba44e7306d88358eaa8a4061e45cc9f90ae97fc79005b252f159d60e2`。运行时 Python 环境须已能导入本版项目包。

下列命令在通知技能目录使用其运行 Python。第二条查询最近 12 小时已开球的比赛，逐场的记录时点及依据随结果返回。

```sh
python -B scripts/football_daily.py predictions --hours 24
python -B scripts/football_daily.py predictions --hours 0 --past-hours 12
python -B scripts/football_daily.py predictions --hours 24 --refresh
python -B scripts/football_daily.py predictions --hours 24 --refresh-market
```

逐场查询的 `final_result` 给出核对时点可见的终场比分、依据及取证时间。归属不同赛程修订、缺少身份核验或仍在进行的场次留空比分。互相矛盾的比分显示来源冲突。研究赛果另列实际补记时间。赛后字段只在查询时关联，赛前预测的摘要和时间仍可独立核验。

查询 JSON 可以通过本目录的 `export_csv.py` 转成中文 CSV。时间使用北京时间，概率列的单位为百分比。

英超、西甲的 ESPN 研究比分随原有分钟任务运行。当前通知派工、首发和盘口检查完成后，剩余时间够用才启动独立的短时采集进程。进程以联赛、开球时间及双方球队绑定比赛，从两份来源都读到常规时间终场比分后才发布。每轮状态可从分钟任务的 `research_finals` 字段读取。来源拒绝后暂停该项采集。

已安装逐场查询的通知脚本可继续应用 [研究比分定时补丁](research-finals.patch)。应用前脚本摘要为 `995295bba44e7306d88358eaa8a4061e45cc9f90ae97fc79005b252f159d60e2`，应用后为 `eaf4355f820ad17a5158b3918547fa52070350b813d4bf6a9caa2690545ce220`。子进程从已验证的通知连接取得业务库与角色的逻辑名称，独立核实同一个数据库实例。

将安装后的通知脚本目录加入 `PYTHONPATH`，即可从项目根目录运行 `python -m pytest -q tools/sports_paper_handoff/fixture_predictions/tests`。专项用例用合成数据检查定时器、只读查询、手动补齐和失败处理。

## NCAA 零元重点的赛前概率

篮球重点入口按当前赛程修订读取与逐场查询相同的登记模型预测。独立只读进程使用原业务库的逻辑名称，核实数据库对端，并按查询时刻重建可用的评级。原始首次预测继续用于研究对账。已取得合格概率的场次，男女各按开球顺序取原定的前 44 场，再用当轮 ESPN 记分板复查双方、比赛编号、中立场和开球时间。现行含加时合约、双边报价、手续费、人员依据和足篮合计前五的筛选照常执行。

自然扫描的 `ncaa_focus` 日志逐步记录男女篮有可用模型、通过独立赛程核对、合约合格、数值通过和可参加排名的场数。读进程临时不可用时，原先仍在有效期的冻结预测可继续使用，此时日志显示 `current_reader_unavailable_frozen_inputs`。[篮球重点部署补丁](ncaa-focus.patch)

补丁应用于通知技能的 `scripts/basketball_focus.py`。应用前 SHA-256 为 `1dd4174d02557d8f97182780e212520122fe55a58b0e0732ccfc81ef39b4200d`，应用后为 `cac67d9a32291ac6eadef41058fb4d4820fe66bb5f603cdc4b461cbdbe80a3b0`。从技能根目录执行 `git apply --check` 可核对当前版本。

## 重点通知的报价与平台回执

定时任务提交零元观察时，在持有队列锁的同一事务内核对每场报价的截止时刻。若预检或登记期间有一场到期，系统保留原包，按原顺序重新核验有余量的场次。新包沿用原通知截止时刻。已经提交过、包括平台状态未知的同场通知，按已有队列去重。手工正文使用调用者给出的显式发送截止时间。[逐场时效补丁](../focus_quote_expiry/quote-expiry.patch) · [隔离队列回归](../focus_quote_expiry/tests/test_focus_quote_expiry.py)

定时发送结果为 `UNKNOWN` 时，按原尝试编号读取已经保存的回执。后续投递可区分远端进程启动、启动后读写、回执解析、受理字段、身份核验和确认过期等原因。旧记录的 `hc_remote_unconfirmed` 只表示远端未确认。平台确认和手机实收分别取证。[远端回执分类](../delivery_diagnostics/receipt-remote.patch) · [发送器](../delivery_diagnostics/sender-remote.patch) · [通知端](../delivery_diagnostics/caller-remote.patch)

### 传输余量与发布核对

在上述逐场时效版本上应用传输余量补丁。初筛、锁内认领、登记完成、重新组包和调用发送器时，每场报价均须至少剩余 25 秒。正好 25 秒仍可交付。发送器与尝试记录共同使用原通知截止和入选报价截止中的最早时刻。认领后一旦余量不足，尝试沿用原编号去重。[事前登记](../focus_quote_expiry/transport-registration.md) · [部署补丁](../focus_quote_expiry/transport-margin.patch) · [临界时刻回归](../focus_quote_expiry/tests/test_transport_margin.py)

在仓库根目录，把 `SKILLS_ROOT` 和 `PG_PREFIX` 分别设为现有两套技能的父目录和隔离测试用 PostgreSQL 的安装目录。部署前先运行下列命令，检查补丁、两个技能的逐文件摘要、历史测试、基线和候选测试，以及现行定时器、分钟任务和派工实际执行的脚本。核对程序在临时目录还原两代脚本，测试使用一次性队列和合成发送器。

```sh
patch_file="$PWD/tools/sports_paper_handoff/focus_quote_expiry/transport-margin.patch"
git -C "$SKILLS_ROOT/paper-football-weixin" apply --check "$patch_file"
python -m tools.sports_paper_handoff.verify_release --skills-root "$SKILLS_ROOT" --pg-prefix "$PG_PREFIX" --inspect-schedule
```

换版后再以 `--field` 取代 `--inspect-schedule` 运行，并将 JSON 保存在本次发布回执里。现场通过条件包括实际安装两个候选摘要、调度正确、三组测试全部通过，且工具目录里每个测试文件均有归属。随后从自然触发的任务记录引用原尝试的时刻和平台状态。手机实收需要收件方另行确认。[发布核对程序](../verify_release.py)
