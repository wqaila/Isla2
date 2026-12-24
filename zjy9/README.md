# 爱莉希雅 AI - 本地 LLM 聊天系统

基于本地大语言模型 + 云端 API 的角色扮演 AI 聊天系统，支持 Android 手机、树莓派客户端远程调用电脑进行推理。AI 回复自动以爱莉希雅（崩坏3）的角色风格输出，内置 RAG 记忆系统让 AI 能记住过去的对话，情感引擎让回复更具同理心。**智能体通过持续对话逐步学习用户习惯、构建记忆神经网络，实现越来越个性化的回复。**

## 项目结构

```
zjy9/                               # 实际路径：D:\xiangmudaima\zjy9\
├── server/                         # PC 端后端服务
│   ├── main.py                     # FastAPI 主入口（REST API + WebSocket + 管理面板）
│   ├── config.py                   # 服务配置（端口、Ollama、云端 API、记忆后端等）
│   ├── database.py                 # SQLite 数据库管理（4 张表）
│   ├── ollama_client.py            # Ollama 本地模型客户端
│   ├── cloud_client.py             # 云端 API 客户端（支持 6 个提供商）
│   ├── elysia_prompt.py            # 爱莉希雅人设 System Prompt + Few-Shot 示例
│   ├── memory.py                   # RAG 记忆系统（双后端：TF-IDF / ChromaDB）
│   ├── user_learning.py            # 用户学习引擎（记忆神经网络 + LLM 辅助分析）
│   ├── emotion_engine.py           # 情感识别引擎（多维度情感分析 + 趋势追踪）
│   ├── config_persistence.py       # 运行时配置持久化（JSON 文件）
│   ├── connection_manager.py       # WebSocket 连接管理器
│   ├── logger_service.py           # 统一日志服务（控制台 + 数据库 + WebSocket）
│   ├── tts/                        # 语音合成（Controller + Adapter，引擎可插拔）
│   │   ├── base.py                 #   引擎接口 TTSEngine / AudioResult
│   │   ├── controller.py           #   选引擎 · 失败降级 · 音频缓存
│   │   └── adapters/               #   各引擎实现（edge-tts / Windows SAPI）
│   ├── requirements.txt            # Python 依赖
│   ├── start.bat                   # Windows 一键启动脚本
│   ├── start_tunnel.bat            # Cloudflare Tunnel 公网隧道启动脚本
│   ├── cloudflared-windows-amd64.exe  # Cloudflare Tunnel 客户端工具
│   ├── venv/                       # Python 虚拟环境（已配置）
│   ├── static/
│   │   └── index.html              # Web 管理面板（单页应用）
│   └── data/                       # 运行时数据
│       ├── elysia_server.db        # SQLite 数据库
│       ├── memory_tfidf/           # TF-IDF 记忆存储
│       ├── memory_db/              # ChromaDB 记忆存储
│       └── logs/                   # 日志文件
│
├── android/                        # Android 客户端
│   ├── app/
│   │   ├── src/main/
│   │   │   ├── AndroidManifest.xml
│   │   │   ├── java/com/elysia/ai/
│   │   │   │   ├── MainActivity.kt
│   │   │   │   ├── data/Models.kt
│   │   │   │   ├── data/PreferencesManager.kt
│   │   │   │   ├── network/WebSocketClient.kt
│   │   │   │   ├── viewmodel/ChatViewModel.kt
│   │   │   │   └── ui/
│   │   │   │       ├── theme/ (Color/Theme/Type)
│   │   │   │       └── screens/ (ChatScreen/SettingsScreen)
│   │   │   └── res/
│   │   ├── build.gradle.kts
│   │   └── proguard-rules.pro
│   ├── build.gradle.kts
│   ├── settings.gradle.kts
│   ├── gradle.properties
│   └── gradle/wrapper/gradle-wrapper.properties
│
├── rpi_client/                     # 树莓派客户端
│   ├── elysia_client.py            # 树莓派主客户端
│   ├── elysia_cli.py               # 命令行交互工具
│   ├── setup.py                    # 安装脚本
│   ├── install.sh                  # 一键安装
│   ├── requirements.txt            # Python 依赖
│   └── README.md                   # 说明文档
│
├── model-Q8_0.gguf                 # GGUF 量化模型文件
├── Modelfile                       # Ollama 模型定义文件
├── .gitignore                      # Git 忽略规则
└── README.md                       # 本文档
```

## 系统架构

```
┌──────────────────────────────────────────────────────────────────────────┐
│                           系统整体架构                                    │
│                                                                          │
│  ┌─────────────┐  WiFi/USB/公网   ┌──────────────────────────────┐      │
│  │  Android App │ ◄══════════════► │     PC 服务端 (FastAPI)       │      │
│  │  (Kotlin)    │  WebSocket       │                              │      │
│  │             │  (WSS/WS)        │  ┌─ Ollama (本地GPU)          │      │
│  │  • 聊天界面  │                  │  ├─ 云端 API (6家)           │      │
│  │  • 设置界面  │                  │  └─ 统一路由 auto            │      │
│  │  • 流式输出  │                  │                              │      │
│  │  • 公网连接  │                  │  • 人设 Prompt 注入           │      │
│  └─────────────┘                  │  • RAG 记忆系统               │      │
│                                   │  • 情感引擎                    │      │
│  ┌─────────────┐                  │  • 日志 & 监控面板            │      │
│  │  浏览器/PC   │ ◄══════════════► │  • SQLite 持久化              │      │
│  │  Web 管理面板│  HTTP/HTTPS      └──────────────────────────────┘      │
│  └─────────────┘                          │                              │
│                                            │ Cloudflare Tunnel           │
│                                            ▼                              │
│                                   ┌──────────────────────┐               │
│                                   │  Cloudflare 网络      │               │
│                                   │  (免费公网 HTTPS)     │               │
│                                   │  自动分配域名         │               │
│                                   └──────────────────────┘               │
│                                            │                              │
│                            ┌───────────────┼───────────────┐             │
│                            ▼               ▼               ▼             │
│                     ┌──────────┐    ┌──────────┐    ┌──────────┐         │
│                     │ 公网手机  │    │ 公网手机  │    │ 公网浏览器│         │
│                     │  App     │    │  App     │    │          │         │
│                     └──────────┘    └──────────┘    └──────────┘         │
└──────────────────────────────────────────────────────────────────────────┘
```

## 快速开始

### 1. 启动 PC 端服务

```bash
# 方式一：双击 server/start.bat（自动创建虚拟环境）
# 方式二：命令行
cd server
venv\Scripts\pip.exe install -r requirements.txt
venv\Scripts\python.exe main.py
```

启动后：
- 管理面板：http://localhost:8080/dashboard
- API 文档：http://localhost:8080/docs

### 2. 确保 Ollama 已运行（本地模型）

```bash
ollama serve          # 如果未运行
ollama list           # 查看已安装模型
```

### 3. 配置云端 API（可选）

在管理面板的「云端 API」页面配置，或通过 API：

```bash
# 通过 API 设置（推荐 DeepSeek，性价比最高）
curl -X POST http://localhost:8080/api/cloud/config \
  -H "Content-Type: application/json" \
  -d '{
    "provider": "deepseek",
    "api_key": "sk-your-api-key-here"
  }'

# 测试连接
curl -X POST http://localhost:8080/api/cloud/test
```

支持的云端提供商：

