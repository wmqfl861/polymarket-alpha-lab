# OPT-18b/c 英超现役模型离线评分

五个评分赛季为 2021/22 至 2025/26，2020/21 供热身。登记提交 `afb28e2c0a09836a8b812bd7feb34bbe6b20d018` 于 2026-12-01 11:42:48 UTC 进入 GitHub main。12-01 核实的六份 Understat 原件可用数为 0，五季的实际评分、逐场结果和停止线判定待数据。下列工具已经用构造赛季跑通过。来源方的网页核实回执保存在输入说明中。[登记](registration.md) · [六季原件与来源状态](epl-production-inputs.md)

## 逐场预测

工具校核 `soccer_model.py`、`xg.py`、`gates.py` 的冻结字节摘要，在只读事务内识别六季取得回执、对应 xG 原件和五份已登记的 Football-Data CSV。两源以同一伦敦日期、同一对主客队唯一匹配，经赛果交叉核对后采用 Football-Data 的开球时刻。逐场文件保留 CSV 的原队名、xG 的队名和赛事编号、实际比分、盘口坐标、截止时刻及缺失原因。事后取得的 xG 可能有订正。日期对应的历史赔率也没有逐笔发布时间。[原件读取及绑定](../../../../tools/historical_replay/epl_production_scoring_inputs.py)

- **现役十变体**用开球前一小时已满 48 小时的历史，输出各变体的胜平负、大 2.5 及逐坐标中位数。胜平负中位数只在评分时归一。联赛基线由同一截止点的历史主客平均进球和现役比分网格计算。
- **WP-P4**按项目已有的完整轮次规则和 3 × 3 网格作内层选参，截止时间及 48 小时延迟与本次登记一致。若不足两个可作内层检验的轮次，程序沿用原有的 120 天、8 场回退。逐场保留选参的内层场次、候选损失、中心预测和项目已登记的九项扰动包络。Brier、对数损失、信息表取 WP-P4 已发表口径的中心预测。四项价格闸门使用其九项包络，闸门内部按现役规则取各方向的中位数。资料缺少有来源的比赛轮次时记录 `missing_published_matchweek`，现役十变体仍可单独评分。[WP-P4 原始选参](../../../../tools/wp_p4_walkforward.py) · [WP-P4 逐场回放](../../../../tools/historical_replay/epl_production_scoring_models.py)

## 得分、兑现与收盘偏离

每个模型分别与同场联赛基线、同场去水市场价计算 Brier 和自然对数损失，按赛季与总体列出均值、增益和配对区间。增益为参照损失减模型损失。胜平负 Brier 是三坐标平方误差之和，大小 2.5 Brier 取“大”方向的一项平方误差。信息表采用两组对数概率的条件回归。区间按 UTC 开球周整块重抽，信息表 400 次、种子 17，均值 4,000 次、种子 13。

收盘前平均赔率和收盘平均赔率各自按完整的一组赔率倒数归一。两者分别加 0.005 作代理买价。逐方向通过现役函数计算价格窗、变体分歧、最差变体的优势及扣除体育费和五五折扣的净优势。兑现表列出笔数、自称及实际净收益和区间，并按买价和净优势分段。实际净收益为买入方向兑付减代理入场价及体育费。档案中的新闻、流动性和可成交深度为未知。只对较早报价上满足四项的方向计算同方向收盘偏离，分别以较早归一概率和较早代理买价作差。输出保留可配对笔数、正向次数、均值和区间。[评分及闸门](../../../../tools/historical_replay/epl_production_scoring.py)

每个模型和盘口的 L1 读取收盘信息表，L2 读取收盘前兑现表。阈值按登记，顺序优先执行“只记录”。只有样本和区间都足以判定才标记触线，单周样本只有点估计。构造样本只用于确认算术与字段。[停止线与样本登记](registration.md)

## 离线复跑

在仓库根目录运行。`RESEARCH_CHECKOUT` 指向项目已配置的只读研究实例，`REPLAY_OUTPUT` 是尚未使用的结果目录。六季 xG 有缺口时命令列出缺少的赛季，以 2 退出。全季齐全并完成计算时一次公布 `epl-production-rows.json.gz` 和 `epl-production-scores.json`。汇总文件包含逐场文件字节摘要、冻结代码摘要和各季历史 xG 的取得时间、原件摘要、字节数。仅重算汇总时可直接将逐场文件作为输入。

```sh
.venv/bin/python -m pytest -q tests/test_papersim_epl_production_scoring.py
.venv/bin/python -m tools.historical_replay.epl_production_scoring \
  --study "$RESEARCH_CHECKOUT" --output "$REPLAY_OUTPUT"
.venv/bin/python -m tools.historical_replay.epl_production_scoring \
  --summarize-rows "$REPLAY_OUTPUT/epl-production-rows.json.gz"
```
