# 金融研究 Agent 工作台

这是用于二次开发的金融研究工作台，展示名称为 FinWorkbench。它把市场资料检索、金融数据处理、沙箱代码执行、子 Agent 分工、跨会话研究记忆和报告交付放在同一套 Web 应用中。当前源码快照整理于 2026 年 11 月 17 日。

建议先阅读随包的项目深度介绍文档，再从 `src/ptc_agent/agent/agent.py` 进入执行核心。本包是完整应用源码，包含前端、后端、MCP 插件、数据协议库、图表库、迁移、测试、CLI、桌面壳和机器连接助手。依赖目录、运行数据与密钥不随包分发。

## 推荐演示业务

为一家公司建立研究 Workspace，拆分行业研究、财务数据整理、估值建模和报告生成任务；保存数据、假设与计算脚本，在新一轮财报到来时更新报告，并展示历史结论变化。个人项目优先做研究与模拟评估，真实交易连接属于需要单独接入和验证的扩展。

## 技术与模块

- 后端：Python 3.13 及以上、FastAPI、LangChain create_agent、LangGraph 持久化、DeepAgents 部分中间件。
- 前端：React 19、Vite、TypeScript、Tailwind、React Query、REST、SSE。
- 数据：PostgreSQL、psycopg 异步连接池、Redis；应用业务数据与 checkpoint 使用分开的连接池。
- 执行：Docker、Daytona、E2B、SSH；本地开发推荐 Docker。
- 金融工具：MCP、Yahoo Finance、FMP、SEC 资料、行情与宏观插件；部分接口需要额外账号或套餐。
- 产物：Python 数据分析、chartkit 图表、研究与文档 Skills、工作区文件。

## 环境准备

本机需要 Git 以外的常规开发工具即可，源码已包含在包内，无需拉取仓库。完整启动需要 Docker 与 Compose v2。手动开发需要 Python 3.13+、uv、Node.js 24+ 和各 `package.json` 中指定的 pnpm 版本。后端与沙箱 Python 的版本要求不同，请以各自配置为准。

推荐至少预留 8 GB 给后端容器，并为浏览器、数据库及沙箱另留余量；镜像和科学计算依赖首次下载较大。不要把源码目录放进自动同步 node_modules 的网盘。

## 一条本地部署路径

以下命令在项目根目录执行。仅在没有 `.env` 时复制模板；已有配置请保留，不要覆盖。

```bash
cp .env.example .env
```

编辑 `.env`，本地单用户可使用下列设置。密码仅用于本机开发，外网部署须另行设置认证与密钥。

```dotenv
HOST_MODE=oss
AUTH_USER_ID=local-dev-user
VITE_HOST_MODE=oss
VITE_AUTH_USER_ID=local-dev-user
COMPOSE_PROFILES=infra
SANDBOX_PROVIDER=docker
DB_PASSWORD=replace-with-your-local-db-password
REDIS_PASSWORD=replace-with-your-local-redis-password
BYOK_ENCRYPTION_KEY=replace-with-a-long-random-secret
```

模型访问仍然是必要条件。选择一种方案：在 `.env` 中填写模型提供商 API key，再把 `agent_config.yaml` 的 `llm.name` 改成 `src/llms/manifest/models.json` 中存在且账号可用的模型；或在应用内配置支持的个人模型授权。默认模型名称只是配置值，不保证你的账号拥有访问权。搜索服务、FMP 与云沙箱的 key 按需配置。

使用免费行情时，在应用插件页面或配置中启用 Yahoo 对应工具。工具插件的声明在 `plugins/`，主配置 `mcp.servers` 允许按名称覆盖插件默认值；请核对实际启用的服务器，不能只填 key 而不启用工具。

```bash
make up PROVIDER=docker
```

前端默认端口 5173，后端默认端口 8000，后端健康检查路径 `/health`。数据库和 Redis 由 infra profile 启动。`make up` 会准备沙箱镜像并构建应用，首次启动需要联网下载依赖。若启动失败，先看 `docker compose logs backend` 和 `docker compose logs cli`，再检查模型、数据库、Redis 与 Docker socket。

```bash
docker compose ps
curl http://localhost:8000/health
```

