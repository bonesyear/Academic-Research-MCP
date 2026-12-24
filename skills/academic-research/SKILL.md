---
name: academic-research
description: 当用户需要检索论文、作者、机构或期刊，追踪参考文献与被引文献，核验 DOI 元数据，查找数据集、预印本、合法开放全文，或进行多来源学术调研时使用。整合 OpenAlex、Semantic Scholar、PubMed、arXiv、CrossRef、CORE、Europe PMC、OpenAIRE、DataCite、Unpaywall、OpenCitations、Tavily 和 Serper。
---

# 学术研究工具箱

通过本插件提供的统一 MCP 工具完成学术检索，不要改用普通网页搜索替代可用的学术后端。

## 使用流程

0. 先规划：面对自然语言学术问题，默认先调用 `academic_route` 生成结构化检索计划（意图、子目标、主／备后端、查询策略、执行步骤、停止条件、证据要求）。仅当用户明确指定某个工具，或只是简单状态查询时，才跳过规划。`academic_route` 只做确定性规划，不发起任何上游检索，也不代替你判断论文相关性。
1. 审核计划：检查 `intent`、`subgoals`、`primary`／`fallbacks`、`avoid`、`max_backends`、`max_calls` 与 `stop_conditions` 是否覆盖用户的明确需求；多目标问题须确认每个子目标都有对应执行步骤。记录 `plan_id`，后续实际调用围绕该计划展开。`max_backends`（去重后端数）与 `max_calls`（总调用次数）均由服务端绑定，你不能自行设置，也不能通过重复规划同一 `plan_id` 清零。同时审阅计划附带的 `tool_availability`：它是**工具级**凭据状态（`ready`／`degraded`／`unconfigured`）并带 `apply_url`；`unconfigured` 的工具本轮不可用，不要排进执行步骤，如实说明缺哪个凭据、去哪里申请，并用计划内已配置的后端完成能完成的部分。
2. 解析真实工具：计划只给出后端 ID 与能力（如 `crossref / work_metadata`）。按当前 `list_tools` 的规范工具名、描述和 `inputSchema` 解析实际工具与参数，不硬编码短哈希工具名，不猜参数；不同宿主显示名可能不同，按能力和 schema 映射。
3. 主题发现：按学科优先选择 OpenAlex、Semantic Scholar、PubMed、arXiv、Europe PMC、CORE 或 OpenAIRE；数据集、软件和预印本可补充 DataCite。
4. 精确核验：已有题名或 DOI 时，用 CrossRef、DataCite 或 OpenAlex 核对题名、作者、年份、期刊和链接，避免只凭搜索摘要下结论。
5. 引文拓展：需要参考文献、被引文献或研究脉络时，使用 OpenCitations、Semantic Scholar 或 OpenAlex 的相应工具，并区分“参考文献”和“被引文献”；高引文／大载荷优先 OpenAlex 计数与 Semantic Scholar 分页，OpenCitations 仅作有界备用（`limit=5` 小分页），绝不拉取全量高引文列表（IncompleteRead／大载荷风险）。
6. 开放全文：优先用 Unpaywall、Europe PMC 或 CORE 查找合法开放版本；全文截断时必须说明，不能把摘要当作全文。Unpaywall 已充分回答 OA 状态时即停止；CORE 仅作有界备用（免费 API key），不为“多源更好看”追加。
7. 综合补充：Tavily、Serper 默认开启（`allow_paid_web=true`，二者均有免费额度），确需官方网页／当前政策时使用其一（不同时用两个 web 引擎）；免费额度受限流约束，不自动重试；核心学术事实仍应回到学术来源核验。如需排除可设 `allow_paid_web=false`。调用前确认 `tool_availability` 中该工具不是 `unconfigured`：Serper 需要 key；Tavily 的 `tavily_search`／`tavily_extract` 无 key 可用，其余 Tavily 工具需要 key。
8. 执行与停止：以计划的 `max_backends`（去重后端数）与 `max_calls`（总调用次数）为服务端绑定预算；默认先一个主引擎，只有真实失败、覆盖不足或明确交叉核验需求才加备用，且不得超过 `max_backends`。**优先批量查询**（一次 arXiv／DataCite／OpenAlex 检索取回多条，多 ID 用批量核验工具），不要对每条候选逐一调用详情接口 fan-out。数据集场景默认一次批量搜索＋最多三次必要详情核验，达到 `max_calls=4` 即停止并综合已有证据；DOI＋OA 标准路径两次（元数据＋Unpaywall）完成后即停止，不因“交叉核验看起来更好”追加第三源。证据满足问题必要条件、达到 `max_calls` 或 `stop_conditions` 即停止，不无目的 fan-out，也不重新规划扩大预算。
9. 状态与降级：工具失败、返回空结果或需要判断可用后端时，调用 `academic_status` 查看各后端状态；它把进程 `status` 与凭据 `credential_state` 分开报告，`ready` 只代表进程就绪——没有凭据的 `ready` 后端同样到不了上游 API。工具返回 `source: "academic_credentials"` 时那是配置状态，既不是上游失败也不是空结果：`status: "unconfigured"` 要如实报告缺失的凭据名、`apply_url` 与 `setup_command`，不重试、不悄悄换源；`status: "restart_required"` 表示凭据在网关启动后才写入，提示用户重启 MCP 连接器后生效。不要把单个后端故障或合法空结果解释为“没有相关研究”。

