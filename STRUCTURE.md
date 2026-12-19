# 金融研究 Agent 小白导览

整理日期：2026-12-19。这份文档只讲**现在的**工作方式（第一、二、三阶段优化之后）：项目是什么，一次公司研究从头到尾怎么跑，用到哪些 Agent，最后交付什么。优化前后的对比在 README 的「已优化的部分」。

## 一句话说清楚

这是一个**跑在你自己 Mac 上的“AI 金融研究员工作台”**（界面名叫 FinWorkbench）。你在网页里像聊天一样布置任务，AI 在一个隔离的 Docker“小电脑”（沙箱）里写代码、取数据、存文件。

在这个通用平台上，项目做了一条**专门的、可审计的“单公司历史研究”流水线**：输入“哪家公司 + 研究区间（默认截止日往前约 2 年）+ 可选的研究重点和最多 4 家同业”，它只用那天之前 SEC 已公开的官方资料，交付一份每句话都能点回原文段落的 HTML 报告和一份带公式的 Excel。之后还可以**用新数据复核**：系统对照新旧数据，逐条检验上一版的核心判断，由你确认后形成新版本。

## 先理解三层结构

**地基：通用 Agent 平台。** 原开源项目：聊天、主 Agent、子 Agent、后台工作流、沙箱执行、记忆、MCP 数据插件、运行记录与恢复、前端界面。位置：

- `src/ptc_agent/`
- `src/server/`
- `web/`
- `plugins/`

**一楼：公司研究功能。** 研究表单和结果卡片、研究范围锁定、研究程序（取数、计算、证据、对照、渲染、封存）、研究工作流、研究专用子 Agent、校验接口。位置：

- `src/company_research/`
- `workflows/company-research/`、`workflows/peer-comparison/`（每个工作流带一张能力卡 `capability.json`）
- `plugins/finworkbench_research/skills/company-research/`
- `src/server/services/company_research.py`

**外部依赖。** DeepSeek 模型（`agent_config.yaml` 里 `llm.name: deepseek-flash`）、SEC EDGAR 公开接口、本地 PostgreSQL / Redis / Docker。配置位置：

- `.env`
- `agent_config.yaml`
- `docker-compose.yml`

“PTC”是 Programmatic Tool Calling：AI 不是一个个点工具，而是写一段代码在沙箱里跑。这是平台的核心思路。

## 核心原则：程序做固定步骤，AI 只做判断

| 谁 | 做什么 | 不做什么 |
| --- | --- | --- |
| 研究程序 `company_research.cli` | 下载 SEC 数据、算指标、整理 8 个季度、把申报原文切成带编号的段落（证据包）、对照旧版本、生成并重算 Excel、合并分析、校验引用、渲染报告、写入指纹 | 不写任何文字判断 |
| 工作流 `company-research`（固定 JS 脚本） | 按固定顺序调度：固定步骤交给程序，写作和判断交给子 Agent，能并行的并行 | 不靠模型临场决定流程 |
| 子 Agent `valuation-analyst` | 读估值表（截止日股价、市值、P/E、P/S、自由现金流收益率）写估值段 | 不取行情、不改数字 |
| 子 Agent `sec-analyst` | 读证据包，写一段带段落级引用的分析，提出核心判断，或复核一条旧判断 | 不跑脚本、不联网、不碰 Excel；只有文件工具，规则要求只读 |
| 工作区主 Agent（Analyst） | 启动工作流、汇报结果、回答追问 | 不自己取数、不自己算、不改研究范围；工作流失败只报告错误，不手动代做 |
| 你 | 发起研究或复核，确认哪些判断成立 | — |

## 你怎么用它

在 Mac 的“终端”里：

```bash
cd ~/Desktop/financial-research-agent
open -a Docker          # 先打开 Docker Desktop
make up PROVIDER=docker # 启动（第一次会构建镜像；以后用 docker compose up）
make research-check     # 另开一个终端窗口自检：配置、Docker、后端、前端是否都 PASS
open http://localhost:5173
```

然后在网页里：

