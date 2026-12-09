---
author: alexbhyeo
author_email: yeo.boon.hong@huawei.com
designs: [D-20261123-1054-firecracker-microvm-per-session]
design_note: 直接依据源码核实的当前契约；与该设计已交付的分层空闲生命周期（配色、暂停/释放）配套，非独立新方案。
id: S_05_sandbox-operation-surface
title: Firecracker 沙箱（jiuwenbox）操作范围契约
type: S
modules: [jiuwenswarm/server/runtime/agent_adapter]
files: [jiuwenswarm/server/runtime/agent_adapter/sysop_builder.py, jiuwenswarm/server/runtime/agent_adapter/sandbox_status.py]
---

# Firecracker 沙箱（jiuwenbox）操作范围

最近一次核实日期：2026-12-09，基于当前仓库依赖的 openjiuwen
（`openjiuwen/core/sys_operation/`）与本仓 `sysop_builder.py`/`sandbox_status.py`
源码直接核实。

## 会在沙箱内运行的操作

沙箱通过 `openjiuwen.core.sys_operation.sys_operation.SysOperationCard` 暴露三个
操作域，字段名对应 `card.fs` / `card.shell` / `card.code`：

| 域 | 文件 | 方法 |
|---|---|---|
| shell | `openjiuwen/core/sys_operation/shell.py` | `execute_cmd`、`execute_cmd_stream`、`execute_cmd_background` |
| code | `openjiuwen/core/sys_operation/code.py` | `execute_code`、`execute_code_stream` |
| fs | `openjiuwen/core/sys_operation/fs.py` | `read_file`、`read_file_stream`、`write_file`、`upload_file`、`upload_file_stream`、`download_file`、`download_file_stream`、`list_files`、`list_directories`、`search_files` |

以上任一方法在某个会话里首次被调用时，会通过 openjiuwen `_JiuwenBoxProviderMixin`
的 `_get_sandbox_id()` 懒创建该会话所属项目的 Firecracker microVM；同一
`project_dir`（经 `sysop_builder._sandbox_isolation_custom_id` 哈希得到的
`isolation_key`）下的后续调用，无论来自哪个会话，都复用同一个沙箱。

## 不会创建沙箱的操作

其余工具运行在可信的 host 进程内，直接发起出站请求或纯推理，不经过
`SysOperationCard`，因此不会触发沙箱创建：

- `free_search`（`openjiuwen/harness/tools/web/free_search.py::WebFreeSearchTool`，
  用 `aiohttp.ClientSession` 直接请求搜索引擎）、`fetch_webpage` 同理。
- 纯 LLM 推理/对话、cron 任务管理等内置工具。

判定依据：沙箱是"代码执行 + 文件系统访问"的隔离边界；仅做出站网络调用或纯推理
的工具没有需要隔离的代码/文件访问面，强行套用沙箱只是额外开销。

## 与状态点（status dot）的关系

`sandbox_status.py::get_microvm_status` 仅为"自己的调用确实命中了已记录沙箱"的
会话返回颜色（`_session_has_tool_call` + 按 `isolation_key` 命中
`_cached_sandboxes()` 注册表）；从未调用过上述任一沙箱操作的会话，没有对应沙箱，
因此永远不会出现状态点，这是预期行为而非缺陷。沙箱自身的分层空闲状态
（green=ready / blue=paused / gray=stopped-or-404）由 `_IDLE_PAUSE_AFTER_SECONDS`
/ `_IDLE_RELEASE_AFTER_SECONDS` 驱动，详见该设计的既有交付文档。
