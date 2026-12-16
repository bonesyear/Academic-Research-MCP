# 规格：academic-research MCP 公开发布（零凭据 + 自助配置）

日期：2026-12-09
工作副本：`academic-publish/academic-research`（R5 源码与宿主连接器均不动）
决策依据：ADR-0003 … ADR-0017；术语见 `CONTEXT.md`

---

## 1. 问题陈述

现在的 academic-research 只能由发布者本人使用。它把**发布者的凭据与运行期 token 缓存打进交付物**（`build_portable.py` 甚至在凭据缺失时直接构建失败），启动配置与凭据混在同一个 `config/mcp.servers.json` 里，且没有任何示例模板。陌生人拿到包会同时踩四个雷：

1. **拿到别人的凭据**——零凭据约束根本不成立。
2. **装不起来**——`command: "python3"` 实为 Kimi shim；`vendor/` 是 `cp312-win_amd64` 二进制，锁死 Windows x64 + CPython 3.12；6 个 Node 后端走 `npx -y`，在**调用时**联网。
3. **不知道去哪申请 key**——13 个源的凭据需求各不相同（2 个硬必填 key、1 个必填 email、6 个可选 key、1 个礼貌池 email、3 个完全零凭据），没有任何引导。
4. **缺凭据时的失败不可辨识**——core/unpaywall 走 `RuntimeError → {"error":…}` 文本，serper 在模块加载即 throw 导致子进程退出被标 `unavailable`。「未配置」与「上游失败」混为一谈，Agent 无法自助修复。

值得解决的理由：13 个源里有 10 个至少有一个匿名工具，公开发布的门槛远低于直觉；挡住发布的不是能力缺失，而是凭据与打包形态。**但匿名是工具级属性**（ADR-0020）：tavily 无 key 时只有 search 与 extract 可用，crawl/map/research 一律 404，所以「10/13 个源匿名」不等于「10/13 的能力匿名」。

---

## 2. 方案概述

发布物改为**标准 Python 包**，经 GitHub 开源 + Release 分发，客户端无关。安装后零凭据即可用匿名子集；需要凭据的源返回结构化「未配置」状态并附申请 URL，用户经一条命令唤起**临时本地 setup 页**填入自己的 key/email，凭据落**用户级目录**，与安装目录分离。

为消除 Node 运行时前提，6 个 Node 后端全部改写为 Python backend adapter，复用既有深传输；传输层相应扩展 POST 与上游节流。

### 2.1 接缝（seam）

优先复用已有接缝，本轮只新增一个：

| 接缝 | 状态 | 承载 |
|---|---|---|
| `academic_http.fetch / fetch_json` | **既有，扩展** | POST + 幂等声明 + per-host 节流。36 个契约/属性测试的靶心不变，只扩充 |
| `route_decision.decide` | **既有，不动** | 七道门禁纯核。新增「未配置」判定放在 shell 侧，不污染纯核 |
| backend adapter payload 投影 | **既有，扩容** | 17 → 56 个后端工具 |
| `academic_route` / `academic_status` 输出 | **既有，扩展** | 工具级可用性清单字段 |
| **`academic_credentials`** | **新增（本轮唯一新接缝）** | 凭据读写 + 可用性判定 + env 解析 |

`academic_credentials` 是深模块：接口小（`load` / `save` / `availability` / `resolve_env`），后面藏路径解析、0600 权限、原子写、脱敏、`CONTACT_EMAIL` 解析序、OpenAIRE 缓存迁移。

**它有两个真实消费者**——网关（计划标注 + dispatch 兜底）与 setup 页。两个消费者 = 真接缝，不是假设性抽象。setup 页因此做成**薄壳**：所有数据逻辑在 credential 接缝上测，页面本身只测安全边界。

### 2.2 工具面账目

- 现状：17 个 Python 工具 + 37 个 Node 工具 = 54 后端工具，加 `academic_route` / `academic_status` = **56 公开工具**。
- 发布版：17 + 39（`tavily_research` 拆 submit + poll 净增 1；serper 隐藏 `batch_google_search` 纳入净增 1）= **56 后端工具**，加 2 网关工具 = **58 公开工具**。
- 后端名与工具名保持不变（除 research 拆分），因此规划器改动面预计很小——它分配后端与子目标，不分配参数。

---

## 3. 用户故事

每条可独立验证。编号供 `to-tickets` 引用。

### A 安装与零凭据启动