## plan_id 执行门禁

当宿主开启路由门禁（`ACADEMIC_ROUTE_ENFORCE=1`）时，网关对每个后端工具强制校验计划，未通过即拒绝、不发起任何上游调用：

- 先调用 `academic_route` 取得计划，记录返回的 `plan_id`。`academic_route` 与 `academic_status` 本身豁免门禁。
- 每个后端工具调用都必须携带该 `plan_id`（网关在转发上游前会剥离它，不会污染后端参数）。缺失→`ROUTE_REQUIRED`；伪造／已淘汰／重启后失效→`ROUTE_PLAN_INVALID`。
- 只能调用计划 `primary`／`fallbacks` 内的后端。命中 `avoid`→`ROUTE_BACKEND_FORBIDDEN`；不在计划内→`ROUTE_BACKEND_NOT_IN_PLAN`。
- 调用 `fallbacks` 后端必须附带非空 `route_reason`（失败降级、覆盖不足、交叉核验等真实原因），否则→`ROUTE_FALLBACK_REASON_REQUIRED`。
- 网关按**去重后端数**执行 `max_backends`；超出→`ROUTE_BUDGET_EXCEEDED`。
- 网关按**总调用次数**执行服务端绑定的 `max_calls`；超出→`ROUTE_CALL_BUDGET_EXCEEDED`。`max_calls` 由服务端按意图计算，不在 `academic_route` 输入参数中，你不能自行指定；同一 `plan_id` 重复注册只刷新 LRU，不会清零已用次数。真实上游尝试即使返回错误也占用一次预算；门禁自身拒绝不占预算。`max_backends` 与 `max_calls` 是两个独立预算，对应不同错误码。
- 收到 `ROUTE_CALL_BUDGET_EXCEEDED` 时**不得换 `plan_id`、重新规划扩大预算或改用宿主工具（WebFetch／Bash 等）绕过**；应基于已有证据完成回答并说明未完成项。其他门禁错误（无计划／计划失效／计划外／缺降级理由）不要伪造成功或换工具绕过，可回到 `academic_route` 重新规划或如实报告被拒原因。门禁拒绝不等于真实上游调用成功，也不代表上游故障。

## 计划与证据

- 计划不是证据：`academic_route` 的输出只是检索策略，最终回答必须来自真实工具返回，不得把规划成功写成检索成功。
- 记录 `plan_id` 与实际工具路线；在计划之外增加调用必须记录原因（失败降级、覆盖不足、交叉核验等）。
- 区分错误类型：规划参数错误、后端进程未就绪、上游错误、合法空结果、低相关性、脚本错误，分别如实说明，不混为一谈。
- 限流 web 服务（Tavily／Serper 免费额度）不自动重试；幂等免费查询重试须有限且有原因。

## 结果要求

- 保留论文题名、作者、年份、DOI 或可访问链接等核验信息，并注明主要数据来源与检索日期。
- 每条证据标明内容依据（元数据／摘要／正文）与相关性、不确定性；没有取全文时不得写“全文核验”。
- 检索结果为空时，先尝试缩短关键词、使用英文同义词或切换学科数据库，再报告结果。
- 涉及“最新”“目前”“最多”等时间或排序判断时，说明检索日期、排序字段和筛选条件；“最新”按日期排序，不以被引数替代，预印本与正式发表分开标注。
- DOI 规范化用于去重；PMID／PMCID、arXiv、DataCite、OpenAlex、S2 ID 分别保留；不同来源的引文计数与日期分别保留，不合并成虚假精确总数。
- 上游限流、权限或网络错误要如实指出具体后端；不要伪造论文、引文数量、DOI 或全文内容。
- 配置中的密钥和令牌属于用户私有信息，不得在回答、摘要或日志中展示；也不要让用户把 key 粘贴到对话里，引导他们运行 `setup_command` 打开本地一次性页面：裸链接先显示网关使用说明首页，点击「我已了解，进入凭据设置」或在链接后加 `&step=form` 进入凭据表单后再填写。
