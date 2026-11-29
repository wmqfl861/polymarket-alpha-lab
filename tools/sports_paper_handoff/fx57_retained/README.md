# 足篮公开盘口解析修复

原文留存器把合约方向、整批 SHA-256 和批内位置交给报价调用方。严格解析器要求顶层对象是普通 JSON 字典。足球前向取证、足球卖一和篮球卖一这三个调用端现在把项目自有的 `RetainedBook` 顶层复制为普通字典，再调用原解析器。观察和定价仍从原对象取证。其他对象继续接受解析器自身的类型、字段和有效期检查。

[已发布受管输入的三个文件哈希](before.sha256) 包含 FX-50 的数据库检查。[本次差异](parse-retained-quotes.patch) 只修改三个盘口读取位置。[还原后哈希](after.sha256) 可逐一核验。

## 独立复跑

在项目根目录运行。需要已保留的 `handoff/sports-runtime-20261123` 的 Git 对象、项目测试解释器及本机 PostgreSQL 18 测试程序。以下命令在新建的临时目录复原源文件，测试账户使用新建的临时 PostgreSQL 实例。

```bash
fx57_tmp=$(mktemp -d)
.venv/bin/python - "$fx57_tmp" <<'PY'
from pathlib import Path
import shutil
import sys

from tools.sports_paper_handoff.fx48.basketball_study.verify_native import restore_reference
from tools.sports_paper_handoff.fx57_retained.restore import restore

trial = Path(sys.argv[1])
scripts = restore_reference(trial / "reference")
corrected = trial / "corrected"
restore(scripts, corrected)
for source in corrected.iterdir():
    shutil.copyfile(source, scripts / source.name)
PY
fx57_pg_bin=$(pg_config --bindir)
env -i PATH="$fx57_pg_bin:/usr/bin:/bin" LANG=C.UTF-8 \
  PYTHONPATH="$fx57_tmp/reference/docs/paper-sim/runtime/scripts:$PWD/src" \
  PAPERSIM_MANAGED_REPO_ROOT="$PWD" PYTHONDONTWRITEBYTECODE=1 \
  PYTEST_DISABLE_PLUGIN_AUTOLOAD=1 POLYMARKET_ALPHA_LAB_RUN_NATIVE_PROJECT_POSTGRES=1 \
  POLYMARKET_ALPHA_LAB_NATIVE_PG_PREFIX="$(dirname "$fx57_pg_bin")" \
  .venv/bin/python -m pytest -q -p no:cacheprovider tools/sports_paper_handoff/tests \
  tools/sports_paper_handoff/fx57/tests tools/sports_paper_handoff/fx57_deployed/tests \
  tools/sports_paper_handoff/fx57_retained/tests tests/test_papersim_sports_paper_pricing.py \
  tests/test_sports_paper_football_evidence.py

.venv/bin/python -m tools.sports_paper_handoff.fx48.football_evidence.verify_source
```

单盘口和批量盘口用例均在留存原始响应之后读取同一成员，核对市场身份、卖一、挂量、原文 SHA-256 和批次位置。时间过早或过晚、身份错配、盘口交叉、档位信息缺失和自定义映射类型均有失败用例。来源等价检查将仓内足球前向读取函数与逐文件验过的还原产物进行全文比较。

20 个归档测试模块使用 `tools/sports_paper_handoff/fx48/run_suite.py --release 2026-11-29-retained-quotes`，其余三个路径参数沿用该工具的说明。该版本签收 FX-50 受管结构和三份已修复读端的完整哈希。136 项实跑有 134 项通过、2 项因可选文本格式化环境缺失而跳过。[本次原件](../../../docs/paper-sim/design/fx-48/2026-11-29-retained-quote-runtime-suite.json)
