<!-- Modified on 2026-11-17 for local study distribution; display names and nonessential project links adjusted. See MODIFICATIONS.md. -->
# 桌面壳

包在网页应用外面的 Electron 壳，是一个**远程 URL 包装**：包里只有 Electron、`src/`、两个本地页面和一个入口 URL，不带网页 bundle，所以网页部署从不需要发布桌面版。两个本地页面是断网时也必须能用的：OSS 的服务器选择页和故障页。

> `desktop/` 的唯一说明。`CLAUDE.md` 通过 `@AGENTS.md` 引入；只改本文件。

## 为什么用 Electron 而不是 Tauri

两者都做过并测量过。macOS 上性能相当，取舍在于：Tauri 的包体和空闲内存明显更好，Electron 胜在引擎可控和壳的开发成本。

- **引擎可控在这里更重要。** 壳不带网页 bundle，用 Tauri 时渲染引擎就是用户系统自带的（macOS 的 WKWebView、Linux 的 WebKitGTK），而网页每周部署，无法与它们匹配版本。Electron 把一个 Chromium 放进包里，由我们决定何时升级。
- **窗口外观同理。** `-webkit-app-region` 是 Chromium 属性，整套约定建立在它上面（`web/` 里五处加 `titleBarStyle`）。Tauri 的 `data-tauri-drag-region` 会把壳专用标记放进所有浏览器用户都要下载的 `web/`，并把现在纯 CSS 的决定交回 JS。
- **壳用 JavaScript 写很便宜。** 约 2000 行 URL 分类和窗口策略，用 `node --test` 加 `electron` 替身就能测。

这是现阶段的选择。如果桌面版将来自带 bundle，上述理由大多不再成立，约 90 MB 的包体和空闲内存就会成为主要考虑。

## 命令

```bash
pnpm start                       # 从源码运行（oss 默认连 localhost:5173）
pnpm test                        # node:test，只测纯逻辑，不需要 Electron
pnpm run preview                 # 用尚未部署的网页构建来跑壳
pnpm run build                   # 输出未打包的构建到 dist/<edition>/，检查打包最快
pnpm run dist                    # 真正的安装包（macOS 为 dmg + zip）

DESKTOP_EDITION=saas \
DESKTOP_APP_ORIGIN=https://…  \
DESKTOP_PLATFORM_ORIGIN=https://… \
DESKTOP_PAIRING_ORIGIN=https://… pnpm run dist  # saas 包
```

**改动部署前，用 `pnpm run preview` 看效果。** 远程 URL 壳加载的是*线上*版本，窗口外观的判断反映的是已部署的 bundle，不是你面前的源码。它构建 `web/`、在本机回环地址提供并把 API 转发到运行中的后端，再启动壳。`--web-env <文件>` 按另一个环境构建前端，`--platform <源>` 运行 saas 版：

```bash
# 控制台要按生产的布局运行：在源的根路径，而不是 /account/ 下。
# 壳只按源分类，只能通过路径前缀访问的控制台它无法识别。
VITE_ACCOUNT_PREFIX= VITE_BASE=/ VITE_APP_URL=http://localhost:5399 \
VITE_PLATFORM_URL=http://localhost:5178 VITE_COOKIE_DOMAIN=localhost \
pnpm dev --port 5178 --strictPort          # 在控制台自己的 web/ 里

VITE_APP_ENTRY_PATH=/ VITE_PLATFORM_URL=http://localhost:5178 \
pnpm run preview -- --host localhost --web-env ../../web/.env \
  --platform http://localhost:5178 --backend http://127.0.0.1:8000
```

- 特意用 `--host localhost` 而不是回环 IP：cookie 不看端口，同主机名的控制台才能像生产的两个子域那样共享会话。
- 预览有自己的用户数据目录。与已安装的应用共用，会让*已安装的*应用误以为它的前端预留了窗口按钮区，而这正是预览要发现的问题。
- **凡是构建都写 `pnpm run`，不要只写 `pnpm`。** `pnpm <名字>` 只在 pnpm 没有同名命令时才执行脚本，而且失败是静默的：以前的 `pnpm pack` 会悄悄生成 **tarball**、留下旧产物并返回 0。
- **`postinstall` 那一行不能删。** Electron 42 去掉了自带的 postinstall，`require('electron')` 会在首次使用时才下载；`install-electron` 把下载放回安装阶段，失败就是安装失败。`pnpm-workspace.yaml` 的 `allowBuilds` 只列 `sharp`，也是因为 electron 和 electron-builder 都没有需要批准的构建脚本。

最低支持 macOS **12**（由 Electron 38 提高）。

## 两个版本，一份源码

