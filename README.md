# academic-research

**面向学术问答与文献调研的 MCP 网关**：一句自然语言问题，先离线规划检索路由与调用预算，再按需跨 11 个学术库（OpenAlex、PubMed、arXiv、Semantic Scholar 等）+ 2 个网页搜索源查文献、追引用、取合法开放全文。

- **一个入口接入 13 个源**：56 个后端工具 + `academic_route`（规划）与 `academic_status`（状态）共 58 个工具；纯 Python，**不需要 Node / npx**。
- **零凭据即可启动**：安装包不含任何 key 或邮箱；缺必填凭据时返回带申请入口和配置命令的「未配置」结果，而不是上游报错或伪装成空结果。
- **效率优先于穷举**：默认计划聚焦主后端与必要备选，避免全源轮询撑爆上下文、拖长尾延迟；是否强制按计划执行可开关。

> **English:** MCP gateway for evidence-grounded academic research: deterministic offline routing and budget guardrails across 11 scholarly APIs (OpenAlex, PubMed, arXiv, Semantic Scholar...) + 2 web search sources, with citation tracking and open-access full text. 58 tools, zero API keys required to start, pure Python (no Node). `pip install academic-research`

版本变更记录见 [CHANGELOG.md](https://github.com/bonesyear/Academic-Research-MCP/blob/main/CHANGELOG.md) 与 [GitHub Releases](https://github.com/bonesyear/Academic-Research-MCP/releases)（含每次发版的验证摘要）。

**目录**：[能做什么](#quickstart-what) · [快速开始](#quickstart) · [配置凭据](#credentials) · [各源与申请入口](#sources) · [路由门禁](#routing) · [环境变量](#env) · [已知边界](#limits) · [许可证](#license)

---

<a id="quickstart-what"></a>
## 能做什么

典型闭环（三步）：

1. **离线规划**：调用 `academic_route` 生成检索计划——意图、主/备数据源、`max_calls` / `max_backends` 预算与停止条件。**规划本身不发起任何上游请求，也不是证据**。
2. **按需检索**：按计划（或按明确指定的工具）调用后端检索、引文与全文工具；跨源交叉核对由 Agent 分次执行。
3. **基于证据作答**：区分证据层级（题录元数据 / 摘要 / 全文段落），而不是把摘要当全文结论。

- **摸清一个方向**：跨 OpenAlex / Semantic Scholar / PubMed / arXiv 等找代表文献、追被引与相关引用，区分预印本与正式发表版本。
- **核对一个论断**：拿到 PMID / PMCID 后用 `pubmed_fetch_fulltext` 读取 PMC 开放全文，用 `sections` / `max_sections` 定向读取指定章节，核对原文实验数字与摘要是否一致。
- **查开放获取与配套材料**：通过 Unpaywall / OpenAIRE 查合法开放获取位置与状态，通过 Europe PMC 查全文与预印本信息，通过 DataCite 发现相关数据集，用 Crossref / OpenCitations 补齐 DOI 与引文关系。

<a id="quickstart"></a>
## 快速开始

### 1. 安装

环境要求：Python `>=3.10`（Windows 为实测平台，详见[已知边界](#limits)）。依赖（`mcp`、`anyio`、`pydantic`）由 pip 自动安装。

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

<a id="credentials"></a>
## 配置凭据（统一网页）

任一「未配置」工具的返回体里都带 `apply_url` 与 `setup_command`，直接复制 `setup_command` 在终端执行即可；也可手动运行安装目录内的 `servers/academic_setup.py`：

```bash
python <安装目录>/academic_research/servers/academic_setup.py
```

可选参数：`--port N`、`--no-browser`（也可设环境变量 `ACADEMIC_SETUP_PORT`）。

> **关于说明首页的版本提示**：从 `1.0.5` 起（请以 [CHANGELOG](https://github.com/bonesyear/Academic-Research-MCP/blob/main/CHANGELOG.md) 与 PyPI 实际发布版本为准），打开链接会先显示一页**网关简介、优势与简化架构说明**（不填也不读取任何 key），点击「我已了解，进入凭据设置」再进入凭据表单；在 URL 后加 `&step=form` 可直达表单。`1.0.4` 及更早版本会直接打开凭据表单，属正常现象。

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

<a id="sources"></a>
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

<a id="routing"></a>
## 路由门禁

`academic_route` 离线产出确定性检索计划（意图、子目标、主备后端、停止条件）。计划本身不是证据，最终答案必须来自真实工具返回。

- **默认不强制**：`ACADEMIC_ROUTE_ENFORCE=0`，Agent 可按需直接调用后端工具，`academic_route` 作为检索规划建议。
- **开启强制（`ACADEMIC_ROUTE_ENFORCE=1`）**：每个后端工具必须携带已注册的 `plan_id`，调用回退（fallback）后端还需非空 `route_reason`；超出计划 `max_backends`（去重后端数）或服务端绑定的 `max_calls`（总调用数）的调用会在发往上游前被拒绝。
- **预算边界**：`max_backends` 入参默认为 `2`（允许 `1`–`3`）；部分意图有更低硬上限（`doi_metadata`、`dataset_discovery`、高被引压力的 `citations` 上限为 `2`，其余为 `3`），超限请求会被压缩并标注 `budget_clamped`。`max_calls` 由服务端按意图绑定（如纯 DOI 查询 `1`、DOI+全文 `2`），不接受入参覆盖。
- **记账时机与防绕过**：门禁通过后才记账；通过门禁但因缺凭据返回 `unconfigured` 或因启动后新存凭据返回 `restart_required` 的调用同样消耗 `max_calls`。注册表是进程内 **128 项 LRU**：同一 `plan_id` 未被淘汰时重注册不清零预算，被淘汰的 `plan_id` 一律判为无效（`ROUTE_PLAN_INVALID`）。预算耗尽分别报 `ROUTE_BUDGET_EXCEEDED`（源数）与 `ROUTE_CALL_BUDGET_EXCEEDED`（调用数）。

<a id="env"></a>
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

<a id="limits"></a>
## 已知边界

- **平台验证**：Windows 为实测平台；macOS / Linux **未在真机上验证**，跨平台能力仅来自 pip wheel 的平台匹配。
- **查全率取舍**：路由默认聚焦 2～3 个优选源，换取延迟与上下文效率；系统性综述、冷门文献穷举等“查全优先”任务需显式放宽范围。
- **匿名与部分匿名限制**：Tavily 在无 key 时只有 `tavily_search` / `tavily_extract` 可用，其余工具返回「未配置」；无 key 的匿名调用可能遇到上游按 IP 限流（如 Semantic Scholar、Tavily 共享出口 IP）。
- **门禁性质**：路由门禁用于规范 Agent 的检索行为，**不防御恶意绕过**。
- **多进程形态**：网关为每后端一个独立子进程，未合并为单进程（以此换取故障隔离）。

<a id="license"></a>
## 许可证

Apache-2.0，见 [LICENSE](https://github.com/bonesyear/Academic-Research-MCP/blob/main/LICENSE) 与 [NOTICE](https://github.com/bonesyear/Academic-Research-MCP/blob/main/NOTICE)。`servers/` 下的后端适配器是若干上游 MCP 服务的**行为移植**（请求/响应行为重写），未再分发上游源码；上游名称与许可证列在 NOTICE 中。
