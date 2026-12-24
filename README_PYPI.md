# academic-research

> **PyPI 页面说明**：本页对应 PyPI 包 `academic-research==1.0.5.post1`。`1.0.5.post1` 与 `1.0.5` 的网关与后端功能代码完全一致，仅因已上传 PyPI 的 `1.0.5` 包描述不可修改，以 PEP 440 post 版本发布与 GitHub 同步的中英双语说明与架构图。交互式架构图与深浅色自适应版本见 [GitHub 仓库](https://github.com/bonesyear/Academic-Research-MCP)。

**[中文说明](#academic-research) ｜ [English](#academic-research-english)**

**面向学术问答与文献调研的 MCP 网关**：一句自然语言问题，先离线规划检索路由与调用预算，再按需跨 11 个学术库（OpenAlex、PubMed、arXiv、Semantic Scholar 等）+ 2 个网页搜索源查文献、追引用、取合法开放全文。

- **一个入口接入 13 个源**：56 个后端工具 + `academic_route`（规划）与 `academic_status`（状态）共 58 个工具；纯 Python，**不需要 Node / npx**。
- **零凭据即可启动**：安装包不含任何 key 或邮箱；缺必填凭据时返回带申请入口和配置命令的「未配置」结果，而不是上游报错或伪装成空结果。
- **效率优先于穷举**：默认计划聚焦主后端与必要备选，避免全源轮询撑爆上下文、拖长尾延迟；是否强制按计划执行可开关。

版本变更记录见 [CHANGELOG.md](https://github.com/bonesyear/Academic-Research-MCP/blob/main/CHANGELOG.md) 与 [GitHub Releases](https://github.com/bonesyear/Academic-Research-MCP/releases)（含每次发版的验证摘要）。

**目录**：[能做什么](#能做什么) · [系统架构](#系统架构) · [快速开始](#快速开始) · [配置凭据](#配置凭据统一网页) · [各源与申请入口](#各源与申请入口) · [路由门禁](#路由门禁) · [环境变量](#环境变量) · [已知边界](#已知边界) · [许可证](#许可证)

---

## 能做什么

典型闭环（三步）：

1. **离线规划**：调用 `academic_route` 生成检索计划——意图、主/备数据源、`max_calls` / `max_backends` 预算与停止条件。**规划本身不发起任何上游请求，也不是证据**。
2. **按需检索**：按计划（或按明确指定的工具）调用后端检索、引文与全文工具；跨源交叉核对由 Agent 分次执行。
3. **基于证据作答**：区分证据层级（题录元数据 / 摘要 / 全文段落），而不是把摘要当全文结论。

- **摸清一个方向**：跨 OpenAlex / Semantic Scholar / PubMed / arXiv 等找代表文献、追被引与相关引用，区分预印本与正式发表版本。
- **核对一个论断**：拿到 PMID / PMCID 后用 `pubmed_fetch_fulltext` 读取 PMC 开放全文，用 `sections` / `max_sections` 定向读取指定章节，核对原文实验数字与摘要是否一致。
- **查开放获取与配套材料**：通过 Unpaywall / OpenAIRE 查合法开放获取位置与状态，通过 Europe PMC 查全文与预印本信息，通过 DataCite 发现相关数据集，用 Crossref / OpenCitations 补齐 DOI 与引文关系。

## 系统架构

<img src="https://raw.githubusercontent.com/bonesyear/Academic-Research-MCP/main/docs/architecture-light.png" alt="academic-research 系统架构图" width="100%">

主线：MCP 宿主经 stdio 进入 `AcademicGateway`（离线规划 `academic_route` + 可选预算门禁 `route_decision`），分发到 13 个独立后端子进程（内嵌共享 HTTP 传输层 `academic_http.py`），再经 HTTPS 访问外部上游；上方 `academic_setup.py` 配置页经 HTTP 表单保存到本地凭据存储，重启连接器后注入网关与后端进程（分组虚线框表示网关主进程与 13 个后端子进程的边界）。

[交互式架构图（HTML，下载后用浏览器打开，可缩放/搜索/追踪关系）](https://github.com/bonesyear/Academic-Research-MCP/blob/main/docs/architecture.html) · [Archify 源规格 JSON](https://github.com/bonesyear/Academic-Research-MCP/blob/main/docs/architecture.json)

## 快速开始

### 1. 安装

环境要求：Python `>=3.10`（Windows 为实测平台，详见[已知边界](#已知边界)）。依赖（`mcp`、`anyio`、`pydantic`）由 pip 自动安装。

```bash
python -m venv .venv
# Windows: .venv\Scripts\activate   macOS/Linux: source .venv/bin/activate
pip install academic-research
```

从源码安装（克隆仓库后在仓库根目录执行）：

```bash
pip install .
```

### 2. 接入 MCP 客户端

本服务是 **stdio MCP 服务器，通常由 MCP 客户端自动拉起并保持运行**，不需要你在终端手动常驻。把下面配置加入客户端的 MCP 配置文件（如 Claude Desktop 的 `claude_desktop_config.json`、Kimi / Cursor / Qoder 的 MCP 服务器配置）：

```json
{
  "mcpServers": {
    "academic-research": {
      "command": "academic-research",
      "args": [],
      "env": { "PYTHONUTF8": "1" }
    }
  }
}
```

保存后重启 / 重连该 MCP 连接器即可看到 `academic-research` 工具。

<details>
<summary>手动启动调试（排查安装问题时用）</summary>

安装后可用控制台命令启动 stdio 服务；控制台命令不在 `PATH` 上时，用等价的模块形式：

```bash
academic-research
# 或
python -m academic_research.launcher
```

</details>

### 3. 零凭据启动与状态判断

安装包只携带**零凭据配置模板** `config/mcp.servers.template.json`：全新安装**无需复制或改写任何配置文件即可启动**。

- 配置文件选择顺序：环境变量 `ACADEMIC_MCP_CONFIG` 指定路径 → 安装目录内存在 `config/mcp.servers.json` 时优先使用 → 否则回退到模板。
- 网关会并发拉起 13 个后端子进程。**进程状态（`status`）和凭据状态（`credential_state`）是两回事**：进程 `ready` 只代表子进程活着；凭据状态 `ready` / `degraded` / `unconfigured` 才表示本地凭据填写情况。
- 缺必填凭据的源不会让网关启动失败，也不会假装返回空结果。调用 `academic_status` 可查看各后端状态、缺失凭据、申请入口与可匿名工具（当前 13 个源中有 10 个至少提供一个匿名工具）。

## 配置凭据（统一网页）

任一「未配置」工具的返回体里都带 `apply_url` 与 `setup_command`，直接复制 `setup_command` 在终端执行即可；也可手动运行安装目录内的 `servers/academic_setup.py`：

```bash
python <安装目录>/academic_research/servers/academic_setup.py
```

可选参数：`--port N`、`--no-browser`（也可设环境变量 `ACADEMIC_SETUP_PORT`）。

> **说明首页版本提示**：自 `1.0.5` 起，打开链接会先显示一页**网关简介、优势与简化架构说明**（不填也不读取任何 key），点击「我已了解，进入凭据设置」再进入凭据表单；在 URL 后加 `&step=form` 可直达表单。`1.0.4` 及更早版本会直接打开凭据表单，属正常现象。可用 `python -m pip show academic-research` 查看当前安装版本。

配置页的安全边界：

- 只绑定回环地址 `127.0.0.1`，默认端口 8765；端口被占用时**报错退出，绝不静默换端口**。
- 一次性页面链接 token 鉴权（保护本页表单提交与页面访问，与填写的 API key / token 无关），URL 里的链接 token 不写任何日志。
- 浏览说明首页与表单页（GET）**不消耗 token**；只有保存凭据成功后本次链接才失效并关闭服务。
- 提交的值不回显，页面 `no-store`、`no-referrer`；凭据写入用户级目录 `~/.academic-research/credentials.json`（`0600`），**不在安装目录内**，升级或重装不会覆盖，也不会随包分发。
- **保存后必须重启 / 重连 MCP 连接器才生效**（网关不会自动重启已运行的后端子进程）。

### 每日自动弹页与关闭开关

- **何时弹**：只要还有未填写的非 PubMed 字段（含 OpenAlex / Semantic Scholar 等只影响速率的可选 key），网关会在每天第一次调用工具时自动打开配置页提醒一次；非 PubMed 字段全部就绪后不再弹出。
- **PubMed 例外**：`NCBI_API_KEY` 放在表单最后的「PubMed 可选 key」区，无 key 可正常检索，**留空不触发弹页，也不消耗当日提醒标记**（当天若其他非 PubMed 字段缺失，仍会正常提醒）。
- **页面开关**：点表单顶部「不再自动弹出」，只写标记文件 `~/.academic-research/.setup_prompt_disabled`，不影响凭据、不关闭当前页面；点「重新开启每日提醒」恢复。
- **环境变量强制关闭**：给网关设 `ACADEMIC_SETUP_PROMPT=0`（也接受 `false` / `no` / `off`），优先级高于页面开关，适合无浏览器环境；页面会如实显示「正在强制关闭」。
- **弹窗生命周期**：弹窗子进程由网关以当前解释器分离启动，后台线程在工具调用时检查是否需要弹页；自动唤起的页面闲置 `1800` 秒自动退出（手动运行 `academic_setup.py` 默认不超时），保存后链接失效并关闭服务。
- **浏览器未自动打开**：带 token 的完整 URL 会以 `0600` 权限写入 `~/.academic-research/setup_url.txt`（服务关闭时删除），供无头 / 远程桌面环境手动打开。

## 各源与申请入口

| 源 | 凭据 | 是否必需 | 申请入口 |
| --- | --- | --- | --- |
| OpenAlex | `OPENALEX_API_KEY` | 选填（只影响速率） | [申请入口](https://help.openalex.org/api/authentication/) |
| Semantic Scholar | `SEMANTIC_SCHOLAR_API_KEY` | 选填（只影响速率） | [申请入口](https://www.semanticscholar.org/product/api) |
| PubMed | `NCBI_API_KEY` | 选填（3→10 次/秒；不填不触发弹页） | [申请入口](https://account.ncbi.nlm.nih.gov/) |
| arXiv | 无 | 不需要 | — |
| Crossref | 无（联系邮箱仅进 polite pool） | 不需要 | — |
| CORE | `CORE_API_KEY` | **必需** | [申请入口](https://core.ac.uk/services/api) |
| Europe PMC | 无 | 不需要 | — |
| OpenAIRE | `OPENAIRE_REFRESH_TOKEN` | 选填（提高速率额度） | [申请入口](https://graph.openaire.eu/docs/apis/authentication/) |
| DataCite | 无 | 不需要 | — |
| Unpaywall | 联系邮箱 | **必需** | [申请入口](https://unpaywall.org/products/api) |
| OpenCitations | `OPENCITATIONS_ACCESS_TOKEN` | 选填 | [申请入口](https://opencitations.net/accesstoken) |
| Tavily | `TAVILY_API_KEY` | **必需**（`tavily_search` / `tavily_extract` 可匿名） | [申请入口](https://tavily.com/) |
| Serper | `SERPER_API_KEY` | **必需** | [申请入口](https://serper.dev/) |

**统一联系邮箱**：由配置页一次写入，适配器按 `ACADEMIC_CONTACT_EMAIL` → `UNPAYWALL_EMAIL` → `OPENALEX_DEFAULT_EMAIL` 顺序解析（Unpaywall 必填其一；Crossref 用于 polite pool；NCBI / PMC 当作联系邮箱但不提速率）。它会随 `User-Agent` 发往全部后端主机，并作为 `email` 查询参数发往 Unpaywall、NCBI E-utilities 与 PMC。**本包不含任何硬编码默认邮箱。**

### OpenAIRE refresh token 与轮换缓存

不填 token 也能匿名搜索；填 token 只用于提高速率额度。**要填的是 refresh token（离线令牌），不是 Personal access token**（个人页面顶部的 access token 只有约 1 小时有效，填进去换票会被拒）。详细的换票、缓存与降级规则如下：

<details>
<summary><strong>展开 OpenAIRE 缓存与 authentication 状态说明</strong></summary>

- **获取 refresh token**：打开 https://develop.openaire.eu/personal-token （首次使用先完善 https://develop.openaire.eu/personal-info ），点击 **Get a refresh token** 复制（有效期约 1 个月）。官方规则：**再次点击会签发新 token 并使先前签发的 refresh token 失效**。
- **正常轮换**：后端用 refresh token 换短期 access token，并把上游轮换后的新 refresh token 原子写入 `~/.academic-research/openaire_token_cache.json`（权限 `0600`；进程环境变量 `OPENAIRE_TOKEN_CACHE` 非空时按该路径读写）。缓存里的轮换结果是该次签发的最新值，正常情况下**优先于凭据文件里的初始值**。
- **改填新 token 时自动清缓存**：在配置页提交**非空且与凭据文件现有值不同**的 `OPENAIRE_REFRESH_TOKEN`，保存成功后立即删除缓存文件（含 `OPENAIRE_TOKEN_CACHE` 指向的路径）。值未变、字段留空或保存失败时不删缓存；缓存清理失败不会把已成功的保存变成报错。**若在配置页之外手动改 `credentials.json`，请自行删掉 `openaire_token_cache.json` 再重连。**
- **缓存失效时回退凭据文件**：缓存里的 refresh token 被上游以明确 4xx（不含 429）拒绝时，后端会尝试一次凭据文件中的 `OPENAIRE_REFRESH_TOKEN`；成功则写回新 token 自愈。网络超时、429 或 5xx 不会换试下一个候选（避免上游已轮换时重放旧 token）；两份 token 均无效时降级为匿名。
- **生效范围**：保存凭据后需**重启 / 重连 MCP 连接器**才会以新环境变量拉起后端子进程；`academic_status` 的 `credential_state` 只检查本地是否已填值，不代表上游 token 当前有效。

`openaire_search` 返回的 `authentication` 字段取值：

| 取值 | 含义 |
| --- | --- |
| `token` | 已用 token 鉴权 |
| `anonymous` | 未配置 token 的普通匿名查询 |
| `anonymous (refresh token rejected)` | 候选 refresh token 均被上游 4xx 拒绝 |
| `anonymous (token exchange unavailable)` | 换票超时 / 429 / 5xx 等暂时失败 |
| `anonymous (expired token ignored)` | 搜索接口报 token 过期或 401/403，已去掉 Authorization 重试匿名 |

</details>

## 路由门禁

`academic_route` 离线产出确定性检索计划（意图、子目标、主备后端、停止条件）。计划本身不是证据，最终答案必须来自真实工具返回。

- **默认不强制**：`ACADEMIC_ROUTE_ENFORCE=0`，Agent 可按需直接调用后端工具，`academic_route` 作为检索规划建议。
- **开启强制（`ACADEMIC_ROUTE_ENFORCE=1`）**：每个后端工具必须携带已注册的 `plan_id`，调用回退（fallback）后端还需非空 `route_reason`；超出计划 `max_backends`（去重后端数）或服务端绑定的 `max_calls`（总调用数）的调用会在发往上游前被拒绝。
- **预算边界**：`max_backends` 入参默认为 `2`（允许 `1`–`3`）；部分意图有更低硬上限（`doi_metadata`、`dataset_discovery`、高被引压力的 `citations` 上限为 `2`，其余为 `3`），超限请求会被压缩并标注 `budget_clamped`。`max_calls` 由服务端按意图绑定（如纯 DOI 查询 `1`、DOI+全文 `2`），不接受入参覆盖。
- **记账时机与防绕过**：门禁通过后才记账；通过门禁但因缺凭据返回 `unconfigured` 或因启动后新存凭据返回 `restart_required` 的调用同样消耗 `max_calls`。注册表是进程内 **128 项 LRU**：同一 `plan_id` 未被淘汰时重注册不清零预算，被淘汰的 `plan_id` 一律判为无效（`ROUTE_PLAN_INVALID`）。预算耗尽分别报 `ROUTE_BUDGET_EXCEEDED`（源数）与 `ROUTE_CALL_BUDGET_EXCEEDED`（调用数）。

## 环境变量

| 变量 | 默认 | 作用 |
| --- | --- | --- |
| `ACADEMIC_MCP_CONFIG` | 自动选择工作配置或模板 | 指定后端配置文件路径 |
| `ACADEMIC_GATEWAY_STARTUP_TIMEOUT` | `60` | 后端进程启动超时（秒） |
| `ACADEMIC_GATEWAY_CALL_TIMEOUT` | `120` | 单次工具调用超时（秒）；HTTP 传输总 deadline 默认取其 `0.75` 倍 |
| `ACADEMIC_ROUTE_ENFORCE` | `0` | 设为 `1` 开启 `plan_id` 路由门禁 |
| `ACADEMIC_SETUP_PROMPT` | 未设置（开启） | 设为 `0` / `false` / `no` / `off` 强制关闭每日自动弹页（优先级高于页面开关） |
| `ACADEMIC_SETUP_PORT` | `8765` | 设置页监听端口（`1`–`65535`；非法值在自动弹页时回退 `8765`，命令行 `--port` 非法则直接报错） |
| `PYTHONUTF8` | — | 建议设为 `1`，避免 Windows 下的编码问题 |

**宿主连接器覆盖环境变量**：打包清单 `kimi.plugin.json` 在 `mcpServers.academic-research.env` 里固定了 `PYTHONUTF8=1`、`ACADEMIC_GATEWAY_STARTUP_TIMEOUT=300`、`ACADEMIC_GATEWAY_CALL_TIMEOUT=300`（此时传输 deadline 为 `225` 秒）。在宿主连接器配置里加环境变量时，把宿主 env 表整体编辑为保留这三项并追加所需变量（例如关闭每日弹页）：

```json
"env": {
  "PYTHONUTF8": "1",
  "ACADEMIC_GATEWAY_STARTUP_TIMEOUT": "300",
  "ACADEMIC_GATEWAY_CALL_TIMEOUT": "300",
  "ACADEMIC_SETUP_PROMPT": "0"
}
```

## 可选：`vendor/` 离线加速

源码检出里可能带一个 `vendor/` 目录，用于在缺少 `mcp` / `pydantic` 时离线兜底。它**不是安装包的一部分，也不是运行时前提**；已通过 pip 安装依赖时完全不需要它。

## 已知边界

- **平台验证**：Windows 为实测平台；macOS / Linux **未在真机上验证**，跨平台能力仅来自 pip wheel 的平台匹配。
- **查全率取舍**：路由默认聚焦 2～3 个优选源，换取延迟与上下文效率；系统性综述、冷门文献穷举等“查全优先”任务需显式放宽范围。
- **匿名与部分匿名限制**：Tavily 在无 key 时只有 `tavily_search` / `tavily_extract` 可用，其余工具返回「未配置」；无 key 的匿名调用可能遇到上游按 IP 限流（如 Semantic Scholar、Tavily 共享出口 IP）。
- **门禁性质**：路由门禁用于规范 Agent 的检索行为，**不防御恶意绕过**。
- **多进程形态**：网关为每后端一个独立子进程，未合并为单进程（以此换取故障隔离）。

## 许可证

Apache-2.0，见 [LICENSE](https://github.com/bonesyear/Academic-Research-MCP/blob/main/LICENSE) 与 [NOTICE](https://github.com/bonesyear/Academic-Research-MCP/blob/main/NOTICE)。`servers/` 下的后端适配器是若干上游 MCP 服务的**行为移植**（请求/响应行为重写），未再分发上游源码；上游名称与许可证列在 NOTICE 中。

---

**[中文说明 ↑](#academic-research) ｜ [English](#academic-research-english)**

# academic-research (English)

> **Note on this PyPI page**: this page documents PyPI package `academic-research==1.0.5.post1`. Runtime gateway and backend code are identical to `1.0.5`; the post-release version number is used only because an uploaded PyPI release description cannot be edited, to ship the bilingual README and architecture diagrams synced with GitHub.

**An MCP gateway for academic Q&A and literature research**: ask in natural language. It plans a retrieval route and call budget offline first, then queries 11 scholarly APIs (OpenAlex, PubMed, arXiv, Semantic Scholar, etc.) plus 2 web search sources on demand for papers, citations, and legal open-access full text.

- **One entry point for 13 sources**: 56 backend tools plus `academic_route` (planning) and `academic_status` (status), 58 tools in total. Pure Python, **no Node / npx required**.
- **Zero-credential startup**: the package ships with no keys or emails. Sources missing required credentials return a structured `unconfigured` result with an apply URL and setup command — never an upstream error disguised as empty results, and never fake zero results.
- **Efficiency over exhaustive fan-out**: plans focus on primary and necessary fallback sources by default, avoiding context bloat, duplicate records, and tail-latency spikes from querying everything. Hard enforcement of plans is optional.

See [CHANGELOG.md](https://github.com/bonesyear/Academic-Research-MCP/blob/main/CHANGELOG.md) and [GitHub Releases](https://github.com/bonesyear/Academic-Research-MCP/releases) for release notes and verification summaries.

**Contents**: [What it does](#what-it-does) · [Architecture](#architecture) · [Quick start](#quick-start) · [Credentials](#configuring-credentials-local-web-page) · [Sources & apply links](#sources--credential-apply-links) · [Route guard](#route-guard-budget-enforcement) · [Environment variables](#environment-variables) · [Known limits](#known-limits) · [License](#license)

## What it does

The typical three-step loop:

1. **Offline planning**: call `academic_route` to get a deterministic retrieval plan — intent, primary/fallback backends, `max_calls` / `max_backends` budgets, and stop conditions. **Planning makes no upstream requests, and a plan is not evidence.**
2. **On-demand retrieval**: call backend search, citation, and full-text tools according to the plan (or named directly). Cross-source checking is executed step by step by the agent.
3. **Answer from real returns**: distinguish evidence levels (bibliographic metadata / abstracts / full-text passages) rather than treating abstracts as full-text findings.

- **Survey a direction**: find representative papers across OpenAlex / Semantic Scholar / PubMed / arXiv, trace citing and cited works, and separate preprints from peer-reviewed versions.
- **Verify a claim**: given a PMID / PMCID, use `pubmed_fetch_fulltext` to read PMC open full text and target specific sections with `sections` / `max_sections` to check whether experimental numbers match the abstract.
- **Find OA and companion materials**: locate legal open-access copies via Unpaywall / OpenAIRE, read full text and preprints via Europe PMC, discover related datasets via DataCite, and complete DOI / citation links via Crossref / OpenCitations.

## Architecture

<img src="https://raw.githubusercontent.com/bonesyear/Academic-Research-MCP/main/docs/architecture-light.png" alt="academic-research architecture" width="100%">

Main flow: the MCP host talks over stdio to `AcademicGateway` (offline planner `academic_route` + optional budget guard `route_decision`), which dispatches to 13 isolated backend subprocesses (embedding the shared HTTP transport `academic_http.py`) that reach upstream APIs over HTTPS. The local setup page (`academic_setup.py`) saves credentials via HTTP form POST, which are injected into the gateway and backends after connector restart (dashed group borders mark the gateway process and the 13 backend subprocesses).

[Interactive map (HTML, download and open in a browser for zoom / search / tracing)](https://github.com/bonesyear/Academic-Research-MCP/blob/main/docs/architecture.html) · [Archify spec JSON](https://github.com/bonesyear/Academic-Research-MCP/blob/main/docs/architecture.json)

## Quick start

### 1. Install

Requirement: Python `>=3.10` (Windows is the tested platform; see [Known limits](#known-limits)). Dependencies (`mcp`, `anyio`, `pydantic`) are installed automatically by pip.

```bash
python -m venv .venv
# Windows: .venv\Scripts\activate   macOS/Linux: source .venv/bin/activate
pip install academic-research
```

Install from source (run inside the repository root after cloning):

```bash
pip install .
```

### 2. Connect your MCP client

This is a **stdio MCP server, normally spawned and kept alive by your MCP client** — you do not need to keep it running manually in a terminal. Add it to your client's MCP configuration file (e.g., `claude_desktop_config.json` for Claude Desktop, or the MCP server config for Kimi / Cursor / Qoder):

```json
{
  "mcpServers": {
    "academic-research": {
      "command": "academic-research",
      "args": [],
      "env": { "PYTHONUTF8": "1" }
    }
  }
}
```

Restart / reconnect the MCP connector in your client to load the `academic-research` tools.

<details>
<summary>Manual launch (for debugging installation)</summary>

Start the stdio service with the console script, or the equivalent module form if the script is not on your `PATH`:

```bash
academic-research
# or
python -m academic_research.launcher
```

</details>

### 3. Zero-credential startup and status semantics

The package ships only the **zero-credential config template** `config/mcp.servers.template.json`: a fresh install **starts without copying or editing any config file**.

- Config resolution order: `ACADEMIC_MCP_CONFIG` path if set → `config/mcp.servers.json` in the install directory if present → otherwise the bundled template.
- The gateway spawns 13 backend subprocesses concurrently. **Process status (`status`) and credential state (`credential_state`) are different facts**: process `ready` only means the subprocess is alive; credential states `ready` / `degraded` / `unconfigured` report local credential presence.
- Sources lacking required credentials do not block gateway startup or fake empty results. Call `academic_status` for per-backend status, missing credentials, apply URLs, and anonymous-capable tools (currently 10 of the 13 sources offer at least one anonymous tool).

## Configuring credentials (local web page)

Any `unconfigured` tool response includes `apply_url` and `setup_command`. Copy and run `setup_command` in a terminal, or run `servers/academic_setup.py` inside the install directory directly:

```bash
python <install_dir>/academic_research/servers/academic_setup.py
```

Optional flags: `--port N`, `--no-browser` (or set environment variable `ACADEMIC_SETUP_PORT`).

> **Version note on the intro page**: starting with `1.0.5`, opening the link first shows an **intro page with an overview, key advantages, and a simplified architecture diagram** (it neither reads nor asks for any key). Click "我已了解，进入凭据设置" (Enter credential setup) to open the credential form; append `&step=form` to the URL to jump straight to the form. Versions `1.0.4` and older open the form directly, which is expected. Check your installed version with `python -m pip show academic-research`.

Security boundaries of the setup page:

- Binds only to loopback `127.0.0.1`, default port `8765`; if the port is occupied it **exits with an error and never silently switches ports**.
- One-time page-link token authentication (protects page access and form submissions; unrelated to the API keys/tokens you type). The token in the URL is never logged.
- Viewing the intro page or form (GET) **does not burn the token**; the link is only invalidated and the server closed after a successful credential save (POST).
- Submitted values are never echoed back; responses use `no-store` and `no-referrer`. Credentials are written to user-level `~/.academic-research/credentials.json` (`0600`), **outside the install directory**, so upgrades/reinstalls never overwrite or distribute them.
- **You must restart / reconnect the MCP connector after saving** (the gateway does not restart running backend subprocesses automatically).

### Daily auto-prompt and how to turn it off

- **When it pops up**: while any non-PubMed field is missing (including optional rate-limit keys like OpenAlex / Semantic Scholar), the gateway opens the setup page once per day on the first tool call. Once all non-PubMed fields are filled, it stops prompting.
- **PubMed exception**: `NCBI_API_KEY` sits in the final "PubMed 可选 key" (Optional PubMed key) section. Searching works without it; **leaving it blank never triggers a prompt and never consumes the daily marker** (if another non-PubMed field is missing that day, prompting still happens normally).
- **Page toggle**: click "不再自动弹出" (Do not auto-open) at the top of the form. It writes only the marker file `~/.academic-research/.setup_prompt_disabled`, does not change credentials, and keeps the page open. Click "重新开启每日提醒" (Re-enable daily reminder) to re-enable.
- **Environment variable (force off)**: set `ACADEMIC_SETUP_PROMPT=0` on the gateway (`false` / `no` / `off` also work). It overrides the page toggle and suits headless setups; the page shows "正在强制关闭" (Force-disabled) honestly.
- **Popup lifecycle**: the popup child process is spawned detached with the current interpreter, and a background thread checks on tool calls whether a prompt is due. Auto-spawned pages exit after `1800` seconds idle (manually started pages have no idle timeout by default). Saving invalidates the link and shuts the server down.
- **If the browser does not open automatically**: the full token URL is written with `0600` permissions to `~/.academic-research/setup_url.txt` (deleted on shutdown) for headless or remote-desktop users to open manually.

## Sources & credential apply links

| Source | Credential | Required? | Apply link |
| --- | --- | --- | --- |
| OpenAlex | `OPENALEX_API_KEY` | Optional (rate limit only) | [Apply](https://help.openalex.org/api/authentication/) |
| Semantic Scholar | `SEMANTIC_SCHOLAR_API_KEY` | Optional (rate limit only) | [Apply](https://www.semanticscholar.org/product/api) |
| PubMed | `NCBI_API_KEY` | Optional (3→10 req/s; no prompt if blank) | [Apply](https://account.ncbi.nlm.nih.gov/) |
| arXiv | None | Not needed | — |
| Crossref | None (contact email only aids polite pool) | Not needed | — |
| CORE | `CORE_API_KEY` | **Required** | [Apply](https://core.ac.uk/services/api) |
| Europe PMC | None | Not needed | — |
| OpenAIRE | `OPENAIRE_REFRESH_TOKEN` | Optional (higher rate quota) | [Apply](https://graph.openaire.eu/docs/apis/authentication/) |
| DataCite | None | Not needed | — |
| Unpaywall | Contact email | **Required** | [Apply](https://unpaywall.org/products/api) |
| OpenCitations | `OPENCITATIONS_ACCESS_TOKEN` | Optional | [Apply](https://opencitations.net/accesstoken) |
| Tavily | `TAVILY_API_KEY` | **Required** (`tavily_search` / `tavily_extract` work keyless) | [Apply](https://tavily.com/) |
| Serper | `SERPER_API_KEY` | **Required** | [Apply](https://serper.dev/) |

**Unified contact email**: entered once on the setup page and resolved in the order `ACADEMIC_CONTACT_EMAIL` → `UNPAYWALL_EMAIL` → `OPENALEX_DEFAULT_EMAIL` (required for Unpaywall; puts Crossref in the polite pool; treated as a contact address by NCBI / PMC without raising rate limits). It is sent in the `User-Agent` to all backend hosts and as an `email` query parameter to Unpaywall, NCBI E-utilities, and PMC. **The package contains no hardcoded default email.**

### OpenAIRE refresh token and rotation cache

Anonymous search works without a token; a token only raises rate quota. **Enter a refresh token (offline token), not a Personal access token** (the access token at the top of the personal page lasts about 1 hour and is rejected during token exchange). Details on rotation, caching, and fallback:

<details>
<summary><strong>Expand OpenAIRE cache and authentication state details</strong></summary>

- **Get a refresh token**: open https://develop.openaire.eu/personal-token (complete https://develop.openaire.eu/personal-info first on first use) and click **Get a refresh token** (valid ~1 month). Official rule: **clicking again issues a new token and invalidates previously issued refresh tokens**.
- **Normal rotation**: the backend exchanges the refresh token for a short-lived access token and atomically writes the upstream-rotated refresh token to `~/.academic-research/openaire_token_cache.json` (`0600`; if `OPENAIRE_TOKEN_CACHE` is non-empty in the process environment, that path is used instead). The rotated result in cache is the latest issued value and normally **takes precedence over the initial value in `credentials.json`**.
- **Changing the token clears the cache**: submitting a **non-empty `OPENAIRE_REFRESH_TOKEN` that differs from the stored value** on the setup page deletes the cache file (including any `OPENAIRE_TOKEN_CACHE` override) immediately after `credentials.json` is saved. Unchanged values, blank fields, or failed saves do not delete the cache, and a cache-cleanup failure never turns a successful save into an error. **If you edit `credentials.json` manually outside the setup page, delete `openaire_token_cache.json` yourself before reconnecting.**
- **Fallback to credential store on invalid cache**: when the cached refresh token is explicitly rejected with a 4xx (excluding 429), the backend tries `OPENAIRE_REFRESH_TOKEN` from `credentials.json` once; on success it writes back the new token to self-heal. Network timeouts, 429, or 5xx do not retry the next candidate (avoiding replay of rotated tokens). If both are invalid, search falls back to anonymous access.
- **Scope**: after saving credentials, you must **restart / reconnect the MCP connector** so backend subprocesses are relaunched with the new environment. `academic_status` `credential_state` only checks local presence of values, not upstream token validity.

Values of the `authentication` field returned by `openaire_search`:

| Value | Meaning |
| --- | --- |
| `token` | Authenticated with a token |
| `anonymous` | Plain anonymous query with no token configured |
| `anonymous (refresh token rejected)` | Candidate refresh tokens all rejected with upstream 4xx |
| `anonymous (token exchange unavailable)` | Token exchange failed temporarily (timeout / 429 / 5xx) |
| `anonymous (expired token ignored)` | Search API reported expired token or 401/403; retried anonymously without Authorization |

</details>

## Route guard (budget enforcement)

`academic_route` produces a deterministic retrieval plan offline (intent, subgoals, primary/fallback backends, stop conditions). A plan is not evidence; final answers must come from real tool returns.

- **Off by default**: with `ACADEMIC_ROUTE_ENFORCE=0`, the agent may call backend tools directly; `academic_route` serves as a planning recommendation.
- **Enforced mode (`ACADEMIC_ROUTE_ENFORCE=1`)**: every backend tool call must carry a registered `plan_id`, and fallback calls also require a non-empty `route_reason`. Calls exceeding planned `max_backends` (distinct backends) or the server-bound `max_calls` (total calls) are rejected before reaching upstream.
- **Budget boundaries**: `max_backends` defaults to `2` (allowed `1`–`3`); some intents have lower hard caps (`2` for `doi_metadata`, `dataset_discovery`, and high-citation-pressure `citations`; `3` otherwise). Requests above the cap are clamped and marked `budget_clamped`. `max_calls` is bound by the server per intent (e.g., `1` for pure DOI metadata, `2` for DOI + open full text) and cannot be set via tool input.
- **Accounting and anti-bypass**: budget is charged only after passing all pre-dispatch guards; calls that pass but return `unconfigured` (missing credential) or `restart_required` (credential saved after process start) still consume `max_calls`. The registry is an in-process **128-entry LRU**: re-registering a non-evicted `plan_id` never resets its budget, and an evicted `plan_id` is always invalid (`ROUTE_PLAN_INVALID`). Budget exhaustion reports `ROUTE_BUDGET_EXCEEDED` (backend count) or `ROUTE_CALL_BUDGET_EXCEEDED` (call count).

## Environment variables

| Variable | Default | Description |
| --- | --- | --- |
| `ACADEMIC_MCP_CONFIG` | Auto-select working config or template | Path to the backend launch config file |
| `ACADEMIC_GATEWAY_STARTUP_TIMEOUT` | `60` | Backend process startup timeout (seconds) |
| `ACADEMIC_GATEWAY_CALL_TIMEOUT` | `120` | Per-call timeout (seconds); HTTP transport total deadline defaults to `0.75` of this |
| `ACADEMIC_ROUTE_ENFORCE` | `0` | Set to `1` to enable `plan_id` route guard |
| `ACADEMIC_SETUP_PROMPT` | Unset (enabled) | Set to `0` / `false` / `no` / `off` to force-disable daily prompts (overrides page toggle) |
| `ACADEMIC_SETUP_PORT` | `8765` | Setup page port (`1`–`65535`; invalid values fall back to `8765` during auto-prompt, but fail loudly for CLI `--port`) |
| `PYTHONUTF8` | — | Recommended `1` to avoid Windows encoding issues |

**Host connector environment overrides**: the packaged manifest `kimi.plugin.json` fixes `PYTHONUTF8=1`, `ACADEMIC_GATEWAY_STARTUP_TIMEOUT=300`, and `ACADEMIC_GATEWAY_CALL_TIMEOUT=300` in `mcpServers.academic-research.env` (making the transport deadline `225` seconds). When adding environment variables in your host connector config, edit the host `env` object as a whole to keep these three and append yours (for example, to disable daily prompts):

```json
"env": {
  "PYTHONUTF8": "1",
  "ACADEMIC_GATEWAY_STARTUP_TIMEOUT": "300",
  "ACADEMIC_GATEWAY_CALL_TIMEOUT": "300",
  "ACADEMIC_SETUP_PROMPT": "0"
}
```

## Optional `vendor/` offline fallback

A source checkout may include a `vendor/` directory that provides offline fallback when `mcp` / `pydantic` are missing. It is **not part of the wheel and not a runtime prerequisite**; if dependencies are installed via pip, you do not need it at all.

## Known limits

- **Platform verification**: Windows is the tested platform. macOS / Linux are **not tested on real hardware**; cross-platform support comes from pip wheel tag matching only.
- **Recall trade-off**: routing focuses on 2–3 preferred backends by default for latency and context efficiency. Systematic reviews or exhaustive recall tasks need explicitly broader retrieval beyond default plans.
- **Anonymous and partially-anonymous limits**: without a key, only `tavily_search` and `tavily_extract` work on Tavily (other tools return `unconfigured`). Keyless anonymous calls may hit upstream per-IP rate limits (e.g., Semantic Scholar, Tavily shared egress IPs).
- **Guard scope**: the route guard disciplines agent retrieval behavior; it **does not defend against malicious bypass**.
- **Multi-process architecture**: one child process per backend by design, not merged into a single process (trading footprint for fault isolation).

## License

Apache-2.0. See [LICENSE](https://github.com/bonesyear/Academic-Research-MCP/blob/main/LICENSE) and [NOTICE](https://github.com/bonesyear/Academic-Research-MCP/blob/main/NOTICE). The backend adapters in `servers/` are **behavioral ports** (rewritten request/response behavior) of several upstream MCP servers, with no upstream source redistributed; upstream names and licenses are listed in NOTICE.
