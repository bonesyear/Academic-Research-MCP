# ADR-0002 — 统一 HTTP transport 深模块（含三处有意行为变更）

- 状态：Accepted（2026-12-08）
- 范围：routing.5（C3）。冻结基线 routing.4 不动。
- 关系：**修正** ADR-0001 Deferred 里对 C3 的表述（"OpenAlex retry 收敛到 academic_common"）。

## Context

7 个 Python 后端各自拥有 HTTP policy：6 个走 `academic_common._request`（无重试、`TIMEOUT`/`EMAIL` 各自硬编码），OpenAlex 自带 `_api` 重试循环＋`_redact`＋mcp 2.x import shim。分歧是**分别成文的偶然产物**，不是有意的 policy 差异。

三个硬事实（证据取自 routing.4）：

1. **超时嵌套已经破了**：OpenAlex 最坏 `120s × 3 attempt ＋ 3s backoff ≈ 363s`，而部署的网关 `ACADEMIC_GATEWAY_CALL_TIMEOUT=300`（`kimi.plugin.json` L58）。后端可以活过网关自己的 dispatch。
2. **openaire 的降级判定耦合在错误字符串上**：`"HTTP 401" in message` 决定是否匿名重试。locality 缺陷——transport 改一个字，policy 就静默失效。
3. **OpenAlex 7 个 tool 里有 3 个静默吞错**：`search_authors`/`search_institutions`/`search_sources`（L110-111 / L116-117 / L122-123）不检查 `_api` 的 error，上游失败被投影成 `{"meta":{},"results":[]}`。Agent 看到"零结果"而非"失败"，于是**不会触发 fallback**——这是真 bug，不是风格问题。

**对 ADR-0001 表述的修正**：真实重复只有 ~4 行 vendor bootstrap。把 OpenAlex 的 retry  naive 地"收敛"进 `_request` 只是**搬运**复杂度，deletion test 不通过。真正 concentrate 复杂度的是抽出一个**深 transport**：小接口（2 入口）藏起 retry/deadline/typed error/redaction/identity，7 个 adapter 退化成只做 URL＋投影。

## Decision

新建 `servers/academic_http.py`（stdlib-only）：

- 接口只有 `fetch(url, *, headers, timeout, retry) → bytes` 与 `fetch_json(...) → dict|list`。list body 不被强转成 dict。**（2026-12-13 修订：入口仍只有这两个，但各增 keyword `method` / `body` / `idempotent` / `min_interval`，见 ADR-0009 与 ADR-0011。）**
- `HttpError(RuntimeError)` 携带 `status/url/retryable`；`url` 已 redact。子类化 RuntimeError 使既有 `except RuntimeError` 不破。
- `RetryPolicy` frozen 值对象：`attempts=3 / backoff_base=2.0 / deadline`。429＋5xx 可重试（尊重 `Retry-After`），其余立即失败。~~全 GET，幂等安全。~~ **（2026-12-13 修订：GET-only 不变式作废，重试改为按幂等声明——安全方法默认重试，POST 默认不重试除非显式 `idempotent=True`；`RetryPolicy` 不加字段，见 ADR-0009。）**
- **deadline 基于墙钟**，默认 `0.75 × ACADEMIC_GATEWAY_CALL_TIMEOUT`；单 attempt 超时 `min(cap, remaining)`；剩余不足即停。网关 `os.environ.copy()`（L146）已把 env 传给后端，**网关零改动**。
- redaction 归 transport，两条可达不变量见 CONTEXT.md。
- identity 由 `CONTACT_EMAIL` 解析序统一，取代硬编码默认邮箱。

`academic_common` 删掉 `_request`/`TIMEOUT`/`EMAIL`（已确认 `servers/` 外无消费者，不留 compat shim）；`_respond` 增加 `except HttpError` 分支。OpenAlex 删自有 bootstrap、mcp 2.x 死 shim（vendored mcp 1.28.0 无 `mcp.server.mcpserver`）、`_redact`；`_api` 变薄 adapter。

### 有意行为变更（**本轮不是严格保行为**，与 ADR-0001 相反）

