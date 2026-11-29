# 04 给本地 agent 的提示词（2026-11-30 审核，更正版）

这一版固定到分支上最后一个交付提交 `86fd6a34ce702922037901c8bbcdee921c628980`。此前的两版提示词（提交 `bb5375704f9538f9076821a8cac897f9e0f5a600`、`b511ffe8bf7c472d7c5d309834cfbb05a5a7f305`）作废，不要执行。改了什么，见 `README.md` 的更正记录。

下面"提示词正文"一节可以整段转发给本地 agent。它写下了交付提交号和清单校验值，所以这个文件不在清单的覆盖范围内，放在交付提交之后的下一个提交里。

两段脚本和那条推送命令在临时克隆里各测过正常和异常的情况。分支推送之后，两段脚本又原样对 GitHub 跑过一遍；那条推送命令只对临时仓库测过，审计方没有对 GitHub 的 `main` 执行它。

## 提示词正文

你是 polymarket-alpha-lab 项目的协调者。2026-11-30 凌晨我请云端审计方看了你们 11-28 晚上到 11-29 的工作，基线是 `2fc69b0560b073e05718ea335c05388872756e66`，被审核的 `main` 是 `3412f874680910964edcab761467aa879254c69d`。结论是通过：没有 P0、P1；审计方自己跑的离线测试 44,615 项通过、0 项失败、0 项错误，和你们的测点接得上；你们发布的五条离线复算命令和七个逐声明对照程序，审计方都复跑通过；两种市场基准的数字，审计方另写程序重算，逐位相同。回放入库、两种基准、FX-57 上线和留存、运行层进 `main`、运行库接管，这几件都认定成立。

还开着 3 条 P2、3 条 P3，都不挡通过。其中两条 P2 的源头在审计方上一轮自己的建议里，不是你们执行有误：价格变动分的口径，和采集验收的口径。审计方这一轮更正了它们，另外提了两项新的研究。按下面的顺序做。

仍然不要求计划、复审、PR 或 CI。每一步只说要成立的事实，和拿什么证明它成立。

### 1. 目标

1. 核对本包的完整性，把它合入 `main`。
2. 把四件要我定的事原样列给我（步骤 2）。
3. 更正两处口径：评分的第二项检验（FX-62），采集的范围和验收（FX-63）。
4. 开始两项不花钱的回看研究（OPT-13、OPT-12），然后在回放台上开始 OPT-5。
5. 把运行层并成一份（FX-48 续），登记留存容量（FX-64），补齐两处记录。
6. 采集照常。12-14 之后出两个完整周的新旧两张采集表，连同两套全量测试的汇总告诉我。

### 2. 已经完成、不要重复的工作

- 审核做完了，结论和证据在交接包里。不要重新审。
- 已经关闭、不要再动的：R9-3（回放程序）、R9-4（两种基准）。R9-2 里的三件事（FX-57 部署、盘口原文留存、运行层进 `main`）已经成立。回放、两种基准、Bet365 的对照都不用重做。
- 已经发布的东西保持原样：回放结果、两种基准、首批前向分数、各张周表、已封存的窗口原件。新口径的结果一律另出，和旧的并排，不回头改旧文件。
- 上一轮的交接包已经在 `main` 里（合并提交 `bc1ddcbe`）。
- 小额模拟维持卖一价，不要再提改入账价。`gates.py` 的四个阈值和原有的准入、晋级门槛不动。这一轮改的只有两处：OPT-4 新加的第二项检验，和 OPT-2 的验收。
- 2026-11-11 那份已作废的审核和交接仍然不要执行。

### 3. 固定版本与完整性校验

| 项目 | 值 |
| --- | --- |
| 仓库 | `https://github.com/wmqfl861/polymarket-alpha-lab`（命令里写完整地址，不依赖本地 `origin` 指向哪里） |
| 交付分支 | `handoff/phase-zero-review-2026-11-30` |
| 被审核的提交 | `3412f874680910964edcab761467aa879254c69d` |
| 交付提交 | `86fd6a34ce702922037901c8bbcdee921c628980` |
| 交付目录 | `docs/handoffs/2026-11-30-phase-zero-review/`，在交付提交上是 36 个文件（其中一个是上一版的提示词文件），git 树对象 `c62eda8b78b6ca162139730c36654396702c7e15` |
| 清单 | 该目录下的 `MANIFEST.sha256`：4772 字节，34 行，SHA-256 `37fad897fa2e5eb0188a9359f9790b1d88313c7427f9ac29724eadf1613af6d5` |

