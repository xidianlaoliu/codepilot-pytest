# 给已有 Python 工程追加只读诊断证据

[工作台](模块架构与选型.md)只自动处理明确的整数门槛函数。普通业务服务中的数据库 fixture、依赖导入、运行时异常也有排查价值。这个插件能随你自己的 pytest 进程采集异常类别与阶段，生成脱敏元数据，**不提交模型请求、不生成补丁、不改变 pytest 本身的退出码**。

## 在教学项目里试一次

在项目根目录、使用已安装依赖的 Python 3.12 环境执行。输出文件必须是新路径，避免覆盖上次记录。

```sh
.venv/bin/python -B -m pytest -p codepilot.pytest_probe --disable-plugin-autoload -q --tb=no \
  --cp-source=examples/probe/check_orders.py --cp-source=examples/coupon/pricing.py \
  --cp-report=order-proof.json examples/probe/check_orders.py
```

这个例子故意出现两次失败。pytest 退出 1，最后打印 CodePilot proof 和一串摘要。将同一次运行末尾的摘要填到下方 PROOF 位置，命令来自当前受信的测试执行。不要从未知报告重新计算摘要并声称证明了来源。

```sh
.venv/bin/python -B -m codepilot explain order-proof.json --proof PROOF
```

输出的 findings 分别指向断言和运行异常。若手动修改报告，摘要不再一致；若清单中的源码已变，工具拒绝拿旧结果给当前版本下结论。explain 返回 0 表示本轮计数满足完整通过条件，1 表示有可定位故障，2 表示未完成或输入不合法。跳过用例和零收集都不能当作通过。

## 放到你自己的 Python 仓库

仅在你平时已经会运行、信任的工程里使用。pytest 本身会执行仓库代码和配置。这个插件没有沙箱功能。使用原项目的兼容解释器，并将 CodePilot 的目录作为可导入路径。只在当前命令设置 PYTHONPATH，避免修改全局环境。

```sh
# 此处 CP 是展开后的代码根目录的绝对路径
PYTHONPATH="$CP" python -m pytest -p codepilot.pytest_probe \
  --cp-source=src/pricing.py --cp-source=tests/test_price.py \
  --cp-report=run-001.json tests/test_price.py
PYTHONPATH="$CP" "$CP/.venv/bin/python" -m codepilot explain run-001.json --proof PROOF
```

插件限单进程，用 --cp-source 显式登记 1–64 个本地普通 .py 文件，每个不超过 2 MB，拒绝链接与隐藏路径。只取这些文件在开始和结束时的摘要；未登记的调用帧不会被写入报告。参数化节点的字符串、异常文本、断言上下文与主机绝对路径不会进入插件 JSON。pytest 自己在终端打印的内容仍由原项目控制。

## 为什么选 pytest Hook

对照 [pytest 官方接口](https://docs.pytest.org/en/stable/reference/reference.html#hooks) 与本地 _pytest.runner 的 call_and_report，测试依次经过 setup、call、teardown。实际对照发现，导入错误可被 CollectError 包装。插件从 pytest_exception_interact 取得对象并在有限深度内查看异常链。即使 `ValueError("AssertionError")` 的字符串里出现 AssertionError，仍归类到运行时错误。

| 结果 | 下一步 |
|---|---|
| ASSERTION | 核实有效需求、输入、测试预期和实际结果 |
| DEPENDENCY | 在同一解释器中检查可用模块与锁文件，不按异常信息自动安装 |
| FIXTURE | 先定位测试准备或清理环节 |
| COLLECTION | 核对发现规则、导入及语法 |
| RUNTIME | 查看已登记范围内最近的业务调用点与输入 |

**限制**　插件没有还原所有执行细节。未调用异常交互钩子的失败、强制中断、跳过、预期失败或其他插件重写行为可能仅得到 INCOMPLETE。受控工作台仍通过 JUnit 与来源记录验收，本插件不把外部报告自动提升为可执行修复依据。文件摘要可以检测变化，不能为陌生来源背书。

[实现](../../codepilot/pytest_probe.py) · [十项真实子进程测试](../../quality/test_probe.py)
