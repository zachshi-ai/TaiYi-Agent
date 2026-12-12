# 太一 / The One (Taiyi)

**0.3.0rc1 · 单机试用版**　[安装、升级与回退](./安装使用指南.md) · [下载构建产物](https://github.com/zachshi-ai/TaiYi-Agent/actions/workflows/install.yml) · [使用许可](./LICENSE)

在成功的构建记录中下载 Apple Silicon Mac 安装包或 Python wheel。Mac 应用尚无 Apple Developer ID 签名和公证。Python 安装后运行 `taiyi start`，首次启动会创建个人配置并打开工作台。先点「费用示例 → 开始执行」，下载清洗后的 Excel 明细和 Word 分析报告。

- **本地工具**可提取会议行动项、分析表格、检索多份文件、对比版本和整理提纲。无需密钥。
- **模型 Agent** 可按任务调用多个工具、基于实际结果继续处理并生成文件。在「配置」填入 DeepSeek 或其他兼容服务，保存重启后在工作台选择「模型 Agent」。
- **插件**可导入组合工具的太一 JSON 清单，也可导入只含指令的单文件 SKILL.md。暂不兼容 DeepSeek Harness 的插件包。
- **对话**保留原有受控任务与审批功能。该入口默认模拟外部操作。

> 一个面向*确定性*生产任务（代码、交易、合规、流程执行）的 Agent Harness / Agent OS 原型。它存在的理由是一个设计决策：**治理权与调度权物理分离。** 一个既干活又给自己验收的模块，有动机跳过验收以加快完成——太一用设计消除了这个动机。
>
> English: see [`README.md`](./README.md)。

项目源于一个真实事故：一个 agent 报告"任务完成"，却悄悄替换了 git commit 作者，把用户的代码记到别人名下。表层成功 ≠ 真正做对。太一的目标是把**隐性验收标准**——作者权属、合规、安全——写成模型**无法绕过**的代码，而不是要求它记住的规则。

## 目录组织：学 · 研 · 产 · 用

| 路径 | 内容 |
|---|---|
| **产（生产，留根）** — Agent 本体 | |
| `src/taiyi/` | **生产代码** — 17 个模块 |
| `tests/` | 覆盖治理不变量、三模式与可执行 Skill 门禁 |
| `web/` | 内置 React Web UI（构建产物在 `web/dist`） |
| `deploy/` | Dockerfile + docker-compose |
| `pyproject.toml` · `taiyi.example.yaml` | 打包 + 配置模板 |
| **学（learning/）** — 为什么这么设计 | |
| [`learning/docs/`](./learning/docs/) | 设计哲学 + 五层架构 |
| [`learning/prd/`](./learning/prd/) | 产品需求与版本规划 |
| [`learning/tech/`](./learning/tech/) | 组件、接口、部署 |
| [`learning/research/`](./learning/research/) | 借鉴模式分析（别人怎么做） |
| [`learning/assets/`](./learning/assets/) | 交互式架构图 |
| [`learning/DEVELOPMENT_PLAN.md`](./learning/DEVELOPMENT_PLAN.md) | 模块化构建路线 |
| **研（research/）** — 理论转道路、测试验证 | |
| [`research/examples/`](./research/examples/) | 对生产包的可运行示例 |
| [`research/demo/`](./research/demo/) | Phase 0 一次性 demo（全 mock，仅参考） |
| **用（practices/）** — 落地后的优秀实践 | |
| [`practices/`](./practices/) | 经过验证的技能、prompt、运维笔记（持续积累） |

## 当前状态

工作台适合单用户本机试用。工作台任务会检查工具使用权限，记录步骤和输出。完成状态表示程序执行结束，内容的准确性仍需复核。当前工作台的模型联调使用模拟兼容接口，未使用真实 DeepSeek 账号验收。

### 对话、CLI 和任务接口

以下介绍对话任务的执行和验收机制。工作台的文件操作和模型技能有单独的范围与限制，详见[工作台说明](./安装使用指南.md#第一次使用)。

来自 CLI、任务接口和「对话」页的请求，会匹配场景和生产级 Skill，解析质量/平衡/效率运行策略，在任何规划或执行前冻结不可变 Task Contract（包括 Git remote/ref、退款金额等任务参数），再逐步通过治理闸门执行。独立验证观察完整工具调用而非只有工具名，并产生绑定 Contract、检查器类型和当前产物摘要的 Evidence Ledger；完成控制器只有在当前产物的全部必过标准得到证据后才允许成功终态。若工具动作由无副作用 `mock` 执行，即使 Harness 检查全过也只能进入 `SIMULATED`；只有非 mock 执行才可进入 `COMPLETED`。模拟任务不会作为真实交付写入长期完成记忆、价值评分或 Skill 沉淀。失败证据会回灌下一轮规划，而不是重复原计划。轨迹进入 OODA 外循环，规则/Skill 建议仍须人审并在下次启动生效。详细设计见 [`learning/docs/05_Immutable_Acceptance_Contracts.md`](./learning/docs/05_Immutable_Acceptance_Contracts.md)。

对话任务的生产级 Skill 至少需要 3 个自动案例，内置 3 个 Skill 的 9 个案例会真实经过当前治理、调度与验证链路，全部通过后生成绑定 Skill 内容的发布锁；网关装载时还会在当前代码上再次运行。当前证据环境明确是 `mock`，成功动作案例也必须期待 `SIMULATED`，只证明 Harness 行为，不代表 SQL、通知、退款等真实 Connector 已生产就绪。详细设计见 [`learning/docs/03_Executable_Skill_Quality_Gates.md`](./learning/docs/03_Executable_Skill_Quality_Gates.md)。

### 三种运行模式

Web UI 每次任务可选择：

- **质量模式**：重要歧义先问，exhaustive 验证，最多 3 次验证/修复尝试；
- **平衡模式（默认）**：高影响才问，standard 验证，高风险时启用已配置的独立评审，最多 2 次尝试；
- **效率模式**：AI 主导、采用可逆默认值，critical 验证，1 次尝试。

Agent Runtime 和模型驱动的 Workflow Runtime 会把三种模式分别路由到 `quality_model`、`balanced_model` 和
`efficiency_model`；某一档未配置时回退到默认 `model`，并在任务证据中明确记录
`fallback=true`。三种模式共享完全相同的治理红线和授权边界。详细设计见
[`learning/docs/02_Operating_Modes.md`](./learning/docs/02_Operating_Modes.md) 和
[`learning/docs/04_Provider_Routing.md`](./learning/docs/04_Provider_Routing.md)。

质量模式还要求至少一个与任务目标绑定的客观检查器；只有“输出非空”等基础检查时会在执行前拒绝认证。效率模式可以交付低风险未知任务，但会明确标记 `baseline_only`，不冒充目标正确性已得到证明。

### 可恢复运行协议

三种模式共用同一个持久化运行协议。`TaskState` 表示用户看到的结果，独立的
`RunPhase` 表示 Harness 此刻正在等待模型、等待 permit、运行工具、验证、等待审批、
恢复还是已经 `SETTLED`。因此工具阶段发生的超时不会被误报成 LLM 超时，
`NEEDS_REVIEW` 也不会被误当作任务已经完全结束。

配置 `base_dir` 后，每个任务都会写入 fsync 的类型化事件流和原子 checkpoint。
Workflow 与 ReAct Agent 在等待人工审批时都会保存计划/对话、已执行步骤、冻结合同和
继续点；进程重启后会恢复审批队列，批准后仍须重新经过 governance permit。
当前切片不会自动重跑崩溃时处于 `TOOL_RUNNING` 的动作，因为外部副作用可能已经发生；
这要等 durable job id、幂等策略和执行后 authority 验证完成后才能安全开放。详细设计见
[`learning/docs/07_Durable_Runtime_Protocol.md`](./learning/docs/07_Durable_Runtime_Protocol.md)。

使用 `executor: sandbox` 时还可启用只读 Git Authority：执行前冻结 HEAD 和仓库本地身份，执行后独立证明出现了新提交，并核对 author/committer。详见 [`learning/docs/06_External_Authority_Checks.md`](./learning/docs/06_External_Authority_Checks.md)。

可选的 Git Remote Authority 还会在 push 前冻结 commit、remote URL 摘要和 branch，执行后通过独立 `git ls-remote` 证明远端 ref 确实指向冻结提交；执行器自报 push 成功不能替远端签字。

对于 GitHub remote，还可额外启用平台 Authority：push 后分别查询 GitHub branch 与 commit，证明平台分支指向冻结 SHA，并确认 GitHub 把 author 和 committer 都映射到配置的预期账号。这补上了“本地邮箱正确，但 GitHub 页面归属仍可能错误”的缺口。

Sandbox 中未配置的 SQL、通知、退款 Connector 会 fail closed，`[deferred:...]` 不再被当成执行成功。任务响应同时暴露 `execution_environment=mock|workspace|custom`；mock 工具动作的终态是 `SIMULATED` 而不是 `COMPLETED`，不会再把模拟误认成真实工作区交付。

各层：M1 治理核心（规则即数据、fail-closed、审计日志）；M2 调度+边界（无执行能力，只放行）；M3 任务运行时（PDCA 循环+状态机）；M4 LLM 层（模型**无法绕过治理**；**OpenAI 兼容 adapter 已接电并验证**——Ollama/DeepSeek/智谱/Moonshot/OpenAI 都通过一个 `base_url` 接入）；M5 工具运行时（沙箱执行、凭据隔离、SSRF、**macOS `sandbox-exec` deny-all 隔离**）；M6 校验引擎（cheapest-first 清单、独立/可校准的模型评判、回炉）；M7 记忆（5 层 SQLite/FTS5/向量/Honcho，**多轮会话历史**）；M8 场景+技能引擎（场景即数据；Skill 必须有可执行案例、内容绑定发布锁和当前运行时重验）；M9 网关（stdlib HTTP+CLI、auth/rate-limit、OpenAI 兼容端点、**内置 React Web UI 同源托管**）；M10 价值流（双模式目标锚定、增值评分、瓶颈识别）；M11 观测性（per-task trace、Prometheus `/metrics`、结构化日志）；M12 迭代/OODA（**真闭环**：SQLite 持久化轨迹、自动归档建议、人审规则/技能补丁、校验器回归集）；M13 多 Agent（专家矩阵+红线否决+优先级仲裁——**接进 permit 作为只加严的第二道闸**，绝不放宽治理决策）；M14 MCP server+渠道适配器+技能市场；M15 配置部署；M16 迭代 agent loop（reason→act→observe，默认"最高决策者"路径）；M17 人工审批+resume（HITL，**resume 前重新 permit**，suspend 期间规则变严仍生效）。

### 本机启动

准备 Python 3.11 或以上版本和 pipx。以下命令安装当前候选分支。固定版本请从构建记录下载 wheel。

```bash
pipx install "taiyi[live] @ git+https://github.com/zachshi-ai/TaiYi-Agent.git@feat/installable-runtime"
taiyi doctor
taiyi start
```

`taiyi start` 在 Mac 上与应用共用 `~/Library/Application Support/Taiyi/`，Linux 使用 `~/.taiyi/`。端口被占用时用 `taiyi start --port 0`。不要同时运行两个使用同一份数据的实例。

开发时在仓库根目录执行以下命令。

```bash
python -m pip install -e ".[dev]"
taiyi init -y
taiyi serve --config taiyi.yaml
```

在网页里配置模型后重启。实际工具执行需要手动启用，使用真实执行器或对外监听的 HTTP 服务必须配置令牌。当前每个实例同时只处理一个运行时写请求，其他写请求会收到 503。仅用于受信任的本地单用户环境。

### 运行测试与示例

```bash
python -m pytest                            # 测试套件
taiyi verify-skills                        # 执行 3 个内置 Skill 的 9 个质量门案例
python3 research/examples/agent_demo.py     # 演示 ReAct loop + 治理拦截
python3 research/demo/src/main.py           # Phase 0 demo
```

## 治理规则长什么样

规则是数据（YAML），由独立引擎加载为只读，模型无法修改：

```yaml
id: authorship.git_identity.no_override
domain: authorship
severity: red_line               # red_line (block) | advisory (warn)
applies_to: ["shell:git*"]
trigger: pre_execution
check:
  type: deterministic
  match: args_any
  patterns: ["-c user.name=", "-c user.email=", "--author="]
on_fail:
  action: block                  # block | warn | request_confirmation
  message: "Overriding the git committer/author identity is forbidden."
precedence: 90
owner: platform-security
```

调度器既看不到这些规则，也无法自我豁免——它只能请求一个 permit。一个 prompt 注入让模型尝试运行 `-c user.name=Evil` 的尝试会被拒绝，而任务继续（拒绝被当作观察反馈给模型）。

## 为什么存在

看 [`learning/docs/00_Design_Document.md`](./learning/docs/00_Design_Document.md) 了解完整的设计哲学与五层架构，或 [`learning/DEVELOPMENT_PLAN.md`](./learning/DEVELOPMENT_PLAN.md) 了解模块化构建路线。
