# 如何新增一条工作流

工作流是“步骤相对固定”的多 Agent 流程。新增一条**不用改 `src/` 或 `web/`，也不用重启后端**：写好文件或在对话里保存，下一轮对话就能被 Agent 选中，也会出现在输入框旁的“工作流”入口里。

步骤不固定的任务不必写工作流：直接在对话里说清目标，主 Agent 会自己完成、派给子 Agent，或用 `team` 临时组队。觉得某次协作以后还会用到，再说一句“存为工作流”。

## 1. 放在哪里

| 方式 | 位置 | 何时生效 | 适合 |
| --- | --- | --- | --- |
| 在对话里保存 | 用户自己的存储（`.agents/workflows/`） | 下一轮对话 | 个人常用的流程 |
| 仓库 | `workflows/<name>/workflow.json`，或 `workflow.js` + `capability.json` | 文件变化后自动读取 | 随项目一起维护的流程 |
| 插件 | 插件包里的 `workflows/<name>.json`、`<name>.js`，或同名文件夹 | 安装并启用后的下一轮对话 | 分享给别人，可同时带专用角色 |

同名时用户保存的优先，但不能顶替标了 `protected` 的自带流程（如 `company-research`）。

## 2. 声明式写法（推荐）

只写步骤，不写代码。下面这份可以直接保存运行：

```json
{
  "name": "capex-compare",
  "purpose": "对比几家公司的资本开支水平、增速和后续计划。",
  "use_when": "用户要横向对比几家公司的资本开支。",
  "avoid_when": "只问一家公司的一个数字。",
  "params": {
    "type": "object",
    "properties": {
      "tickers": {"type": "array", "items": {"type": "string"}, "description": "股票代码"},
      "years": {"type": "string", "description": "财年范围，如 FY2023–FY2024"}
    },
    "required": ["tickers", "years"]
  },
  "permissions": ["output.write"],
  "steps": [
    {"id": "data", "by": "data-prep", "goal": "从申报文件取 {params.tickers} 在 {params.years} 的资本开支，写明单位、期间和来源"},
    {"id": "plans", "by": "research", "goal": "{params.tickers} 的管理层如何说明后续投入，附日期和出处", "optional": true},
    {"id": "write", "by": "equity-analyst", "needs": ["data", "plans"], "goal": "对比水平、增速和后续计划", "deliverable": "claims", "gate": "verified"},
    {"id": "file", "by": "action:render_claims", "needs": ["write"], "goal": "资本开支对比"}
  ],
  "output": "file"
}
```

### 步骤字段

| 字段 | 含义 |
| --- | --- |
| `id` | 步骤名，小写字母开头 |
| `by` | 谁来做：子 Agent 类型（如 `research`）、`action:<动作>` 或 `workflow:<流程>`（参数写在 `with`，最多套一层） |
| `goal` | 要做什么。`{params.<名>}` 换成参数值。子 Agent 看不到对话，目标要写完整 |
| `needs` | 依赖哪些步骤。没有依赖关系的步骤会同时执行；一步只看得到它依赖的结果 |
| `deliverable` | `findings`（默认，带来源的事实，登记到协作板）、`claims`（引用编号的句子）、`text`，或一份 JSON Schema |
| `gate` | `verified` 表示交给质量关口：程序核对数字和引用，独立核验员逐句复核，只改有问题的句子，仍不通过的删去 |
| `acceptance` | 验收条件，会同时交给执行者 |
| `optional` | 失败时不影响整体 |
| `closed` | 不给工具，只凭提示作答；适合写作和核验，便宜且容易命中缓存 |
| `timeout`、`max`、`title`、`when` | 时限（秒）、最多几条、显示名、执行条件 |

`claims` 里的对比数字按单元格写：`{"text": "微软 FY2025 资本开支为 645.51 亿美元", "sources": ["b3"], "cell": {"table", "row", "col", "value"}}`。每格单独核对，成稿时程序拼成表格；某一格没通过，只有这一格显示“—”。