停止服务使用 `docker compose down`；不要在需要保留研究数据时随意删除数据库卷。

### Mac 公司研究模式

已接通 DeepSeek 后，可以在 Terminal 中启动关闭后端热重载的本地研究模式：

```bash
cd ~/Desktop/financial-research-agent
open -a Docker
docker info
docker compose version
make research-up
docker compose ps
make research-check
curl http://localhost:8000/health
open http://localhost:5173
```

首次下载依赖可能较慢。若 `make` 不可用，可先运行 `xcode-select --install`。检查脚本不打印密钥；启动期间若显示 FAIL，等待初始化后重试。健康检查通过仅表示服务可访问，模型和研究流程仍需单独验证。确认 `.env` 的本地模式、Docker 沙箱和 DeepSeek 配置可用；`agent_config.yaml` 的模型名为 `llm.name`，不要重复嵌套 `llm`。

#### 验证聊天和公司研究

1. 在网页中选择或创建 Docker 计算机和工作区，新建普通对话，发送“只回答 OK，不调用工具”，确认 DeepSeek 能回复。再让它执行 `print(2 + 2)` 并保存测试文件，检查代码执行、文件面板和刷新后的历史记录。
2. 在工作区对话输入框附近点击“公司研究”。例如输入 `AAPL` 或 CIK `320193`，选择 `2024-12-31`，填写真实 SEC 请求身份（项目名和联系邮箱，可使用 `financial-research-agent sumanaocean@gmail.com`），按需填写研究重点。
3. 点击“查找公司”，确认 Apple 和 CIK `0000320193`，再点击“开始研究”。等待结果卡片上的收集资料、整理与计算、撰写分析、校验交付四步完成（`company-research-v2` 工作流）；主 Agent 回复结束不一定代表后台任务已结束。
4. 在结果卡片上点击“查看报告”或“下载 Excel”，在“判断复核”里采纳核心判断。需要用新财报复核时，在卡片“…”菜单里点“用新数据复核”并选择更晚的截止日，例如 `2025-01-31`。公司或截止日改变时请创建新的研究线程；普通追问可复用原有快照。仅更新文字时，可更新 `analysis.json` 后运行 `company_research.cli render` 和 `seal`，保留已复核的工作簿。

研究文件位于工作区 `research/<线程 ID>/`：`report.html` 和 `research.xlsx` 是报告与工作簿；`request.json` 保存研究范围；`sources.json` 和 `raw/` 保存 SEC 来源与原始材料；`evidence/` 保存申报原文切出的编号段落；`observations.json`、`quarters.json` 和 `metrics.json` 保存数据、8 个财季及计算结果；`analysis.json` 和 `judgments.json` 保存分析、核心判断与引用；复核版的 `comparison.json` 保存新旧对照；`progress.json` 记录运行进度；`validation.json` 和 `manifest.json` 用于校验；`calculate.py`、`research_core.py` 和 `requirements.txt` 可用于复算。

选取资料依据 SEC 接受时间，而非仅看报告期。历史行情和估值时点无法核实时会留作缺口，状态可能显示“部分完成”；这不等于研究运行失败，也不代表缺失数据已经补齐。交付状态与运行状态是两回事。

如需离线复算，先下载整个研究目录，在该目录的 Terminal 中执行以下命令，再将输出与 `metrics.json` 对照。复算不需要再次访问 SEC 或调用模型。

```bash
python3 -m venv .research-venv
source .research-venv/bin/activate
python -m pip install -r requirements.txt
python calculate.py
```

进一步验收时，可在运行中刷新页面、在独立测试线程中停止任务、用较早截止日检查资料缺口，并对 MSFT（CIK `789019`）创建另一份研究，确认目录隔离。校验截止时间、来源、计算和文件指纹时，不应通过改写状态或重新生成指纹掩盖内容错误。服务端结果也可通过 `GET /api/v1/threads/<线程 ID>/company-research` 查看。

关闭浏览器页面不会停止后台服务。停止本地研究服务时，在 Terminal 中执行：

```bash
cd ~/Desktop/financial-research-agent
make research-down
```

