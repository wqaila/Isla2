# zjy13 部署（从本机迁到服务器）

> 状态：**离线准备包，尚未在 Linux 服务器上实跑。** 单元文件是模板，脚本只在
> 临时 SQLite / 假 `ss` 输出上验证过。真正上线前必须按第九节逐条验收。
>
> 覆盖范围：计划 P0-2 的"环境固化 / 进程守护 / 启动顺序 / 备份 / 回滚 / 暴露面"。
> 不包含：多设备并发压测（P0-1）、OTA 与配网（P2）、zjy14 控制台自身的部署。

---

## 一、现在的运行形态（本机 Windows + WSL2）

| 组件 | 启动方式 | 端口 | 备注 |
| --- | --- | --- | --- |
| TTS 引擎（zjy13 自带） | WSL2 内 `scripts/serve_tts_wsl.sh` → `scripts/tts_server_wsl.py` | 50000 | `TTS_HOST` / `TTS_PORT` 控制监听，默认 `127.0.0.1` |
| TTS 引擎（zjy14 升级版） | zjy14 目录 `python -m custom_voice.server` | 50001 | `ZJY14_ENGINE` / `ZJY14_PORT` |
| WS 对话服务端 | `.venv-asr` 的 `python -m server.ws.server --host … --port 8765` | 8765 | 板子从这里接入 |
| 管理 API（记忆 + TTS 网关） | **同进程**，由 WS 服务端 `start_from_env()` 起 `ThreadingHTTPServer` | 8766 | `MEMORY_API=0` 可关；默认只绑 `127.0.0.1` |
| ASR | 默认进程内（`.venv-asr`）；也可独立 `python -m server.asr_service` | 50002 | 独立时用 `--asr-url` / `ASR_SERVICE_URL` 指向它 |

三个必须记住的事实（都已核对源码）：

1. **管理 API 不是独立进程。** 所以守护对象是"引擎 + WS"两个进程，
   计划里写的"三个进程"在当前实现下不成立。
2. **启动顺序已经由代码保证。** WS 启动时先做一次 TTS 健康检查，不可用就
   返回退出码 2（`server/ws/server.py` 的 `main_async`）。systemd 只需要把
   依赖关系写对，不必再加一层"等引擎"的轮询逻辑（`ExecStartPre` 只是为了
   少刷重启日志）。
3. **数据落在 `zjy13/logs/`**：`dialogue.db`（设备级历史）、`memory.db`
   （长期记忆 + token 用量 + 审计）、`turns.jsonl`（每轮指标）。zjy14 侧还有
   `~/zjy14-data/custom_voice.db`（角色 / 声音档案）。

健康检查端点：引擎 `/health`、WS `/api/devices/health`、管理 API `/health`。

---

## 二、目标拓扑

```
板子 ──wss──> 443（nginx / caddy，TLS + 鉴权）
                 ├─ /ws      → 127.0.0.1:8765  WS 对话服务端
                 └─ /api/*   → 127.0.0.1:8766  管理 API（仅内网/运维）

引擎 50000 / 50001、ASR 50002：只绑回环或内网，不出现在公网
```

反向代理必须放通 WebSocket 升级（`Upgrade` / `Connection` 头）并放开长连接
超时，否则表现为"板子连上几秒就断"。音频帧较大，注意 `proxy_buffering off`
与 `client_max_body_size`。

---

## 三、环境固化

- CUDA 12.8 / torch 2.8.0+cu128；**必须校验 sm_120**（RTX 5070）：

  ```bash
  python -c "import torch; print(torch.__version__, torch.version.cuda, torch.cuda.get_arch_list())"
  ```

  输出里没有 `sm_120` 就说明 torch 与驱动不匹配，模型会在首次推理时炸，
  不要等真机轮次才发现。

- 两个虚拟环境：`.venv`（LLM/TTS 客户端与管理 API）与 `.venv-asr`（torch /
  funasr）。引擎用独立的 cosyvoice 环境（WSL2 里是 `~/cosyvoice-venv`）。
- `requirements.txt` 只是起点：服务器上必须做一次**干净安装演练**，
  并把实际版本写进部署记录（计划 7.2 第 7 条：性能数字绑定环境，换环境要重测）。

---

## 四、配置

一律走环境变量 / `EnvironmentFile=/etc/zjy13/zjy13.env`，不新增硬编码的
SSID、令牌、API Key（计划第八章专属约束）。至少要显式确认：