1. 选好 Docker“计算机”和工作区。
2. 点输入框旁的“公司研究”，填公司（如 `AAPL`）和截止日，研究重点可选。第一次用时填 SEC 访问身份（姓名加邮箱，SEC 要求），之后自动记住。点“查找公司”，确认是 Apple（CIK 0000320193），再点“开始研究”。
3. 等结果卡片上的进度走完：收集资料 → 整理与计算 → 撰写分析 → 校验交付。聊天回复结束不代表研究结束，以卡片为准。
4. 卡片里点“查看报告”（在右侧面板打开）或“下载 Excel”。其他文件在“全部文件”里。
5. 第一次研究会给出 3–5 条“核心判断”，在“判断复核”里逐条采纳，确认后的判断会带到下一次复核。
6. 有新财报后，在卡片的“…”菜单里点“用新数据复核”，选一个更晚的截止日。新版本会显示“新旧对照”，并逐条复核上一版的判断。
7. 用完在启动窗口按 Control + C，或执行 `docker compose down`（保留数据）。不要用 `docker compose down -v`，会删数据库。

## 点下“开始研究”后，内部发生了什么

**第 0 步：查找公司。** 前端调用 `POST /api/v1/company-research/resolve`，后端去 SEC 查 ticker 对照表，返回公司和 CIK。

**第 1 步：创建锁定范围的研究线程。** 后端（`src/server/app/threads/create.py`）算出精确截止时刻：截止日当天纽约时间 23:59:59 和“现在”取较早者，把 `{cik, as_of, cutoff_at, focus}`、版本号和 SEC 身份存进线程元数据。复核时还会检查旧版本是同一用户、同一工作区、同一公司、截止日更早，并记下旧版本线程。身份只存在服务端，不进入聊天内容。

**第 2 步：启动主 Agent。** 聊天处理器（`src/server/handlers/chat/ptc_run.py`）发现这是研究线程：用 `research_only` 模式组装 Analyst，关掉网页搜索、实时行情、下单和直连 MCP；把研究范围交给工作流（包括身份、旧版本线程和旧版本已确认的判断）。

**第 3 步：Analyst 启动工作流。** 技能说明 `SKILL.md` 让它调用 `RunWorkflow` 跑 `company-research`，不带参数，然后结束这一轮回复。名字以 `company-research` 开头的工作流永远用内置版本，用户保存的同名工作流覆盖不了。

**第 4 步：准备（程序，约 1 分钟）。** 工作流调用 `research('collect')` 和 `research('prepare')`，在沙箱里直接运行研究程序：

- `collect`：从 SEC 下载申报列表和 XBRL 财务数据，只选接受时间早于截止时刻的申报，整理年度数据和最近 8 个财季（季报里的累计值会换算成单季，第四季度用全年减前三季），并发下载申报原文。请求自动限速，遇到 429 或网络错误自动重试。
- `prepare`：把申报原文切成带编号的段落（业务、风险、管理层讨论三类，跳过目录和隐藏内容），算指标，跑数据校验，生成报告和 Excel，用 LibreOffice 或 IronCalc 重算 Excel 并审计公式。复核时还会和旧版本对照：新增了哪些申报、哪些数字被修订、新增了哪些期间、哪些项目口径变了无法比较。最后写入指纹。

**第 5 步：分析（AI，并行）。** 工作流用 `parallel()` 同时派出多个 `sec-analyst`，每个只做一件事，按固定格式返回：

- 新研究：业务、财务趋势、风险三段，加一组“核心判断”。共 4 个并行。
- 复核：业务、财务趋势、风险、本次变化摘要，加每条旧判断一个复核任务（给出“得到支持 / 被削弱 / 证据不一 / 没有新证据”和理由，必要时提出改写）。

某一个子 Agent 失败只会让那一节记为缺口，不影响其他部分交付。

**第 6 步：收尾（程序）。** `research('finalize')` 合并各段分析，删掉引用不存在的句子并记下删了几条，写入 `analysis.json` 和 `judgments.json`，重新渲染报告（引用悬停可看到原文段落），写入指纹。

**第 7 步：独立校验与展示。** 后端的 `research_result` 重新检查：范围是否一致、必需文件是否齐全、每个文件（包括原始申报和证据包）的指纹是否匹配、分析引用是否真实存在、Excel 是否重算通过。结果卡片读取 `progress.json` 显示每一步的状态和耗时，研究进行中每 10 秒自动刷新。

**第 8 步：你确认判断。** 在“判断复核”里采纳或不采纳。`POST /threads/{id}/company-research/judgments` 保存你的决定并算出正式判断：新判断采纳才算数；复核项采纳就用新措辞，不采纳就保留旧措辞；没有被复核到的旧判断原样保留。下一次复核检验的就是这组正式判断。

