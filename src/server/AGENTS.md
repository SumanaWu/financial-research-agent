<!-- Modified on 2026-11-17 for local study distribution; display names and nonessential project links adjusted. See MODIFICATIONS.md. -->
# 服务端

FastAPI 服务：Agent 运行、对话和线程管理、工作区的 REST 与 SSE 接口。端点在 `/api/v1/threads/*`、`/api/v1/workspaces/*` 等，以 `app/` 里的路由为准。

> `src/server/` 的唯一说明。`CLAUDE.md` 通过 `@AGENTS.md` 引入；只改本文件。

## 分层（代码放对位置）

| 目录 | 职责 |
|---|---|
| `app/` | 路由定义和请求编排；不写 SQL，数据库访问经 services |
| `handlers/` | 单次请求的逻辑：聊天流、工作流控制、错误漏斗 |
| `services/` | 业务逻辑和进程级单例（会话、工作区管理器，`persistence/` 数据库服务） |
| `database/` | 原始 SQL 和连接池 |
| `models/` | Pydantic 请求和响应 |
| `dependencies/` | FastAPI `Depends` 关口：认证、请求准入 |

运行机制在各层内按**领域命名空间**归组：`app/threads/`（线程路由）、`handlers/chat/`（运行生成器、请求准备、流读取）、`services/runs/`（生命周期：准入 → 协调 → 执行 → 收尾 → 恢复，以及 SSE 产生和传输）、`services/report_back/`（汇报回传：`handoff/` 是 Chief of Staff 交办给分析师，`subagent.py` 是子 Agent）、`database/runs/`（运行账本 SQL：生命周期、outbox、子 Agent 运行）。命名空间不能打破分层：`services/**` 不得导入 `handlers/**`，由 `tests/unit/server/test_import_layering.py` 检查。

## 容易踩的坑（Landmines）

### 运行、流和重放

- **有两个独立的异步 psycopg3 连接池**，在 `app/setup.py` 的 lifespan 里开关：LangGraph checkpointer（工作流状态，LangGraph Store 共用）和对话历史（应用数据）。不要混用。
- **运行中的断线重连只靠 Redis，不靠 checkpoint。** 实时事件写入每次运行的 Redis **Stream** `workflow:stream:{thread_id}:{run_id}`（XADD + `MAXLEN` 裁剪，24 小时 TTL，上限 15 万条）。`GET /api/v1/threads/{id}/messages/stream` 先重放缓冲再跟随；`last_event_id` 是续传游标（从 N+1 开始），不是事后去重。被遗弃的运行约 6 小时后回收；已完成运行的任务信息键过期后，重连返回 `410`。
- **历史重放由 LangGraph checkpoint 投影而来。** `GET /api/v1/threads/{id}/messages/replay`（`source=auto`）用 `CheckpointHistoryReader` 加纯函数投影器（`services/history/`）重建对话。checkpoint 覆盖不到的轮次，重放为用户消息、该行存档的流（`replay_facts.archive`，如有）和收尾行（`replay/stubs.py`）；有回答却没有存档的，以 `replay_unavailable` 错误帧收尾并记为错误日志。归档过实时流的轮次，还会从 `replay_facts.legacy` 补回只有归档才有的内容（组件数据、被移出的结果、推理时长、信号行位置，见 `services/history/replay/legacy.py`）。**所以持久的重放契约就是 checkpoint 状态结构：`messages`（`DeltaChannel`）加 `ui` 通道**（`langgraph.graph.ui`，按 id 覆盖写入的累积器，只放小而无法重新推导的记录：图片 URL 映射、`model_fallback` 通知）。
- **以下做法会悄悄破坏已存 checkpoint 的重放：**
  - 改 `ui` 记录的 `name`/`props`，或写入没有预先固定 `id` 的记录（reducer 按 id 覆盖；投影器的字段白名单要同步）。
  - 把可推导或大块的数据放进图状态。投影器从工具调用的*参数*和消息的 `additional_kwargs` 重建产物；超过 32KB 的组件数据必须用内容寻址的 `data_ref`，不能内联。唯一例外是上传失败时，500 KB 以内保持内联，以便组件还能加载。
  - 新增一种聊天 SSE 类型却没有来自 checkpoint 或表的归宿。`tests/unit/server/services/history/test_event_ledger.py` 会一直失败，直到每种类型都有分类：先建好重放来源，再发事件。
