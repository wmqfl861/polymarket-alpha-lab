# 分册：主线策略准入、优化器、M2/M4 与回放接线

**结论。** 未发现 P0、P1。公布数字与仓库内结果文件逐项对得上，盘口天花板和亚洲盘确实只做测量。主要风险有两处：停止线没有接到实际产生入场的那一层；阶段二回放的"现役闸门"比现役少一档。现役十变体的五季评分尚未产出，两处都还没造成错误结果，现在修成本最低。

追的两条路径：
- 回放评分 → L1/L2 判定 → 足球准入 → 前向观察的 official/accepted。
- 入场 → 收盘偏离 → L3 暂停与晋级标准 C。

下文 `papersim/` 即 `src/polymarket_alpha_lab/papersim/`。发现 1–5 均为可复现的逻辑风险，不是已发生事件。

## 发现

**1. P2｜证据强｜停止线落不到实际入场层，既有白名单无法被数据暂停**
- **位置**：`tools/historical_replay/epl_production_scoring.py:144`（`stopping_lines`）；`papersim/football_admission/policy.py:132`、`:669`；`papersim/football_evidence/collect.py:419`；`papersim/scan.py:977`。
- **触发→结果**：L1/L2 的"只记录"只是回放结果文件里的一个字段，`src` 下没有读取方。七联赛 432 个既有作用域由常量 `EXISTING_SCOPES` 无条件置为有效，`_decisions` 在查暂停之前就返回 `existing_approved`。暂停只在 B1 扫描和新联赛分支（`policy.py:691`）生效。
- **影响**：现役模型一旦触线，或 B1 的 L3 锁存，前向观察仍记 official/accepted，小额账本模块也没有暂停入口，届时只能临时改源码。英超单联赛的证据对应 432 个作用域里的哪些，也没有登记。`DELIVERY_PLAN.md:4989` 写"`_decisions` 优先处理暂停"，与白名单分支不符。
- **测试**：`tests/test_papersim_epl_production_scoring.py:128` 只测阈值，没有"触线后准入变化"的测试。
- **修复**：评分出数前登记"模型×盘口 → 作用域集合"，并在准入状态里加数据驱动的只记录状态，由 `active_scopes` 从白名单扣除。
- **回归**：写入一条只记录决定后，该作用域的观察应为 shadow。

**2. P2｜代码事实强，影响待数据｜阶段二回放漏了现役的低进球风险 8 美分档，文档未披露**
- **位置**：`tools/historical_replay/epl_xg_asof.py:79` 调 `evaluate_candidate` 时未传 `under_risk`。现役路径都传：`papersim/pipeline.py:783`、`papersim/football_evidence/public_data.py:467`，门槛在 `papersim/gates.py:713`。
- **触发→结果**：大 2.5 方向，期望总进球低于 2.75 或两队近五场大球合计命中不超过 3 次，且净优势在 5 至 8 美分之间。现役拒绝，回放选中。
- **影响**：L2 在大小 2.5 上判的笔集不是现役规则会下的笔集，偏向未知。登记只列四项价格检查，结果说明把新闻、深度、流动性列为未知，没提这一档。
- **测试**：同文件 `:99` 只断言四项。
- **修复**：登记主口径不动，逐方向补记 `under_risk` 标志并加一张敏感性表，在取得 xG 原件前补登记。
- **回归**：构造净优势 6 美分、总进球 2.5 的大球行，应被标记并从敏感性表剔除。

**3. P2｜证据强｜周评只能算单周，登记的"累计区间"出不来**
- **位置**：`papersim/strategy_weekly.py:61-65` 限定不超过 7 天，行按开球时刻落在当周（`:119`、`:148`）；区间要求至少两个周块（`papersim/strategy_diagnostics.py:86`、`:106`）。
- **结果**：每份周评至多一个周块，两张表的区间恒为空。周文件只有汇总没有逐行，事后也无法跨周合并。
- **影响**：实际在入场的队列没有能积累成区间的前向读数，与 `registration.md:15` 不符。第 48 周人民币层 11 笔里只有 1 笔有可验证的入场中间价。
- **测试**：`tests/test_papersim_strategy_diagnostics.py:8` 只有单周构造。
- **修复**：加自登记日起的累计模式，同时输出当周和累计。
- **回归**：两周构造数据应得到非空区间。

