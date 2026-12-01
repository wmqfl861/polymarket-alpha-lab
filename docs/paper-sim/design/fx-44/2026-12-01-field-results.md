# 12 月 1 日英超研究取价与 M2 进度

## 从赛季盘口定位到单场盘口

04:36 UTC，独立研究团队在受管 PostgreSQL 登记了交易所报价年龄最多 300 秒、原件收件年龄最多 60 秒。04:42 UTC 的英超标签采集收到 13 页赛事和 200 份订单簿。13 个赛事都是冠军、排名、欧战资格或球员赛季统计等长期盘口，406 个合约都没有比赛开球字段。分页达到既有数量上限，观察范围止于这 13 页。200 份订单簿中，123 份同时满足双边正挂量与两个时钟要求，61 个合约的两个方向均合格。[事前登记](2026-12-01-research-book-age.md) · [13 个赛事原名、时钟与排除数](2026-12-01-research-book-age.json)

同一研究团队的 B1 普通准备入口重读封存输入，生成 0 个单场候选、0 笔模拟入场、0 笔资金变动。冻结侧预检验证了同批原件和两个旧版本归档，留下未具备执行条件的回执。时效登记绑定到这支研究团队及其准备输入，冻结预检接收的原始批次本身没有正式比较范围或相应时效登记。[扫描与预检回执](2026-12-01-research-book-age.json)

04:46 UTC 已在 GitHub 登记改用开周前的独立赛程，选定考文垂对伊普斯维奇（比赛 `5795539`，20:00 UTC 开球）及全场大小 2.5 合约 `7292559`。04:51 UTC 依序取得 Gamma 比赛、Over 订单簿、Under 订单簿三份原件。两侧的交易所时间都是 04:50:59.686 UTC，到研究文档封存时均为 4.476073 秒。两个方向的数字代币标识、结算条款、买一卖一和挂量分别从各自原件核对。[单场事前登记](2026-12-01-epl-fixture-intake.md) · [逐侧原件与收件回执](2026-12-01-epl-fixture-total.json)

| 合约方向 | 买一价 / 挂量（份） | 卖一价 / 挂量（份） | 250 美元模拟买入均价 | 模拟可得份数 |
| --- | ---: | ---: | ---: | ---: |
| 大于 2.5 球 | 0.56 / 13,443.65 | 0.57 / 10,200.61 | 0.57 | 438.5965 |
| 小于 2.5 球 | 0.43 / 10,200.61 | 0.44 / 13,443.65 | 0.44 | 568.1818 |

两版各自读取相同的完整原始卖盘，使用各自的 `gates.walk_book` 和默认 250 美元金额。足球冻结版本 `1a2760bc` 的源码逐字节匹配研究库封存的 tar 和该提交的 Git 文件，研究版本取自现场提交 `15aaf2e6`。两个方向的均价、可买份数、成交金额和最优价上方两美分内的深度均一致。这项纯函数复算覆盖订单簿定价，实际下单数为零。[两版源码摘要、输入及逐项输出](2026-12-01-epl-book-depth.json)

Gamma 在该场返回大写的 `EPL` 标签。提交 `98571b2f` 修复了国内联赛大小球观察记录对标签大小写的处理，也验证了混入杯赛或多个联赛时仍会拒绝。该合约使用字面 Over、Under，并约定某些情况下每份兑付 0.50。当前 B1 对这类合约保留观察记录，选择买入侧和正式结算仍缺对应支持。专项离线 64 项、独立 PostgreSQL 的完整准备扫描模块 14 项均通过，分别为零失败、零错误、零跳过。[修复源码](../../../../src/polymarket_alpha_lab/papersim/prepare_capture.py) · [测试与现场读回](2026-12-01-verification.json)

## 后续窗口和阶段条件

05:09 UTC，从日常任务使用的只读运行库查到这场比赛，赛程编号、主客队编号和开球时间与独立赛程一致。现行分钟调度中，英超前向取价从开球前 25 分钟起，收盘取价从开球前 3 分钟起。本场预计分别从 **19:35、19:57 UTC** 起采。实际结果由既有任务保存，以收包回执为准。[运行清单读回](2026-12-01-verification.json)

前 28 小时的 17 场重点联赛已开赛比赛均已挂牌，其中 14 场的适用窗口齐全。意甲两场、西甲一场缺少大比分总进球或球队进球附加盘口的可成交边。三场的胜平负、大小 2.5 主盘都有双侧报价。重点覆盖的正式目标为每周合计至少 90%、每个有挂牌比赛的重点联赛至少 75%，连续两个完整周。12 月 7 日 00:00 UTC 首周结束，12 月 14 日 00:00 UTC 满两周。独立的 FX-67 阵容检验截至 05:05 UTC 有 5/300 场。[逐场、逐窗与缺边合约](../../research/fx63-20261130/2026-12-01-opening-windows.json) · [周覆盖规则](../../research/fx63-20261130/README.md) · [FX-67 读数](2026-12-01-verification.json)

优化器第二阶段依赖 M2 切换后的真实扫描及后续周报。正式 D1 并跑仍为 **0/7 个合格 UTC 日**。本次独立研究库有 1 条区间登记、0 条正式班次登记。普通命令仍会在冻结侧执行器未接入时返回 `frozen_run_executor_not_wired`。正式采集需要指定实例和事前登记的自然班次，两侧还需在同批原件上覆盖模型输入、候选、买入侧和现金核对。四个历史案例在此前清点中为 **0/4 具备完整原件**。本次订单簿的两版复算贡献 0 个正式并跑日。[M2 与优化器阶段条件](../../../../DELIVERY_PLAN.md) · [本次库内登记数](2026-12-01-verification.json) · [D1 现场缺项](2026-11-29-d1-field-readback.json) · [正式运行要求](../d1-frozen-preflight-plan.md)

## 复算

从仓库根目录运行，`RESEARCH_CHECKOUT` 指向保存原件的项目研究实例。以下四条只读取已封存记录，可在取价窗口结束后重复执行。使用带项目依赖的 Python 和 Bash。

```bash
set -euo pipefail
export PYTHONPATH=src
fx=docs/paper-sim/design/fx-44
focus=docs/paper-sim/research/fx63-20261130
python -B "$fx/read_research_book_age.py" --study-root "$RESEARCH_CHECKOUT" | cmp - "$fx/2026-12-01-research-book-age.json"
python -B "$fx/read_epl_fixture_total.py" --study-root "$RESEARCH_CHECKOUT" | cmp - "$fx/2026-12-01-epl-fixture-total.json"
python -B "$fx/compare_epl_book_depth.py" --study-root "$RESEARCH_CHECKOUT" | cmp - "$fx/2026-12-01-epl-book-depth.json"
python -B "$focus/read_opening_windows.py" --study-root "$RESEARCH_CHECKOUT" | cmp - "$focus/2026-12-01-opening-windows.json"
```

标签报告可加 `--books` 逐份核对 200 个代币的时钟与原因。FX-67 读数可用 `python -m tools.analysis.news_forward_fx67 report --study "$RESEARCH_CHECKOUT" --as-of 2026-12-01T05:05:00+00:00` 重算。[复算结果摘要](2026-12-01-verification.json)
