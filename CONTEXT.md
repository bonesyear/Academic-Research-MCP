# CONTEXT — routing decision core ＋ HTTP transport 术语表

领域词汇（routing.5）。架构词汇（module/interface/depth/seam/adapter/leverage/locality）见 codebase-design。

## Routing decision core（C1+C2，ADR-0001）

- **plan**：`academic_route` 产出的确定性检索计划（intent/subgoals/primary/fallbacks/avoid/预算/stop_conditions）。不是证据；最终答案须来自真实后端返回。
- **plan_id**：plan_core 规范化 JSON 的 sha256 前 16 位（`plan_` 前缀）。内容哈希，确定性；同 plan_id 在 128 项 LRU 内未被淘汰时重注册不清零预算，被淘汰后该 plan_id 失效（不会静默重新放行）。通过七道 pre-dispatch 门禁后的 `unconfigured` / `restart_required` 返回同样消耗 `max_calls` 调用预算（D9 后兜底）。
- **primary / fallback / avoid**：计划允许的主后端 / 备选后端（需 route_reason）/ 禁用后端。
- **max_backends**：distinct 后端预算（独立）。**max_calls**：总调用预算（server 绑定，独立）。两道预算各有 error code。
- **guard / verdict**：七道 pre-dispatch 检查（ROUTE_REQUIRED / ROUTE_PLAN_INVALID / ROUTE_BACKEND_FORBIDDEN / ROUTE_BACKEND_NOT_IN_PLAN / ROUTE_FALLBACK_REASON_REQUIRED / ROUTE_BUDGET_EXCEEDED / ROUTE_CALL_BUDGET_EXCEEDED）。verdict 是纯 domain 判定。
- **route_decision module**（深化后的纯核，`servers/route_decision.py`）：`decide(plan_id, entry, backend, route_reason) → (Verdict, entry')`。七检查＋预算 transition，零 MCP/gateway/I/O 依赖。
- **Verdict**：frozen dataclass `allowed/code/message/extra/touch`。**touch**＝plan 已定位（g2 通过）；shell 据此刷新 LRU，即使 g3-g7 拒绝（保原 move_to_end 语义）。
- **entry / entry'**：registry 值 `{plan, used_backends:set, used_calls:int}`。pass→新 dict（set 并集）；g3-g7 拒绝→原 entry（零预算）；g1/g2→None。
- **registry**：bounded in-memory LRU（OrderedDict，MAX_REGISTERED_PLANS=128）。eviction/restart 使 plan_id 失效。shell 拥有；纯核不碰。
- **shell**：`_guard_check` 薄 adapter——lookup＋decide＋touch＋MCP error adapter＋写 entry'＋dispatch。副作用-only。

## HTTP transport（C3，ADR-0002）

- **HTTP transport module**（深化后的深模块，`servers/academic_http.py`）：两个入口 `fetch(url) → bytes` / `fetch_json(url) → dict|list`。retry／deadline／typed error／redaction／identity 全藏在后面。只依赖 stdlib——import 它不拉 MCP/gateway。
- **backend adapter**：13 个 Python 后端（arxiv/core/crossref/datacite/europepmc/openaire/openalex/opencitations/pubmed/semantic-scholar/serper/tavily/unpaywall，共 56 tool）。只拥有 URL 构造＋payload 投影＋domain 校验；**不再拥有任何通用 HTTP policy**（OpenAIRE 的 OAuth refresh-token 轮换/缓存/候选回退属上游令牌生命周期策略，不在传输层）。发布物不再有 Node 运行时前提。
- **HttpError**：typed transport failure，`RuntimeError` 子类（既有 except 不破）。携带 `status`（HTTP 码，网络错误为 None）／`url`（已 redact）／`retryable`。
- **RetryPolicy**：frozen 值对象 `attempts=3 / backoff_base=2.0 / deadline`。`DEFAULT_RETRY` 为默认；429 与 5xx 可重试，其余 HTTP 码立即失败。GET/HEAD/OPTIONS 默认重试；其余方法默认不重试，须显式声明 `idempotent=True`（eutils、Semantic Scholar 的 POST 以及 Serper/Tavily 查询 POST 如此）。注意分层口径：Serper 的 `idempotent=True` 由 `test_serper_payloads` 的 5xx 重试用例钉住（传输层有界重试 transient 429/5xx，且受单次调用 deadline 封顶）；`STOP_CONDITIONS` 里「Never auto-retry metered web services」是给模型的循环检索纪律（不要失败后无限换词重打付费源），两者不在同一层，本轮不改 Serper/Tavily 传输重试行为。
- **deadline**：整次调用（所有 attempt ＋ 所有 sleep）的墙钟预算，默认 `0.75 × ACADEMIC_GATEWAY_CALL_TIMEOUT`（部署值 300 → 225s）。单次 attempt 超时取 `min(per_attempt_cap, remaining)`；deadline 耗尽即停，**后端不会活过网关自己的 dispatch**。
- **redaction**：transport 统一负责，两条可达不变量——A）我们发出去的凭据绝不在错误里存活（哪怕裸出现在正文）；B）凭据形状的 `name=value` / `"name":"value"` 回显即使我们没发过也被 scrub。正文里一个陌生的裸 token 无法被任何 transport 识别为秘密。
- **contact identity**：`CONTACT_EMAIL` 解析序 `ACADEMIC_CONTACT_EMAIL → UNPAYWALL_EMAIL → OPENALEX_DEFAULT_EMAIL → ""`；有值才拼 `mailto:` 进 User-Agent。取代各后端自带的硬编码默认邮箱。
- **failure envelope**：`_respond` 的 HTTP 失败出口 `{error, status, url, retryable}`；OpenAlex 7 tool 额外带 `source:"openalex"`。非 HTTP 错误（校验/配置缺失）仍只有 `{error}`，不伪造 status。

## 发布与凭据（publish axis，ADR-0003 / ADR-0004）

- **宿主 / host**：运行 MCP 客户端的应用（Qoder、Claude Desktop、Cursor、Cline 等）。发布版**客户端无关**：不依赖任何宿主私有 UI/授权协议。
- **凭据 / credential**：两类语义不同的东西，不可混为一谈——**key/token**（鉴权，缺失则源不可用或降速）与 **contact email**（身份/礼貌池，非鉴权；unpaywall 例外，它是必填请求参数）。
- **零凭据包 / zero-credential package**：不含发布者任何 key/token/email、也不含运行期 token 缓存的发布物。
- **匿名子集 / anonymous subset**：无需用户填任何凭据即可返回真实数据的**工具**集合（ADR-0020：粒度是工具，不是后端）。源级别 13 个源中 10 个至少有一个匿名工具，但这个数字不等于匿名工具数。
- **部分匿名 / partially anonymous**：后端无需凭据即可返回真实数据，但**仅限其工具子集**。tavily 是唯一实例：keyless 只覆盖 search 与 extract，crawl/map/research 返回 404 `unsupported_endpoint`。可用性因此必须标注到工具级，否则规划器会把注定失败的工具排进零凭据用户的计划。
- **未配置 / unconfigured**：后端因缺少**必填**凭据而不可用的状态。与**上游失败**（upstream failure）是两回事：前者是本地配置问题、可自助修复，后者是远端问题。两者都必须对 Agent 可见，不得伪装成零结果。
- **引导载体 / setup surface**：把「各源申请入口」与「凭据录入」交给用户的界面形态。MCP stdio 协议无弹窗原语，载体必须自带或借宿主能力。
- **凭据存储 / credential store**：用户本机存放自填凭据的位置与格式——`~/.academic-research/credentials.json`（0600），与安装目录分离（ADR-0017）。