## 各 Agent 之间怎么调度

标 ★ 的是公司研究实际走的路径。

```mermaid
flowchart TD
    User["你：网页前端<br/>公司研究表单 / 结果卡片 / 对话"]
    Backend["后端服务（FastAPI）<br/>建线程、锁定范围、保存身份和版本<br/>按角色组装主 Agent，结束后独立校验"]
    CoS["Chief of Staff（总管）<br/>在 Home 工作，把工作区的活交给该区分析师"]
    Analyst["★ Analyst（工作区主 Agent）<br/>启动研究工作流、汇报结果、回答追问"]
    Task["Task 工具<br/>临时派一个子 Agent"]
    Workflow["★ RunWorkflow 工作流引擎<br/>company-research（固定 JS 脚本）"]
    Program["★ research()：研究程序<br/>collect / prepare / finalize<br/>在沙箱里直接运行，不经过模型"]
    SecAnalyst["★ sec-analyst × N（并行）<br/>只读证据包，写分析、提判断、复核旧判断"]
    Others["research / general-purpose /<br/>data-prep / equity-analyst / report-builder<br/>普通对话用，公司研究不用"]
    Sandbox["Docker 沙箱<br/>研究文件夹 research/线程ID"]
    User --> Backend
    Backend --> CoS
    Backend --> Analyst
    CoS -->|派活| Analyst
    Analyst --> Task --> Others
    Analyst --> Workflow
    Workflow -->|① 准备| Program
    Workflow -->|② 分析| SecAnalyst
    Workflow -->|③ 收尾| Program
    Program --> Sandbox
    SecAnalyst -->|只读| Sandbox
    Others --> Sandbox
    Workflow -. 完成后唤醒 .-> Analyst
```

### 主 Agent 两种角色

同一套主 Agent 代码有两种角色（`src/ptc_agent/agent/roles.py`）：

- **Chief of Staff（总管）**：在 Home 工作，看得到所有工作区，把工作区的活交给那里的分析师。交办公司研究时，`delegate_to_analyst` 带上 `company_research` 研究范围（CIK、截止日等），系统直接创建带范围的研究线程，并沿用你最近一次填写的 SEC 身份；分析师启动工作流后先不汇报，等工作流结果回来那一轮才汇报，所以总管可以并行交办几家公司，再合并对比。
- **Analyst（分析师）**：一个工作区的主 Agent。**公司研究线程由工作区的 Analyst 负责。**

主 Agent 外面包着后台编排器（`BackgroundSubagentOrchestrator`）：派出任务后主 Agent 可以先结束回复，后台任务完成时编排器再唤醒它继续。所以“聊天回复结束了，研究还在跑”是正常的。

### 两种派活方式

| 方式 | 怎么工作 | 适合 |
| --- | --- | --- |
| `Task` 工具 | 每调用一次，在后台启动一个子 Agent，由大模型临场决定派给谁 | 零散、临时的分工 |
| `RunWorkflow` 工作流 | 在服务器的 QuickJS 沙箱里跑一段固定 JS 脚本：`phase()` 分阶段，`agent()` 派子 Agent，`parallel()` 并行，`pipeline()` 串行，`research()` 运行研究程序 | 固定、可复现的流水线 |

主 Agent 的提示里有一张**能力表**（`src/ptc_agent/agent/capabilities.py`：子 Agent 的能力卡写在代码里，工作流的写在 `capability.json`，缺卡会报错）和一张“该用哪种方式”的路由表。协作有三种模式：分头再汇总、交接、写—核—改（最多 2 轮，由只读的 `verifier` 核对）。每轮最多新派 16 个子 Agent，超出时要求收尾。

`peer-comparison` 工作流在主公司研究之外，用 `research()` 的 `collect_peer` 动作并行采集最多 4 家同业，按同一口径（收入、增速、净利率、自由现金流、资产负债率、市盈率）写进 `peers.json`，报告和结果卡片都有同业页签。

`research()` 有严格边界：只在内置工作流、且只在研究线程里可用；研究目录固定为 `research/<线程ID>`；只允许 collect / collect_peer / prepare / finalize 几个动作。SEC 响应缓存在工作区 `research/.cache/<CIK>`（缓存抓取时间晚于截止时刻才复用），多进程共享 SEC 限速，同业并行采集合计约每秒 7 次以内。工作流默认上限：一次最多派 64 次子 Agent，最多 8 个同时跑，每个限时 30 分钟，整次 4.5 小时。

