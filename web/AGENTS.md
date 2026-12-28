# 前端

React 19 + Vite + TypeScript 单页应用，通过 REST（`api/client.ts`，很薄的 `fetch` 客户端）和 SSE（原生 fetch）与 FastAPI 后端通信。路径别名 `@` → `src/` 只在各 tsconfig 的 `paths` 里声明一次，Vite 和 Vitest 经 `resolve.tsconfigPaths` 读取；`@e2e/` 只存在于 `tsconfig.vitest.json`，应用代码不能导入 e2e 夹具。

> `web/` 的唯一说明。`CLAUDE.md` 通过 `@AGENTS.md` 引入；只改本文件。

## 命令

```bash
pnpm dev          # 开发服务 127.0.0.1:5173（/api/v1 和 /ws/v1 代理到 VITE_PROXY_BACKEND，默认 :8000）
pnpm build        # tsc -b && vite build && check-critical-path：类型和首屏体积都要过关
pnpm typecheck    # tsc -b，检查应用、测试、Node 三个项目
pnpm test         # vitest run；test:e2e 是 Playwright
E2E_BUILD=1 pnpm test:e2e   # 在生产构建加 vite preview 上跑 e2e（默认用开发服务）
pnpm lint         # ESLint 10 flat config；错误必须清零，警告仅供参考
```

流式性能基准在 `e2e/perf/`，用 `PERF=1` 开启，参数和用法见 [`e2e/perf/README.md`](e2e/perf/README.md)。

## 目录

| 位置 | 内容 |
|---|---|
| `src/pages/` | 按页面分：`ChatAgent`（对话、文件面板、工作流和研究表单）、`Dashboard`、`MarketView`、`SimAccount`（模拟账户）、`Orders`、`Automations`、`Settings`、`SharedChat` 等 |
| `src/api/`、`src/hooks/`、`src/lib/` | 请求客户端、跨页面数据、共用工具（`queryKeys`、`authToken`、`format`） |
| `src/components/ui/`、`src/styles/` | 基础组件、颜色和样式变量 |
| `src/locales/` | 中英文案 |
| `*-preview.html`、各处 `__preview__/` | 开发用的组件预览页，不进发布包 |
| `e2e/`、`scripts/` | Playwright 用例和性能基准；构建检查 |

路由在 `src/App.tsx` 和 `src/components/Main/`。

## 容易踩的坑（Landmines）

### 认证和网络

