# finworkbench-chartkit

用 pandas 画图层。Agent 在沙箱里给用户的行情图加上带说明的图层（指标、通道、斐波那契、形态、预测、交易计划、提醒），先按约定检查、截图看过，再发布。

| 哪一侧 | 用到什么 |
| --- | --- |
| 沙箱 | 整个包（`_internal/src/chartkit/`）。`Chart(df).publish()` 把图层写成一行 JSON，任务结束时由后端发布 |
| 服务端 | 只读 `chartkit.schema`（图层约定、`parse_layer`）和 `chartkit.protocol`（环境变量名），不引入 pandas 或 numpy |

| 模块 | 内容 |
| --- | --- |
| `chart` | `Chart`：画图方法、`publish()`、`snapshot()` |
| `analysis` | 把 K 线变成画图参数和可引用的数字 |
| `ta` | 指标，语义与 TradingView Pine v5 一致 |
| `data` | `bars()`：从沙箱的行情工具取这张图自己的 K 线 |
| `schema`、`protocol` | 两侧共用的图层定义和名字 |
| `_snapshot`、`_view`、`_bars_source`、`_renderer`、`_report` | 截图：在无界面 Chromium 里渲染应用自己的图表 |

给 Agent 看的用法在 `plugins/finworkbench_deliverables/skills/chart-annotation/references/chartkit.md`。

**截图页面** `chartkit/render/chart-render.html` 是构建产物，不入库：`cd web && pnpm build:chart-render`，后端镜像会自己构建。没有它时 `snapshot()` 会说明不可用，`publish()` 照常。

```bash
make test-chartkit      # 用它自己的环境跑测试；沙箱专用的依赖按需加载，没有也能跑
```
