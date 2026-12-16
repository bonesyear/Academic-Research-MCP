# 深传输扩展支持 POST，重试改为按幂等声明

`academic_http.py` 的 `fetch` / `fetch_json` 增加 method 与 body；`RetryPolicy` 不再假设全部请求幂等，改为只对声明幂等的请求重试，POST 默认不重试除非显式标记。

## 为什么

移植 6 个 Node 后端（ADR-0006）撞上硬阻塞：现传输是 GET-only，而清单核出 7 类非 GET 调用——serper 2 工具全 POST；tavily 5 工具全 POST（`research` 另有异步轮询与 SSE 回退）；semantic-scholar 的 batch 与 recommendations 为 POST；pubmed 在查询串 >2000 字符或 efetch >200 ids 时自动切 form-urlencoded POST。

让各 adapter 自己写 POST 会把 HTTP policy 散回 7 个 adapter，正是 ADR-0002 刚消除的重复；砍掉这些能力则与"37 工具全留"（ADR-0007）冲突。

## 后果

- ADR-0002 的"全部请求为 GET，重试幂等安全"不变式必须修订。
- 已验收的 36 个 transport 契约/属性测试需要扩充，不能削弱既有断言。
- tavily `research` 的异步轮询与 SSE 回退是否纳入本轮，需单独界定。