| 变更 | 原行为锚点（routing.4） | 新行为 |
|---|---|---|
| 修 3 个吞错 tool | openalex L110-111/116-117/122-123 | 上游失败返回 envelope，不再伪装零结果 |
| 统一 7 个 OpenAlex 错误出口 | `get_work`/`get_author`/`get_entity` 直接 dump `{"error","url"}`；`search_works` 丢弃 url | 全部 `{source:"openalex",error,status,url,retryable}` |
| 6 个后端获得重试 | `_request` 无重试 | 429/5xx/网络错误重试 ≤3 次，受 deadline 约束 |
| 超时嵌套修复 | OpenAlex 最坏 ~363s > 网关 300s | 整次调用 ≤ deadline（部署 225s） |
| openaire 降级改 typed 判定 | `"HTTP 401" in message` | `exc.status in (401,403) or "Token expired" in str(exc)` |
| 错误 payload 增 3 键 | `_respond` 只回 `{"error"}` | HTTP 失败回 `{error,status,url,retryable}` |
| identity 去硬编码 | `OPENALEX_DEFAULT_EMAIL` 默认 `mcp-server@example.com`；unpaywall 自有 EMAIL | 统一 `CONTACT_EMAIL` 解析序；unpaywall 无 identity 则 fail-fast |
| OpenAlex User-Agent 变化 | 自有 UA 字符串 | transport 统一 UA（characterization **有意不钉** OpenAlex UA） |

### 保留语义（characterization 钉死，不得回归）

全部 URL 构造与 query 参数、全部成功 payload 投影与键集、`per_page`/`limit` 截断、CORE 缺 key 与 Europe PMC 非法 PMCID 的**逐字**错误 dict、OpenAlex `detail` 校验与 `entity_type` 纯字符串出口、Europe PMC 全文 XML 解析与截断、OpenCitations list 切片、openaire token 轮换/缓存/`chmod 0o600`/原子替换、openaire 无 token 时单次匿名调用、HTTP 500 **不**触发匿名降级、`"HTTP 404: <detail>"` / `"Network error: <reason>"` / `"Upstream returned a non-JSON response"` 逐字消息、detail 上限 400 字符。

ADR-0001 的 8 条 routing 怪癖（LRU-on-rejection、record-before-dispatch、拒绝零预算、re-register 不清零、eviction 失效、magic 默认、ROUTE_ENFORCE 导入期、per-plan_id 预算）**本轮完全未触碰**。

## Deferred（独立 ADR，本轮不做）

- 6 个 Node 后端（arxiv/crossref/pubmed/semantic_scholar/tavily/serper）的 HTTP 统一。
- C4：route whitelist 从 schema 派生＋guard magic 默认对齐 planner。
- C5：planner 死代码/静态表/预算 locality。
- ~~POST/非幂等请求的重试策略（当前全 GET，无需）。~~ **（2026-12-13 已做，见 ADR-0009。）**
- 正文里陌生裸 token 的识别（任何 transport 都做不到，见 redaction 不变量 B 的边界）。

## Consequences

- HTTP policy 有了单一 locality：改重试/超时/redaction 只动一个文件，7 个 adapter 不受影响。
- seam 可执行验证：subprocess 测试证明 import `academic_http` 不拉 `mcp`/gateway；deadline 与 redaction 成为 property 测试（300／200 trial，固定 seed）。
- 测试：113 全绿 = 33（C1+C2 guard/reducer，未动）＋ 33（HTTP characterization，refactor 前先绿）＋ 36（transport contract/property）＋ 11（17 tool payload contract）。
- 上游失败现在对 Agent 可见且带 `retryable`，fallback 决策不再被"零结果"误导。
- 任何进一步 policy 改动须 reopen 本 ADR；routing 语义改动须 reopen ADR-0001。

## 补录（reopen 后修订，2026-12-23）：OpenAIRE 候选回退

按用户反馈对第 47 行「openaire token 轮换/缓存」保留项做一次显式修订，其余保留项（缓存 JSON 格式、`chmod 0o600`、`os.replace` 原子替换、成功 payload 键集 `header`/`authentication`/`results`、无 token 时单次匿名调用且 `authentication` 为 `anonymous`、搜索 HTTP 500 不触发匿名降级、typed `HttpError` 判定）不变：

- 候选由单一 `_openaire_cached_refresh_token()` 改为去重有序列表「缓存 token → `OPENAIRE_REFRESH_TOKEN`」。仅 4xx（非 429）拒绝换票才继续下一个候选；超时/网络错误、429、5xx 停止尝试并返回空 token，不消耗其它候选的轮换。
- 换票失败导致匿名降级时，`authentication` 按内部原因细分为 `anonymous (refresh token rejected)` / `anonymous (token exchange unavailable)`（既有键名不变，mock `_openaire_token` 返回空串且无内部原因时仍为 `anonymous`）。
- 配置页保存**变更后的非空** `OPENAIRE_REFRESH_TOKEN` 后删除旧轮换缓存，避免旧缓存遮蔽用户刚填的 token（详见 ADR-0016/0017）。