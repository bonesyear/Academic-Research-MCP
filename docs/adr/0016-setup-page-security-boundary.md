# setup 页安全边界：回环绑定、一次性 token、不回显、临时生命周期

setup web 页只绑 `127.0.0.1`（不绑 `0.0.0.0`），启动时生成一次性 token 并只经命令行/浏览器 URL 交付，提交的凭据不回显、不写日志，填完即关服务。

## 为什么

页面接收的是 API key 与个人信息，且由一条用户命令临时唤起（非常驻）。回环绑定排除局域网访问；一次性 token 防同机其它进程/浏览器页面跨站提交；不回显与日志脱敏延续 ADR-0002 的 redaction 不变量。常驻监听会形成长期攻击面，已在载体决策中否决。

## 后果

- 远程/无头机器无法用浏览器完成 setup，需保留一条非浏览器的凭据写入路径（直接编辑用户级凭据文件）。
- 凭据文件权限 0600；OpenAIRE 运行期 token 缓存也应落在用户级目录而非安装目录，与凭据存储同生命周期。
- 端口被占时的行为需明确（失败并提示，而非静默换端口）。

## 补录：生命周期与安全加固对齐（2026-12-23）

不改变「回环绑定、一次性 token、不回显、用完即关、端口占用大声失败」的边界，以下运行时细节与实现和测试对齐：

- **临时生命周期**：网关每日首次工具调用（仍有未配置项——后续修订：`NCBI_API_KEY` 可选项不触发也不消耗当日标记、未关弹页、当日未弹过）以分离子进程拉起 `academic_setup.py --idle-timeout 1800`，自动唤起的页面 30 分钟无**已认证**请求即由 `_idle_watchdog` 关闭；当日标记 `.setup_prompted` 在子进程拉起且端口起来后保留，若 `Popen` 抛错或子进程未能绑定端口则回滚标记。命令行手动运行默认 `--idle-timeout 0`（不自动超时）。页面以 `ThreadingHTTPServer`（`daemon_threads=True`、`block_on_close=False`、`allow_reuse_address=False`）提供并发处理，handler socket 超时 15 秒——客户端声明大 `Content-Length` 后挂起不会卡死整个服务或拖延关闭。`last_request` 只在 token 校验通过后更新，未认证探测与 413/403 请求不会给页面续命。
- **token 与响应头**：`compare_digest` 前先查 `token.isascii()`，非 ASCII 查询参数返回干净的 403 而非 `TypeError` 断连。所有响应带 `Referrer-Policy: no-referrer`、`Cache-Control: no-store`、`X-Frame-Options: DENY` 和 `Content-Security-Policy: default-src 'none'; style-src 'unsafe-inline'; form-action 'self'; frame-ancestors 'none'; base-uri 'none'`（页面为纯内联样式、无脚本，外链跳转不受 `default-src` 限制）。
- **先落盘、后烧 token**：凭据保存走 `academic_credentials.save` 原子写入（`mkstemp` + `os.replace` + `0600`），成功后立即清空 token 并关闭服务；写入失败（`OSError`）返回 500 且不烧 token，用户可在同一页面直接重试。开关按钮（`action=prompt_off` / `prompt_on`）只允许携带 `action` 与 `token` 两个字段，**不烧 token、不关闭页面**；开关标记写入失败同样返回 500 且不改原状态。`ACADEMIC_SETUP_PROMPT=0` 环境变量优先于页面标记，页面只能如实提示不能覆盖。
- **URL 交付与恢复**：子进程保留 `pythonw`（不会崩在 `print`）并使用 `CREATE_NO_WINDOW`（Windows）；若 `webbrowser.open(url)` 返回 False 或抛错，把完整 URL 写入 `creds.STORE_DIR/setup_url.txt`（`0600`），服务退出时在 `finally` 删除，避免 URL 只打到 `DEVNULL` 而用户拿不到。`ACADEMIC_SETUP_PORT` 统一经 `_parse_port` 校验 `1`–`65535`（`--port` 非法由 argparse 拒绝退出码 2，`--help` 不受坏 env 影响；`maybe_prompt` 遇坏 env 回退默认端口 `8765`）。
- **线程安全**：网关工具入口用 `await asyncio.to_thread(academic_setup.maybe_prompt)` 把弹页检查移出事件循环，进程内 `PROMPT_LOCK` 保证并发工具调用只有一个能通过当日标记检查并拉起子进程；子进程内弹页自身仍要求「保存凭据后重启 MCP 连接器」才对新 key 生效。
- **OpenAIRE 轮换缓存随新 token 失效（2026-12-23）**：`do_POST` 记录 `OPENAIRE_REFRESH_TOKEN` 是否提交了**非空且与凭据文件原值不同**的值；仅在 `creds.save(stored)` 成功后调用 `academic_credentials.invalidate_openaire_token_cache()`，删除 `STORE_DIR/openaire_token_cache.json` 及非空 `OPENAIRE_TOKEN_CACHE` 环境变量路径（去重，`missing_ok=True` 且忽略 `OSError`）。留空或值未变时保留缓存（未变的原值对应的轮换后代仍然有效），保存失败返回 500 时不动缓存，缓存清理失败也不改变已成功的 200。