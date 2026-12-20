# CodePilot · Python 补丁评审工作台

**一个能通过全部现有测试的补丁，为什么仍然会给用户多减 10 元？**

订单满 100 元减 10 元。有人把门槛从 `> 10000` 改成了 `>= 9999`，原来失败的 100 元订单恢复正常，99 元、101 元的测试也都通过了。CodePilot 在独立复验中找到了反例：**99.99 元的订单本应原价支付，实际只收了 89.99 元**。

CodePilot 将真实 pytest、版本化业务规则、只读 Agent 和人工审批串在一起。你能看到失败发生在哪里、哪一版条款适用、具体要改哪一行，以及候选补丁会不会破坏原有行为。

[快速上手](#快速上手) · [92 秒演示](docs/演示/CodePilot-评审实录.mp4) · [模块导航](docs/工程/模块导航.md) · [架构与选型](docs/工程/模块架构与选型.md) · [实验数据](docs/评测/实测报告.md) · [论文依据](docs/评测/论文与指标.md)

![CodePilot 展示两个候选补丁、失败订单与按业务日期匹配的规则](docs/演示/contrast.png)

## 快速上手

需要 Git、[uv](https://docs.astral.sh/uv/getting-started/installation/) 和 Python 3.12。uv 可以安装缺少的 Python 版本。首次同步依赖需要联网。仓库包含编译好的页面，**不需要 API Key、Node.js、Docker 或独立数据库**就能跑完评审。

```bash
git clone https://github.com/xidianlaoliu/codepilot-pytest.git
cd codepilot-pytest
uv sync --frozen --python 3.12
uv run --frozen python -m codepilot serve
```

打开 **[http://127.0.0.1:8765](http://127.0.0.1:8765)**，终端按 Ctrl+C 结束。macOS 也可使用仓库根目录的 `启动 CodePilot.command`。首次打开工作台会在临时目录运行一个内置案例，默认用本地规则判断。

### 第一次评审，建议做三个对照

| 操作 | 观察什么 |
|---|---|
| 在默认案例展开「同一份代码，换个规则版本？」 | “满 100 元”和“超过 100 元”只差一个边界，前者应调整源码，后者要复核测试 |
| 选择「按规则修复」并「批准并复验」 | 确认原失败项修复、原通过项保留、独立用例通过，下载 [Markdown 报告](docs/演示/评审报告样本.md) |
| 新建「满减修复后，低一分钱也能用券」，选择「试试错误补丁」并批准 | 可见用例全绿，独立检查仍然拒绝候选。展开最小反例，核对 `payable(9999)` |

批准只授权在新副本试验这份差异。程序不会修改原始仓库、提交代码或合并 PR。

<details>
<summary>查看独立复验拦截错误补丁的截图</summary>

![错误候选被拒绝，工作台给出了最小反例和实际金额](docs/演示/rejected.png)

</details>

### 只用终端跑一次

```bash
uv run --frozen python -m codepilot demo
```

这条命令用临时数据库复演六条路径。以下输出中，拒绝错误候选属于预期结果。

```text
coupon rule VERIFIED
coupon challenge REGRESSION
sparse challenge PROBE_FAILED
stale-test — REVIEW_TEST
conflict — BLOCKED
green-drift — REVIEW_COVERAGE
```

## 设计亮点

```mermaid
flowchart LR
    A[Python 样例或受支持的 AST] --> B[独立目录运行 pytest]
    B --> C{核对证据和生效条款}
    C -->|证据不足或冲突| D[暂停并列出缺口]
    C -->|用例偏离需求| E[复核测试]
    C -->|实现偏离需求| F[生成受限差异]
    C -->|可选模型| G[只读工具与引用校验]
    G -.诊断建议.-> F
    C -->|行为一致| H[无需修改]
    F --> I{人工审批}
    I -->|同意| J[新副本复验]
    I -->|拒绝或版本变化| K[不执行]
    J --> L[通过或返回具体反例]
```

| 模块 | 关键设计与收益 | 核心实现 |
|---|---|---|
| 测试证据 | 按用户、会话、任务、批次隔离。交叉核验退出码、JUnit XML、实际值、文件摘要，避免错拿历史报告 | [执行器](codepilot/runner.py) · [证据校验](report_validation.py) |
| 业务判断 | 按规则编号、业务域和有效期选版，分清代码错误、测试过期、证据不足和用例漏测 | [规则目录](codepilot/catalog.py) · [分流](codepilot/review.py) |
| 只读 Agent | 工具请求与回执按调用编号配对，控制轮次、耗时与 Token。校验失败用例、行号、条款和建议参数，模型不能直接写代码 | [多轮循环](mini_paicli.py) · [模型接入](codepilot/agent.py) · [预算](execution_budget.py) |
| 检索与定位 | BM25 和可选 BGE、RRF 找业务依据。AST 符号与正文索引定位 Python 文件，提供可复核的候选位置 | [规则检索](codepilot/search.py) · [代码检索](codepilot/locate.py) |
| 审批与并发 | 具体差异绑定输入指纹和修订号。重复提交只触发一次复验，等待人审期间释放执行线程 | [评审流程](codepilot/service.py) · [事务](codepilot/store.py) |
| 独立复验 | 检查原失败项、原通过项和未交给诊断器的边界用例。对支持的整数函数找最小反例，用 Z3 独立复核算法 | [验收逻辑](codepilot/review.py) · [交叉检查](benchmarks/solver.py) |
| 任务控制与降级 | 将收到取消与清理完成分开记录。模型超时、返回格式错或引用不符时，保留程序已确认的事实 | [运行句柄](run_control.py) · [重试策略](codepilot/resilience.py) |
| Web 与追踪 | FastAPI 提供 HTTP 与 SSE，React 展示差异和时间线。默认 SQLite，另支持 PostgreSQL 与 pgvector | [后端](codepilot/api.py) · [前端](frontend/src/Workspace.tsx) · [追踪](observability/tracing.py) |
| 项目接入 | 受限 AST 文件预览、审批后导出 .patch、TOML 清单与 JUnit。通用 pytest 插件只采集脱敏故障元数据 | [文件入口](codepilot/file_review.py) · [CI](codepilot/gate.py) · [插件](docs/工程/pytest故障采集.md) |

[模块导航](docs/工程/模块导航.md)附每个模块的输入、输出、失败分支和对应测试。[架构与选型](docs/工程/模块架构与选型.md)解释为什么使用数据库条件更新、何时需要向量检索、哪些能力保留为可选项。

## 在自己的项目上试用

```bash
# 按函数名找文件。只读索引，不导入目标模块
uv run --frozen python -m codepilot locate codepilot "compare_versions" --mode symbols --top 3

# 读取真实文件，查看源行、反例、候选 diff 和 proposal_id
uv run --frozen python -m codepilot file examples/coupon/pricing.py --case coupon

# 批量核对受支持的函数，输出新的 JUnit 文件
uv run --frozen python -m codepilot ci examples/gate/review.toml --junit review.xml
```

**适用边界**：文件修复只支持单个整数门槛与固定增减值。程序解析受限 AST，在临时目录重建同义函数并执行测试。它不会运行整个外部仓库。复杂项目可以先用静态定位和 [pytest 故障采集](docs/工程/pytest故障采集.md)。清单检查退出码为 0 通过、1 需要评审、2 未完整执行。重复运行时请使用新的 XML 路径。

### 可选的真实本地模型

Apple Silicon 可用 MLX 运行 Qwen3 1.7B，配合 BGE 中文向量检索。以下步骤额外下载约 1 GB 权重。下载器固定版本并核对每个文件的 SHA-256。

```bash
uv sync --frozen --extra local --extra retrieval
.venv/bin/python scripts/fetch_models.py qwen17 bge
.venv/bin/python -m codepilot serve --mlx .codepilot/models/qwen17 --encoder .codepilot/models/bge
```

OpenAI 多轮诊断需要显式运行 `analyze coupon --openai`，会向服务商发送内置案例材料并可能产生费用。项目保留的旧版 `deepseek_demo.py` 也会访问模型服务。**不要把令牌写入源码、截图、Issue 或提交记录**。详细配置见[运行手册](docs/工程/运行手册.md)。

## 实验结果与局限

| 问题 | 实测结果 | 如何复核 |
|---|---|---|
| 只测原失败点安全吗？ | 在 41 个语义错误候选中，仅重跑失败项漏放 18 个，全部可见测试漏放 2 个，增加独立探针后本组为 0。另有 14 个正确候选均被接受 | [55 组候选](benchmarks/results/repair.json) |
| 如何找实际修改文件？ | SWE-bench Verified 三个仓库的 85 个问题，标题分列检索前三至少命中一个目标 60 次，覆盖全部目标 49 次。只读标题的普通 BM25 已有 59 次命中 | [公开文件定位实验](docs/评测/公开任务文件定位.md) |
| 需要重排器吗？ | 在同一批候选中，交叉编码器把前三命中从 60 降到 58，额外耗时中位数约 245 ms，未默认启用 | [逐题结果](benchmarks/results/rerank.json) |
| 检索命中等于最终判断正确吗？ | 18 条自建中文查询的首位命中分别为 15、16、17 条。另一组本地模型分流实验没有显示增加检索材料必然改善判断 | [完整报告与负结果](docs/评测/实测报告.md) |

公开定位实验没有运行上游代码，不能作为 SWE-bench 官方解决率。修复实验使用程序生成的受控候选。真实本地模型的引用和参数核对与自然语言解释分别评估。OpenAI 适配器使用 HTTP 替身验证。

## 开发与测试

```bash
uv run --frozen python -m pytest -q
uv run --frozen python -m benchmarks.audit
uv run --frozen python -B cancel_demo.py
```

[GitHub Actions 模板](ci/checks.yml) 包含 Python 验收、评测数据核算、JUnit 制品与前端构建。当前未启用自动运行。仓库维护者可将它移动到 `.github/workflows/checks.yml` 后提交。

首发版本在本机和独立解压目录分别通过 **191 项测试**。修改前端时进入 `frontend/`，运行 `npm ci` 和 `npm run build`。工作台仅供本机使用，尚无公网登录、分布式任务控制或不可信代码沙箱。

[使用手册](docs/工程/运行手册.md) · [验收边界](docs/工程/验收与局限.md) · [评测协议](benchmarks/protocol.md) · [贡献指南](CONTRIBUTING.md) · [来源与许可](NOTICE.md)

项目参考 [PaiCLI 学习路线](https://paicoding.com/paicli-learning-path) 和 [PaiCLI-Python](https://gitcode.com/javabetter/PaiCLI-Python) 的工具调度思路，使用 AI 辅助开发。原项目与前端依赖的许可保留在 [THIRD_PARTY](THIRD_PARTY/)。
