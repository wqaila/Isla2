# 记忆质量评测集

> 一句话：用一份人工标注的小数据集，给「提取准不准、检索召不召回、该拒答时会不会乱注入」打分，
> 并把分数变成 CI 门槛。
>
> 数据集：`eval/memory_cases.jsonl`　运行器：`tools/memory_eval.py`
> 测试：`tests/test_memory_eval.py`

---

## 一、为什么需要

记忆功能最怕「看起来能用」：**提取错一条，会在后续每一轮被注入、被模型当真**。
单元测试只能锁行为（"这条规则会触发"），锁不住质量（"整体准确率是多少、有没有退步"）。

这份评测集的定位：

- **防回归**：任何改动导致 Precision/Recall 掉下阈值，CI 直接红；
- **可比较**：改检索/改提取后，用同一套数字说话；
- **可扩展**：新增句式 → 加一条 case，而不是只加一个断言。

它**不**追求统计显著性：48 条手写用例，只覆盖已知句式与已知失败模式。

---

## 二、数据集格式（JSONL）

### 提取用例

```json
{"id":"ext-001","kind":"extract","user":"我最喜欢猫了",
 "expect":[{"layer":"preference","content":"猫","dedupe_key":"preference:猫"}]}
```

- `content` 是**子串**匹配（提取出的句子包含它即可）；
- `dedupe_key` 为 `null` 时只校验 layer + 内容；
- `expect: []` 表示这一句**不应提取任何记忆**（提问、指代角色、无关闲聊）。

### 检索用例

```json
{"id":"ret-001","kind":"retrieve","query":"猫咪","expect_ids":[0],
 "memories":[["preference","用户喜欢猫","preference:猫"],
             ["relationship","用户是程序员","relationship:identity"]]}
```

- `expect_ids` 是 `memories` 的下标（0 起），命中任意一个即算召回；
- `expect_empty: true` 表示**应拒答**（记忆库里没有相关内容）。

---

## 三、指标

| 指标 | 定义 | 当前基线 |
|---|---|---|
| 提取 Precision | 提取出的条目中与标注匹配的比例 | **100%** |
| 提取 Recall | 标注条目中被提取出来的比例 | **100%** |
| Recall@1 / @3 | 期望 id 出现在第 1 / 前 3 名的比例 | **100% / 100%** |
| MRR | 期望 id 首次出现名次的倒数均值 | **1.000** |
| 拒答准确率 | 应召回的查询实际为空的比例 | **100%** |

用例构成：**48 条**（提取 28 = 20 正 + 8 负；检索 20 = 16 正 + 4 负）。

阈值（`tools/memory_eval.py::THRESHOLDS`，只调高不调低）：

```python
extract_precision = 0.85
extract_recall    = 0.85
recall_at_3       = 0.90
negative_accuracy = 0.90
min_cases         = 40
```

---

## 四、怎么跑

```powershell
cd zjy13
# 人看：打印表格 + 失败用例
.\.venv\Scripts\python.exe -m tools.memory_eval --verbose

# 写 JSON（默认 logs/memory_eval.json），退出码 0/1
.\.venv\Scripts\python.exe -m tools.memory_eval

# CI：pytest 会跑同一份数据集并断言阈值
.\.venv\Scripts\python.exe -m pytest tests/test_memory_eval.py -q
```

---

## 五、怎么扩展（加 case 的规则）

1. **正例覆盖四层**：偏好 / 关系（身份、住址、宠物、称呼、名字）/ 经历；
2. **负例必须覆盖**：提问句（"我喜欢什么来着？"）、指代角色（"我喜欢你"）、
   无主语（"好的"）、误导性动词（"我在想事情"）；
3. **检索正例**：优先加「同义改写」（猫咪→猫、上班→工作、怕→害怕）与「片段重合」；
4. **检索负例**：与记忆库无词面交集的领域外问题（量子力学、订机票）；
5. 加完先跑 `--verbose` 看失败：**如果是实现错就改实现，不要先改期望**。

---

## 六、已知局限

| # | 局限 | 影响 |
|:--:|---|---|
| 1 | 手写、规模小（48 条） | 不能代表真实分布；真实会话里更口语/更长的表达没覆盖 |
| 2 | 提取只看显式句式 | 隐喻、长叙述里的信息本来就提取不到，评测也就测不到 |
| 3 | 检索是词形级 | 词典外近义（"开心" vs "难过"）无法召回；评测集只覆盖词典内改写 |
| 4 | 无人工盲听/主观分 | 只测「召回/准确」，不测「注入后回答是否更好」 |

> 下一步建议：每周从真实会话抽样 20 条补充数据集；引入 LLM 提取后，
> 用同一套 case 对比规则版与 LLM 版的 Precision/Recall/成本。
