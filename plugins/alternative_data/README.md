# alternative-data

行情之外的两个来源：X 帖子搜索和网页抓取。

- **`x_api` 的 `env` 是故意留空的。** 令牌由调用方从保险箱读出，作为参数传入（`from vault import get; get("X_BEARER_TOKEN")`），这样每个用户用自己的。只有一个人用时，可以在 `mcp.json` 的 `env` 里加 `"X_BEARER_TOKEN": "${X_BEARER_TOKEN}"`，省略参数时就读它。
- **`scrape` 是我们自己的，不用 `scrapling mcp`。** 后者锁定 `mcp` 1.x，在 2.x 环境里启动不了；这里把 `scrapling` 当作库引入，两种版本都能跑。