### 子 Agent

定义在 `src/ptc_agent/agent/subagents/builtins.py`，在 `agent_config.yaml` 的 `subagents.enabled` 里开启。子 Agent 手里没有 `Task` 和 `RunWorkflow`，所以整个系统最多两层：主 Agent → 子 Agent。

| 子 Agent | 定位 | 工具 | 在公司研究里 |
| --- | --- | --- | --- |
| **sec-analyst** | 研究专用的证据分析员 | 只有文件工具（规则要求只读）；不联网、不跑代码、不加载技能 | ★ 写分析段落、提出核心判断、复核旧判断 |
| **valuation-analyst** | 估值段作者 | 只有文件工具 | ★ 有估值表时写估值段 |
| **verifier** | 只读核对，返回固定 JSON（通过 / 问题清单） | 只有文件工具 | 写—核—改协作里用 |
| research | 网页搜索调研 | 网页搜索、文件 | 不用 |
| general-purpose | 通用 | 代码、文件、bash、金融数据、搜索 | 不用 |
| data-prep | 从行情和基本面数据源批量取数 | 代码、文件、bash、金融数据 | 不用 |
| equity-analyst | 公司分析、估值、建模（仅工作区可派） | 代码、文件、bash、金融数据、搜索 | 不用 |
| report-builder | 做 DOCX、XLSX、PPTX、PDF | 代码、文件、bash | 不用 |

**一句话总结**：你 → 后端 → 工作区 Analyst → 工作流引擎（固定脚本）→ 研究程序做准备和收尾，多个 sec-analyst 并行写分析 → 后端独立校验 → 结果卡片 → 你确认判断。

## 最后你拿到什么

都在工作区的 `research/<线程ID>/` 目录下：

**给你看的：**

- `report.html`：研究报告。摘要卡片、业务、财务趋势、8 个季度、估值、同业对比（有同业时）、风险、核心判断；复核版还有“本次变化”和“新旧对照”。每句话后面有编号角标，悬停看到引用的段落，来源区按申报分组。正文只写自然语言，ID 和文件名在交付前清理（`core.reader_text`）。
- `research.xlsx`：工作簿。Overview（公式联动核心指标）、Financials、Metrics、Quarterly（季度值用公式由来源数据推出）、Changes（复核版）、来源、Checks。
- `judgments.json`：核心判断候选和复核建议，也是下一版复核的依据。
- `comparison.json`：新旧对照。新申报、修订、新期间、不可比项目、核心指标对比。
- `validation.json`：状态、错误列表、缺口列表。
- `workbook_check.json`：Excel 重算和审计结果。
- `valuation.json`：截止日股价（拆股还原）、市值、P/E、P/S、自由现金流收益率，以及各年末的倍数（`src/company_research/valuation.py`）。
- `peers.json`：同业对比表（有同业时）。

**给审计和复算用的：**

- `analysis.json`：合并后的文字分析和引用。
- `analysis/`：各段分析的原稿。
- `evidence/`：申报原文切出的编号段落，分析引用的就是这些编号。
- `sources.json`：SEC 来源清单。
- `raw/`：SEC 原始文件。
- `observations.json`：选中的原始财务数值。
- `quarters.json`：8 个财季的数值。
- `metrics.json`：计算出的指标。
- `calculate.py`、`research_core.py`、`requirements.txt`：不联网、不调模型就能离线重算指标。

**系统用的：**

- `request.json`：研究范围。
- `scope.json`：锁定的研究范围。
- `manifest.json`：所有文件的 SHA-256 指纹。
- `snapshot.json`：抓取时间。
- `progress.json`：运行进度，结果卡片据此显示每一步的状态和耗时。

**状态怎么看**：“已交付”（partial）且没有错误就是成功；缺口用中文说明，比如银行的现金流口径提示。资产负债表平衡校验把少数股东权益计入。20-F/40-F 境外发行人会在查找公司时提示，直接运行则以“资料不足”结束并只给一条原因。“校验未通过”（invalid）说明有文件被改动、引用无效或 Excel 公式出错。“资料不足”（blocked）说明截止日前的 SEC 资料不够做研究。“运行失败”会标出停在哪一步。