- **错误漏斗（`handlers/chat/error_handling.py` 的 `classify_error()`）**：可恢复错误（数据库断连、超时、网络、API 5xx/429）发 `retry` 事件（`auto_retry`，线程变为 `interrupted`，由客户端或网关重新提交），最多 3 次（`get_max_workflow_retries`），之后转为终态 `error`。代码错误（`AttributeError`、`NameError`、`TypeError`、`ImportError`、`SyntaxError`、`KeyError`）立即以固定的 `error` 失败。每一帧都写明 `recovery`：账本上有失败运行时是 `retry`（带 `run_id` 请求 `POST .../retry`；从未进入图的消息按查询行重跑，否则重放 checkpoint），没有启动运行时是 `resend`（客户端原样再发）。执行器接管运行之后的读取错误两者都不发：流结束，客户端重连。不要另加会吞掉这条路径的 try/except。
- **取消不等于断开。** 明确取消会停止运行；客户端断开后运行继续（`LocalRunExecutor` 仍在执行，账本里的 `in_progress` 行是持久记录），重连后接着看。执行器接管之前没有东西可以继续：准备阶段断开就地取消；从未进入图的运行可以经 `/retry` 再跑（`can_retry`，409 `duplicate_request` 以 `retryable` 带回）。
- **发送请求从第一刻起就要有响应。** 准备阶段（准入等待、计算机启动）可能长达几分钟且没有输出，所以 `SetupKeepaliveResponse`（`handlers/chat/setup_keepalive.py`）每隔 `sse_keepalive_interval` 发一次心跳，直到运行的流接手；客户端从响应头开始连续错过三次就视为连接已死。心跳在生成器旁边运行，不穿过它，所以断开仍能落在生成器的 await 上。第一次心跳立即发出，因为 `GZipMiddleware` 会扣住响应头直到有正文；因此收到响应头不再代表已被准入。
- **`steer_only: true`**（`POST .../messages`）只引导正在运行的工作流；没有运行时以准入冲突 `error` 拒绝（`error_type="admission_conflict"`、`code="not_running"`），绝不开始新一轮。

### 文件、预览和评论

- **文件挂载端点（`app/livefs.py`）用计算机的挂载令牌认证，从不用用户认证。** 令牌指明用户和计算机；端点复用文件工具的 store 路由，写入规则只在路由里写一次。
  - 每次写入都带 `If-Match`（读到的版本）或 `If-None-Match: *`，否则返回 428，因为盲写档案文件会把差异应用到写入者没见过的行上。自带版本的路由（`DbJsonRoute`：档案、自动化）用自己的版本而不是内容哈希，这样运行推进自动化的 `state` 不会与保存冲突。
  - 挂载是否在服务、链接到哪些文件夹，记在 Postgres（令牌行的 `served_*` 列、`livefs_links`），每轮开始读一次；`MachineState.livefs`（`MountTracker`）保存这次读取和本进程的退避与在途任务，命令从不读这些行。
  - `services/livefs/mount.py` 的 `serve` 和 `link` 是幂等的，守护进程才是事实：命令遇到它已死就重启，不管行里怎么写。重启后留下的链接返回 ENOENT，命令无法与文件不存在区分，所以服务端得知的重启（重连时启动了沙箱或发现没有挂载、平台密钥清理）要先写进行里，再让别人读；命令在挂载下遇到文件不存在时，会向沙箱询问挂载本身是否还在，每个进程每分钟最多一次。
