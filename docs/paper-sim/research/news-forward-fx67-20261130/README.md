# 五联赛阵容预测的前向检验

FX-67 检验同一场 90 分钟胜平负中，阵容情景相对球队基线的 Brier 改善。登记采用首次远端读回的 UTC 为起点。该时刻、完整提交号以及登记原文的 SHA-256 保存在发布回执。[登记原文](registration.md) · [发布回执](publication.json)

## 登记时点的读数

此前已有 32 场具备可核对的胜平负前向分数。30 场有基线、阵容和市场三份分数，2 场只有基线和市场。32 场逐一列出联赛、对阵、比赛标识、开球时间、结果登记时间和两份原件的 SHA-256。新闻迭代程序在这批比赛开球前封存的预测为 0 场，首次运行回执中的比较来自历史重放。登记时新样本为 0 场，状态为采集中。[逐场清单](prior-scored-fixtures.json) · [登记时的报告](at-registration.json) · [首次运行回执](../news-iteration-20261130/first-cycle.json)

## 复算

在仓库根目录，将 `FX67_RESEARCH_ROOT` 指向现有欧洲研究库的登记根目录。以下两条命令按发布回执的时间还原归档，会话使用同一个只读事务读取预测和终场原件。

```bash
set -o pipefail
fx67_dir=docs/paper-sim/research/news-forward-fx67-20261130
PYTHONPATH=src python -m tools.analysis.news_forward_fx67 prior --study "$FX67_RESEARCH_ROOT" | cmp - "$fx67_dir/prior-scored-fixtures.json"
PYTHONPATH=src python -m tools.analysis.news_forward_fx67 report --study "$FX67_RESEARCH_ROOT" | cmp - "$fx67_dir/at-registration.json"
```

取得后续场次时，给 `report` 指定带时区的 `--as-of`。程序按封存时点选取证据，对照预测标识、原件哈希、比赛时间及终场结果，以 UTC 周为块计算区间。每个入选场次都有同窗封存的球队基线、阵容情景和市场。自适应加权的描述统计只使用当时另有加权预测原件的场次，单独报告分母。逐场结果同时保留这些原件的散列值。[复算程序](../../../../tools/analysis/news_forward_fx67.py) · [回归用例](../../../../tests/test_news_forward_fx67.py)
