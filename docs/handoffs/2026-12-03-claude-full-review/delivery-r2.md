# 分册结论：纸面账本、大小球兑付、消息投递及发布

**结论**：未发现 P0/P1。正式账本的入账、结算、SPLIT 0.5 兑付和费用有成套保护，没有找到重复入账或半笔落账的路径。问题集中在投递链：2 条 P2、3 条 P3，另有 1 起现场事件需机主核对。全程只读，未运行测试。

## 已发生的现场事件（非代码缺陷）

**12-03 四场合并零元通知未获确认。** 记录在 `docs/paper-sim/design/fx-48/2026-12-03-scheduled-sports-repairs.json:520-560`。
- 经过：一次提交，远端返回未确认，截止后回查仍为 unknown，未重发。
- 后续：下一轮 4 场全部按"已排队"去重，无新投递；其中两场在 02:00、02:15 开赛。
- 判断：符合"不确认不重发"和同场去重规则，但手机是否实收没有任何证据。
- 建议：机主核对手机并补记一条人工回执。

## 可复现的逻辑风险

**1. P2｜报价时效只在认领瞬间核对，没有余量（证据强）**
- 位置：`tools/sports_paper_handoff/focus_quote_expiry/quote-expiry.patch:75-89`、`:142`。
- 触发→结果：最早一档报价只剩不到 1 秒仍可认领，之后发送沿用消息截止（最早报价后 10 分钟或开球）。消息送达时报价可能已全部过期。
- 现场佐证：上述事件提交时最短剩余 0.43 秒，远端约 22 秒后才应答，消息截止比该报价到期晚 8 分钟。补丁的判定条件消除不了这种情况。
- 影响：零元观察，不动账本；机主看到的是过期参考价。
- 测试：`focus_quote_expiry/tests/test_focus_quote_expiry.py:110-121` 把"剩 1 秒仍认领、截止为 +9 分钟"断言为正确。`fixture_predictions/README.md:50` 写的却是"有余量的场次"，与代码不一致。
- 最小修复：认领和重组都要求剩余时效大于传输余量，可参照 `docs/paper-sim/runtime/scripts/weixin_delivery.py:158-160` 的 15 秒保护。是否把发送截止收紧到最早报价到期，由机主决定。
- 回归：剩余小于余量时不认领并触发重组，余量边界各一例。

**2. P2｜补丁到现场回执的证据链有断点（证据强；"现场走哪条链"为推断，证据中）**
- 缺摘要：`fixture_predictions/README.md:19,36,46` 为三个补丁登记了前后摘要，`:50` 的报价时效补丁没有，其测试里也没有。
- 缺部署回执：12-03 回执已带诊断码和诊断时刻，说明第一代投递诊断补丁当时在运行。第二代远端分类补丁和报价时效补丁没有安装时刻或自然轮回执，是否已部署无法从仓库判断。
- 摘要链不衔接：`docs/paper-sim/runtime/notification/entry.py:23-28` 固定的通知脚本前摘要与 `fx48/football_scan/source-map.json:187` 相同，但不在 README 那条链上，中间没有登记的变更。
- 后果：`entry.py:160-161` 每次运行都校验原件。若两处是同一份现场脚本，打过 README 补丁后固定入口会拒绝启动；若走固定入口，装入的版本又不含这些补丁。
- 现场走哪条链：12-03 的原因码属于技能目录发送链（`delivery_diagnostics/caller.patch:17`），不是固定入口的原因码（`weixin_delivery.py:69-72`），据此推断当时未走固定入口。
- 无法复现：通知脚本、发送器和正文渲染原件都不在仓库，这两组补丁的测试无法从本快照独立运行。
- 最小修复：登记两组补丁的前后摘要、安装时刻和一次自然轮回执；补上两条摘要链之间的变更说明；更新 `entry.py` 的固定摘要或标明该入口未启用。

**3. P3｜SPLIT 没进报表视图的分项（证据强）**
- 位置：`database/papersim/migrations/20261201133000_papersim_split_settlement.sql:13-25` 只放宽约束。`20261116000010_papersim_reporting_views.sql:96-122` 的金额列只有自然、退出、作废三组，`:403-413` 的分类计数也没有 SPLIT。
- 触发→结果：出现一笔 SPLIT 后，分项之和小于合计，按分项汇总会漏掉这笔盈亏。
- 已有保护：账本表本身正确，Python 报表有 split 计数（`tests/test_papersim_split_settlement.py:65-71`）。
- 修复与回归：新增迁移为两个视图加 SPLIT 列，不动旧迁移；含一笔 SPLIT 时断言分项之和等于合计。

