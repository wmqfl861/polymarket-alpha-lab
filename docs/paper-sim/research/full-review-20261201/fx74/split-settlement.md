# FX-74 正式五五兑付的纸面结算

B1 在同一份已封存的官方 Gamma 原件里核对市场、条件和两枚代币。两方的正式兑付款都须精确等于 0.50，市场须已关闭且争议裁决标记为 `resolved`。原件的取得时刻和终态时刻须落在允许的持仓时间范围内。对结果为 Over / Under 的合约，方向依据原件的标签和真实代币对应，支持 Under 在前。合约条款里的五五措辞、交易中的中间价和提议中的裁决均不能出具结算。

对已封存的原件和既有模拟入场，可在项目环境中运行以下命令登记结算证据，再按原有流程执行 `papersim settle`。直接 Gamma 快照传正文摘要；现行单场采集分开保存回执和正文，传 HTTP 回执摘要，程序由它核对该次请求的 URL、时刻和正文摘要。命令从入场原行取得条件和双边代币，自动核对原件的摘要、来源和收件时刻，相同市场、原件与收件时刻会复用已有观察。

```bash
python -m tools.record_split_outcome --study-root "$STUDY_ROOT" \
  --team "$PAPER_TEAM" --entry-id "$ENTRY_ID" --snapshot-sha256 "$GAMMA_SHA256"
```

分类为 `SPLIT`，胜负为空。每笔收款为原行实际份数乘 0.50，毛盈亏为收款减本金，净盈亏为毛盈亏减已付入场费。结算行与唯一 `SETTLE_SPLIT` 现金行一起提交。每周评估单列 `counts.split`，并使用该笔的实际费用计算净收益。

构造回归 `test_fx74_registered_split_pays_half_the_held_shares` 同时覆盖 Over 和 Under。原生回归 `test_fx74_split_terminal_snapshot_books_one_cash_leg_per_held_token` 先排除四类无效原件，再让两笔持仓共享同一正式终态，分别核对收款 12.505 和 9.995、净盈亏 +2.395 和 −2.115，重跑后仍各只有一笔现金行。试验用的是临时 PostgreSQL 18 上的构造案例。
