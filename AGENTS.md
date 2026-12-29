# AGENTS.md

给 AI 编程工具和开发者的唯一说明。**只改这个文件**：Claude Code 通过 `CLAUDE.md` 里的 `@AGENTS.md` 读到它，Codex、Cursor 等直接读它。

## 项目是什么

FinWorkbench：在本机运行的 AI 投研工作台。核心是**公司研究流水线**：程序取数、计算、核对、封存，多个子 Agent 闭卷写作并互相核验。它建立在一个通用 Agent 平台上（FastAPI + LangGraph + React）。


| 需要什么                                 | 读哪里                                       |
| ---------------------------------------- | -------------------------------------------- |
| 能力、启动、限制                         | [README.md](README.md)                       |
| 运转方式、**已经定下来的决定**、代码地图 | [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) |
| 写工作流                                 | [docs/WORKFLOWS.md](docs/WORKFLOWS.md)       |
| 改界面                                   | [DESIGN.md](DESIGN.md)                       |

**进入这些目录前，先读它自己的说明**（规则更细）：

- `web/AGENTS.md`：前端
- `src/server/AGENTS.md`：服务端分层、多进程、事件流
- `src/tools/AGENTS.md`、`src/ptc_agent/agent/tools/AGENTS.md`：给模型看的工具说明怎么写
- `src/ptc_agent/agent/prompts/templates/AGENTS.md`：提示词模板
- `mcp_servers/AGENT_CONTRACT.md`、`plugins/README.md`：MCP 工具和插件
- `desktop/AGENTS.md`：桌面壳；`cli/README.md`：命令行；`helper/contract/README.md`：连接助手的文件格式
- `libs/*/README.md`：行情协议、图表两个独立的包

## 目录


| 目录                                          | 内容                                                         |
| --------------------------------------------- | ------------------------------------------------------------ |
| `workflows/`                                  | 工作流；`_lib/` 是共享的质量关口和步骤执行                   |
| `src/company_research/`                       | 研究程序（取数、计算、证据、核对、渲染），在沙箱里运行       |
| `src/ptc_agent/`                              | Agent 装配、中间件、子 Agent、工作流引擎、沙箱               |
| `src/server/`                                 | API、运行管理、业务服务、数据库访问                          |
| `src/tools/`、`src/data_client/`、`src/llms/` | 直连工具、数据源、模型清单和适配                             |
| `plugins/`、`mcp_servers/`                    | 自带的技能和 MCP 数据工具；MCP 公共代码                      |
| `web/`、`cli/`、`desktop/`、`helper/`         | 前端、命令行、Electron 壳、macOS 连接助手（Rust）            |
| `libs/`                                       | `market-protocol`（行情数据协议）、`chartkit`（图表）        |
| `migrations/`                                 | 数据库迁移（Alembic）                                        |
| `tests/`                                      | `research/` 研究流水线；`unit/`；`integration/` 需要真实服务 |
| `config.yaml`、`agent_config.yaml`、`.env`    | 服务行为；模型、沙箱、角色；密钥                             |

## 常用命令

```bash
make install                  # 安装依赖
make up PROVIDER=docker       # 第一次启动；之后用 docker compose up
docker compose stop           # 停掉全部服务，数据都保留
make research-check           # 检查本机环境
make help                     # 全部命令

# 后端测试
.venv/bin/python -m pytest tests/research tests/unit/middleware/workflow -q -n 4   # 改研究或工作流
.venv/bin/python -m pytest tests/unit tests/research -q -n 6                       # 全部
make lint

# 前端（在 web/ 里）
pnpm typecheck
pnpm exec vitest run <测试文件>
pnpm build
```

仓库没有 CI，所有检查都要自己在本地跑。

**真实接口验收**（需要服务在运行，会产生模型费用；可以直接跑，跑完报告费用）：

```bash
.venv/bin/python scripts/research_e2e.py --scenario aapl:320193:2024-12-31   # 跑一次研究
.venv/bin/python scripts/collab_e2e.py --tag <名字>                          # 协作场景
make research-bench THREADS="<线程ID>:aapl"                                  # 和基线对比
```

结果写进不入库的 `output/`；基线是 `scripts/research_baseline.json`。

**其他脚本**（`scripts/`，用到才跑）


