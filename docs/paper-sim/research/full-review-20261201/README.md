# 第十三轮研究与现场证据

GitHub 于 2026-12-01 11:37:03 UTC 收到完整审核包的合并提交 `25bfccd9`，11:42:48 UTC 收到新研究事前登记 `afb28e2c`，12:28:25 UTC 收到 B1 五五结算的事前登记 `3db7f955`。研究登记覆盖 OPT-17b、17c、18、19a、19b 与 20。五条机主决定及其读回时刻在交付计划 §95.1。[公开推送回执](publication-events.json) · [研究登记](registration.md) · [机主答复](../../../../DELIVERY_PLAN.md#951-机主的五项答复与清理补记)

| 工作 | 已取得的资料 |
| --- | --- |
| FX-73、OPT-17 | [英超与七联赛对账、开发集、周评](strategy-results.md)。两批公开数均可对上。英超研究公式两个盘口及开发集候选的胜平负达到只记录条件。现役七联赛的最低样本尚未达到。 |
| OPT-17c 同批盘口 | [逐批价格与预测](book-results.md)。8 场有 24 个完整主盘口，3 场有同场现役预测和赛果。 |
| OPT-18 | [五季输入清单、原样模型及来源缺口](epl-production-inputs.md)。五份赔率原件齐备，Understat 首个热身赛季返回无法解析的网页。 |
| OPT-19a、19b | [让分盘换算误差](handicap-ceiling.json)与[同批次盘测量](book-results.md)。前者有 1,900 场，后者 352 个次盘方向中 1 个扣费和余量后仍为正。 |
| OPT-20 | [两本模拟账的逐笔收盘偏离](entry-closing.md)。冻结原型 22/71 笔，按覆盖率不足判“无法评估”。人民币小额 11/11 笔，均集中于同一开球周。 |
| FX-74 | [真实单场合约的候选、订单簿与拒绝原因](fx74/README.md)及[五五兑付登记](fx74-split-registration.md)。 |
| FX-75 | [清理类别、字节、决定原话及时间](cleanup.md)。 |

12 月 1 日 13:29:14 UTC 读回第 49 周容量。研究原件卷总计 207,929,917,440 字节，可用 66,000,482,304 字节（31.74%）。工程影子库与运行盘口所在卷总计 83,955,572,736 字节，可用 65,849,380,864 字节（78.43%）。近 24 小时研究快照的新增快照的存储内容合计 90,522,914 字节。同期 FX-67 登记后已合格 5 场。[分卷读数](capacity-week49.json) · [FX-67 时点读回](fx67-week49-to-date.json)

## 现场赛历、阶段二程序与到期交付

| 项目 | 读回 |
| --- | --- |
| FX-72 | 同一版本两套全量均通过，现场于 14:59:13 UTC 切换到 `466f13f2`。[全量与原生回归](runtime-466f13f2/suites.md) · [现场版本](runtime-466f13f2/switch.json) · [状态与恢复操作](../../../operators/european-calendar.md) |
| 恢复后的第一轮 | 14:59:15 UTC 的一次恢复指向 09:14 UTC 的原拒绝。FotMob 在 15:00:09 UTC 拒绝挪超 2026 赛历请求，HTTP 401 形成新的五联赛暂停。欧洲研究退出 1，同轮运行盘口退出 0。[原暂停](runtime-466f13f2/calendar-before.json) · [恢复](runtime-466f13f2/calendar-recovery.json) · [恢复后即时状态](runtime-466f13f2/calendar-immediate.json) · [再次暂停](runtime-466f13f2/calendar-after-natural-run.json) · [自然扫描](runtime-466f13f2/natural-scan.json) |
| 独立新闻采集 | 15:05:11–15:05:15 UTC，既有调度派发的新闻任务成功结束。本轮模型调用 0 次，登记与现场客户端均为 `codex-cli 0.172.0`。邓迪、哈茨当日订阅均已封存。[自然新闻任务与当日归档](runtime-466f13f2/natural-news.json) |
| OPT-18b/c | 十变体、WP-P4、联赛基线、收盘前与收盘代理价、周区间和逐场复算入口已发布。五个评分季和一个热身季的指定 xG 原件均缺，实际五季尚无评分。[阶段二程序与复跑](epl-production-scoring.md) |
| FX-74 五五兑付 | `SPLIT` 按实际持仓份数的 0.50 兑付，保留入场费，胜负留空，两侧持仓各自记录一笔现金。直接封存的正文和经 HTTP 回执找到的同一正式兑付，两种格式均通过原生测试。[结算与命令](fx74/split-settlement.md) · [定向测试的逐项回执](fx74/test-receipt.md) |
| 12 月 7 日与 14 日 | 新闻开窗的实际配置、两周的原表和重点表、每周 FX-67 与卷读数均已排入现有调度。两张表在四份自然周归档齐全后同时出具。[排程、取件与首次预检](calendar-delivery.md) · [已排程的导出器及复算命令](calendar-reader/README.md) |
