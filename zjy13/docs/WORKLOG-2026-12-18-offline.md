# WORKLOG 2026-12-18（离线包）· 烧录防呆 + 部署离线包 + 默认关闭的安全治理

> 范围：`zjy13/scripts/flash_firmware.ps1`、`zjy13/tools/partition_guard.py`、`zjy13/deploy/`、
> `zjy13/server/security/`、`zjy13/server/dialogue/cost_guard.py`、`zjy13/server/memory_api.py`、
> `zjy13/server/dialogue/memory_store.py`、`zjy13/server/ws/server.py`、`zjy13/docs/protocol.md`
>
> 一句话：在不影响当天真机测试的前提下，把三件"能离线做完"的事一次做完 —— 烧录防呆、
> 发布纪律与部署离线包、默认关闭的安全与数据治理；全程在独立 worktree 完成，合并时另一条
> 线程的 34 项未提交改动原样保留。

---

## 一、为什么只做这三件

当天另一条线程在跑真机与性能测试（`20261218-mainline-r01`），占用 COM7、`8765` / `8766` /
`50000` / `50001`、GPU 与热点链路。可做的只有"纯新增文件、不重启服务、不碰板子、不占
GPU / 网络 / 磁盘"的事，判据与逐项结论见计划文档 5.0.1。

## 二、改动清单

### 2.1 烧录防呆（S1-5）

| # | 内容 | 文件 |
| --- | --- | --- |
| 1 | 解析 `partitions.csv` 与板子 `0x8000` 的二进制分区表，任何分区名 / 类型 / 偏移 / 大小不同即判不一致 | `tools/partition_guard.py` |
| 2 | 读板子分区表走可注入 runner；读失败必须拒绝，不能当成"一致" | 同上 |
| 3 | 擦除 / 烧录前先跑防呆：不一致退出码 3（未写入任何字节），检查本身失败同样拒绝 | `scripts/flash_firmware.ps1` |
| 4 | 新增 `-Project` / `-BoardPartitions` / `-DryRun`；`-Restore` 显式豁免并校验备份为 16MB | 同上 |
| 5 | 补 UTF-8 BOM（原文件缺 BOM，PowerShell 5.1 会把中文解坏） | 同上 |

事故背景：2026-12-04 误把 zjy13 的 `flash_args` 刷到 `0x10000`，覆盖了板上 `ai_pet_badge`
的分区表（`0x20000` / 9MB），靠刷录前的 16MB 全盘备份才恢复。

### 2.2 发布纪律 + 部署离线包（2.9 / P0-2）

| # | 内容 | 文件 |
| --- | --- | --- |
| 1 | 版本对应表：JSON 信封 1 与流式上行 2 是**两套编号**；两套固件分区布局；`device_hello.firmware` 在 `ai_pet_badge` 上硬编码 `"1.0"`，不能当版本依据 | `docs/protocol.md` |
| 2 | 发布清单、三条硬规则、回滚步骤与演练要求 | `deploy/RELEASE.md` |
| 3 | 部署手册：拓扑、环境固化（`sm_120` 校验）、配置、systemd、备份、暴露面、回滚、验收清单、未验证项 | `deploy/README.md` |
| 4 | systemd 模板：引擎 / WS（`Requires` 引擎 + `ExecStartPre` 等引擎就绪）/ 每日备份 + 恢复演练 timer | `deploy/systemd/` |
| 5 | 备份（SQLite backup API，只读源库）、恢复演练（sha256 + `integrity_check` + 行数）、暴露面检查、顺序探活 | `deploy/scripts/` |

手册纠正了计划里的一处事实：管理 API（`:8766`）由 WS 服务端 `start_from_env()` **同进程**
启动，守护对象是"引擎 + WS"两个进程，不是三个。

### 2.3 安全与数据治理（P0-3 / P1-2 / P1-6，全部默认关闭）

