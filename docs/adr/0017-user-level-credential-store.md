# 用户凭据存用户级目录，与安装目录分离

启动配置（command / args / 超时，零凭据）随发布物留在安装目录；用户自填的 key 与 email 存 `~/.academic-research/credentials.json`（权限 0600），网关启动时读取并 overlay 到子进程 env。OpenAIRE 运行期 token 缓存同样落用户级目录。

## 为什么

安装目录是**可替换的发布物**，凭据是**用户数据**，两者生命周期不同。沿用包内 `config/mcp.servers.json` 会让升级/重新 clone 覆盖或冲突，且该文件把启动配置与凭据混在一起，极易被误提交进 git。`.env` 方案被否决：改完必须重启宿主才生效，多安装难隔离，且会与现有 config 机制并存出第二条读取路径。

## 后果

- 网关需新增凭据读取与合并逻辑；现有 `load_backend_specs()` 要求 13 个后端名齐全否则 `RuntimeError`，零凭据安装下必须仍能启动。
- 项目目前**没有任何示例配置模板**，需新增一份不含真实凭据的模板。
- 发布流水线 `build_portable.py` 现在凭据缺失即构建失败、且把凭据打进包——必须重写。
- 多个安装共享同一份用户凭据。

## 补录：OpenAIRE 缓存优先级、回退与换 token 失效（2026-12-23）

用户共享同一份用户级凭据与轮换缓存，会带来「改了凭据文件却被旧轮换缓存遮蔽」的问题。在不改凭据存储格式与 OpenAIRE 缓存 JSON 格式（`{"refresh_token": ...}`）的前提下补充两条规则：

- **候选顺序**：后端按「缓存中的 `refresh_token` → 凭据文件/env 的 `OPENAIRE_REFRESH_TOKEN`」去重排序逐个换票。仅当上游以明确 4xx（非 429）拒绝时才尝试下一个候选；网络超时、429、5xx 视为暂时不可用立即停止，不向另一个候选重放。任一候选成功即把轮换后的新 refresh token 写回缓存（缓存不可写仍为 best-effort），因此缓存失效而凭据文件有效时会自愈缓存。所有候选均被拒时返回空 token，并通过 `openaire_search` 既有 `authentication` 字段标出 `anonymous (refresh token rejected)` 或 `anonymous (token exchange unavailable)`，不再把静默匿名伪装成正常 token 模式。
- **保存新 token 清缓存**：配置页在保存了与旧值不同的非空 `OPENAIRE_REFRESH_TOKEN` 后清除轮换缓存（详见 ADR-0016）。绕过配置页直接改 `credentials.json` 不会自动清缓存，但后端上述回退仍会在旧缓存被 4xx 拒绝时尝试凭据文件里的新值。