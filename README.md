# academic-research

面向学术问答与文献调研的 MCP 网关：一句自然语言问题，自动规划检索路由与调用预算，跨 11 个学术库（OpenAlex、PubMed、arXiv、S2 等）+ 2 个网页搜索源查文献、追引用、取合法开放全文。58 个工具，零 API key 可启动、缺 key 给申请指引，纯 Python 无需 Node。pip install academic-research 即装即用。

- 11 个学术数据源 + 2 个网页搜索源（共 13 个后端）：56 个后端工具，外加 2 个网关工具（`academic_route` 规划、`academic_status` 状态）
- **零凭据即可安装启动**：安装包内不含任何 key 或邮箱；论文与作者检索、DOI 元数据、引文网络、数据集发现、合法开放获取全文一站接入
- 纯 Python，**不需要 Node / npx / npm 缓存**
- 缺少必填凭据的源会返回结构化的「未配置」结果（含申请入口与配置命令），而不是上游失败或空结果

**English overview:** MCP gateway for evidence-grounded academic research: route natural-language questions across 11 scholarly APIs (OpenAlex, PubMed, arXiv, S2...) + 2 web search sources with budget guardrails, citation tracking and open-access full text. 58 tools, zero API keys needed, pure Python. pip install academic-research

## 能做什么

典型闭环：先调 `academic_route` 生成离线检索计划（主/备数据源、`max_calls` / `max_backends` 调用预算、停止条件）→ 按计划调用后端检索、引文与全文工具 → 基于真实返回作答，并区分证据层级（题录元数据 / 摘要 / 全文段落），而不是让 agent 无差别在所有源上各搜一遍。

- **摸清一个方向**：跨 OpenAlex / Semantic Scholar / PubMed / arXiv 等找代表文献、追被引与相关引用，区分预印本与正式发表版本。
- **核对一个论断**：拿到 PMID / PMCID 后用 `pubmed_fetch_fulltext` 读取 PMC 开放全文，用 `sections` / `max_sections` 定向读取指定章节，核对原文实验数字与摘要是否一致。
- **查开放获取与配套材料**：通过 Unpaywall / OpenAIRE 查合法开放获取位置与状态，通过 Europe PMC 查全文与预印本信息，通过 DataCite 发现相关数据集，用 Crossref / OpenCitations 补齐 DOI 与引文关系。