- **两种认证模式**（`contexts/AuthContext.tsx`），由 `VITE_HOST_MODE` 切换（`config/hostMode.ts`，默认 `oss`）：`platform` 用 `SupabaseAuthProvider`（真实会话，API 客户端从 `lib/authToken.ts` 取 Bearer 令牌）；`oss` 是静态本地上下文，始终以 `VITE_AUTH_USER_ID`（默认 `local-dev-user`）登录。`VITE_SUPABASE_URL`/`_KEY` 只决定是否构造 Supabase *客户端*，不决定模式。判断用 `isPlatformMode`，不要看 `VITE_SUPABASE_URL`。
- **聊天和行情 SSE 用原生 `fetch()` + `ReadableStream`，不用 API 客户端**（它会读完整个正文）：`pages/ChatAgent/utils/api/transport.ts` 的 `streamFetch()`，行情聊天面板也用它。令牌同样来自 `lib/authToken.ts`。多数需认证的 REST 走共用客户端；公开接口（`pages/SharedChat/api.ts`）、`auth/sync` 和行情 **WebSocket** 用原生 `fetch`/`WS`。
- **`api/client.ts` 故意保持 axios 的形状**，因为约 200 处调用和所有错误读取函数（`apiErrorDetail`、`apiErrorStatus`、429 的 `rateLimitInfo`/`retryAfter`）都按它写。成功返回 `{ data, status, headers }`，头名小写；非 2xx 抛出带 `response: { status, data, headers }` 的 `ApiError`；中止时 `name === 'CanceledError'`；错误文案与 axios 相同（`Request failed with status code N`、`timeout of Nms exceeded`、`Network Error`），因为界面会显示 `err.message`。`params` 只接受标量，编码与 axios 一致（`:` `,` `$` 保留，空格为 `+`）；重复的键用 `URLSearchParams`。`FormData` 正文绝不设置 `Content-Type`，边界由浏览器写。`onUploadProgress`/`onDownloadProgress` 会让那一次调用改走 XHR，因为只有它能报告上传进度。
- **所有访问令牌都来自 `lib/authToken.ts`，其他地方不得按请求调用 `supabase.auth.getSession()`。** 它不是普通读取，会在必要时刷新会话：按请求调用曾让一次冷启动变成约 20 次刷新。设备时钟偏差超过 `JWT_TTL - 90s` 时每次读取都像快过期，会耗尽 Supabase 按 IP 的令牌额度（每小时 1800、突发 30，不可调），而 auth-js 把 429 当致命错误并销毁会话。
  - 读缓存的令牌，不读会话。`AuthContext` 拥有**唯一**的 `onAuthStateChange` 订阅并同步写入缓存；不要加第二个订阅者，每次注册都会运行 `_emitInitialSession`，本身就可能刷新。
  - `lib/authFetch.ts` 是该客户端的 `fetch`：去掉服务器的 `expires_at`，让 auth-js 用本地时钟按 `expires_in` 重算（两半用同一时钟，偏差才会抵消）；把令牌端点的 429 转成可重试的 503，并在 `Retry-After` 期间关闭该端点。熔断只针对 `grant_type=refresh_token`，因为 GoTrue 把五种授权放在同一路径，而重新登录正是用户恢复的办法。
  - 提前过期的余量写在 `authToken` 里，不写在调用方。
  - 在旁边部署第二个应用时注意：修正在本应用的 JS 里，会话却在以 `cookieOptions.name` 命名的 cookie 里。同源同名的应用共享会话，没有这个 fetch 的应用仍可能吃到致命的 429 并删掉 cookie。要么都用同一个 fetch，要么用不同的 cookie 名。
- **SSE 重连区分“断网”和“网络不好”**（`pages/ChatAgent/session/stream/lifecycle.ts`）。只有网络*在*的时候才消耗重试次数；`navigator.onLine` 为 false 时，最多等 `online` 事件 5 分钟，因为服务端仍在运行，重连能从游标无缝接上。对着断开的链路计数，曾让回答在约 15 秒处被截断。判断函数在 `lib/network.ts`（`isOnline`/`waitForOnline`），`useNetworkStatus` 和全局 `NetworkBanner`（只在 `components/Main` 挂载一次）读同一来源。
  - 没有关闭通知就死掉的连接两者都不是：`reader.read()` 一直挂起，也没有事件（iOS 切换应用只报 `visibilitychange`，不报 `pagehide` 或 `freeze`）。所以每条由服务端保活的流都监视自己的沉默（`lib/streamSilence.ts`）：错过三次心跳就断开；页面回到前台时若已有一次逾期，3 秒内断开。
  - 发送请求从响应头开始监视，因为准备阶段服务端也有心跳。响应头只说明服务端收到请求，不代表已有运行，所以 `postSSEStream` 在越过等待后的第一帧才把运行告诉调用方（`turn_held` 是唯一在运行行之前发出的帧）。准备阶段断开会取消该轮，START 之前则什么都不留下。
  - 因此在第一帧之前断掉的发送，用原请求键再发一次，而不是去找运行续传（`session/stream/autoRetry.ts` 的 `DROPPED_BEFORE_RUN`）；服务端的回答说明情况：新运行、需要接管的 409、或需要 `/retry`。重发后接管的运行若没有声音就结束，要再问一次，因为第一份的断开可能在接管之后才到。
  - 新增长连接流必须有服务端心跳和这个监视。把服务端心跳间隔调到超过这里的阈值，会让每条安静的流都重连。

### 布局和窗口