| 提供商 | 说明 | 默认模型 |
|--------|------|----------|
| DeepSeek | 性价比极高，国内访问快 | deepseek-chat |
| OpenAI | 效果最好 | gpt-4o |
| 通义千问 | 阿里云，国内访问快 | qwen-plus |
| 智谱 GLM | 免费额度大 | glm-4-flash |
| 月之暗面 Kimi | 长文本能力强 | moonshot-v1-8k |
| 自定义 | 任意 OpenAI 兼容 API | - |

### 4. 打开 Android App

1. 用 Android Studio 打开 `android/` 目录
2. 构建并安装到手机
3. 在设置中输入电脑 IP 地址（如 `192.168.1.50`）和端口 `8080`
4. 点击「连接」开始聊天

## 公网访问（Cloudflare Tunnel）

支持通过 Cloudflare Tunnel 将服务暴露到公网，让**不在同一局域网的用户**也能访问。

### 原理

```
PC (localhost:8080) → cloudflared 隧道 → Cloudflare 网络 → 公网 HTTPS 地址
```

- **免费**，无需购买域名或服务器
- **自动 HTTPS**，WebSocket 通过 WSS 协议安全传输
- **无需开端口**，不需要配置路由器或防火墙

### 使用步骤

#### 1. 启动 PC 端服务

```bash
cd server
start.bat
```

#### 2. 启动 Cloudflare Tunnel（新开一个终端）

```bash
# 方式一：双击 server/start_tunnel.bat
# 方式二：命令行
cd server
cloudflared-windows-amd64.exe tunnel --url http://localhost:8080
```

终端会输出类似：
```
Your quick Tunnel has been created! Visit it at:
https://abc-def-123.trycloudflare.com
```

#### 3. 公网用户访问

| 访问方式 | 操作 |
|----------|------|
| **浏览器** | 直接打开 `https://abc-def-123.trycloudflare.com/dashboard` |
| **Android App** | 设置 → 开启「公网地址」→ 粘贴 `https://abc-def-123.trycloudflare.com` → 连接 |
| **API 调用** | `POST https://abc-def-123.trycloudflare.com/api/chat` |

### 公网访问对比

| 特性 | 局域网 (WiFi/USB) | 公网 (Cloudflare Tunnel) |
|------|-------------------|--------------------------|
| 需要同一网络 | ✅ 是 | ❌ 不需要 |
| 协议 | `ws://` + `http://` | `wss://` + `https://` |
| 速度 | 最快（局域网直连） | 稍慢（经过 Cloudflare 中转） |
| 安全性 | 仅限本地 | HTTPS 加密 |
| 域名 | 需要知道 IP | 自动生成域名 |
| 费用 | 免费 | 免费 |
| 稳定性 | 稳定 | Quick Tunnel 每次重启 URL 变化 |

### Android App 设置说明

在 App 设置页面中：

1. **局域网连接（默认）**：填写电脑 IP 和端口，不需要开启公网地址
2. **公网连接**：
   - 开启「公网地址」开关
   - 在输入框中粘贴 Cloudflare Tunnel 的 URL（如 `https://abc-def-123.trycloudflare.com`）
   - 点击「连接」，App 会自动使用 WSS 协议连接

> 💡 公网和局域网配置可以同时保存，方便在不同网络环境下切换使用。

> ⚠️ Quick Tunnel 的 URL 每次重启 cloudflared 会变化。如需固定域名，可注册免费 Cloudflare 账号并使用命名隧道（Named Tunnel）。

## 防重复输出优化

针对小模型容易陷入重复循环的问题，系统实施了多层防重复策略：

### 1. 模型生成参数优化

| 参数 | 原值 | 新值 | 说明 |
|------|------|------|------|
| `repeat_penalty` | 1.3 | **1.8** | 大幅提高重复惩罚力度 |
| `repeat_last_n` | 64 | **256** | 扩大重复检测窗口到 256 token |
| `num_predict` | 256 | **150** | 限制最大生成 token 数 |
| `tfs_z` | - | **1.0** | Tail Free Sampling（仅 API 调用） |

以上参数同时在 `Modelfile` 和 `server/ollama_client.py` 中配置。修改 Modelfile 后需要重新创建模型：

```bash
ollama create elysia-lora -f Modelfile
```

### 2. System Prompt 反重复指令

在 `elysia_prompt.py` 的 System Prompt 中添加了【严格禁止重复】段落。

### 3. 实时重复检测与截断（后处理）

`ollama_client.py` 内置 5 层重复检测机制，每 30 个字符实时检测一次：

| 检测层 | 策略 | 触发条件 |
|--------|------|----------|
| 层1 | 连续相同句子 | 精确匹配 2 次 |
| 层2 | 短语级重复（2-8字） | 连续出现 3 次 |
| 层3 | 中等块重复（10-40字符） | 出现过即触发 |
| 层4 | 大段落重复（50-200字符） | 出现过即触发 |
| 层5 | 字符频率异常 | 某汉字占比 >15% |

检测到重复后自动截断到重复开始前的最后一个完整句子。

### 4. 硬字符限制（最后防线）

无论是否检测到重复，输出超过 **400 字符**时自动截断，防止极端情况下的超长重复输出。
（实际值以 `server/ollama_client.py` 的 `MAX_OUTPUT_CHARS` 为准。）

### 5. 启动脚本自动清理端口

`start.bat` 会在启动服务前自动检测并杀掉占用 8080 端口的旧进程，避免端口冲突。

---

## 模型路由策略

服务支持三种模型来源模式（在 `config.py` 中配置 `MODEL_SOURCE`）：

| 模式 | 说明 |
|------|------|
| `ollama` | 仅使用本地 Ollama 模型 |
| `cloud` | 仅使用云端 API |
| `auto` | **默认**。优先 Ollama，不可用时自动切换到云端 API |

所有模型都会自动注入爱莉希雅的 System Prompt 和 Few-Shot 示例，确保回复风格一致。

## 角色卡

人设**不再硬编码在代码里**，每个角色是一张 JSON 卡：

```
server/characters/*.json        内置卡，随项目发布（入库）
server/data/characters/*.json   用户自建卡（**不会**被推送到仓库）
```

同名 `id` 时用户卡覆盖内置卡——想微调内置角色不用改项目文件。

### 卡片字段

`id` / `name` / `system_prompt` 必填，其余可选：

| 字段 | 说明 |
|------|------|
| `id` | 唯一标识，只允许小写字母、数字、`_`、`-` |
| `name` | 显示名，例如「爱莉希雅」 |
| `full_name` / `source` | 全名、出处（例如《崩坏3》） |
| `description` | 一句话简介，给角色选择界面用 |
| `user_address` | 角色怎么称呼用户（爱莉希雅是「舰长」），记忆/画像注入时会跟着变 |
| `system_prompt` | 人设正文 |
| `few_shot` | Few-Shot 示例，`[{"role": "user"/"assistant", "content": "..."}]` |
| `greeting` | 首次连接的问候语 |
| `tags` | 标签列表 |

### 切换角色

面板「🎭 角色卡」页可以直接切换；也可以调接口：

```bash
# 列出全部角色（不含人设正文）
curl -H "Authorization: Bearer <api_token>" http://localhost:8080/api/characters

# 切换（下一轮对话立即生效，不需要重启）
curl -X POST -H "Authorization: Bearer <api_token>" \
     http://localhost:8080/api/characters/assistant/activate
```

也可用 `PUT /api/config {"active_character": "assistant"}`。

### 容错

- 单张卡片写坏（JSON 语法错、缺必填字段、`id` 非法）**只跳过那一张**并打印原因，
  不影响其它卡片，也不会让服务起不来。
