# 发布物改为标准 Python 包，跨平台交给 pip wheel

发布版以标准 Python 包（pyproject + 依赖声明）分发，用户 `pip install` 时由 wheel 自动匹配平台与 Python 版本；现有 `vendor/` 降级为可选的离线加速，不再是运行时前提。

## 为什么

现有 vendor 是 `cp312-win_amd64` 二进制（`pydantic_core` / `rpds` / `_cffi_backend`），等于把发布物锁死在 Windows x64 + CPython 3.12，macOS/Linux 用户完全用不了——而学术用户大量在 macOS。Qoder 文档那条"不要假设用户会跑 pip install"是**插件市场**的规则，不适用于已选定的 GitHub 自托管渠道（ADR-0003）。改走标准包后不必维护多平台 vendor 树，维护量反而下降。

## 后果

- `launcher.py` 现在用 `site.addsitedir(vendor)` 硬塞路径，需要改成 vendor 可选。
- 安装期需要 Python + 网络；离线便携包成为另一条可选产物，而非唯一形态。
- 6 个 Node 后端的运行时前提需单独决策（`npx -y` 目前仍在调用时联网）。
- 现有 `kimi.plugin.json` 的 `platforms: ["windows"]` 与 `command: "python3"`（实为 Kimi shim）都必须改。