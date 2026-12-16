# 移植后保持子进程形态，13 个后端仍各自独立进程

6 个 Node 后端改写为 Python 后，仍作为独立子进程由网关 spawn，与现有 7 个 Python 后端一致；不收进网关进程。

## 为什么

隔离性优先：一个 adapter 崩溃不拖垮整个网关，现有 13/13 ready 健康模型与 dispatch/`stdio_client` 机制保持不变，网关改动面最小。收进单进程虽能省掉 13 次启动并共享节流器，但要重做健康模型与 dispatch，风险超出本轮目标。

## 后果

- 13 次进程启动开销仍在（`ACADEMIC_GATEWAY_STARTUP_TIMEOUT` 现为 300s）。
- 节流器无法跨进程共享。经核实这基本不构成问题：**每个上游主机基本只有一个进程在打**——NCBI 仅 pubmed、Semantic Scholar 仅 semantic-scholar、arXiv 仅 arxiv。唯一重叠是 `api.unpaywall.org`（unpaywall 后端与 pubmed 的 OA 回退），重叠面小、风险低。
- 因此进程级节流即等价于后端级节流，可放进 transport 而不必跨进程协调。
- 打包仍需带 13 个入口。