- **视口归应用外壳所有，路由根节点不能占用。** `.app-layout` 是唯一的 `100vh` 盒子（`App.css`），下面的 `.app-main` → `.main` → 路由包装都是 `height: 100%`。路由根节点如果固定到视口（`h-screen`、`height: 100vh`），平时看不出问题；一旦 `NetworkBanner` 之类占去高度，就会正好溢出那么多，页面底部的输入框被挤到屏幕外。用 `h-full` / `height: 100%`；路由自身滚动容器*内部*的 `calc(100vh - …)` 上限不受影响。
  - **要量收缩点，不要量 `.app-main`。** 收缩由 `components/Main` 里带 `minHeight: 0` 的包装完成，每个分支一个；移动端分支还必须是 flex 列，因为移动端看板是 `height: auto`，靠作为 flex 子项获得高度。移动端 `.app-main` 用 `padding-bottom` 给底部标签栏留位，溢出的路由会滑到标签栏*下面*，而 `.app-main` 自身溢出仍为 0，所以移动端检查 `.main`。
  - 桌面壳带来第二个原因：预留的标题栏让无边框窗口的视口高于内容区，`vh` 会正好溢出这段（关心移动端工具栏的地方仍可用 `100dvh`）。
  - **iOS 弹出键盘时既不改变布局视口也不改变 `dvh`**，所以 `lib/visualViewport.ts` 在输入框聚焦时让外壳适应键盘上方的可见区域；固定在屏幕底部的元素用 `--bottom-tab-height`，此时它等于键盘高度。
  - 覆盖层不随外壳收缩，靠 Safari 平移：渲染在外壳内的要标 `role="dialog"` 或 `data-sheet`，否则输入框会被键盘挡住且无处可移。输入框选择器是从外壳内字段打开的对话框，要量上方空间，用 `data-composer-panel` 保留适配。
  - 可滚动路由里的输入框会向下长出适配高度，所以它的 textarea 用 `roomAboveKeyboard` 给的 `max-height` 并在框内滚动，通过 `onKeyboardFit` 和框上的 `ResizeObserver` 重新适配。
- **与桌面壳的窗口约定写在 `index.html`，不在 bundle 里。** `<meta name="finworkbench-window-chrome">` 声明这个构建是否为 macOS 窗口按钮预留空间。必须是声明：预留区只在桌面壳说没有标题栏之后才绘制，靠测量只会读到它自己的上一个答案。`index.html` 的内联脚本读取预加载桥并加上 `html.desktop-mac`，下游规则都以这个类为条件（`styles/chrome.css`、`App.css`、`Sidebar.css`、`index.html` 的 `#window-drag`），不看桥，也不写 React 分支：类在 bundle 之前只加一次且不会变，JS 条件会成为第二套机制并可能不一致。`#window-drag` 也在 `index.html`，这样入口没跑起来的窗口仍能拖动。把桥当成增强，对每个方法做特性检测：桌面壳更新慢，新的网页构建绝不能要求新的桌面壳。

### Agent 产物路径

