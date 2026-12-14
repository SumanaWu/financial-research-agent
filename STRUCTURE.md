# 金融研究 Agent 小白导览

整理日期：2026-12-08。内容说明项目是什么、第一阶段做了什么，以及一次公司研究从头到尾怎么运行。

## 一句话说清楚

这是一个**跑在你自己 Mac 上的“AI 金融研究员工作台”**（界面名叫 FinWorkbench）。你在网页里像聊天一样给 AI 布置任务，AI 会在一个隔离的 Docker“小电脑”（沙箱）里写代码、取数据、算指标、存文件，最后把研究报告和 Excel 交给你。

第一阶段你在这个通用平台上做出了一条**专门的、可审计的“单公司历史财务研究”流水线**：输入“哪家公司 + 截止到哪天”，它只用那天之前 SEC 已经公开的官方财报数据，产出一份带来源链接的 HTML 报告和一份带公式的 Excel 工作簿。

## 先理解三层结构

可以把项目想成一栋楼：

| 层 | 是什么 | 主要位置 |
| --- | --- | --- |
| 地基：通用 Agent 平台 | 原开源项目，约 118 万行代码。聊天、主 Agent、子 Agent、后台工作流、沙箱执行、记忆、上下文压缩、MCP 数据插件、运行记录与恢复、前端界面。 | `src/ptc_agent/`、`src/server/`、`web/`、`plugins/`、`mcp_servers/` |
| 一楼：公司研究功能（第一阶段新增） | 表单入口、研究范围锁定、SEC 取数与计算脚本、两阶段工作流、报告与 Excel 生成、校验接口。 | `src/company_research/`、`workflows/company-research-v1/`、`plugins/finworkbench_research/skills/company-research/`、`src/server/services/company_research.py` |
| 外部依赖 | DeepSeek 模型（`agent_config.yaml` 里 `llm.name: deepseek-flash`）、SEC EDGAR 公开接口、本地 PostgreSQL / Redis / Docker。 | `.env`、`agent_config.yaml`、`docker-compose.yml` |

“PTC”是 Programmatic Tool Calling 的缩写：AI 不是一个一个地点工具，而是**写一段 Python 代码在沙箱里跑**，代码里再去调数据工具。这是整个平台的核心思路。

## 第一阶段完成了什么（白话版）

1. **一个“公司研究”按钮和表单**：在对话输入框旁边，输入 ticker 或 CIK、截止日、SEC 请求身份（名字加邮箱，SEC 要求）和可选的研究重点。先“核对公司”，确认是哪家公司，再“开始研究”。
2. **防“穿越”的历史研究**：研究范围（公司、截止日、精确截止时刻）由后端写死在线程里和 `scope.json` 里，AI 不能改。只选 SEC“接受时间”早于截止时刻的申报，截止日之后的修订一律排除。时区、微秒精度这类坑都修了。
3. **数字不让 AI 算**：收入增长、自由现金流、净利率、资产负债率、现金流转化率都由确定性 Python 代码算出（`src/company_research/core.py` 的 `calculate`），AI 只负责写文字分析。
4. **AI 的话必须有出处**：AI 写的每一句业务、趋势、风险描述都要附 SEC 来源 ID，校验代码会检查引用是否真实存在（`validate_analysis`）。
5. **研究时收紧 AI 的工具**：研究线程里会关掉网页搜索、实时行情和下单等外部动作，只留读写文件、跑代码、工作流等本地工具（`src/ptc_agent/agent/research_policy.py`），避免它用“今天的数据”填历史缺口。
6. **可审计的交付**：所有文件算 SHA-256 指纹写进 `manifest.json`，文件被偷偷改了会被发现；Excel 里核心指标用公式联动，有 Checks 页汇总 OK / FAIL / MISSING。
7. **体验和稳定性修复**：表单改成弹窗，结果放进消息区；滚动漂移、空 `focus` 导致工作流崩溃等问题修掉；加了关闭热重载的“研究模式”启动命令（`make research-up` / `research-check` / `research-down`），改代码时不会把正在跑的研究打断。
8. **验证**：AAPL 从模型到报告的完整链路跑通，MSFT 取数成功；研究测试 22 项、工作流引擎测试 21 项通过；Excel 42 个公式重算 0 错误。详见 `VALIDATION.md`。

**还没做到的**：没有“历史某天的股价和估值”数据，所以报告通常显示“部分完成”（partial），这是诚实标注的缺口，不是失败。季度数据只取最近一份 10-Q；公司自定义的 XBRL 标签可能取不到。

## 你怎么用它（操作步骤）