- **A1** 用户在任意平台 `pip install` 本包后，无需 Node、无需 npx、无需 npm 缓存即可启动网关。
- **A2** 全新用户目录、零凭据文件存在时，网关**正常启动**并报告 13/13 后端进程 ready（现有 `load_backend_specs()` 缺名即 `RuntimeError` 的行为必须改掉）。
- **A3** 零凭据下 `academic_status` 明确区分「进程健康」与「凭据已配置」，不把 ready 说成可用。
- **A4** 零凭据下对**匿名工具**的真实调用返回真实数据。匿名是工具级属性（ADR-0020）：tavily 只算 search 与 extract 两个工具，crawl/map/research 归入需 key 一侧。
- **A5** 安装目录内不含任何凭据文件；`vendor/` 不再是运行时前提（可选离线加速）。
- **A6** 发布物含 LICENSE（Apache-2.0）与 NOTICE（列明上游归属）。
- **A7** 发布物含一份**不含真实凭据**的启动配置模板。

### B 引导与 setup 页

- **B1** 调用未配置源时，返回里带该源的**申请 URL**，用户在对话里直接看到（客户端无关的「弹出」）。
- **B2** 返回里带一条可复制的 setup 命令。
- **B3** 用户运行该命令后，浏览器打开一个只绑 `127.0.0.1` 的临时页面。
- **B4** 页面一页列齐 13 个源：名称、需要 key 还是 email 还是无需凭据、申请 URL、当前已配/未配状态。
- **B5** 页面明确提示「填 contact email 可解锁 unpaywall 并提升 crossref/pubmed 速率」。
- **B6** 页面披露该 email 会发送给哪些第三方源。
- **B7** 用户提交后凭据写入用户级存储，页面**不回显**已提交的 key。
- **B8** 填完即关服务；端口被占时**失败并提示**，不静默换端口。
- **B9** 无浏览器/无头环境下，用户可直接编辑用户级凭据文件完成配置（非浏览器路径）。
- **B10** 页面 URL 带一次性 token；缺 token 或 token 不符的提交被拒。

### C 凭据存储

- **C1** 用户自填凭据存 `~/.academic-research/credentials.json`，权限 0600。
- **C2** 启动配置（command/args/超时）留安装目录，**不含凭据**。
- **C3** 网关启动时读凭据并 overlay 到子进程 env；升级或重新 clone 安装目录**不丢凭据**。
- **C4** 写入是原子的（临时文件 + replace），不会因中断产生半截文件。
- **C5** OpenAIRE 运行期 token 缓存落用户级目录，且**能从零重建**（缓存缺失回落 env，两者皆无走匿名）。
- **C6** 统一 contact email 经既有解析序 `ACADEMIC_CONTACT_EMAIL → UNPAYWALL_EMAIL → OPENALEX_DEFAULT_EMAIL → ""` 供 unpaywall/crossref/pubmed 共用。
- **C7** 任何代码路径都**不得**恢复硬编码默认邮箱。
- **C8** 多个安装共享同一份用户凭据。

### D 未配置语义与计划可用性

- **D1** 「未配置」是与「上游失败」并列的独立状态类别，两者都不得伪装成零结果。
- **D2** 未配置返回是结构化的，含状态标识、缺哪个凭据、申请 URL。
- **D3** `academic_route` 输出附**工具级可用性清单**（每个工具已启用/未启用 + 申请入口）。粒度是工具不是后端，见 ADR-0020：tavily 无 key 时 search/extract 标可用、crawl/map/research 标未启用。
- **D4** 可用性清单**不进入 `plan_core`**：同一问题在任意配置下 `plan_id` 相同，per-plan_id 预算语义不变。
- **D5** subgoal 分配不因可用性改变（规划器不排除未配置源）。
- **D6** dispatch 期对未配置后端返回结构化错误作为兜底，**零上游请求**。
- **D7** 结果里明确标注哪些源未启用，避免用户把残缺证据当全量。
- **D8** Skill 与网关 instructions 明确要求 Agent 审查可用性清单。
- **D9** 既有七道门禁与两道预算原样保留，判定顺序与 error code 不变。

### E 传输层：POST 与节流

