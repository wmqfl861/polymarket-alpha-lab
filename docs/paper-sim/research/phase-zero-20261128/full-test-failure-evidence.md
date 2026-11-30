# 全量测试的失败原件

两套全量测试都通过 pytest 的报告接口留存每个失败或出错阶段的长回溯，以及 pytest 捕获的标准输出、标准错误和日志。测试收集错误、夹具准备错误、测试失败及清理错误分别有记录。同一用例在测试和清理两处出错时会有两份记录。最后一条列出 pytest 退出码和失败阶段数。全数通过时这份文件只有最后一条。

在隔离的测试检出根目录，按对应离线或原生环境原有命令运行。给 pytest 追加下列选项，将 `$EVIDENCE_PATH` 设为当前测点专用的新文件。

```bash
python -m pytest -q -p tools.pytest_failure_evidence \
  --tb=long --capture=fd --show-capture=all -o verbosity_assertions=2 \
  --failure-evidence "$EVIDENCE_PATH"
```

记录文件使用仅执行用户可读写的权限，并独占创建。插件在写入前对报告里的可识别地址、凭据字段、邮箱等值作遮蔽，保留其余行和换行。每一份测点汇总都应能定位留存的诊断原件，核对 SHA-256、最后一条的退出码，以及失败与错误阶段数。原始输出中的项目专有标识在对外发布前还须做已有的脱敏核对。

独立合成用例通过真实 pytest 子进程验证多个调用层的回溯、标准输出和标准错误、日志、通过的清理阶段、双重失败、收集错误、夹具错误、敏感值遮蔽、全通过及拒绝重写。可从项目根目录复跑。

```bash
python -m pytest -q tests/test_pytest_failure_evidence.py
```
