# 足球·公开来源·新闻分册（3b9ead10，只读静态审核）

**结论**：未见 P0。现役 `football_scan` 自身的"拒绝→暂停→凭摘要人工恢复"完整且有测试，但暂停只管住扫描一个入口；同一来源的其余详情入口不查暂停、也不记录拒绝。ESPN 终场链侧向核实无异常。测试未运行（仅有 Read/Grep/Glob）。

## 发现

**1. P1｜正式前瞻采集的 FotMob 详情入口不受暂停约束**（证据：静态路径完整，未执行）
- **位置**：`src/polymarket_alpha_lab/papersim/football_evidence/collect.py:71-83` `_get_match`（`except Exception: return None`），调用点 `:372`、`:493`、`:598`。`collect:800-833` 全程不读暂停记录。同类：`football_study/research.py:272-287` 把拒绝 `continue` 到下一联赛。
- **触发→结果**：扫描在 `football_scan/clubs.py:276-277,343-344` 落暂停后，采集仍按原节奏请求：临场价每 25 秒，结算前 6 小时每 5 分钟、之后每小时且无截止（`:789-796`，`:715-717` 无下界），4 线程并行。401/403/429 被吞成 `source_pending`。
- **影响**：账本数值不受影响，但"拒绝即停、人工恢复"在正式线结算口失效，且结算缺口与来源拒绝无法区分。
- **测试**：`tests/test_sports_football_detail_refusals.py` 只覆盖扫描内两处；采集侧未见拒绝用例。
- **修复**：`collect()` 入口读同一暂停记录，暂停时跳过 FotMob 并记 `calendar_paused`；`_get_match` 上抛拒绝并 `record_refusal` 后终止本批。
- **回归**：暂停态三阶段 0 请求；结算首个 429 后其余场次不再请求，重启仍暂停。
- **定级说明**：若机主把该暂停视为礼貌性约束而非硬控制，可降为 P2。现场是否由本仓库入口执行该任务待核。

**2. P2｜五联赛研究与运营盘口窗口的详情/固定窗口请求绕过暂停**（证据：强）
- **位置**：`euro_soccer_store.py:267-298` `fetch` 无暂停检查，只有 `fetch_calendar:308-352` 有。详情直发点：`euro_soccer_study.py:59-73`（每场至多 10 条历史加 1 条赛前）、`euro_soccer_capture.py:22-30,53-59`、`operating_sports_capture.py:131`（经 `tools/sports_market_windows/operating.py:74-82`，8 线程）。
- **触发→结果**：
  - 仅详情被拒、赛历走 10 分钟缓存时，拒绝被吞成 `unavailable_*` 缺口，每分钟重发（`deploy/systemd/user/pal-euro-soccer-study.timer:5`），永不暂停。
  - 某联赛赛历落暂停后，其余并行车道（`euro_soccer_study.py:227-229`）继续发详情。
  - 人工恢复后首个 tick 五条赛历并发，不是一次试探（`euro_soccer_store.py:333-336` 强制不走缓存）。
  - 仍带比赛标识的场次（研究联赛经 `football_scan/service.py:205-208` 保留）在首发窗口不查七联赛暂停，而同模块赛历 `operating_sports_calendars.py:52-90` 会查。
- **测试**：`tests/test_papersim_euro_soccer_store.py:343-393` 与 `tests/test_papersim_window_calendar_pauses.py` 只测赛历，后者第 98 行替掉了 `capture_fixture`。
- **修复**：把暂停检查与拒绝落盘下沉到 `fetch` 的 FotMob 分支；恢复后首请求串行。
- **回归**：详情 403 后落暂停，同 tick 后续 0 请求。

