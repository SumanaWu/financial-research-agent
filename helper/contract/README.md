# 桌面应用和连接助手之间的文件

两边靠助手文件夹里的三个文件沟通，这里是每个文件的真实样例：

| 文件 | 谁写 | 内容 |
| --- | --- | --- |
| `pairing` | 应用 | 请求配对 |
| `state`、`state-failed` | 助手 | 当前状态、失败时的状态 |
| `machine` | 助手 | 生成密钥的那台 Mac 的硬件 UUID，应用核对后才相信 `state` |

`helper/src/tests.rs` 和 `desktop/test/remote-control.test.js` 都读这些样例，任何一边改格式，另一边的测试就会失败。