- **路径路由只有一个来源：`pages/ChatAgent/utils/agentPaths.ts`。** `classifyAgentPath` 归类为 `memory|memo|user-data|skill|file`，并规范化 `file://`、`/home/(workspace|daytona)/`、`./` 和跨工作区引用 `__wsref__/<wsid>/…`；`user-data` 是 `USER_DATA_DIRS` 下的数据文件（档案文件，以及每个自动化一个文件）。`computeAgentArtifactRouting` 是纯函数，决定打开哪个面板标签、键和工作区。新路径类型加在这里，不加在面板组件里。
  - **链接目标和路径的读法不同，每个字符串只读一次。** `normalizeAgentHref` 读 markdown 目标：去掉 `?query`/`#fragment` 并做百分号解码，各一次。`parseAgentPath` / `normalizeAgentPath` 读路径，且幂等。解码会把 `%23` 变成 `#`，再按 URL 读一次就会吃掉后半个文件名：`results/issue#1.md` 变成 `results/issue`。读法由持有字符串的地方决定，下游不再重读。`fileExtension` 接收路径、`isImagePath` 自己拆分位置，也是这个原因。
  - **布局字面量是生成的，不手写。** `agentPaths.generated.ts` 由 `scripts/gen_agent_paths.py` 从 `src/ptc_agent/core/paths.py` 生成，`agentPaths.ts` 再导出；`tests/unit/core/test_sandbox_layout.py` 会重新生成并比对。要改就改 `paths.py` 再生成。
  - **相对路径保留向上的层级。** `../data.csv` 不能折叠成 `data.csv`：那往往是另一个真实存在的文件，会打开错的文档而不是报缺失，`fileRefResolver.linkCandidates` 也会失去与当前文件目录拼接的依据。只有根路径或沙箱路径才截断。
  - **同一台计算机上的文件夹代表它的工作区。** 同机的工作区是并列文件夹，Agent 用 `../<folder>/x`（或 `/home/workspace/<folder>/x`）访问别的工作区，`folderWorkspacePath` 把它当作 `__wsref__` 链接处理；视图自己的文件夹（`../<own>/x`）折叠为 `x`，与 Bash 一致。匹配方式与服务端文件路由相同：当前名字精确匹配，曾用名按名字键匹配，当前名字优先。
  - 用户另一台计算机上的文件夹也代表它的工作区，用那边的完整路径（`<那边的根>/<folder>/x`，Chief of Staff 这样写链接）。只有本机、以及视图文件夹记录过的旧根都不认领时才这样读；例外是从自定义根的计算机上看到默认根，它优先属于默认根的那台计算机，而不是这里的同名文件夹。那台机器的其余位置打不开任何东西（`onOtherComputer`：没有文件卡片，链接为纯文本，图片只显示名字不加载），否则面板会在本机读取并可能给出同名文件。
  - 所有界面从同一个 `ComputerFolders` 值读取文件夹（`computerFolders`、`useComputerFolders`，由 `WorkspaceContext` 携带）；新界面接收这个值，不要逐个传文件夹名。

### 输入校验、构建和部署

- **Zod 只在边界校验不可信的*持久化或用户*输入，不校验 API 响应。** 组件偏好（Schema 在 `configSchemas.ts`，在 `migrations.ts` 里用 `safeParse`）、引导偏好、MCP 配置都用 `safeParse` 加逐字段 `.catch()`，绝不抛出。API 响应用普通 TS 接口。
- **首屏体积由程序断言**（`scripts/check-critical-path.mjs`，包含在 `pnpm build` 里）。Vite 的构建表看起来每个 chunk 都是懒加载，实际上只有 `dist/index.html` 引用的才在关键路径上。`scripts/chunking.ts` 的分组如果带上了入口需要的依赖，整组都会被拉进首屏。检查失败时先修导入关系，只在有意为之时才调整 `EXPECTED`/`MAX_EAGER_KB`。
  - 要复现线上体积，需设 `VITE_HOST_MODE=platform` **和** `VITE_SUPABASE_URL`/`_PUBLISHABLE_KEY`，否则 SDK 会被整个摇掉，少算约 27 kB gz。
  - `lib/supabase.ts` 只用 auth-js 的 `AuthClient`，配 `@supabase/ssr` 的 cookie 存储和 `createBrowserClient` 会传的选项，因为完整客户端会多出约 31 kB gz。`lib/__tests__/supabaseCookies.test.ts` 逐字节比对两者的 cookie；导出类型是 `{ auth }`，需要 `.from()` 或 realtime 就明确新建客户端。
- **旧构建恢复分四层，彼此看不见。** 每次部署都会更换带哈希的文件名，还开着旧页面的标签会请求不存在的 chunk。
  - 启动前部分是 `index.html` 里的内联 ES5 IIFE：内联，因为失败的正是 bundle；ES5，因为解析错误会让最可能过时的浏览器失去恢复能力；放在 `<head>`，因为监听器要早于入口脚本。
  - 它通过三个全局交接：`__LA_BOOTED__`（由 `markBooted()` 设置，是唯一能阻止刷新丢掉正在流式输出的轮次的东西）、`__LA_STALE_BUILD__` 和 `la:stale-build` 事件；监听器看不到的启动失败由应用经 `__LA_RECOVER__` 交回。
  - `lib/staleBuild.tsx` 负责启动后的一切，并用 TypeScript 重新实现了启动前的分类器。`index.html` 不经过 tsc，所以两个测试通过读源码把两半对齐：`lib/__tests__/staleBuild.test.tsx` 检查共用字面量，`lib/__tests__/staleBuildPreBoot.test.ts` 取出 IIFE 在独立 jsdom 里运行。
  - **必须同源提供 `/assets/`**：设置 `VITE_CDN_BASE` 会让每一层都把真正丢失的资源当成别人的问题。
