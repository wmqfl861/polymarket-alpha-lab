# FX-57 运行版本与盘口原文

以保留分支的固定运行层底本 `bcce1b17f7263ab89859febfcb56188c295ab371` 和 11 月 28 日已发布候选 `151f4e4ab913e729b1bf47face6ceb1df285535d` 还原。先应用候选八个调用端的完整补丁，再以 [本轮差异](wire-retention.patch) 更新足篮共用的公开盘口读取入口及盘口证据，安装 [原文留存模块](paper_book_archive.py)。[十个文件的 SHA-256](SHA256SUMS) 覆盖全部源码变动和部署用适配器。

公开盘口的有限长 HTTP 响应先提交到现有足篮 PostgreSQL 的 `football_notify.paper_book_response`。响应体按 SHA-256 去重，SQL 约束校验原始字节。后续解析才能产生报价。价格证据同时绑定整批响应的 SHA-256、该方向在原始数组的位置、市场与方向身份、单个盘口按候选版本规则规范化后的 SHA-256。单盘口响应的位置为 −1。原始对象的字段保持原样，证据字段保存在报价记录里。旧数据和合成调用缺少响应引用时留空。

在仓库根目录运行以下命令。回归使用合成报价和临时 PostgreSQL。

```bash
git fetch --no-tags https://github.com/wmqfl861/polymarket-alpha-lab.git handoff/sports-runtime-20261123
fx57_tmp=$(mktemp -d)
.venv/bin/python tools/sports_paper_handoff/restore.py --release 2026-11-28-deployed "$fx57_tmp/release"
env -i PATH="$PATH" LANG=C.UTF-8 PYTEST_DISABLE_PLUGIN_AUTOLOAD=1 PYTHONDONTWRITEBYTECODE=1 \
  PAPERSIM_MANAGED_REPO_ROOT="$PWD" PYTHONPATH="$fx57_tmp/release/docs/paper-sim/runtime/scripts:$PWD/src" \
  .venv/bin/python -m pytest -q -p no:cacheprovider tools/sports_paper_handoff/tests \
  tools/sports_paper_handoff/fx57/tests tools/sports_paper_handoff/fx57_deployed/tests \
  tests/test_papersim_sports_paper_pricing.py
```

专项回归覆盖单盘口、多盘口、字节级重算、重复响应、解析异常及存储失败。定价沿用机主确认的卖一价，卖一挂量只用于计算容量分组。新表的部署由现有足篮库独立执行一次 `paper_book_archive.SCHEMA`。运行期间的报价读取只执行原文插入。
