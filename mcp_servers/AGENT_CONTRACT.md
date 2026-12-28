# 行情 MCP 工具的约定

Agent 只能从工具说明（docstring）了解这些工具，它写的代码又直接使用返回值，所以两者都是约定。本文适用于 `price_data`、`options`、`fundamentals`、`macro`、`sec_data`、`market_checks` 和 `yf_*`；`x_api` 例外，用自己的写法。

> `src/tools/` 和 `src/ptc_agent/agent/tools/` 里**直接调用的工具不适用本文**：它们返回给模型读的文字，不是给代码解析的 JSON。两者共同的写法见 `src/tools/AGENTS.md`。

## 成功时返回什么

```python
{
    "symbol": "0700.HK",           # 标准显示写法，键名固定为 symbol
    "interval": "1min",            # 工具有周期参数时才有
    "currency": "HKD",             # 价格的币种（ISO 4217），知道时才有
    "timezone": "Asia/Hong_Kong",  # 时间字符串的时区，知道时才有
    "count": 3,                    # data 里的总条数
    "data": [...],                 # 数据，键名永远是 data
    "source": "marketbridge-data", # 实际提供数据的来源
    # 之后可以带工具自己的字段（period、data_type 等）
}
```

- **`data` 是唯一的数据键**，不用 `rows`、`results`。可以是列表，或分节的字典（如三张报表），此时 `count` 是各节合计。
- **按时间从旧到新**，并在说明里写明。
- **时间**是交易所当地的 `YYYY-MM-DD` 或 `YYYY-MM-DD HH:MM:SS`。
- **价格用主币单位**（便士换成英镑）。
- **代码**经过 `market_protocol.symbology`，返回标准显示写法。`price_data` 返回能再次用来请求的写法（`AAPL`、`0700.HK`、`^GSPC`）。
- **周期**：`1min|5min|15min|30min|1hour|4hour|1day|1week|1month`。数据商的写法（`1m`、`1wk`、`daily`）可以作为输入，会被统一。
- 数据商原样的记录（FMP 的财务和宏观）可以保留在 `data` 里，说明里要写出关键字段，并注明字段名来自数据商。

三个标记，出现才写，没有就不写：

| 标记 | 含义 |
| --- | --- |
| `truncated: true` | 因页数或行数上限没取全。保留读者要的那一端，并在说明里写明丢了哪一端：价格和利率保留最新，日历保留最早。中途被数据商拒绝算失败，不算截断 |
| `incomplete: true` | 请求的时间段里缺了某些交易日，不是上限造成的 |
| `fallback_from: "<来源>"` | 首选来源**出错**后由下一个顶上。顶上的也没有数据时返回 `upstream_error`，因为空的成功会被理解为“没有可报告的” |

## 出错时返回什么

```python
{"error": "<代码>", "detail": "<给人看的说明>", ...上下文}
```

`error` 只能是 `invalid_argument | unsupported_interval | not_found | auth_failed | rate_limited | upstream_error | client_unavailable`。异常原文不能放进 `error`。用 `_envelope.py` 的 `make_response`、`make_error`、`normalize_interval`，不要手写。

## 输出结构

每个工具的返回类型是 `_schemas.py` 里 `output_model()` 的子类，随 `tools/list` 发布为 `outputSchema`；校验故意宽松，多出的字段不会让工具失败。

- 根是 `type: "object"`、`additionalProperties: true`，旁边用 `anyOf` 列出成功和失败各自的必有键。根上不能直接写 `anyOf`，返回类型也不能写 Python 联合类型。
- 用 `envelope_schema(data_shape, frame=, echo=)`；`data` 只描述到容器一级（`RECORDS`、`RECORDS_BY_KEY`、`OBJECT`、`OBJECTS_BY_KEY`、`ANY`）。
- 必有键必须对那一类的**每个**返回都成立，否则新版客户端会判失败。

返回类型不是提示词，不受下面的锁约束。

## 说明怎么写

三段，按顺序，合计不超过约 800 字符：

```
<1–2 行：做什么、什么时候用>
<0–2 行：硬限制，如代码写法、周期、上限>

Args:
    symbol: Ticker — US "AAPL", HK "0700.HK", A-share "600519.SH".
    interval: One of 1min|5min|15min|30min|1hour|4hour|1day.

Returns:
    dict: {symbol, interval, currency, timezone, count, data, source}.
    data: list of {date, open, high, low, close, volume}, ascending (oldest
    first); date is exchange-local "YYYY-MM-DD[ HH:MM:SS]"; prices in
    `currency` major units. On error: {error: <code>, detail}.
```

- 必须有 `Returns:`，第一行以 `dict:` 或 `list[dict]:` 开头，生成的包装函数才有真实的返回类型（`src/ptc_agent/core/tool_generator.py`）。
- 排序、时间格式、币种和错误形式都写在 `Returns:` 里，只有这一段会被保留。
- 不写 `Example:`、`Note:`，它们会截断 `Returns:`。

## 改了要做什么

措辞也是约定的一部分，由测试锁定。**不要顺手润色**；不是有意改的，就恢复原文。有意修改时，把重新生成的文件和改动一起提交：

| 改了什么 | 运行 |
| --- | --- |
| 说明或签名（含 `src/tools/market_data/tool.py`） | `uv run python scripts/utils/update_agent_docstring_lock.py` |
| `price_data`、`fundamentals`、`macro`、`options` 的工具清单 | `uv run python scripts/utils/export_market_data_tools.py`（写入 `mcp_servers/contract/market_data.tools.json`，供用别的实现提供同一组工具的部署使用） |
