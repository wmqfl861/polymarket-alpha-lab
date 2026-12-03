# 五联赛赛历暂停与恢复

研究服务换版时同时安装 `pal-euro-soccer-study.service.d/database-readiness.conf`，沿用现有定时器。每次启动前，探针在十秒内打开项目登记的研究库并验证实例和角色。失败时本轮停在启动前，返回 69 并输出 `research_database=unavailable`。处理这项故障时检查现有数据库单元及研究库是否可用，待下次定时运行。下述来源恢复命令只用于已经登记的来源拒绝。

在研究检出运行以下命令，读取当天的 `calendar_source`。处于暂停时，`since_utc`、`category`、`http_status` 和该事件的 `pause_sha256` 同行输出。收到来源拒绝时，记录原件摘要并告知机主。五联赛共用这一来源状态，原定时器和独立新闻派发继续运行。

```sh
.venv/bin/python -m polymarket_alpha_lab.papersim.cli euro-soccer status --repo-root .
```

机主针对这一次暂停明确决定恢复后，将状态输出中的摘要和本次依据传给以下命令。依据用可公开的决定原话／时刻或记录编号。命令在现有扫描锁内核对当前事件，追加恢复时刻、依据和暂停摘要。若显示 `scan_already_running`，在当轮退出后重试。下一轮按原有调度请求。再次拒绝会形成新的暂停摘要，旧授权仅适用于它所引用的一次事件。

```sh
.venv/bin/python -m polymarket_alpha_lab.papersim.cli euro-soccer resume-calendar \
  --repo-root . --pause-sha256 "$PAUSE_SHA256" --basis "$OWNER_DECISION"
```
