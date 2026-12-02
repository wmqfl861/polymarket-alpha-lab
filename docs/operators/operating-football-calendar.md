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