该命令保留数据库和 Redis 数据卷。不要使用 `docker compose down -v`，以免删除需要保留的数据。如果另行在 Terminal 中手动运行了前端 `pnpm dev` 或后端开发服务器，请回到对应窗口按 **Control + C** 停止。

#### 日常启动与代码更新

首次启动或镜像不存在时，使用上面的 `make research-up` 构建镜像。日常停止后，如果代码和依赖没有变化，可以使用已有镜像启动，跳过显式构建：

```bash
cd ~/Desktop/financial-research-agent
docker compose -f docker-compose.yml -f deploy/compose.research.yml up -d
make research-check
```

代码更新后，根据改动范围处理：

- **前端页面代码**：Vite 通常会自动更新，必要时刷新浏览器。
- **后端 Python 代码**：研究模式关闭了后端热重载，以免中断正在进行的研究。确认没有研究任务运行后，只重启后端：

  ```bash
  docker compose -f docker-compose.yml -f deploy/compose.research.yml restart backend
  make research-check
  ```

- **依赖、Dockerfile 或图表构建资源**：可能需要重新构建，在项目根目录执行 `make research-up`。构建期间如需重建服务，先确认没有正在运行的研究任务。

当前后端镜像构建会在安装依赖之前复制 `README.md`；修改该文件也可能使后续构建缓存失效，导致依赖和浏览器重新安装。

#### 日志与排查

```bash
docker compose logs --tail=100 backend
docker compose logs --tail=100 cli
docker compose logs --tail=100 frontend
```

聊天失败时检查模型配置；代码执行失败时检查 Docker 和计算机状态；SEC 取数失败时检查请求身份、网络和限流；报告校验失败时检查研究范围、来源、计算及 manifest。重启或进程恢复后，应检查任务记录，不能假定它会从任意代码行继续执行。

## 手动开发

数据库、Redis 与沙箱服务仍需可用。服务端在根目录运行：

```bash
uv sync --frozen --extra test --python 3.13
uv run python server.py --reload
```

前端与 CLI 分别在自己的目录安装依赖：

```bash
cd web
pnpm install --frozen-lockfile
pnpm dev
```

```bash
cd cli
pnpm install --frozen-lockfile
pnpm build
```

本地手动后端需把 `.env` 的数据库主机改成可达地址，不能使用只有 Compose 网络内可见的 postgres 主机名。前端开发代理默认指向后端 8000；跨主机部署时另外检查代理、CORS 与公开应用地址。

## 代码阅读顺序

1. `agent_config.yaml`、`config.yaml`：模型、沙箱、MCP、上下文与服务行为。
2. `src/ptc_agent/agent/agent.py`：工具集合、角色、中间件与 create_agent 装配。
3. `src/ptc_agent/core/tool_generator.py`：MCP Schema 生成 Python wrapper。
4. `src/ptc_agent/agent/tools/code_execution.py` 与 `core/sandbox/`：代码执行和 provider 抽象。
5. `src/ptc_agent/agent/subagents/` 与 `middleware/background_subagent/`：子任务编译、后台执行与回报。
6. `src/ptc_agent/agent/backends/langgraph_store.py`、`filesystem_routes.py`：用户与工作区记忆。
7. `src/ptc_agent/agent/middleware/compaction/`：上下文压缩、笔记与历史窗口。
8. `src/server/services/runs/`、`database/runs/`：运行账本、流式传输与恢复。
9. `web/src/pages/ChatAgent/`：消息流、任务卡片、文件与报告展示。

## 验证命令

```bash
uv run pytest tests/unit/ -q --tb=short
uv run pytest tests/research/ -q --confcutdir=tests/research
cd web
pnpm typecheck
pnpm exec vitest run src/pages/ChatAgent/components/__tests__/CompanyResearchForm.test.tsx src/locales/__tests__/keys.test.ts
pnpm build
pnpm test
```

这些命令的全量运行可能需要较多内存和时间。真实 API、数据库和沙箱集成属于独立验证层，不能用单元测试替代。具体交付验证范围见 `VALIDATION.md`。

## 优先改造方向

### 已优化的部分

下面把第一、二阶段的全部优化合在一起，和**最初的原始代码**（首次提交 `24c5c12`）对比。原始代码是一个通用的 AI 金融助手平台，没有任何“公司研究”功能，研究只能在聊天里让 AI 自由发挥。

