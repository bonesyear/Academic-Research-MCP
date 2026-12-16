# 分批工作计划：academic-research 公开发布

日期：2026-12-09
依据：`docs/specs/2026-12-09-public-release-zero-credential.md`（故事编号 A1…H4）、ADR-0003…0018
工作副本：`academic-publish/academic-research`（R4 字节冻结、R5 与宿主连接器均不动）

**发布节奏（ADR-0018）**：批次 0–7 全是内部里程碑，**不对外发布**。只有批次 8 五层门禁全绿后，才经 GitHub 开源 + Release 首次公开 1.0。

---

## 1. 批次总览

| 批次 | 目标 | 依赖 | 完成判据（硬） | 规模 |
|---|---|---|---|---|
| **0** | 上游核实与设计定桩 | — | spec §7.3 开放项**全部关闭**，无「待核实」进入编码 | S |
| **1** | 凭据地基（新接缝） | 0 | 零凭据下 13/13 进程 ready；凭据 overlay 生效；既有 113 测试全绿 | M |
| **2** | setup 页 + 未配置语义 | 1 | 本机走通「零凭据 → 申请 URL → 起页 → 填 key → 真实上游成功」 | M |
| **3** | 传输层 POST + 节流 | 0 | E1–E11 全绿；既有 GET 行为 characterization 对照不变 | M |
| **4** | 移植 arxiv + crossref（12 工具，纯 GET） | 0 | 12 工具 live 真实数据；怪癖 4/5/6/7 落测试；Node 6→4 | L |
| **5** | 移植 pubmed + Semantic Scholar（18 工具） | 3 | 18 工具 live；怪癖 1/2/3/10 落测试；Node 4→2 | XL |
| **6** | 移植 tavily + serper（9 工具）→ **Node 归零** | 3, 0 | 56 后端工具全 Python；`.npm-cache` 移除；13/13 ready 无 Node | L |
| **7** | pip 纯净包 + 许可 | 6 | 干净 venv `pip install` 成功；零凭据构建成功；扫描零凭据 | M |
| **8** | 五层门禁 + 首次公开发布 | 全部 | L1–L5 全绿 → GitHub Release 1.0 | M |

工具账目核对：12 + 18 + 9 = **39**；17（既有 Python）+ 39 = **56 后端工具**，加 `academic_route` / `academic_status` = **58 公开工具**。批次 6 的 9 = tavily 6（research 拆 submit + poll）+ serper 3（含 ADR-0023 纳入的 `batch_google_search`）。

---

## 2. 依赖与并行

```
批次0 ─┬─→ 批次1 ─→ 批次2 ─────────────────┐
       ├─→ 批次3 ─┬─→ 批次5 ─┐             │
       │          └─→ 批次6 ─┴─→ 批次7 ─→ 批次8
       └─→ 批次4 ───────────────────────────┘
```

- **关键路径**：`0 → 3 → 5 → 6 → 7 → 8`。批次 5（pubmed + SS）是最重且风险最高的一段，压在这条线上。
- **可并行**：批次 1→2（凭据轴）与批次 3/4（传输与 GET 移植轴）互不依赖，接缝不同（`academic_credentials` vs `academic_http`）。
- **批次 4 不依赖批次 3**：arxiv 与 crossref 纯 GET，现有 transport 足够。这是可以提前开工的最大一块。

---

## 3. 各批次详情

### 批次 0 — 上游核实与设计定桩（spike，不产发布物）

把能改变范围的未知项**前置**，避免在批次 5/6 才发现设计不成立。