- `active_character` 指向的卡片不存在时**不报错**，自动退回默认角色。
- 卡片大小有上限（提示词 20000 字、Few-Shot 40 条），防止一张畸形卡片撑爆上下文。

内置两张卡：`elysia`（爱莉希雅）与 `assistant`（无角色扮演的通用助手），
后者也可以当作写自己角色时的模板。

## 情感识别引擎

`emotion_engine.py` 提供多维情感分析，使 AI 回复更具同理心。

### 核心功能

| 功能 | 说明 |
|------|------|
| **多维情感分析** | 识别喜悦/悲伤/愤怒/恐惧/惊讶/厌恶/中性 7 种情绪 |
| **情绪强度评分** | 对每种情绪给出 0-1 强度评分 |
| **情绪趋势追踪** | 追踪对话过程中的情绪变化趋势 |
| **自适应 Prompt** | 根据用户情绪状态自动调整回复策略 |

### 情感关键词库

引擎内置 30+ 行关键词库，通过规则匹配和加权计算实现实时情感识别，支持中文情绪表达。

## RAG 记忆系统

内置 RAG（Retrieval-Augmented Generation）记忆系统，让爱莉希雅能"记住"过去的对话。

### 记忆流程

```
用户消息 → 语义检索记忆 → 注入 Prompt → AI 回复 → 保存对话到记忆库
              │                                    │
              ▼                                    ▼
        ┌─────────────┐                    ┌─────────────┐
        │ 记忆数据库    │                    │ 自动提取     │
        │ (向量存储)    │                    │ 用户关键信息  │
        │             │                    │ (偏好/姓名等) │
        │ • 对话历史    │                    └─────────────┘
        │ • 用户事实    │
        │ • 对话摘要    │
        └─────────────┘
```

### 记忆后端选择

在 `config.py` 中配置 `MEMORY_BACKEND`：

| 后端 | 配置值 | 内存占用 | 搜索精度 | 依赖 |
|------|--------|----------|----------|------|
| **TF-IDF** (默认) | `"tfidf"` | ~5MB | 良好 | scikit-learn |
| **ChromaDB** | `"chromadb"` | ~400MB | 精准 | chromadb |

```python
# server/config.py
MEMORY_BACKEND = "tfidf"      # 轻量模式（推荐）
MEMORY_BACKEND = "chromadb"   # 精准语义搜索模式
```

### 混合检索（BM25 + 向量）

TF-IDF 后端默认启用**混合检索**：一路是 TF-IDF 余弦（衡量"整体像不像"），
另一路是 **BM25**（衡量"关键词有没有精确命中"），两路结果用
**RRF（Reciprocal Rank Fusion）**融合——只看排名、不看分数量纲，所以不需要
做分数归一化。

**为什么需要**：纯向量对"必须精确命中的词"不够敏感。例如查询「猫咪」时，
`char_wb` 的二元组是「猫咪」，而记忆里写的是「橘**猫**」——**没有重叠的二元组，
相似度算出来是 0，再被阈值一过滤就一条都召回不了**。BM25 的「单字 + 相邻双字」
分词补上了这个洞。

实测（24 条事实 / 24 个查询，有明确正确答案）：

| 模式 | Top1 | Top3 |
|------|------|------|
| 混合检索 | **83%** | **88%** |
| 纯向量 | 71% | 75% |

中文分词策略：单字 + 相邻双字（双字抓"咖啡""名字"这类最小有意义单位，
单字保证召回），英文/数字按整词切。

可用 `PUT /api/config {"memory_hybrid_search": false}` 一键退回纯向量。

### 分层记忆（短期窗口 / 中期摘要 / 长期事实）

对话上下文由三层构成，解决"聊久了就忘了早前内容"的问题：

| 层 | 内容 | 来源 |
|----|------|------|
| 短期 | 最近 N 条原始消息 | `chat_messages`（`max_history_messages`，默认 20） |
| **中期** | 更早内容的滚动摘要 | 会话变长后**自动生成**，每个会话一份、原地覆盖 |
| 长期 | 提取出的用户事实 | `extract_and_save_facts()` 的模式匹配 |

**中期摘要的工作方式**：会话消息数超过 `memory_summary_trigger_messages`（默认 30）
之后，把「最近窗口之外」的旧消息交给模型压成一份摘要，记录 `covered_until`，
下次只总结新增的部分，不会重复压整段对话。摘要生成在**后台任务**里执行、
走并发闸门，抢不到槽位就下一轮再试，不影响回复速度。

> ⚠️ **摘要刻意不使用人设模型**。实测人设 LoRA 会把原文的「下周还有二面」
> 改写成「**下周一**要进行第二次面试」——凭空多出一个日期。摘要会被当作记忆
> 喂回给模型，**编造的细节比没有摘要更糟**，所以摘要走 `OLLAMA_SUMMARY_MODEL`
> （通用模型），并使用独立的低温度生成参数（关掉 mirostat）。
>
> 可用 `PUT /api/config {"memory_session_summary": false}` 关闭。

## Web 管理面板

访问 `http://localhost:8080/dashboard` 使用完整的 Web 管理面板：

| 页面 | 功能 |
|------|------|
| 📊 仪表盘 | 实时统计、状态指示灯、实时日志流 |
| 💬 聊天测试 | 网页端直接测试聊天（SSE 流式输出） |
| 🖥️ Ollama 设置 | Ollama 状态检测、模型列表、配置 |
| ☁️ 云端 API | 提供商选择、API Key、参数调整、测试连接、模型路由 |
| ⚙️ 服务设置 | 监听地址/端口/连接数/心跳/超时、人设预览 |
| 📋 日志 | 系统日志浏览（支持级别过滤、实时推送） |
| 📱 连接设备 | 当前连接设备列表、连接历史日志 |
| 🧠 记忆管理 | 浏览记忆库条目（事实/对话/摘要）、按内容筛选、**删除单条记忆** |
| 🌱 学习画像 | **可视化「她记住了什么」**：学习进度（各维度完成度）、用户画像（大五人格 / 沟通风格 / 兴趣话题 / 情绪 / 活跃时段）、记忆神经网络（节点数、网络密度、概念类别分布、中心概念、最强关联） |
| 💾 数据管理 | 导出全部对话/记忆（JSON）、数据库备份与备份列表 |
| 🎭 角色卡 | 查看/切换角色、预览人设正文 |

> **「学习画像」页是只读展示**：它调用的是早就存在的 `/api/learning/progress`、
> `/api/learning/profile`、`/api/learning/network` 三个接口，**不改动任何学习逻辑**。
> 之前这些数据算出来了却没有任何界面能看到，这一页只是把它显示出来。

公网用户也可以通过 `https://xxx.trycloudflare.com/dashboard` 访问管理面板。

## 网络连接方式

| 方式 | 说明 | 适用场景 |
|------|------|----------|
| **WiFi（局域网）** | 手机和电脑在同一 WiFi，输入电脑 IP | 家庭/办公室 |
| **USB** | ADB 端口转发 `adb reverse tcp:8080 tcp:8080` | 开发调试 |
| **Cloudflare Tunnel** | 通过公网 HTTPS/WSS 访问 | 不在同一网络、远程访问 |

### USB 端口转发

```bash
# 电脑端执行
adb reverse tcp:8080 tcp:8080
# 手机端设置中选择 USB，IP 填 localhost
```

## 多电脑协同推理（分布式 Ollama）

