# tavily research 拆为 submit + poll 两个工具

`tavily_research` 的长任务语义拆成两个工具：submit 提交并返回 `request_id`，poll 查询结果。工具总数 37 → 38。

## 为什么

原实现是异步长任务：轮询退避 2s→10s（×1.5），`pro/auto` 超时 15 分钟、`mini` 5 分钟。而 transport deadline 是 225s（`0.75 × ACADEMIC_GATEWAY_CALL_TIMEOUT`），宿主 tool timeout 也只有 360s——单工具长阻塞根本装不进现有架构。

为 research 单独放宽 deadline 会打破 ADR-0002 的「后端不会活过网关自己的 dispatch」不变式，且宿主 360s 上限仍会截断 15 分钟任务，实际照样失败。本轮不移植则与 ADR-0007「37 工具全留」冲突。

拆分后每次调用都短，符合 deadline 架构，也是 MCP 异步任务的惯用形状；契约变更已由 ADR-0007 授权。

## 待核实

原实现在收到 400 `research_stream_required` 时会回退到 SSE 流（30s headers / 300s idle 超时）。submit+poll 是否足以覆盖该分支，需在实现期用真实上游核实；若确实必须流式，需单独界定范围。