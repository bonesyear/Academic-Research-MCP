# 发布身份：包名 academic-research，1.0.0 首发 + SemVer

pip 发行名与 GitHub 仓库名都用 **`academic-research`**，首次公开发布即 **1.0.0**，之后走 SemVer。

**MCP server 名保持 `academic-research` 不变**——它决定工具前缀 `mcp__academic-research__*`，宿主连接器就是按它注册的。改 server 名＝重注册连接器＋所有工具前缀变更，与发行名无关，因此发行名可以自由选而 server 名不动。

## 备选方案

- **`academic-routing-mcp` / `academic-research-gateway`**（PyPI 均空闲）：点出与竞品的真实差异（确定性计划＋七道门禁＋双预算），但发行名与 server 名不一致，`pip install academic-routing-mcp` 装出来却是 `mcp__academic-research__*`。
- **`academic-research-mcp`**：**已被直接竞品占用**（alisoroushmd，0.2.0，9 个 API 含 OpenAlex / Semantic Scholar / PubMed / arXiv / CrossRef / Unpaywall——正是本项目 13 源里的 6 个）。`academic-mcp` 同样被占（0.1.10）。排除。
- **0.1.0 首发**：与 ADR-0018「Node 归零后才首发 1.0」冲突，且外部用户无从判断 0.1.0 能不能用。
- **CalVer（2026.12.0）**：与现有 `routing.N` / 日期 ZIP 命名习惯一致，但版本号不含兼容性语义，破坏性变更无法从版本号看出来。

## 后果

- PyPI 名一旦发布即不可安全回收（删除后名字仍被视为已用），`academic-research` 这个泛化名从 1.0.0 起永久绑定本项目。
- 批次 1–7 是内部里程碑（ADR-0018），用 `0.x` 开发版本且**不上传 PyPI**；批次 8 五层门禁全绿时发 1.0.0。
- 破坏性变更（工具面增删、参数裁剪、门禁 error code 变更）走 major；新增工具与新增可选参数走 minor。
- 现有内部 `routing.3` / `routing.4` / `routing.5` 命名是迁移期里程碑，与公开版本号并行存在，不互相映射。

## 补录：批次 7 的两处偏离（2026-12-15）

- **只随包发模板，不做构建期覆盖**。计划写的是「构建物里用 `config/mcp.servers.template.json` 覆盖
  `config/mcp.servers.json`」；实际改成 package-data 只带模板 ＋ 网关 `_default_config_path()` 回退
  （工作配置存在则用，否则用模板）。覆盖方案在 `pip install .`（从 clone 安装）时仍会把带凭据的工作配置
  带进 site-packages，回退方案从结构上排除它。两条分支都有测试；干净 venv 装 wheel 后零凭据 13/13 ready
  实证了回退分支。
- **构建脚本是 `tools/build_release.py`，不是重写 `build_portable.py`**。`build_portable.py` 服务的是离线便携包
  （spec §7.3 标为可选，本轮不做；做它要另核 certifi 的 MPL-2.0）。pip wheel 路径不需要它。新脚本只做
  `pip wheel . --no-deps` ＋ 产物扫描，不读任何凭据文件。
