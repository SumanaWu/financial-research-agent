# 给 Agent 看的工具说明（docstring）

工具的 docstring 不是文档，而是它的**提示词**：模型在调用前读它，那时还没有任何结果，它是模型对这个工具的全部了解。本文件是全仓库所有面向 Agent 的工具的契约。

| 工具面 | 位置 | 谁来读 |
|---|---|---|
| **直连工具** | `src/tools/`、`src/ptc_agent/agent/tools/` | 模型，作为 LangChain 工具描述 |
| **MCP 工具** | `plugins/*/` | 模型（经 `tool_summary` 和生成的沙箱封装），**以及** Agent 写的、按键取结果的 Python 代码 |

MCP 一侧的返回结构、公开 Schema、错误形式和锁文件机制见 `mcp_servers/AGENT_CONTRACT.md`。本文件只管 docstring 本身，两个工具面都适用。

## 总规则

**每句话都必须改变模型在调用时的一个决定**：用不用这个工具、传什么、拿结果做什么。三者都不影响的句子，是每轮对话都要付的无效成本。

## 三段，各管一件事

```
<工具是什么、什么时候用。1–2 行。>
<可选：覆盖范围到哪里为止、不接受什么。>

Args:
    <param>: 传什么，接受哪些值。

Returns:
    <会得到什么。>

<可选，只在工具本身需要时：拿到结果后怎么处理。>
```

两段可选。覆盖没有边界、结果不需要特别处理的工具，写完 `Args:` 和一行 `Returns:` 就够了，`get_quote` 就是这样。

| 段 | 该写 | 不该写 |
|---|---|---|
| **概述** | 是什么、何时用；有真实约束时写何时*不*用 | 返回什么 |
| **限制**（可选） | 覆盖边界，以及会导致调用被拒绝的硬上限 | 软提醒、重复默认值、“可能较慢” |
| **`Args:`** | 每个参数传什么、接受的取值 | 与参数无关的行为 |
| **`Returns:`** | 会得到什么 | 章节清单、排版细节、模型永远看不到的东西 |
| **处理**（可选） | 由工具自身性质决定的结果用法 | 换十个工具读起来都一样的流程建议 |

一个参数的说明**要么**写在 `Args:`，**要么**写在 `Annotated[...]` / pydantic 字段描述里，不能两处都写。

**删哪一份取决于装饰器，先确认再删。** 多数工具没有设 `parse_docstring=True`，`Args:` 不会进 JSON Schema，真正发布的是 `Annotated`/`Field` 文本。`TodoWrite`（`ptc_agent/agent/tools/todo/tool.py`）和 `think_tool`（`ptc_agent/agent/tools/think.py`）**设了**，它们发布的是 `Args:`，该删的是 `Field`/`Annotated`。删错一边，会悄悄改变模型对参数的理解。

**返回信息要挪位置，不要删。** 写在概述里的结果信息会被当成工具描述略过；写在 `Returns:` 下面，正是模型考虑下一步时会看的地方。例如 `Read` 的“带行号（cat -n 格式）”属于返回信息，应放到 `Returns:`。

## 限制（可选）

这是唯一能**省掉**一次调用的内容。模型读到“仅限向美国 SEC 申报的公司”就会直接换工具。两个工具面都把它放在概述正下方。三类内容够格：

- **覆盖**：数据到哪里为止。`get_sec_filing` 只有 SEC 申报公司，港股、A 股没有 10-K、10-Q、8-K 可取。
- **容量**：超过就会被拒绝的上限。`get_quote` 最多 20 个代码；`scrape_pages` 最多 10 个 URL，浏览器模式 4 个。
- **词表**：必须从中选择的封闭集合，且长到放不进 `Args:`（周期名、各市场代码写法）。

**只在真有边界时才写。** 用软提醒凑数比不写更糟：它会让模型习惯性略过硬限制所在的位置。

## `Returns:` 在两个工具面上故意不同

**直连工具：一行，作用是帮助选择。** 结果是模型马上会读到的 markdown，描述结构没有意义；有意义的是它和其他工具的区别：

- 返回**多少**（一个数、一张表、一份很占上下文的长报告）
- **什么形式**（路径而不是内容、文本而不是看不见的产物）
- **故意不包含什么**