| 做什么                                          | 命令                                                                    |
| ----------------------------------------------- | ----------------------------------------------------------------------- |
| 多进程故障演练（改生命周期、事件流、outbox 后） | `scripts/multiworker_gate/gate.py`，见同目录 README，会产生模型费用     |
| 积累核心判断的历次复核                          | `scripts/judgment_backtest.py`，会产生模型费用                          |
| 看提示词最终长什么样                            | `scripts/utils/render_prompt.py`                                        |
| 探测数据商权限，生成取数顺序                    | `make data-probe`                                                       |
| 清理沙箱里的 SEC 缓存                           | `make research-cache-clean`                                             |
| 压缩旧对话快照、查无主文件、修复坏线程          | `scripts/ops/`，先看文件开头的说明；改数据的大多要加 `--apply` 才真的写 |

## 不能破坏的底线

1. **数字、引用、独立核验、截止日和封存只由程序把关**，任何流程、角色或提示词都不能绕过。
2. **时点正确**：研究范围创建后不可改，只用截止时刻前被 SEC 接受的申报。
3. **写的人不核自己，核的人不写。**
4. **SEC 身份（姓名、邮箱）和密钥**不进提示词、日志、沙箱文件或提交。
5. **规则对所有可研究的公司成立**：由行业、实际披露和证据驱动，不为某家公司写特例或调阈值；缺数据时写明缺口，不失败。验收用的公司只是例子。
6. **保持可扩展**：新增流程不改宿主代码，宿主按能力卡的权限放行，不认流程名字；流程、自由派活和团队能互相调用。

## 改这里，也要改那里


| 改了什么                                  | 同步什么                                                                                                                                  |
| ----------------------------------------- | ----------------------------------------------------------------------------------------------------------------------------------------- |
| 研究段落、备忘录大纲、工作流参数、角色    | 程序、`workflow.js`、`capability.json`、技能说明；`tests/research/test_consistency.py` 会报出遗漏                                         |
| 主 Agent 的工具或系统提示、模型清单       | `.venv/bin/python -m tests.unit.llms.test_request_lock`，并检查 `request_lock.json` 的差异是否符合预期                                    |
| MCP 工具的说明或签名                      | `.venv/bin/python scripts/utils/update_agent_docstring_lock.py`                                                                           |
| 沙箱目录布局`src/ptc_agent/core/paths.py` | `.venv/bin/python scripts/gen_agent_paths.py`                                                                                             |
| 前端文案                                  | `zh-CN.json` 和 `en-US.json` 一起改                                                                                                       |
| 数据库结构                                | 新增一个迁移，不改旧的                                                                                                                    |
| 流程步骤、角色、协作方式                  | `docs/images/` 里对应的图（SVG，直接改文字；和报告同一套论文风：暖白底、宋体标题、细线直角框，低饱和色条固定表示由谁做：深蓝程序、浅蓝 Agent、绿色核验、赭色用户、灰色存储）；报告版式变了，换 `report.png` |
| 新的聊天事件类型                          | 先登记回放来源，见`src/server/AGENTS.md`                                                                                                  |

## 容易踩的坑

- **研究在跑时不要改 `src/`、`plugins/` 等 Python 代码**：后端会自动重启并打断它。改完等重启稳定，再开始真实运行。
- **不要用 `docker compose down -v`**：会删掉全部研究数据。
- **不要把仓库放在“桌面”或“文稿”**：iCloud 会触碰文件、留下副本。
- `.venv` 是指向 `~/.venvs/` 的链接，按仓库路径区分；移动仓库后重新运行 `make install`。
- `ptc_agent` 直接导入，**不要写 `src.ptc_agent`**，否则同一模块会有两份。
- `src/company_research/`、`src/data_client/`、`libs/` 下的两个包会**整个传进沙箱**，不要在里面放说明文档或临时文件。
- 写提示词时，几次派活共用的内容放前面，因任务而变的放最后，否则提示缓存失效。
- 服务端可能有多个进程：不要把进程内存当成事实依据。
- `partial` 是研究的正常交付状态，不是失败。
- 比较性能看 token 和调用次数；模型价格随时段变化，单次耗时有波动。

## 写代码

