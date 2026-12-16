# 可用性标注到工具级（部分匿名）

可用性清单必须标注到**工具**而不是后端。live 核实发现 tavily 是**部分匿名**的：keyless 模式下 `/search` 与 `/extract` 返回 200 真实数据，而 `/crawl`、`/map`、`/research` 一律返回 404 `unsupported_endpoint`（"Keyless Tavily currently supports Search and Extract only"）。按后端级标注会把 `tavily_crawl` 判为「零凭据可用」，规划器随即把它排进零凭据用户的计划，调用时却必然失败。

这条修订了 ADR-0004 与规格 D3 的后端级粒度：ADR-0004 的「匿名子集」概念仍然成立，但**它不是后端的布尔属性**。availability 的最细粒度是「工具 × 凭据状态」，而后端级只能作为「该后端至少有一个匿名工具」的汇总。

## 备选方案

- **保持后端级，把 tavily 整体标为需 key**：零凭据用户失去 tavily_search 与 tavily_extract 两项真实能力。
- **保持后端级，把 tavily 整体标为匿名**：零凭据用户拿到注定失败的 crawl/map/research 计划。

两者都是用一个布尔表达一个非布尔事实，所以选工具级。

## 后果

- `academic_credentials.availability` 的返回形状从 `{backend: state}` 变为 `{tool: state}`，网关与 setup 页两个消费者都要按工具读。
- 「匿名子集 10/13」的说法在源级别仍然成立，但**不再等价于「零凭据可用工具数」**；规格 A4 与 L2 的判据要改成按工具计数。
- tavily 的 keyless 信封带 `next_actions`（`agentic_payment` / `signup` / `bonus_credits`）：零凭据用户可能在上游被推去注册或付费。setup 页与 Skill 文案要把「tavily 无 key 时的覆盖范围只有 search/extract」写明，不让用户以为配了 key 才有 tavily。
- 移植时 tavily 5 个工具中只有 2 个进匿名子集，`tavily_research` 拆分出的 submit/poll 两个新工具**都属于需 key 一侧**。
