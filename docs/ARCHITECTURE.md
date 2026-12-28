# 系统架构

写给要改这个项目的人：系统怎么运转、为什么这样设计、哪些路已经试过。日常规则在 [AGENTS.md](../AGENTS.md)，写工作流看 [WORKFLOWS.md](WORKFLOWS.md)。

- [1. 总览](#1-总览)
- [2. 多 Agent：一个底座，三种用法](#2-多-agent一个底座三种用法)
- [3. 公司研究怎么跑](#3-公司研究怎么跑)
- [4. 交付之后](#4-交付之后)
- [5. 可靠性和数据归属](#5-可靠性和数据归属)
- [6. 已经定下来的事](#6-已经定下来的事)
- [7. 代码地图](#7-代码地图)

## 1. 总览

```mermaid
flowchart TB
    subgraph App["研究应用层"]
      UI["研究表单 · 结果卡 · 工作流入口"]
      WF["工作流 workflows/"]
      Prog["研究程序 company_research"]
    end
    subgraph Agent["Agent 平台层"]
      Main["主 Agent（Analyst / Chief of Staff）"]
      Reg["能力登记"]
      Engine["工作流引擎（QuickJS）"]
      Board["协作板"]
      Gate["质量关口"]
      Subs["子 Agent"]
    end
    subgraph Infra["基础设施"]
      API["FastAPI + SSE"]
      DB["PostgreSQL · Redis"]
      Box["沙箱（Docker / Daytona / E2B / SSH）"]
      Ext["模型 · SEC · 行情"]
    end
    UI --> API --> Main --> Engine
    Reg --> Engine --> WF
    WF --> Prog --> Box
    WF --> Gate --> Subs --> Ext
    Engine --> Board
    Main --> Subs
    API --> DB
    Prog --> Ext
```

**五个不能混用的对象**

| 对象 | 含义 |
| --- | --- |
| Workspace | 一个研究主题的文件、记忆和线程的归属 |
| Thread | 一段持续的对话；一份公司研究固定对应一个线程 |
| Run | 一次执行，有自己的生命周期和账本记录 |
| Computer / Sandbox | 实际运行代码、存放文件的环境 |
| Artifact | 交付给用户看的文件 |

**PTC（Programmatic Tool Calling）** 是平台的基本思路：MCP 工具的 Schema 被生成为 Python 模块，Agent 写一段代码在沙箱里完成取数、循环和计算，模型只读结果摘要。工具优先支持一次传多家公司，一段代码就能取齐。SEC、FRED、Alpaca 的数据由服务端代取（`services/open_data/`），key 和 SEC 身份不进沙箱。有外部副作用的工具（如下单）不走这条路，由服务端逐次授权。

## 2. 多 Agent：一个底座，三种用法

| 用法 | 谁定步骤 | 适合 |
| --- | --- | --- |
| 固定流程 `RunWorkflow` | 写好的步骤（`workflow.json` 或脚本） | 反复做、要可复现 |
| 自由派活 `Task` | 主 Agent 边做边派 | 没有现成流程的多数任务 |
| 动态团队 `team` | 模型排计划，程序检查后执行 | 用户要求组队、要求逐句核对，或打算存成流程 |

一两步能答的问题，主 Agent 自己做。三种用法可以互相调用，共用四样东西：

- **能力登记**：自带、插件、用户保存的工作流是同一种条目，都有能力卡（用途、何时用、何时别用、参数、权限）。宿主按卡上的权限放行，不认名字。
- **执行引擎**：并发和派活上限、超时、按失败原因重试、运行账本、续跑。
- **协作板**：每个线程一份，记录发现、产物、请求和决定。状态由程序判定；同一指标出现两个对不上的数字会标为有争议。子 Agent 只收到与自己有关的条目，不广播。
- **质量关口**：写 → 程序核对数字和引用 → 核验员逐句给结论 → 只改有问题的句子 → 只复核改过的 → 仍不通过就删去并写明。

**派活契约**：每次派活都带任务单（目标、输入、范围、交付、验收）。带 Schema 的回答不合格时，附上原因再问一次。

**成员之间怎么交流**

| 收件人 | 怎么送达 |
| --- | --- |
| 正在运行的队友 | 放进它的信箱，它下一次思考前读到，用协作板回答 |
| 已完成的队友 | 带着自己的上下文续答一轮，不换新人 |
| 一个角色 | 新派一位帮手 |
| 主 Agent | 正在运行就送信箱；这一轮已结束就转成给用户的问题 |
| 用户 | 对话里出现问题卡，必须带默认假设；不回答就按假设继续，并写进结果 |

- 提问人可以不等（`wait=false`），答复自动送到；收工前还有没回来的答复时，程序先等一会儿。
- 协作板上的条目被否定或出现争议时，程序通知引用过它的成员；已收工的，结果上标“引用的数字已更正”。
- 两人互相等待会被直接打回，相同的问题并成一个，没读到的消息退回提问人。核验员和封存研究里的角色不收信。
- 问答和通知显示在任务面板的时间线里。

**缺口和分歧由程序推进**：步骤报告“没有它就达不到目标”的缺口时，程序当场派一位去补，只补一轮；两个来源对不上且还没查过原始申报时，去查申报。买卖这类没有标准答案的问题用**有界讨论**：双方闭卷各写最强理由，回应一轮，由没参与的一方裁定，不投票。改过一次仍被核验员退回的句子直接删去，查过仍对不上的数字两个版本都列给读者。

**角色**

| 角色 | 做什么 |
| --- | --- |
| Chief of Staff | 在 Home 里统筹，批量研究、合并对比 |
| Analyst | 工作区的主 Agent，负责和用户对话、派活、汇报 |
| `sec-analyst` | 按证据写业务、趋势、风险、同业、变化和核心判断，回答追问 |
| `valuation-analyst` | 按程序算好的估值表写估值，不自己取行情 |
| `equity-analyst` | 投资备忘录、开放任务里的综合分析 |
| `verifier` | 逐句判断引用是否支撑，只读，不改写 |
| `research-editor` | 通读全文，删重复和矛盾，写摘要，不加新事实 |
| `research`、`data-prep`、`report-builder`、`general-purpose` | 联网查资料、取数清洗、做成品、通用任务 |

**防止失控的上限**

| 限制 | 值 |
| --- | --- |
| 主 Agent 每次请求派活 | 16 次（流程内部的另算） |
| 一次工作流 | 64 次派活，最多 8 个同时跑 |
| 一个子 Agent | 小 10 分钟 20 次调用、标准 30 分钟 60 次、大 60 分钟 120 次；七成时提醒收尾 |
| 补缺口 | 每步 2 个，每次运行 6 个，只补一轮，任务为小档 |
| 流程嵌套 | 1 层 |
| 队友求助 | 1 层，每人 3 次，每次运行 12 次 |
| 声明式流程步骤 | 24 步；动态团队 12 步、最多重排 2 次 |
| 批量研究 | 16 家，同时 4 家 |

## 3. 公司研究怎么跑

```mermaid
sequenceDiagram
    participant U as 用户
    participant S as 服务端
    participant W as 工作流
    participant P as 研究程序（沙箱）
    participant A as 子 Agent
    U->>S: 公司、截止日、重点、同业
    S->>S: 确认公司，锁定范围
    S->>W: 直接启动（不经过模型）
    W->>P: collect、prepare：取数、计算、证据、简报
    W->>A: 各段并行写初稿
    W->>P: check：引用、数字、覆盖面
    W->>A: 核验员逐句核对
    par 有问题的段落
        W->>A: 原作者只交回改动，再核改过的句子
    and
        W->>A: 主编只读已通过的句子，写摘要
    end
    W->>P: finalize：合并、渲染、封存
    S->>S: 独立复查范围、指纹、引用、Excel
    S-->>U: 程序生成汇报，结果卡显示复查结果
```

1. **锁定范围**：公司、截止时刻、重点和同业写进线程元数据，之后任何 Agent 都改不了。截止时刻取“截止日纽约时间 23:59:59”和“现在”中较早的。SEC 要求的姓名和邮箱只在服务端。
2. **服务端启动**：主 Agent 的第一次模型调用由中间件直接答成启动工作流，下一次答成“正在后台运行”并结束本轮。
3. **取数和计算**：`collect` 只收截止时刻前被 SEC 接受的申报；`prepare` 算指标、切证据、做估值表和 Excel，并给每一段写一份**证据简报**（该看什么、可引用的 ID、必须覆盖什么）。全程不调用模型。
4. **闭卷写作**：子 Agent 没有任何工具，证据全在提示里，一次派活就是一次模型调用。缺什么写进 `needs`，由程序查找后交给修改轮。
5. **程序核对**：引用 ID 是否存在；每个数字是否等于所引来源的值，或两个值的比率、变化、差额；检查清单是否覆盖。写错期间这类能确定的错误由程序直接改正。
6. **核验、修改、统稿**：核验员必须对每句给结论。有问题的退回原作者改一次，仍不合格才删，原因写进 `quality.json`。主编的摘要如果只是复述已核过的句子，由程序确认，否则再核一次。
7. **封存和复查**：所有文件写 SHA-256 指纹。**聊天回复不是交付证明，结果卡上的服务端复查才是。** 正常交付的状态通常是 `partial`（可供阅读），不代表失败。

**行业和境外发行人**：行业由 SIC 代码判断，再按公司实际披露修正；检查清单只要求公司披露了的数据，不适用的写明原因。境外发行人按年报研究，读 IFRS 或 US GAAP 标签，用报告币种写金额。

**引用 ID**：`fact:revenue:FY2025Q3` 是单季，`…YTD-Q3` 是申报累计，`calc:…` 是程序算出的值。写作者可以写 `{短 ID}` 占位，由程序填入数字和来源。

**研究文件夹** `research/<线程 ID>/`

| 用途 | 文件 |
| --- | --- |
| 给人看 | `report.html`、`research.xlsx`、`quality.json`、`judgments.json`、`comparison.json`、`peers.json`、`valuation.json` |
| 审计和复算 | `briefs/`、`evidence/`、`raw/`、`analysis/`、`observations.json`、`metrics.json`、`calculate.py` |
| 系统用 | `scope.json`、`manifest.json`、`progress.json`、`validation.json`、`run_ledger.json` |
| 之后生成 | `answers/`（追问）、`memo/`（备忘录） |

`quality.json` 记录交付了什么、核过什么、删了什么；`run_ledger.json` 记录每个子 Agent 的耗时、调用和费用。

## 4. 交付之后

- **追问**（`research-question`）、**备忘录**（`research-memo`）、**反方审查**（`research-challenge`）都用同一份研究资料和同一个质量关口。
- **封存后仍可继续工作**：同一线程恢复全部工具，可以查截止日之后的事。新文件写在 `research/` 之外；封存的文件被改动会从副本恢复。
- **用新数据复核**：新建一个版本，逐条复核用户采纳过的判断。没有写出或没通过核对的复核记为“没有新证据”，旧判断不会消失。
- **批量研究**：对比表由程序从各家封存文件生成，总结里的数字要过程序核对；不同币种不相加、不排名；已有定论的复核不到 10 条就不给比例。
- **新财报提醒**：交易日纽约时间 18:00 后检查，只提醒、不自动开跑，因为截止日和复核对象需要用户确认。

### 投资讨论和模拟账户

`investment-review` 回答“这只股票要不要买、加、减、卖”：程序一次取齐行情、财报、申报、风险和历史基准 → 分析员查业务估值和消息催化 → 作出判断 → 结论逐句核对。判断的方式由用户选（参数 `mode`）：`quick` 一位分析员查完直接判断；`debate` 双方讨论一轮，由没参与的一方裁定；`both` 用同一份资料让两种做法各自判断，互相看不到，报告分开写出两边的结论、依据和反对理由；不一致时不投票、不下单。“不买”和“不动”是正常结论，并且总要和直接持有 SPY 比较。

模拟账户（`services/sim_account/`）是它的一个应用，用真实行情，不连接券商：

- **流水是唯一依据**：`sim_ledger` 只追加，现金、持仓和净值都由它重算。
- **成交**：只认下单之后、常规交易时段内的真实成交价；休市的单排到下个开盘，当天没成交就过期。分红、拆股按除权日入账，卖出收规费。
- **下单走券商订单的同一套账本和审批**。限额（单只、行业、现金、每日笔数、回撤）由程序在锁内检查，只有用户能在页面上改。
- **自动运行先由程序看有没有新情况**，没有就不调用模型。每天费用上限只管这些运行，不影响用户自己的提问和研究。

## 5. 可靠性和数据归属

| 情况 | 处理 |
| --- | --- |
| 某个子 Agent 失败 | 限时；超时、限流、格式错误各按原因重试一次；某段写不出来只记缺口 |
| 角色被关闭 | 自动换替补并记进账本；核验和主编有保留名额；作者不能顶替核验员 |
| 研究中断 | 初稿和定稿随写随存，“从失败处继续”只做剩下的；重启后自动续跑，最多 3 次 |
| 其他流程中断 | 输入没变的步骤直接用原结果 |
| 电脑睡眠 | 比较墙上时间和单调时钟，差超过 10 秒算睡眠；醒来后重发断掉的派活，超时扣掉睡眠时间 |
| 模型服务中断 | 重试 → 换同一个 key 下的另一个模型 → 暂停等待并定时探测，恢复后从断点继续；界面显示已等多久 |
| 数据源连续失败 | 该来源休息一会儿，自动换下一个；结果写明来源和时间；设置页显示每个来源的状态 |
| 研究失败 | 由程序报告，主 Agent 不得自己拼一份结果 |

**哪里是事实的依据**

| 内容 | 位置 |
| --- | --- |
| 运行状态 | PostgreSQL 运行账本 |
| 对话历史 | LangGraph checkpoint |
| 实时事件 | Redis Stream，只用于断线重连，不是档案 |
| 用户记忆 / 工作区记忆 | Store，分别按 `user_id`、`user_id + workspace_id` 隔离 |
| 研究文件 | 沙箱，封存指纹在线程记录里 |

- 应用数据和 checkpoint 用两个独立的数据库连接池。
- 三种恢复是不同的机制：刷新页面是重连事件流，打开旧线程是从 checkpoint 重放，进程丢失是按账本收尾。
- 子 Agent 不能写长期记忆，但这只是文件工具层的限制，沙箱里的代码不受它约束。
- 下单类操作先建持久记录，再批准，再消费一次性授权。结果不明时先对账，不能直接重试。

## 6. 已经定下来的事

改动前先看这里，避免重走。标“实测”的有真实运行对照。

| 决定 | 原因 |
| --- | --- |
| 固定步骤由程序跑，不让模型规划 | 早期主 Agent 会自己取数、编造 SEC 身份、用 `sleep` 轮询 |
| 写作和核验闭卷 | 实测：带工具时，一家银行的证据分析员调用了 130 次模型，主要在翻文件 |
| 共用内容放提示最前，因任务而变的放最后 | 实测：缓存命中率从约 10% 升到 45–83% |
| 有问题先改一次，不直接删 | 很多句子只是 ID 写错 |
| 主编和修改并行 | 串行层数从最多 7 层降到 4 层 |
| 主编、核验员用低推理 | 实测：主编时间减半；核验员检出率 90% 对 89%，输出少约三成 |
| `team` 不是默认 | 实测：时间和调用约为直接派活的两倍，结果不更准 |
| 备忘录一次写成 | 实测：分段并行慢 2–3 倍，调用 3–4 倍，已撤回 |
| 缺口只补一轮，且只补“没有它就达不到目标”的 | 实测：把未披露的项目也当缺口去补，一次运行会连锁派人，调用从 308 次涨到 678 次；收紧后 157 次 |
| 买卖问题让双方回应一轮 | 实测：4 家公司里，回应带来的新证据比首轮多 25%–108%，其中 3 家的新证据进了最终结论 |
| SEC 等数据由服务端代取，一次可传多家 | 实测：8 家公司 4 年的比率，从 123 次调用、715 秒降到 53 次、232 秒；同一题不写代码、逐个调工具要 129 次、352 秒 |
| 不设疑难仲裁角色 | 实测：38 份真实结果里，“改过一次又被核验员退回”出现 0 次，没有东西可裁；更强的模型只在主模型断供时顶替 |
| 不开 JSON 输出模式 | 实测：274 次派活只有 2 次格式错，重问即可 |
| 不做跨段批量核验 | 先写完的段要等后写完的段，拖长总时间 |
| 不写公司特例 | 规则由 SIC 行业、实际披露和证据驱动，缺数据就写明缺口 |

**量过的事实**：DeepSeek 高峰和非高峰的价格差约一倍，比较方案看 token 和调用次数，不看美元。单次运行有波动，做取舍至少各跑两次。

## 7. 代码地图

以下 `…/background_subagent/` 指 `src/ptc_agent/agent/middleware/background_subagent/`。

| 想改什么 | 从哪里看起 |
| --- | --- |
| 研究主流程 | `workflows/company-research/workflow.js` |
| 质量关口、声明式步骤 | `workflows/_lib/gate.js`、`plan.js` |
| 取数、准备、封存 | `src/company_research/cli.py`；指标 `core.py`；估值 `valuation.py`；调节表 `adjustments.py` |
| 证据和简报 | `src/company_research/evidence.py`、`briefs.py` |
| 数字、引用、覆盖核对 | `src/company_research/check.py` |
| 报告、备忘录、追问 | `src/company_research/report.py`、`memo.py`、`question.py` |
| 工作流引擎和账本 | `…/background_subagent/workflow/driver.py`、`engine.py` |
| 工作流登记、声明式检查、试跑、保存 | 同目录 `registry.py`、`declarative.py`、`dry_run.py`、`save.py` |
| 流程能调用的研究动作 | 同目录 `research_host.py` |
| 有界讨论 | `workflows/_lib/discuss.js` |
| 协作板、队友求助、任务单 | `…/background_subagent/board.py`、`teammate.py`、`task_envelope.py` |
| 闭卷、服务端启动研究 | `src/ptc_agent/agent/middleware/closed_book.py`、`research_launch.py` |
| 主 Agent 组装 | `src/ptc_agent/agent/agent.py`、`src/server/handlers/chat/ptc_run.py` |
| 角色和能力卡 | `src/ptc_agent/agent/subagents/builtins.py`、`src/ptc_agent/agent/capabilities.py`、`prompts/templates/subagents/roles/` |
| 上下文压缩、记忆 | `src/ptc_agent/agent/middleware/compaction/`、`src/ptc_agent/agent/filesystem_routes.py` |
| 交付复查、封存、跨线程读取 | `src/server/services/company_research.py`、`research_seal.py`、`research_access.py` |
| 重启续跑、新财报提醒 | `src/server/services/report_back/restart.py`、`src/server/services/filing_watch.py` |
| 批量研究 | `src/tools/secretary/research_batch.py` |
| 运行生命周期、断线恢复 | `src/server/services/runs/`、`src/server/database/runs/` |
| 公开数据（SEC、FRED、Alpaca）和程序算的检查 | `src/server/services/open_data/`；沙箱侧 `plugins/finworkbench_market_data/` |
| 投资讨论、模拟账户 | `workflows/investment-review/`、`src/server/services/sim_account/`、`src/tools/sim_account/`、`web/src/pages/SimAccount/` |
| 用量和数据源状态 | `src/server/app/account.py`、`web/src/pages/Settings/panels/AccountActivity.tsx` |
| 研究表单和结果卡 | `web/src/pages/ChatAgent/components/CompanyResearchForm.tsx`、`CompanyResearchResult.tsx` |
| 工作流界面 | 同目录 `WorkflowLauncher.tsx`、`WorkflowRunDetail.tsx` |