| 变量 | 作用 | 部署建议 |
| --- | --- | --- |
| `TTS_BASE_URL` | WS 侧调引擎的地址 | 指向实际引擎（50000 或 50001） |
| `TTS_HOST` / `TTS_PORT` | 引擎自身监听 | 保持 `127.0.0.1` |
| `MEMORY_API_HOST` / `MEMORY_API_PORT` | 管理 API 监听 | 保持 `127.0.0.1` / `8766` |
| `MEMORY_API_TOKEN` | 管理 API 静态串 | 建议设置 |
| `MEMORY_API_ADMIN_PASSWORD` / `MEMORY_API_SESSION_SECRET` | 管理 API 登录态 | 建议设置（默认不设置即不启用，详见 `server/memory_api.py` 顶部说明） |
| `ASR_SERVICE_URL` | 独立 ASR 服务 | 不用独立 ASR 就留空 |
| `TURN_METRICS_PATH` | 每轮指标落盘 | 指向持久化目录 |

**部署前置（安全）**：`server/ws/server.py` 的 `access_token` 默认为空，
即不校验设备令牌。板子直连或反代未加鉴权时，等于把 ASR/LLM/TTS 额度开放给
所有能连上的人。上线前必须启用设备令牌（见 P0-3 与 `server/security/`）。

---

## 五、systemd

```bash
sudo cp deploy/systemd/*.service deploy/systemd/*.timer /etc/systemd/system/
sudo cp deploy/env.example /etc/zjy13/zjy13.env   # 按第四节填写
sudo systemctl daemon-reload
sudo systemctl enable --now zjy13-tts.service zjy13-ws.service zjy13-backup.timer
```

单元说明：

- `zjy13-tts.service`：引擎。`TimeoutStartSec=300`，因为加载模型要十几秒。
- `zjy13-ws.service`：`Requires=zjy13-tts.service` + `ExecStartPre` 等引擎就绪；
  `Restart=always` / `RestartSec=5`。
- `zjy13-backup.service` + `.timer`：每天 03:30 备份，**备份后立刻跑一次恢复演练**。

验收（对应计划 P0-2）：

```bash
sudo systemctl kill zjy13-ws.service          # 杀进程
sleep 10 && curl -fsS http://127.0.0.1:8765/api/devices/health   # 10 秒内自愈
```

---

## 六、备份与恢复

```bash
python deploy/scripts/backup_dbs.py --keep-days 14          # 备份
python deploy/scripts/restore_drill.py --backup-dir backup/db  # 恢复演练
```

- 走 SQLite 官方 backup API，**只读**打开源库，不会干扰正在跑的服务
  （直接 `cp` 可能拷到半截事务）。
- 产物：`<库名>-<时间戳>.db` + `manifest.json`（来源、字节数、sha256、各表行数）。
- 恢复演练逐项校验：sha256、`PRAGMA integrity_check`、各表行数与备份时一致。
  "备份文件存在"不等于"能恢复"。
- 演练只写临时目录，不碰线上库。

---

## 七、暴露面

```bash
python deploy/scripts/check_exposure.py
```

判定口径：8765 / 8766 / 50000 / 50001 / 50002 只要不是绑在回环地址上就违规；
其它对外监听端口不在白名单（默认 `443,80`）也违规。验收目标是
"端口扫描只看到 443"。

---

## 八、回滚

- **代码**：回滚到上一个提交后重启对应单元；版本与协议对应关系见
  [`docs/protocol.md`](../docs/protocol.md) 顶部。
- **数据库**：`backup/db` 里取最近一份，先在临时目录演练再覆盖。
- **固件**：只写应用分区，不要整片擦除；刷录前用
  `scripts/flash_firmware.ps1` 的分区防呆（`-DryRun` 可只做检查）。

---

## 九、上线验收清单

- [ ] 新机器按本文档 30 分钟内拉起（引擎 + WS + 管理 API）
- [ ] `torch.cuda.get_arch_list()` 含 `sm_120`
- [ ] 杀 WS 进程后 10 秒内自愈，`/api/devices/health` 恢复 200
- [ ] 引擎不可用时 WS 不启动（退出码 2），日志有可读报错
- [ ] 备份 + 恢复演练各成功一次
- [ ] `check_exposure.py` 通过，外部端口扫描只见 443
- [ ] 设备令牌已启用，无令牌连接被拒
- [ ] 真机联调落 `logs/turns.jsonl` 与 `logs/board_rounds.jsonl`

---

## 十、未验证项（如实记录）

- 本包**没有在 Linux 服务器上实跑**；`ExecStart` 里的 venv 路径是占位，需要按
  实际环境改。
- 反向代理配置未压测 WebSocket 大音频帧与长连接超时。
- 备份 / 恢复演练只在临时 SQLite 上验证过，没有对生产库跑过。
- 独立 ASR（`:50002`）模式未在服务器上验证。
- 换环境后所有性能数字（首块延迟、RTF、显存）必须重测，不能沿用文档旧值。
