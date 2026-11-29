# 默认测试中的足篮人民币模拟账本

`sports_paper_portfolio` 接受调用方已打开的 PostgreSQL 会话和模拟账本键。入账、手续费、结算和余额查询沿用已登记足篮运行版本的业务源码。模块可在没有 PostgreSQL 驱动的环境中导入，实际数据库写入使用项目的 psycopg 扩展。公开运行版本的还原程序把这些业务定义放回 `sports_portfolio.py`，连同原有启动入口和业务依赖一起核对完整文件的登记 SHA-256。[账本源码](../../../../src/polymarket_alpha_lab/papersim/sports_paper_portfolio.py) · [公开运行版本还原](../../../../tools/sports_paper_handoff/fx50/ordinary/restore_portfolio.py)

默认 pytest 收集两项业务入账与结算用例，以及七个读写入口的账本键回归。每个入口都要求显式传入账本键。用例核实，调用方省略账本键、传空值、传空字符串或仅传空格时，入口在访问数据库前拒绝操作。原生测试配置提供 PostgreSQL 18 软件目录，两项业务用例都在临时本地数据库中运行。夹具先核对结构原件，创建合成模拟账户，各测试独占一个数据库。离线配置沿用同一套原生数据库夹具的运行条件。[普通测试](../../../../tests/test_sports_paper_cny_portfolio.py)

- 一笔合成单以 0.40 计价，150.00 元的模拟金额含 4.37 元手续费，入账 364.077670 份（显示到六位小数）。同轮重试后再从新数据库连接读回，持仓数为 1，可用 9850.00 元，风险金额 150.00 元，权益 10000.00 元。
- 旧运行套件的四单结算用例和报价夹具原样复用。赢、输、退款、半额派彩分别为 364.08、0、150.00、182.04 元。原断言检查了过早结算、错误合约、重试、冲突结果、逐单及分运动盈亏。四笔结算后，可用余额与权益均为 10096.12 元，未平仓数为零。

在项目原生数据库测试环境中，从根目录运行默认收集命令。

```bash
POLYMARKET_ALPHA_LAB_RUN_NATIVE_PROJECT_POSTGRES=1 \
POLYMARKET_ALPHA_LAB_NATIVE_PG_PREFIX="$NATIVE_PG18_PREFIX" \
  .venv/bin/python -m pytest -q -k 'test_win_loss_refund_and_half_payout_use_original_contract or test_entry_persists_price_fee_units_and_cash_once or test_paper_account_key_required_before_database_access'
```

在提交 `661bf6bd` 上，默认测试树收集 45,081 项，按上述名称选中的 9 项在 PostgreSQL 18.6 上全部通过。离线配置按文件运行相同 9 项，7 项通过，依赖原生数据库的 2 项按夹具条件跳过。两次退出码均为 0。回执列出了每个用例、起止时间、Python 和 pytest 版本，以及原运行源码和还原结果的校验值。[两次测试的回执](2026-11-29-default-cny-ledger.json)