| | `oss` | `saas` |
|---|---|---|
| 首次运行入口 | 服务器选择页 | 托管登录页，之后由平台决定去向 |
| 平台控制台 | 没有 | 共用应用窗口（见下） |
| 配置 | `config/default.json`（入库） | `config/build.json`（不入库） |
| 应用名 | `FinWorkbench OSS` | `FinWorkbench` |
| Bundle id | `ai.finworkbench.desktop.oss` | `ai.finworkbench.desktop` |
| URL scheme | `finworkbench-oss://` | `finworkbench://` |
| 远程控制助手标签 | `ai.finworkbench.desktop.oss.helper` | `ai.finworkbench.desktop.helper` |

- `src/config.js` 合并两份配置，`saas` 构建没有 `platformOrigin` 时拒绝启动，否则会直接打开应用并悄悄跳过引导。
- **壳从不判断用户是否需要引导。** SaaS 首次运行进入平台的*登录*页，由平台决定去应用还是引导流程。`reachedApp` 是每次安装的状态，只是省掉那次往返的捷径；拿它当账户状态会给老用户错误的首屏。之后每次登录也经过同一页：SaaS 版里，登出的窗口被送到那里而不是显示应用自己的登录；仍在应用页面完成的登录（如应用关闭时点开的邮件链接）也先去那里再进看板（`web/src/lib/hostedSignIn.ts`）。否则在用过的安装上登出再注册新账户会跳过引导。OSS 版始终用应用自己的登录。
- **两个版本可以并存，三个身份字符串都要不同。** 最关键的是名字：`getPath('userData')` 由 `app.getName()` 得出，同名就共用 `settings.json`，OSS 版会继承托管版记住的源；bundle id 不同并不能分开配置。scheme 也必须不同，否则系统只会选一个，托管版的登录链接可能打开指向 localhost 的构建。
- `src/config.js` 存放身份表，是*运行中的*应用唯一读取的来源，包括 `main.js` 的 `app.setName(config.appName)`；不调用它，Electron 会用打包的 `package.json` 名字，而不是 `CFBundleName`。`scripts/build.mjs` 存放打包的那一半，按版本改写 `electron-builder.yml`；入库的是 OSS 身份，所以不设 `DESKTOP_EDITION` 就构建自部署版。测试断言两张表一致。
- **`config/build.json` 是部署配置，不是源码。** 源在打包时从环境写入，构建 `oss` 时删除，避免把 saas 的源带进 OSS 包。
- **两个版本不共用输出目录**（`directories.output: dist/${EDITION}`）。只有产物文件名带版本标记；未打包的 `.app` 按 `productName` 命名，更新清单按通道命名（`latest-mac.yml`、`latest.yml`），后构建的会覆盖先构建的，签名检查和更新源清理也会作用到另一版的旧产物。
- 输出分开**不等于**可以同时构建：两者都写固定路径的 `config/build.json` 和 `.electron-builder.resolved.yml`，并发会生成名字正确、配置错误的产物。要先后构建。`scripts/make-release-index.mjs` 也只接收一个版本的输出目录，拒绝包含多个版本的父目录。

## 文件