交付分支上有六个提交：三个交付提交，每个后面跟着一个提示词提交。后两个交付提交是审计方更正自己的建议和措辞，在同一个分支上往后追加，没有改写历史。以最后一个交付提交为准，下面固定的就是它。

把下面的命令保存成仓库之外的一个脚本文件，在仓库检出的根目录用 `bash` 运行。它只读取，不改动任何东西；任何一步不符都会以非零状态退出，这时停下来把输出报告给我，不要继续，也不要换别的来源代替。校验读的是 git 对象而不是工作区文件，所以不受换行符转换的影响。

```bash
set -euo pipefail
REPO=https://github.com/wmqfl861/polymarket-alpha-lab.git
DELIVERY=86fd6a34ce702922037901c8bbcdee921c628980
BASE=3412f874680910964edcab761467aa879254c69d
DIR=docs/handoffs/2026-11-30-phase-zero-review

# 1. a clean checkout, and the delivery commit is reachable from the retained branch
test -z "$(git status --porcelain)" || { echo "STOP: working tree not clean"; exit 1; }
git fetch "$REPO" handoff/phase-zero-review-2026-11-30
git cat-file -e "$DELIVERY^{commit}"
git merge-base --is-ancestor "$BASE" "$DELIVERY"
git merge-base --is-ancestor "$DELIVERY" FETCH_HEAD

# 2. the delivery touches nothing outside the handoff directory
test -z "$(git diff --name-only "$BASE" "$DELIVERY" | grep -v "^$DIR/" || true)" \
  || { echo "STOP: delivery changes files outside $DIR"; exit 1; }
test "$(git diff --name-only "$DELIVERY" FETCH_HEAD)" = "$DIR/04-local-agent-prompt.md" \
  || { echo "STOP: unexpected changes after the delivery commit"; exit 1; }

# 3. pinned tree, file count and manifest
test "$(git rev-parse "$DELIVERY:$DIR")" = "c62eda8b78b6ca162139730c36654396702c7e15" \
  || { echo "STOP: directory tree mismatch"; exit 1; }
test "$(git ls-tree -r --name-only "$DELIVERY" -- "$DIR" | wc -l)" -eq 36 \
  || { echo "STOP: file count mismatch"; exit 1; }
test "$(git cat-file blob "$DELIVERY:$DIR/MANIFEST.sha256" | wc -c)" -eq 4772 \
  || { echo "STOP: manifest size mismatch"; exit 1; }
test "$(git cat-file blob "$DELIVERY:$DIR/MANIFEST.sha256" | sha256sum | cut -d' ' -f1)" \
  = "37fad897fa2e5eb0188a9359f9790b1d88313c7427f9ac29724eadf1613af6d5" \
  || { echo "STOP: manifest hash mismatch"; exit 1; }

# 4. every file listed in the manifest matches its hash
git cat-file blob "$DELIVERY:$DIR/MANIFEST.sha256" | while read -r sum path; do
  actual=$(git cat-file blob "$DELIVERY:$path" | sha256sum | cut -d' ' -f1)
  if [ "$actual" != "$sum" ]; then echo "STOP: MISMATCH $path"; exit 1; fi
done
echo "handoff package verified: $DELIVERY"
```

预期的最后一行输出是 `handoff package verified: 86fd6a34ce702922037901c8bbcdee921c628980`。

### 4. 允许与禁止

**禁止**（前几轮的各条照旧，全文重述如下）

- 任何真实交易、账户认证、钱包、私钥、签名、下单相关的代码或操作；读取、打印、移动或提交任何凭据。
- 自行修改 GitHub 的仓库设置（可见性、分支保护、规则集）；没有我确认成稿就修改 `AGENTS.md`。
- 用改写历史或强制推送的办法去掉地址或邮箱；删除或强推任何 `handoff/` 开头的分支。
- 修改优化器规则的数字、降低登记的样本下限、扩大搜索空间，除非先报告我并重新登记。
- 修改冻结内容：四个闸门阈值、十变体集合、自检的十项检查、`tests/fixtures/papersim/` 下四个冻结夹具、已发布的评估回归数字；修改、删除或重放已有的迁移文件。
- 为了让测试通过而跳过、删除、放宽测试或规则。
- 修改 `main` 上 `docs/handoffs/` 下已有交接包的文件。
- 把服务器的地址、端口、机器标识、收件人标识，或者我的邮箱，写进任何文件、日志、提交说明或汇报。
- 引用我 11-26 那句"一概同意"去做成稿里排除的那几类事：真实资金、使用凭据、真实下单；仓库设置；根规则原文；对铁律的例外；在服务器或我的电脑上新增常驻服务。
- 用转述代替我的原话，去关闭或挪走一条审核条目，或者改变项目的范围。这类决定在库里放我的原话和时间。
- 把不同批次的报价拼成一场比赛的完整盘口。
- 为数据来源花钱，除非我单独说了。
- 改已经入账的旧模拟单的价格和盈亏。

