# 版本变更记录

已发布版本 `1.0.0`–`1.0.5.post1` 的完整发布说明与验证记录见 [GitHub Releases](https://github.com/bonesyear/Academic-Research-MCP/releases)。后续版本每次发版同步更新本文件，并在 GitHub Release 中沿用同一结构：先写用户关心的行为变化与分类变更，再给验证结果摘要，完整验证审计记录放入 Release 的 `<details>` 折叠块保留。

## 1.0.5.post1（2026-12-24）

自 `1.0.5` 以来的纯文档对齐 post 版本（版本提交 `a660ca8`，PyPI 实际上传完成于 `2026-12-25`）。**当前状态：已打轻量 tag `v1.0.5.post1`（指向版本提交 `a660ca8`，从未移动）、已发布 GitHub Release `v1.0.5.post1`（`latest`，仅 1 个 canonical wheel 附件）并已上传 PyPI `1.0.5.post1`、完成发布后验证**；完整发布说明与验证记录见 [GitHub Release v1.0.5.post1](https://github.com/bonesyear/Academic-Research-MCP/releases/tag/v1.0.5.post1)。

### 发布验证与 PyPI 发布记录摘要

- **打 tag / 上传 PyPI 前门禁（在版本提交 `a660ca8` 的干净 `git archive` 上完成）**：L1 在 Python `3.12.13`、隔离 `HOME`/`USERPROFILE`、非回环 socket 拦截下，干净外部 `mcp 1.30.0`（无 `vendor/`）与同 archive 加 `vendor/`（vendored `mcp 1.28.0`，已断言从 `vendor/` 加载）两种模式均 **652/652** 通过（0 失败/0 错误/0 跳过）。发布 wheel **32 项**（25 个非 `dist-info` 文件、148,484 字节、0 `vendor/`、无 sdist），`scan_wheel` 0 命中，`twine 7.0.0` `twine check` 通过；`METADATA` 正文 LF 与 `README_PYPI.md` 完全一致。与 PyPI `1.0.5` 正式 wheel 逐文件对比仅 `kimi.plugin.json` 与 `academic_research_mcp_server.py` 各 1 行版本号及 `METADATA`/`RECORD` 变化（运行时逻辑零变化），25 个非 `dist-info` 文件 LF 归一化后与 `git show a660ca8:<path>` 一致（未声称原始 CRLF 字节相等）。用官方 `readme-renderer==46.0`（`comrak 0.0.16`、`nh3`）+ 模拟 `camoify` 实测 `README_PYPI.md` **56 个页内锚点 0 断链**、`<source>` 0、`<details>` 4 组全保留。85 个受控文件 `scan_text` 共 66 处既有命中（`tests/` 合成样例与父提交已有的公开哈希串），按 `(file, label)` 统计与父提交 `11eb04a` 完全一致、**0 新增**（`README_PYPI.md` 0 命中）。CodeQL `Analyze (python)` 与 `update-pip-graph` 在 `a660ca8` 上均 `completed/success`。隔离安装 wheel 冒烟 `serverInfo.version=1.0.5.post1`、58 工具、13/13 后端进程 `ready`。因运行时代码与 `1.0.5` 经 wheel diff 证明一致，未重跑 L2–L4；`kimi.plugin.json` 外部 `$schema` 地址 DNS 不可达未做在线校验。
- **PyPI 发布与发布后验证（2026-12-25）**：用户在本人终端用 twine `7.0.0` 上传上述 canonical wheel（助手未接触 token、未代为上传），PyPI 记录上传时间 `2026-12-25T02:41:08Z`（UTC），仅 1 个 wheel 文件、无 sdist。带 `?cb=` 防缓存参数每 15 秒轮询：轮询 1（`+4.97s`）版本化 JSON 已生效但未带版本号 JSON 与 Simple 索引仍有 `1.0.5` 缓存；轮询 2（**`+25.91s`**）未带版本 JSON、版本化 JSON、Simple HTML、Simple JSON 四面全部收敛到 `1.0.5.post1`，`pip index versions --no-cache-dir` 同步显示 `1.0.5.post1` 最新。PyPI 实下文件 sha256（`bd7b5b…`）与 GitHub Release 附件 `digest`、本地 canonical wheel 三方一致。PyPI `info.description` 与 `README_PYPI.md` 一致并经 `readme-renderer[md]==46.0` 复算 56 锚点 0 断链（PyPI HTML 页直抓返回 Fastly JS 挑战，未声称肉眼浏览器核对）。全新 Python `3.12.13` venv 未固定版本 `pip install --no-cache-dir academic-research` 装到 `1.0.5.post1`（外部 `mcp 1.30.0`），隔离 HOME 冒烟 `serverInfo.version=1.0.5.post1`、58 工具、13/13 进程 `ready`、隔离 HOME 无凭据文件生成；真实凭据库与 OpenAIRE 缓存 sha256 前后未变。tag `v1.0.5.post1` 保持在 `a660ca8` 未移动，GitHub Release 已追加 `Post-publication verification` 段。

### 行为变化与升级须知

- **运行时功能代码零变化**：网关路由、预算门禁、凭据逻辑、工具数量（56 个后端 handler / 58 个公开工具）与所有后端实现与 `1.0.5` 完全一致，唯一代码差异是 `servers/academic_research_mcp_server.py` 中 MCP `serverInfo.version` 字符串改为 `1.0.5.post1`。已安装 `1.0.5` 的用户升级后功能行为不变。
- **版本号升至 `1.0.5.post1`**：`pyproject.toml`、`kimi.plugin.json` 与 `create_server` 的 `version` 同步更新（PEP 440 规范化为 `1.0.5.post1`，`pip install -U academic-research` 可从 `1.0.5` 正常升级）。
- **PyPI 包说明改用 `README_PYPI.md`**：已上传 PyPI 的 `1.0.5` 描述不可原地修改，因此按 PEP 440 以 post 版本发布与 GitHub 仓库同步的 README 内容。

### 改进

- **新增仓库根目录 `README_PYPI.md` 作为 PyPI 专用说明**：`pyproject.toml` 改为 `readme = { file = "README_PYPI.md", content-type = "text/markdown" }`，GitHub 的 `README.md` 保持原样不动。内容同步 `main`（含 PR #5 架构说明与架构图），并针对 PyPI 的 Warehouse/`readme-renderer` 渲染与 `nh3` 清洗规则适配：目录与顶部/底部跳转链接直接指向渲染后的真实标题 slug（PyPI 会把 `href="#..."` 加上 `user-content-` 前缀而不改 `<a id>` 的 `id`，原写法会断链）；架构图 `<picture>` 改为单张 `<img>`（PyPI 清洗会剥离 `<source>`，明暗色自适应在 PyPI 端统一回退为浅色图）；修正架构图凭据链路图注描述；顶部与英文段首标注 PyPI 专用版本说明。`README_PYPI.md` 位于仓库根目录，不进入 wheel 包内文件，只写入 `.dist-info/METADATA` 正文。

## 1.0.5（2026-12-24）

自 `1.0.4` 以来的变更（说明首页来自 PR #2 提交 `7a8233a`，前置首页指引修复来自 `01aab51`，合并提交 `224fdff`，版本提交 `7ab74af`）。**当前状态：已打轻量 tag `v1.0.5`（指向版本提交 `7ab74af`）、已发布 GitHub Release `v1.0.5` 并上传 PyPI `1.0.5`**；完整 L1–L5 审计记录、完整发布说明与发布后验证明细见 [GitHub Release v1.0.5](https://github.com/bonesyear/Academic-Research-MCP/releases/tag/v1.0.5)。

### 行为变化与升级须知

- **本地凭据配置页默认先显示「使用说明首页」**：`GET /?token=...`（含每日自动弹窗链接与 `setup_command` 打印的链接）不再直接打开凭据表单，而是先展示网关简介、优势与简化架构图；点击「我已了解，进入凭据设置」或在 URL 后加 `&step=form` 进入凭据表单。表单页新增「← 返回网关介绍与架构说明」链接，可双向往返。浏览首页或表单页（GET）均**不会消耗一次性 token**，token 仍仅在 POST 保存成功后清空并关闭服务。表单字段与保存语义（含留空不覆盖已存值）不变；每日自动弹窗频率、PubMed 的 `NCBI_API_KEY` 留空豁免、「不再自动弹出」开关与 `ACADEMIC_SETUP_PROMPT=0` 环境变量均保持不变。需要绕过首页直达表单的自动化脚本或用户可把 URL 改为带 `&step=form`。
- **`unconfigured` 返回的 `message` 文案更新**：由原先的 `then run setup_command or edit credentials_path` 改为说明 `setup_command` 链接会先打开说明首页、点击按钮或加 `&step=form` 进入表单。`payload` 的 JSON 字段与 `setup_command` 值本身不变；若有外部代码对 `message` 做整串精确匹配需同步调整（本仓库测试仅断言子串并新增 `&step=form` 断言）。
- **版本号升至 `1.0.5`**：`pyproject.toml`、`kimi.plugin.json` 与网关 `create_server` 的 `version`（MCP `serverInfo.version`）同步更新；`pyproject.toml` 的 `description` 维持 1.0.4 文案未改。

### 改进

- **配置页前置说明首页**：步骤条（认识这个网关 → 填写凭据（可选） → 重启连接器生效）、网关简介与参数栏、4 项优势与 1 条查全率取舍说明、内联 SVG 检索主链路（Data plane）与凭据写入/环境注入链路（Config plane）架构图；页面 0 JavaScript、0 外部字体/图片/链接，兼容原 `default-src 'none'; style-src 'unsafe-inline'` CSP。匿名可用源数（当前 10/13）由凭据源类型与必填规则动态计算，首页不回显任何已存凭据值；`Referrer-Policy: no-referrer`、`Cache-Control: no-store`、`X-Frame-Options: DENY` 与回环绑定保持不变。部分数字文案（如 13 源、11 学术 + 2 网页、58 工具、默认端口 `8765`）为当前事实的静态展示，未来增减源/工具或改端口时需同步维护。
- **Agent 指引同步**：`skills/academic-research/SKILL.md` 引导用户运行 `setup_command` 时同步说明前置说明首页与 `&step=form` 直达方式，避免用户打开后未见输入框时 Agent 误判。

### 发布验证摘要（打 tag 与上传 PyPI 前在版本提交 `7ab74af` 上完成）

- **L1 / L5 / CodeQL**：L1 在干净 `git archive`（无 `vendor/`、外部 `mcp 1.30.0`）与同 archive 加 `vendor/`（vendored `mcp 1.28.0`）两种模式下均 **652/652** 通过（0 失败/0 错误/0 跳过，Python 3.12.13、非回环 socket 拦截、隔离 HOME/USERPROFILE，含说明首页与 `&step=form` 断言）。发布 wheel 32 项（0 `vendor/`、不含 `CHANGELOG.md`）、`twine check`（`twine 7.0.0`）通过，25/25 个非 dist-info 文件 LF 归一化后与 `git show 7ab74af:<path>` 完全一致（未声称原始 CRLF 字节相等）。80 个受控文件 `scan_text` 仅 56 处 `tests/` 合成样例及 `CHANGELOG.md:50` 既有公开 1.0.4 wheel sha256（`long hex secret` 规则，非凭据）命中。版本提交 `7ab74af` 的 CodeQL `Analyze (python)` 与 `update-pip-graph` 均 `completed/success`。
- **L2 真实上游（证据层级：检索/元数据/引用列表，另实测 `pubmed_fetch_fulltext`（2 篇真实 PMC OA 文章，`compact_authors` 默认 `list` / `True` 时 `str`）与 `europepmc_get_fulltext`（1 篇真实 PMC OA 文章，`isError=false`，全文按请求截断至 6000 字符）全文；`core_get_output` 全文探针用真实 `core_search` id 调用在 `186.67s` 后返回上游 `error` 字段未成功，故 CORE 证据仅限检索/元数据）**：有 key 组首轮 **12/13** 返回真实数据，披露性重测一次后 **13/13**（arXiv 首轮 `67.11s` 上游 `429`、重测 `65.61s` 成功；OpenAIRE `authentication="token"`；有 key Tavily `0.91s` 成功）；**「零凭据匿名测试组（故意不带 key）」** 首轮与重测均 **8/10**，失败的两个源为 Semantic Scholar（匿名 429，`39.84s` / `42.5s`）与 Tavily（匿名共享出口 IP 免 key 限流 `too many keyless`，`0.80s` / `2.84s`），而**同一后端的有 key Semantic Scholar 首轮成功（`19.61s`）且同一后端的有 key Tavily 首轮成功（`0.91s`）**（匿名 OpenAIRE `authentication="anonymous"`，匿名 PubMed 返回 10 PMID + 5 摘要）。CORE、Unpaywall、Serper 无凭据 `unconfigured` 信封 3/3 规范且 `message` 均含 `&step=form` 并提及说明首页；匿名 HOME 未创建 `credentials.json`；默认省略 `summary_count` 返回 10 PMID + 5 摘要、显式 `0` 返回 10 PMID + 0 摘要。0 凭据/邮箱/stderr 泄漏，真实凭据库与 OpenAIRE 缓存哈希未变。
- **L3 严格演练（Windows 本机隔离环境模拟，非物理第二台机器）**：零配置 Part A 通过；随机非 `8765` 端口（`15364`）下裸 GET 说明首页（内联 SVG、精确步骤文案、0 `<form>`、安全响应头齐全、无凭据回显）与 `&step=form` 表单（含返回首页链接）双向可达，GET 不消耗 token、错 token `403`、未知 `step` 回首页；POST 8 个非 PubMed 字段且留空 `NCBI_API_KEY` 后返回 `200`、进程退出 `rc=0`、旧链接连接被拒（`URLError:ConnectionRefusedError`）、隔离库字段一致且 `NCBI_API_KEY` 为空、OpenAIRE 缓存保存后失效（Fix 1）；`maybe_prompt` 4 例全过（仅缺 PubMed key 不弹窗 `popen_calls=0` 且不写当日标记、缺 `CORE_API_KEY` 两次同日调用共弹 1 次、`ACADEMIC_SETUP_PROMPT=0` 与 `.setup_prompt_disabled` 均关闭弹窗）；新网关 5 个实时调用首轮全成功；损坏 OpenAIRE 缓存经 store 中 refresh token 回退自愈（Fix 2，`authentication="token"`、`1.64s` 成功，但该次未重写缓存文件 `cache_rewritten_valid_json=false`）；0 泄漏，真实凭据库与缓存哈希未变。
- **L4 宿主采纳（Qoder Desktop 真实宿主、临时候选连接器 + 候选 venv 运行 `1.0.5` wheel，`ACADEMIC_ROUTE_ENFORCE=1`，打 tag 前完成，未做云端安全扫描）**：提示词只点名候选连接器（无工具名/`academic_route`/`plan_id` 提示）、不追问重发（每会话恰 1 条非 system 用户消息、assistant `completed`）下 **2/2** 个新会话 `ADOPTED`：S1 调 3 次后端（2 个后端，`max_calls=3` 用满后明确声明不再单独查 CrossRef）返回 40 条真实记录并选出 5 篇真实文献；S2 在 PubMed 单后端调 4 次（`max_calls=5` 内，含全文调用）返回 UKPDS 34（PMID `9742977`）及 2 篇真实 PMC OA 全文与对应指标。候选侧登记 2 个 plan 且预算限制生效；测后临时连接器已删除、进程已断开、连接器总数恢复为 14，原 `academic-research` 连接器配置与 `sourceRevision` 逐字节恢复原值。
- **平台与硬件边界**：仅在 Windows x64 实测；macOS 与 Linux 未在真实硬件测试（wheel 为跨平台 `py3-none-any`）。L3 为本机隔离配置模拟，非独立物理第二台机器。L4 两例会话内各有一次本地 Bash 辅助脚本非致命编码/字段解析报错，随后均在同会话后续步骤完成核验（详见 Release 完整记录）。

### 发布后验证（PyPI）

- `academic-research==1.0.5` 于 `2026-12-24T06:09:03.258411Z`（UTC）由用户通过 twine（`7.0.0`）上传至 PyPI，仅 wheel 单文件（`academic_research-1.0.5-py3-none-any.whl`，`140217` 字节），`Requires-Python >=3.10`，`Apache-2.0`，PyPI 页面 Summary 与 `1.0.4` 一致未变。
- PyPI 四面（未带版本号 JSON、带版本号 JSON、HTML simple、JSON Simple API，均带 `?cb=` 防缓存参数）及 `pip index versions --no-cache-dir` 在第 2 次轮询（自轮询开始 `36.83s`，距第 1 次结束约 `12.6s`）全部收敛到 `1.0.5`（第 1 次轮询 `24.27s` 时未带版本号 JSON 仍为 `1.0.4`，而 HTML simple 与 `pip index` 已见 `1.0.5`）。PyPI `digests.sha256`（HTML `#sha256=` 与 Simple JSON `hashes.sha256` 亦一致）、GitHub Release 资产 `digest` 与本地规范 wheel 三方 sha256 完全一致：`a9111b908174d46b1ea1034bc43d95154accf32ea5b8ab030e10df55d0680758`（`140217` 字节）。
- 全新 Python 3.12.13 venv 与全新空 HOME 下非固定 `pip install --no-cache-dir academic-research`（`56.09s`）装到 `1.0.5`（外部 `mcp 1.30.0`）：无 `vendor/`、`config/` 仅 `mcp.servers.template.json`、空 HOME 网关未创建 `credentials.json`；网关 `serverInfo.version=1.0.5`、58 个公开工具、`tool_count=56`、13/13 后端进程 `status="ready"`（空凭据库下 `credential_state` 另计为 5 `degraded` / 4 `ready` / 4 `unconfigured`），`academic_route` 返回 `plan_id`；默认省略 `summary_count` 实调 PubMed 首轮 `1.86s` 返回 10 个 PMID 与 5 条摘要（匿名 NCBI，`isError=false`）。
- 在 PyPI 安装出的 `servers/academic_setup.py` 上以隔离 HOME + 合成凭据 + 随机非 `8765` 端口实测：裸 GET `200` 说明首页（SVG、精确步骤标签、0 `<form>`、CSP `default-src 'none'` 等安全头齐全）、`&step=form` `200` 表单与返回链接、错 token `403`、重复 GET `200`（不消耗 token）、POST 8 个非 PubMed 字段（含新 OpenAIRE token）且 `NCBI_API_KEY` 留空返回 `200` 并 `rc=0` 退出、Fix 1 OpenAIRE 缓存失效、字段落盘一致且 `NCBI_API_KEY` 仍为空、关闭后旧链接 `URLError:ConnectionRefusedError`、GET/POST 0 合成凭据或邮箱回显；网关 stderr 0 真实密钥泄漏，真实凭据库与 OpenAIRE 缓存 sha256 哈希未变。回填本节与 Release 后复核：Release 资产仍 1 个且 `digest`/`size` 不变，轻量 tag `v1.0.5` 仍指向 `7ab74af`，`releases/latest` 仍为 `v1.0.5`。

Compare: https://github.com/bonesyear/Academic-Research-MCP/compare/v1.0.4...v1.0.5

## 1.0.4（2026-12-23）

自 `1.0.3` 以来的变更（代码与文档改动见提交 `528a664`、`7d1eb15` 及版本提交 `3dfbdb8`）。完整 L1–L5 审计记录与发布后验证记录见 [GitHub Release v1.0.4](https://github.com/bonesyear/Academic-Research-MCP/releases/tag/v1.0.4)。

### 行为变化与升级须知

- **`pubmed_search_articles` 的 `summary_count` 默认值由 `0` 改为 `5`**：不传参时默认多发起 1 次上游 `esummary` HTTP 请求（每次搜索由 1 次上游请求变为 2 次，NCBI 侧请求与速率占用相应增加；网关 route 预算仍计 1 次工具调用），并返回最多 5 条精简摘要。需要旧的「只返回 PMIDs」行为时，显式传 `summary_count=0`（允许范围仍为 `0–50`）。
- **`pubmed_fetch_fulltext` 新增可选参数 `compact_authors: bool = False`**：默认 `False` 时 `authors` 返回结构完全不变（作者对象列表，含 `{lastName, givenNames}` 或 `{collectiveName}`）。显式传 `True` 时 `authors` 字段类型变为 `str`（前 3 位作者的 `Given Last`，超过 3 位追加 `, et al.`；团体作者取 `collectiveName`），解析该字段的代码需按字符串处理。

### 改进

- **PubMed 路由提示改为首轮宽查询**：`academic_route` 返回的 `query_strategy.pubmed.filters` 改为建议首轮只用核心主题/药物词，结果过多或确需精确时再逐步加 study type、人群、作者、期刊、日期过滤；带过滤条件返回 0 结果时去掉过滤重试。原有的 `do not extrapolate across drugs/populations` 约束保留。该提示是给模型的软建议，不是强制硬约束。

### 发布验证摘要（打 tag 与上传 PyPI 前在版本提交 `3dfbdb8` 上完成）

- **L1 / L5 / CodeQL**：L1 在 vendored `mcp 1.28.0` 与干净 `git archive`（无 `vendor/`、`mcp 1.30.0`）两种模式下均 **648/648** 通过（Python 3.12.13、非回环 socket 拦截、隔离 HOME/USERPROFILE）。发布 wheel 32 项 0 凭据/0 邮箱/0 禁入项，`twine check` 通过，25 个非 dist-info 文件 LF 归一化后与 `git show HEAD:` 完全一致；80 个受控文件 `scan_text` 0 非测试发现（55 处均为 `tests/` 内合成样例）。CodeQL `Analyze (python)` 与 `update-pip-graph` 均 `completed/success`。
- **L2 真实上游（证据层级：检索/元数据/引用列表，另在 2 篇真实 PMC 开放获取文章上实测 `pubmed_fetch_fulltext` 全文与摘要；`europepmc_get_fulltext`、`core_get_output` 本轮未测）**：有 key 组首轮 **12/13** 返回真实数据，披露性重测一次后 **13/13**（`core_search` 首轮 `159.33s` 上游读超时，重测 `7.33s` 成功；OpenAIRE `authentication="token"`；有 key Tavily `1.05s` 成功）；**「零凭据匿名测试组（故意不带 key）」** 首轮与重测均 **9/10**，唯一失败的 Tavily 免 key 为上游共享出口 IP 限流（`Too many keyless requests from this IP address...`，`0.30s` / `0.28s`），而**同一后端的有 key Tavily 成功（`1.05s`）**（匿名 Semantic Scholar 首轮 `27.91s` 成功，匿名 OpenAIRE 为 `authentication="anonymous"`）。CORE、Unpaywall、Serper 无凭据 `unconfigured` 信封 3/3 规范。1.0.4 新特性全部实测符合；0 凭据/邮箱/stderr 泄漏，真实凭据库与 OpenAIRE 缓存哈希未变。
- **L3 严格演练（Windows 本机隔离环境模拟，非物理第二台机器）**：零配置 Part A 通过；设置页提交 8 个非 PubMed 字段并留空 `NCBI_API_KEY` 后 GET/POST `200`、进程正常退出（`rc=0`）、旧 token 链接连接被拒（`URLError`）、隔离库字段一致且 `NCBI_API_KEY` 为空、OpenAIRE 缓存保存后失效（Fix 1）；仅缺 PubMed key 不弹窗（`pop_calls=0`）而缺 `CORE_API_KEY` 正常提醒（`pop_calls=1`）；新网关 5 个实时调用首轮全成功，损坏缓存回退自愈（Fix 2，`authentication="token"`、`cache_healed=true`）；0 泄漏，真实凭据库与缓存哈希未变。
- **L4 宿主采纳（`ACADEMIC_ROUTE_ENFORCE=1`，未做云端安全扫描）**：临时用户级候选连接器上 **2/2** 个新会话 `ADOPTED`（提示词只点名候选连接器、无工具名或 plan 提示、未追问重发、各仅 1 条用户消息）；后端调用均在各自 plan 预算内完成并返回真实结果。测后临时连接器已删除、连接器列表恢复为 14 个、原 `academic-research` 连接器配置与 `sourceRevision` 字节级恢复。
- **平台与硬件边界**：仅在 Windows x64 实测；macOS 与 Linux 未在真实硬件测试（wheel 为跨平台 `py3-none-any`）。L3 为本机隔离配置模拟，非独立物理第二台机器。

### 发布后验证（PyPI）

- `academic-research==1.0.4` 于 `2026-12-23T11:59:12.493748Z`（UTC）由用户通过 twine 上传至 PyPI，仅 wheel 单文件，`Requires-Python >=3.10`，`Apache-2.0`，PyPI 页面 Summary 为新简介。
- PyPI 四面（未带版本号 JSON、带版本号 JSON、HTML simple、JSON Simple API）及 `pip index versions --no-cache-dir` 在第 2 次轮询（约 10 秒后）全部收敛到 `1.0.4`（第 1 次轮询未带版本号端点仍为 `1.0.3`）。PyPI `digests.sha256`、GitHub Release 资产 `digest` 与本地规范 wheel 三方 sha256 完全一致：`873ec906f731ca5a57369e1949ae858d84d09d5d8d24af2f667cfbfc9a0e1927`（`134734` 字节）。
- 全新 Python 3.12 venv 与全新空 HOME 下非固定 `pip install academic-research` 装到 `1.0.4`（外部 `mcp 1.30.0`）：无 `vendor/`、`config/` 仅模板、未建凭据目录；网关 `serverInfo.version=1.0.4`、58 个公开工具、`tool_count=56`、13/13 后端 `ready`；默认省略 `summary_count` 实调返回 10 个 PMID 与 5 条摘要。0 泄漏，真实凭据库与缓存哈希未变。

Compare: https://github.com/bonesyear/Academic-Research-MCP/compare/v1.0.3...v1.0.4

<!--
后续版本模板（发版时复制到上方「未发布」位置并填写，本注释保留）：

## x.y.z（YYYY-MM-DD）

### 行为变化与升级须知
- 无 / 逐条写清默认值、返回字段类型、上游请求次数、配置与重连要求。

### 新增
### 改进
### 修复
- 每条写清：哪个工具/参数 → 原行为 → 现行为 → 影响，并附 commit SHA 或 PR 链接；末尾附 Compare: https://github.com/bonesyear/Academic-Research-MCP/compare/v上一版...v本版

### 发布验证摘要
- L1 / L5 / CodeQL 结果摘要。
- L2 实测摘要：带 key 结果与「零凭据匿名测试组（故意不带 key）」结果在同一句或同一小节内一并披露，并写明证据层级（检索/元数据/摘要 vs 全文）。
- 未在真实 macOS/Linux 机器验证、未在物理第二台机器验证等边界如实声明。
- GitHub Release 中将完整 L1–L5 审计细节放入 <details><summary>完整验证记录</summary>...</details> 折叠块，内容不删减。
-->