| 文件 | 用途 |
|---|---|
| `src/index.js` | 打包后的入口：把加载时崩溃变成对话框，而不是静默退出 |
| `src/main.js` | 窗口、IPC，执行 `policy` 的决定；把菜单栏模块接到窗口上 |
| `src/pageFacts.js` | 窗口告诉页面的自身信息（`shell:window-facts`），以及加载完成后页面告诉壳的：窗口外观声明、是否到达应用 |
| `src/policy.js` | 壳的决定：入口 URL、导航归属。**纯函数**，不能写存储或打开任何东西 |
| `src/origins.js` | 什么算我们自己的：**只看源，不看路径** |
| `src/oauth.js` | 在系统浏览器完成的 OAuth（见下） |
| `src/deeplink.js` | `finworkbench://` scheme：应用关闭时点开的登录链接，以及浏览器交回的集成登录、安装和控制台页面 |
| `src/preload.js` | 渲染层的桥：版本、平台、`windowRole`、`capabilities`、`setTheme`、`openExternal`、`savePdf`、连接器 OAuth 三个方法、`getRemoteControl` / `enableRemoteControl` / `disableRemoteControl`、菜单栏（`setTrayItems`、`onTrayRefresh`、`openInMain`、`hideMenubar`）、通知、菜单命令和桌面设置 |
| `src/remoteControl.js` | 远程控制本机：助手的登录项、文件夹和配对前确认 |
| `src/remoteControlState.js` | 从 Mac 读取的远程控制状态：能否运行、展示给应用的状态、菜单行。**纯函数** |
| `src/sender.js` | IPC 来自哪个窗口；`appSenderWindow` 只接受应用自身主框架，`gatedIpc` 注册带检查的通道 |
| `src/platformTraits.js` | 菜单栏、通知、登录项和关闭行为用到的全部平台差异。**纯函数** |
| `src/glance.js` | 菜单栏功能的根：组合窗口、图标、通知和提醒，回应菜单栏页面的 IPC |
| `src/menubar.js` | 菜单栏窗口：macOS 和 Windows 的面板，Linux 的 Market Glance 窗口，及其导航策略 |
| `src/tray.js` | 菜单栏图标和旁边的文字：各平台布局、轮换和刷新定时器 |
| `src/trayMenu.js` | 图标菜单。**纯函数** |
| `src/panelGeometry.js` | 按图标位置和屏幕计算面板位置。**纯函数** |
| `src/desktopSettings.js` | 桌面设置的结构、校验、合并和各平台支持情况。**纯函数** |
| `src/desktopSettingsService.js` | 生效中的设置：应用并广播补丁、`onChange`、IPC |
| `src/commands.js` | 菜单命令：主窗口页面声明了哪些、据此启用菜单、投递命令 |
| `src/attention.js` | Dock 角标和菜单、Windows 覆盖圆点和跳转列表 |
| `src/shortcut.js` | 切换面板的全局快捷键 |
| `src/lifecycle.js` | 退出，以及关闭最后一个用户窗口意味着什么 |
| `src/loginItem.js` | 登录时启动、本次是否由登录触发、Linux 自启动项 |
| `src/pdf.js` | 把调用窗口渲染成 PDF 让用户选位置；页面可设的选项有白名单 |
| `src/downloads.js` | 给下载一个可见的结果，因为无边框窗口没有下载栏 |
| `src/notify.js` | 文件落地时 Dock 弹跳；线程通知是否发送、点击去哪里 |
| `src/outage.js` | 网络无应答时代替空白窗口的页面 |
| `src/updater.js` | 自动更新，只在确有更新源时启用 |
| `src/probe.js` | “有没有东西应答”，选择页和故障页共用 |
| `src/store.js` | 一个小 JSON 文件：`serverUrl`、`reachedApp`、`appChrome`、`platformChrome`、`theme`、`updateNotifiedVersion`、`desktop`（`notifications`、`menubar`、`panel`、`openAtLogin`、`shortcut`、`keepRunningInTray`）、`trayNoticeShown` |
| `setup/` | OSS 服务器选择页，有自己的窗口和预加载 |
| `outage/` | 故障页，本地文件，所以总能渲染 |
| `test/` | 对纯逻辑的 `node:test`，带 `electron` 替身 |

## 窗口外观

隐藏标题栏后，窗口顶部交给了页面。只有页面接手才安全：两个 SPA 都为 macOS 窗口按钮预留 38px 的拖动区；没有预留的页面，按钮会压在页面标题上，**而且**整个窗口没有可拖动区域，根本移不动。

- **每个 SPA 在 `index.html` 里声明，不在 bundle 里**（`#window-drag`，由同一文档根据桥加上的 `desktop-mac` 类显示）。因为它要在每个路由都成立（以前放在侧栏，登出的窗口没有预留，下次启动就变回普通标题栏），也要在 bundle 加载失败时成立。有侧栏的地方另放一块 38px 的占位，让标题从按钮下方开始。
- **bundle 起来后拖动区会变宽。** 各 SPA 的 `styles/chrome.css` 在 `html.desktop-mac` 下把框架变成标题栏：侧栏占位本身可拖，`[data-chrome~="drag"]` 标记标题行，`.chrome-drag-strip` 给没有标题的列一条 38px 的带子。交互元素和文档声明 `no-drag`，否则拖动区会吞掉鼠标。**Playwright 测不了这些**：它的鼠标事件是合成的，到不了判定 `-webkit-app-region` 的地方。改动后要亲手拖动窗口检查。
- **外观靠特性检测，不靠假设。** 每次加载后，壳读取页面声明 `<meta name="finworkbench-window-chrome" content="reserves">`（`pageFacts.js` 的 `CHROME_DECLARATION`），记在 `appChrome`，建窗口时使用。用声明而不用测量，因为预留区只在壳说标题栏已隐藏之后才绘制。
  - 没有 meta 只有在服务器真正提供了页面（2xx）时才算“否”；错误页不记录。状态属于文档，所以 SPA 启动时的 `replaceState` 不影响它。加载失败没有状态：Chromium 的错误页提交在失败的 URL 上，否则会沿用它替换的那一页的 200。
  - `titleBarStyle` 在创建时固定，所以答案变化要到下次启动才生效，不会重建可能正在流式输出的窗口。
- 与桥的规则相同：**检测特性，从不检测版本**。壳更新慢、网页持续部署；打包的壳配较旧的网页只会更朴素，不会坏。
- 控制台单独检测（`platformChrome`），因为它是另一个应用。**默认与主窗口共用**，和浏览器里“用量与套餐”是同标签链接一样。唯一例外是无标题栏的主窗口要显示没有预留区的页面，这时才给它一个标准标题栏的独立窗口。
- `classify()` 负责路由：从控制台窗口导航到应用返回 `app-window`；从主窗口到控制台，只在上述例外时返回 `platform-window`；其余是 `allow`。`will-navigate` 的交接会关掉留下的窗口，`setWindowOpenHandler` 不会，因为打开它的页面还在用。
- 对我们自己源的 `window.open` 或 `target=_blank` 走 `classifyWindowOpen`，送到浏览器：壳不保留弹窗，而在当前窗口加载会顶掉正在输出的轮次。例外是控制台与应用共用主窗口时，控制台打开应用（用量页的线程链接）在主窗口加载。

