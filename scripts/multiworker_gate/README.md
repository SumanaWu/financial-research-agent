# 多进程故障演练

检查“产生的一方和使用的一方不在同一个进程”时会不会坏。**改了一轮对话的生命周期、流式输出、outbox、子 Agent 归属，或工作区与沙箱的绑定，都要跑一遍。**

`gate.py` 在运行中的后端容器里再启动两个单进程服务（A 在 `:8001`，B 在 `:8002`，每 5 秒扫描一次恢复），共用同一个 Postgres 和 Redis。请求从 A 发起、从 B 操作，结论只看运行账本（`conversation_responses`），不看进程内存。归属由脚本固定，所以通过一次就是确定通过。

```bash
uv run python scripts/multiworker_gate/gate.py --user <用户 id>
uv run python scripts/multiworker_gate/gate.py --cells 1,7,13        # 只跑几项
uv run python scripts/multiworker_gate/gate.py --user … --clean      # 删除演练线程
```

需要：能访问本机 Docker；后端容器里有 `INTERNAL_SERVICE_TOKEN`；用户的默认模型有可用的 key。**会产生真实模型费用。** 第 14 项还需要一个没有配 key 的模型来稳定地制造失败（默认 `claude-sonnet-5-5`，可用 `GATE_FAIL_MODEL` 换）。

## 演练项

| # | 场景 | 自动 | 通过标准 |
| ---: | --- | --- | --- |
| 1 | 两个进程同时开始 | ✅ | 一个成功、一个 409，最多一行 `in_progress` |
| 2 | 运行中强杀进程 | ✅ | 扫描器收尾为 `error`，`metadata.recovery=scanner` |
| 3 | 锁连接断开、进程还活着 | 手动 | 对持锁连接执行 `pg_terminate_backend`；不能出现两个写入者 |
| 4 | Redis 停掉 | 手动 | 运行中：收尾为 `error`；开始前：立即 503、不留行 |
| 5 | 进程被挂起（SIGSTOP） | 手动 | 锁还在就不能被收走；恢复后自己收尾 |
| 6 | 两个扫描器抢同一个孤儿 | 隐含在 2 | 只有一次终态变化 |
| 7 | 取消竞争 | ✅ 部分 | 跨进程、可重复；“标记取消后进程被杀”仍需手动 |
| 8 | 等人批准时被强杀 | 手动 | 检查点已保存 → `interrupted` 且能从另一进程续；未保存 → `error` |
| 9 | 运行中压缩上下文 | ✅ | 409 |
| 10 | 删除正在用的线程 | ✅ 部分 | 拒绝 |
| 11 | outbox 交接时被杀 | 手动 | 只处理一次 |
| 12 | 重复释放 | 由 2、11 覆盖 | 结果不变 |
| 13 | 同一个请求键重发 | ✅ | 只有一次运行 |
| 14 | 两边同时重试 | ✅ | 只有一行第 2 次尝试；另一边 409 或有限的 503 |
| 15 | 插话遇上收尾 | 手动 | 记在回复的 `steering_inputs` |
| 16 | 双进程启动、分库、连接池耗尽 | 手动 | `POSTGRES_WRITER_POOL_MAX=1` 时给有限的 503 |
| 17 | 正常关闭时还有运行 | ✅ | 自己收尾为 `cancelled`，不带 `recovery` |
| 18 | 沙箱被换掉 | ✅ | B 最终读到新沙箱里的正确内容，全程没有 404；中途 503 可以，结束时不行 |
| 19 | 插话遇上结束 | ✅ | 收下的送达一次；拒绝的不留行 |
| 20 | 插话遇上取消 | ✅ | 要么退回且不进检查点，要么送达，不会两者都有 |
| 21 | Chief of Staff 的交接插进正在跑的一轮 | ✅ | 送达并记录来源 |
| 22 | 给子任务插话遇上它结束 | ✅ | 送达、续跑、退回，三者只有一个 |
| 23 | 没送到的插话遇上新消息 | ✅ | 各读一次，插话在前 |
| 24 | 用户在另一进程回答成员 | ✅ | 送达一次并用上；第二次回答是 `already` |
| 25 | 提问后进程被杀 | ✅ | 问题仍在，回答得到 `late`，不会多跑一次 |
| 26 | 从另一进程追问已完成的队友 | ✅ | 答得出只有它知道的内容，它自己的记录不变 |

19–23 里的每条插话是 `hook_outbox` 的一行，必须恰好完成一次，不能停在等待状态。

## 失败怎么查

每项都会打印线程 id。看账本，不看界面；进程日志在容器的 `/tmp/gate_A.log` 和 `/tmp/gate_B.log`。

```sql
SELECT conversation_response_id, turn_index, attempt_no, status,
       metadata->>'recovery' AS recovery, cancel_requested_at
FROM conversation_responses
WHERE conversation_thread_id = '<线程 id>' ORDER BY turn_index, attempt_no;
```