**发起和查看研究**

| 方面 | 优化前（原始代码） | 优化后 |
| --- | --- | --- |
| 怎么发起 | 在聊天里用文字描述需求，AI 自己决定怎么做 | 输入框旁有“公司研究”按钮：填公司和截止日，先确认是哪家公司再开始；SEC 身份填一次后自动记住 |
| 研究范围 | 没有“截止日”的概念，AI 可能用今天的数据 | 公司、截止日、精确截止时刻在提交时锁定，之后任何步骤都改不了 |
| 进度 | 只能看聊天回复，回复结束不代表任务结束 | 结果卡片显示 5 个步骤（收集资料、整理与计算、撰写分析、校验交付、确认判断），每步耗时一目了然，进行中自动刷新 |
| 看结果 | 自己去文件夹里找 AI 生成的文件 | 卡片上直接“查看报告”（右侧面板打开）和“下载 Excel”；概览、新旧对照、判断复核、全部文件分标签页 |
| 状态和问题 | 没有交付状态 | 明确区分“研究进行中 / 已交付 / 资料不足 / 校验未通过 / 运行失败”；缺口和错误用中文白话说明，比如“未提供估值”“有 2 条分析找不到原文出处，已删除” |
| 持续更新 | 每次都从零开始，没有版本 | 从旧报告一键“用新数据复核”，同一公司的各个版本可以切换查看 |

**数据和证据**

| 方面 | 优化前（原始代码） | 优化后 |
| --- | --- | --- |
| 数据来源 | AI 临场选择数据源，可能用网页搜索或实时行情 | 只用 SEC 官方申报，且只用截止时刻之前被 SEC 接受的版本，之后的修订一律排除 |
| 季度数据 | 没有 | 截止日前最近 8 个财季；季报里的累计值自动换算成单季，第四季度由全年减前三季，推算值有标记；数据修订和口径变化都会记录 |
| 引用 | 引用不固定，也不检查 | 申报原文切成带编号的段落，每句分析都要引到具体段落；不存在的引用会被自动删除并计数，报告里悬停就能看到原文 |
| 原始资料 | 不保存 | 申报原文、财务数据、证据段落全部保存，并写入 SHA-256 指纹，任何文件被改动都能发现 |
| 取数稳定性 | 没有固定取数程序 | 请求自动限速，遇到 SEC 限流或网络错误自动重试，申报原文并发下载 |

**计算和交付物**

| 方面 | 优化前（原始代码） | 优化后 |
| --- | --- | --- |
| 指标计算 | 由 AI 自己写代码或心算，结果不可复现 | 收入增长、净利率、自由现金流、资产负债率、现金流转化率等由固定程序计算，附带离线复算脚本，不联网也能重算 |
| 报告 | AI 自由生成，格式不固定 | 固定结构的 HTML 报告：业务、财务趋势、8 个季度、风险、核心判断、缺口；复核版加“本次变化摘要”和“新旧对照” |
| Excel | 视 AI 发挥 | 核心指标用公式联动，季度表的数字由来源数据用公式推出，有 Checks 汇总页；每次自动重算并审计公式错误 |
| 交付校验 | 没有 | 后端独立复查范围、文件、指纹、引用和 Excel 重算结果，研究线程结束后才检查，普通对话不受影响 |

**研究判断和复核**

| 方面 | 优化前（原始代码） | 优化后 |
| --- | --- | --- |
| 核心判断 | 没有 | 每次研究提出 3–5 条可被后续财报检验的核心判断，每条都有引用，由你逐条确认 |
| 新旧对照 | 没有 | 复核时自动列出新增申报、数据修订、新增期间和无法直接比较的项目，并对比核心指标 |
| 判断复核 | 没有 | 每条旧判断单独复核，给出“得到支持 / 被削弱 / 证据不一 / 没有新证据”和理由，必要时提出新措辞；你采纳或保留原判断后形成新版本，带到下一次复核 |

**Agent 工作流**

