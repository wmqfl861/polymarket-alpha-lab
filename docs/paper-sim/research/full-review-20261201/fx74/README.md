# FX-74 单场大小球扫描回执

2026-12-01 13:36:38 UTC，B1 在研究库写入 Coventry City FC 对 Ipswich Town FC 全场大小 2.5 的两个候选。扫描从已登记赛程匹配开球时间与两队，直接读取该场的 Gamma 主事件及 More Markets 事件。两条买方订单簿来自一次公开 CLOB `/books` 请求。两侧源报价距离决策时刻 8.709 秒，回执距离决策时刻 0.008 秒。

| 买入方向 | B1 候选编号 | 买一 | 卖一 | 250 美元深度、流动性、价格窗 | 新闻核验 | 扫描结论 |
| --- | ---: | ---: | ---: | --- | --- | --- |
| Over / YES | 1 | 0.55 | 0.56 | 均通过 | 缺少记录 | 拒绝 |
| Under / NO | 2 | 0.44 | 0.45 | 均通过 | 缺少记录 | 拒绝 |

缓存历史可重建现役十变体，模型原观测时刻为 09:01:21 UTC，超出登记的 25 分钟时效。模型分歧、最差变体优势和净优势三项记为 `null`。原始 B1 逐步判定和拒绝原因收在候选的 `gate_report`，其中另记研究账本余额不足。模拟入场 0 笔，正式并跑新增 0 天。[逐项回执](receipt.json)

提交 `c655efd94fd8089c4f25b225692b9e4aa3480eb7` 的干净检出执行了这次扫描。研究库成功回执编号 11，扫描编号 2。同一操作用 `--readback` 读回的 JSON 与初次输出逐字节一致。下面命令从同一研究库只读取价原件及候选记录。

```sh
python tools/scan_fixture_total.py --readback \
  --study-root "$STUDY_ROOT" --fixture-key 'gamma:epl:90114196' \
  --kickoff 2026-12-01T20:00:00+00:00 --line 2.5 \
  --config-sha256 c307b9c3addd5ad45689f5420583867224481f2ab9daff0ed9d39b05a4849335 \
  --operation-key fx74/2026-12-01/cov-ips-2pt5
```

本目录的 13:36 Gamma 与 CLOB 文件由对应封存响应原字节压缩。解压后的 SHA-256 和字节数与回执的 `originals` 相符。两侧订单簿的共同摘要为 `3edce8827585009d200dd0a1c50d5f8ba15daf5634201a778d85564df8593c91`。04:51 原件复用于合约方向与收盘窗口回归，该测试也覆盖两边代币交换数组位置的情形。[原件回归](../../../../../tests/test_papersim_named_soccer_total.py) · [50-50 兑付登记](../fx74-split-registration.md)