**这一包新增的禁止**

- 在更正后的评分口径登记之前，按旧的第二项检验对任何一个模型做准入或停止的决定；在这之前也不要再跑优化器去搜参数。
- 改动或删除已封存的窗口原件、已发布的周表和评分文件。
- 不声不响地放宽报价时间的判定。新旧两种口径的结果并排发布。
- 为了给 90% 找分母，继续给重点联赛以外的联赛补赛历、对球队名称。这些联赛照旧采集，但不再为它们投入新的对照工作。
- 采集验收达到之前增加新联赛、新盘口；让新五联赛进入人民币账本。
- 让 OPT-5 的新模型上线，或者改线上任何一个模型的输入、参数、版本。OPT-5 只在回放台上做。
- 把 OPT-12、OPT-13 的历史结果当作准入依据，或者据此调整人民币账本。

**这一包允许的**

- FX-62、FX-63 涉及的评分程序、判定程序、报告和登记。研究检出的换版沿用现有定时器，不新增常驻单元。
- OPT-12、OPT-13：通过 Polymarket 的官方公开接口取已结算市场的资料和历史价格曲线，原始响应和回执先入研究库；使用已登记的收盘赔率文件。
- OPT-5 在回放台上的工作。
- FX-48（续）、FX-64 和两处记录的补齐。
- 固定时刻采集、欧洲研究、日常的研究和模拟照常。

### 5. 执行步骤

**步骤 0：核对并合入交接包**

1. 运行第 3 节的校验脚本。任何一步不符就停下，报告失败的那一步、预期值和实际值。
2. 校验通过之后执行下面的合并脚本。同样保存成仓库之外的脚本文件，在仓库检出的根目录用 `bash` 运行。它在一个新的本地分支上做合并，不推送；如果交付提交已经在 `main` 里，它会直接退出。

```bash
set -euo pipefail
REPO=https://github.com/wmqfl861/polymarket-alpha-lab.git
DELIVERY=86fd6a34ce702922037901c8bbcdee921c628980
DIR=docs/handoffs/2026-11-30-phase-zero-review
WORK=integrate/phase-zero-review-2026-11-30

test -z "$(git status --porcelain)" || { echo "STOP: working tree not clean"; exit 1; }
git fetch "$REPO" main
MAIN=$(git rev-parse FETCH_HEAD)
if git merge-base --is-ancestor "$DELIVERY" "$MAIN"; then
  echo "already merged into main: nothing to do"; exit 0
fi
if git show-ref --verify --quiet "refs/heads/$WORK"; then
  echo "STOP: local branch $WORK already exists; inspect it instead of running this again"; exit 1
fi
git checkout -b "$WORK" "$MAIN"
git fetch "$REPO" handoff/phase-zero-review-2026-11-30
git merge --no-ff --no-commit FETCH_HEAD
if [ -n "$(git diff --cached --name-only "$MAIN" | grep -v "^$DIR/" || true)" ]; then
  git merge --abort
  git checkout -
  git branch -D "$WORK"
  echo "STOP: merge would change files outside $DIR; aborted, nothing committed"; exit 1
fi
git commit --no-edit
git merge-base --is-ancestor "$DELIVERY" HEAD
echo "merged on local branch $WORK, not pushed: $(git rev-parse HEAD)"
```

3. 这个交接包只新增一个目录，不应有冲突；有冲突就停下来报告，不要强行解决。合并成功之后做 `git diff --check` 和你们惯用的秘密扫描，然后用普通推送把这个合并提交推到 `main`：

```bash
git push https://github.com/wmqfl861/polymarket-alpha-lab.git integrate/phase-zero-review-2026-11-30:main
```

推送被拒绝说明 `main` 在这期间动了。这时不要强推：先 `git checkout --detach`，再 `git branch -D integrate/phase-zero-review-2026-11-30`，然后重跑合并脚本，再推一次。必须用合并提交，否则交付提交不在 `main` 的历史里，第 3 节的校验以后就无法通过。

