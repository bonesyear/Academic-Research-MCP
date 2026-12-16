# 6 个 Node 后端全部改写为 Python，发布物去掉 Node 依赖

arxiv / crossref / pubmed / semantic-scholar / tavily / serper 共 37 个工具改写为 Python backend adapter，走既有 `academic_http.py` 深传输；发布物不再需要 Node、npx 或 npm 缓存。

## 为什么

用户原则是"不怕麻烦不怕大改，只为最优解"。已选定标准 Python 包 + pip 跨平台（ADR-0005）后，Node 侧成为唯一的额外运行时前提：`npx -y` 在**调用时**联网，会在检索途中失败，比安装期联网更糟。全部改写后只剩单一运行时，跨平台最干净，且顺带关闭 GAP-2（6 个 Node 后端仍在旧 HTTP/错误形状上，未纳入 C3 统一传输）。

C3 的 adapter 形状正好承接：backend adapter 只拥有 URL 构造 + payload 投影 + domain 校验，不拥有任何 HTTP policy。

## 备选方案（被否决）

- **安装期 npm 预取到用户级目录**：改动小、包小，但保留双运行时与 npm 失败面。
- **保持 `npx -y` 运行时下载**：零改动，但首次检索慢且可能失败、离线不可用。

## 后果

- 本轮范围从"发布 + 凭据 UX"扩为"移植 + 发布 + 凭据 UX"，工作量与验收面显著变大。
- 外部契约**不冻结**（见 ADR-0007）：允许精简重设计，因此 `academic_routing.py` 规划器与已安装 Skill 必须随之修改，R4/R5 的验收基线对发布版不再适用。
- 上游怪癖是主要保真风险（crossref cursor 走查 / `select=` 投影 / filter 校验 / ISSN 校验位 / HTML 实体与 MathML 解码；pubmed NCBI 限速 / E-utilities / PMC 全文解析）。裸移植会静默丢失这些行为。
- `.npm-cache/`（511 MB）与 `npx` 解析逻辑可从发布物移除。