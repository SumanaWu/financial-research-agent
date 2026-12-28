# 事件流约定 v2

线程事件流的约定：以**一次运行**为单位，正在线上使用。还没拆掉的旧部分只有两处：按任务编号的 v1 流仍然双写，给旧的读取方；前台 POST 流和 v2 之前的流仍用哨兵收尾。

## 身份

- 生命周期、流、游标和回放都以**运行**为单位。主线一轮是 `conversation_response_id`；后台任务每次开始、续跑、继续都有一个不变的 `task_run_id`。
- `lane`（`main` 或 `task:{task_id}`）只用来分组显示，不是身份。一个任务是一串运行。
- 每次运行一条流：`subagent:stream:{thread}:{task_run_id}`。续跑新建运行和流；有人可能拿着游标时，绝不重置、删除或复用同名的流。

## 帧

```
{run_id, seq, lane, type, payload}
```

- `seq` 是 Redis 写入时给的编号，天然递增，任何进程都能追加，不用协调。
- 游标是 `run:<run_id>#<entry_id>`，从它之后开始读。
- **凡是影响显示的帧都带游标**，包括 `lane_open`、中断和 `run_end`；只有心跳不带。

## 每个事件只属于一次运行

主流只有主线事件，以及父级负责的任务帧：派活的调用和结果、任务状态（`artifact_type: task`）。任务内部的内容只走它自己的通道。

子 Agent 脱离父级运行，它的事件到不了主流。除内容和工具帧外，只转发 `context_window`、`provenance` 和只含路径的 `file_operation`；`model_retry` / `model_fallback` 等不转发。

## 顺序

通道之间不保证先后。一次任务运行内保证：

1. 父级的派活调用已存在。
2. `lane_open{task_run_id, task_id, cause, launch_tool_call_id?, description, subagent_type, model?}` 可见。它足够建出卡片，因为派活结果可能晚于任务的早期输出。`launch_tool_call_id` 可以为空；`model` 只在和派活方不同时出现，与账本的 `replay_facts.model` 是同一个值。
3. 任务内容开始。
4. 终态写进账本。
5. 追加带游标的 `run_end{outcome, finished?}`。任务运行带 `finished`（毫秒），主线不带。

第 2 步没送达之前，不能显示任务内容。

## 怎么发现新运行

每个线程有一条**控制通道** `subagent:control:{thread_id}`（有长度上限的流），推送 `run_started{run_id}` 和 `task_run_started{run_id, task_id, cause, parent_run_id}`。它是流，后来的读者能读到积压，不会漏在快照和订阅之间。它尽力而为，由定期核对账本兜底。

## 结束

- **先提交终态，再写 `run_end`**，之后这条流不再有内容。`steering_returned` 在它之前。
- 写入前看最后一帧，所以可以重复执行。进程死在两步之间时，由核对账本补上：账本已是终态而流里没有 `run_end`，就按账本关闭通道，不靠超时猜。
- 因传输丢失而断的运行**没有** `run_end`，必须走重新同步，不能当成完成。

## 保留（这是正确性，不是调优）

- **运行中**的流不能过期或被裁剪，由字节和事件数配额限制。超过配额或写 Redis 失败，运行以 `error(transport_lost)` 结束，读者重新同步，绝不悄悄缺一段。
- **已结束**的流过了最短保留期可以过期，之后以快照为准。
- 游标对不上时返回 `resync_required`，不跳过缺口。正在运行时，先以 `error(transport_lost)` 结束，再发它。
- 现状：任务内容的配额仍由 v1 的计数器触发，拆 v1 时要把计数器移到 v2。

## 快照

历史 = 检查点 + 账本。**任务运行只有在账本里已结束时才由回放显示**；还在跑的属于它的流，快照只给续读的游标。三处存储无法同时取样，所以循环核对：

1. 从账本分出已结束和运行中。
2. 为已结束的建立显示内容。
3. 记下运行中各条流的最新位置，以及 `lane_open` 是否已有。
4. 重读账本，分类变了就重来。
5. 返回显示内容、每次运行的游标、已满足的开场编号。

## 谁在读

- **前台 POST 流**：只含主线，兼容网关和 curl。带 `X-Dispatch: background` 的请求在运行登记后立即得到 200 `{status: "dispatched", run_id, …}`，不用读完正文。
- **合并流 v2**：所有通道的 v2 帧走一个连接，由服务端保证上面的顺序。
- **连接控制帧**（不带游标）：
  - `chan_open{chan, lane, mode, started}`：`replay` 是运行中，`drain` 是已结束的积压。
  - `chan_caught_up{chan}`：积压已读完，之后是实时的。
  - `chan_close{chan, reason}`：`terminal` 带账本里的 `outcome`，任务通道还带 `finished`；其他原因是 `resync_required` 和 `transport_error`。
- 客户端用 `(lane, run_id, item_id)` 认一条内容，不用位置。至少送达一次：每次运行记住已处理到的 `seq` 即可去重。