- **`/version.json` 的服务方式本仓库无法保证。** 插件 `versionManifest` 写入入口文件名，`check-critical-path.mjs` 检查它与 `dist/index.html` 一致且只有一个 module script（多一个会让所有人一直看到“有新版本”）。部署边缘必须：缺失时返回 404 而不是回退到 SPA、类型为 `application/json`、从不缓存；`index.html` 也不能长期缓存。这些规则在部署配置和 `public/_headers` 里，不在仓库中；客户端按设计静默失败，唯一信号是一条 `console.warn`。
- **应用创建的每个 iframe 都受构建时的 `frame-src` 限制。** `scripts/vite-plugins/framePolicy.ts` 根据 `lib/framePolicy.ts` 把策略写进 `index.html` 的 meta：`'self'`、`VITE_API_BASE_URL` 的源、TradingView 的两个嵌入主机（`EMBED_FRAME_ORIGINS`）、`mailto:`/`tel:`（`HANDOFF_SCHEMES`）和 `blob:`/`data:`（`DOWNLOAD_SCHEMES`，Firefox 和 WebKit 用它检查页面自身的下载）。
  - iframe 自己的跳转也受检查，防止报告把自己换成别的网站。
  - meta 策略只能收紧不能放宽，所以运行时才知道的源（运行中的应用、预览 base 上的页面）要用 `viewers/HostedFrame.tsx`，它把目标放进只允许该源的 `public/frame-host.html`。直接 `<iframe src>` 会被拦；新的第三方嵌入要先登记主机。`srcdoc` 和 `about:blank` 不受影响。
  - 部署边缘必须原样提供 `/frame-host.html`，除 `frame-ancestors 'self'` 外不能带自己的 CSP。
- **提供给用户的 HTML 文档，限制的是它能读什么，不限制能加载什么。** 实时视图、已发布版本和分享共用一套策略（`src/server/utils/html_policy.py`）：可以加载任何来源，包括脚本和 eval，因为加载不到图表库的报告看起来就是坏的；能读什么由授权决定。
  - 保留的限制是 API 源上的不透明源，所以 `allow-same-origin` 绝不能加进 `SERVED_HTML_SANDBOX`（`viewers/html/sandbox.ts`，与服务端头的标记相同，两者取交集）。不透明源没有存储，也不能用自己的文件开 worker，桥提供替身（`bridge/opaque.js`），IndexedDB 表现为不存在，让库退回 localStorage。
  - 桥会丢弃与页面无关的窗口发来的消息（`isKin`），框架不发送 referrer，防止陌生网站借 `message` 监听器或构造的链接塞文本。
  - 发布时既列出源码点名的文件（`services/artifacts/manifest.py`），也列出页面报告加载过的文件（`page:loads`，存为 `loaded_files`），这样代码里拼出的路径也能发布。对话框用自己的授权（`useOwnFileGrant`）在后台加载页面，因为面板里已打开的框架或浏览器一分钟的缓存可能是旧代码；页面代码变了就重新加载（`page_sha256`，发布时带回，变动后服务端以 `files_changed` 拒绝）。清单在加载前先读一次，保证探测用的代码不比配对的哈希旧。

### React、语言和类型

