# 版本变更记录

已发布版本 `1.0.0`–`1.0.3` 的完整发布说明与验证记录见 [GitHub Releases](https://github.com/bonesyear/Academic-Research-MCP/releases)。自下一版本起，每次发版同步更新本文件，并在 GitHub Release 中沿用同一结构：先写用户关心的行为变化与分类变更，再给验证结果摘要，完整验证审计记录放入 Release 的 `<details>` 折叠块保留。

## 1.0.4

自 `1.0.3` 以来的变更（代码与文档改动见提交 `528a664`、`7d1eb15` 及版本提交本身）。发版验证摘要与发布后验证记录以 GitHub Release `v1.0.4` 为准，发布后同步核对本文件。

### 行为变化与升级须知

- **`pubmed_search_articles` 的 `summary_count` 默认值由 `0` 改为 `5`**：不传参时默认多发起 1 次上游 `esummary` HTTP 请求（每次搜索由 1 次上游请求变为 2 次，NCBI 侧请求与速率占用相应增加；网关 route 预算仍计 1 次工具调用），并返回最多 5 条精简摘要。需要旧的「只返回 PMIDs」行为时，显式传 `summary_count=0`（允许范围仍为 `0–50`）。
- **`pubmed_fetch_fulltext` 新增可选参数 `compact_authors: bool = False`**：默认 `False` 时 `authors` 返回结构完全不变（作者对象列表，含 `{lastName, givenNames}` 或 `{collectiveName}`）。显式传 `True` 时 `authors` 字段类型变为 `str`（前 3 位作者的 `Given Last`，超过 3 位追加 `, et al.`；团体作者取 `collectiveName`），解析该字段的代码需按字符串处理。

### 改进

- **PubMed 路由提示改为首轮宽查询**：`academic_route` 返回的 `query_strategy.pubmed.filters` 改为建议首轮只用核心主题/药物词，结果过多或确需精确时再逐步加 study type、人群、作者、期刊、日期过滤；带过滤条件返回 0 结果时去掉过滤重试。原有的 `do not extrapolate across drugs/populations` 约束保留。该提示是给模型的软建议，不是强制硬约束。

### 开发期验证（完整发版门禁在打 tag 与上传 PyPI 前执行）

- 离线 L1 单元测试：648/648 通过（Python 3.12.13、非回环 socket 拦截、隔离 HOME/USERPROFILE）。
- 改动文件 `scan_text`：0 命中；GitHub CodeQL `Analyze (python)` 在提交 `528a664` 与 `7d1eb15` 上均为 `success`。
- 完整发版门禁（L2/L3/L4/L5）在版本提交进入 `main` 后、打 tag 与上传 PyPI 前执行，实测结果随发版更新到 GitHub Release `v1.0.4`。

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
