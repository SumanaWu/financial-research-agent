# 流式性能基准

量的是流式输出“看起来”顺不顺。默认的 e2e 不跑它们，要设 `PERF=1`。

| 用例 | 回答的问题 |
| --- | --- |
| `streaming-smoothness.spec.js` | CPU 降速时，长回答逐字输出能不能保持帧率 |
| `typewriter.spec.js` | 打字效果是否均匀，能否和模型同时结束 |
| `return-glitch.spec.js` | 界面落后再追上时，对话会不会跳动、丢字、乱滚 |

```bash
# 流畅度：用生产构建跑三次，再和基线比较
PERF=1 PERF_BUILD=1 PERF_LABEL=<标签> pnpm exec playwright test e2e/perf/streaming-smoothness.spec.js --repeat-each=3
node scripts/perf-summary.mjs <基线标签> <标签>        # 加 --kind typewriter 看打字效果

# 追赶时的跳动：一次一个场景，看控制台输出
PERF=1 pnpm exec playwright test e2e/perf/return-glitch.spec.js
```

`perf-summary.mjs` 读 `perf-results/`，按标签给中位数；两个标签的开关不同就不给差值。

## 开关

| 开关 | 用于 | 作用 |
| --- | --- | --- |
| `PERF=1` | 全部 | 必须，否则跳过 |
| `PERF_BUILD=1` | 服务 | 用生产构建，数字才是真实发布的 |
| `PERF_UNMINIFIED=1` | 服务 | 配合上一项，不压缩，方便 `PERF_PROFILE` 显示函数原名；只用来找问题，不用来比数字 |
| `PERF_LABEL=<名字>` | 流畅度、打字 | 归到哪一列，默认是 git 短哈希 |
| `PERF_HEADED=1` | 全部 | 用真实显示器。无界面模式没有垂直同步，标签页也不会真的转入后台 |
| `PERF_CPU=<n>` | 流畅度 | CPU 降速倍数，默认 4 |
| `PERF_CHUNK_MS`、`PERF_CHUNK_CHARS` | 流畅度 | 每次多少字、间隔多久，默认都是 8 |
| `PERF_SECTIONS=<n>` | 流畅度 | 回答长度，每段约 1.3 KB，默认 6。越长越能暴露“随内容增长”的开销 |
| `PERF_PANEL=code` / `tool` | 流畅度 | 同时打开文件面板或工具记录；面板的 DOM 变动单独计数 |
| `PERF_RENDERS=1` | 流畅度 | 按组件统计渲染次数。本身耗时，别用这次的帧时间 |
| `PERF_PROFILE=1` | 流畅度 | 记录 CPU 画像，按模块和函数给自身耗时，并存 `.cpuprofile` |
| `PERF_TRACE=1` | 流畅度 | 记录 Chrome trace，按布局、绘制等汇总 |
| `PERF_CAST=1` | 跳动（刷新） | 录制合成帧，数顶部色带，判断是否真的露出过错误位置；会影响布局，数字不能和普通运行比 |
| `PERF_SHOT=<路径>` | 跳动（刷新） | 给刷新后的重连状态截图 |
| `PERF_SCROLL_LOG=1` | 跳动 | 记录每次程序滚动是谁触发的 |
| `PERF_NO_CAUGHT_UP=1` | 跳动 | 不发 `caught_up` 标记，模拟旧服务端 |
| `PERF_BACKLOG_MS=<n>` | 跳动 | 重连时积压事件的间隔，默认 2；0 会合并成一次渲染，是另一种测试 |

## 文件

- `streamFixture.js`：固定的回答和事件；`metrics.js`：流畅度探针；`probe.js`：对话取样，供另两个用例共用。
- `rafFreeze.js`：停住渲染回调，模拟隐藏的标签页；`screencast.js`：抓合成帧；`run.js`：结果存哪里、叫什么。