**4. P2｜证据强｜规则边界，非新缺陷：缺收盘价时 L3 不触发，也没有覆盖率下限**
- **位置**：`papersim/evaluation.py:1447-1473`、`:1605`、`:905`；`papersim/queue_policy.py:22`。
- **触发→结果**：收盘偏离只在有收盘价的入场上算，入场数却按全部入场计。全部缺失时上界为空，永不暂停；部分缺失时直接用子集判。晋级标准 C（`evaluation.py:686`）和 OPT-20（`tools/historical_replay/entry_closing_marks.py:562`）都有 80% 下限，暂停没有。
- **影响**：同一份数据两种读法。冻结原型 22/71、上界 −0.625 美分，OPT-20 记"无法评估"，按暂停算式则会停。反过来，盘口没有双边报价时，唯一的前向停止线静默失效。
- **测试**：`tests/test_papersim_queue_policy.py:178`、`:227` 证明"未知不触发"是有意冻结的规则。
- **建议**：不改阈值，由机主决定是否在覆盖率偏低时加显式的"待核"提示。

**5. P3｜证据中强（由算式推得，未重跑）｜周块很少时的"95% 区间"其实是周均值的最小和最大值**
- **位置**：`papersim/strategy_diagnostics.py:99-115`；`entry-closing-summary.json` 的 `blocks: 3`。
- **说明**：三个周块重抽时，三次都抽到同一块的概率约 3.7%，大于 2.5%，所以两端分位数就是最小和最大的周均值。`entry-closing.md` 的 [−1.12, −0.625] 属于这种情况。登记只规定单周不报区间。
- **建议**：区间旁固定列出块数，过少时标注"块数不足"；下限数值由机主定。

**6. P3｜待核｜盘口天花板的余量量自英超博彩公司亚洲盘，用在了别的盘口种类上**
- **位置**：`tools/historical_replay/handicap_ceiling.py:97-113`；`tools/historical_replay/sealed_book_ceiling.py:128-154`。
- **说明**：0.91 美分量的是让分盘换算误差。19b 按登记测的是双方进球、其他大小线和球队总进球，这些盘口在独立泊松下的换算误差没有量过。这属于按登记执行，但日后登记 L4 时不宜把它当成已校准的余量。逐方向文件是压缩件，盘口构成我没有核对。

## 核对无异议
- 英超、七联赛、开发集、同批盘口、OPT-20 的公布数字与对应 JSON 一致；19b 唯一正差的算术成立。
- L1/L2 对三个研究模型的判定与表中数字相符；七联赛未达样本下限，未判。
- 天花板、亚洲盘、收盘偏离三个工具的输出在 `src` 下没有读取方；让分盘仍为 FLAGGED_ONLY；缺主盘或次盘的窗口保留在分母里。
- B1 闸门在缺报价、缺费率、缺新闻时均拒绝；影子角色不产生入场；`src` 下没有市场锚定校准层的代码，与"影子待证据"一致。

## 已发生的现场事件（非缺陷）
- Understat 原件不可解析，现役十变体五季评分为 0 份，停止线对现役模型尚未判过。
- B1 入场为零，M2 并跑 0/7 天。
- 赛历来源两次 401，五联赛研究暂停。

## 覆盖说明
- **打开的代表文件**：
  - `papersim/` 下：`gates.py`、`football_admission/policy.py` 与 `registry.py`、`football_evidence/collect.py`、`evaluation.py`（判据与队列评估段）、`queue_policy.py`、`strategy_weekly.py`、`strategy_diagnostics.py`、`optimize/shadow.py` 与 `policy.py`、`sports_paper_pricing.py`，以及 `scan.py`、`pipeline.py`、`cli.py` 的相关片段。
  - `tools/historical_replay/` 下：`strategy_tables.py`、`epl_production_scoring.py` 及其 `_models`、`_inputs`、`epl_xg_asof.py`、`handicap_ceiling.py`、`sealed_book_ceiling.py`、`entry_closing_marks.py`。
  - 文档与结果：指定的五份文档、`epl-production-scoring.md`、六份结果 JSON、`DELIVERY_PLAN.md` 第 80.7、86、88、94–95 节、`03-optimization-report.md`。
- **未覆盖**：
  - 人民币小额账本的入账调用端不在快照内，"触线后是否继续入账"只核到准入状态和账本模块这一层。
  - 各 `.json.gz` 逐行文件未解压。
  - `evaluation_f.py`、`optimize/` 的 runner、search、walkforward、registry、scorecard，准入的 calendar、inputs、windows、service，以及 `tools/historical_replay/` 其余文件未读。
  - 数据库实际行为未验证。
- **测试**：未亲跑，本次授权只有只读工具。测试情况来自阅读测试源码和仓库内的套件回执。

PAL-REVIEW-END
