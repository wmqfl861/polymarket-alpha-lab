# FX-50 接管后的业务结构检查

八个既有业务模块原有十处执行建表、变更表或建视图的调用。候选将九个业务函数改为只读检查，按业务结构中的准确名字及种类核对表、视图和索引。缺项拒绝继续。足篮账本、模型、通知、连接身份核查和历史单据不在本差异的改动范围内。原结构定义仍可用于隔离测试夹具。将来实际建表通过登记的迁移和台账执行。[完整差异](ordinary-schema-guards.patch)

公开还原版和现行已登记的业务源码在三个文件上有既有差异。两份清单分别固定八个文件的修改前后 SHA-256，使用同一份完整差异。部署工具逐文件以零模糊匹配试应用，再核对目标的整个文件摘要。[公开清单](sha256.json) · [运行版本清单](operating-sha256.json)

## 隔离回归

在固定项目检出执行下列命令，使用项目带 psycopg 的 Python 和 PostgreSQL 18 软件目录。验证程序从本地已经保留的 git 对象还原公开运行版本，在私有临时 Unix socket 上启动测试数据库。实际九个业务入口均须在结构缺失时停止，原生测试另核对已建结构的正常读回，两次调用篮球前向研究登记只记录一次，两次初始化同一合成模拟账户只记录一次，模拟单为零。附带 `--schema-export` 可只读核对已留存结构导出中的对象名称和种类。

```bash
"$PROJECT_PYTHON" tools/sports_paper_handoff/fx50/ordinary/verify_candidate.py \
  --pg-bin "$TEST_PG_BIN" --receipt "$RECEIPT_DIR/ordinary-guards-native.json"
```

## 应用与回退

固定检出须包含清单、差异和部署工具。将 `FX50_RELEASE` 设为登记发布的**完整提交号**；工具会与当前工作树、git 原始对象逐一比对。将 `FX50_RUNTIME_SCRIPTS` 指向已登记共享业务脚本目录，并在原运行身份的用户态 systemd 会话中运行。现场采用 `operating` 清单，`public` 清单用于受控的公开还原版本。

```bash
driver=tools/sports_paper_handoff/fx50/ordinary/transition.py
"$PROJECT_PYTHON" -B "$driver" check --scripts "$FX50_RUNTIME_SCRIPTS" \
  --profile operating --release-commit "$FX50_RELEASE"
"$PROJECT_PYTHON" -B "$driver" install --scripts "$FX50_RUNTIME_SCRIPTS" \
  --profile operating --release-commit "$FX50_RELEASE"
```

`check` 仅读回。它核对已登记服务和五个工作单元的实际入口、共享目录和源文件，试应用仍待安装的差异。安装时先提交提供只读检查函数的 `football_store.py`。已开始的服务调用和同目录 Python 进程自然退出后，再替换其余七份调用文件。每份文件通过同目录原子替换并同步文件和目录；保留原所有者、属组、权限及扩展属性。目录锁防止两个本工具实例同时写入。运行现场与接管工具须使用匹配的发布版本，其中接管工具认可原连接模块及此候选的完整原件，且核对同一个连接函数。

完整安装回读为 `before=0`、`after=8`。遇到旧调用未退出，工具返回 `old_application_calls_still_running`。已写入的公共模块兼容原调用方，可以等调用自然退出后原样重试，也可以使用下列回退命令。退场读回覆盖已登记的十三个服务入口和工作目录相同的同身份 Python 调用；不读取任何进程的参数或环境。

```bash
"$PROJECT_PYTHON" -B "$driver" rollback --scripts "$FX50_RUNTIME_SCRIPTS" \
  --profile operating --release-commit "$FX50_RELEASE"
```

回退先还原七份调用方，等待仍持有新代码的服务调用自然退出，再还原公共模块。完成回读为 `before=8`、`after=0`。两条命令都可以从已认证的中间状态重试。遇到未登记字节或另一部署实例持锁，会给出固定错误。工具只替换业务源码，迁移登记、定时器、服务设置与业务数据均由各自原入口管理。