- **React Compiler 会编译应用和单测**（`scripts/react-plugins.ts`；用 `REACT_COMPILER=off` 可判断问题是编译器还是应用造成的）。它按输入缓存每个计算，所以渲染时偷偷读取的东西会冻结在第一次的值：`Date.now()`、模块级 `i18n`、DOM 属性、ref、身份不变的可变对象。强制重渲染没用。
  - 把依赖交给渲染：语言用 `useLocale()`，时间用 `useNow()`，主题用 `useTheme()`，其他用 state 或每次变化都有新身份的 `useSyncExternalStore` 快照。
  - `useMemo` 里列了却没在函数体中读取的依赖会被丢掉，所以版本计数器必须真正参与计算。
  - 编译器无法编译的函数（渲染中读 ref、组件里有 `try`/`finally`、压制了 `react-hooks`）照旧运行，陷阱可能潜伏到重构后才出现；`react-hooks/*` 的 lint 警告就是这份名单。
- **i18n**：语言存在 `locale` cookie（cookie → 浏览器 → `en-US`），不跨标签实时同步。`lib/format.ts` 的格式化函数都把 locale 作为参数，来自 `useLocale()`；`relativeTime` 的 `now` 来自 `useNow()`。自己读 `i18n.language` 的函数在切换后会停留在旧语言。`useSyncUserLocale` 可能在首次加载后自动切换语言，所以这不只是设置页的问题。
- **语言包按需加载，每种语言一个 chunk。** `main.tsx` 等 `initI18n()` 拿到当前语言后才渲染，首屏不会露出键名。
  - 切换语言用 `switchLocale()`（`lib/locale.ts`），不用 `i18n.changeLanguage`：它会等 chunk，拿不到就保留原语言。
  - 没有回退语言，`zh-CN.json` 缺的键会直接显示键名，`locales/__tests__/keys.test.ts` 会报错。
  - `scripts/locale-preload.ts` 让 `index.html` 和入口同时获取语言包，内联的是同一个 `resolveLocale()`（`lib/resolveLocale.ts`，由 `lib/__tests__/localePreload.test.ts` 锁定）；`check-critical-path.mjs` 把较大的语言包计入首屏。单测在 `test/setup.ts` 里同时提供两份，切换是同步的。
  - 页面引导文案是第二个命名空间 `intros`（`locales/intros/`），首次打开时才加载；键为 `<intro id>.<step id>.title` 和 `.body`，由 `pages/Onboarding/__tests__/introCopy.test.ts` 检查两种语言。
- **`package.json` 里的 `typescript` 是 TS 6 的 API，`tsc` 是 TS 7。** TS 7.0 是没有 JS API 的原生编译器，`@typescript-eslint` 解析到 7 会直接抛错。所以 `typescript` 别名到 `@typescript/typescript6`（给 ESLint 用，命令是 `tsc6`），`@typescript/native` 别名到 `typescript@7`，提供 `tsc`。等 typescript-eslint 支持 TS 7（typescript-eslint#10940）再合并。另外 TS 6+ 的 `types` 默认是 `[]`：只提供全局或环境声明的 `@types/*` 包必须写进项目的 `types`。
- **`tsconfig.json` 只列了三个项目，对它跑 `tsc --noEmit` 什么都不检查，要用 `tsc -b`（`pnpm typecheck`）。** `tsconfig.app.json` 是应用（`src` 减去测试，只有 DOM 类型，所以 `process`、`Buffer`、`NodeJS.Timeout` 会报错，和浏览器一致）；`tsconfig.vitest.json` 是测试和 `src/test`，加 Node 类型；`tsconfig.node.json` 是配置文件、`scripts/*.ts`、体积检查脚本和 e2e 全局设置，只有 Node 类型，JS 通过 JSDoc 检查。测试和应用共用的模块两边都要通过。e2e 用例和 `scripts/perf-summary.mjs` 不在任何项目里。
- **`web/` 自成一体，里面任何东西都不能引用目录外的路径。** 应用只靠这个目录构建，tsconfig `include`、Vite 或 ESLint 配置、导入、测试夹具一旦伸到 `../`，只有 `web/` 的构建就会坏。目录外需要应用类型或测试覆盖的代码，在它自己的位置用 web 的工具链检查：注入 Agent HTML 的页面桥（`src/server/preview_proxy/bridge/*.js`）按 `viewers/html/pageProtocol.ts` 检查类型，用 `make test-bridge` 在 jsdom 里测试；与服务端测试共用的契约（`src/lib/__tests__/__fixtures__/`）放在这里供对方读取。

