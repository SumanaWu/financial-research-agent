# finworkbench 命令行

在终端、脚本或沙箱里操作线程、工作区、计算机和自动化。`finworkbench` 和 `la` 是同一个程序；很多 shell 已把 `la` 设成 `ls` 的别名，这时请输入 `finworkbench`。

```bash
cd cli && pnpm install && pnpm build   # 生成 dist/la.mjs，单文件，无依赖
node dist/la.mjs --help                # 全部命令；每个命令也有 --help
```

## 连接哪个服务器

按顺序取第一个：`--server URL` → `FINWORKBENCH_URL` → 上次 `login` 的服务器 → 构建时的默认值（从源码构建是 `http://localhost:8000`）。

设了 `FINWORKBENCH_TOKEN_FILE` 时，以文件里的 `base_url` 为准，`--server` 或 `FINWORKBENCH_URL` 必须同源，否则拒绝。

## 用什么身份

按顺序取第一个：

1. `--token T`
2. `FINWORKBENCH_TOKEN`
3. `FINWORKBENCH_TOKEN_FILE`：服务端在沙箱里持续更新的文件，每次请求都重新读。设了它，后面的都不再尝试
4. `finworkbench login` 的登录，存在 `~/.config/finworkbench/credentials.json`（只有本人可读，刷新时加锁）
5. 不带身份：本机 `oss` 模式的服务器接受

`login` 会问服务器怎么登录：有登录服务就打开浏览器（PKCE），否则从标准输入读个人令牌；`--with-token` 强制用后者。

## 命令

| 对象 | 子命令 |
| --- | --- |
| 登录 | `login`、`logout`、`whoami` |
| `computers` | `list`、`add`、`start`、`stop`、`remove` |
| `workspaces` | `list`、`create`、`archive`、`delete` |
| `threads` | `list`、`show`、`output`、`new`、`send`、`follow`、`retry`、`approve`、`reject`、`cancel`、`archive`、`delete` |
| `automations` | `list`、`create`、`edit`、`trigger`、`pause`、`resume`、`delete` |
| `models` | `list` |

- 工作区可以写 id、完整名字或 `home`。
- 默认边生成边输出；`--wait` 只打印最终回答，`--detach` 拿到线程和运行编号就返回，`--json` 每行一个事件。
- `approve` / `reject` 回答线程正在等的事项，有多个时用 `--interrupt` 指定。**订单只能在应用里确认。**
- 删除会先询问；没有终端时必须加 `--yes`。

| 退出码 | 含义 |
| ---: | --- |
| 0 / 1 / 2 | 成功 / 出错 / 用法不对 |
| 3 / 4 / 5 | 未登录或无权限（含你拒绝了请求）/ 找不到 / 冲突 |
| 6 / 7 | 正在等你批准 / 这一轮失败或已取消 |

## 在沙箱里使用

每台计算机自带这个程序和自己的令牌（`lac1.`），需要 Node 20 以上。

- **能做**：读写同一用户的所有计算机、工作区和线程。
- **做不到**：添加计算机，批准请求或订单，停掉或删除自己所在的计算机，改写一轮对话，给正在运行命令的那段对话发消息（`src/server/dependencies/principal.py`）。
- **要你在应用里点头**（`src/server/dependencies/cli_approval.py`）：删除线程、工作区或自动化，新建工作区，移除别的计算机，在别的计算机上开始工作。命令会等你回答，30 分钟没回答就退出且什么都不做；最多同时等 5 个。

这些限制只在开启登录时生效；`oss` 模式没有登录，沙箱里的代码能做你能做的一切。每次请求都记录来自哪个线程，保留 90 天。
