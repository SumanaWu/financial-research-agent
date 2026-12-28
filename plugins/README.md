# 自带插件

这里每个目录都是一个 [Agent Plugins 1.0.0](https://agent-plugins.org) 包，和用户在“插件”页上传的格式相同。自带的 MCP 工具和技能都住在这里；启动时直接读目录，不在 `agent_config.yaml` 里登记，也不占用户的插件名额。

```
<插件>/
  plugin.json            身份，加上我们的扩展块
  mcp.json               服务器清单，可移植
  <名字>_mcp_server.py   这个插件自己的服务器
  skills/<技能>/SKILL.md
  workflows/             可选，见 docs/WORKFLOWS.md
  README.md              有不明显的事才写
```

## 什么写在哪里

**`mcp.json` 是封闭的**，只能写 `type`、`command`、`args`、`env`、`cwd`（本地）或 `type`、`url`、`headers`（远程）。其余都放进 `plugin.json` 的 `extensions["ai.finworkbench"]`，这样去掉扩展块后仍能装进别的 Agent 平台：

```json
"extensions": {
  "ai.finworkbench": {
    "servers": {
      "<mcp.json 里的键>": {
        "description": "一句话，显示在界面和提示词里",
        "instruction": "Agent 什么时候、怎么用它",
        "tool_exposure_mode": "summary | detailed",
        "vault_blueprints": [{ "name": "...", "label": "...", "regex": "..." }],
        "icon": "brand.example.com"
      }
    },
    "secrets": [
      { "name": "VENDOR_API_KEY", "label": "Vendor API key",
        "bind": [{ "server": "<mcp.json 里的键>", "header": "Authorization", "prefix": "Bearer " }] }
    ],
    "icon": "vendor.example.com"
  }
}
```

- **`servers`**：`description` 和 `instruction` 会进提示词，值得认真写；`tool_exposure_mode` 决定 Agent 看到完整签名还是摘要。`vault_blueprints` 只对自带插件有效，用户插件用 `secrets`。
- **`secrets`**：用户插件需要的每个密钥，以及填到哪里。`bind` 写服务器的键，加上 `env`（本地）或 `header`（远程）中的一个；`prefix` 是密钥前的固定文字，1–64 个可打印字符，不能含 `$`。`mcp.json` 里始终不出现密钥。
- **`icon`**：图标所属网站，或图片的 `https` 地址。自带插件的图标随前端发布，断网也能显示。

## 写技能

技能和工具说明一样，是给模型看的提示词（见 `src/tools/AGENTS.md`）。`description` 每轮都会读，`SKILL.md` 用到才读，`references/` 里的文件由 `SKILL.md` 指到才读。

- **每一句都要改变 Agent 的行为**：选哪个技能、做什么、怎么用结果。不写也会照做的，整句删掉。
- **`description` 负责被选中**：写清产出什么，以及用户会怎么说，一种情况一个短语。
- **一个事实只写一处**：`references/` 里有的，`SKILL.md` 只指过去；某个工具的事写在那个工具的说明里。
- **事实直接写，只有顺序重要时才写步骤。** Agent 看不出来的（路径、上限、产出之后会怎样）写明并给原因。
- **描述控件的作用，不引用它的文字**：界面有多种语言。
- **指路只指一个方向**：可以指向更省事的那个技能，被指的一方只写自己到哪里为止。
- **示例代码必须能运行。**
- 需要专门工具的技能，在能力登记里写 `tool_names`，读到技能时自动解锁（`src/ptc_agent/agent/middleware/skills/`）。

## 加一个服务器

写进插件的 `mcp.json`，在 `servers` 里描述，重启。`args`、`env`、`url`、`headers` 里的 `${VAR}` 从环境变量展开，密钥留在 `.env`。

- **我们自己的**：放在声明它的插件里，用 `uv run python` 启动；共用的部分（`_bootstrap`、返回格式、输出结构）在 `mcp_servers/`。返回格式和说明的写法见 [`mcp_servers/AGENT_CONTRACT.md`](../mcp_servers/AGENT_CONTRACT.md)。
- **别人的**：必须隔离启动（`uvx --from '<包>==<版本>'` 或 `npx <包>@<版本>`），因为共用环境锁定了 `mcp` 的版本。

## 三个地方可以加服务器

| 放哪里 | 适合 | 生效 |
| --- | --- | --- |
| 本目录下的新插件 | 多个服务器或技能一起带 | 重启 |
| `agent_config.yaml` 的 `mcp.servers` | 只加一个，或**改自带的**：同名时只覆盖写了的键，例如 `enabled: false` 就关掉它 | 重启 |
| “插件”页上传，或装一个公开的 git 地址 | 不接触服务器文件的用户 | 立即 |

没有 `plugin.json` 但有 `SKILL.md` 的仓库也能装，每个技能目录算一个技能。“发现”页的目录由 `PLUGIN_MARKETPLACE_URL` 指定，不设就不显示。