## OAuth

Google 拒绝在内嵌 webview 里做 OAuth（`disallowed_useragent`，伪装 UA 也没用），所以授权 URL 必须在真实浏览器打开，授权码经回环监听器返回。壳**通用地**处理，两个 SPA 都不知情：拦截授权导航，把 `redirect_to` 换成 `http://127.0.0.1:<端口>/callback`，收到码后让发起的窗口去它原本要求的 `redirect_to`，并附上码。

三点不能动：

- **换取令牌在渲染层进行，绝不在主进程。** PKCE verifier 在渲染层的 cookie 里从不离开，这也是回环跳转安全的原因：监听该端口的别的程序拿到码也用不了。
- **端口由系统分配**（回环上 `listen(0)`，符合 RFC 8252 §7.3）。登录的 `redirect_to` 仍要匹配 Supabase 的 Redirect URLs 白名单，所以必须写端口通配 `http://127.0.0.1:*/callback`。**这个通配比端口更宽**：Supabase 的 glob 只在 `.` 和 `/` 处停止，所以它也匹配 `http://127.0.0.1:x@capture/callback`，真实主机是 `capture`；搜索域或 `hosts` 条目可以让它指向任何地址。不要依赖白名单或 Supabase 对回环地址的特殊处理，真正起作用的绑定是 PKCE verifier。连接器的授权服务器按模式匹配回环；本部署的后端接受 1024 及以上的任意回环端口（`sanitize_loopback_redirect`）。
- **拦截是间接的。** `setWindowOpenHandler` 返回 `deny`，`window.open` 得到 `null`，SPA 走“弹窗被拦”的退路，在同一标签导航到授权 URL，再由 `will-navigate` 接住。SPA 若去掉这条退路，登录会在这里坏掉，网页端不会报错。

`begin()` 拒绝 `redirect_to` 不是我们自己源的流程，否则构造的授权 URL 能把窗口带到任何地方，还带着用户刚授权的码。

## 通过 scheme 进来的链接

注册的 scheme 承载四类链接，在选择窗口之前就区分：

- **其他所有链接**：到主窗口当前源的 `/callback`，带完整查询串，即登录链接或邮箱确认，常在应用关闭时点开。路由固定，除查询串外不读链接的任何内容。
- **`<scheme>://integrations/login/<name>/callback`**：控制台在应用里发起、由系统浏览器完成的集成登录。变成控制台源上的同一路径，只带 `code`、`state`、`error`、`error_description`；参数重复或名字不符合 `^[a-z][a-z0-9-]{0,31}$` 时整条拒绝。
  - 回到发起它的页面：通过 `openExternal` 送用户去浏览器的那个窗口，前提是它仍显示控制台，最小化则恢复。不要用 focus 或 blur 判断，应用与浏览器之间每次切换都会触发。没有这样的窗口时，按控制台导航的去向处理，并在加载前决定，因为 `navigate` 不经过 `will-navigate`。
  - 没有控制台的版本忽略它，不把提供方的码交给 `/callback`。页面通过 `capabilities` 里的 `integration-login` 检测。
- **`<scheme>://integrations/install/<name>/callback`**：集成安装，处理与登录相同，只带 `team`、`team_name`、`error`，绝不到 `/callback`。检测名 `integration-install`。
- **`<scheme>://console/<page>?…`**：要求重新显示某个控制台页面。控制台曾把用户送到系统浏览器里的第三方页面，那边回到浏览器中没有会话的控制台页面，由它把查询串交回来。
  - 主机读作 `console` 的链接（不论大小写或带端口）都在这里处理，不能准确打开的直接丢弃，绝不到 `/callback`。
  - 路径必须正好是 `CONSOLE_PAGES` 的键（目前只有 `/desktop/return`，带 `to`、`outcome`、`session_id`），URL 用这个键拼在控制台源上，从不用链接里的路径。多余参数丢弃；参数重复，或值不符合 `^[A-Za-z0-9_-]{1,255}$`，整条拒绝。
  - 落点与集成返回相同：送用户出去且仍显示控制台的窗口，其次任何显示控制台的窗口，再次是控制台导航的去向，恢复并置前。没有控制台的版本忽略它，警告里不写链接内容。检测名 `console-return`。

后三类只有带控制台的版本才声明，要么全有要么全无（有控制台时主进程回答 `consoleReturns: true`；OSS 版为 false，列表为空）。

由链接启动的应用只打开该链接的窗口：`attach` 在打开入口之前投递排队的链接，否则入口会盖住它，或在同一个控制台窗口上加载登录页。

