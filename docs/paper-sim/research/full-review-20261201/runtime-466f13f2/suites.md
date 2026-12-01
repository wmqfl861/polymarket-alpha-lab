# FX-72 两套正式全量回执

两套默认全量均测试 GitHub `main` 历史中的固定提交 `466f13f273785977b8edb118c5dcf9eb52e1abbc`，各收集 45,485 项。下表的起止为 pytest 自身记录，日期均为 2026-12-01，时区为 UTC。[离线原始回执](full-r10-offline-466f13f27378.json) · [原生原始回执](full-r10-native-466f13f27378.json)

| 套件 | 提交 | Python | pytest | 开始 UTC | 结束 UTC | 通过 | 跳过 | 失败 | 错误 | 退出码 |
| --- | --- | --- | --- | --- | --- | ---: | ---: | ---: | ---: | ---: |
| 离线 | `466f13f273785977b8edb118c5dcf9eb52e1abbc` | 3.12.3 | 9.1.1 | 12:01:48 | 12:53:22 | 44,897 | 588 | 0 | 0 | 0 |
| 原生 PostgreSQL | `466f13f273785977b8edb118c5dcf9eb52e1abbc` | 3.12.3 | 9.1.1 | 12:02:02 | 14:58:15 | 45,391 | 94 | 0 | 0 | 0 |

测试外壳的起止分别为离线 12:01:30–12:53:27 UTC、原生 12:01:33–14:58:52 UTC，两者退出码均为 0。原生运行的 PostgreSQL 为 18.6，psycopg 为 3.3.4。`prior.verify_profile` 对两套分别返回 `True`，核对了起始登记、固定提交、运行器和 pytest 失败采集插件摘要、收集计数、结尾记录及原生隔离环境。

两份原始失败流各为 66 字节，各含一条 `sessionfinish` 记录，`pytest_exit` 和 `failure_reports` 均为 0。两份文件的 SHA-256 同为 `e679794517d1253e3bcb46e0b1461c92ece24c043f137132754faaa8045ef82c`。[离线失败流](full-r10-offline-466f13f27378-failures.jsonl) · [原生失败流](full-r10-native-466f13f27378-failures.jsonl)

## FX-72 原生定向回归

原生定向 JUnit 在 14:17:51.947731 UTC 开始，`tests/test_papersim_euro_soccer_store.py::test_calendar_owner_recovery_repeats_without_changing_sealed_snapshots` 单项通过，耗时 19.000 秒。该 `testcase` 在原始 XML 中的类名为 `tests.test_papersim_euro_soccer_store`，结果子节点为空。原始 XML 的 SHA-256 为 `b3755bc85252dac7f1c10a533001ec72d18d58b1435c249208b371cfb684daa0`。[回归用例](../../../../../tests/test_papersim_euro_soccer_store.py)

用例对两次 HTTP 401 分别读回 `paused`、起始 UTC、`http_refused` 与状态码。暂停期间发往来源的请求数保持不变。恢复后下一次请求实际发出，第二次拒绝产生新的暂停摘要。上次授权对应的旧摘要无法恢复新事件，每次有效恢复都有对应暂停摘要、依据和时刻。测试在两个循环中重算并对照已有快照的字节摘要。[现场使用说明](../../../../operators/european-calendar.md)