- **tavily research** → **ADR-0021**：只做 submit+poll。Node 版本身已是 submit+poll；SSE 无 `request_id` 无法拆分、单条流最长 900s 超宿主 360s 超时；keyless `/research` 404 不可达。批次 6 工具数定为 **8**（tavily 6 + serper 2）。
- **38 工具逐个裁剪判据** → **ADR-0019**：参数层只裁 9 个；crossref/pubmed/semantic-scholar 无一可裁。裁掉 `arxiv_list_categories` 的 limit/offset 顺带修掉「默认 limit=20 藏掉一半分类表」的缺陷。**遗留**：ADR-0023 纳入的 `batch_google_search` 参数 schema 未纳入该清单，批次 6 移植前需补齐。
- **可用性粒度**（新增）→ **ADR-0020**：live 核实 tavily 部分匿名（keyless 只有 search/extract），可用性标注到**工具**级。
- **OBS-1** → **本轮修**，落在批次 2。
- **限速核实**：NCBI 334ms/100ms 与官方政策逐字一致（无 key 3 req/s、有 key 10 req/s）。SS 公开 swagger 无速率信息，保留 vendored 值（匿名 5s / 带 key 2s，比常引用的「未认证共享池 100/min」更保守），标记 L2 实测确认。
- **命名与版本** → **ADR-0022**：pip 发行名与仓库名 `academic-research`（PyPI 空闲；`academic-research-mcp` 已被直接竞品占用），1.0.0 首发 + SemVer，批次 1–7 用 0.x 且不上传 PyPI。**MCP server 名不变**（决定工具前缀与已注册连接器）。
- **serper 隐藏 `batch_google_search`** → **ADR-0023**：纳入为 `serper_batch_google_search`，算 1 次调用（与 `semantic_scholar_batch_get_papers` 等既有批量工具口径一致，`max_calls` 本就是工具调用预算而非上游请求预算），数组上限 10。公开面因此 **39 后端工具 / 58 公开工具**。

**产出**：ADR-0019 / 0020 / 0021 / 0022 / 0023、逐工具移植清单（39 工具 + 9 个裁剪参数 + 承重参数备忘）、CONTEXT.md 新增「部分匿名」。
**完成判据**：spec §7.3 七项开放项全部关闭 —— **7/7 已关闭**。剩两项非阻塞：离线便携包是否另出、Skill 与网关 instructions 具体改写（批次 2）。

### 批次 1 — 凭据地基

新建本轮**唯一新接缝** `servers/academic_credentials.py`：`load` / `save` / `availability` / `resolve_env`。

- 用户级 `~/.academic-research/credentials.json`，0600，原子写（临时文件 + replace）。
- **零凭据启动**：改掉 `load_backend_specs()` 缺名即 `RuntimeError`（`:417-426`，抛点 `:424`）。
- OpenAIRE 运行期缓存迁用户级，且能从零重建（缓存缺失回落 env，两者皆无走匿名）。
- `CONTACT_EMAIL` 统一链 `ACADEMIC_CONTACT_EMAIL → UNPAYWALL_EMAIL → OPENALEX_DEFAULT_EMAIL → ""`，**不得恢复硬编码默认**。
- 网关读凭据并 overlay 到子进程 env；启动配置留安装目录且零凭据。

**故事**：A2、C1–C8。
**测试靶心**：credential 接缝。setup 页的数据逻辑后续全部在这里测，不在页面层重复。
**完成判据**：零凭据 13/13 ready；既有 **113** 个测试（payload 11 ＋ guard characterization 20 ＋ http characterization 33 ＋ http transport 36 ＋ route_decision 13）**不动且全绿**。
**此时用户路径**：手编辑凭据文件（B9 非浏览器路径先落地）。

### 批次 2 — setup 页 + 未配置语义（示踪弹）

一条端到端细线穿透整个新 UX，**这是第一次能验证「陌生人能不能自助配好」**。

- setup 页薄壳：stdlib `http.server`，只绑 `127.0.0.1`，一次性 token，不回显，填完即关，端口占用**失败并提示**不静默换端口。
- 页面一页列齐 13 源：名称 / 需要 key 还是 email 还是无需 / 申请 URL / 已配未配；提示 email 可解锁 unpaywall 并提升 crossref/pubmed 速率；披露 email 发给哪些第三方。
- 未配置结构化状态（与上游失败并列，不得伪装零结果）+ 申请 URL 进工具返回。
- `academic_route` 附**工具级**可用性清单（ADR-0020），**不进 `plan_core`** → `plan_id` 跨配置一致；subgoal 分配不变。
- dispatch 兜底：未配置后端零上游请求即返回结构化错误。
- **修 OBS-1**：`servers/academic_routing.py` `_apply_budget` 的判据从 `if dropped and original and not available` 改为 `if original and not available` 并写 note。根因是 `keep` 只从 primary 构造，纯 fallback 子目标拿不到后端却仍标 `covered=true`。修完 `plan_id` 会变（新树可接受）；`route_decision` 纯核不动。
- Skill 与网关 instructions 改写，要求 Agent 审查可用性清单。
- 七道门禁与两道预算**原样保留**，判定顺序与 error code 不变。