- **E1** `fetch` / `fetch_json` 支持 method 与 body，入口仍只有两个。
- **E2** 重试改为**按幂等声明**：POST 默认不重试，除非显式标记幂等。
- **E3** GET 的既有重试行为不变（429/5xx 可重试，其余立即失败，attempts=3，backoff_base=2.0）。
- **E4** transport 持 per-host 最小请求间距；adapter 只声明速率要求。
- **E5** NCBI 间距：匿名 334ms / 带 key 100ms。Semantic Scholar：匿名 5s / 带 key 2s。
- **E6** **排队等待计入 deadline**，后端不会活过网关自己的 dispatch。
- **E7** deadline 仍为 `0.75 × ACADEMIC_GATEWAY_CALL_TIMEOUT`（部署 300 → 225s）。
- **E8** 429 退避保留；PubMed 的抖动退避 `min(1000×2^n, 30000)±25%` 语义需显式对齐。
- **E9** redaction 两条不变量原样保留：A）我们发出去的凭据绝不在错误里存活；B）凭据形状的 `name=value` / `"name":"value"` 回显即使没发过也被 scrub。
- **E10** POST body 里的凭据同样受 A/B 覆盖（新增面，必须测）。
- **E11** `HttpError` 仍携带 `status` / `url`（已 redact）/ `retryable`。

### F 后端移植（39 个工具）

- **F1** arxiv 5 工具移植，含本地静态分类表（无网络）与 Atom 解析。
- **F2** crossref 7 工具移植，全 GET。
- **F3** pubmed 9 工具移植，含条件 POST。
- **F4** semantic-scholar 9 工具移植，含 2 处 POST。
- **F5** serper 2 工具移植，全 POST。
- **F6** tavily 5 工具移植为 6 个（research 拆 submit + poll），全 POST。
- **F7** 每个移植工具只拥有 URL 构造 + payload 投影 + domain 校验，**不拥有任何 HTTP policy**。
- **F8** 冷门参数被裁剪，但**能力不丢**；裁剪判据逐工具记录理由。
- **F9** 分页、字段投影、错误信封形状跨 13 个源统一。
- **F10** 上游怪癖按 §7.2 清单逐条保真并落测试。
- **F11** `.npm-cache/`（511 MB）与 npx 解析逻辑从发布物移除。
- **F12** 子进程拓扑不变：13 个后端仍各自独立进程，13/13 ready 健康模型保留。

### G 打包与分发

- **G1** 发布物是标准 Python 包（pyproject + 依赖声明），pip wheel 自动匹配平台。
- **G2** 发布流水线在**零凭据**下构建成功（现 `build_portable.py` 凭据缺失即失败，必须重写）。
- **G3** 发布物扫描零 key/token、零真实邮箱。
- **G4** 凭据文件只报 hash/size，内容绝不读取或展示。
- **G5** README 写清安装步骤、Python 版本要求、各源申请入口、setup 命令。
- **G6** manifest 的 `license` 从 `UNKNOWN` 改为 Apache-2.0，`platforms` 不再限 windows，`command` 不再是 `python3` shim。

### H 宿主采用

- **H1** 全新默认 Agent 会话、只给自然语言问题时，Agent 首个 MCP 调用是 `academic_route`。
- **H2** 采用结果按 **ADOPTED / GUARD_RECOVERED / BUDGET_LIMITED** 三类分别报告。
- **H3** Agent 跳过规划记 **ADOPTION_FAILURE**，不得重提示伪造成功。
- **H4** 预算耗尽时 Agent 停止并综合已有证据，不重规划扩预算、不经宿主工具绕过。

---

## 4. 已定决策

见 ADR-0003 … ADR-0017，不在此翻案。关键约束复述：

- **不进 Qoder 插件市场**：ZIP ≤ 20 MB 且根目录不许有包装文件夹，现包 129 MB。宿主原生收 key 能力（授权对话框 / `qoder/settings` 表单 / `app.openLink`）全是私有协议，与客户端无关冲突。
- **不指望协议级弹窗**：MCP elicitation 在 Qoder 文档无记载，`prompts/get` / `sampling/createMessage` 明确不支持。
- **精简只落参数与错误形状层**：工具层裁剪被否（样本仅 3 会话/9 调用，不足以证明工具无用）；后端层去重被否（毁掉多源交叉验证与 fallback 链）。
- **保持子进程形态**：每上游主机基本单进程，唯一重叠是 `api.unpaywall.org`（unpaywall 后端 + pubmed OA 回退），风险低。
- **plan_id 保持纯内容哈希**：可用性不进 `plan_core`。
- **Apache-2.0**：crossref/pubmed 上游即 Apache-2.0，移植复制处必须保留原声明与 NOTICE。

---

## 5. 测试决策

### 5.1 在哪些接缝测