- **`PREVIEW_PROXY_BASE_URL` 下的 Host 永远到不了应用路由。** `preview_proxy/` 在所有中间件（包括追踪）之前接管：`install_preview_proxy` 包住*构建完成*的栈，所以必须是 `setup.py` 对中间件做的最后一件事；为预览新增的路由或中间件要放在代理内部。
  - 预览 URL 只经 `preview_capabilities.publish` 到达浏览器：供浏览器使用的提供方 URL 直接通过，其他的（如需要请求头的 E2B 私有端口）换成主机名里的 capability。capability、沙箱流量头和撤销计数都在 Redis，任何进程都能服务。
  - Cookie 原样穿过代理，因为 `check_preview_proxy_config` 拒绝与应用同一可注册域的 base；能防止应用 cookie 泄给预览代码的只有这个检查，代理做不到。
  - 同一 base 也提供已发布的产物版本，每个产物在 `artifact-<artifact id>.<base>`，来自 Postgres 和对象存储，不经沙箱（`preview_proxy/artifacts.py`，在解析 capability 之前分流）。产物 id 决定源，所以它的存储比授权活得久；凭证是路径里的授权，不是 cookie，因为框架与应用跨站。所有者的授权可打开任意版本；访客的授权指定某个分享链接的一个版本，每次读取都与链接行核对，所以更新或取消分享在所有进程上立即生效。
  - 没有 base，或应用在真实主机上而 base 是本地的（`*.localhost`，访客打不开）时，同样的文件在 API 源上以沙箱方式提供（`/api/v1/artifacts/g/...`、`app/artifact_frames.py`，由 `artifact_base` 选择）；版本有自己的主机时，这里返回 404。
- **文件评论只能随一次聊天发送到达 Agent，被服务端拒绝的发送要把评论还回去。** `ChatRequest.artifact_comment_ids`（配合 `request_key` 和 `reading`）指名文件评论；生成器在去重探测之后、准入锁之内，用该键认领其中未发送的所有者消息，因为准入需要渲染后的消息（`services/artifacts/comments.py` 的 `CommentSendScope`、`database/artifacts.claim_comments`）。
  - 只认领线程规则允许的评论（所有者自己的、未归档的、在文件所在工作区或所有者 Home 里的），所以会新建线程的发送先建无标题线程，准入后再命名。
  - 消息是手写内容加一个 `<file-comments>` 块，查询行、steer 和 `/retry` 都带着它；读者看到的是旁边的 `artifact_comments`（查询元数据、steer 载荷、`steering_accepted`、`steering_delivered`）。
  - 在运行或 steer 接手之前被拒绝（409、错误、断开），会释放该键标记的内容，并删除这次发送新建且从未运行过的线程（`delete_unused_thread`）。但如果 `request_key_has_run` 或 `steer_key_taken`（在评论或线程的行锁下读取）发现键已被使用，两者都保留，这样另一进程准入的同一发送不受影响。准入成功的发送会再标记一次，以防上述释放发生在认领之后。
  - 没有任何所有者消息处于未发送时，评论的 `delivery` 才是 `sent`；`sent_from` 记住它原来是备注还是排队，释放时恢复（排队的恢复到刚才发送的线程）。`reply_to_comment` 只能回复最后一条已发送所有者消息去往本线程的评论。

### 通知、唤醒和后台命令

- **唤醒通知经 outbox 提醒集投递，至少一次。** 触发和它的 `hook_outbox` 行一起提交；同一系列最多保留一条未读触发，之后的时间点计为跳过，记在会到达的那条上，最后一条一定到达。正在运行且能被引导的轮次从汇报收件箱接收，否则开始一个 `query_type="wakeup"` 轮次；重试发现请求键已被准入时，把通知记到那次运行上，不再另开（`services/wakeups/delivery.py`）。SQL 规则由 `tests/integration/test_wakeups_db.py` 锁定。
- **轮次所在的计算机连不上时，通知会停放等待。** 唤醒、目标价通知、各种汇报回传（子 Agent、命令、交办、重启续跑）、任务 steer 的续跑、其他 Agent 的 steer，在自己发起一轮之前都经过同一道关口 `notify_turn.park_unless_ready`（用户自己的 steer 由用户自己看着，不在此列）：线程忙时停放，然后 `park_while_computer_away` 向 `ssh_computers.computer_away` 查询该轮所在的工作区（Chief of Staff 线程查 Home）。
  - 隧道断开的机器，任务被停放（`outbox.park_for_computer`）：以 `next_retry_at='infinity'` 待处理，排在链首，在 `awaits_computer` 记下计算机，不计入认领次数（`waited`）。
  - 隧道恢复，或工作区换到别的计算机后，任一进程的 drainer 让它到期（`release_for_reachable_computers`，读取网关写的存活状态）；轮次结束也会像其他停放通知一样释放它；steer 安全网从不接手。认领会清掉 `awaits_computer`，所以之后因其他原因的停放不会被计算机恢复误释放。
  - 隧道一周不见的计算机（`close_for_lost_computers`）：停放的汇报回传被关闭（分析师的以错误 `watch_clear` 关闭），steer 按用尽次数结算，提醒留到线程下一轮。期间唤醒通知保持未读，同系列跳过到点的时间，机器回来只唤醒一次。