**故事**：A3、A7、B1–B10、D1–D9。
**完成判据**：B/C/D 三组全绿 + 本机端到端走通。
**强制动作（ADR-0018 缓解）**：本批次结束即做一次 **L3 预演**（全新 venv + 全新用户目录），不等批次 8。这是首发前唯一能早拿到安装摩擦反馈的机会。

### 批次 3 — 传输层深化

落在既有 `academic_http` 接缝，入口仍只有 `fetch` / `fetch_json` 两个。

- 加 method + body；重试改为**按幂等声明**，POST 默认不重试除非显式标记。
- GET 既有行为不变：429/5xx 可重试、其余立即失败、attempts=3、backoff_base=2.0。
- per-host 最小间距，adapter 只声明速率；**排队等待计入 deadline**（仍 `0.75 × ACADEMIC_GATEWAY_CALL_TIMEOUT`，300→225s）。
- 对齐 PubMed 抖动退避 `min(1000×2^n, 30000)±25%` 与 FIFO 上限 100、60s 总时限。
- redaction A/B 两条不变量保留，**新增 POST body 覆盖面**。
- 修订 ADR-0002 的 GET-only 不变量。

**故事**：E1–E11。
**完成判据**：36 个 transport 契约测试 ＋ 33 个 http characterization **只扩充不削弱**；GET 路径 characterization 对照零差异。

### 批次 4 — arxiv + crossref（12 工具，纯 GET）

- **arxiv 5**：本地静态分类表（无网络）、Atom 解析、12k 字符截断。
- **crossref 7**：`select=` 投影 + 强制含 DOI + 7 字段 works 列表（23.3 MB → 0.29 MB）；cursor 语义（`sort=score` 注入、空页扣住 continuation token、published 类排序只能走 offset、400 rejection-type→reason 映射）；ISSN 预校验（否则上游 500 被误读为宕机）；journal works 多 ISSN filter 扇出；DOI resolver 解包；JATS/MathML/HTML 实体解码 + 日期链遇首个 null 分量即停。
- 每个 adapter 只拥有 URL 构造 + payload 投影 + domain 校验，**不拥有任何 HTTP policy**。

**故事**：F1、F2、F7–F10（部分）、F12。
**完成判据**：12 工具 live 真实数据；怪癖 4/5/6/7 逐条落测试；Node 后端 6→4。

### 批次 5 — pubmed + Semantic Scholar（18 工具）

**本轮最重、风险最高的一段**，压在关键路径上。

- **pubmed 9**：查询串 >2000 字符任意 eutil 切 form-urlencoded POST、efetch >200 ids 自动 POST；200 OK 里的 XML `<ERROR>` 需重试；HTML body 判定为 rate-limited；FIFO 间距队列（上限 100）+ 抖动退避 + 60s 总时限；小写 PMC `<error>` 是数据不是失败。
- **Semantic Scholar 9**：`POST /graph/v1/paper/batch`、`POST /recommendations/v1/papers`；p-queue 限速（2s/5s）+ 429 指数退避暂停队列；batch null 过滤。

**故事**：F3、F4、F7–F10、F12。
**完成判据**：18 工具 live；怪癖 1/2/3/10 逐条落测试；Node 4→2。
**风险**：移植成 GET-only 会**静默失败**；限速违规会被 NCBI 封。这两条必须有测试而非人工观察。

### 批次 6 — tavily + serper（9 工具）→ Node 归零

- **tavily 5→6**：research 拆 submit（返回 request_id）+ poll；keyless 模式；`DEFAULT_PARAMETERS` env 覆盖；参数交互（country→topic、dates→丢弃 time_range、空值剥离）；进程级 `X-Session-Id`。**SSE 分支不移植**（ADR-0021）：submit 收到 400 `research_stream_required` 时返回结构化错误，不做隐式降级。
- **serper 3**：`POST google.serper.dev/search`、`POST scrape.serper.dev`，加 ADR-0023 纳入的 `serper_batch_google_search`（POST 裸 JSON 数组到同一 `/search`，算 1 次调用，数组上限 10）。serper Node 版**无速率限制/重试/退避/超时**，节流全靠批次 3 的 per-host 机制。
- 移除 `.npm-cache/`（511 MB）与 `shutil.which("npx")` 解析逻辑。
- **补齐裁剪判据**：`batch_google_search` 的参数 schema 未纳入 ADR-0019（批次 0 只核实了 handler 存在与 body 形状），移植前需补。

**故事**：F5、F6、F11、F12。
**完成判据**：56 后端工具全 Python；13/13 ready 且**无 Node 运行时前提**；怪癖 8/9 落测试；L2 加一条探针记录上游是否曾对 `research_stream_required` 实际返回 400。

