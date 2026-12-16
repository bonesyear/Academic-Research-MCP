# 上游节流收进 transport，adapter 只声明速率要求

`academic_http.py` 增加 per-host 最小请求间距与 429 退避；backend adapter 只声明自己需要的速率（NCBI 匿名 334ms / 带 key 100ms；Semantic Scholar 匿名 5s / 带 key 2s）。排队等待计入既有 deadline。

## 为什么

限速与重试、deadline、redaction 一样属于 HTTP policy，应集中在同一 locality（ADR-0002 的核心价值）。散到 13 个 adapter 会重演 C3 消除的重复，且同一主机被多个 adapter 打时无法协调。

被动 429 退避不够：NCBI 明确会封违规客户端，Semantic Scholar 的匿名 5s 间距是上游要求，先撞墙再恢复会显著拖慢真实检索。

## 后果

- transport 从纯 per-call 变为持有进程级状态。子进程拓扑（ADR-0010）下进程级即后端级，无需跨进程协调。
- 既有 36 个 transport 契约/属性测试需扩充，不得削弱既有断言。
- PubMed 原 Node 实现的 FIFO 队列上限 100、抖动退避 `min(1000×2^n, 30000)±25%`、60s 总时限，与 transport 的 225s deadline 需要显式对齐——排队时间必须算进 deadline，否则后端会活过网关自己的 dispatch。

## 2026-12-13 落地与显式对齐

- **速率归属**：`HOST_RATES` 是唯一持有者（NCBI 匿名 0.334s / 带 `NCBI_API_KEY` 0.100s；Semantic Scholar 匿名 5.0s / 带 `SEMANTIC_SCHOLAR_API_KEY` 2.0s），import 期按 env 解析。adapter 的唯一旋钮是 `min_interval=`，且取 `max(表, 声明)`——**只能收紧，不能放松**。
- **未列出的主机间隔为 0**：闸门整段跳过，因此 GET characterization 对照零差异（实测 33 个 characterization 未改动且全绿）。
- **并发**：`threading.Lock` 下先预留再等待，并发调用拿到互不相同的槽位，不会同时醒来打破间距。
- **抖动退避已对齐**：NCBI 条目带 `backoff_cap=30.0` + `jitter=0.25`，即 `min(base^n, 30s) ± 25%`；`Retry-After` 仍优先于它。未列出的主机退避逐字不变（`[1, 2]` / `[1, 3, 9, 27]`）。
- **FIFO 上限 100 无对应物**：transport 不缓冲请求，调用方原地等待，队列深度即并发调用数，不存在 Node 那种待处理队列的内存上限。
- **60s 总时限被 deadline 吸收**：排队等待计入 deadline；`wait ≥ 剩余 deadline` 时直接抛 typed `HttpError`（`status=None`，`retryable=True`，不发任何请求），整次调用仍 ≤ `0.75 × ACADEMIC_GATEWAY_CALL_TIMEOUT`（部署 225s）。这条比 Node 的 60s 宽松，但**不违反任何上游限速**——间距由闸门保证，与总时长无关。
- **未做**：FIFO 公平性排序（预留即 FIFO）与 Node 60s 硬上限均未移植，理由如上。