4. 合入后，在 `main` 上重跑第 3 节的校验，应当仍然通过。

**步骤 1：阅读**

按顺序读 `docs/handoffs/2026-11-30-phase-zero-review/` 下的 `README.md`、`01-review-report.md`、`02-remediation-and-next-steps.md`、`03-optimization-opinions.md`。审计方的两个复算程序在 `evidence/price_move_decomposition.py` 和 `evidence/independent_benchmark_check.py`，只用标准库，可以直接复跑。

**步骤 2：把要我定的事一次列给我**

原样列出下面四条，每条附一句你的现状说明。不要替我选。审计方的推荐照原样写在前面；你如果认为审计方的推荐有问题，把理由写在那一条后面，由我判断。

1. OD-AI：更正 OPT-4 的第二项检验。审计方推荐：价格变动拆成价格移动（两侧报价的中间价之差）、价差、手续费三个数分开报；第二项检验只看价格移动（按模型方向的均值大于 0，按周成块的 95% 区间下限大于 0）；共用同一个模型版本的联赛合成一组，每组至少 300 场；联合检验和原有准入门槛不变。原因：原口径把固定成本算进了检验，已发布的 60 场里没有一场的价格移动超过成本。
2. OD-AJ：更正 OPT-2 的范围和验收。审计方推荐：验收只对重点联赛做（欧洲五联赛、NBA、德国 BBL、人民币账本现在有准入的足球联赛）；齐全只看主盘口和账本在该联赛有准入的盘口；足球三个窗口、篮球两个窗口；分母取前向窗口开始时已经挂出主盘口的比赛；整批在窗口内收到即计入，时间戳旧的另标并举证；重点联赛合计每周不低于 90%、每个联赛不低于 75%，连续两个完整周；不靠前向数据的工作不再等这项验收。
3. OD-AK：两项不花钱的回看研究（OPT-12、OPT-13）现在开始。审计方推荐做。要不要为实时赔率付费，等 OPT-12 的结论出来之后另行单独问我。
4. OD-M：给 `main` 和 `handoff/**` 各加两条规则，禁止强推、禁止删除。这要我自己在 GitHub 上操作。这是第八次提出。

OD-AI、OD-AJ 改的是我在 11-28、11-29 亲口确认过的两处登记。我答复了，把原话带时间记入 `DELIVERY_PLAN.md`，照我说的办；我没有另外答复，就按审计方的推荐办，并在登记里写明"owner 未另行答复，按常设指示办理"。OD-AK 同样处理。

**步骤 3：FX-62，更正评分的第二项检验**

1. 报告里把价格变动拆成三个数分开列：价格移动、价差、手续费。价格移动指所选方向从前向窗口到收盘窗口，两侧报价的中间价之差，按模型方向计；价差指入场和收盘各半个；手续费指两端各一次。三个数相减就是原登记的"扣费净变动"，它照旧算、照旧列。哪个窗口只有一侧报价，这一场另列，不进这项检验。
2. 第二项检验改为只看价格移动，并报告"每 1 个百分点分歧价格移动多少"的斜率和区间。斜率用价格移动对"模型概率减前向中间价"做不带截距的回归。
3. 分组按"模型 × 盘口"合并共用同一个模型版本的联赛，每组至少 300 场；逐联赛的数字照列。合并组达标之后，自己两项点估计都为负的联赛不随组进入账本。
4. 每份报告附一行这一组的平均入场成本（半个价差加入场手续费）。
5. 用现有的 NBA 40 场和欧洲 20 场按新口径重出一份报告，旧数字并排。

**步骤 4：FX-63，更正采集的范围和验收**

1. 从准入表读出人民币账本现在有准入的足球联赛，连同欧洲五联赛、NBA、德国 BBL，登记为重点联赛名单。
2. 判定改为只看主盘口：足球看胜平负和大小 2.5，篮球看胜负（总分、让分等加时条款核实之后再算），再加上人民币账本在这个联赛有准入的盘口。同批的其他盘口照采、照留。
3. 足球的首发窗只对开赛前 30 分钟之前已经公布确认首发的比赛计数，没有公布的另列一栏。篮球按两个窗口算，赛前取不到首发的那类请求停掉。
4. 分母改为独立赛程里、前向窗口开始时已经挂出主盘口的比赛；没有挂牌的另列一栏。
5. 整批在窗口内收到就计入。报价时间戳比收到时刻早 5 分钟以上的单独标出，并拿证据说明是盘口这段时间没变，还是接口给了旧数据。`batch_book_missing_stale_or_invalid` 拆成缺边、时间旧、无效三种分别计数。
6. 11-30 和 12-07 开始的两周，用已封存的原件按新旧两种口径各出一张表。

