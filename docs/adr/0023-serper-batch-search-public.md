# serper batch_google_search 纳入公开面（39 后端工具）

serper 包里隐藏的 `batch_google_search` **纳入公开面**，作为 `serper_batch_google_search`。公开面因此是 **39 个后端工具**（tavily 6 + serper 3 + semantic-scholar 9 + crossref 7 + pubmed 9 + arxiv 5），加 2 个网关工具 = **58 公开工具**。

已核实它真实存在：`build/index.js` 146-157 有 `CallToolRequestSchema` 的 handler case，但不在 `ListToolsRequestSchema` 里；它向与 `google_search` **相同的 `/search` 端点** POST 一个**裸 JSON 数组**（`google_search` 发的是对象）；空数组时客户端抛 "Batch search requires at least one query"。

## 备选方案

- **不纳入**（当时的推荐）：它是上游包未文档化的 handler，不在 `tools/list`，schema 不受版本约束，把未文档化契约变成公开承诺风险不对等。
- **纳入但标为实验性**：公开面出现一个「可能随时失效」的工具，Agent 无从判断该不该用。

## 预算口径

**算 1 次调用**，与既有批量工具一致——`max_calls` 从来是**工具调用预算**，不是上游请求预算：`semantic_scholar_batch_get_papers`、`pubmed_fetch_articles`、`pubmed_convert_ids` 今天都是一次调用内部扇出 N 个上游请求，各计 1 次。因此纳入它**不构成新的预算绕过口子**，只是把已有的口径应用到新工具上。

但为避免无界放大，**数组长度上限 10**。超过即返回结构化校验错误，不静默截断。serper 的 Node 版**完全没有速率限制、重试、退避或超时**，批次 3 的 per-host 节流会让这 10 个请求排队而非并发。

## 后果

- 上游若改动或移除该未文档化端点，`serper_batch_google_search` 会成为唯一失效的工具；L2 门禁需专门覆盖它，且它的失败不应连带影响 `serper_google_search`。
- 「1 次调用换 10 次检索」意味着 `max_calls` 对 serper 的约束力弱于对其他后端。若日后需要按上游请求数计费，那是 `route_decision.decide` 的签名变更（当前 `decide(plan_id, entry, backend, route_reason)` 不含 cost），属于 major 版本。
- 上限 10 是刻意选的界：足以覆盖「同一问题换几种措辞」的典型批量需求，又把单次调用的最坏放大倍数固定在 10。
