# 修改说明

本项目基于 Apache-2.0 许可的开源代码二次开发，许可和版权声明见 [LICENSE](LICENSE) 及各子包自带的 LICENSE。

**2026-11-17 的整理**：为本地学习和二次开发调整了展示名称和非必要的项目链接。改过的文件在开头有一行 `Modified on 2026-11-17 …` 注释。下面这些文件的格式不能写注释，或不适合写，在此统一声明已被修改：

- `cli/package.json`
- `cli/sandbox/shim`
- `desktop/package.json`
- `helper/Cargo.lock`
- `helper/contract/state-failed`
- `libs/chartkit/tests/golden/report.txt`
- `libs/chartkit/uv.lock`
- `libs/market-protocol/uv.lock`
- `plugins/alternative_data/plugin.json`
- `plugins/finworkbench_deliverables/plugin.json`
- `plugins/finworkbench_market_data/mcp.json`
- `plugins/finworkbench_market_data/plugin.json`
- `plugins/finworkbench_research/plugin.json`
- `plugins/finworkbench_service/plugin.json`
- `plugins/firecrawl/plugin.json`
- `plugins/yfinance/plugin.json`
- `src/llms/manifest/providers.json`
- `src/ptc_agent/agent/claude_code/token_file.pl`
- `src/ptc_agent/agent/claude_code/token_shim.pl`
- `src/ptc_agent/agent/prompts/templates/components/working_with_the_user.md.j2`
- `src/ptc_agent/agent/prompts/templates/components/workspace_context.md.j2`
- `src/ptc_agent/agent/prompts/templates/envelope/surface_rules.md.j2`
- `src/ptc_agent/agent/prompts/templates/system.md.j2`
- `tests/fixtures/plugins/fatal-ext-bind-unknown/plugin.json`
- `tests/fixtures/plugins/mcp-doc-invalid/plugin.json`
- `tests/fixtures/plugins/valid-full/plugin.json`
- `tests/integration/sandbox/ssh_target/Dockerfile`
- `tests/integration/sandbox/ssh_target_alpine/Dockerfile`
- `uv.lock`
- `web/src/locales/en-US.json`
- `web/src/locales/thisMacFirstRun/en-US.json`
- `web/src/locales/thisMacFirstRun/zh-CN.json`
- `web/src/locales/zh-CN.json`
- `web/src/pages/ChatAgent/session/history/__tests__/fixtures/replayMidResume.json`

**此后的修改**：公司研究流水线、多 Agent 协作、质量核对等功能都是在此基础上新增或改写的，逐项记录在 git 历史里。