## 网络无应答时

远程 URL 壳加载失败就是空白窗口，这是这种架构特有的故障，所以有专门的页面。两条路径会到这里，第二条容易漏：

- 主框架的 `did-fail-load`：传输失败。
- `did-navigate` 且状态 ≥ 500。**边缘返回的 502 是成功加载了一个错误正文**，不会触发 `did-fail-load`。

低于 500 的归应用处理：404 是路由，401 是登录。

页面区分四种情况，因为建议不同：`offline`（本机没网）、`captive-portal`（wifi 要登录）、`unreachable`（连不上）、`server-error`（应答了但出错）。有应答的服务器绝不报成用户断网。

- **`net.isOnline()` 分不清前三种。** `false` 可信，`true` 不确定，酒店或机场的认证页正好返回 true。所以看似在线却连不上时，`captive.js` 探测 `http://cp.cloudflare.com/generate_204`，不是 204 就判为认证页。**用明文是有意的**：认证页只能拦截明文，HTTPS 下与主机宕机无法区分。只有正面证据才这样判断；目标是回环或局域网时跳过探测，自部署用户不会产生外部请求。
- `ERR_NETWORK_CHANGED (-21)` 先静默重试一次，因为切换接入点或开启 VPN 就是这个表现。只有 `did-finish-load` 才重置这次机会，否则会在断网时反复刷新。
- 之后按逐渐拉长的间隔重试并自行恢复；每次先探测，避免闪出加载画面又弹回。`online` 事件会立即触发重试。
- **只覆盖加载时的失败。** 应用运行中断网不会到这里，由 SPA 自己处理；因为一次请求失败就用全屏故障页替换运行中的应用更糟。所以“轮次中途断网”是 `web/` 的问题。
- 它的控件能触达主进程，所以不暴露给远程页面：`preload.js` 只在 `location.protocol === 'file:'` 时提供 `finworkbenchOutage`，主进程也会独立核对窗口确实在显示该页。

## 远程控制本机（预览功能）

mac 包可以带 `finworkbench-helper`（`../helper` 的 Rust 程序），让 Agent 把这台 Mac 当作 SSH 计算机使用。它作为 SMAppService agent 运行，不论应用是否打开，launchd 都会保持它；应用从不直接与它通信。两者共用文件夹 `~/Library/Application Support/<应用名>/helper`：应用写 `pairing` 请求配对，读 `state` 看状态。应用对进程本身只做登录项的注册和注销。

- **打包**：`scripts/build.mjs` 只在 mac 构建里加入 `Contents/MacOS/finworkbench-helper` 和按版本生成的 plist（`scripts/launch-agent.mjs`，位于 `Contents/Library/LaunchAgents/<label>.plist`），通过 `scripts/helper-bundle.mjs` 写的 `mac:` 块。没有构建助手时照常打包，远程控制显示为不支持；`DESKTOP_REQUIRE_HELPER=1` 改为报错。plist 设为 `Interactive`，否则 launchd 会限制 Agent 命令的 CPU 和 IO。
- **签名**：`scripts/sign-mac.mjs` 先签助手，再让 electron-builder 签其余部分并跳过助手。先签，因为 codesign 拒绝封装 `Contents/MacOS` 里有未签名代码的包；单独签，因为 electron-builder 会给嵌套程序加 JIT 权限，而助手接受网络登录且不用 JIT，应使用空权限集（`resources/entitlements.helper.plist`）。只有带助手的构建才设置这个签名器。
- **启用**：检查 URL 形状（https，或回环上的 http，且正好是配对脚本路径），再用原生对话框写明主机和 macOS 账户，默认按钮为取消。saas 版先拒绝 `pairingOrigin`（`DESKTOP_PAIRING_ORIGIN`，部署的 API 主机）以外的服务器，防止应用里的脚本把 Mac 配到别处；OSS 版接受任意主机，因为服务器可能经隧道或 Docker 主机名访问。
  - 已配对的 Mac 只在确认后才替换，因为同一 macOS 账户上可能有另一个 FinWorkbench 账户在用。
  - `state` 写着 `supersedes=1` 的助手就地替换：用新密钥配对，新配对落地前保留旧的，然后用旧隧道的密钥登录网关一次，声明已被取代，让另一账户的计算机显示已迁移并提供重连。失败时旧配对不变，返回 `not_replaced`。
  - 其他助手先拆掉文件夹；不能完整拆除的保持原样运行。这个分支只服务没有 `supersedes` 的旧助手，等所有受支持的应用遇到的助手都有该标志后可以删除。