在 Mac 的“终端”里：

```bash
cd ~/Desktop/financial-research-agent
open -a Docker          # 先打开 Docker Desktop
make research-up        # 启动研究模式（第一次会下载很多依赖，较慢）
make research-check     # 自检：配置、Docker、后端、前端是否都 PASS
open http://localhost:5173
```

然后在网页里：

1. 选择或新建一台 Docker“计算机”和一个工作区（Workspace，可以理解为一个研究项目文件夹）。
2. 可选的冒烟测试：新建普通对话，发“只回答 OK，不调用工具”，确认 DeepSeek 能回话。
3. 点“公司研究”，填 `AAPL`、截止日 `2024-12-31`、SEC 身份（如 `financial-research-agent 你的邮箱`），点“核对公司”，确认是 Apple（CIK 0000320193），点“开始研究”。
4. 等两个阶段（取数计算、复核交付）都完成。注意：主 AI 的回复结束了，后台任务不一定结束了，以结果卡片为准。
5. 在结果卡片里点“重新校验”，下载 `report.html` 和 `research.xlsx`。
6. 用完在终端执行 `make research-down`（保留数据）。不要用 `docker compose down -v`，会删数据库。

## 点下“开始研究”后，内部发生了什么

**第 0 步：核对公司。** 前端调用 `POST /api/v1/company-research/resolve`，后端去 SEC 下载 ticker 对照表，返回候选公司和 CIK。

**第 1 步：创建一个“锁定范围”的研究线程。** 后端（`src/server/app/threads/create.py`）算出精确截止时刻：截止日当天纽约时间 23:59:59 和“现在”取较早者，把 `{cik, as_of, cutoff_at, focus}` 存进线程的 metadata。之后无论刷新、重试，这个范围都不变。

**第 2 步：启动主 Agent。** 聊天处理器（`src/server/handlers/chat/ptc_run.py`）发现这是研究线程，会：在用户消息后追加“研究范围不可修改、使用 company-research 技能、输出目录 research/<线程ID>”；把范围写到沙箱里的 `scope.json`；用 `research_only=True` 组装 Agent，收紧工具。

**第 3 步：主 Agent 读技能说明，启动工作流。** 技能说明 `SKILL.md` 告诉它：新研究就调用 `RunWorkflow` 跑 `company-research-v1`。工作流定义在 `workflows/company-research-v1/workflow.js`，分两个阶段，每个阶段交给一个子 Agent 在后台执行。

**第 4 步：阶段一“取数与计算”（子 Agent：data-prep）。** 它只做两件事，都是跑现成脚本：

- `python -m company_research.cli collect`：从 SEC 下载公司申报列表 `submissions`、XBRL 财务事实 `companyfacts`，按接受时间筛出截止前的年报数据（最近几个年度）和最近一份季报，再把相关申报原文 HTML 一并下载存档，并算出哈希。最后写 `request.json` 作为“快照完整”的标记。
- `python -m company_research.cli build`：用确定性代码算指标，跑数据校验（缺失值、币种、资产负债表平衡等），生成 `metrics.json`、`validation.json`、初版报告和 Excel。

**第 5 步：阶段二“复核与交付”（子 Agent：report-builder）。** 它读取 `observations.json`、`sources.json`、`validation.json`，写 `analysis.json`（业务、趋势、风险三组，每条带来源 ID）；再跑一次 `build` 把文字放进报告；用 xlsx 技能重算和审计 Excel；最后 `cli seal` 刷新所有文件指纹。

**第 6 步：收尾与校验。** 运行结束时（`src/server/services/runs/finalization.py`），后端调用 `research_result` 重新独立检查：范围是否一致、必需文件是否齐全、每个文件的哈希是否匹配、AI 的引用是否真实存在。结果分为 pending（还没好）、partial（完成但有缺口）、invalid（有错误）等状态，显示在前端结果卡片上。卡片在 pending 时每 10 秒自动刷新一次。

## 各 Agent 之间怎么调度：层次结构

上面 6 步是“发生了什么”，这一节讲“谁指挥谁”。标 ★ 的是公司研究实际走的路径。