- **`academic_http`**（既有接缝，扩充）：POST/幂等声明/per-host 节流/deadline 含排队/POST body 脱敏。既有 36 个 transport 契约测试与 33 个 http characterization **不得削弱**，只扩充。
- **`academic_credentials`**（新接缝，本轮主靶心）：load/save 原子性、0600、路径解析、`CONTACT_EMAIL` 解析序、`availability()` 对 13 个源的判定、零凭据不抛异常。**setup 页的数据逻辑全部在这里测**，不在页面层重复。
- **setup 页薄壳**：只测安全边界——回环绑定、一次性 token 校验、不回显、端口占用失败、填完即关。
- **backend adapter payload**（既有接缝扩容）：17 → 56 工具，含稀疏 payload 与上游怪癖。
- **`route_decision.decide`**：既有 33 个测试（`test_route_decision` 13 ＋ `test_guard_characterization` 20）**不动**（纯核不改）。
- **gateway shell**：未配置兜底判定、可用性清单不进 `plan_core`、`plan_id` 跨配置一致。

沿用 **stdlib unittest**，不引入 pytest。Python 用 3.12（系统 python 3.14 无法 import cp312 vendor 二进制）。

### 5.2 五层门禁（ADR-0015，全绿才发布）

| 层 | 口径 |
|---|---|
| **L1 单测** | transport POST/幂等/节流契约 + 56 工具 payload + 凭据存储 + 零凭据语义两态可分 |
| **L2 本地 live** | 真实上游，**按工具计数**：零配置下全部匿名工具成功（tavily 只算 search/extract）；配 email 后 unpaywall 加入；配齐 core/serper/tavily key 后 56 个后端工具全绿。`serper_batch_google_search` 单列——它依赖上游未文档化端点，失败不得连带 `serper_google_search` |
| **L3 陌生人安装演练** | 全新 venv + 全新用户目录，`pip install` → setup 页 → 填 key → 真实上游成功 |
| **L4 宿主采用** | 全新默认 Agent 会话、只给自然语言问题；三类分别报告 |
| **L5 凭据卫生** | 发布物零 key/token、零真实邮箱；凭据文件只报 hash/size |

**不得为了让某层通过而削弱真实预算或安全检查。**

### 5.3 「完成」长什么样

五层全绿 + 发布物在零凭据下构建成功 + 陌生人在干净环境里从零装到拿到真实数据。任一层失败即扣住发布物。

---

## 6. 明确不做

- **不进 Qoder 插件市场**，不做 Qoder 私有协议适配层（`qoder/settings`、`app.openLink`、授权对话框）。
- **不做跨平台真机验证**：macOS/Linux 只靠 pip wheel 平台匹配推定，不声称已实测。
- **不收进单进程**：子进程拓扑保留，进程启动开销与 13 入口打包不在本轮优化。
- **不砍后端、不砍工具能力**：13 源全留，39 工具能力全留。
- **不做主动多源执行器**：规划器仍只产出计划，执行由 Agent 负责。
- **不声称防恶意绕过**：门禁是防误用，不是防攻击者。
- **不恢复硬编码默认邮箱**，不在任何规则/patch/fixture/报告里复制凭据。
- **不动 R4/R5**：两棵基线树与宿主连接器均不改；R4 保持字节冻结。
- **不修 OBS-1 之外的规划器缺陷**：C4 白名单派生、C5 死代码、LRU-on-rejection、per-plan_id 预算收紧仍属各自 ADR。
- **不引入新依赖**做 setup 页（用 stdlib `http.server`）。

---

## 7. 补充说明

### 7.1 非 GET 调用清单（POST 扩展的驱动）

| 源 | 非 GET 调用 |
|---|---|
| serper | `POST google.serper.dev/search`（单条 + 批量）、`POST scrape.serper.dev` |
| tavily | `POST /search` `/extract` `/crawl` `/map` `/research`；research 另有 SSE 回退 |
| semantic-scholar | `POST /graph/v1/paper/batch`、`POST /recommendations/v1/papers` |
| pubmed | 查询串 >2000 字符时任意 eutil 切 form-urlencoded POST；efetch >200 ids 自动 POST |

crossref 与 arxiv 纯 GET。

### 7.2 上游怪癖保真清单（裸移植会静默丢失）

