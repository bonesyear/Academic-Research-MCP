# 发布版采用 Apache-2.0

项目 license 从 `UNKNOWN` 改为 Apache-2.0，随发布物提供 LICENSE 与 NOTICE。

## 为什么

移植最重、上游怪癖最多的两个后端 `@cyanheads/crossref-mcp-server` (0.5.1) 与 `@cyanheads/pubmed-mcp-server` (2.6.6) 本身就是 **Apache-2.0**。若移植中复制其代码，产物即为 derivative work，必须保留原 license 声明与 NOTICE；选 Apache-2.0 可避免混合授权的合规说明负担。其余四个上游（`@fre4x/arxiv`、`@xbghc/semanticscholar-mcp`、`tavily-mcp`、`serper-search-scrape-mcp-server`）为 MIT，与 Apache-2.0 兼容。

Apache-2.0 含专利授权条款，学术机构与企业用户常要求。

## 后果

- 需新增 LICENSE + NOTICE，NOTICE 中列明上游归属。
- 移植应优先按行为重写而非逐行复制；凡复制之处必须保留原声明。
- vendored `certifi` 为 MPL-2.0：改 pip 分发（ADR-0005）后不再再分发 vendor，该再分发义务消失。若仍提供离线便携包，需单独核对其再分发条件。