- **绝不停在一半**：只有已配对或正在系统设置里等待批准时，登录项才保持注册。被拒绝、没人接手或一直不结束的配对都会撤销：注销登录项并删除文件夹。
- **菜单**：已配对或助手登录项开启时，出现“远程控制”子菜单（暂停、恢复），轻量轮询刷新。
- **更新**：更新替换应用包时，launchd 仍运行旧助手，所以助手监视自己的可执行文件：发现被替换后，在没有命令、转发或配对时退出（最多等一小时），由 `KeepAlive` 启动新版。应用侧不用做事。
- **IPC** 只回应显示应用自身源的窗口，与连接器 OAuth 通道相同。

## 菜单栏和通知

壳比用户看到的多保留一个窗口：**菜单栏窗口**，即应用的 `/desktop/menubar` 页面，`windowRole` 为 `menubar`。到达过应用之后（SaaS 看 `reachedApp`，OSS 看是否有服务器）创建，直到退出；关闭只是隐藏，关掉图标也只去掉图标。睡眠或锁屏后在隐藏时重新加载，因为数据流可能已悄悄断开，期间也可能部署了新网页。

**页面主动联系后才能显示。** 早于菜单栏功能的网页构建会在这个地址返回整个应用，所以只有页面调用过某个菜单栏方法（挂载时会发送图标文字，不论是否登录）才打开面板，此前由主窗口代替。自行跳走、或 30 秒内没有联系的页面会被卸载，等主窗口下次到达应用时再试。

它有两个职责：图标打开的面板，以及**唯一发送通知的页面**。它始终持有用户的数据流，所以所有窗口都关了，运行完成仍能通知；主窗口从不通知。页面提出请求（`notify`、`clearNotifications`、`setAttention`、`setTrayItems`）；壳按桌面设置过滤，扣下主窗口正在看的线程的通知（`watching`），画角标，并负责点击，因为点击要唤起页面够不到的窗口。通知的 `id` 就是线程 id，所以后台运行的静默“运行中”会被结果原地替换；被扣下的通知也会撤掉它本应替换的那条。

- 这些方法只接受菜单栏窗口主框架、且显示应用自身源的调用（`sender.js` 的 `appSenderWindow`）：桥在每个窗口都一样，所以由窗口决定，不由消息决定。
- 面板里的链接变成主窗口的 `open`，由其页面就地执行，不重新加载正在输出的轮次；其他链接去浏览器。面板从不离开自己的页面。
- 保留默认的后台节流，并以 `paintWhenInitiallyHidden: false` 创建，页面因此从第一次加载起就能知道自己是否可见，隐藏时停止轮询行情。

**菜单命令**方向相反：“文件 › 新建线程”“前往 › 市场”等发送给主窗口页面（`onMenuCommand`），页面声明过（`setMenuCommands`）才启用，旧构建里显示为灰色。新文档重新声明。例外是 `open { path }`：页面不接时由壳自己加载路径。没有主窗口时所有命令可用，会打开一个窗口并等页面声明。

**桌面设置**（存储里的 `desktop`，结构和校验在 `desktopSettings.js`）在应用的设置页编辑，保存在壳里，因为由壳执行。逐字段读取，手改文件里的一个坏值只影响那个字段。改动立即生效并发给所有显示应用的窗口（`shell:desktop-settings`）。返回内容带 `support`（本平台能做什么，页面只提供可用的开关）和 `shortcutError`（快捷键注册失败时）。

- `menubar`：`enabled`；`items`（图标旁显示什么，按顺序：`{ kind: 'portfolio' }` 或行情 `{ symbol, kind: 'index' | 'stock' }`，指数写裸代码如 `GSPC`；去重，最多 8 个）；`style`（`rotate` 或 `side`）；`rotateSeconds`（2–30）；`show`（`change`、`price`、`both`）；`extendedHours`。
- `panel`：`sections`（`market`、`portfolio`、`watchlist`、`agent` 各一次，按显示顺序，各带 `visible`）；`tiles`（最多 4 个行情）；`watchlistId`（null 为默认列表）；`watchlistRows`（1–10）。

列表是修复而不是拒绝：坏的或重复的条目去掉，漏掉的分区放回原来的位置，越界的数字截断。补丁只有一层深，数组整体替换（`items`、`sections`、`tiles`）。

**图标旁的文字**：菜单栏页面把每项格式化为一行（`NVDA ▼5.60%`、`Port ▲0.42%`）并交给壳（`setTrayItems(items, { refreshMs })`）；壳按设置的 `menubar.style` 和 `menubar.rotateSeconds` 排版（`tray.js` 的 `layout`，纯函数），从不按页面发来的内容。

- macOS 上 `rotate` 是一个位置每 `rotateSeconds` 轮换，每帧补齐到最长一行并用等宽系统字体，宽度不变；`side` 是前三项，间隔两个空格；只有一行时静止。
- 轮换和刷新时钟（`shell:tray-refresh`，每 `refreshMs`，限制在 10 秒到 10 分钟，有文字且图标可见时）都在壳里，因为隐藏页面的定时器会被限制到每分钟一次。带来新文字的刷新保留当前位置和定时器。
- 图标隐藏或退出时两个定时器都停。`menubar.items` 为空时只有图标，不管页面发什么；设置变化立即重排或清除。

