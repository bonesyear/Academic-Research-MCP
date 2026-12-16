# 客户端无关的自托管发布，不进 Qoder 插件市场

发布版面向任意支持 stdio MCP 的宿主，通过 GitHub 开源 + Release 便携包分发，引导与凭据录入自带（本地 setup 页 + 浏览器），不依赖宿主私有 UI。

## 备选方案（被否决，值得记住）

- **Qoder 插件市场**：宿主确实提供原生收 key 能力（插件授权对话框、`qoder/settings` 自动渲染表单 ≤64 字段/16 组、`app.openLink({url})` 外开浏览器），几乎不用自建 UI。否决原因有二：(1) 市场 **ZIP ≤ 20 MB 且根目录不许有包装文件夹**，而现交付包 129 MB（工作树 549 MB，`.npm-cache` 511 MB + `vendor` 37 MB），现形态进不去；(2) 这些能力全是 Qoder 私有协议，与"客户端无关"目标冲突。
- **独立 Connector**：Qoder 文档明确只支持 OAuth 2.0 + HTTPS URL，本地 stdio 进程不适用。

## 后果

- 不能指望协议级弹窗：MCP elicitation 在 Qoder 文档中无记载，`prompts/get` / `sampling/createMessage` 明确不支持。
- 安装摩擦由本项目自己承担：需解决 `command: "python3"`（实为 Kimi shim）、vendor 锁 cp312-win_amd64、6 个 Node 后端 `npx -y` 运行时联网三个陌生人机器上的雷。
- 现有 `kimi.plugin.json` 是 Kimi schema，`license: UNKNOWN`、`platforms: ["windows"]`、无 README；`build_portable.py` 凭据缺失即构建失败且把凭据打进包——发布流水线必须重写。
- 若日后要覆盖 Qoder 市场，可在客户端无关核心之上加薄适配层，但 20 MB 问题仍需独立解决。