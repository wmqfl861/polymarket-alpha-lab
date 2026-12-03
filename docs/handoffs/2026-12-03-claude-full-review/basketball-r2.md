# 篮球分册审核（提交 3b9ead10，只读）

**结论**：范围内未发现 P0/P1。NBA 结算（含加时赔付、取消对半、改期须双源确认）和大学篮球中立场对调，代码与测试一致。篮球正式模拟仓当前为 0（`research_only`），下列问题影响研究样本和逐场查询，不触账本。

## 重要发现

**1. P2｜一场异常使整分钟采样全失（证据强，有现场事件）**
- 位置：`src/polymarket_alpha_lab/papersim/sports_settlement/forward.py:160-169` 只捕获 OSError/ValueError/KeyError；同目录 `service.py:114-120` 把结算、职业采样、大学采价串行；`__main__.py:69-70` 整体退出。
- 触发→结果：任一场 `review` 抛其他异常，同分钟其余场次的前向/临场样本、结果重试和 NCAA T-30 窗口采价都不执行（大学采价仅可能被完整扫描补到）。
- 现场：回执 `previous_24h` 记 91 次失败，涉及 13 个前向、8 个临场窗口。导入根因已修，隔离未补；`service.py:92-107` 的结算循环同型。
- 测试：无。修复：`_review` 兜底为 `review_unavailable` 并记异常类型，三段各自隔离。回归：注入一场抛 AttributeError，断言另一场仍落样、大学窗口照常。

**2. P2｜NCAA 评级链单点（证据中强，逻辑风险，未见发生）**
- 位置：`src/polymarket_alpha_lab/papersim/sports_settlement/college_forward.py:12-28,62-74,81-102,363-380,409-411`；`src/polymarket_alpha_lab/papersim/basketball_scan/prediction_report.py:179-195`。
- 触发→结果：某个比赛日永远不“成熟”（一场停在非终态、女篮提前终止 period<4、分节合计不符、当日事件数≥200），该日不入库。全联赛新预测一律 `history_gap`，当前评级重算返回空，已冻结预测约两天内全部过期。
- 影响：男篮或女篮整线停摆，代码内没有跳过或人工确认的出口。
- 测试：无。修复：逾期不成熟的日子给出逐场诊断并提供登记式剔除；实时记分板上限 200 与封存解析的 1000 对齐。回归：构造含一场不合格终场的比赛日。

**3. P3｜首次冻结后中立场/主客修订不再复核（证据中）**
- 位置：`college_forward.py:172-185,394-396,437-448`；`prediction_report.py:232-236`。
- 触发→结果：ESPN 改中立场标记或对调主客，而盘口修订号不变。逐场查询沿用旧主场加成（55 分评级，至多约 8 个百分点）；T-30 采价 UPDATE 命中 0 行且不记缺口；完赛永远挂起，不进表现统计。
- 按 README 和配套测试，零元重点入口有当轮复核，不受影响。现有测试只覆盖匹配函数拒绝。
- 修复：扫描时复核已预测行的编号、主客和中立场，不一致记缺口。

**4. P3｜两版 NBA 模型耦合，“主模型”口径不一（证据强）**
- 位置：`src/polymarket_alpha_lab/papersim/basketball_scan/league_feed.py:235-246`；`src/polymarket_alpha_lab/papersim/basketball_study/research.py:919-939`；`sports_settlement/forward.py:22-26,142-145`；`prediction_report.py:150-151`；`src/polymarket_alpha_lab/papersim/retained_fixture_predictions.py:136`。
- 事实：评级版只在 v1 快照成功后生成，准入的 A、C 门也读 v1 快照。v1 失败时两版同时消失，`nba_ratings_failures` 仍为 0。前向研究的完整性和配对只认 v1，逐场查询优先展示评级版，正式模拟按获准范围二选一。
- 影响：保守失败，不致错单；但查询概率与样本、模拟所用版本可能不同。`sports_settlement/models.py:11` 与 `basketball_study/models.py:19` 的同名 `ratings` 指向不同模块，是 12-02 事故的同类隐患。
- 测试：有双版共存和准入用例，无 v1 失败用例。修复：输出顶层选用版本，v1 缺失时给评级版明确原因码。