版本变更记录见 [CHANGELOG.md](https://github.com/bonesyear/Academic-Research-MCP/blob/main/CHANGELOG.md) 与 [GitHub Releases](https://github.com/bonesyear/Academic-Research-MCP/releases)（含每次发版的验证摘要）。

## 环境要求

- Python `>=3.10`
- 不需要 Node.js
- 依赖（`mcp`、`anyio`、`pydantic`）由 pip 自动安装

## 安装

```bash
python -m venv .venv
# Windows: .venv\Scripts\activate   macOS/Linux: source .venv/bin/activate
pip install academic-research
```

从源码安装：

```bash
pip install .
```

## 启动

安装后可直接用控制台命令启动网关（stdio MCP 服务）：

```bash
academic-research
```

控制台命令不在 PATH 上时，用等价的模块形式：

```bash
python -m academic_research.launcher
```

MCP 客户端配置示例（把 `command` 指向 `academic-research`，`args` 留空）：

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

## 零凭据启动

安装包只携带**零凭据配置模板** `config/mcp.servers.template.json`。

- 启动时若安装目录里存在 `config/mcp.servers.json`，优先使用它；
- 否则自动回退到模板，因此**全新安装无需复制或改写任何配置文件即可启动**。
- 13 个后端进程全部就绪；`academic_status` 会报告每个后端的状态、缺哪个凭据、申请入口，以及哪些工具可匿名使用。
- 需要凭据但尚未配置的源不会让网关启动失败，也不会假装返回空结果。

## 配置凭据（统一网页）

任一「未配置」工具的返回体里都带 `apply_url` 与 `setup_command`，直接复制 `setup_command` 执行即可，它指向安装目录内的 `servers/academic_setup.py`：

打开链接后先显示一页网关简介、优势与简化架构说明（不填也不读取任何 key），点击「我已了解，进入凭据设置」再进入凭据表单；在 URL 后加 `&step=form` 可直达表单页。

```bash
python <安装目录>/academic_research/servers/academic_setup.py
```

可选参数：`--port N`、`--no-browser`（也可用环境变量 `ACADEMIC_SETUP_PORT`）。

配置页的安全边界：

- 只绑定回环地址 `127.0.0.1`，默认端口 8765；端口被占用时**报错退出，绝不静默换端口**
- 一次性页面链接 token 鉴权（只保护本页表单提交，与填写的 API key / token 无关），URL 里的链接 token 不写任何日志
- 提交的值不回显，页面 `no-store`、`no-referrer`
- 填完即关闭

凭据写入用户级目录 `~/.academic-research/credentials.json`，**不在安装目录内**，因此升级或重装不会覆盖，也不会随包分发。保存后需要重启 MCP 连接器才生效。

### 每日自动弹页与关闭开关

只要还有未填写的非 PubMed 字段（含 OpenAlex / Semantic Scholar 等只影响速率的可选 key），网关会在每天第一次调用工具时自动打开配置页提醒一次；除 PubMed 可选 key 外全部就绪后不再弹出。**PubMed 的 `NCBI_API_KEY` 例外**：它放在配置页表单最后（「PubMed 可选 key」区，位于「无需凭据」之后），无 key 可正常检索，**留空不会触发每日弹页，也不消耗当日提醒标记**（当天若其他非 PubMed 字段变为缺失，仍会正常提醒）。想彻底关掉可任选其一：

- **页面开关**：配置页顶部「不再自动弹出」，只写标记文件 `~/.academic-research/.setup_prompt_disabled`，不影响凭据、不关闭当前页面；再点「重新开启每日提醒」即恢复。
- **环境变量**：给网关设 `ACADEMIC_SETUP_PROMPT=0`（也接受 `false` / `no` / `off`），适合无浏览器环境。它强制关闭，优先级高于页面开关，页面会如实显示「正在强制关闭」。

## 各源与申请入口

| 源 | 凭据 | 是否必需 | 申请入口 |
| --- | --- | --- | --- |
| OpenAlex | `OPENALEX_API_KEY` | 选填（只影响速率） | https://help.openalex.org/api/authentication/ |
| Semantic Scholar | `SEMANTIC_SCHOLAR_API_KEY` | 选填（只影响速率） | https://www.semanticscholar.org/product/api |
| PubMed | `NCBI_API_KEY` | 选填（只影响限速：3→10 次/秒；不填不触发每日弹页） | https://account.ncbi.nlm.nih.gov/ |
| arXiv | 无 | 不需要 | — |
| Crossref | 无（联系邮箱只影响 polite pool） | 不需要 | — |
| CORE | `CORE_API_KEY` | **必需** | https://core.ac.uk/services/api |
| Europe PMC | 无 | 不需要 | — |
| OpenAIRE | `OPENAIRE_REFRESH_TOKEN` | 选填 | https://graph.openaire.eu/docs/apis/authentication/ |
| DataCite | 无 | 不需要 | — |
| Unpaywall | 联系邮箱（`ACADEMIC_CONTACT_EMAIL` / `UNPAYWALL_EMAIL` / `OPENALEX_DEFAULT_EMAIL` 任一） | **必需** | https://unpaywall.org/products/api |
| OpenCitations | `OPENCITATIONS_ACCESS_TOKEN` | 选填 | https://opencitations.net/accesstoken |
| Tavily | `TAVILY_API_KEY` | **必需**（`tavily_search` / `tavily_extract` 可匿名） | https://tavily.com/ |
| Serper | `SERPER_API_KEY` | **必需** | https://serper.dev/ |

统一联系邮箱由配置页一次写入，适配器按 `ACADEMIC_CONTACT_EMAIL` → `UNPAYWALL_EMAIL` → `OPENALEX_DEFAULT_EMAIL` 顺序解析；它会随 User-Agent 发往全部后端主机，并作为 `email` 查询参数发往 Unpaywall、NCBI E-utilities 与 PMC。**本包不含任何硬编码默认邮箱。**

### OpenAIRE refresh token 与轮换缓存

- **要填的是 refresh token（离线令牌），不是 Personal access token**。个人页面顶部的 access token 有效期只有约 1 小时，填进去换票会被拒；请打开 https://develop.openaire.eu/personal-token （首次使用先完善 https://develop.openaire.eu/personal-info ），点击 **Get a refresh token** 并复制其返回的 refresh token（有效期约 1 个月）。官方规则：**再次点击会签发新 token 并使先前签发的 refresh token 失效**。不填也可匿名搜索，填 token 只用于提高速率额度。
- **正常轮换**：后端用 refresh token 换短期 access token，并把上游轮换后的新 refresh token 原子写入用户级缓存 `~/.academic-research/openaire_token_cache.json`（权限 `0600`；若进程环境变量 `OPENAIRE_TOKEN_CACHE` 非空则按该路径读写）。缓存里的轮换结果是该次签发的最新值，正常情况下**优先于凭据文件里的初始值**。
- **改填新 token 时自动清缓存**：在配置页提交**非空且与凭据文件现有值不同**的 `OPENAIRE_REFRESH_TOKEN` 时，`credentials.json` 保存成功后立即删除上述缓存文件（`OPENAIRE_TOKEN_CACHE` 指向的路径也一并清理）。值未变、字段留空或保存失败时不删缓存；缓存清理本身失败不会把已成功的保存变成报错。若在配置页之外直接手动编辑 `credentials.json`，请自行删掉 `openaire_token_cache.json` 再重连。
- **缓存失效时回退凭据文件**：当缓存里的 refresh token 被上游以明确 4xx（不含 429）拒绝时，后端会尝试一次凭据文件中的 `OPENAIRE_REFRESH_TOKEN`；若成功，会把轮换出的新 token 写回缓存实现自愈。网络超时、429 或 5xx 不会换试下一个候选（避免上游已轮换时重放别的 token）。若手动粘贴了新 token 但缓存与凭据文件两份都无效，仍会匿名降级。
- **`openaire_search` 的 `authentication` 状态**（返回键集合不变）：`token`（已用 token 鉴权）、`anonymous`（未配置 token 的普通匿名查询）、`anonymous (refresh token rejected)`（候选 refresh token 均被上游 4xx 拒绝）、`anonymous (token exchange unavailable)`（换票超时/429/5xx 等暂时失败）、`anonymous (expired token ignored)`（搜索接口报 token 过期或 401/403，去掉 Authorization 重试匿名）。`academic_status` 的 `credential_state` 只检查本地是否已填值，不代表上游 token 当前有效。
- **生效范围**：保存凭据后需要**重启/重连 MCP 连接器**才会以新环境变量拉起后端子进程；已在运行的后端进程不会自动感知新 key。

## 路由门禁

`academic_route` 离线产出确定性检索计划（意图、子目标、主备后端、停止条件），不发起任何上游请求。计划本身不是证据，最终答案必须来自真实工具返回。

- 默认**不强制**：`ACADEMIC_ROUTE_ENFORCE=0`，可按需直接调用后端工具。
- 设为 `ACADEMIC_ROUTE_ENFORCE=1` 后，每个后端工具都必须携带已注册的 `plan_id`，回退后端还需非空 `route_reason`；超出计划 `max_backends`（去重后端数）或服务端绑定的 `max_calls`（总调用数）的调用会在发往上游之前被拒绝。
- 预算在七道 pre-dispatch 门禁**之后**记账：通过门禁但因缺凭据返回 `unconfigured` 或因启动后新存凭据返回 `restart_required` 的调用同样消耗 `max_calls`（防止靠旧状态绕过预算）。注册表是进程内 **128 项 LRU**：同一 `plan_id` 在未被淘汰时重注册不清零预算；被淘汰的 `plan_id` 一律判为无效，绝不静默重新放行。

## 环境变量

| 变量 | 默认 | 作用 |
| --- | --- | --- |
| `ACADEMIC_MCP_CONFIG` | 自动选择工作配置或模板 | 指定配置文件路径 |
| `ACADEMIC_GATEWAY_STARTUP_TIMEOUT` | `60` | 后端进程启动超时（秒） |
| `ACADEMIC_GATEWAY_CALL_TIMEOUT` | `120` | 单次工具调用超时（秒） |
| `ACADEMIC_ROUTE_ENFORCE` | `0` | 设为 `1` 开启 plan_id 门禁 |
| `ACADEMIC_SETUP_PROMPT` | 未设置（开启） | 设为 `0` / `false` / `no` / `off` 关闭每日自动弹页（优先级高于页面开关）；设置页按钮写入 `~/.academic-research/.setup_prompt_disabled` 同样可关闭 |
| `ACADEMIC_SETUP_PORT` | `8765` | 设置页监听端口（`1`–`65535` 整数；非法值在弹页时回退 `8765`，命令行 `--port` 非法则直接报错） |
| `PYTHONUTF8` | — | 建议设为 `1`，避免 Windows 下的编码问题 |

每日弹页在仍有需提醒的未配置项（不含 PubMed 可选 key）时每天首次调用工具唤起一次临时设置页（自动唤起的页面闲置 `1800` 秒自动退出；手动 `python servers/academic_setup.py` 启动默认不超时，填完保存后本次页面链接失效并关闭服务）。浏览器未能自动打开时，页面会把带 token 的完整 URL 以 `0600` 权限写入 `~/.academic-research/setup_url.txt`（服务关闭时删除），供无头/远程桌面手动打开。

**宿主连接器覆盖环境变量**：打包清单 `kimi.plugin.json` 在 `mcpServers.academic-research.env` 里固定了 `PYTHONUTF8=1`、`ACADEMIC_GATEWAY_STARTUP_TIMEOUT=300`、`ACADEMIC_GATEWAY_CALL_TIMEOUT=300`。在宿主（如 Qoder 连接器配置）里加环境变量时，把宿主 env 表整体编辑为保留这三项并追加所需变量（例如关闭每日弹页）：

```json
"env": {
  "PYTHONUTF8": "1",
  "ACADEMIC_GATEWAY_STARTUP_TIMEOUT": "300",
  "ACADEMIC_GATEWAY_CALL_TIMEOUT": "300",
  "ACADEMIC_SETUP_PROMPT": "0"
}
```

弹页子进程由网关以当前解释器分离启动；网关自身每次调用工具都会在后台线程检查一次是否需要弹页，不会在保存凭据后自动重启后端——页面提示的「重启 MCP 连接器」仍然必需。

## 可选：`vendor/` 离线加速

源码检出里可能带一个 `vendor/` 目录，用于在缺少 `mcp` / `pydantic` 时离线兜底。它**不是安装包的一部分，也不是运行时前提**；已通过 pip 安装依赖时完全不需要它。

## 已知边界

- macOS / Linux **未在真机上验证**，跨平台能力仅来自 pip wheel 的平台匹配；Windows 为实测平台。
- Tavily 在无 key 时只有 `tavily_search` / `tavily_extract` 可用，其余工具会返回「未配置」；无 key 的匿名调用可能遇到上游按 IP 限流。
- 路由门禁用于规范 Agent 的检索行为，**不防御恶意绕过**。
- 网关保持多进程形态（每个后端一个子进程），未合并为单进程。

## 许可证

Apache-2.0，见 [LICENSE](LICENSE) 与 [NOTICE](NOTICE)。`servers/` 下的后端适配器是若干上游 MCP 服务的**行为移植**（请求/响应行为重写），未再分发上游源码；上游名称与许可证列在 NOTICE 中。