如果你有多台电脑，可以将**推理和服务分开部署**，让有 GPU 的电脑专门跑模型，其他电脑负责服务调度。

### 架构示意

```
┌─────────────────┐         ┌─────────────────────┐
│  核显电脑 (主服务) │         │  RTX 4060 电脑 (推理)  │
│                 │  HTTP   │                     │
│  FastAPI 服务    │ ◄═════► │  Ollama 推理服务      │
│  SQLite 数据库   │  调用   │  (加载大模型)         │
│  RAG 记忆系统    │         │                     │
│  管理面板        │         │  只负责 GPU 推理      │
│  WebSocket 管理  │         │                     │
└─────────────────┘         └─────────────────────┘
         ▲
         │ WiFi/公网
         ▼
   ┌─────────────┐
   │  Android App │
   └─────────────┘
```

**核心原理**：Ollama 本身就是 HTTP API 服务（默认端口 11434），FastAPI 服务端只需将 `OLLAMA_BASE_URL` 改为独显电脑的局域网 IP。

### 配置步骤

#### 1. RTX 4060 电脑（推理节点）

```bash
# 允许局域网远程访问（必须设置）
set OLLAMA_HOST=0.0.0.0
ollama serve

# 拉取模型
ollama pull qwen2.5:14b
ollama pull qwen2.5:7b
ollama pull elysia-lora
```

#### 2. 核显电脑（服务节点）

修改 `server/config.py`：

```python
OLLAMA_BASE_URL = "http://192.168.1.100:11434"  # 替换为实际 IP
OLLAMA_MODEL = "qwen2.5:14b"
```

然后正常启动服务。

#### 3. 验证连接

```bash
curl http://192.168.1.100:11434/api/tags
curl http://localhost:8080/api/status
```

### 推荐模型配置

| GPU | 推荐模型 | 显存占用 | 说明 |
|-----|----------|----------|------|
| RTX 4060 (8GB) | qwen2.5:14b-q4 | ~9GB | 14B 量化版，质量好 |
| RTX 4060 (8GB) | qwen2.5:7b | ~4.7GB | 7B 原版，速度快 |
| RTX 4060 (8GB) | elysia-lora | 取决于基座 | 自定义微调模型 |
| RTX 4090 (24GB) | qwen2.5:32b | ~19GB | 32B 量化版 |
| 核显/无 GPU | 云端 API | 0GB | 走 DeepSeek/OpenAI |

### 三种部署模式对比

| 模式 | 场景 | 配置 |
|------|------|------|
| **单机部署** | 一台电脑既有 GPU 又跑服务 | 默认配置，`OLLAMA_BASE_URL=http://localhost:11434` |
| **分布式部署** | 独显跑推理，核显跑服务 | 修改 `OLLAMA_BASE_URL` 为独显电脑 IP |
| **混合模式** | 本地无 GPU，用云端 API 兜底 | `MODEL_SOURCE=auto`，自动在 Ollama 和云端之间切换 |

> 💡 分布式部署 + `MODEL_SOURCE=auto` 可以实现：优先用独显电脑的 Ollama，如果独显电脑离线则自动切换到云端 API，保证服务永不中断。

## 语音合成（TTS）

让 AI 的回复**能出声**。默认**关闭**，需要显式打开 —— 突然出声很打扰。

### 架构：Controller + Adapter

上层只跟 `tts.TTSController` 打交道，具体引擎由它按优先级挑、
**失败自动降级**，并把「实际是谁干的」如实返回（响应里的 `engine` 字段）——
不会让你以为听到的是 A、其实是 B 在念。

```text
API / 面板
    ↓
TTSController（选引擎 · 失败降级 · 音频缓存）
    ↓
┌────────────┬──────────────┬─────────────────┐
│  edge-tts  │  Windows     │  GPT-SoVITS     │
│ 在线 / 首选 │  SAPI / 兜底  │ 将来（zjy10）    │
└────────────┴──────────────┴─────────────────┘
```

| 引擎 | 联网 | 定位 |
|------|------|------|
| `edge` | 需要 | 微软 Edge 公开语音服务（**不需要 API Key**），中文女声自然 —— 默认首选 |
| `sapi` | 不需要 | Windows 系统自带，**零依赖**，音色机械 —— 兜底 |

> **这不是「爱莉希雅的声音」。** 那是 zjy10 / GPT-SoVITS 的目标。
> 这里给的是「能说话、且不难听」。将来接 GPT-SoVITS 时只需再加一个 Adapter
> 并加进优先级列表，上层不用改。

### 音频缓存

按 `sha256(文本 + 引擎 + 音色 + 语速)` 落盘到 `data/tts_cache/`，
同一句话反复播放只合成一次。超出 `tts_cache_max_mb` 按「最久未使用」清理。

音频通过 `/tts_cache/` **签名路由**提供（不是静态挂载）：未设置 `api_token` 时保持裸 URL；
设置 Token 后，接口返回的 URL 自带 `?exp=...&sig=...`，过期或签名不符会返回 401，客户端应直接使用接口返回值。

### 面板上的用法

聊天页顶部有一条**语音工具条**：

- **未启用时**：只显示一个「🔊 启用语音」按钮
- **启用后**：☑ 自动朗读 / 引擎 / 音色 / 语速 / 缓存占用 / 清缓存 / 关闭
- 每条 AI 回复的右下角有 **🔊 播放** 按钮。再点一次 = 停止；
  切到另一条会自动停掉上一条

> 工具条**始终可见**（哪怕未启用）—— 把开关藏在设置页里等于没有开关，
> 用户根本找不到。

### 相关端点

| 方法 | 路径 | 说明 |
|------|------|------|
| GET | `/api/tts/engines` | 可用引擎 + 各自音色 + 当前配置 |
| POST | `/api/tts` | 合成语音，返回 `{url, engine, mime, duration_ms, cached}` |
| GET | `/api/tts/cache` | 缓存占用统计 |
| POST | `/api/tts/cache/clear` | 清空缓存 |

```bash
# 打开语音
curl -X PUT http://localhost:8080/api/config \
  -H 'Content-Type: application/json' \
  -d '{"tts_enabled": true, "tts_engine": "auto"}'

# 合成
curl -X POST http://localhost:8080/api/tts \
  -H 'Content-Type: application/json' \
  -d '{"text": "你好呀"}'
# -> {"url": "/tts_cache/xxxx.mp3", "engine": "edge", "mime": "audio/mpeg", ...}
```

---

## API 端点

### 聊天与会话

| 方法 | 路径 | 说明 |
|------|------|------|
| POST | `/api/chat` | 聊天（REST，支持流式 SSE） |
| WS | `/ws/chat` | 聊天（WebSocket 实时流式） |
| POST | `/api/chat/stop` | 停止当前生成 |
| POST | `/api/sessions` | 创建会话 |
| GET | `/api/sessions` | 会话列表 |
| GET | `/api/session/list` | 会话列表（详细） |
| GET | `/api/session/stats` | 会话统计 |
| DELETE | `/api/sessions/{id}` | 删除会话及所有消息 |
| PUT | `/api/sessions/{id}/close` | 关闭会话 |
| GET | `/api/messages/{id}` | 消息历史 |
| DELETE | `/api/messages/{id}` | 删除单条消息 |
| GET | `/api/messages/search?q=xxx` | 搜索消息内容 |

### 云端 API 管理

| 方法 | 路径 | 说明 |
|------|------|------|
| GET | `/api/cloud/providers` | 获取支持的提供商列表 |
| GET | `/api/cloud/config` | 获取当前云端配置 |
| POST | `/api/cloud/config` | 更新云端配置（API Key 等） |
| POST | `/api/cloud/test` | 测试云端 API 连接 |