| 方面 | 优化前（原始代码） | 优化后 |
| --- | --- | --- |
| 流程由谁决定 | 主 Agent 每次临场决定做什么、派谁 | 固定的 `company-research-v2` 工作流：程序做准备和收尾，AI 只做分析和判断 |
| 固定步骤 | 由大模型子 Agent 代跑命令，多一轮模型调用和出错点 | 取数、计算、证据切分、新旧对照、Excel 重算、合并、封存全部由程序直接运行，不经过模型 |
| 写分析 | 一个通用子 Agent 包揽写作、重算 Excel、封存，最慢且容易漏步 | 研究专用的 `sec-analyst` 子 Agent 多个并行，各写一段或复核一条判断；它只有文件工具，不能联网或跑代码 |
| 失败时 | 整轮失败，或 AI 自己想办法绕过 | 某一段分析失败只记为缺口，其余照常交付；工作流失败时主 Agent 只报告错误，不能自己动手取数或编造 SEC 身份 |
| 安全边界 | 研究时仍可用网页搜索、实时行情和下单 | 研究线程关掉网页搜索、实时行情、下单和直连 MCP；SEC 身份只存在服务端，不进入聊天；研究流程不能被用户保存的同名工作流替换 |
| 本地运行 | 改代码会热重载，打断正在跑的任务 | 研究模式启动命令（`make research-up` / `research-check` / `research-down`）关闭热重载，并自检配置、Docker、后端和前端 |

**速度和成本**

原始代码没有研究流水线，无法直接计时，所以这里和第一阶段完成时的版本比较。测试样本：苹果，截止日 2024-12-31，真实 SEC 和 DeepSeek，在 Mac 上运行。

| 指标 | 第一阶段版本 | 现在 |
| --- | --- | --- |
| 研究流程耗时（工作流） | 184 秒 | 84 秒 |
| 其中取数和计算 | 33 秒，15 次模型调用 | 6 秒，0 次模型调用 |
| 其中写分析 | 150 秒，一个子 Agent 串行包揽 | 77 秒，4 个分析子 Agent 并行 |
| 从发起到交付封存 | 未单独计量 | 约 100–115 秒 |
| 整轮对话（发起到主 Agent 汇报完） | 342 秒 | 125 秒（快约 63%） |
| 模型调用次数 | 87 次 | 89 次（主 Agent 从 26 次降到 18 次） |
| 输入 token | 327 万 | 285 万 |
| 费用 | 0.051 美元 | 0.066 美元 |

费用略高，是因为 4 个分析子 Agent 并行、各自从冷缓存开始，缓存命中率从 96.6% 降到约 92%。主 Agent 不再空等或反复核对文件：启动工作流后就结束回复，完成后被唤醒汇报。用新数据复核（截止日 2025-01-31，复核 5 条判断、10 个分析子 Agent 并行）同样在 81 秒内完成流程，费用 0.10 美元。

详细测试记录见 [VALIDATION.md](VALIDATION.md)。

### 后续优化方向

- **历史行情和估值。** 接入能按截止日核实的历史股价，补上估值部分，让“已交付”不再总带估值缺口。
- **自动发现新财报。** 公司有新的 10-Q / 10-K 时提醒你，一键发起复核，仍由你确认判断。
- **跨公司比较。** 同一行业的几家公司用同一口径对比，复用现有的证据包和指标程序。
- **报告细节。** 报告里的缺口说明改成中文，段落引用直接跳到对应证据段落。
- **降低并行分析的成本。** 让并行的分析子 Agent 共享预热的上下文，把缓存命中率拉回 96% 以上。
- **更细的证据。** 把财报附注、业绩电话会和 8-K 纳入证据包，支持表格级引用。
- **判断的有效期和回测。** 记录每条判断从提出到被支持或削弱的过程，评估判断质量。
- **指标口径可配置。** 让你选择或自定义指标定义，并在报告里标明口径。
- **真实交易。** 若要接入，须单独测试权限变更、审批绑定、失败恢复和券商对账，不能把研究 Agent 的提示词当作交易授权。

本项目需要持久化后端和执行环境。Supabase 可承担 PostgreSQL 和认证等部分能力，Vercel 可用于适配后的前端托管；后台执行、Redis 和 Docker 沙箱仍需要独立服务。