- 只写需求要的：不加用不到的抽象、配置和兜底。沿用已有模块和写法，改动尽量小。
- **不为通过测试改提示词。** 提示词只写角色、边界和普遍适用的原则，不出现具体公司、日期或验收题里的句子。结果不对时，先查数据、工具说明和流程。
- **每个 Agent、环节和界面元素都要有测得出的收益**，没有就去掉；试了没用就撤回。
- 能由程序确定的事不交给模型：数值、单位、期间、比率和对账用固定程序或 PTC 代码核对，模型只判断语义，这样上下文更小，也不受幻觉影响；能并行就并行，能少一次模型调用就少一次。
- 注释只解释为什么，不复述代码；沿用所在文件的语言（源码注释目前是英文）。

## 测试和验证

- 推送前离线测试必须全过，如实报告失败，不隐瞒。改行为要有测试；修错误先写能复现的测试。
- 改了界面，还要在浏览器里看桌面和手机宽度、浅色和深色。
- 改了 Agent、提示词、工作流或取数，单测不够，要用真实接口验证，但省着用，最后一轮换没用过的公司。
- 做取舍的对照至少各跑两次；没参与调试的公司，只有第一次运行算数。

## Git 和推送

- **每完成一个大阶段或大功能，推送一次 `main`**，本地和 GitHub 保持一致；小改动先在本地提交。不开长期分支。
- 按内容拆成多个真实提交，不用空提交凑数。标题用英文，说明做了什么。
- **作者和提交者只有仓库所有者，不加 `Co-Authored-By` 或任何工具署名。**
- 推送前：离线测试通过、相关文档已更新、`git status` 里没有密钥、`.env`、`output/` 或临时文件。
- 不强制推送，不改写已推送的历史。

## 文档

- **只写现在是什么样，不写过程。** 计划（`PLAN*.md`）、进度、验收记录和截图只留本地，不提交；历史在 git 里。
- **大计划收尾时，先把相关文档更新完再推送**，否则不算完成：
  - 能力或限制变了，改 `README.md`；
  - 做法或取舍变了，改 `docs/ARCHITECTURE.md`，试过又撤回的在“设计决定”里加一行原因；
  - 规则、命令或坑变了，改对应目录的 `AGENTS.md`；界面规则改 `DESIGN.md`。
- 直接改写旧内容，不要追加“第几阶段更新”；抓重点，不越写越长。
- 说明文档都用中文。新目录需要自己的说明时写 `AGENTS.md`，旁边放一个只引入 `@AGENTS.md` 的 `CLAUDE.md`。

## 协作和效率

- 用中文回复用户，说人话，简洁。
- **先一次查全，再集中修，最后统一测**：不要改一处测一轮。中途只跑相关的测试文件，全套测试每批改动跑一次；能不调模型就查出来的问题，先用免费的程序检查找。
- 互不依赖的命令一次同时发出，能拆开的工作可以开多个子 Agent 或线程并发；真实研究可以并发 4–6 家：DeepSeek 按账号限制同时进行的请求数（`deepseek-flash` 2500，`deepseek-v4-pro` 500，超过返回 429），一家最多同时约 9 个；要盯的是本机和后端的负载，出现 429、后端停顿或接口变慢就降下来。
- 几十秒以上的命令放后台，同时做不依赖它的事。
- 后台任务在读的代码和数据先别改；测速单独跑，不和其他任务抢资源（全套测试和真实研究同时跑，曾拖垮过后端）。

## Bash 输出控制

- 执行可能产生大量输出的命令（如 `find`、`grep -r`、`git log`、依赖安装、构建、测试）时，必须用 `head`、`tail` 或 `grep` 截断，默认不超过 100 行。
- 查看文件内容时，使用 Read 工具并指定 `offset` 和 `limit`，不要用 `cat` 读取大文件。
- 需要完整日志时，先把输出写入文件，再用 `grep` 或 `tail` 只查看关键部分。
- 排查错误时优先用 `grep -inE "error|fail|exception"` 定位，不要直接打印全部日志。
- 长输出占用上下文较多时，提醒用户用 `/compact` 压缩或开新会话。

## 边界

**直接做**：读代码、跑离线测试、改代码和文档，按上面的规则提交和推送。

**先问**：加新的外部服务或大型依赖；改“不能破坏的底线”；删除用户数据；改写 Git 历史；接入真实交易。

**绝不**：提交密钥或 `.env`；让模型绕过审批下单；把用户的姓名、邮箱、持仓发给搜索等外部服务（SEC 要求的访问身份除外，由服务端发送）；停掉不是自己启动的进程；没验证就说完成。