**5. P3｜研究样本只能证明“同窗口”，不能证明“同批”（证据强）**
- 位置：`src/polymarket_alpha_lab/papersim/sports_settlement/basketball.py:485-493,514-529,587-600`；`college_forward.py:144-160`。
- 触发→结果：批量缺一侧时回退单取；两侧只要求时间差不超过 5 分钟；响应摘要和序号仅在正式模拟分支写入观察。NBA 前向/临场和 NCAA T-30 样本无法从记录反查两侧是否同一响应。
- 测试：现有用例只断言窗口。修复：非模拟观察也写入响应摘要，并标明是否同一响应。

**6. P3｜零元观察提交时报价余量 0.43 秒（现场事件，证据强）**
- 位置：`docs/paper-sim/design/fx-48/2026-12-03-scheduled-sports-repairs.json` 的 `combined_delivery`；`tools/sports_paper_handoff/focus_quote_expiry/quote-expiry.patch:172-173` 只判 `until <= now`。
- 结果：有效期从盘口自身时间戳起算 120 秒。四场合并消息提交时最短余量 0.43 秒，远端约 22 秒后返回，平台未确认。金额为 0，逐场查询如实显示未确认。
- 修复：提交前要求最小余量，或正文标明历史参考价。

## 核对通过与非缺陷
- **女篮**：回执 42 场匹配、0 场合约通过，抽样 4 场无胜方条款、无含加时表述。`basketball_study/research.py:297-307,331-336` 和 `college_forward.py:136-143` 按登记规则拒绝，属来源条款缺失，不是代码缺陷。局限：仅 4/42 有当时合约原件。
- **首次冻结与当前评级**：冻结行不改写，重算只在内存并标 `registered_model_current_ratings`。表现统计用首冻概率，T-30 用采价时概率（`college_forward.py:417-432,481-488`；`tests/test_papersim_basketball_prediction_report.py:106-154`）。
- **正例**：回执 7 个报价的含费保本概率与 `src/polymarket_alpha_lab/papersim/fees.py:147-156` 的公式逐一吻合，双边模型概率和为 1。
- **边界**：`tests/sports_runtime/test_basketball_feed.py:158-194`（加时、取消、改期）；`tests/sports_runtime/test_weekend_college_forward.py:130-221`（中立场对调）。
- **既定安排**：NBA 前向窗口 `complete=0`（大小分缺含加时条款）、最优卖价口径、`research_only` 抑制。

## 待核
- `src/polymarket_alpha_lab/papersim/fixture_predictions.py:216-223`：赛后回溯按首冻时刻重算，可把开赛时已过期的预测显示为 `retained_pregame_model`，是否刻意。
- 结算重试无终态：`forward.py:247-253` 每 30 分钟永久重试；`service.py:98-100,108` 长期 `awaiting_source` 仍报 `complete`。
- `fixture_predictions.py:97-102`：仓位查询未按账户键过滤。

## 覆盖说明
- **实际打开**：
  - `fixture_predictions.py`、`fixture_results.py`、`retained_fixture_predictions.py`
  - `basketball_scan/` 的 `prediction_report`、`college_prediction_gaps`、`college_result_archive`、`focus_input_reader`、`models`、`nba`、`forward`、`service`，以及 `league_feed` 170 行后
  - `sports_settlement/` 的 `forward`、`service`、`college`、`college_forward`、`models`、`public_data`、`__main__`，以及 `basketball` 大部
  - `basketball_study/` 的 `public_data`、`book_archive`，以及 `research`、`models`、`nba_ratings` 部分
  - `ncaa-focus.patch`、其 README 和测试，`quote-expiry.patch` 片段，回执 JSON，5 个测试文件
- **真实调用方**：`sports_settlement/__main__.py:68`、`basketball_scan/service.py:64`、`focus_input_reader.py:43`、`fixture_predictions.py:458-459`。
- **未覆盖**：通知端外部脚本（仓库只有补丁）、`prediction_market_reference.py`、`espn_fixture_results.py`、BBL/欧洲杯细节、`basketball_study` 其余文件、fx48/fx57 工具。无 git，未与上次版本逐行比对。
- **测试**：未亲跑，回执中的 257 项通过未独立验证。只用了 Read/Grep/Glob，无工具失败。

PAL-REVIEW-END
