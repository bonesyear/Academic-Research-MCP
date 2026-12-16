# tavily research 只做 submit+poll，不移植 SSE 分支

`tavily_research` 拆成 submit 与 poll 两个工具，**不移植** `researchViaStream` SSE 分支，公开面因此是 38 个列出工具（tavily 5→6，serper 2，semantic-scholar 9，crossref 7，pubmed 9，arxiv 5）。

三条核实结论支撑这个决定：

1. **Node 版 `research()` 本身已是 submit+poll**（`build/index.js` 580-644）：POST 拿 `request_id`，轮询 `GET /research/{id}` 直到 `status==='completed'|'failed'`，轮询间隔 2s 起、×1.5 退避、10s 封顶，mini 300s / pro 900s 时限。拆分只是把已有的两段暴露成两个工具。
2. **SSE 分支无法拆分**：它只在 400 `research_stream_required` 时触发，走的是**没有 `request_id` 的单条长流**，最长 900s——既超过传输层 225s deadline，也超过宿主 360s 超时。要支持它只能加第三个「stream 工具」，而它与 submit+poll 不共享任何状态。
3. **无 key 时该分支不可达**：live 核实 keyless `/research` 返回 404 `unsupported_endpoint`，触发 400 的前提（`model` 档位要求流式）根本到不了。

## 备选方案

- **加第三个 stream 工具**：公开面 39 个工具，换来一条零凭据用户永远走不到、且超过宿主超时上限的路径。
- **不拆，保留单工具长调用**：单个 MCP 调用最长阻塞 900s，必超宿主 360s 超时；今天能跑只是因为没有 key 时直接 404。

## 后果

- submit 在收到 400 `research_stream_required` 时返回结构化错误（指明该 model 档位需流式、本工具不支持），不做隐式降级。
- 批次 6 需在 L2 加一条探针，记录上游是否曾对该错误码实际返回 400；若从未出现，此分支永久是死代码，规格里的「不支持」措辞可以更硬。
- tavily keyless 信封带 `next_actions`（`agentic_payment` / `signup` / `bonus_credits`）：零凭据用户可能在上游被推去注册或付费，setup 页与 Skill 文案需写明无 key 时 tavily 只有 search 与 extract。

## L2 探针记录（批次 6，2026-12-15）

环境无 `TAVILY_API_KEY`（凭据存储不存在、环境变量未设），因此 `/research` 在 keyless 下不可达。

- 6 个 tavily 工具（search / extract / crawl / map / research_submit / research_poll）**全部返回 HTTP 429 `ip_rate_limit_exceeded`**，`Retry-After: 600`，body 307 字节且无 `next_actions`。间隔 660s 与 1320s 各复测一轮，结果相同 —— 上游窗口远长于它自己声明的 600s。
- 限流发生在路由之前，所以本轮**既观察不到 keyless `/research` 的 404 `unsupported_endpoint`**（该结论的 live 证据来自批次 0，见上文第 3 条），**也观察不到 400 `research_stream_required`**。
- 结论：`research_stream_required` 分支**本轮没有真实上游证据**，按上文后果它仍是防御性分支；要拿到 400 的真实证据必须配 key 且 model 档位要求流式。
- 附带证据：keyless 可恢复信封路径**首次真实上游验证通过**——429 的 JSON 信封被解析成 `{error, error_code:"ip_rate_limit_exceeded", recoverable:true, retry_after_seconds:60, next_actions:[]}`。上游 body 的 `retry_after_seconds`(60) 与 `Retry-After` 头(600) 不一致，适配器透传 body 值（与 Node 一致）。
- 已知边界：传输层只保留错误正文前 400 字节，本轮 307 字节未触发；带 `next_actions` 的更长信封（如 `bonus_credits`）会降级成普通失败信封而不是解析失败。