## 约定

- **API 分层**：每组页面在自己的 `utils/api.ts` 里管理调用（`ChatAgent`、`Dashboard`、`MarketView`、`Automations`）；跨页面数据用 `hooks/` 的共用 hook。
- **React Query**：`lib/queryKeys.ts` 的分层键工厂支持按前缀失效（如 `queryKeys.user.all`）。看板偏好通过带保护的写入器回写，能应对跨标签竞争和冷缓存。
- **样式**：Tailwind 4（CSS 配置在 `src/index.css`，v3 默认值在 `src/styles/tailwind-v3-theme.css`）加随主题变化的 CSS 变量（`var(--color-*)`）；条件类名用 `cn()`；`components/ui/` 里是 Radix 基础组件加 `class-variance-authority`。
  - **设计规则**（配色、字体、强调色、状态词汇）在根目录 [`DESIGN.md`](../DESIGN.md)，改任何看得见的界面前先读。
  - **浏览器下限：Chrome/Edge 111、Safari 16.4、Firefox 128**，由 Tailwind 4 决定（cascade layers、`@property`、`color-mix()`）。用到更新的特性要写降级，不用 polyfill。
  - **背景按表面角色选，不按色值选**：`bg-page`（应用底）→ `bg-canvas`（凹陷区，PDF 查看器）→ `bg-card` / `bg-tool-card`（其上的卡片）→ `bg-elevated`（菜单、提示）→ `bg-input`（输入框）→ `bg-popover`（Radix 弹层）。完整表在 `styles/tokens.css` 背景组上方的注释。
  - 浮层目前故意**不**共用一个底色（popover/select 用 `--popover`，提示和菜单用 `bg-elevated`，四个对话框仍用 `bg-page`）；统一要等并排比较，不要单独改其中一个。
  - **比手指小的控件加 `.tap-target`**（`styles/base.css`）：触屏下 44px 点击区，不影响布局和桌面。相邻元素更近时用 `--tap-target-w`/`-h` 限制。
  - 每个 `var(--color-*)` 必须在 `tokens.css` 声明，卡片样式角色在 `styles/cardStyle.css` 声明（`styles/__tests__/tokenRefs.test.ts` 检查）；读不到 CSS 变量的 canvas 用 `lib/themeTokens.ts`，不要新写十六进制色值。
  - 卡片样式变量（`--cs-*`、`--color-shell-*`）只在设置它的样式下声明；没有声明又没写回退值时会算成 `unset`，并仍然压过更低的规则。读取时用元素自身的值作回退，除非规则只作用于都声明了它的样式（`styles/__tests__/styleVariables.test.ts`）。
- **测试**：放在代码旁的 `__tests__/`；Vitest + jsdom + Testing Library。全局设置模拟了 `matchMedia`、`IntersectionObserver`、`ResizeObserver`（`src/test/setup.ts`）。
  - `vitest.config.ts` 分两个项目。新文件默认在 vm 池的 jsdom 里运行。不用 DOM 的文件首行写 `// @vitest-environment node`，此时读取任何浏览器全局都会失败（`src/test/browserTraps.ts`）。替换 `window` 或 `window.location`、或需要 Node 的 `ReadableStream` 的文件放进 `FORKS_FILES`。
  - Playwright 用例从 `e2e/fixtures.js` 导入 `test`，它给每个 worker 独立的模拟服务并接管 API 源；直接用 `@playwright/test` 会请求到没人监听的端口。
- **ChatView 和 FilePanel 并排的标题栏必须等高**：改任一边的内边距或图标大小后，确认仍对齐（`FilePanel.css` 的 `file-panel-header`）。

## 工作原则

