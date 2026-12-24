# ESP32-S3 文字版固件骨架（进行中）

> 归属：zjy11 第一版，见 [2026-10-19-v1-features.md](../docs/2026-10-19-v1-features.md)
> 状态：骨架与协议已实现，**已编译并烧录**；屏幕点亮但文字渲染崩溃（`StoreProhibited` 无限重启），**尚未通过显示/稳定运行验收**（见 [`../docs/2026-10-19-display-debug-log.md`](../docs/2026-10-19-display-debug-log.md)）

## 1. 当前能做什么

```text
串口输入一行中文
      ↓
板子带设备令牌 POST /v1/chat
      ↓
电脑网关（已实现并运行）
      ↓
云端文本模型
      ↓
屏幕显示角色回答
```

第一版只有文字：串口输入、屏幕输出，不含录音与播放。

## 2. 当前状态与限制

ESP-IDF 5.5.5 工具链已可用（`D:\esp\esp-idf-5.5.5`），`idf.py build` 已通过并烧录到 COM7：

- 代码结构、协议常量、错误码、状态机已按测试固定；
- **已编译**，构建产物约 1 MB（见 `docs/2026-10-19-build-guide.md`）；
- **已烧录**，屏幕背光与面板初始化成功、纯色图形正确；
- **未通过显示验收**：文字渲染只显示空心方框，且渲染任务无限重启（`StoreProhibited`）；
- 因此仍不能宣称固件可用；下一步见 `docs/2026-10-19-display-debug-log.md` 第 7 节。

## 3. 目录结构

```text
firmware/
  CMakeLists.txt          顶层工程
  main/
    CMakeLists.txt        组件定义
    main.c                入口与主循环
    app_limits.h          与网关一致的长度上限
    app_protocol.h        状态机、错误码、数据结构
    app_text.h/.c         UTF-8 长度、换行、去 Markdown
    app_json.h/.c         请求构造与回答解析
    app_net.h/.c          HTTP 客户端
    app_ui.h/.c           屏幕状态渲染
    app_config.h          配置模板（占位值）
    Kconfig.projbuild     编译期配置项
```

## 4. 与网关的严格对齐

固件不自行发明协议，常量必须与网关一致，由 `tests/test_firmware_contract.py` 交叉校验：

| 项目 | 值 | 来源 |
|---|---|---|
| 消息最大字节 | 512 | 网关 `ChatInput` 校验 |
| 请求体上限 | 2048 | 网关中间件 |
| 响应上限 | 8192 | 网关响应断言 |
| 鉴权 | `Authorization: Bearer <设备令牌>` | 网关 `authorize` |
| 对话 | `POST /v1/chat` | 网关路由 |
| 健康检查 | `GET /health` | 网关路由 |
| 重置 | `POST /v1/session/reset` | 网关路由 |

错误码同样以网关为准，固件只做「码 → 中文提示」映射，不解析网关的中文文案。

## 5. 安全边界

- 固件只保存**设备令牌**，绝不保存模型 API Key。
- 不把完整请求或令牌打印到串口日志。
- 网关地址必须是局域网 IP，不能用 `127.0.0.1`。
- 第一版是明文 HTTP，仅限可信局域网；公网需另行设计 HTTPS。

## 6. 下一步（按顺序）

1. 工具链装好后 `idf.py set-target esp32s3`。
2. 先编译空工程，确认工具链可用。
3. 接官方屏显示例，确认屏幕与触摸。
4. 替换屏幕层为本项目 `app_ui`。
5. 串口输入接入网关，验证文字回答。
6. 跑第一版 12 个验收场景。

第 1 至 3 步之前，不要动业务代码。