**3. P2｜三处暂停闩没有人工恢复入口**（证据：强，全仓检索只有读写点）
- **位置**：`football_scan/research_finals.py:23,436-438,460`（ESPN 终场）、`prediction_market_reference.py:26,345,389`（Gamma 市场参考）、`news_iteration_sources.py:152-170`（苏超俱乐部订阅，一次性封存槽）。`football_scan/__main__.py:22-35` 的恢复仅限 FotMob 赛历。
- **触发→结果**：一次 401/403/429 即永久停采。ESPN 侧一次带 HTML 的 5xx 也算（`research_finals.py:95-96`；`tests/test_papersim_espn_research_finals.py:481` 表明是有意设计）。暂停期间开赛且未绑定的英超/西甲场次落入终态 `no_pregame_binding`（`:307-310`），恢复后补不回。
- **影响**：恢复只能手改库，无摘要绑定、无依据留痕。
- **修复**：复用 `euro_soccer_store.calendar_state/recover_calendar` 链并加 CLI。
- **回归**：旧摘要不能解除新暂停。

**4. P3｜ESPN 已绑定场次无终止条件**（证据：中）
- `research_finals.py:187` 已绑定行不受 3 天窗限制，`:195` 还优先排最旧。
- 绑定后 Gamma 改队名而版本号不变（`service.py:199,238`）时，`_verify_binding:234-238` 永久冲突；延期场次每 6 小时（`:332`）无限重查。
- 失败关闭、无错数。建议加终态与上限。

**5. P3｜新闻与赛程的关联在赛历暂停时静默为空**（证据：中）
- `news_iteration_sources.py:62-72` 只认 1 天内的苏超赛历回执；五联赛暂停期间为空表，模型只能回 `fixture_id=null`，`news_iteration_facts.py:205-217` 不计缺口。
- 当日抽取失败的文章次日不再入选（`:199`）。

**6. 待核**
- `football_scan/service.py:196-198`：同队同时刻一旦标为延期/已开赛，后续 FotMob 明确回到 scheduled 也无法恢复。
- `news_iteration_facts.py:14,181`：12-07 前按"pilot"照常调用模型，是否在批准窗口内需机主确认。
- `news_iteration_codex.py:274-281,304-305`：常规通道沿用用户级 Codex 配置，未带 `--ignore-user-config`。

## 侧向核实通过（不计缺陷）
- **ESPN 读→写→查**：`research_finals.py:304-399` 赛前绑定（开球前落盘、同刻唯一场次）→ 终场（请求晚于开球、FT、2×45 分钟、无点球/总比分、两端点比分一致）→ `espn_fixture_results.py:127-223` 用封存原件重跑并校验回执。键含版本号，改期不继承旧绑定；更名映射受 `identity_as_of` 约束，不追溯。
- **新闻用模型**：每日至多 4 次起调、每小时 1 次，鉴权/限流/拒绝当日停（`news_iteration.py:26-27,187-217`）；先落预留再调用，超时压到当日午夜与窗口终点；外发仅固定提示词与 ≤512 字摘录。
- **赛后重放**：`fixture_predictions.py:201-235` 只用开球前观测。
- `clubs.py:18-23` 的家目录种子属原现场沿用安排。

## 现场事件（与逻辑风险分开）
`docs/paper-sim/research/full-review-20261201/runtime-466f13f2/natural-scan.json`：12-01 人工恢复约 54 秒后，五联赛同一时刻 401 并重新暂停。这是正常来源拒绝，不计缺陷；它说明触发条件真实存在，与第 2 条的并发相符，但文件本身不能证明请求数。

## 范围
- **打开的代表文件**：上述各文件；另有 `fotmob.py:108-473`、`football_scan/{calendar_access,database,lineups,public_data}.py`、`euro_soccer_{sources,team_news}.py`、`fixture_results.py:330-494`、`tools/sports_market_windows/{run_scans,dispatch_news_iteration}.py`、`tests/test_sports_football_scan_refusal.py`。
- **未覆盖**：`football_admission/*`、`euro_soccer_{markets,model,outcomes}.py`、`news_iteration_{scoring,nba}.py`、`adapters/sports.py`（冻结线）。现役扫描与采集任务的定时单元不在 `deploy/systemd`，调用频率未能核对。
- **测试**：未亲跑，未连接任何数据库或在线服务。

PAL-REVIEW-END
