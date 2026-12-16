# 零凭据安装即可用匿名子集，缺必填凭据显式报「未配置」

用户装完不填任何凭据时，13 个源中 10 个照常返回真实数据；只有 core / serper（缺 key）与 unpaywall（缺 contact email）不可用，且必须返回结构化的「未配置」状态并附该源申请入口，而不是普通错误或零结果。

## 为什么

- 匿名子集不是残废模式：arxiv / europepmc / datacite 完全零凭据；openalex / opencitations / openaire / semantic-scholar / pubmed / tavily 匿名可用（key 只提额提速）；crossref 的 email 只是礼貌池。硬门禁会把这 10 个免费可用的源一起挡在门外，与"降低安装摩擦"初衷相左。
- 延续 ADR-0002 刚修好的原则：**上游不可用必须对 Agent 可见**。"全部试匿名、失败静默降级"会重蹈 OpenAlex 把上游失败吞成 `{meta:{},results:[]}` 的覆辙，明确否决。

## 后果

- 「未配置」是新的状态类别，与「上游失败」并列而非合并——前者本地可自助修复，后者是远端问题。现有代码里 core/unpaywall 走 `RuntimeError → {"error":…}` 文本、serper 在模块加载即 throw 导致子进程退出被网关标 unavailable，都没有专门语义与申请链接，需要新增。
- 用户可能拿残缺证据当全量，因此结果里必须明确标注哪些源未启用。
- 发布物不得含发布者凭据，也不得含运行期 token 缓存（OpenAIRE refresh-token cache 已验证可从零重建：缓存缺失回落 env，两者皆无则走匿名）。