程序动作：`evidence`、`lookup`（查证）、`check_claims`（核对）、`render_claims`（成稿，带编号来源）、`board_read`、`board_post`。

最多 24 步。某一步失败会变成一条写明的缺口，不会让整个流程崩掉。

### 权限

| 权限 | 作用 | 谁能用 |
| --- | --- | --- |
| `evidence.read` | 读取参数 `research` 指定的、本人同一工作区内已交付的公司研究 | 所有来源 |
| `output.write` | 写结果文件 | 所有来源 |
| `research.produce` | 取数、生成和封存公司研究 | 仅仓库自带流程 |

权限由宿主检查，没有声明就用会被拒绝。要基于一份公司研究来写，再加上 `"evidence": "research"`，质量关口就会用那份研究的证据核对。完整例子见 [`workflows/research-challenge/workflow.json`](../workflows/research-challenge/workflow.json)。

## 3. 脚本写法

步骤之间有循环、分支或数量不定时，用 JavaScript：

```js
export const meta = { name: 'ticker-briefs', description: '逐个研究股票，再汇总' }

const schema = { type: 'object', properties: { summary: { type: 'string' } }, required: ['summary'] }
const got = await parallel(args.tickers.map((t) => () =>
  agentResult(`概括 ${t} 最近一个财年的业绩，写明期间和来源。`, { agentType: 'research', label: t, schema })))

const briefs = {}, gaps = []
got.forEach((r, i) => r && r.ok ? briefs[args.tickers[i]] = r.value.summary : gaps.push(`${args.tickers[i]}：${r ? r.reason : 'error'}`))
return { briefs, gaps }
```

| 函数 | 作用 |
| --- | --- |
| `agent(prompt, opts)` | 派一个子 Agent；失败返回 `null` |
| `agentResult(prompt, opts)` | 同上，返回 `{ok, value, reason, detail}`，可按原因处理 |
| `parallel(list)`、`pipeline(items, ...stages)` | 并行；逐项过多个阶段 |
| `act(name, opts)`、`workflow(name, params)` | 程序动作；调用另一条流程 |
| `gate.verified(unit)`、`plan.run(PLAN, args)` | 质量关口；执行一组声明式步骤 |
| `inbox()` | 读取用户在运行中补充的要求。脚本不读，系统就会答复“不接受中途指令” |
| `askUser(question, {key, options})` | 需要用户决定时暂停，用户回答后续跑 |

写提示时，把几次派活共用的内容放前面，每次不同的放后面，这样才能命中模型的提示缓存。

仓库里的脚本流程需要同目录的 `capability.json`，字段与声明式写法的说明部分相同，参照 [`workflows/research-question/`](../workflows/research-question/)。

## 4. 试跑、保存、续跑

- **试跑**：让 Agent“试跑这个工作流”，或在“工作流”入口点试跑。它不调用模型，会报告要派几次活、分几层、用到哪些权限，并逐个模拟步骤失败。
- **保存**：在对话里说“存为工作流，名字叫 xxx”。保存前必须通过检查和试跑，没有通过不会写入。
- **续跑**：运行失败或被停掉后可以接着跑。输入没有变化的步骤直接用原结果，不再花钱。
- **补充要求**：运行中可在卡片上补充，流程会在下一个检查点读到。

## 5. 上线前检查

1. `use_when` 写清什么时候用它、`avoid_when` 写清什么时候别用：Agent 靠这两句选择。
2. 用户最后会读到的那一步加上 `"gate": "verified"`。
3. 流程对任何同类对象都适用，不把某家公司或日期写死，用参数代替。
4. 试跑没有报错，再用一个真实例子跑一遍。

实现在 [`src/ptc_agent/agent/middleware/background_subagent/workflow/`](../src/ptc_agent/agent/middleware/background_subagent/workflow/)，共享库在 [`workflows/_lib/`](../workflows/_lib/)。