- **后台命令的通知与 `command_runs` 的收尾一起提交；留给下一轮的通知永远不会自己到期。** Bash 或 ExecuteCode 超过工具等待时间后转为一行 `command_runs`；唯一一次带保护的收尾在同一事务里入队通知，何时汇报由结束方式决定（`command_runs.Outcome.report`）。
  - 现在该报的是线程自己链上的 `command_report_back`，和子 Agent 汇报一样：正在运行的轮次接收，否则 `report_back/command.py` 发起 `system` 轮次。
  - 留给下一轮的（用户停止的、轮后一小时上限停止的、计算机离开的）是 `command_notice`，在 `outbox._ALERTS` 里登记为 `wakes=False`：在 `command_notice:<thread>` 上以 `next_retry_at='infinity'` 等待，任何认领都不会使它到期，轮次结束只解除对它的占用，只有下一个正在运行的轮次的 steer 收件箱会接收，因为单独开一轮会重新启动计算机。
  - 是否欠着通知由 `command_runs.COMMAND_OWED_SQL` 判断；不会再有轮次接收的（线程归档或删除、工作区删除）由 `close_unowed_waiting_alerts` 关闭，等待超过一周的 `command_notice` 也关闭（`COMMAND_NOTICE_TTL_DAYS`），因为每个等待行都增加每次认领的扫描成本；`command_runs` 行仍记录结局。
  - 命令的结束只投递一次：通知到达某轮，或 `ThreadStatus` 先显示了结束时，写入 `result_delivered_at`；执行器发起前再查一次，已显示过的不再开新轮。
  - 监视器（`services/commands/watcher.py`，每个进程都有）按 `next_check_at` 认领，租约长于每台计算机的预算；一次 exec 读完一台计算机的任务，由 `services/commands/settle.py` 结算；计算机正在启动或停止时等待，不判丢失。
  - 用户自己的机器停止时要从机器上读取，因为它没应答的停止并没有结束任何东西。隧道断开的不拨号，每分钟再看（`AWAY_RECHECK_S`）；直接拨号而无应答的每五分钟（`DIAL_RECHECK_S`）。行里记录离开起点（`away_since`，任何一次成功读取都会清除）；离开一周（`AWAY_LIMIT`），或已停止计算机的直拨机器沉默一天，命令按丢失结算。

### 公开数据、模拟账户和费用

- **沙箱里没有任何数据源的 key。** MCP 工具经 `POST /api/v1/open-data/{call}` 向服务端取数（`services/open_data/`，登记在 `CALLS`）；key、SEC 身份、限速、缓存和熔断都在这一处。新数据源写成一个 `Source`，失败返回带代码的 `SourceError`，不返回空表。
- **模拟账户沿用券商订单的账本**（`order_attempts`，vendor 为 `simulated`）：审批、一次性授权和回执都一样，不另写一套。账户本身是只追加的 `sim_ledger`，余额和持仓每次由流水重算，不存第二份。限额在 `db.locked(account_id)` 之内检查；只有账户页的接口能改限额，工具不能。
- **每天的费用上限只管带 `sim_account` 标记的运行**（`services/sim_account/spend.py`），即账户自己定时启动的运行和它们派出的子任务。用户发的消息，即使在同一线程，也不计入、不受限。不要把这个闸门接到别的运行上。
- **模型断供时任务等待，不失败**：等待期间写 `waiting_since`，界面显示已等多久，恢复后从断点继续。等待不计入任务自己的时限。