```text
┌──────────────────────────────────────────────────────────────────────┐
│ 你：网页前端        提交公司研究表单，或在对话里发消息                  │
└──────────────────────────────────┬───────────────────────────────────┘
                                   ▼
┌──────────────────────────────────────────────────────────────────────┐
│ 后端服务（FastAPI）                                                   │
│ 建线程、锁定研究范围、写 scope.json、开一次运行、按角色组装主 Agent    │
└──────────────┬───────────────────────────────────────┬───────────────┘
               ▼                                       ▼
┌──────────────────────────────┐        ┌──────────────────────────────┐
│ Chief of Staff（总管）        │  派活  │ ★ Analyst（工作区主 Agent）   │◄──┐
│ 在 Home 工作，看得到所有工作区 │ ─────► │ 研究线程由它负责              │   │
│ 把工作区的活交给该区分析师     │        │ 读技能说明，决定自己做或派出  │   │
└──────────────────────────────┘        └───────┬──────────────┬───────┘   │
                                                ▼              ▼           │
                         ┌──────────────────────────┐ ┌──────────────────────────┐
                         │ Task 工具                 │ │ ★ RunWorkflow 工作流引擎  │
                         │ 一次派一个子 Agent，后台跑│ │ 服务器上跑 JS 脚本：      │
                         │ 用于临时、零散的分工      │ │ phase/agent/parallel/     │
                         │                          │ │ pipeline；研究用          │
                         │                          │ │ company-research-v1       │
                         └────────────┬─────────────┘ └──────┬───────────┬───────┘
                                      ▼                      ▼           ▼     │ 完成后
   ┌──────────┐ ┌───────────────┐ ┌──────────────┐ ┌────────────┐ ┌────────────────┐
   │ research │ │general-purpose│ │equity-analyst│ │★ data-prep │ │★ report-builder│
   │ 网页搜索 │ │ 通用，工具最全│ │ 分析与建模   │ │ 研究：跑   │ │ 研究：分析与   │
   │          │ │               │ │ 仅工作区可用 │ │ 取数脚本   │ │ 复核           │
   └──────────┘ └───────────────┘ └──────────────┘ └────────────┘ └────────────────┘
                                   │（所有子 Agent 都通过沙箱干活）
                                   ▼
┌──────────────────────────────────────────────────────────────────────┐
│ 沙箱与工具（Docker）                                                  │
│ execute_code、bash、读写文件、MCP 数据服务；                           │
│ 研究模式下关掉网页搜索、行情和下单                                    │
└──────────────────────────────────────────────────────────────────────┘
```

子 Agent 做完后，结果回到主 Agent（后台任务结束会重新唤醒它）。子 Agent 手里没有 Task 和 RunWorkflow，所以不能再往下派，层次最多两层。

### 第一层：两种主 Agent 角色

同一套主 Agent 代码有两种角色（`src/ptc_agent/agent/roles.py`）：

- **Chief of Staff（总管）**：在 Home 里工作，能看到你所有工作区，自己不深做某个工作区的研究，而是把活交给那个工作区的分析师。适合价格提醒、快速查询、跨工作区的事。
- **Analyst（分析师）**：在一个工作区里工作，是那个工作区的主 Agent。**公司研究线程就是由工作区的 Analyst 负责的**。

主 Agent 外面还包着一个“后台编排器”（`BackgroundSubagentOrchestrator`）。它的规则是：主 Agent 把任务派出去后可以先结束这一轮回复；后台任务做完时，编排器再把主 Agent 唤醒，让它用 `TaskOutput` 取结果、继续往下做。配置里 `background_auto_wait: false`，即不原地等待。这就是为什么“聊天回复结束了，研究还在跑”。

### 第二层：两种派活方式

主 Agent 有两个派活的工具，它们最终走同一条“生成子任务”的管道（`middleware/background_subagent/dispatch.py`），所以模型选择、事件记录、计费、取消都一样：

| 方式 | 怎么工作 | 适合 |
| --- | --- | --- |
| `Task` 工具 | 主 Agent 每调用一次，就在后台启动一个子 Agent。由大模型临场决定派给谁、派几次。 | 零散、临时的分工 |
| `RunWorkflow` 工作流 | 在服务器上的 QuickJS 沙箱里跑一段 JS 脚本，脚本用 `phase()` 分阶段、`agent()` 派子 Agent、`parallel()` 并行、`pipeline()` 串行。流程是写死的，不靠大模型临场决定。 | 固定、可复现的流水线 |

工作流的默认上限（`src/config/models.py`）：一次运行最多派 64 次子 Agent，最多 8 个同时跑，每个子 Agent 限时 30 分钟，整次运行限时 4.5 小时，同一线程最多 2 个运行同时进行。

### 第三层：五个内置子 Agent

定义在 `src/ptc_agent/agent/subagents/builtins.py`，在 `agent_config.yaml` 的 `subagents.enabled` 里全部开启：

