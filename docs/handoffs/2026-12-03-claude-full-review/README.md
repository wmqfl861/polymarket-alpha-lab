# polymarket-alpha-lab 完整审核 · 2026 年 12 月 3 日

**Claude Code 判定提交 `3b9ead10` 未通过发布门禁，换版前应先关闭两项 P1。** 本轮共登记 13 项，P0 为 0，P1 为 2，P2 为 9，P3 为 2。默认离线全量有 1 项失败，单独复跑得到同样的结果。另一项 P1 来自对足球采集正常入口的独立复现。[Claude 最终裁决原文](adjudication-inline.md) · [测试回执](evidence/tests.json)

七份分册及最终裁决均由 Claude Code `claude-fable-5-2` 完成，思考等级 `max`，快速模式关闭。七份分册分别覆盖工程与冻结备线、策略运行、统计方法、足球、篮球、数据库、账本与投递。协调者对关键判断补做复验。Claude 收到的裁决输入先于默认全量的最终计数，本文补入最终 JUnit 回执及 SPLIT 原生核对。[八份模型回执](evidence/claude-receipts.json) · [验证范围](evidence/README.md)

## 换版前必须关闭的两项

**F1 · 数据库持久化检查在当前提交可重复失败。** 两个业务模块直接导入了冻结边界以外的驱动符号。篮球赛果归档导入 `Connection` 检查调用方已给出的连接类型和实例身份，足球赛后核验导入 `LockNotAvailable` 区分行锁忙。默认全量和单例各检出相同的两处。根据实际调用，问题发生在项目的导入限制和发布门禁，本轮未观察到这两行建立额外连接。修复可把类型判断和锁异常转换移到已有的受管数据库边界，验收时用原冻结检查和默认全量复跑。[失败断言原文](evidence/failing-test.txt) · [测试回执](evidence/tests.json) · [篮球调用](https://github.com/wmqfl861/polymarket-alpha-lab/blob/3b9ead10e95fd0f08084bbff0bbec4f92f8e184e/src/polymarket_alpha_lab/papersim/basketball_scan/college_result_archive.py#L29) · [足球调用](https://github.com/wmqfl861/polymarket-alpha-lab/blob/3b9ead10e95fd0f08084bbff0bbec4f92f8e184e/src/polymarket_alpha_lab/papersim/football_scan/research_finals.py#L268)

**F2 · 足球收盘证据采集收到明确拒绝后，仍把工作排回普通重试。** 在正式 CLI 使用内存数据库和模拟 HTTP 响应，详情来源返回 401 后，代码把拒绝写作 `source_pending`，安排 25 秒后再试。虚拟时钟第 0、10、26 秒运行三次，分别发出 1、0、1 次模拟请求，三次均报 `collected`，收盘报价均为 0。七联赛扫描暂停覆盖赛历、历史 xG 和首发，五联赛研究另有暂停记录。此项针对证据采集方**自己收到的拒绝**。建议记录拒绝、停止该来源的后续请求，并经有依据的人工操作恢复。此次复现没有访问 FotMob。[复现回执](evidence/football-proof.json) · [采集调用](https://github.com/wmqfl861/polymarket-alpha-lab/blob/3b9ead10e95fd0f08084bbff0bbec4f92f8e184e/src/polymarket_alpha_lab/papersim/football_evidence/collect.py#L71)

## 其余 11 项

| 编号 | 等级 | 已有证据及应处理的环节 |
|---|---|---|
| F3 | P2 | 五联赛研究启动时会检查暂停。当轮取上一赛季赛历遇拒后，后续详情仍可能继续。ESPN 终场、Gamma 市场参考、苏超俱乐部订阅各自的暂停缺少有回执的人工恢复入口。应分别限定来源范围。 |
| F4 | P2 | 英超大小 2.5 的一个既有准入范围在构造的暂停输入下仍得到 `existing_approved`。另一组输入的模型概率为 0.57、代理买价 0.50，扣费后优势 5.75 美分，历史回放通过已登记的四项价格检查，现役低进球风险要求 8 美分。五季评分前需要登记触线后如何执行，以及这档差异如何列报。 |
| F5 | P2 | 两个样本周中只有一周有入选，收益区间仍返回 `[−3, −3]`，4,000 次重抽中 3,031 次有效。正常周报入口拒绝 14 天范围。需按有入选的周计算并实现已登记的累计区间。 |
| F6 | P2 | 两场篮球合成输入中，首场抛异常后，当轮后续前向记录、终场重试和 NCAA 赛前 30 分钟采价均为 0。需把单场故障与各采集阶段隔离，并保留逐场失败原因。 |
| F7 | P2 | 在研究库和运行订单簿各注入一条晚提交、旧时间戳的记录，三个连续增量窗口各自通过内部校验，两条记录均漏导。相邻窗口累计数对比能检出差异。已发布的两窗行数和字节数衔接。 |
| F8 | P2 | 首份保留规则移除了 5,274 份本地源文件，试点做过单件 116,149 字节的同存储恢复，后续也有单文件恢复。仓库尚缺正式库全量在另一故障域恢复的凭证。中心 SQL 重装核对所有者、角色、触发器和授权等，函数体及视图定义缺少内容指纹。Claude 建议在下一次清理前补齐保管证据。 |
| F9 | P2 | 新报价认领代码及其测试允许有效期仅余 1 秒时提交，消息沿用原投递截止时间。送达时参考价可能已经过期。传输余量及其验证条件需要事先登记。 |
| F10 | P2 | 有通知补丁安装和自然分钟任务记录。仍缺实际调度入口与已安装文件摘要的完整对应关系。默认 pytest 发现范围还漏掉 `tools/` 下 12 个通知和报价测试文件，本轮分两组补跑。 |
| F11 | P2 | 欧洲研究库的 systemd 单元为 `oneshot` 并设置 `RemainAfterExit=yes`。数据库进程异常退出时，单元仍可能显示 active。需独立显示库可用状态。此结论依据单元定义，现场自愈未经演练。 |
| F12 | P3 | 两个 SQL 视图缺少 SPLIT 的单列计数。在两个独立 PostgreSQL 18.6 临时实例分别结算两笔，市场结算总数为 2，三种旧分类计数均为 0，队列及 Python 周评均保留净收益 0.280。重复结算新增为 0。 |
| F13 | P3 | 第一代 CLI 会静默忽略部分预测器和配置项，模型调用参数的读取与注释不一致。按冻结备线安排登记，待重新激活时处理。 |

代码位置、触发条件和修复时点均按编号保留在裁决中。F4、F5 应在正式五季评分前处理，F7 关系到下次增量导出，F8 关系到下次清理。[逐项裁决](adjudication-inline.md) · [策略复现](evidence/strategy-probes.json) · [篮球复现](evidence/basketball-probes.json) · [迟提交复现](evidence/storage-proof.json) · [通知与结算复核](evidence/notice-proof.json)

## 当前能够确认的业务表现

- **NCAA 推荐。** 12 月 3 日回执所列的前 24 小时，男篮、女篮入列均为 0。同库同一轮改用新读取逻辑后能取到男篮 24、女篮 44 个候选。女篮另有 42 场身份匹配、0 场通过合约条款，其中 4 场留有当时条款可供独立检查。另外，缺一天完整赛果会使该联赛当前评级暂时不可得。单场异常中断后续采价是另一项已复现的原因。现有材料无法把每一场未推荐都归因于同一处。[篮球分册](basketball-r2.md) · [定版业务回执](https://github.com/wmqfl861/polymarket-alpha-lab/blob/3b9ead10e95fd0f08084bbff0bbec4f92f8e184e/docs/paper-sim/design/fx-48/2026-12-03-scheduled-sports-repairs.json)
- **通知送达。** 一次合并四场的零元通知在提交时最早报价剩 0.429694 秒，21.855774 秒后得到未确认响应，按原尝试核查仍为 `unknown`。该次发生在 02:05:51 UTC 安装新补丁之前。02:06:05 有自然分钟任务完成对账的记录，补丁后新通知从提交到平台确认的整条自然回执、以及该四场的手机实收仍待证据。[时间线复算](evidence/notice-proof.json) · [安装记录](https://github.com/wmqfl861/polymarket-alpha-lab/blob/3b9ead10e95fd0f08084bbff0bbec4f92f8e184e/DELIVERY_PLAN.md#L5433)
- **共享库读取。** 两个项目的只读角色在全新 PostgreSQL 实例里同时读取同一已发布原件，返回的字节和 SHA-256 均一致。项目既有版本复用与按受众去重测试通过。本次没有测试生产中心的网络连通性、压力或备份恢复。[并发读回执](evidence/shared-native-probe.json) · [存储分册](storage-r2.md)
- **英超回测。** 现役足球模型、xG、闸门与上一轮审核的版本逐字节相同。公开开发集的 1,186 条记录和三份研究输入摘要可核对。按逐笔文件重算，冻结原型的收盘偏离覆盖 22/71，均值为每份 −0.7109 美分，人民币小额层覆盖 11/11，均值 −0.9064 美分。五季现役十变体完整评分仍缺可用的历史 xG，因此目前无法判定现役模型相对市场的增益。[逐笔核对](evidence/numeric-crosscheck.json) · [冻结源码校验](evidence/snapshot-and-syntax.json) · [阶段二登记与输入状态](https://github.com/wmqfl861/polymarket-alpha-lab/blob/3b9ead10e95fd0f08084bbff0bbec4f92f8e184e/docs/paper-sim/research/full-review-20261201/epl-production-scoring.md)

## 测试与覆盖

| 在受审提交上实际执行的范围 | 通过 | 跳过 | 失败 | 错误 | 退出码 |
|---|---:|---:|---:|---:|---:|
| 默认离线全量，45,756 项 | 45,129 | 626 | 1 | 0 | 1 |
| PostgreSQL 原生定向，47 个测试文件 | 771 | 0 | 0 | 0 | 0 |
| 已安装通知和报价脚本，3 个工具测试目录 | 71 | 0 | 0 | 0 | 0 |
| 按归档摘要还原的通知和报价脚本，4 个工具测试目录 | 26 | 0 | 0 | 0 | 0 |

默认全量使用 Python 3.12.3、pytest 9.1.1，于 2026-12-03 05:44:53 至 06:35:53 UTC 执行。原生定向使用同版 Python 和 pytest，以及 PostgreSQL 18.6。首次原生运行使用了系统 PostgreSQL 布局，出现 7 项失败与 4 项准备错误，换用项目登记的临时原生环境后重跑。表内分组有覆盖重叠。SPLIT 视图与共享库并发读取的独立实验证据另列。本轮没有执行同一提交的原生全量。[测试及重跑证据](evidence/tests.json) · [可复跑材料](evidence/README.md)

## 审核版本与分册

受审 `main` 为 `3b9ead10e95fd0f08084bbff0bbec4f92f8e184e`，Git 树为 `da6f5d3b67dc104a065619bf53f863410325a687`。固定公开归档中的 9,230 个文件均逐一核验，与 Git 路径及内容清单相符。上次完整审核基线为 `e27f6ce6577a2598a1b401859b426e7c87b1b5fe`，本轮增量 344 个文件。Claude 逐领域抽查正常入口、调用方、测试和历史回执。逐行覆盖范围见各分册。仓库内留存的现场回执与本轮合成复现分别列明，真实服务、业务数据库和手机均未进入本轮试验。[源码校验](evidence/snapshot-and-syntax.json) · [文件清单](MANIFEST.sha256)

| 分册 | 查阅 |
|---|---|
| 项目工程与冻结备线 | [Claude 分册](core.md) |
| 策略运行、准入与优化器 | [Claude 分册](strategy-runtime.md) |
| 统计方法与研究停止线 | [Claude 分册](statistics-inline.md) |
| 足球及公开来源 | [Claude 分册](football-r2.md) |
| NBA 与 NCAA 篮球 | [Claude 分册](basketball-r2.md) |
| 共享历史与本机数据库 | [Claude 分册](storage-r2.md) |
| 纸面账本、报价与消息投递 | [Claude 分册](delivery-r2.md) |
| 项目级最终裁决及分册更正 | [Claude 裁决](adjudication-inline.md) |