**4. P3｜非 D1 结算不按 team 过滤（证据强；是否刻意未见说明）**
- 位置：`src/polymarket_alpha_lab/papersim/settle.py:1013-1016,1033` 只把 team 写进回执键。`store_psycopg.py:1202-1209` 的未结条目查询没有 team 条件，D1 路径有（`:1387`）。
- 触发→结果：以某队名义运行会结算全部球队的到期条目，回执记在该队名下。
- 影响：金额各按自身证据计算，仍正确且幂等；受影响的是归属口径。未见多队用例。
- 修复与回归：加载器加 team 条件，或把回执键改成全局；两队各一条未结，只结本队。

**5. P3｜人民币账本的赢和 SPLIT 金额没有库级约束（证据强）**
- 位置：`tools/sports_paper_handoff/fx50/migrations/20261129000000_existing_football_notify.sql:653-654` 只约束退款等于本金、输为 0。结算是原地更新（`sports_paper_portfolio.py:500-504`）。
- 已有保护：应用层计算正确且有测试（`tests/test_sports_paper_cny_portfolio.py:55-66`）。我按价格 0.40、费率 5% 手算核对：赢 36,408 分、SPLIT 18,204 分、费 437 分。
- 影响：风险仅在绕过应用层写库。
- 修复：迁移补两条 CHECK。

## 已核实的保护

- **正式账本**：`settlements.entry_id` 唯一，冲突不覆盖并逐字段比对，现金腿与结算同事务（`store_psycopg.py:741-743,1140-1194`），业务表拒绝改删。
- **SPLIT**：登记和写入两处都对已登记的终局原件复验，D1 计划阶段再验一次，手工 SPLIT 被拒（`split_settlement.py:71-111`、`store_psycopg.py:1142`）。
- **大小球**：足球、篮球都只收半球盘（`football_evidence/public_data.py:55,108-116`、`basketball_study/research.py:367`），不会走盘。篮球兑付还与交易所终局价对账（`sports_settlement/basketball.py:845-850`）。
- **同场幂等**：人民币账本主键为账户+运动+比赛，另有市场唯一约束，入账与结算都锁账户行。
- **保本率**：12-03 记录里的 7 个值逐一复算，均等于"卖价 + 费率×卖价×(1−卖价)"。

## 待核

- 微信正文里保本率和金额的显示舍入、正式赛前轮"先入账后发送"的顺序，都在仓库外的脚本里，本次无法核对。
- `split_settlement.py:106` 在缺 `closedTime` 时退用 `endDate`；测试夹具没有 `endDate`，这条分支未被测到。
- SPLIT 按持仓份额、自然结算按本金÷价格，两种口径的差额受 `20261115000100_papersim_v2_core.sql:174` 的 0.01 约束，轻微。

## 覆盖说明

- **实际打开**：
  - `papersim/` 下的 `ledger`、`settle`、`split_settlement`、`legacy_settlement`、`store`、`store_psycopg`、`sports_paper_portfolio`、`sports_paper_portfolio_store`、`sports_paper_pricing`、`gates`、`cli`、`fixture_predictions`。
  - `sports_settlement/{service,basketball}.py`、`football_evidence/{collect,public_data}.py`、papersim 三个迁移和 fx50 迁移。
  - `focus_quote_expiry` 补丁与测试、`delivery_diagnostics` 五个补丁、`notification/{entry.py,fixed-receipt.patch}`、`weixin_delivery.py`。
  - 12-03 证据文件和两个账本测试。
- **历史与现役**：`legacy_settlement.py` 在 `src` 内无引用，按历史归档处理。
- **未覆盖**：`evaluation_f.py`、`d1compare`、Windows 中转源码、其余补丁正文和大部分测试。真实业务库、微信和在线服务按授权未接触。
- **测试**：未运行，本会话只有 Read/Grep/Glob。两次较大范围的 Grep 超时或结果不全，已缩小路径重查。

PAL-REVIEW-END
