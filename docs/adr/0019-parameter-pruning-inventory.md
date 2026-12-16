# 参数层裁剪清单（38 工具）

> 覆盖范围：37 个 `tools/list` 列出工具 + 1 个隐藏 handler。`batch_google_search` 的参数 schema 见文末补录（批次 6 移植时补齐）。

移植 6 个 Node 后端时，参数层只裁掉 **9 个参数**，其余全部保留。逐工具核对的结论是：crossref（7 工具）、pubmed（9 工具）、semantic-scholar（9 工具）的参数**无一可裁**——每个都是上游查询字段、分页模式、字段投影或唯一控制入口；裁剪面全部集中在 tavily 的图像类参数与 arxiv 的本地分页。这比 ADR-0007 预期的「精简重设计」小得多：ADR-0007 授权的裁剪在参数层几乎是空操作，真正的契约变更压力在错误形状层（HTTP 200 携带错误、404 语义分歧）而非参数层。

## 裁剪清单

| 工具 | 裁剪参数 | 理由 |
|---|---|---|
| `tavily_search` | `topic` | 枚举只有 `"general"` 一个值，参数无法表达任何东西。**但请求体仍必须发 `topic:"general"`**——handler 在 `country` 有值时会强制覆盖它 |
| `tavily_search` | `include_images`、`include_image_descriptions`、`include_favicon` | 返回网页图片搜索结果与站点图标，与文献检索无关；`include_image_descriptions` 在前者移除后是死重量 |
| `tavily_extract` | `include_images`、`include_favicon` | 同上 |
| `tavily_crawl` | `include_favicon` | 同上 |
| `arxiv_list_categories` | `limit`、`offset` | 纯本地内存分页；**移除它同时修掉一个真缺陷**——默认 `limit=20` 而分类表 28 条，默认调用会藏掉 8 条目录 |

## 必须保留的「看着冷其实承重」参数

裁剪判据里最容易误判的是这几类，逐一记录以免后续误删：

- **`fields` → `select=`**（crossref）：不传则 Crossref 返回整条记录含参考文献列表，1000 行 NSF works 页面上游 23.3 MB、投影后 0.29 MB，输出一致。
- **`cursor` 与 `offset`**（crossref）：上游语义不同而非分页风格不同。offset 上限 10000，cursor 无上限；两者同传报 `cursor_offset_conflict`；带查询词且无 `sort` 的 cursor 游走会被静默改写为 `sort=score`。
- **`works_cursor` 与 `works_offset`**（crossref journals/funders）：cursor 页发 `sort=created`、offset 页发 `sort=published`，两者不可互换。
- **`summaryCount`**（pubmed）：切换上游代码路径（`usehistory`），不只是输出条数。
- **`relationship`**（pubmed）：映射到三组不同 ELink 命令，是触及 cited-by 与 references 图的唯一入口。
- **`citations[].key`**（pubmed）：`bdata` 行的第 6 个管道字段，ECitMatch 靠它回关联结果。
- **`dateRange`**（pubmed）：**只有 minDate 与 maxDate 同时非空才生效**，只给一个会静默无操作。
- **`offset`/`limit`**（crossref `get_work`）：分页的是**作者列表**，删掉会把作者截断在 25。
- **`offset`**（semantic-scholar 全工具）：客户端仅在 truthy 时追加，`offset:0` 不进查询串；照抄这个条件否则默认调用的 wire 形状会变。
- **`search_by_category.sort_by`**（arxiv）：默认 `submittedDate`，与共享默认 `relevance` 不同；统一会静默把分类浏览从最新优先变成相关度优先。

## 后果

- 38 个工具的能力面与今天一致，ADR-0007 的「工具全留、能力不丢」得到具体兑现。
- 真正的移植风险不在参数而在错误形状：HTTP 200 携带错误（crossref HTML-at-200、crossref 空 body-at-200、pubmed XML `<ERROR>`）、404 语义分歧（SS 与 tavily 的 404 是「未找到」，crossref 的 404 视 body 是否含 `cursor-invalid` 而定）、以及 pubmed `pmid` 以 JSON number 返回需 `String()` 强转。
- crossref 与 pubmed 处于不同框架代（mcp-ts-core 0.13.22 vs 0.8.20）且各自实现重试阶梯（crossref 4 次尝试 1/2/4s；pubmed 7 次尝试 `min(1000·2^n,30000)`±25%）。**不得统一成一个阶梯**，否则改变其中一方行为。

## 补录：`serper_batch_google_search` 的参数 schema（批次 6）

Node 侧这个 handler **根本没有 schema**——它不在 `ListTools` 里，`CallTool` 直接把 `arguments.queries` 交给 `batchSearch`，后者只拒绝空数组。因此这里没有「裁剪」可言，只有把无契约变成有契约：

- `queries`：非空数组，**上限 10**（ADR-0023），超限与空数组都返回结构化校验错误，不静默截断。
- 每个元素必须是对象且带非空 `q`。**不要求 `gl` / `hl`**：单条 `google_search` 的 required 是 Node 自己加的 schema 约束，batch 路径从未强制，而上游只对 `q` 有硬要求；照搬会把 Node 接受的载荷变成拒绝。
- 元素里其余键**一律透传、不裁剪**：没有任何上游文档或 Node 侧清单能证明某个键无用，裁剪判据不成立。
- 修复一个 Node 缺陷：单条 `google_search` 用 `String(arguments.q)` 取值，缺 `q` 时会真的去搜字符串 `"undefined"`；移植版对空 `q` 直接校验失败。
