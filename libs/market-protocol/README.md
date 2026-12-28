# finworkbench-market-protocol

行情数据的共同约定：K 线、报价和序列的产出方与使用方，对“哪只证券、什么时间、什么价格、多新鲜”用同一套说法。它只定义约定，不联网，也不含任何数据商的客户端。

| 模块 | 内容 |
| --- | --- |
| `symbology` | 标准键 `代码.交易所`（如 `600519.XSHG`）、所属市场、指数族。`to_canonical` 识别常见写法（`600519.SS`、`^GSPC`、`I:SPX`、`EURUSD=X`），认不出就抛 `InvalidSymbol`；个别证券的例外写在包内的 `instruments.yaml` |
| `calendars` | 交易日历，按 `InstrumentRef.calendar_id` 取：开收盘、午休、提前收市、任意时刻的阶段、前后交易日 |
| `models` | `OhlcvBar`、`Quote`、`Series`、`Gap` 等。时间是 UTC 毫秒，K 线记在窗口开始；日线记在当地 00:00 |
| `series` | `build_series`：把数据商的行整理成按时间排序、每个时刻一根的序列；伦敦的便士换成英镑 |
| `intervals`、`enums` | 周期写法（`ohlcv-1m` ↔ `1m` ↔ `1min`）和枚举 |
| `freshness` | 实时、延迟的分界，`classify_lag` 判断属于哪一档 |
| `routing` | “哪个市场、哪种数据用哪个来源”的规则格式、排序和读取，坏掉的一格只跳过那一格 |

```python
import market_protocol
from market_protocol.calendars import get_calendar

ref = market_protocol.to_canonical("600519.SH")                # 键为 "600519.XSHG"
phase = get_calendar(ref.calendar_id).phase_at(some_datetime)  # MarketPhase.REGULAR 等
```

## 改动时注意

它是约定，交换数据的各方必须理解一致：

- **改 `instruments.yaml` 可能是破坏性改动**：把已有证券挪到别的交易所，它的键就变了。
- **没登记的代码保留它写出来的交易所**：`SBUX` 归到默认的 XNYS，`SBUX.XNAS` 留在 XNAS，同一只股票会有两个键。来源写法不一的证券要登记。
- **读别处传来的键用 `from_instrument_key`**，不认识的交易所会报错；`to_canonical` 会把它当成代码的一部分。
- **只有 `instrument_key` 能原样往返**，而且不带资产类别，需要时另外传。
- **枚举是封闭的**：读的一方先升级，写的一方才能写新值。改了线上格式升 `SCHEMA_VERSION`，路由文件加字段升 `RULESET_VERSION`。

需要 Python 3.11 以上。`make test-market-protocol` 用它自己的环境跑测试。
