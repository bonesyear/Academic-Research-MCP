# 计划附可用性清单，dispatch 期兜底；plan_id 保持纯内容哈希

`academic_route` 输出额外携带后端可用性清单（已启用 / 未启用 + 申请入口），但 subgoal 分配与 `plan_core` 不变；dispatch 期对未配置后端仍返回结构化「未配置」错误作为兜底。

## 为什么

零凭据安装后只有 10/13 源可用（ADR-0004），而规划器会照样把 core / serper / unpaywall 排进计划。三个选项里：

- **规划器直接排除未配置源**被否决：`plan_id` 是 `plan_core` 规范化 JSON 的 sha256 前 16 位，让可用性进入 `plan_core` 会使同一问题在不同用户配置下产出不同计划，per-plan_id 预算语义与可复现性都要重写。
- **仅执行期报错**被否决：Agent 要浪费一次调用才发现，且 fallback 可能同样未配置。

选定方案让规划器保持纯确定性，同时把可用性作为**独立信息**交给 Agent 审查，并保留 dispatch 兜底。

## 后果

- 依赖 Agent 自觉读取可用性字段——需要在 Skill 与网关 instructions 里明确要求。
- 「未配置」成为与「上游失败」并列的新状态类别，两者都不得伪装成零结果。