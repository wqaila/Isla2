# 长期记忆与 Token 成本（阶段二 · 第一切片）

> 一句话：让板子**跨会话记住用户**，并让「一轮花多少 token」可以逐轮查到。
>
> 代码位置：`server/dialogue/memory_store.py`（存储/检索/成本）、
> `memory_extract.py`（规则提取）、`context_budget.py`（token 预算）、
> `tools/memory_cli.py`（管理命令）。数据库：`logs/memory.db`。

---

## 一、五层记忆落在哪

| 文档层 | 实现 | 位置 |
|---|---|---|
| 角色核心设定 | 静态，不进库 | 角色卡 `server/characters/elysia.yaml` |
| 用户关系 | `layer=relationship` | `memories` 表 |
| 共同经历 | `layer=experience` | `memories` 表 |
| 稳定偏好 | `layer=preference` | `memories` 表 |
| 当前会话 | 最近 N 轮历史 | `logs/dialogue.db`（4.14.0 已落地） |

所以「五层」= 2 层静态（角色卡）+ 2 层长期（本模块）+ 1 层短期（会话历史）。

---

## 二、写入：规则提取，宁少勿错

每轮 LLM 成功后，从**用户那句话**里提取（最多 3 条）：

| 规则 | 例 | 落库内容 | dedupe_key |
|---|---|---|---|
| 偏好 | 我最喜欢猫了 | 用户喜欢猫 | `preference:猫` |
| 偏好（否定） | 我讨厌香菜 | 用户讨厌香菜 | `preference:香菜` |
| 身份 | 我是程序员 | 用户是程序员 | `relationship:identity` |
| 住址 | 我住在杭州 | 用户在杭州 | `relationship:place` |
| 宠物 | 我养了一只猫 | 用户养了一只猫 | `relationship:pet` |
| 称呼 | 叫我阿哲 | 用户希望被称呼为阿哲 | `relationship:nickname` |
| 约定/请求 | 记住我下周三考试 | 用户要求记住：我下周三考试 | `experience:<哈希>` |

**拒绝**：提问句（"我喜欢什么来着？"）、指代角色（"我喜欢你"）、
指代不清（这个/那个）、超过 40 字（很可能是截断）。

> 为什么先规则、不上 LLM：板上每轮已经 9~20 秒，再加一次提取会把延迟和成本抬上去；
> 规则版可解释、可测试、零成本。以后换 LLM 提取只需替换 `extract_memories`，
> 存储/检索/注入都不用动。

---

## 三、去重、冲突与版本

- 同一设备内 `dedupe_key` 唯一；
- 内容相同 → 只刷新 `updated_at`（不算冲突）；
- 同主题不同内容（我喜欢猫 → 我讨厌猫）→ **覆盖**，旧值写进 `memory_versions`；
- 删除是软删除（`status='deleted'`），可恢复；
- 检索只取 `status='active'`。

## 四、读取：注入到 user 消息，不动 system

每轮请求前按用户输入检索（top 3、总字符 ≤300、时间衰减 30 天半衰期），
**三路混合**：

| 路 | 作用 |
|---|---|
| BM25 | 词面命中，长度归一（长记忆不靠字多占优） |
| TF-IDF 余弦 | 词权重，稀有词更重要 |
| **哈希 n-gram 嵌入** | 字符 1~3 gram 带符号哈希 + IDF + L2 归一，对片段重合更宽容 |

三路各自排序后做 RRF 融合，再乘覆盖率、层权重、置信度与时间衰减。
另加**同义词规范化**（`embeddings.SYNONYMS`）：猫咪/小猫/喵 → 猫，上班/打工 → 工作，
让「同义改写」在词面层就能召回（例：问「猫咪」能召回「用户喜欢猫」）。

> 边界：词典覆盖的改写能召回；**词典外的近义/蕴含仍召回不到** ——
> 哈希嵌入是词形层面的，不理解语义。要真正语义级检索需换成预训练嵌入模型，
> `embeddings.embedding_scores` 就是预留的替换点。

格式化成：

```
【你记得的事（长期记忆，可能不完整；不确定时直接问，不要编造）】
- 用户喜欢猫
```

**放进 user 消息而不是 system**：system 必须逐字节稳定才能命中 prompt 缓存，
记忆每轮都变；放 user 侧只让"变化的部分"变。

有长期记忆时，「你记得我吗」会交给模型回答，而不是走"空历史"兜底
（那是 4.12 时代为了防编造加的拦截，现在有记忆就该用记忆）。

## 五、Token 预算

`LLM_MAX_PROMPT_TOKENS`（默认 6000）。超预算时按顺序裁剪：
最旧历史 → 记忆块（整块摘掉）→ 继续丢历史；**system 与本轮 user 永不丢**。

估算口径：中文 1 字 ≈ 1 token、拉丁 4 字符 ≈ 1 token、每条消息 +4。
刻意偏高——宁可少带历史，也不要被服务端静默截断。

## 六、成本

每轮 LLM 返回的 `usage` 落进 `llm_usage` 表（prompt/completion/total + 原始 JSON），
并按设备/天聚合。可选按单价折算：

```ini
LLM_PRICE_PROMPT_PER_M=0      # 每百万输入 token 的单价
LLM_PRICE_COMPLETION_PER_M=0  # 每百万输出 token 的单价
LLM_PRICE_CURRENCY=CNY
```