### 模型管理

| 方法 | 路径 | 说明 |
|------|------|------|
| GET | `/api/model/check` | 检查 Ollama 模型状态 |
| POST | `/api/model/check` | 强制刷新模型状态 |
| GET | `/api/model/info` | 模型详细信息 |

### 记忆系统

| 方法 | 路径 | 说明 |
|------|------|------|
| GET | `/api/memory/stats` | 记忆库统计（对话/事实/摘要数量） |
| GET | `/api/memory/search?q=关键词` | 语义搜索记忆 |
| POST | `/api/memory/fact` | 手动添加用户事实 |
| POST | `/api/memory/summary` | 添加对话摘要 |
| POST | `/api/memory/clear` | 清空记忆 |
| POST | `/api/memory/cleanup` | 手动触发记忆清理 |
| POST | `/api/memory/auto-cleanup` | 自动清理过期记忆 |
| GET | `/api/memory/entries?collection=facts` | 列出某集合的记忆条目（管理界面用，不走相似度检索） |
| DELETE | `/api/memory/entries/{collection}/{id}` | **删除单条记忆**（集合名做白名单校验） |
| GET | `/api/memory/export` | 导出记忆数据 |
| POST | `/api/memory/import` | 导入记忆数据 |

### 对话导出与数据库备份

| 方法 | 路径 | 说明 |
|------|------|------|
| GET | `/api/sessions/{id}/export?format=json` | 导出单个会话（`format=md` 返回可读 Markdown 文件） |
| GET | `/api/export/all` | 导出全部会话与消息（完整对话留档） |
| POST | `/api/db/backup?keep=7` | 立刻做一次数据库快照备份（`VACUUM INTO`，不需要停服） |
| GET | `/api/db/backups` | 列出已有备份 |

> 备份默认**每 24 小时自动做一次**、保留最近 7 份，可用
> `PUT /api/config` 调整 `db_backup_interval_hours`（0 = 关闭）与 `db_backup_keep`。
> 备份文件在 `server/data/backups/`，不入库。

### 角色卡

| 方法 | 路径 | 说明 |
|------|------|------|
| GET | `/api/characters` | 列出全部角色卡（不含人设正文） |
| GET | `/api/characters/{id}` | 取单张卡片的完整内容（含人设与 Few-Shot） |
| POST | `/api/characters/{id}/activate` | 切换当前角色（下一轮对话生效） |
| GET | `/api/prompt/current` | 当前生效的系统提示词（来自当前角色卡） |

### 情绪分析

| 方法 | 路径 | 说明 |
|------|------|------|
| GET | `/api/emotion/analyze` | 分析当前对话情感 |
| GET | `/api/emotion/trend/{session_id}` | 会话情感趋势 |
| POST | `/api/emotion/reset` | 重置情感追踪 |

### 用户学习

| 方法 | 路径 | 说明 |
|------|------|------|
| GET | `/api/learning/profile` | 用户画像（基本信息/性格/风格/偏好/情感） |
| GET | `/api/learning/progress` | 学习进度（各维度完成度/置信度） |
| GET | `/api/learning/network` | 记忆神经网络统计（节点/边/密度/中心节点） |
| GET | `/api/learning/context?q=xxx` | 获取个性化上下文（调试用） |
| GET | `/api/learning/summary` | 用户摘要 |
| POST | `/api/learning/reset` | 重置用户学习数据 |

### 系统配置

| 方法 | 路径 | 说明 |
|------|------|------|
| GET | `/api/config` | 获取运行时配置 |
| PUT | `/api/config` | 更新运行时配置（持久化） |

### 系统监控

| 方法 | 路径 | 说明 |
|------|------|------|
| GET | `/` | 服务首页（返回名称/版本/状态） |
| GET | `/health` | 存活探针（轻量级，只回答"进程还在吗"） |
| GET | `/ready` | **就绪探针**（额外检查数据库、模型来源、生成闸门） |
| GET | `/api/status` | 服务状态（Ollama/GPU/连接数） |
| GET | `/api/logs` | 系统日志 |
| GET | `/api/logs/connections` | 连接日志 |
| GET | `/dashboard` | Web 管理面板 |
| WS | `/ws/logs` | 实时日志流 |

### `/health` 与 `/ready` 的区别

这两个别混用：

| 端点 | 回答的问题 | 失败时 |
|------|-----------|--------|
| `/health` | 进程还活着吗？ | 只在进程挂了时不可用 |
| `/ready` | **现在真的能提供服务吗？** | 任一检查不过返回 **503** |

`/ready` 会检查数据库可读、模型来源可用、生成闸门是否正常。
**反向代理 / Cloudflare Tunnel 应该用它来判断要不要把流量打过来** ——
只用 `/health` 的话，进程活着但模型没起来时，流量照样会被打进来然后全部失败。

> 注意：`/ready` 里的 Ollama 探测**刻意不重试**（`check_status(attempts=1)`），
> 探针必须快速返回，不能因为重试把自己拖慢。

## API 认证与安全

### Token 认证

服务支持可选的 API Token 认证，适合公网访问时保护 API 不被滥用：

```python
# server/config.py
API_TOKEN = ""              # 留空 = 不需要认证（局域网推荐）
```

也可以不重启就改：`PUT /api/config {"api_token": "<your-token>"}`。
**注意**：设了 Token 之后，`/api/config`、`/api/memory/*`、`/api/learning/*` 等管理接口
都会要求认证（这是修复后的正确行为）。

设置 Token 后，所有 API 请求需要在 Header 中携带：

```bash
curl -H "Authorization: Bearer <your-token>" http://localhost:8080/api/status
```

> 💡 以下端点**不需要认证**：首页 `/`、健康检查 `/health`、管理面板 `/dashboard`、静态文件 `/static/*`、接口文档 `/docs`。
>
> ⚠️ **WebSocket 也受 Token 保护**：`/ws/chat` 与 `/ws/logs` 在设置 `api_token` 后需在握手时携带令牌
> （`Sec-WebSocket-Protocol: bearer.<token>`、`?token=<token>` 或 `Authorization: Bearer <token>`），
> 未带令牌会被拒绝；`/ws/logs` 同样校验，避免聊天正文泄露。

### 速率限制

服务内置速率限制防止滥用：

| 接口 | 限制 |
|------|------|
| 通用 API | 120 次/分钟/IP |
| 聊天接口 `/api/chat` | 60 次/分钟/IP |

超过限制返回 `429 Too Many Requests`：

```json
{"detail": "请求过于频繁，请稍后再试", "retry_after": 60}
```

可在 `config.py` 中调整：

```python
RATE_LIMIT_PER_MINUTE = 120       # 通用限制（0 = 不限制）
CHAT_RATE_LIMIT_PER_MINUTE = 60   # 聊天接口限制
```

### 健康检查

`GET /health` 返回轻量级健康状态，适合负载均衡器或客户端探测：

```json
{
  "status": "ok",
  "timestamp": "2025-01-01T00:00:00",
  "ollama": true,
  "cloud_configured": false,
  "active_connections": 2
}
```

## Android 客户端功能

### 消息操作

长按任意消息气泡可弹出操作菜单：

| 操作 | 说明 |
|------|------|
| 📋 复制 | 复制消息文本到剪贴板 |
| 🔄 重新发送 | 重新发送用户消息（移除后续对话） |
| 🔄 重新生成 | 让 AI 重新生成回复 |

