# 两套全量测试

两次运行均使用 `main` 的提交 `4f8e1367cfd6aaddd4de95d5b48d6f6b069f2e81`，时间均为 UTC。

| 环境 | Python | pytest | 提供 PostgreSQL 软件目录 | 开始 UTC | 结束 UTC |
| --- | --- | --- | --- | --- | --- |
| 离线 | 3.12.3 | 9.1.1 | 否 | 2026-11-30 10:01:22 | 2026-11-30 10:56:27 |
| 原生 PostgreSQL | 3.12.3 | 9.1.1 | 是 | 2026-11-30 10:01:32 | 2026-11-30 12:56:14 |

| 环境 | 收集 | 通过 | 跳过 | 失败 | 错误 | pytest 退出码 | 执行器退出码 |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| 离线 | 45,443 | 44,858 | 585 | 0 | 0 | 0 | 0 |
| 原生 PostgreSQL | 45,443 | 45,349 | 94 | 0 | 0 | 0 | 0 |

原件的 SHA-256 见[汇总清单](summary.json)。

- 离线　[测试回执](full-r10-offline-4f8e1367cfd6.json) · [完整脱敏失败记录](full-r10-offline-4f8e1367cfd6-failures.jsonl)
- 原生 PostgreSQL　[测试回执](full-r10-native-4f8e1367cfd6.json) · [完整脱敏失败记录](full-r10-native-4f8e1367cfd6-failures.jsonl)