**步骤 5：两项回看研究**

先 OPT-13，后 OPT-12。要求见 `03-optimization-opinions.md` 第 3 节，这里只重复三条硬要求：

1. 分档、时间段、要验的说法和结论怎么用，在取数之前写进登记，登记时间早于第一次取数。
2. 原始响应和回执先入研究库，再解析。
3. 结果只作描述。任何一条由它们得出的说法，都要用固定时刻采集到的可成交盘口做一次前向检验才算数。

**步骤 6：OPT-5 在回放台上开始**

三项目标不变（校准斜率 0.9 到 1.1；相对市场的差距缩小一半以上；联合检验里模型的系数不再为负）。基准用 Bet365 幂次去水，系数按五联赛合并算。建议排在步骤 5 之后。

**步骤 7：FX-48（续）、FX-64 和两处记录**

1. FX-48（续）：固定时刻采集的程序改为从 `src` 里的包加载赛事读取模块；原有用例里和 `src` 这七个包、数据库连接、人民币账本对应的那些，对着 `src` 的包运行，并且放进仓库；这之后项目的采集程序和测试不再引用平铺脚本目录。
2. FX-64：登记两处留存（运行库里的盘口原文，研究库里的窗口原件）现在各占多少、每天增长多少、所在磁盘还剩多少、照这个速度多久用完，写明到什么水位做什么。
3. 状态板上"运行提交的离线全量 44,601 项通过、546 项跳过"补上对应的原件；没有原件就改成有原件的那个数。以后全量测试里有失败，保留那一项的完整输出。

**步骤 8：采集照常，12-14 之后汇报**

采集不要停，也不用为了新口径重采。12-14 00:00 UTC 之后，出两个完整周的新旧两张表。

### 6. 例外处理

- 校验脚本任何一步不符：停下，报告失败的那一步、预期值和实际值。
- 工作区不干净：不要 stash，也不要丢弃已有的改动。先把手头的改动提交完，或者换到一个干净的克隆里执行；做不到就停下来报告。
- 合并有冲突：停下来报告，不要强行解决。
- 推送被拒绝：照步骤 0 第 3 条重做，不要强推。
- 重点联赛名单拿不准，或者你认为某个联赛该进该出：把名单和理由列给我，在登记之前定。
- 新口径算出来仍然大面积不齐：照实列出，按缺边、时间旧、无效三类报告我，不要再调口径去凑。
- 时间戳旧的报价拿不出"盘口没变"的证据：照旧标为时间旧，不计入，写明数量。
- 历史价格曲线取不到，或者粒度不够：写明能取到的范围和粒度，按能取到的做。取不到的不要用别的来源顶替。
- 某个公开接口拒绝或限流：停止对它的请求，报告我，不要换办法绕。
- OPT-12、OPT-13 的结果好看：不要据此准入或调整账本。照登记写的办法登记一次前向检验。
- 你认为审计方更正后的口径或目标值仍然不合适：把理由和你建议的值告诉我，在登记之前定，不要自己改了再做。
- 我的答复和审计方的推荐不同：以我的答复为准，原话入库。
- 你认为这份提示词里有一步做不到或者不该做：停在那一步，把理由告诉我，其余互不依赖的步骤照常做。

### 7. 完成之后告诉我什么

1. 步骤 0 的结果：校验脚本的最后一行，合并提交号。
2. 步骤 2 的四条，以及我的答复原话在库里的位置；没有另外答复的，写明登记的位置。
3. FX-62：更正后的登记文本；按新口径重出的报告，三个数分列，旧数字并排。
4. FX-63：重点联赛名单；缺口三分类的计数；时间戳旧的窗口的证据；停掉无效请求前后的请求数。
5. OPT-13、OPT-12：登记文本和登记时间；实际取到的样本量；各自的表；复算命令。
6. OPT-5：开始了的话，回放台上新旧模型的对比表。
7. FX-48（续）、FX-64 和两处记录的结果。
8. 12-14 之后：两个完整周的新旧两张采集表。
9. 一份全量测试的汇总，离线的一次，原生库的一次，跑在你报告的那个 `main` 提交上：提交号，Python 和 pytest 的版本，通过、跳过、失败、错误各多少，退出码，开始和结束的时间。审计方会自己再跑一遍离线的那部分来对数字。
