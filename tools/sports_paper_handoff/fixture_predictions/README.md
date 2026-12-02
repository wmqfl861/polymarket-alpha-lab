# 足篮球逐场预测的通知端接入

每分钟现有通知任务先安排原有复核、检查首发，再调用项目包的 `fixture_predictions.reconcile`。该次本地事务最多使用 5 秒，接近原任务截止时下轮再补。日常状态与逐场查询都调用同一个 `fixture_predictions.report`。

仍缺球队概率的参考场次优先复用已封存的同批公开盘口原件。如需更新，任务在尚余至少 15 秒时每分钟最多发一次同源 Gamma 请求，每次最多八个主赛事。盘口最老更新时间至多五分钟，保留买卖一、时点和原始响应摘要，产出市场隐含概率。来源拒绝或返回网页时该项暂停。市场参考仅用于零元预测记录。

## 逐场结果

机主要求“所有纳入参考和建模的比赛都需要有预测结果，结果可以是不推荐，但不能没结果，遇到没有推荐的，自己主动修复”。

逐场查询从足篮赛程总表出发。登记联赛、已列入关注以及附有模型或研究输入的比赛均进入参考范围，大学篮球按比赛编号、修订和开球时间关联其独立预测表。其余已发现的对阵也有一行。每行分别显示预测依据、概率、正式模拟结论和原因。此前选为零元重点的比赛另列当时方向、报价有效期及平台回执状态。

球队概率优先采用可核对的原模型。用封存资料恢复的预测列明原输入时刻及模型版本。市场隐含概率列明同批盘口最老的更新时间和有效期。两者都缺少依据时，显示不推荐，并列出能核实的具体原因。比赛改期或身份修订后按新修订单独核验。已开赛场次的回溯只使用能证明取得时间早于开赛的模型或盘口记录。封存赛前数据的赛后整理另有标识。

当前结果和每次变化的快照按比赛编号及修订分别存入本机 PostgreSQL。查询可见刚发现、尚待写入的比赛，`stats.pending_persistence` 给出待补数。每分钟对账也会分批补齐较早的遗漏。大学篮球的逐场缺项用既有登记模型和已封存的官方赛历复核，复核结果带有查证时刻。

## 部署与核对

[部署补丁](daily-coverage.patch) 适用于本地安装的通知技能。在它的根目录，使用 `git apply --check` 核对补丁后再安装。安装前运行脚本的 SHA-256 为 `e628e212d3da3235c6defeb17eec4ba58630b05a6f37adc4f5d4cc204b685566`，安装后为 `995295bba44e7306d88358eaa8a4061e45cc9f90ae97fc79005b252f159d60e2`。运行时 Python 环境须已能导入本版项目包。

下列命令在通知技能目录使用其运行 Python。第二条查询最近 12 小时已开球的比赛，逐场的记录时点及依据随结果返回。

```sh
python -B scripts/football_daily.py predictions --hours 24
python -B scripts/football_daily.py predictions --hours 0 --past-hours 12
python -B scripts/football_daily.py predictions --hours 24 --refresh
python -B scripts/football_daily.py predictions --hours 24 --refresh-market
```

查询 JSON 可以通过本目录的 `export_csv.py` 转成中文 CSV。时间使用北京时间，概率列的单位为百分比。

将安装后的通知脚本目录加入 `PYTHONPATH`，即可从项目根目录运行 `python -m pytest -q tools/sports_paper_handoff/fixture_predictions/tests`。专项用例用合成数据检查定时器、只读查询、手动补齐和失败处理。