写不出这样一行，就不写 `Returns:`。两个合格的例子：

```
Returns:
    File paths only, not contents; newest first.        # Glob：告诉你接下来要 Read

Returns:
    A long markdown report with the filing's official   # get_sec_filing：成本提示
    source URLs. Expect it to consume real context.     # 正是选更便宜工具的理由
```

**MCP 工具：写完整的机器结构。** Agent 写的 Python 在运行时按 `resp["data"]` 取值，所以键、顺序、单位、时间格式和错误形式都是编程契约。代码生成也依赖字面的 `Returns:` 标签（`_extract_return_info`）。必须写全，准确格式见 `AGENT_CONTRACT.md` 的 Docstring standard 一节。

不要把两者统一：直连工具按 MCP 写没有收益，MCP 工具按直连写会弄坏沙箱里的代码。

## 怎么处理结果（可选）

有些工具给的并不是被要求的东西本身：`Task` 返回的是 ID，不是成果；抓取返回的是磁盘上的文件，不是网页；`get_sec_filing` 返回的文本带官方来源 URL。这时“拿结果做什么”是工具性质的一部分，不写模型就会做错。

判断标准：**这句话放到另外十个工具上读起来一样吗？** 一样，就是流程惯例，应放进提示词模板，只写一次；只由*这个*工具的返回决定，才写在这里。

```
Returns:
    A task ID immediately, not the subagent's work.

You are notified when the task finishes. TaskOutput then returns its
result.
```

**放在哪里因工具面而异，MCP 一侧不只是美观问题。** `_extract_return_info` 从 `Returns:` 一直截取到 `Args:`、`Example`、`Note`、`Raises:` 或 docstring 结尾。放在其他标签下（`Handling:`、`Usage:` 或无标签段落）的内容会**混进结构化返回说明**，弄坏生成的封装。

- **直连工具**：`Returns:` 之后一小段，没有程序解析它。
- **MCP 工具**：放在概述下的限制行里，`Args:` *之前*。绝不放在 `Returns:` 之后。

## 互相引用

不要写“X 请用 `tool_Y`”的网状引用：N 个工具互相点名，同一句路由要付 N 次钱。唯一例外是**只能从贵指向便宜**：昂贵的工具可以点名一个便宜的替代，反过来不行，也不能列清单。

## 反例

| 反例 | 为什么不合规则 |
|---|---|
| `Returns: Search results or ERROR` | 复述工具名，没有帮助任何决定 |
| 描述“不会进入 LLM 上下文”的产物 | 告诉模型一个它注定看不到的东西 |
| 在 `Returns:` 里列报告会包含哪些章节 | 全文马上就到，不需要目录 |
| MCP 工具里写 `Example:` / `Note:` | 会截断代码生成对 `Returns:` 的提取，而且容易过时 |
| 把工具的参数表抄进提示词模板 | 单个工具的事实应跟着工具走，没绑定它的 Agent 就不用付费。见 `src/ptc_agent/agent/prompts/templates/AGENTS.md` |
| 工具接受但没写出来的参数 | 模型不会用没被告知的东西，会造成本可避免的失败 |
| 其实是流程惯例的处理建议（“先把结果写到磁盘”“回答前先综合”） | 对很多工具都成立，结果每个工具各付一次 |
| 不是限制的限制（“可能较慢”“大请求可能超时”） | 不影响决定，还冲淡了硬限制 |

## 长度

MCP 工具目标 **≤800 字符**（`AGENT_CONTRACT.md` 定的数字），因为它们会成为沙箱里的封装说明和逐工具文档。直连工具没有固定上限，因为只为绑定了的付费；目前中位数约 560 字符，超过两倍就应该有理由。

## 改动被锁定的说明之前

`src/tools/market_data/tool.py` 里的七个直连行情工具，以及所有 `plugins/*/*_mcp_server.py` 的 docstring 都有快照锁（`tests/unit/mcp_servers/agent_docstring_lock.json`）。改了就要在同一个提交里重新生成锁文件，否则默认单测失败。返回**类型注解**不受锁定。正在运行的沙箱不需要升版本号：`MCP_CLIENT_CODEGEN_VERSION` 是推导出来的，服务器文件按内容哈希重新同步。