**图标菜单**（macOS 和 Windows 右键；Linux 唯一的菜单）：打开 FinWorkbench；“在菜单栏中”和各项，带勾，点击移除；“多于一项时”（轮换、并排）；“面板分区”（各一个复选框，切换 `visible`）；自定义…（主窗口 `open-settings`）；退出。每次点击和页面补丁走同一条路径，所有窗口都会收到。macOS 和 Windows 每次点击时生成；Linux 在设置或文字变化时重建。

**关闭**（`lifecycle.js`）：有了隐藏窗口，`window-all-closed` 不再触发，改由每个用户窗口的 `closed` 决定（`afterUserWindowClosed`，按 `traits.lastWindowClosed`）。用户窗口包括应用、账户窗口、服务器选择页，以及 Linux 上的 Market Glance。`activate` 和 `second-instance` 查找用户窗口，不是所有窗口，否则点 Dock 会什么也不打开。

- 退出在关窗口之前先做标记（包括 macOS 上 Squirrel 安装路径，它在 `before-quit` 之前就关窗口），菜单栏窗口才能关闭。
- 标记不是承诺：页面的 `beforeunload` 仍可取消退出（有未保存编辑时），壳从用户窗口的 `will-prevent-unload` 得知，随即撤销标记并重建菜单栏窗口。
- 图标、快捷键、登录回调服务和更新定时器只在 `will-quit` 里清理，都用 `onWillQuit` 注册。菜单栏页面永远不能阻止退出。

**面板**宽 380，高度随页面（`enablePreferredSizeMode`、`preferred-size-changed`），从 260 到屏幕高度减边距，增长时重新对齐图标；超出后页面在内部滚动，不画滚动条。计算在 `panelGeometry.js` 的 `panelSize` 和 `panelPosition`。macOS 上是不激活应用的面板：用户原来的应用仍在最前，Esc 能到达面板，点别处触发 `blur` 隐藏。

壳对每个通知决定和点击记一行 `[notify]`（种类、线程 id 前 8 位、已显示或原因，绝不记标题或正文），菜单栏页面每次加载记一行 `[menubar]` 和状态。

平台差异在 `platformTraits.js` 的 `traits()`。各模块接收这个对象，不直接读 `process.platform`，测试才能传入别的平台。macOS 和 Windows 以外都按 Linux 处理。

| | macOS | Windows | Linux |
|---|---|---|---|
| 图标 | 模板图；点击在下方打开面板，右键出菜单 | 应用自身颜色；点击在旁边打开面板（任务栏在哪边都行），右键出菜单 | 只有菜单（文字、打开 Market Glance…、打开、菜单设置、退出），因为 AppIndicator 不报告点击；Market Glance 是普通窗口里的同一页面 |
| 菜单栏文字 | 图标旁：等宽补齐后轮换，或前三项并排 | 悬停提示：应用名加逐行内容，127 字符以内 | 菜单顶部的禁用项 |
| 通知 | 按 id 替换，有副标题，打开 / 标为已读 | 按 id 替换，副标题并入正文，打开 / 标为已读；AppUserModelID 就是 bundle id，由安装器的快捷方式携带 | 标题、正文和点击；不能替换，所以不显示运行开始 |
| 角标 | Dock 角标；Dock 菜单有新建线程、Market Glance 和最多五个线程 | 任务栏覆盖圆点；跳转列表“新建线程”（`--command=new-thread`，从启动参数和 `second-instance` 读取） | `setBadgeCount`，看桌面环境是否支持 |
| 关闭最后一个窗口 | 继续运行 | 图标开启且 `keepRunningInTray` 时留在托盘（提示用户一次），否则退出 | 退出 |
| 登录时启动 | 登录项；由登录启动时不开窗口 | Run 键加 `--hidden` | XDG 自启动项加 `--hidden`，有 AppImage 时指向它 |
| 全局快捷键 | 切换面板 | 切换面板 | 仅 X11；Wayland 不允许应用在窗口外抓键 |

由登录启动时只出现菜单栏，且只在它确实存在时：到达过应用，并且在 Windows 和 Linux 上图标已开启，否则用户找不到应用。开发运行不注册登录项，否则注册的是 Electron 自己的程序。

托盘图标入库在 `resources/`（`tray*.png`、`trayTemplate*.png`），运行时加载；`pnpm run tray-icons` 从标志重新生成；`electron-builder.yml` 只打包该目录里的这些文件。

## 更新

构建从两处之一得知去哪里找更新，只需要一处：

- `app-update.yml`：构建时有 `publish` 目标，由 electron-builder 写入包内。这是正常路径。
- 桌面配置里的 `updateFeed`，会覆盖前者。

规则：