- **API 调用留在 API 层，不写在组件里。** 端点调用放在页面的 `utils/api.ts` 或共用的 `lib/*` 客户端（如 `lib/bars`、`lib/quotes`）。服务端状态经 `hooks/` + React Query；随 React 生命周期的单例用 `contexts/`。组件用 `components/ui/` 拼装，不手写 Radix。
- **单一来源，不复制公共模块。** 路径逻辑用 `agentPaths.ts`；查询键用 `queryKeys.ts`（内联键数组会破坏前缀失效）；语言和格式化用 `lib/locale.ts` + `lib/format.ts`（不临时写 `Intl.*`）；类名合并用 `cn()`（不拼接字符串）。
- **服务端状态归 React Query，不可信输入在边界校验。** 不把服务端数据复制进本地状态；按键前缀失效。不在运行时校验可信的 API 响应，不在边界用 `.parse()`。比 React 活得久的模块级单例，登出时必须重置（`lib/authResets.ts`）。
- **类型是硬门槛，lint 只看错误。** `pnpm typecheck` 必须通过，lint 错误为零；避免 `any`，改为收窄 `unknown`。

## 环境变量

| 变量 | 默认 | 用途 |
|---|---|---|
| `VITE_HOST_MODE` | `oss` | `platform` 用 Supabase 认证；`oss` 是本地开发，无认证 |
| `VITE_API_BASE_URL` | 空（同源） | API 客户端和流的后端地址（开发时同源并代理） |
| `VITE_PROXY_BACKEND` | `http://localhost:8000` | 开发服务对 `/api/v1`、`/ws/v1` 的代理目标 |
| `VITE_DEV_ALLOWED_HOSTS` | 未设（Vite 默认） | 开发服务额外接受的 Host，逗号分隔，用于 ngrok 等隧道 |
| `VITE_SUPABASE_URL` | — | Supabase 项目地址（决定是否建客户端，不决定模式） |
| `VITE_SUPABASE_PUBLISHABLE_KEY` | — | Supabase 匿名 key |
| `VITE_AUTH_USER_ID` | `local-dev-user` | `oss` 模式的用户 id |
| `VITE_CDN_BASE` | `/` | CDN 构建的资源前缀。**会使旧构建恢复失效**，见上文 |
| `VITE_COOKIE_DOMAIN` | 未设（仅本主机） | 在子域之间共享认证和语言 cookie 的父域 |
| `VITE_APP_ENTRY_PATH` | `/app`（platform）/ `/`（oss） | SPA 入口（登录和匿名跳转）挂载位置；独立子域设为 `/` |
| `VITE_PLATFORM_URL` | `/account` | 账户、套餐、集成链接的平台控制台地址。分主机部署用绝对源，**结尾不带斜杠** |
| `VITE_CONTACT_EMAILS` | 未设（不显示联系方式） | 支持邮箱，逗号分隔；第一个用于规格对话框的“联系支持” |
| `VITE_SUPPORT_CONTACT_ENABLED` | 未设（关闭） | platform 模式下设 `true`，在账户菜单的帮助里加“联系支持”，指向门户的 `support/contact`；不设则只有文档链接 |
| `VITE_PRIVACY_URL` | 未设（无隐私链接） | 隐私政策地址；登录页和法律页链接到它，`/privacy` 跳转到它 |
| `VITE_SENTRY_DSN` | 未设（不收集错误） | 浏览器错误的 Sentry DSN（`lib/sentry.ts`），开发服务从不发送。版本号在运行时取自入口 chunk，不写死，所以网页没变的部署保持入口哈希 |
| `VITE_SENTRY_ENVIRONMENT` | Vite 模式 | Sentry 环境名 |
| `SENTRY_AUTH_TOKEN`、`SENTRY_ORG`、`SENTRY_PROJECT` | 未设（不传源码映射） | 只在构建时用，绝不加 `VITE_` 前缀。设了 `VITE_SENTRY_DSN` 的构建总带 debug ID，所以令牌不影响 bundle；有令牌时上传隐藏的源码映射并从产物删除，残留则构建失败（`scripts/vite-plugins/sentrySourcemaps.ts`），上传失败只警告。令牌放在构建环境里，不放 `.env` |
