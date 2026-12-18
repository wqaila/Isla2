# 发布纪律与回滚

> 对应计划 2.9（发布与回滚纪律）与 P0-2 的"回滚"。
> 目的：让"发布"这件事有可重复的动作与可复查的证据，而不是靠记忆。

---

## 一、三条硬规则

1. **提交前必须跑测试。** 两个虚拟环境都要跑：

   ```bash
   zjy13/.venv/Scripts/python.exe -m pytest tests -q
   zjy13/.venv-asr/Scripts/python.exe -m pytest tests -q
   ```

   结果（通过数 / 失败数）写进提交说明。WORKLOG 里记录过"最终提交前未重跑
   测试套件"，这条规则就是为它写的。

2. **版本对应表必须同步。** 固件版本 ↔ 服务端协议版本的对应表放在
   [`docs/protocol.md`](../docs/protocol.md) 顶部；改协议就改表。
   zjy14 改接口而 zjy13 未同步会直接打断硬件链路（计划 7.1 第 3 条）。

3. **真机联调必须落证据。** 每次联调要留下 `logs/turns.jsonl` 与
   `logs/board_rounds.jsonl`，作为发布证据；只有模拟器通过的结论不算。

---

## 二、发布前清单

- [ ] 两个 venv 的 `pytest tests -q` 全绿，数字写进提交说明
- [ ] `docs/protocol.md` 顶部版本对应表已更新
- [ ] 真机证据齐（`turns.jsonl` / `board_rounds.jsonl`），收尾率、看门狗次数、
      序号错误数写进发布记录
- [ ] 动过 `server/protocol/` 或两个固件的 `app_stream_header_t`
      → 跑过 `tools/fw_protocol_equiv.py`（字节级等价）
- [ ] 动过固件 → 烧录走 `scripts/flash_firmware.ps1`（带分区防呆），
      只写应用分区，不整片擦除
- [ ] 动过 `zjy14/server/routes/` → `tests/test_architecture.py` 通过
      （路由层禁止 import cosyvoice / torch）
- [ ] 配置变更（`.env` / NVS）已记录，没有新增硬编码 SSID、令牌、API Key
- [ ] 数据库有当日备份，且恢复演练通过（`deploy/scripts/restore_drill.py`）
- [ ] 回滚方法写清：代码 revert / 库恢复 / 固件重刷

---

## 三、发布记录模板

| 项 | 内容 |
| --- | --- |
| 版本 | |
| 日期 | |
| 服务端提交 | |
| 协议版本 | JSON `PROTOCOL_VERSION` / 流式 `STREAM_PROTOCOL_VERSION` |
| 固件版本 | 板子 app 版本（`idf.py` 打印的 App version） |
| 测试结果 | `.venv` N passed / `.venv-asr` N passed |
| 真机证据 | `logs/turns.jsonl`、`logs/board_rounds.jsonl` 的收尾率与异常数 |
| 性能数据 | 改动前 / 改动后（首块延迟、RTF、显存、成功率） |
| 已知问题 | |
| 回滚方法 | |

---

## 四、回滚

### 4.1 代码

回滚到上一个提交后重启对应单元（`deploy/systemd/`）。回滚前确认协议版本
对应表：服务端与固件的协议版本必须成对回滚，不能只回一边。

### 4.2 数据库

从 `backup/db` 取最近一份，先在临时目录跑一次恢复演练，再覆盖线上库：

```bash
python deploy/scripts/restore_drill.py --backup-dir backup/db
```

### 4.3 固件

- 只写应用分区（`idf.py -p COMx app-flash`），不要 `erase-flash`。
- 刷录前用 `scripts/flash_firmware.ps1` 的分区防呆；`-DryRun` 只做检查。
- 两套固件分区表不同（`ai_pet_badge` factory@0x20000 / 9MB，
  `zjy13_voice` factory@0x10000 / 4MB），混刷会覆盖 `0x8000` 处的分区表。

### 4.4 演练要求

一次完整回滚演练 ≤ 10 分钟（计划 P0-2 验收口径），并把演练结果写进发布记录。

---

## 五、已经踩过的坑（别再踩）

- 最终提交前没重跑测试套件 → 规则一。
- 改 zjy14 接口、zjy13 未同步 → 硬件链路直接断 → 规则二。
- 两套固件分区表不同，误刷覆盖分区表 → 已加烧录防呆。
- 换模型或 CUDA 后沿用旧性能数字 → 性能数据必须重测（计划 7.2 第 7 条）。
- 板上 `device_hello.firmware` 目前硬编码 `"1.0"`，与真实 app 版本不一致 →
  排查时不要拿它当版本依据（见 `docs/protocol.md` 顶部说明）。
