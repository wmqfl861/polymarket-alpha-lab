# 欧洲前向评分第 18 场 · 2026-11-29

截至 **12:55:28.501671 UTC**，五联赛已封存 37 场预览、20 场前向报价、19 场收盘报价和 18 场终场。与当天 01:23 UTC 的 17 场报告相比，新增 1 场有终场结果的土超比赛，另有 2 场只收到部分窗口。此次需更新的评分组为土超两个盘口各两个模型版本。[逐场封存时间和原文摘要](increment-1255.json) · [此前 17 场](README.md)

## Çorum FK 0–1 Kocaelispor

比赛于 10:30 UTC 开球。模型预测封存于 10:00:19.126265 UTC，前向和收盘的同批盘口原文分别在 10:00:19.383698 和 10:27:18.740519 UTC 收到，终场原文在 12:32:10.976471 UTC 收到。两版模型均选小 2.5 球。前向卖一为 0.50，收盘同侧买一为 0.49。两端费率均为 5%，按各自的报价计算，每份费用分别为 0.012500 和 0.012495，扣费价格变动为 **−0.034995**。

| 赛前模型 | 小 2.5 概率 | 市场小 2.5 概率 | 本场大小球 Brier，模型 / 市场 | 本场胜平负三向 Brier，模型 / 市场 |
| --- | ---: | ---: | ---: | ---: |
| 球队基线 | 0.557451 | 0.495000 | 0.195850 / 0.255025 | 0.815549 / 0.875671 |
| 阵容版 | 0.538503 | 0.495000 | 0.212980 / 0.255025 | 0.781603 / 0.875671 |

本场计入后，土超大小球两版各有 3 场具备赛果和两端价格。累计 Brier 为球队基线 0.226276、阵容版 0.234487、同场市场 0.235492，两版每份平均扣费价格变动均为 −0.048262。欧洲全部已齐终场中，大小球基线有 18 场配对、阵容版有 17 场。胜平负多向选边与并列规则尚待预登记，表内三向 Brier 直接从完整概率分布和终场赛果计算。所有登记组均低于 300 场，本次新增正式模拟准入 0 项。[原始 NBA 及首次欧洲评分](../forward-scores.md)

## 截点时另外两场的采集情况

| 比赛，开球 UTC | 前向批次收妥 UTC | 收盘批次收妥 UTC | 大小球两版共同选向及可成交价 | 截点记录 |
| --- | --- | --- | --- | --- |
| St.Truiden – Genk，12:30 | 12:00:16.395223 | 12:27:19.387451 | 小 2.5，前向卖一 0.40，收盘买一 0.39 | 终场待收。胜平负收盘批次的报价有效性检查未通过 |
| Eyüpspor – Başakşehir，13:00 | 12:30:18.613997 | 待收 | 小 2.5，前向卖一 0.36 | 收盘和终场待收 |

这两场的模型概率、已有报价、实际费率和每份费用在逐场文件的 `neighbors_awaiting_terminal_result` 中。缺少的记录保留为空。完整赛果评分只收录具有前向、收盘和终场的 18 场。新增 5 个实际盘口批次、条款、赛前资料与终场已从留存的 56 份不同公开响应、67 份 HTTP 回执及 6 份封存业务记录离线重建。研究库保留原文字节，逐场文件给出响应和收妥回执的 SHA-256。[逐场输入及有变化的四个评分组](increment-1255.json)

## 从两份冻结输入复算

在仓库根目录运行。命令核验原 17 场输入和评分的文件哈希，再调用已登记的评分器合并 4 行新增输入，逐项比对有变化的组并复算全部欧洲评分的 SHA-256。

```bash
python3 - <<'PY'
from hashlib import sha256
import json
from pathlib import Path
from tools.analysis.sports_forward_scores import report

folder = Path("docs/paper-sim/research/phase-zero-20261128/forward-20261129")
change = json.loads((folder / "increment-1255.json").read_bytes())
prior = change["previous"]
inputs = (folder / prior["input"]).read_bytes()
scores = (folder / prior["scores"]).read_bytes()
assert sha256(inputs).hexdigest() == prior["input_sha256"]
assert sha256(scores).hexdigest() == prior["scores_sha256"]
result = report({"rows": json.loads(inputs)["rows"] + change["rows"]})
updated = [row for row in result["cohorts"] if row not in json.loads(scores)["cohorts"]]
assert updated == change["updated_score_groups"]
encoded = (json.dumps(result, indent=2, sort_keys=True, allow_nan=False) + "\n").encode()
digest = sha256(encoded).hexdigest()
assert digest == change["cumulative_completed_europe_score_sha256"]
print(digest)
PY
```

累计评分 SHA-256 为 `8c42d5653eaa34ddf8b7e4304504080d3d7af53c9b8c8cee547b1f8404a1897d`。
