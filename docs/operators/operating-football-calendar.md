# 七联赛模拟盘赛历

足球扫描分别报告挂牌发现状态 `partial`、模型覆盖状态 `model_partial` 和独立赛历状态 `calendar_source`。挂牌正常而模型资料不足时，查询 `sources.fotmob` 中相应联赛和赛季的 `calendar_at`、`error`、`category` 和可用的 `http_status`。当前赛季赛历以实际收到时刻计算，十变体的有效期为 25 分钟。

在足球扫描当前生效的固定检出中，使用该服务原有的本地运行绑定读回事件。

```sh
python -m polymarket_alpha_lab.papersim.football_scan --calendar-status
```

采集独立赛历、历史 xG 或首发资料时，只要 FotMob 返回 401、403、429 或明确的 HTML 页面，扫描就封存七联赛的暂停事件，并停止这一路的后续请求。状态同时给出起始时刻、类别、状态码及 `pause_sha256`。定时器继续发现 Polymarket 挂牌。只读预览从已取得的赛历读取模型输入。七联赛的事件保存在足球运行库，欧洲五联赛研究另有自己的事件记录。

机主对当前事件明确授权后，运行一次恢复操作。它在原扫描锁内追加本次决定并绑定暂停摘要。下一次自然扫描按原地址取数，新的拒绝会产生新的事件。运行绑定使用的解释器和检出应与扫描服务一致。

```sh
python -m polymarket_alpha_lab.papersim.football_scan --resume-calendar "$PAUSE_SHA256" --basis "$OWNER_DECISION"
```

## 其他采集来源的暂停与恢复

### PitchAPI

使用足球扫描服务的受管项目根目录和现行运行绑定执行以下命令。第一条只读本项目 PostgreSQL 的原始回执。出现 401、403、429 或明确的 HTML 拦截页时，所有 PitchAPI 端点共用一次暂停。输出列出 `since_utc`、`category`、`http_status` 和该拒绝回执的 `pause_sha256`。

```sh
python -m polymarket_alpha_lab.papersim.football_scan --pitchapi-status
```

机主对当前拒绝作出恢复决定后，将状态中的摘要和本次决定的依据交给同一入口。命令与数据请求共用来源锁，在原档中追加绑定该摘要的决定、数据库 UTC 时刻和依据。相同决定可以安全重试；新拒绝需要新的授权和摘要。返回 `active` 后，原有定时扫描在下一次需要数据时取数。FotMob 有自己的暂停与恢复记录。

```sh
python -m polymarket_alpha_lab.papersim.football_scan --resume-pitchapi "$PAUSE_SHA256" --basis "$OWNER_DECISION"
```

### 其他来源

在相应采集任务使用的检出和本地运行绑定中，分别查询 `football-evidence`（足球前向证据的 FotMob 详情）、`espn-finals`（两联赛 ESPN 终场）或 `gamma-reference`（Gamma 市场参考价）。每个来源有独立的拒绝和恢复记录。状态中的 `pause` 保留当时的原因、时刻和状态码。

```sh
python -m polymarket_alpha_lab.papersim.source_pauses football-evidence
python -m polymarket_alpha_lab.papersim.source_pauses football-evidence --resume "$PAUSE_SHA256" --basis "$OWNER_DECISION"
```

苏超两队订阅的名称分别为 `dundee-fc` 和 `hearts-fc`。指定新闻研究任务原有的受管数据库根目录。恢复后，下一个尚未封存的日窗按原时刻采集。

```sh
python -m polymarket_alpha_lab.papersim.source_pauses dundee-fc --repo-root "$STUDY_ROOT"
python -m polymarket_alpha_lab.papersim.source_pauses dundee-fc --repo-root "$STUDY_ROOT" --resume "$PAUSE_SHA256" --basis "$OWNER_DECISION"
```

每次新拒绝都要把当前摘要交给机主决定。机主明确授权时，将当前状态中的 `pause_sha256` 和本次依据传给同一来源。操作在对应采集锁内追加带时刻的恢复记录。返回 `busy` 时，待该轮采集结束再执行。状态变为 `active` 后由原任务在下一次到期时发出原请求；后续再被拒绝会生成新的摘要。