### 消息状态指示

用户消息旁显示发送状态图标：

| 图标 | 状态 | 说明 |
|------|------|------|
| ⏳ | 发送中 | 消息正在发送 |
| ✓ | 已发送 | 消息已发出 |
| ✓✓ | 已送达 | 服务器已接收 |
| ❌ | 发送失败 | 发送失败，可长按重试 |

### 断线自动重连

WebSocket 断开后自动重连，采用**指数退避**策略：

- 第 1 次：1 秒后重连
- 第 2 次：2 秒后重连
- 第 3 次：4 秒后重连
- 第 4 次：8 秒后重连
- 第 5 次：16 秒后重连
- 5 次失败后提示用户手动重连

## 树莓派客户端

树莓派客户端 (`rpi_client/`) 可作为独立终端连接 PC 服务端进行聊天：

| 文件 | 说明 |
|------|------|
| `elysia_client.py` | 主客户端，通过 WebSocket 连接服务端 |
| `elysia_cli.py` | 命令行交互工具，在终端直接与爱莉希雅对话 |
| `setup.py` | 安装脚本 |
| `install.sh` | 一键安装（Linux/Raspberry Pi） |
| `requirements.txt` | Python 依赖 |

```bash
# 树莓派上一键安装
cd rpi_client
bash install.sh
```

## 技术栈

| 组件 | 技术方案 |
|------|----------|
| PC 后端 | Python FastAPI + SQLite + WebSocket |
| 本地推理 | Ollama（GPU 加速） |
| 云端推理 | OpenAI 兼容协议（DeepSeek/OpenAI/通义千问/智谱/Kimi） |
| 人设注入 | System Prompt + Few-Shot 示例对话 |
| 情感引擎 | 规则匹配 + 多维加权情感分析 |
| 记忆系统 | RAG 双后端（TF-IDF / ChromaDB） |
| 公网隧道 | Cloudflare Tunnel（免费 HTTPS/WSS） |
| 安全 | CORS 中间件 + 可选 Token 认证 + 速率限制 |
| Android UI | Kotlin + Jetpack Compose + Material3 |
| Android 网络 | OkHttp WebSocket（WS/WSS 双协议 + 自动重连） |
| 消息协议 | JSON over WebSocket（实时流式输出） |
| 消息功能 | 复制/重发/重新生成/状态指示 |
| 用户学习 | 记忆神经网络 + LLM 辅助分析 + 按 `device_id` 分文件隔离（非账号级安全边界） |
| 配置持久化 | JSON 文件运行时配置持久化 |
| 主题风格 | 爱莉希雅粉色系（深色/浅色双主题） |
| 数据持久化 | SharedPreferences（聊天记录/配置/主题） |

## 数据库设计

### PC 端（SQLite）

| 表名 | 说明 |
|------|------|
| `chat_sessions` | 聊天会话（设备、连接方式、消息数、标题 `title`） |
| `chat_messages` | 聊天消息（角色、内容、token 数、响应时间） |
| `connection_logs` | 连接日志（设备、IP、事件） |
| `system_logs` | 系统日志（级别、分类、消息） |

> 使用 `PRAGMA user_version` 做顺序迁移（当前 v1：`chat_sessions.title`）；全新库建表时直接带最新字段。

### 记忆存储

| 后端 | 存储位置 | 数据格式 |
|------|----------|----------|
| TF-IDF | `server/data/memory_tfidf/*.json` | JSON 文件 |
| ChromaDB | `server/data/memory_db/` | 向量数据库 |

### 学习数据存储

| 文件 | 说明 |
|------|------|
| `server/data/user_learning/user_profile.json` | 用户画像（默认设备） |
| `server/data/user_learning/profile_{device_id}.json` | 按 `device_id` 分文件隔离的画像（客户端自报，不是鉴权边界） |
| `server/data/runtime_config.json` | 运行时配置持久化 |

## 依赖环境

### PC 端
- Python 3.10+
- Ollama（本地模型，可选）
- 云端 API Key（可选）
- cloudflared（公网访问，已包含在 server 目录）
- 虚拟环境已配置（`server/venv/`）

### Python 依赖
```
fastapi, uvicorn, httpx, pydantic, websockets    # 核心服务
cryptography                                      # 加密支持
# 速率限制为手写实现，不依赖 slowapi
```

> 💡 可选记忆后端依赖：
> - `scikit-learn` + `scipy` + `numpy` — TF-IDF 记忆后端
> - `chromadb` — ChromaDB 向量记忆后端

### Android 端
- Android Studio Hedgehog+
- Android SDK 34
- Kotlin 1.9.22
- Jetpack Compose BOM 2024.01.00

## 用户学习引擎（记忆神经网络）

内置智能学习系统，AI 通过持续对话逐步了解用户，构建个性化记忆神经网络，实现越来越贴合用户的回复。

### 学习架构

```
用户消息 → 多维度分析 → 知识图谱更新 → 个性化 Prompt 注入
              │                │                    │
              ▼                ▼                    ▼
        ┌──────────┐   ┌──────────────┐   ┌──────────────┐
        │ 规则引擎   │   │ 记忆神经网络  │   │ 个性化回复    │
        │ (实时)    │   │ (加权图结构)  │   │ (Prompt增强)  │
        ├──────────┤   │              │   ├──────────────┤
        │ LLM 分析  │   │ 节点=知识    │   │ 根据用户性格  │
        │ (每10条)  │   │ 边=关联强度  │   │ 调整回复风格  │
        └──────────┘   └──────────────┘   └──────────────┘
```

### 六大核心能力

| 能力 | 说明 |
|------|------|
| **用户画像构建** | 自动提取名字、职业、地点等基本信息，分析五大人格特质 |
| **情感分析** | 实时识别积极/消极/兴奋情绪，追踪情感趋势 |
| **聊天习惯学习** | 分析活跃时间、话题偏好、沟通风格（正式/随意/emoji使用） |
| **记忆神经网络** | 带权重的知识图谱，节点间相互关联，自动衰减旧记忆 |
| **LLM 深度分析** | 每 10 条消息调用 LLM 做深度用户理解（性格/兴趣/目标） |
| **反馈修正循环** | 用户纠正信息时自动修正知识图谱（"不是XX，是YY"） |

### 知识图谱结构

- **节点** = 知识点（偏好、目标、观点、习惯、社交关系等 10 大类）
- **边** = 关联强度（同时出现的知识节点自动建立连接）
- **权重** = 重要程度（0.05~1.0，高频访问增强，长期未访问衰减）
- **记忆衰减**：30 天未访问权重 ×0.5，90 天 ×0.1，最低 0.05（永不完全遗忘）

### 个性化注入

每次 AI 回复时，自动将学习到的用户画像注入 System Prompt：
- 用户基本信息（名字、职业、地点）
- 性格特点（外向/内向、开放/保守）
- 沟通风格偏好（正式/随意、简洁/详细）
- 兴趣话题（按频次排序的 Top 5）
- 情感状态（近期主导情绪）
- 知识图谱中的关键节点（与当前话题相关的高权重知识）

## 配置持久化

服务端运行时配置变更自动保存到 `server/data/runtime_config.json`，服务重启后自动恢复。

### 持久化配置项

| 配置 | 说明 |
|------|------|
| `cloud_provider` | 云端 API 提供商 |
| `cloud_api_key` | API Key |
| `model_source` | 模型路由模式 |
| `memory_backend` | 记忆后端选择 |
| `rate_limit_per_minute` | 速率限制 |

