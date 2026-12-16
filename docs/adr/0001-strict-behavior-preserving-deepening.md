# ADR-0001 — routing decision core 严格保行为深化

- 状态：Accepted（2026-12-08）
- 范围：routing.5（C1+C2+C6）。冻结基线 routing.4 不动。

## Context

`_guard_check`（83 行）把七道 policy predicate、mutable 记账、LRU touch、MCP CallToolResult 构造焊死；`_register_plan` 与 `_guard_check` 就地改同一 `self.plans`。anti-bypass 不变量隐含在 mutation 顺序里，不可作为 property 测试。in-repo 测试为 0。

## Decision

抽出纯核 `servers/route_decision.py`：`decide(plan_id, entry, backend, route_reason) → (Verdict, entry')`，七检查＋预算 transition 全归核内，零 MCP/gateway/I/O 依赖。`_guard_check` 瘦成 shell adapter（lookup＋touch＋MCP adapter＋写 entry'＋dispatch）。`_register_plan`/`call_tool`/`_route_error`/`ROUTE_ENFORCE` 不变。stdlib unittest，characterization-first。

**严格保行为**：本轮只做结构深化，不改任何语义。下列怪癖**有意保留**，未来评审不得擅自"修"，须先 reopen 本 ADR：

| 保留语义 | 锚点（routing.4） |
|---|---|
| 被拒（g3-g7）仍刷新 LRU | `_guard_check` move_to_end 在 g1+g2 后 |
| record-before-dispatch（上游失败仍占预算） | used.add / used_calls+1 在 dispatch 前 |
| 拒绝零预算 | g3-g7 在记账前返回 |
| re-register 不清零 | `_register_plan` 仅 move_to_end |
| eviction/restart 失效 | popitem(last=False) |
| guard magic 默认 max_backends=2 / max_calls=3 | `plan.get(...,2)/(...,3)` |
| ROUTE_ENFORCE 导入期冻结 | 模块常量 |
| 预算 per-plan_id 而非 per-question | `_plan_id` 内容哈希 |

## Deferred（独立 ADR / 候选，本轮不做）

- C4：guard magic 默认对齐 planner；route whitelist 从 schema 派生。
- C6 policy：per-plan_id 预算扩张面是否收紧（改述问题→新 plan_id→全新 max_calls）。
- LRU-on-rejection 是否改为"拒绝不 touch"。
- C3：OpenAlex retry 收敛到 academic_common。
- C5：planner 死代码（_has_chinese）/静态表（_query_strategy）/预算 locality。

## Consequences

- anti-bypass 不变量成为可执行 properties：33 测试全绿（20 characterization 钉死现行为＋13 reducer/state-machine）。
- 纯核 seam 证实：import route_decision 不拉 MCP/gateway；测试断言 domain Verdict/entry'，无需 13-spec gateway、无需解析 CallToolResult。
- 任何 policy 改动须 reopen 本 ADR 并单独验收，不得混入结构重构。