## 配置

`.env` 放凭证（数据库、API key）和 `HOST_MODE=oss|platform`（`platform` 模式下每轮向平台请求准入，`oss` 独立运行）。`config.yaml` 放行为设置（`workflow_timeout` 21600 秒、`sse_keepalive_interval` 15 秒、CORS `allowed_origins`），通过 `src/config/settings.py` 的类型化访问函数读取（如 `get_workflow_timeout`），不要用 `os.getenv`。

## SSE 事件

聊天事件由**多层**发出：主轮次在 `services/runs/sse_producer.py`（`message_chunk`、`tool_call_chunks`、`tool_calls`、`tool_call_result`、`artifact`、`interrupt`、`error`/`warning`、`metadata` 等），子 Agent 和重连的标记来自 `services/runs/executor.py` 与 `handlers/chat/run_stream_reader.py`。**权威清单**是 `tests/unit/server/services/history/test_event_ledger.py`，写明每种类型的重放归宿（checkpoint 投影、来自表、仅实时）；新类型先加到那里再发。`:keepalive` 是 SSE 注释，不是事件。

**通道归属**：后台任务的帧绝不走主流，由各任务自己的通道承载；主流只有主内容和父级拥有的任务产物。这在源头保证（`arun_subagent_streaming` 让每个子 Agent 运行脱离启动者），由 `tests/unit/middleware/test_subagent_run_isolation.py` 锁定。运行级身份、游标、因果锚点和保留期的目标契约见 `src/server/STREAM_CONTRACT_V2.md`。

## 多进程检查清单（Multi-worker review checklist）

服务以 `--workers N` 运行：一个请求、它的 SSE 消费者、outbox drainer 和恢复扫描器可能落在**不同进程**。事实在 Postgres（运行账本加咨询锁）；Redis 负责协调和传输；**进程内存只是执行上下文**，任何读取方都不能把它当事实。出错的特征总是一样：*生产者和消费者在同一进程时正常，`--workers 2` 时约一半概率出错*，所以跑绿一次不能证明什么。

出现以下任何一条，都必须说清跨进程怎么成立：

- **请求路径查询模块级的 dict/set/注册表。** 别的进程看不到。改为从账本或 Redis 推导，或限定为只有拥有它的进程使用的执行上下文。
- **把本地执行器状态当事实**，如 `LocalRunExecutor` 句柄、“任务在不在我的注册表里”。存活看咨询锁，状态看账本行。
- **只有 pub/sub 或 Redis 信号，没有持久兜底。** 错过唤醒必须退化为重新读取（快照、重扫、对账），不能卡住。
- **对共享行读-改-写，却没有 CAS、带条件的 UPDATE 或正确的咨询锁。** 终态转换只经 `RunCoordinator` 的唯一收尾，绝不出现第二个写入者。
- **在 `WriterGuard` 会话之外写 checkpoint。** saver 必须共用守卫的物理连接，失去锁时写入才会从结构上失败。

验证：运行 `scripts/multiworker_gate/`（故障注入矩阵的自动部分），并在 2 个进程的环境里实际检查发送/流式、重连、取消、子 Agent 汇报。进程分配是随机的，断言要重复几次。

## 工作原则

- **守住分层。** 路由只编排；业务逻辑在 `handlers/`/`services/`，数据库访问在 `database/`，横切关口用 `Depends`。不要因为更短就把逻辑或 SQL 写进路由。
- **每件事只有一条正路，绕过它就是 bug。** 服务端调用模型用 `LLMService.complete`（不用 `create_llm()`，它会跳过 BYOK、OAuth 和偏好）；可调参数用 `config/settings.py`；持久化用 `services/persistence/`；Redis 键用 `*_key()` 构造函数。
- **异步优先，不阻塞。** 请求和 SSE 路径上不用同步驱动或阻塞 IO；长操作用 `asyncio.wait_for` 限时；连接池在 lifespan 里开关。
- **错误走漏斗，不绕开。** 由 `classify_error` 判断可否恢复；每个聊天事件都要有登记过的重放归宿；错误文本发出前先脱敏。