## Android 客户端改进

### 数据持久化

- **聊天记录持久化**：通过 SharedPreferences 保存最多 500 条消息，App 重启不丢失
- **服务器配置持久化**：IP、端口、公网地址等配置自动保存，下次打开自动恢复
- **自动连接**：开启后 App 启动时自动连接上次的服务器

### 主题切换

- 支持**深色/浅色主题**切换，顶部栏一键切换 🌙/☀️
- 爱莉希雅粉色系配色，深色和浅色两种方案
- 主题偏好自动持久化

## 快速命令参考

```bash
# 启动服务
cd server && start.bat

# 启动公网隧道（另一个终端）
cd server && start_tunnel.bat

# 配置云端 API
curl -X POST http://localhost:8080/api/cloud/config \
  -H "Content-Type: application/json" \
  -d '{"provider":"deepseek","api_key":"sk-your-key"}'

# 查看服务状态
curl http://localhost:8080/api/status

# 健康检查
curl http://localhost:8080/health

# 查看记忆统计
curl http://localhost:8080/api/memory/stats

# 带 Token 认证的请求（把 <your-token> 换成你在 /api/config 里设置的值）
curl -H "Authorization: Bearer <your-token>" http://localhost:8080/api/status
```

---

# 修复记录（2026-09-21）

本版本针对代码审查发现的问题做了集中修复，以下是**行为发生变化**的部分，使用前请留意。

## 安全

| 问题 | 修复 |
|------|------|
| **认证形同虚设**：`_check_api_token` 把 `/api/config`、`/api/memory`、`/api/learning`、`/api/emotion`、`/api/logs`、`/api/model`、`/api/session` 全列为免认证前缀，局域网内任何人都能改配置、清空记忆 | 白名单只保留 `/static`、`/ws`、`/health`、`/`、`/dashboard`、`/docs` 等；其余接口一律需要 Token |
| **运行时设置 api_token 不生效**：鉴权读的是 `config.py` 的模块常量，永不刷新 | 改为每次从运行时配置读取；Token 比较用 `hmac.compare_digest` |
| CORS `allow_origins=["*"]` | 改为 `config.CORS_ORIGINS`，默认只允许本机来源 |
| 全局异常把 `str(exc)` 返回给客户端 | 只返回通用提示，详情写日志 |

> ⚠️ **升级提醒**：如果你之前以为设了 Token 其实没生效，升级后请先通过
> `PUT /api/config` 设置 `api_token`，否则所有管理接口都无需认证。

## 功能性 Bug

| 问题 | 修复 |
|------|------|
| **对话历史取反**：`get_messages` 用 `ORDER BY created_at ASC LIMIT 7`，取到的是**最早** 7 条，多轮对话记忆永远卡在开头 | 新增 `get_recent_messages()`，取最近 N 条并按时间正序返回 |
| 消息排序不稳定：`created_at` 只有秒级精度 | 排序键改为 `(created_at, rowid)` |
| **路由遮蔽**：`/api/messages/search` 被 `/api/messages/{session_id}` 抢先匹配，搜索接口从未可用 | 调整注册顺序，search 在前 |
| `/api/model/info` 在 cloud 模式下引用不存在的 `config.CLOUD_PROVIDERS` → 500 | 改用 `cloud_client.CLOUD_PROVIDERS` |
| `/api/model/info` 用 `ollama_client.GENERATION_OPTIONS`（实例属性不存在）→ 500 | 改为模块级导入 |
| `/api/health/detailed` 调用不存在的 `connection_manager.get_stats()` → 500 | 实现 `get_stats()`；`psutil` 未安装时降级而非报错 |
| **记忆清理/导出永远为空**：用 `search(coll, "")` 列全部，空查询在 TF-IDF 下被阈值过滤 | 新增 `list_all()` 接口，清理/裁剪/导出全部改用它 |
| **运行时配置大半不生效**：限流、超时、连接数等读的是模块常量 | 新增 `config.runtime()`，这些配置改为实时读取 |
| `/api/config` 两处默认值不一致（30/15 vs 120/60） | 统一为 120/60 |
| **上下文必然溢出**：`num_ctx=2048` 装不下人设+8组Few-Shot+记忆+画像+历史，System Prompt 最先被截断 | `num_ctx` 提到 4096；Few-Shot 可用 `use_fewshot_local` 关闭；记忆/画像/历史条数均可配置 |
| **流式重复输出**：末尾重复检测会把整段已输出文本再发一遍 | 用 `sent_len` 跟踪已发送长度，只补发增量；无法撤回时只记告警 |
| 截断分支切片索引错误（用 `full_content` 长度索引 `truncated`） | 修正为基于 `sent_len` |
| **多用户是死代码**：`set_device()` 零调用，所有设备共用一个画像和消息缓冲区 | 新增 `use_device()`/`device_scope()` 并接入 REST 与 WebSocket 路径；缓冲区按设备隔离 |
| 性别字段存成整句（正则无捕获组，回退 `group(0)`） | 补上捕获组 |
| 纠错检测正则过宽（"不是我不想，是真的没时间"会被判成纠正并改写知识图谱） | 收紧为「明确纠正动词」或「第一人称 + 极短否定-修正对」 |
| 终止标志是全局单键，一个用户点终止会打断所有人；WebSocket 完全不支持终止 | 改为按会话隔离，WebSocket 路径也支持 |
| 云端路径 token 统计恒为 0 | 说明：云端流式响应本身不返回用量，前端展示为 0 属预期 |
| `/api/session/list` 的"最后一条消息"实际取的是第一条；`message_count` 被 `limit=100` 截断 | 新增 `get_session_overview()`，用聚合查询一次取回 |
| `/api/session/stats` 与 `/api/session/list` 是 N+1 查询 | 改为单次聚合查询 |
| 同名函数 `list_sessions` 定义了两次 | 重命名为 `list_sessions_overview` |
| 日志每条都同步写 SQLite，阻塞事件循环；`system_logs` 无清理策略 | 改为后台线程 + 队列异步落库；新增 `trim_system_logs()` 保留上限 |
| 关闭时只关当前线程的 SQLite 连接 | 新增 `close_all_connections()`，并接入优雅关闭 |
| 未设置 `PRAGMA busy_timeout` | 加上 5s 超时 + `synchronous=NORMAL` |
| 服务"uptime"用的是 `psutil.boot_time()`（系统开机时长） | 改为服务自身启动时间 |
| 非流式分支 `chunk["content"]` 可能 KeyError | 改用 `.get()` |

## 依赖

- 移除 `slowapi`（代码从未 import，限流是手写的）
- `scikit-learn` 由注释改为正式依赖（`MEMORY_BACKEND` 默认就是 `tfidf`，缺了它只能退化成字符级匹配）
- 新增可选依赖 `psutil`

## 运行时配置项完整参考

全部 **40 个键**都可以通过 `PUT /api/config` 设置并**立即生效**（需重启的单独标注）：

```json
{
  "api_token": "你的访问令牌",
  "rate_limit_per_minute": 120,
  "chat_rate_limit_per_minute": 60,
  "request_timeout": 120,
  "max_connections": 10,
  "heartbeat_interval": 30,
  "num_ctx": 4096,
  "use_fewshot_local": true,
  "max_history_messages": 20,
  "memory_context_max_chars": 800,
  "learning_context_max_chars": 600,
  "model_retry_attempts": 3,
  "max_concurrent_generations": 2,
  "system_logs_max_rows": 20000,
  "chat_messages_max_per_session": 500,
  "db_backup_interval_hours": 24,
  "db_backup_keep": 7,
  "memory_hybrid_search": true,
  "memory_session_summary": true,
  "memory_summary_trigger_messages": 30,
  "memory_summary_step": 20,
  "memory_summary_model": "qwen3.8-27b:latest",
  "active_character": "elysia",
  "tts_enabled": false,
  "tts_engine": "auto",
  "tts_voice": "",
  "tts_speed": 1.0,
  "tts_auto_play": false,
  "tts_cache_max_mb": 200
}
```