1. **PubMed GET→POST 切换**（2000 字符 / 200 ids）——移植成 GET-only 会静默失败。
2. **PubMed 200 OK 里的 XML `<ERROR>` 需重试**；HTML body → 判定为 rate-limited。
3. **PubMed FIFO 间距队列**（上限 100）+ 抖动退避 + 60s 总时限——NCBI 会封违规。
4. **Crossref `select=` 投影 + 强制含 DOI + 7 字段 works 列表**——payload 23.3 MB → 0.29 MB，裸全量取会爆。
5. **Crossref cursor 语义**：`sort=score` 注入、空页扣住 continuation token、published 类排序只能走 offset、400 rejection-type → reason 映射。
6. **Crossref ISSN 预校验**（否则上游 500 会被误读为宕机）+ journal works 走多 ISSN filter 扇出 + DOI resolver 解包。
7. **Crossref 文本管线**：JATS/MathML/HTML 实体解码 + 日期链遇首个 null 分量即停。
8. **Tavily keyless 模式** + `DEFAULT_PARAMETERS` env 覆盖 + 参数交互（country→topic、dates→丢弃 time_range、空值剥离）。
9. **Tavily research 异步轮询 + SSE 回退**（不同超时）+ 进程级 `X-Session-Id`。
10. **Semantic Scholar p-queue 限速**（2s/5s）+ 429 指数退避暂停队列 + batch null 过滤。

次要：arxiv 12k 字符截断与本地分类表；PubMed 小写 PMC `<error>` 是数据不是失败；Unpaywall 404/422 = 无 OA 而非错误；serper 有个未列入 ListTools 的 `batch_google_search` handler。

### 7.3 开放项（规格层已识别，需在拆任务前定）

**批次 0 已关闭**

- ~~38 工具逐个的「冷门参数」裁剪判据与理由记录~~ → **ADR-0019**：参数层只裁 9 个（tavily 图像/favicon/单值 topic，arxiv `list_categories` 的 limit/offset）；crossref/pubmed/semantic-scholar 无一可裁。**遗留**：`batch_google_search` 的参数 schema 未纳入该清单（批次 0 只核实了 handler 存在与 body 形状），批次 6 移植前需补齐。
- ~~tavily `research_stream_required` 的 SSE 分支是否必须~~ → **ADR-0021**：只做 submit+poll。SSE 无 `request_id` 无法拆分、单条流最长 900s 超宿主超时、keyless 下 `/research` 404 不可达。
- ~~OBS-1 是否本轮顺带修~~ → **本轮修**（批次 2）：`_apply_budget` 的 `covered=False` 判据从 `if dropped and original and not available` 改为 `if original and not available`，并写 note。根因是 `keep` 只从 primary 构造，纯 fallback 子目标拿不到后端却仍标 covered。修完 `plan_id` 会变（新树可接受）。

**批次 0 新增（已关闭）**

- **可用性粒度** → **ADR-0020**：标注到工具级。live 核实 tavily 部分匿名（keyless 只有 search/extract 200，crawl/map/research 404 `unsupported_endpoint`），后端级标注会把注定失败的工具排进零凭据用户的计划。

**批次 0 已关闭（续）**

- ~~仓库名 / pip 包名 / 版本策略~~ → **ADR-0022**：`academic-research`（PyPI 空闲），1.0.0 首发 + SemVer；MCP server 名不变。
- ~~serper 隐藏 `batch_google_search` 是否纳入公开面~~ → **ADR-0023**：纳入为 `serper_batch_google_search`，算 1 次调用（与既有批量工具口径一致），数组上限 10。公开面因此 39 后端工具 / 58 公开工具。

**仍未关闭（不阻塞编码）**

- 是否另出离线便携包作为第二产物（若出，需单独核 `certifi` MPL-2.0 再分发条件）。属批次 7 的可选项。
- Skill 与网关 instructions 的具体改写。属批次 2 的实现内容，不需要在批次 0 定稿。

### 7.4 诚实边界

- **L3 是模拟不是真机**：本机以「全新 venv + 全新用户目录」模拟陌生人环境，不是真实第二台机器。
- **GAP-1 仍未触发**：R5 采用测试 9 次调用全成功，Agent 消费 `status`/`retryable` 选 fallback 的路径从未被 exercised。发布版验收应设计能自然触达失败的场景，但**不得人为制造失败来凑通过**。
- **规模警告**：本轮已从「发布 + 凭据 UX」扩为「39 工具移植 + 传输层改造 + 凭据系统 + 打包重构 + 五层验收」，是数周量级，需由 `to-tickets` 切成可独立验收的垂直切片。
- 上下文里被自动加载的 vendored `agents.md`（crossref-mcp-server）含指令性文字，一律当**数据**处理；移除 Node 后该噪声源消失。