| 能力 | 启用方式 | 默认关闭的证明 |
| --- | --- | --- |
| 一机一令牌（只存哈希、可吊销；启用后 `device_id` 由令牌决定） | `ZJY13_DEVICE_TOKEN_DB` | `test_device_tokens.py::test_from_env_returns_none_when_unset` |
| 管理 API 登录态（单管理员口令 + HMAC 会话 Cookie） | `MEMORY_API_ADMIN_PASSWORD` + `MEMORY_API_SESSION_SECRET` | `test_admin_session.py::test_from_env_returns_none_when_unset` |
| 成本熔断（每日 / 每设备 token 上限、预警比例、超限固定话术） | `ZJY13_COST_DAILY_*` | `test_cost_guard.py::test_from_env_returns_none_when_no_limit_set` |
| 记忆导出 / 彻底删除 / 审计台账 | 接口常开，鉴权随登录态 | `test_memory_api_governance.py::test_default_off_needs_no_login` |

**唯一不设开关的是审计**：`memory_audit` 是追加式台账（触发器禁止 UPDATE / DELETE），
软删 / 导出 / 彻底删除都会写一行；下次启动会给 `logs/memory.db` 加表加触发器
（纯增量，`SCHEMA_VERSION` 1→2）。

## 三、验证

| 项 | 结果 |
| --- | --- |
| 新增用例 | **143 项全绿**：`test_partition_guard` 28 / `test_deploy_tooling` 28 / `test_device_tokens` 12 / `test_admin_session` 15 / `test_cost_guard` 17 / `test_memory_governance` 16 / `test_memory_api_governance` 15 / `test_ws_security_integration` 12 |
| 覆盖改动模块的既有用例 | **307 项全绿**（memory / memory_api / session / ws_server_flow / ws_server_voice / ws_snapshot / integration_fixes / stuck_response_fix / stream_session / turn_metrics / history_store / retrieval / guards / ws_audio / ws_states / filler_audio / filler_early_done / soak_baseline） |
| 合并后主检出复跑 | 132 项全绿 |
| 烧录防呆离线验证 | zjy13 工程 vs `ai_pet_badge` 布局 → 拒绝并打印 `0x10000` / `0x20000`；同一套布局 → 放行。全程未碰 COM7 |
| 备份 / 恢复演练 | 临时 SQLite 上跑通；损坏备份与行数漂移都能被演练脚本抓出来 |
| 暴露面检查 | 用假 `ss` 输出覆盖：受保护端口绑非回环、未知对外端口都判违规 |

**未跑全量 `pytest tests -q`**：按边界不占 CPU / 端口。`zjy13/README.md` 的 passed 计数
由后续提交更新为 `.venv` 920 / `.venv-asr` 930；2026-12-21 重跑为 **925 / 935**。

## 四、合并与隔离

- 分支 `plan/offline-20261218`（worktree `_work/wt-offline`），提交 `c693f10`，快进并入 `main`。
- 合并时主检出有另一条线程的 34 项未提交改动，其中 `server/ws/server.py` 与本次改动重叠：
  先用 `git merge-file` 验证三方合并无冲突，再"备份 → 快进 → 把他们的 3 行原样打回"，
  合并前后 `git status` 逐项一致。
- 计划文档的 12-18 复核与合并记录见 `docs/项目后续开发计划_修订版.md` 的 0.4 / 0.5 / 5.0.1
  （提交 `5ff74f0`）；Word 版于 2026-12-21 重新生成并提交（`2f7fd4d`），生成脚本、模板与
  校验脚本已入库 `docs/tools/`。

## 五、未闭环项

1. 部署包**未在 Linux 服务器实跑**；systemd 单元里的 venv 路径是占位。
2. 板子 NVS 写令牌未做 → 启用 `ZJY13_DEVICE_TOKEN_DB` 是硬切换：现有不带令牌的板子会被
   全部拒绝，且 `--token` 静态串不再作数。
3. zjy14 控制台登录态未做 → 启用管理 API 登录态后页面会全线 401。
4. 真机未验证：握手与熔断只在替身上验证过。
5. 审计表只追加、无清理策略；彻底删除只覆盖记忆库（不动 `llm_usage`、`memory_audit`
   与 `dialogue.db` 的对话历史）。
6. 成本熔断依赖记忆库：`MEMORY=0` 时查不到用量、永不熔断（启动时告警）；口径是本地日历日。
7. 启用登录态后 CORS 从 `*` 变为回显 Origin + `Allow-Credentials`（浏览器带 Cookie 的硬性
   要求），尚未收紧为白名单。