### 服务与访问控制

| 键 | 默认 | 说明 |
|----|------|------|
| `api_token` | `""` | 访问令牌。设为非空后管理类接口都要求认证 |
| `rate_limit_per_minute` | `120` | 全局每分钟请求上限 |
| `chat_rate_limit_per_minute` | `60` | 聊天接口单独的每分钟上限 |
| `request_timeout` | `120` | 单次请求超时（秒） |
| `max_connections` | `10` | WebSocket 并发连接上限 |
| `heartbeat_interval` | `30` | WS 心跳间隔（秒） |

### 模型与上下文

| 键 | 默认 | 说明 |
|----|------|------|
| `model_source` | `"auto"` | `auto`（本地优先，不可用切云端）/ `ollama` / `cloud` |
| `num_ctx` | `4096` | 上下文窗口。**调小会导致人设被静默截断** |
| `use_fewshot_local` | `true` | 本地路径是否带 Few-Shot（占约 500 token） |
| `max_history_messages` | `20` | 短期窗口：带多少条历史 |
| `memory_context_max_chars` | `800` | 记忆注入上限 |
| `learning_context_max_chars` | `600` | 用户画像注入上限 |
| `model_retry_attempts` | `3` | 模型调用重试次数（只重试建连阶段） |

### 云端 API

| 键 | 默认 | 说明 |
|----|------|------|
| `cloud_provider` | `"deepseek"` | 服务商 |
| `cloud_api_key` | `""` | API Key（**持久化时加密**） |
| `cloud_model` | `""` | 模型名；留空用服务商默认 |
| `cloud_temperature` | `0.7` | 云端采样温度 |
| `cloud_max_tokens` | `512` | 云端单次最大输出 token |
| `cloud_use_fewshot` | `true` | 云端是否带 Few-Shot |

### 记忆

| 键 | 默认 | 说明 |
|----|------|------|
| `memory_backend` | `"tfidf"` | `tfidf`（轻量）/ `chromadb`（精准）。**需重启** |
| `memory_hybrid_search` | `true` | 混合检索（BM25 + 向量）；关掉退回纯向量 |
| `memory_session_summary` | `true` | 会话中期摘要 |
| `memory_summary_trigger_messages` | `30` | 超过多少条消息才开始生成摘要 |
| `memory_summary_step` | `20` | 窗口外新增多少条后重新总结一次 |
| `memory_summary_model` | `qwen3.8-27b:latest` | 摘要用的模型。**不要用人设 LoRA**（会编造细节） |
| `memory_max_conversations` | `5000` | 对话记忆条数上限 |
| `memory_max_facts` | `2000` | 长期事实条数上限 |
| `memory_max_summaries` | `500` | 摘要条数上限 |

### 可靠性与数据保留

| 键 | 默认 | 说明 |
|----|------|------|
| `max_concurrent_generations` | `2` | 同时生成数上限（闸门），满了返回 429 |
| `system_logs_max_rows` | `20000` | 系统日志表保留行数 |
| `chat_messages_max_per_session` | `500` | 单会话消息保留上限（超出裁掉最旧的） |
| `db_backup_interval_hours` | `24` | 自动备份间隔（小时）；`0` = 关闭 |
| `db_backup_keep` | `7` | 保留最近几份备份 |

### 角色

| 键 | 默认 | 说明 |
|----|------|------|
| `active_character` | `"elysia"` | 当前角色卡 id；下一轮对话生效 |

### 语音合成

| 键 | 默认 | 说明 |
|----|------|------|
| `tts_enabled` | `false` | 是否启用语音合成。**默认关**（突然出声很打扰） |
| `tts_engine` | `"auto"` | `auto`（按优先级挑，edge 优先，失败落 SAPI）/ `edge` / `sapi` |
| `tts_voice` | `""` | 音色标识；空表示用引擎默认 |
| `tts_speed` | `1.0` | 语速倍率 |
| `tts_auto_play` | `false` | 聊天回复是否自动朗读 |
| `tts_cache_max_mb` | `200` | 音频缓存上限（MB），超出按「最久未使用」清理 |

> `memory_backend` 是唯一需要重启才能切换的项（后端在进程启动时实例化）。

## 测试

所有测试脚本都可以单独跑，也可以用汇总入口一次跑完（推荐，CI 用的就是它）：

```bash
cd server
./venv/Scripts/python.exe run_tests.py      # 汇总入口：全部脚本依次执行并汇总结果
```

| 脚本 | 覆盖内容 | 需要 Ollama |
|------|----------|-------------|
| `tests/test_regressions.py` | 101 项 接口 / 数据层 / 提示词 / 重试 / 记忆 / 导出备份 / 检索 / 分层记忆 / 角色卡回归 | 否 |
| `tests/test_stream_truncation.py` | 14 项 流式截断逻辑 | 否 |
| `tests/test_lifespan_smoke.py` | 7 项 启动与优雅关闭 | 否 |
| `tests/test_data_retention.py` | 14 项 数据保留（**在临时库上跑**） | 否 |
| `tests/test_tts.py` | 54 项 语音合成（缓存键 / StubEngine 契约 / SAPI/edge 能力探测与降级 / API 端点 / 签名缓存路由；edge 不可达时 1 项 SKIP） | 否 |
| `tests/test_reliability.py` | 21 项离线（就绪探针 / 并发闸门 / WS 鉴权）；另有 8 项真实模型用例在 Ollama 可用时执行 | 部分 |
| `tests/test_chat_e2e.py` | 12 项 端到端对话（真实模型；Ollama 未运行时整体跳过） | 是 |

说明：

- 需要 Ollama 的用例在 Ollama 未运行时**自动跳过，不判失败**。
- `test_tts.py` 里 **edge-tts 的用例需要网络**，连不上会 **SKIP 而不是失败**；
  真实合成用 Windows 自带的 SAPI，离线也能验证「真的能出声」。
- 所有脚本都会自行清理测试数据（会话、记忆库条目、TTS 缓存），可重复运行。
- `test_data_retention.py` 必须在**临时数据库**上跑 —— 它会裁剪消息表，
  在真实库上跑会把所有会话一起裁掉。

## 关于 `website/`

`website/` 是**独立的静态展示站，后端不提供**（后端只挂载 `server/static/`）。
详见 [`website/README.md`](website/README.md)。

## 子目录文档

| 目录 | 文档 | 内容 |
|---|---|---|
| [`android/`](android/) | [`README.md`](android/README.md) | Android 客户端（Kotlin + Compose）的构建与结构 |
| [`rpi_client/`](rpi_client/) | [`README.md`](rpi_client/README.md) | 树莓派终端客户端用法 |
| [`website/`](website/) | [`README.md`](website/README.md) | 独立静态展示站 |
| [`docs/specs/`](docs/specs/) | [`2026-10-19-friend-companion-cloud-design.md`](docs/specs/2026-10-19-friend-companion-cloud-design.md) | 「朋友型角色 + 云端接入」设计规格（**设计稿，尚未实现**） |
