# 版本变更记录

已发布版本 `1.0.0`–`1.0.4` 的完整发布说明与验证记录见 [GitHub Releases](https://github.com/bonesyear/Academic-Research-MCP/releases)。后续版本每次发版同步更新本文件，并在 GitHub Release 中沿用同一结构：先写用户关心的行为变化与分类变更，再给验证结果摘要，完整验证审计记录放入 Release 的 `<details>` 折叠块保留。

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