- `electron-builder.yml` 写 `publish: null`，因为更新源是部署配置：通过 `DESKTOP_UPDATE_FEED` 传入，`scripts/build.mjs` 只为那次构建改写。**有更新源，electron-builder 才会生成更新清单**；没有清单的构建能正常安装但永远不更新，所以设了更新源却没有清单时构建直接失败。
- **清单按更新通道命名，通道取自版本的预发布标记**（`appInfo.channel`）：`0.2.0` 写 `latest-mac.yml`，`0.2.0-rc.1` 写 `rc-mac.yml`。检查和发布流程都要推导同一个名字，不能匹配 `latest*`。
- 分发有两半：GitHub release 供人下载，更新源主机是已安装应用唯一读取的地方。只发布一边等于没更新，且没有提示。
- 上游的公开流程构建未签名、无更新源的 OSS 版，不需要任何凭证；正式发布来自持有证书和更新源密钥的独立流水线，它使用本目录但不放在这里。`scripts/` 两边共用，不要因为这里没有调用就当成死代码。
- **两个版本不能共用更新源。** 清单名只含通道，后发布的会覆盖先发布的，自部署版会把自己更新成托管版。各用各的根目录；`electron-builder.yml` 的 `extraMetadata.name` 同理，因为 electron-updater 按包名命名下载缓存。
- macOS 应用更新需要 Developer ID 签名，Squirrel.Mac 会比对运行中版本的签名，Team ID 不同就拒绝。所以未签名的安装永远不能更新成签名版，以后更换签名主体会让已有安装全部无法更新。
- **签名和公证是两个开关，发布两者都要。** 证书让 `codesign --verify` 通过；公证票据才是 Gatekeeper 首次启动时要的。入库的是 `identity: null` 和 `notarize: false`，保证没有凭证的人也能运行 `dist`；凭证齐了由 `scripts/build.mjs` 替换：`CSC_LINK` 或 `CSC_NAME` 的证书，以及一套完整的 notarytool 认证（Apple ID 加应用专用密码、App Store Connect API key、或钥匙串配置）。不完整等于没有，否则会打包二十分钟后在提交时失败。
- `CSC_NAME` 写证书名，**不带** `Developer ID Application:` 前缀（`security find-identity` 打印的是带前缀的整串），否则解包 Electron 之后才报错：

```bash
CSC_NAME="Your Company (TEAMID)" pnpm run dist
```

- `codesign --verify` 对没公证过的包也会通过，所以公证过的构建还要过 `xcrun stapler validate`。
- **磁盘映像也要过同样两关。** electron-builder 先公证 `.app` 再制作 DMG，映像本身从未提交，而 Gatekeeper 会单独检查它。`dmg.sign: true` 解决签名（默认关闭），`scripts/build.mjs` 在之后提交并装订每个映像。自动更新读的是 `.zip`，所以只有首次下载会受影响，容易漏掉。
- 检查映像要用 `-t open --context context:primary-signature`，不是 `-t exec`，否则结论没有意义。

## 约定

- **按源分类，不按路径。** `/account` 之类的路径只在开发时才代表控制台，生产环境是不同的源。
- **窗口背景必须等于 `--color-bg-page`。** 实时缩放时框架和绘制之间的缝隙无法消除，只能同色，所以页面通过 `setTheme` 下发主题。`tokens.css` 的 `--background` 变了，`src/theme.js` 也要改。
- **桥检测特性，从不检测版本**，新网页构建绝不能要求新壳。没有方法可检测的行为，用 `capabilities` 里的一个词表示。
- **任何认证相关的东西都不暴露给页面。** 登录由壳驱动。
- **沙箱化的预加载不能 require 任意文件**，只能用少数 Electron 内置模块；在那里抛错会让整个桥静默消失。所以版本号由主进程提供。
- **窗口告诉页面的信息向主进程要，不放在命令行。** 预加载的 `shell:window-facts`（同步 IPC）按发送者的 WebContents 回答（`pageFacts.js` 的 `recordWindowFacts`）：版本、边框、scheme、控制台返回。`additionalArguments` 属于渲染进程，页面可能落在别的窗口启动的进程里；0.3.0 及以前的壳因此误报为 `native`，标志画到了窗口按钮下面。`index.html` 把版本 `0.0.0` 当作这种情况。
- **打包资源放 `resources/`，不放 `build/`**：根目录 `.gitignore` 的 Python `build/` 规则会静默忽略它。

## 状态

- macOS 已端到端构建和验证，包括故障页、更新路径、签名和公证（用 `stapler validate` 和 `spctl` 核对）。
- Windows 和 Linux 的目标已声明，能构建，但没有签名（Windows 首次运行会有 SmartScreen 警告），也没有人工试用过。它们的菜单栏、通知和菜单命令只由纯函数测试覆盖。
- 两个版本各有自己的更新源并能自动更新。早于更新源的安装没有 `app-update.yml`，需要手动更新一次。
- 以上来自上游的发布记录，本仓库没有重新验证桌面版。