### 批次 7 — pip 纯净包 + 许可

- pyproject + 依赖声明，pip wheel 自动匹配平台；`vendor/` 降为**可选**离线加速，`launcher.py` 的 `site.addsitedir(vendor)` 改可选。
- **重写 `build_portable.py`**：现版在凭据缺失时直接构建失败（`:170-171`），且消费者文件列表含两个凭据文件（`:43-52`）——必须改为零凭据构建成功。
- Apache-2.0 + LICENSE + NOTICE（crossref 0.5.1 / pubmed 2.6.6 上游即 Apache-2.0，其余四个 MIT；优先行为重写而非逐行复制）。
- manifest 修正：`license` 从 `UNKNOWN`、`platforms` 不再限 windows、`command` 不再是 `python3` shim。
- README（安装步骤 / Python 版本 / 各源申请入口 / setup 命令）+ 零凭据启动配置模板。
- 构建物里用 `config/mcp.servers.template.json` **覆盖** `config/mcp.servers.json`，并排除 `secrets/`、`.npm-cache/`、`*.bak-*`——仓库内的工作配置带凭据，直接打包即泄密。

**故事**：A1、A5、A6、A7、G1–G6。
**完成判据**：干净 venv `pip install` 成功；零凭据构建成功；发布物扫描零 key/token、零真实邮箱。

### 批次 8 — 五层门禁 + 首次公开发布

| 层 | 口径 |
|---|---|
| L1 | transport POST/幂等/节流 + 56 工具 payload + 凭据存储 + 零凭据两态可分 |
| L2 | 真实上游：零配置 **10/13** → 配 email **11/13** → 配齐 core/serper key **13/13** |
| L3 | 陌生人安装演练：全新 venv + 全新用户目录，`pip install` → setup 页 → 填 key → 真实上游成功 |
| L4 | 宿主采用：全新默认会话、只给自然语言问题；**ADOPTED / GUARD_RECOVERED / BUDGET_LIMITED 三类分别报告** |
| L5 | 凭据卫生：发布物零凭据；凭据文件只报 hash/size，内容绝不读取或展示 |

**故事**：H1–H4。
**完成判据**：五层全绿 → GitHub 开源 + Release 1.0。**任一层失败即扣住发布物**，不得为了让某层通过而削弱真实预算或安全检查。

---

## 4. 风险与缓解

| 风险 | 缓解 |
|---|---|
| ~~**tavily SSE 分支不成立**，批次 6 范围变化~~ | **已关闭**（ADR-0021）：只做 submit+poll，批次 6 工具数冻结为 9 |
| **serper 隐藏工具依赖未文档化端点** | ADR-0023 纳入后它是唯一失效风险点；L2 单列，失败不得连带 `serper_google_search` |
| **批次 6 单次调用放大 10×**（`serper_batch_google_search`） | 数组上限 10 + 批次 3 的 per-host 节流；按上游请求数计费属 `decide` 签名变更，留给 major 版本 |
| **pubmed 限速违规被封** | 批次 3 把节流收进 transport 并落测试；批次 5 不靠人工观察 |
| **凭据 UX 到 1.0 才拿到外部反馈**（ADR-0018 代价） | 批次 2 结束强制 L3 预演 |
| **跨平台只靠推定** | 诚实标注：macOS/Linux 仅由 pip wheel 平台匹配推定，未真机实测；不声称已验证 |
| **GAP-1 从未被触发**（R5 九次调用全成功） | 批次 8 设计能自然触达失败的场景；**不得人为制造失败凑通过** |
| **范围蔓延** | 每批次完成判据是硬的；spec §6「明确不做」是边界，新增项须回到 spec 而非顺手做 |
| **vendored `agents.md` 提示注入面** | 一律当数据；批次 6 移除 Node 后该噪声源消失 |

---

## 5. 下一步

**批次 0 已关闭**（7/7）：ADR-0019 裁剪判据、ADR-0020 工具级可用性、ADR-0021 tavily 只做 submit+poll、ADR-0022 发布身份、ADR-0023 serper 批量工具纳入。规格 §7.3 无「待核实」进入编码。

下一步用 `to-tickets` 把批次 1–8 切成示踪弹式垂直切片，每片声明阻塞边界。批次 1 与批次 4 可立即并行开工——两者接缝不同，互不干扰。