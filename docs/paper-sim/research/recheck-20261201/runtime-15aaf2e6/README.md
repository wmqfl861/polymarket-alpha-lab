# 第十二轮运行版本全量测试与现场读回

两套完整测试共用运行提交 `15aaf2e689f1ca302da6fd20a1253e6429c948be`，均核对了 pytest、外层运行器和失败事件的结束记录。此轮受测版本包含 HTML 赛历拒绝处理、每周 FX-67 合格数和修订后的开发集与台账。

| 环境 | 通过 | 跳过 | 失败 | 错误 | pytest / 运行器退出码 |
| --- | ---: | ---: | ---: | ---: | --- |
| [默认离线](full-r10-offline-15aaf2e689f1.json) | 44,883 | 586 | 0 | 0 | 0 / 0 |
| [原生 PostgreSQL](full-r10-native-15aaf2e689f1.json) | 45,375 | 94 | 0 | 0 | 0 / 0 |

现场检出 `15aaf2e689f1ca302da6fd20a1253e6429c948be`。2026-12-01T02:28:10+00:00 的自然周期中，欧洲研究退出 0，运行盘口退出 0，5/5 个研究联赛的来源缺口为空。[现场版本](switch.json) · [自然扫描及五联赛逐项输出](league-gaps.json)

既有新闻定时派发生效，worker 在 2026-12-01T02:28:10.818976+00:00 开始、2026-12-01T02:28:12.415399+00:00 成功结束。截至 2026-12-01T02:28:14+00:00，两家订阅当日归档状态为邓迪 `archived`、哈茨 `archived`，当天新收到 3 个非存量版本。当天已封存成功提取回执。先导期累计成功提取 2 个版本，得到 0 条事实。[新闻任务](news.json) · [截至该时点的先导表](scottish-at-readback.json) · [FX-67 逐场进度](fx67-at-readback.json)

在仓库根目录用项目的 PostgreSQL Python 环境执行以下命令，`RESEARCH_CHECKOUT` 指向欧洲研究检出。

```bash
set -euo pipefail
export PYTHONPATH=src:.
evidence=docs/paper-sim/research/recheck-20261201/runtime-15aaf2e6
python -m tools.analysis.scottish_news_facts --study "$RESEARCH_CHECKOUT" --as-of 2026-12-01T02:28:14+00:00 --measurement-details | cmp - "$evidence/scottish-at-readback.json"
python -m tools.analysis.news_forward_fx67 report --study "$RESEARCH_CHECKOUT" --as-of 2026-12-01T02:28:14+00:00 | cmp - "$evidence/fx67-at-readback.json"
```