| 子 Agent | 原本定位 | 默认工具 | 在公司研究里 |
| --- | --- | --- | --- |
| research | 网页搜索，给出带引用的调研 | 网页搜索、文件 | 不用（研究模式关了网页搜索） |
| general-purpose | 通用，什么都能做 | 代码、文件、bash、金融数据、搜索 | 不用 |
| data-prep | 从行情和基本面数据源批量取数整理 | 代码、文件、bash、金融数据 | 阶段一：只跑 `collect` 和 `build` 两条脚本 |
| equity-analyst | 公司分析、估值、建模 | 代码、文件、bash、金融数据、搜索 | 不用；且只有工作区 Analyst 能派它 |
| report-builder | 做 DOCX、XLSX、PPTX、PDF | 代码、文件、bash | 阶段二：写分析、重算并审计 Excel、封存指纹 |

子 Agent 拿到的工具里没有 `Task` 和 `RunWorkflow`，所以**它们不能再派下一级**，整个系统最多两层：主 Agent → 子 Agent。子 Agent 自己只通过沙箱里的代码执行和文件读写干活。

### 公司研究这条路径具体怎么走

1. 后端发现线程带有研究范围，就用 `research_only` 模式组装工作区 Analyst：去掉网页搜索、实时行情、下单和直连 MCP 工具；子 Agent 的网页工具和 MCP 服务器也一并清空。
2. Analyst 按 `company-research` 技能说明，调用 `RunWorkflow` 启动 `company-research-v1`，然后这一轮回复就可以结束。
3. 工作流引擎**串行**执行两个阶段：先 `agent(..., {agentType: 'data-prep'})`，拿到结果后再 `agent(..., {agentType: 'report-builder'})`。第一阶段返回空就直接标记 blocked；第二阶段返回空则标记 partial。目前没有用到 `parallel()`。
4. 工作流结束后，编排器唤醒 Analyst，它读取结果，向你汇报交付状态。运行收尾时后端再独立校验一次文件。

**一句话总结层次**：你 → 后端 → 工作区 Analyst（主 Agent）→ 工作流引擎（固定脚本）→ data-prep 和 report-builder（子 Agent）→ Docker 沙箱里的脚本和文件。普通对话里 Analyst 也可以绕过工作流，直接用 `Task` 临时派任何一个子 Agent。

## 最后你拿到什么

都在工作区的 `research/<线程ID>/` 目录下：

| 文件 | 给谁看 | 内容 |
| --- | --- | --- |
| `report.html` | 你 | 研究报告：公司名、业务、财务趋势、风险、缺口，每句话可点回 SEC 原文 |
| `research.xlsx` | 你 | 工作簿：Overview（公式联动核心指标）、Financials、Metrics、来源、Checks（OK/FAIL/MISSING 汇总）等 |
| `validation.json` | 你 / 校验 | 状态、错误列表、缺口列表 |
| `sources.json`、`raw/` | 审计 | SEC 来源清单和原始文件（申报原文、companyfacts） |
| `observations.json`、`quarterly.json` | 审计 | 选中的原始财务数值 |
| `metrics.json` | 审计 | 计算出的指标 |
| `analysis.json` | 审计 | AI 写的文字分析和引用 |
| `calculate.py`、`research_core.py`、`requirements.txt` | 复算 | 不联网、不调模型就能离线重算指标 |
| `request.json`、`scope.json`、`manifest.json`、`snapshot.json` | 系统 | 研究范围、文件指纹、抓取时间 |

正常情况下状态是 **partial、errors 为空**，缺口写着“历史行情/估值未验证”。这代表研究是成功的，只是估值这块数据还没接上。

## 我读代码时注意到的几点（给第二阶段参考）

- **平台很大，研究功能很小**：第一阶段只改了约 30 个文件，平台本身有大量和研究无关的能力（交易下单、券商连接、SSH 计算机、自动化等）。第二阶段要先决定哪些保留、哪些在研究场景里关掉。
- **两个子 Agent 的名字和职责不完全对应**：`data-prep` 的原始定位是“从 MCP 行情服务取数”，在研究里只被拿来跑两条命令；`report-builder` 原本是“做 DOCX/PPT”，在研究里承担了写分析、重算 Excel、封存指纹三件事，阶段二最重、最容易慢或出错。
- **取数和计算其实不需要 AI**：阶段一完全是确定性脚本，交给一个大模型子 Agent 去跑，会多花时间和 token，也多一个出错点。
- **数据覆盖有限**：只有年度数据加最近一个季度；没有历史股价和估值；也只支持单公司。
- **“完成”有两层含义**：聊天回复结束 ≠ 后台工作流结束 ≠ 交付有效，用户容易混淆。

这些可以直接作为下一步计划的讨论起点。
