<!-- Modified on 2026-11-17 for local study distribution; display names and nonessential project links adjusted. See MODIFICATIONS.md. -->
# 提示词模板

主 Agent 和子 Agent 系统提示的 Jinja2 源文件，由 `PromptLoader`（`../loader.py`）渲染，默认值在 `../config/prompts.yaml`。

主 Agent 的提示按角色渲染：分析师用基础提示；Chief of Staff 另加 `components/chief_of_staff.md.j2`，作为 `<role>` 一节，所以改它不会影响工作区的提示和缓存前缀。`workspace_context`、`workspace_paths`、`task_workflow`、`memory` 也读取 `role`：Home 的 `agent.md` 是 Chief of Staff 的笔记本，记录用户关注什么、相关工作在哪里（布局写在 `<role>` 里），不是某个工作区的索引；Home 的工作区记忆记录用户希望它怎样工作。共用段落如果描述了分析师的 `agent.md`，就会和 `<role>` 冲突，模型会把两种布局都留下。子 Agent 渲染这些段落时没有 `role`，读到的是分析师的措辞。

预览运行时实际渲染的样子：

```bash
uv run python scripts/utils/render_prompt.py --crawl --count-tokens
uv run python scripts/utils/render_prompt.py --subagent equity-analyst
uv run python scripts/utils/render_prompt.py --role chief_of_staff
```

## 两档指导：lean 和 detailed

同一份提示要同时服务前沿模型和小型自部署模型。前沿模型拿到它早已掌握的步骤说明反而变差，20b 的模型没有这些说明就会散架。所以每个模板按两档之一渲染，每次请求时确定（见 `../guidance.py`）：

```
用户 model_preference.prompt_guidance → config.yaml prompt.guidance → models.json prompt_guidance → detailed
```

`detailed` 是安全默认：没标注或不认识的模型只会得到更多指导，不会更少。

### 不要另写一份 lean

模板只有一份正文。**lean 就是去掉教学内容之后剩下的部分**，不是需要同步的第二份文本：

| | 放在哪里 | 例子 |
|---|---|---|
| 模型无法推断的**事实** | 无条件输出 | 工作区路径、`([domain](url))` 引用格式、MCP 工具只能以 `tools.<server_name>` 的 Python 导入形式使用、记忆层级和 200 行截断 |
| 模型可能已经会的**教学** | 放进指导围栏 | 完整示例、编号步骤、经验法则、只是复述上一条规则的反例 |

前沿模型和小模型同样需要事实，只有教学因档位而变。反例也按同一标准区分：`workspace_paths.md.j2` 里“NEVER use these path patterns”列的是这个沙箱里不存在的路径，属于事实，无条件输出；只是把上一条规则反着说一遍的“不要做 X”是教学。

在此之前还有一问：**只关于某一个工具的事实，应写在那个工具自己的说明里，不写在这里。** 工具说明跟着工具走，没绑定它的子 Agent 就不用付费。参数表、参数格式、单个工具的约束都归 docstring。模板里只留单个工具不可能知道的事：工具怎么组合、先后顺序、如何选择、拿到结果后做什么。

### 围栏规则

**围栏只包整块内容（一个 `##` 小节、一个示例、一组列表），绝不拆开一句话或一行。**

```jinja
# Data Processing

**Core principle**: Always dump data first, then process.

Write raw tool output to your task directory before working with it.
{% if guidance | default("detailed") == "detailed" %}

## Dump First, Then Process

1. **Dump raw result** → ...

## Storage and Summary Pattern

```python
result = some_mcp_tool(query="...")
```
{% endif %}
```

**必须原样这样写**，两个细节都有作用：

- *按名字比较档位，不用布尔值分支。* 同一个包里的 `formatter.py` 也把 MCP 工具的展示模式叫 `"detailed"`，只写 `{% if detailed %}` 看不出管的是哪一个。
- *保留 `| default("detailed")`。* 其他开关缺省为 false，因为缺失代表功能关闭；指导档位缺省为 **detailed**，因为漏传这个键时必须给更多指导。没有这个过滤器，缺键会让比较为假，悄悄变成 lean。

按名字比较的代价是：*值*拼错时整块从两档里都消失，而子集检查仍会通过。`test_prompt_guidance.py` 的 `TestFenceExpressions` 会扫描每个 `.j2` 检查这两点，因为没有别的东西能发现它。

一个文件可以有多个围栏，示例应留在它说明的规则旁边。不允许的是句子级别的开关：文件会没法读，输出也无法预料。某个组件从头到尾都是教学时，在 `system.md.j2` 的 include 处加围栏，不要包住整个正文。

### 指令需要相反时

少数情况下某一档需要的是*相反*的指令，例如委派：前沿模型要抑制，小模型要鼓励。只有这时才用 `{% else %}`。它会打破该块的子集保证，所以必须把 lean 独有的文本登记到 `tests/unit/ptc_agent/agent/prompts/test_lean_subset_invariant.py` 的 `EITHER_OR_ALLOWLIST`，并注明为什么相反。这道手续是故意设的。

### 检查

```bash
# lean 去掉了什么？
uv run python scripts/utils/render_prompt.py --diff

# 像运行时一样按真实模型确定档位
uv run python scripts/utils/render_prompt.py --model claude-opus-5-5
```

`test_lean_subset_invariant.py` 对主 Agent 和五个子 Agent 检查子集关系。失败说明 lean 输出了 detailed 里没有的文字：把它移到围栏外，或登记为二选一。

## 其他约定