单价为 0 时只统计 token，不编造金额。

## 七、管理命令

```powershell
python -m tools.memory_cli stats   --device ai-pet-badge
python -m tools.memory_cli list    --device ai-pet-badge
python -m tools.memory_cli search  --device ai-pet-badge --query "猫"
python -m tools.memory_cli delete  --device ai-pet-badge --id 3
python -m tools.memory_cli versions --id 3
python -m tools.memory_cli export  --device ai-pet-badge --out logs/memories.json
python -m tools.memory_cli usage   --device ai-pet-badge --days 7 --by-day
```

`delete` 是软删除；`versions` 能看到「旧值 → 新值」的覆盖记录。

## 八、Web 管理页（zjy14/web）

侧栏新增「记忆与成本」（`/memories`），数据来自 zjy13 的管理端口，不是 zjy14 自己：

```
浏览器 :5173/memories
  └─ Vite 代理 /memory  →  http://127.0.0.1:8766  （zjy13 管理 API）
```

页面能力：

| 区块 | 内容 |
|---|---|
| 检索 | 关键词（回车触发）、记忆层筛选、包含已删除/已覆盖 |
| 列表 | ID / 层 / 内容 / 置信度 / 更新时间 / 状态 / 删除 |
| 统计 | 有效、总数、已覆盖、已删除 |
| 用量 | 最近 1/7/30 天的轮次、输入/输出 token、按日明细、可选费用 |

API 路由（stdlib `ThreadingHTTPServer`，独立端口）：

| 方法 | 路径 | 说明 |
|---|---|---|
| GET | `/api/memories` | 列表/检索：`device_id` `layer` `query` `all` `limit` |
| GET | `/api/memories/stats` | 按层统计 |
| GET | `/api/memories/usage?days=7` | token 用量 |
| GET | `/api/memories/export` | 导出（含已删除；`versions=1` 附带版本历史） |
| GET | `/api/memories/audit` | 审计台账（`device_id` / `limit`） |
| DELETE | `/api/memories/{id}` | 软删除（重复删 → 404）；`?hard=1` 彻底删除 |
| POST | `/api/memories/purge` | 彻底删除某设备全部记忆（body: `device_id` / `confirm: true`） |
| POST | `/api/admin/login` / `logout`、GET `/api/admin/session` | 管理 API 口令登录态（2026-12-18 新增，默认未启用） |

> **治理能力（2026-12-18）**：一机一令牌（只存哈希、可吊销）、管理 API 登录态、
> 每日 token 上限/熔断、记忆导出与彻底删除均已并入，**除追加式 `memory_audit`
> 审计台账外默认关闭**；启用方式见 `zjy13/.env.example` 与 `zjy13/deploy/README.md`。
> 彻底删除会清除该设备的软删记忆与版本记录，**不覆盖 `llm_usage`、审计台账与
> 对话历史**；备份介质中的清除策略尚未实现。

启动：zjy13 服务启动时自动拉起（`MEMORY_API=1` 默认），日志里能看到
`记忆 API 已启动 http://127.0.0.1:8766`；然后 `zjy14\一键启动网页.bat`，
打开 `http://127.0.0.1:5173/memories`。

> 为什么单独一个端口：zjy13 的 WebSocket 端口上只有只读的 `process_request`
> 钩子（拿不到 HTTP 方法），做不了 `DELETE`。管理 API 用标准库另起一个小服务，
> 默认只绑 `127.0.0.1`；需要暴露时用 `MEMORY_API_TOKEN` 加一道令牌。

## 九、质量评测集

`eval/memory_cases.jsonl`（48 条手写用例）+ `tools/memory_eval.py`，
给出提取 Precision/Recall、检索 Recall@1/@3/MRR、拒答准确率，并支持阈值退出码。
CI 由 `tests/test_memory_eval.py` 强制。

当前基线：提取 **P/R 100%**、检索 **Recall@1/@3 100%**、MRR **1.000**、拒答 **100%**。
详见 [`MEMORY_EVAL.md`](MEMORY_EVAL.md)。

## 十、边界（还没做的）

| # | 项 | 说明 |
|:--:|---|---|
| 1 | LLM 提取 | 现在只认显式句式；隐喻/长叙述里的信息会漏 |
| 2 | 语义检索 | 已做「词典同义 + 哈希 n-gram 嵌入」；词典外的近义/蕴含仍召回不到，需预训练嵌入 |
| 3 | 多用户账号 | 按 `device_id` 隔离；没有账号体系，换设备即换记忆 |
| 4 | 账号与权限 | 已有一机一令牌、管理登录态与审计代码（默认关闭）；仍无面向用户的账号体系，多人使用前需启用并补板子 NVS 写令牌/真机鉴权联测 |
| 5 | 评测集规模 | 48 条手写用例，防回归够用，但不代表真实分布；需定期从真实会话抽样补充 |
| 6 | 彻底删除边界 | 不覆盖 `llm_usage`、审计台账、对话历史与备份介质；隐私告知/管理台操作未接 |

> 这六项都不影响当前「重连不失忆 + 跨会话记住偏好」的可用性，
> 但上线给真实用户前，第 3、4 项必须补。
