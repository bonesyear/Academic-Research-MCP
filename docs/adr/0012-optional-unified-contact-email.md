# 统一 contact email 字段，选填；不得恢复硬编码默认

setup 页提供一个统一的 contact email 字段，选填；经现有 `CONTACT_EMAIL` 解析序（`ACADEMIC_CONTACT_EMAIL → UNPAYWALL_EMAIL → OPENALEX_DEFAULT_EMAIL → ""`）供 unpaywall / crossref / pubmed 共用。

## 为什么

email 与 key 语义不同：crossref 是礼貌池、pubmed 是可选联系信息，只有 unpaywall 把它当必填请求参数。选填与 ADR-0004（匿名子集开箱可用、无硬门禁）一致；必填会把不愿交出个人信息用户挡在门外，而那个地址会作为请求参数 / User-Agent 发给第三方 API。

每源独立字段被否决：一个地址就够，重复填写与"统一页面"初衷相左。

## 后果

- 不填时 unpaywall 报「未配置」，crossref / pubmed 走匿名池（速率更低）。页面须明确提示「填邮箱可解锁 unpaywall + 提升速率」。
- **不得重新引入硬编码默认邮箱**——ADR-0002 刚移除它，发布物里出现任何真实默认地址都会同时违反零凭据约束与隐私约束。
- 页面须披露该邮箱会发送给哪些第三方源。