- **`agent_preference` 会原样念给模型听，结构化键除外。** `components/user_profile.md.j2` 把它的键当作用户指令打印，所以由渲染器消费的开关不能存在那里，否则会变成描述自己的提示词。允许的例外是 `STRUCTURED_PREFERENCES["agent_preference"]`（`src/server/models/profile_vocabulary.py`）里的键：值在词表内时，`render_user_profile` 以 `agent_steering` 传给模板，选出主 Agent 的对应段落（`output_format` 排的是一份有序格式列表），其余照常打印。子 Agent 不会得到这些段落；`research_depth` 的措辞按角色区分，因为 Chief of Staff 的研究往往是交办，所以 `render_user_profile` 需要传 `role`。词表里新增一个值，模板里也要有对应段落，否则 `tests/unit/prompts/test_agent_preference_rendering.py` 失败。与模型相关的设置（包括指导档位）放在并列的 `model_preference` 里，模板从不遍历它。
- **`trading_permission` 不是偏好。** `agent_preference` 是 Agent 自己能写的（档案文件、偏好工具），所以能让下单跳过审批的级别不能放在那里。它有自己的表和接口；当工作区配置的某个服务器能以直连工具下真实订单或暂存指令时，由回合执行器把它加进档案（`src/server/services/trading_rule.py`）。
  - 这条规则跟随用户设置，不跟随本轮的绑定情况：授权过期、连接等待重新登录、订单工具因预算被去掉，都不改变它；否则模型会收到 `profile_changed`，以为用户改了规则。
  - 它和每个订单工具的审批标记读自同一份绑定计划，绝不另读一次，所以不会承诺一个本轮没有接上的审批步骤。
  - 子 Agent 没有订单工具，它们的档案里去掉这一项。
  - 旁边的 `trading_asks_on` 按服务器列出在免审批级别下仍会询问的券商，避免告诉模型这些订单会直接发出。
- **静态提示里不能有任何随请求变化的值。** 时钟、用户身份、本轮所在界面以及轮次间会变的内容，都从 `templates/envelope/` 渲染，追加在缓存断点之后。把其中任何一个放进系统模板，都会悄悄破坏提示缓存。静态部分只留每轮都成立的规则：`components/time_rules.md.j2` 说明运行时上下文是什么、来自谁、如何按时间戳理解时间范围。随本轮变化的规则跟着本轮走：`envelope/surface_rules.md.j2` 说明当前界面接受什么，放在回合行里，且只在模型还能看到的最后一份规则不是它时才输出。它只为 finworkbench 自己渲染的界面（`web`、`market_view`）写内置说明；其他界面在请求里自带文本（`ChatRequest.surface_rules`），模板原样输出。
- **改静态提示，正在进行的线程要到下次重建才生效，不是部署时。** Claude 线程会一直发送产生其思考内容时的那份静态提示，直到一次不保留任何轮次的摘要让它换成新的（`runtime_context/frozen_prompt.py`），所以多数修改在下次压缩时生效。如果旧文本不安全或与已部署的代码矛盾（安全或交易规则、已不存在的工具或路径），把 `../config/prompts.yaml` 的 `prompt_version` 加一，并把 `rebuild_before` 设为新值：低于它的线程会在下一轮开始时重建，每个线程花费一次摘要。其他改动不要动这两个值。回滚（构建的 `prompt_version` 低于线程记录的版本）不会触发强制重建。

## `templates/envelope/`

运行时上下文的片段，由 `middleware/runtime_context/` 渲染，不从系统模板引入。目录里有三种生命周期：

- **尾部片段**（`header`、`updates`）：每次模型调用重新渲染，放在最后一个断点之后，成本只有几百 token。输出裸 markdown 行；`<system-reminder>` 外壳由信封提供，片段自己再加就会嵌套。
- **基线片段**（`baseline_files`、`baseline_agentmd`、`baseline_memory`、`baseline_identity`，以及 `baseline_mcp_servers`、`baseline_skills` 和 Chief of Staff 的 `baseline_activity`）：位于按线程缓存的前缀*之内*，相同输入必须逐字节相同。不能有时间戳、不能遍历字典、不能用指导围栏，因为模型可能在线程中途更换，档位变化不能改动它们。
- **行片段**（`turn`、`surface_rules`、`update_row`）：在回合边界渲染一次，作为消息存进历史。`turn` 是本轮开始时的时间戳；`surface_rules` 说明本轮回复应该是什么形式；`update_row` 是基线之下发生变化的一件事。
  - 它们之后会一直被读到且不能重新渲染，所以不能写相对“现在”的内容，也不能用指导围栏：读它的模型未必是当初的那个。
  - `turn` 写绝对时间，不写已过多久或倒计时；`update_row` 不写时间，靠紧跟在带时间的锚点之后来定位。
  - 变化行还要带一段说明“变化行是什么”，因为系统前缀里没有。
  - 和尾部片段一样输出裸 markdown：用 `<system-reminder>` 还是 operator 角色消息，由 `runtime_context/carrier.py` 每次调用时决定。

指导档位在这里的划分和组件一样，外加一条：**lean 给状态，detailed 给状态加引导。** lean 片段只有事实和数值。来源和可信度标签不是引导，两档都输出。

每一行都要以自己的值为条件。Jinja 把未知名字当作空串，没接上的参数会渲染出 `**Now:** ` 这样看似权威、实则空白的一行。空的小节第一次渲染就能看出来，空白的时间戳看不出来。每个片段需要的参数登记在 `../config/prompts.yaml` 的 `envelope:` 下，由 `tests/unit/ptc_agent/agent/prompts/test_runtime_context_templates.py` 锁定。
