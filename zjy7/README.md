# 爱莉希雅 LoRA 微调项目

基于 Qwen2.5-7B-Instruct 的 LoRA 微调，训练崩坏3角色「爱莉希雅」的 AI 角色扮演模型。

## 快速开始

```bash
# 1. 安装依赖
pip install -r requirements.txt

# 2. 人设自检（换了角色卡 / 改了人设之后，先跑这个）
python check_persona.py

# 3. 收集语料（可选：把 zjy5 抽出的台词并进来）
python collect_corpus.py

# 4. 生成多样化的用户提问（强烈建议 —— 见下方「gen_questions.py」）
python gen_questions.py

# 5. 生成通用指令数据（防灾难性遗忘 —— 见下方「gen_general.py」）
python gen_general.py

# 6. 生成训练数据
python prepare_data.py

# 7. 训练 LoRA
python train_lora.py

# 8. 合并 + GGUF转换 + 量化 + 测试
python post_train.py --quant Q8_0

# 9. 部署到 Ollama（可选）
python deploy_ollama.py
```

或者一条命令跑完：

```bash
python run_all.py                     # 失败即停；默认跳过 3 个可选步骤
python run_all.py --with-collect      # 连语料收集一起跑
python run_all.py --with-questions    # 连提问生成一起跑（需本地 Ollama）
python run_all.py --with-general      # 连通用数据生成一起跑（需本地 Ollama）
```

---

## 人设（System Prompt）是单一来源

人设**只有一份**，在 zjy9 的角色卡里：

```
zjy9/server/characters/elysia.json   →  system_prompt
```

`prepare_data.py`（训练）与 `deploy_ollama.py`（部署）都通过
`persona.resolve_system_prompt()` 读它，**不再各写一份**。

> **为什么要改**：以前人设硬编码在三处，而且互相不一致 ——
>
> | 位置 | 用途 | 「舰长」 | 英桀位次 |
> |------|------|---------|---------|
> | `prepare_data.py` | 训练 | 0 处 | 第二位（最初的第一位） |
> | `deploy_ollama.py` | 部署 Modelfile | — | 与训练一致 |
> | `zjy9/.../elysia.json` | **线上实际用的** | 14 处 | 第一位，编号Ⅰ（**2026-09-30 已修正**为第二位 / 编号Ⅱ） |
>
> 线上推理时客户端发的 system 消息会顶掉 Modelfile 里那份，
> 所以实际是「**学着一套、用着另一套**」—— 模型性格怪，但说不清哪里怪。

改人设就改角色卡，然后跑一次自检：

```bash
python check_persona.py            # 人可读
python check_persona.py --json     # 机器可读
```

它会检查四处是否一致，并区分两类问题（**修法完全不同**）：

| 类别 | 检查对象 | 不一致时怎么办 |
|------|---------|---------------|
| 人设来源（exit 1） | 角色卡 / `prepare_data.py` / `deploy_ollama.py` | 改人设本身 |
| 生成产物（exit 2） | `Modelfile` / `train_data.json` | 重跑 `deploy_ollama.py` / `prepare_data.py` |

> ⚠️ **`train_data.json` 是快照，换了人设不会自动更新。**
> 自检会告诉你「N/M 条与当前人设一致」—— 只要不是全部一致，就重跑 `prepare_data.py`。

找不到角色卡时会退到 `persona.py` 里的 `FALLBACK_SYSTEM`，并**明确警告**
（那意味着你可能在用一份和线上不一致的人设训练）。
想指定别的卡：`ELYSIA_CARD=路径/xxx.json python prepare_data.py`。

## 与 zjy5 的衔接（语料直通）

两个项目都有 `downloads/`，但**含义不同**：

| 目录 | 内容 | 用途 |
|------|------|------|
| `zjy5/downloads/` | 原始视频（`.mp4`） | 喂给 chibtaici 抽台词 |
| `zjy7/downloads/` | 纯文本台词（`.txt`） | 喂给 `prepare_data.py` 生成训练样本 |

`collect_corpus.py` 负责把前一环的产物搬到后一环：

```bash
# 自动在 zjy5 下查找 role_lines.txt 或 downloads/subtitles/
python collect_corpus.py

# 显式指定（chibtaici 的 --output 产物）
python collect_corpus.py --src ../zjy5/downloads/role_lines.txt

# 目录模式：吃 harvest 的批量产物（一视频一 txt），自动合并
python collect_corpus.py --src ../zjy5/downloads/subtitles/

# 与已有语料并存（不覆盖）
python collect_corpus.py --name elysia_ep01.txt

# 只检查不写入
python collect_corpus.py --dry-run
```

**两种源形态**（2026-10-12 加目录模式）：

| 形态 | 来源 | 行为 |
|------|------|------|
| 单文件 | `chibtaici --output` 的产物 | 直接搬 |
| **目录** | `bilibili_downloader --harvest` 的 `downloads/subtitles/` | 合并所有**顶层** `.txt`，**按文件名排序**（保证可复现），每个文件的贡献记进 `.meta.json` |

> ⚠️ 目录模式**只读顶层 `.txt`，不下钻子目录** —— 否则会把备份目录、
> `speaker_filtered/` 之类的产物一起吞进来。
> 加这个模式的原因是：harvest 与 collect_corpus 原先**各自能跑但拼不成流水线**
> （前者输出一视频一文件，后者只认单个 `role_lines.txt`）。

**它会做体检，拦住几种会一路传到训练集的问题**：

| 检查 | 为什么重要 |
|------|-----------|
| 源文件为空 | ⚠️ 最关键。`prepare_data.py` **不会**因为少一个文件而报错，只会静默少生成一批样本，最后表现为「模型效果莫名变差」。空文件多半是上游 OCR 静默失败了 |
| 行过短 / 过长 | 过短是 OCR 噪声，过长是多句被连成一行 |
| 含「角色：」结构 | 会被 `parse_dialogue` 当对话解析，走另一条样本生成分支 |
| **OCR 术语校正** | 唯一一处会**改内容**的清理。采集端 OCR 会把角色名认错（「芽衣」被写成「芽依」43 次、**「牙医」43 次**、「烛火」77 次…），而下游拿不到原图只能猜。校正表在 `zjy5/chibtaici/term_fix.py`，只含实测确认过的错写 |

> 这些检查**只报警告、不删数据** —— 误删好数据的代价比留着坏数据大。
> 语义处理（去重、改写）统一交给 `prepare_data.py`，
> 两边都动数据会导致出问题时无法定位责任方。

来源信息写在**同名的 `.meta.json`** 里，不写进正文
（`prepare_data.py` 会把每一行非空文本都当台词）。

## 项目结构

```
├── train_config.json    # 训练配置（所有路径和参数集中管理，相对路径基于项目根目录）
├── config_utils.py      # 公共工具：配置加载 / 路径解析 / 随机种子
├── persona.py           # 人设（System Prompt）单一来源 —— 读 zjy9 角色卡
├── check_persona.py     # 人设一致性自检（训练/部署/线上/已生成数据是否同一份）
├── collect_corpus.py    # 收集 zjy5 的台词产物（zjy5 → zjy7 直通）
├── gen_questions.py     # 用本地 LLM 给每条台词生成多样化的用户提问
├── gen_general.py       # 生成通用指令数据（防灾难性遗忘）
├── prepare_data.py      # 数据预处理
├── run_all.py           # 流水线编排（失败即停）
├── train_lora.py        # LoRA 训练（支持断点续训）
├── post_train.py        # 合并 → GGUF → 量化 → 测试
├── deploy_ollama.py     # Ollama Modelfile 自动生成
├── data_stats.py        # 训练数据统计分析
├── evaluate.py          # 模型评估工具（perplexity + 角色一致性 + 多轮对话 + 脱角色检测）
├── requirements.txt     # 依赖清单
├── tests/               # 离线测试（纯标准库，不需要 GPU / 大模型）
├── train_data.json      # 生成的训练数据
├── eval_data.json       # 独立评估集（与训练集隔离，用于 perplexity）
├── Modelfile            # Ollama 部署文件（由 deploy_ollama.py 生成）
├── .gitignore           # 忽略模型/产物/虚拟环境等
├── downloads/           # 原始台词/对话数据
├── models/              # 基础模型 + llama.cpp 工具
│   ├── base_model/      # Qwen2.5-7B-Instruct 基础模型
│   └── llama-b9222-bin-win-cpu-x64/  # llama.cpp 工具
├── lora_output/         # LoRA adapter 输出 + 训练日志
├── merged_model/        # 合并后的完整模型
└── gguf_output/         # GGUF 模型输出
```

## 配置说明 (train_config.json)

### model 部分

| 参数 | 值 | 说明 |
|------|-----|------|
| base_model_path | models/base_model | 基础模型路径（相对项目根目录） |
| lora_r | 32 | LoRA 秩（降低以减少过拟合） |
| lora_alpha | 64 | LoRA 缩放因子 |
| lora_dropout | 0.15 | Dropout（增大以防过拟合） |

### data 部分

| 参数 | 值 | 说明 |
|------|-----|------|
| raw_data_dir | downloads | 原始台词/对话数据目录（prepare_data.py 的输入） |
| data_path | train_data.json | 生成的训练数据文件（prepare_data.py 输出 / train_lora.py 输入） |
| max_seq_length | 2048 | 最大序列长度（提升以支持多轮对话） |
| max_assistant_len | 200 | **单条回复的字数上限**，超长台词会被按句切分（见下） |
| general_data_ratio | 0.2 | **通用指令数据的混入比例**（防灾难性遗忘）；设 0 关闭 |
| min_speaker_score | 3 | **语气打标阈值** —— 低于它的句子会被剔掉（去「人设污染」）；设 0 关闭 |

> 配置中的相对路径统一以项目根目录（`config_utils.PROJECT_ROOT`）为基准解析，
> 因此可在任意工作目录下运行脚本。

#### 关于 `max_assistant_len`（长度红线）

角色卡里写死了长度约束：

```
普通问候/简单问题：15-30 字
日常聊天：30-60 字
复杂问题/讲故事：最多 120 字
绝对禁止超过 200 字
```

所以这里有**两个数**：软上限 **120**、硬上限 **200**。默认取 **200**（对齐角色卡的
绝对规则）；想更严就把 `max_assistant_len` 设成 **120**。

训练集里若有远超上限的样本，等于在教模型「写长」——和角色卡直接打架；
更糟的是超过 `max_seq_length` 的样本会在训练时被**截断**，相当于教它「话说一半」。

生成时的处理规则：

| 情况 | 处理 |
|------|------|
| 超过上限、但能按句末标点切开 | **切分**，每段各自成样本（上下文沿用同一份） |
| 单句本身就超长（无标点可切） | **丢弃** —— 硬切会产生「半句话」样本，等于教它说到一半停住 |
| 切出来的片段过短（< 4 字） | 丢弃 |
| 同一个超长 blob 里切出重复句 | 去重（OCR 连行常含大量重复，实测 139 句里只有 36 句唯一） |

> **为什么这些 blob 会长成这样**：基本是 OCR 把整屏文字连成一行。
> 实测本项目最长的一条是 **7541 字**，按 200 字上限处理后 → 最长 200 字、零超限。
> 上游（`zjy5/chibtaici --max-len`、`zjy5/collect_corpus.py`）也会拦这类问题，
> 但历史数据里已经存在的，只能在这里兜住。

### training 部分

| 参数 | 值 | 说明 |
|------|-----|------|
| num_train_epochs | 2 | 训练轮数（减少以防止过拟合） |
| per_device_train_batch_size | 1 | 单卡 batch |
| gradient_accumulation_steps | 16 | 梯度累积（有效batch=16） |
| learning_rate | 1e-4 | 学习率（降低以获得更稳定的训练） |
| warmup_ratio | 0.1 | 预热比例 |
| logging_steps | 5 | 每 N 步输出日志 |
| save_steps | 100 | 每 N 步保存 checkpoint |
| bf16 | true | 是否启用 bf16 混合精度 |
| gradient_checkpointing | true | 梯度检查点（节省显存） |
| weight_decay | 0.02 | 权重衰减（增大以增强正则化） |
| max_grad_norm | 1.0 | 梯度裁剪 |
| early_stopping_patience | 3 | 早停耐心值（更早停止以防止过拟合） |

### output 部分

| 参数 | 值 | 说明 |
|------|-----|------|
| output_dir | lora_output | LoRA adapter 和训练日志输出目录 |
| merged_dir | merged_model | LoRA 合并后的完整模型目录 |
| gguf_dir | gguf_output | GGUF 模型输出目录 |

### tools 部分

| 参数 | 值 | 说明 |
|------|-----|------|
| llama_quantize | models/llama-b9222-bin-win-cpu-x64/llama-quantize.exe | llama.cpp 量化工具路径 |
| llama_cli | models/llama-b9222-bin-win-cpu-x64/llama-cli.exe | llama.cpp 推理工具路径 |

## 各脚本说明

### check_persona.py — 人设一致性自检（2026-09-28 新增）

- 比对四处人设是否逐字一致：角色卡 / `prepare_data.py` / `deploy_ollama.py` / 已生成的 `Modelfile`
- 顺带统计 `train_data.json` 里有多少条用的是**当前**人设（换了人设它是不会自己变的）
- 打印角色卡的关键词命中（舰长 / 位次）与规定的称呼，方便核对设定
- 退出码：`0` 全一致 / `1` 人设来源不一致（改代码）/ `2` 产物过期（重跑脚本）

### collect_corpus.py — 语料收集（zjy5 → zjy7）

- 把 zjy5 抽出的台词搬到 `downloads/`，省去手动拷贝
- **默认不覆盖**同名文件（语料一旦混进去就分不清来源）
- 空文件直接报错拒绝 —— 拦住「上游 OCR 静默失败」这类问题
- 过短/过长行、含「角色：」结构会给出警告，但**不删数据**
- 来源信息写在 `.meta.json`，不污染正文

详见上文「与 zjy5 的衔接」。

### gen_questions.py — 生成多样化的用户提问

**这是对模型效果影响最大的一步。**

训练样本是 `user → assistant` 配对，而台词只给了**右半边**。
原来 user 侧靠 `MONO_RULES` 关键词映射到固定问句，总共只有约 40 种
（27 条规则 + 13 个「说说X吧」）—— 实测 **80% 的训练样本都挤在这 40 个问句里**，
模型对这几个问法特别顺，换个说法就发懵。

本脚本用本地 LLM 给每条台词生成 3 个**不同**的问法，落 `question_cache.json`：

```bash
python gen_questions.py --limit 30   # 先小批量看质量
python gen_questions.py              # 全量（约 1716 句，实测约 15 分钟）
python gen_questions.py --dry-run    # 只看还差多少
```

- **断点续跑**：每批存一次盘，中断后重跑只补缺的
- **缓存缺失自动回退**：`prepare_data.py` 找不到缓存就退回模板问句，不强制依赖
- 缓存按**台词原文**做 key（可读、可人工修正）

> ⚠️ **三个坑（都是实测踩出来的）**
>
> 1. **输出格式用「序号|问法|问法」的行格式，不要 JSON** ——
>    中文内容的 JSON 经常非法（转义/全角标点/少逗号都炸），
>    30 句试跑只成功 2 句；换成行格式后 30/30。
> 2. **prompt 必须说清「台词是回答，你要倒推用户问了什么」** ——
>    否则模型会把台词**改写成问句**（生成的是角色说的话，不是用户问的话）。
> 3. **必须按序号校验** —— 实测模型会多返回一项（给 10 句返回 11 项），
>    不校验就会把别的台词的问题错配过来，那比没有问法更糟。
>
> ⚠️ 模型要传 **`think: false`**（Qwen3.5 默认开思考模式，token 全花在
> `Thinking Process:` 上；prompt 里加 `/no_think` 无效）。
> 默认用 `qwen3.5:9b-gguf`（5.7 GB，100% 进显存，96 tok/s）。

### gen_general.py — 生成通用指令数据（防灾难性遗忘）

训练集原本几乎全是角色数据。**纯角色数据微调 2 轮后，模型会「问啥都往角色上拐」**：
常识问题、写作、讲道理全用角色语气糊过去，基础指令跟随能力退化。
这就是灾难性遗忘。

本脚本用本地 LLM 生成通用问答对，由 `prepare_data.py` 按比例混入：

```bash
python gen_general.py --count 200   # 先小批量看质量
python gen_general.py               # 默认 1000 条（实测 1204 条用 10.6 分钟）
python gen_general.py --dry-run     # 只看已有多少
```

- **8 个类别轮换**避免同质化：常识 / 概念解释 / 生活建议 / 写作辅助 /
  学习工作 / 情感人际 / 推理计算 / 创意点子
- 混入比例由 `train_config.json` 的 `data.general_data_ratio` 控制（默认 **0.2**）
- 同样**断点续跑**（每批存盘）；`general_data.json` 缺失时只告警不报错

> ⚠️ **关键设计决定：通用数据沿用同一个角色 system**，而不是换成
> 「你是一个有用的助手」。理由 —— **线上推理时 system 永远是角色卡**，
> 所以要治的是「在人设之下拿角色语气把常识问题糊过去」，
> 而不是教它「换个身份时该怎么答」（那种场景根本不会出现）。

> ⚠️ 通用答案也会过**长度红线**（`split_long_text`）—— 否则会出现
> 超过 200 字的样本，和角色数据「绝对禁止超过 200 字」自相矛盾。

> 💡 没用现成的 `alpaca-gpt4-data-zh`：它的 license 是 **CC BY-NC 4.0（仅非商用）**，
> 且文件名不稳定。本地生成无授权问题、不依赖网络。
> 更「忠实」的做法是回放**基座模型自己的输出**（用 `models/base_model` 的
> Qwen2.5-7B 回答这些问题），需要额外加载 15GB 模型，暂未做。

### prepare_data.py — 数据预处理

- 知识库（55条）+ 同义提问变体 + 高频 Q&A 重复
- 台词匹配使用**加权打分系统**（多条规则匹配时取得分最高的）
- **拒答/角色保护样本**（20条）：防止模型脱角色
- 多轮对话上下文窗口扩大到 5 轮
- 自动数据质量校验（结构、长度、内容检查 + 重复检测）

### train_lora.py — LoRA 训练

- 4-bit NF4 量化加载 Qwen2.5-7B-Instruct
- 训练 7 个模块：q/k/v/o/gate/up/down_proj
- **EarlyStopping** 防过拟合（patience=3）
- **验证集自动评估**（每 save_steps 步评估一次）
- 完整日志记录（文件 + 控制台）+ training_history.json 导出
- 异常样本逐条记录警告，不再静默跳过
- **支持断点续训**（`--resume` 参数）
- 代码重构：公共逻辑抽取为独立函数，消除重复代码

### post_train.py — 合并 + 转换 + 量化 + 测试

- **Step 1**: LoRA 合并到基础模型（使用 peft 库）
- **Step 2**: 转换为 GGUF F16（包含 chat_template 嵌入）
- **Step 3**: llama-quantize 量化
- **Step 4**: llama-cli 推理测试（6个测试问题）
- 所有路径从 train_config.json 读取，无硬编码
- 日志自动 flush（atexit 注册）

### deploy_ollama.py — Ollama 部署

- 自动生成 Modelfile（配置好的 Qwen2 模板 + 默认参数）
- 仅需运行 `ollama create elysia -f Modelfile` 即可部署
- 参数可自定义（温度、top_p、上下文长度等）

### data_stats.py — 训练数据统计

- 样本数、长度分布、估计 token 数
- 类别分布（身份、关系、世界观、感情、日常、拒答、对话上下文）
- 回复长度直方图
- 重复检测

### evaluate.py — 模型评估（增强版）

- **Perplexity 计算**：默认在**独立评估集 `eval_data.json`**（与训练集完全隔离）上计算困惑度
- **角色一致性评分**：通过 21 个典型问题，检查模型回复是否包含预期关键词
- **多轮对话测试**：3 组多轮连续对话，测试角色的一致性
- **脱角色检测**：通过 5 个诱导性问题，检查模型是否会在诱导下脱离角色
- 结果保存为 JSON，包含完整评估摘要

> ⚠️ **评估集隔离原则**：`evaluate.py` 中的测试用例与 `eval_data.json` 均在训练语料
> （`train_data.json` / `prepare_data.py` 的 KB、REJECTION_SAMPLES、SYNONYM_QUESTIONS）
> 之外独立构造，禁止从训练数据中挑选句子。若显式用 `--eval-data train_data.json`
> 计算 perplexity，脚本会打印训练集自评的告警。

## 命令行参数

### prepare_data.py

无命令行参数，直接运行即可。所有配置（知识库、匹配规则等）在脚本内部定义。

```bash
python prepare_data.py
```

输出：`train_data.json`

### train_lora.py

| 参数 | 类型 | 说明 |
|------|------|------|
| `--resume` | str（可选） | 断点续训。不指定路径则自动查找最新 checkpoint |

```bash
# 正常训练
python train_lora.py

# 断点续训（自动查找最新 checkpoint）
python train_lora.py --resume

# 断点续训（指定 checkpoint 路径）
python train_lora.py --resume lora_output/checkpoint-200
```

输出：`lora_output/` 目录（LoRA adapter + 训练日志 + training_history.json）

### post_train.py

| 参数 | 类型 | 默认值 | 说明 |
|------|------|--------|------|
| `--quant` | str | Q8_0 | 量化级别。可选：F16, Q8_0, Q5_K_M, Q4_K_M 等 |
| `--skip-merge` | flag | false | 跳过 LoRA 合并步骤（已合并时使用） |
| `--skip-convert` | flag | false | 跳过 GGUF F16 转换步骤（已有 F16 文件时使用） |
| `--test-only` | str | - | 仅测试指定的 GGUF 文件，跳过合并/转换/量化 |

```bash
# 完整流程：合并 → 转换 → 量化(Q8_0) → 测试
python post_train.py --quant Q8_0

# 完整流程，使用更小的量化（质量更高，体积更大）
python post_train.py --quant Q5_K_M

# 跳过合并（已合并时）
python post_train.py --skip-merge --quant Q8_0

# 跳过 GGUF 转换（已有 F16 时）
python post_train.py --skip-merge --skip-convert --quant Q8_0

# 仅测试已有 GGUF 文件
python post_train.py --test-only gguf_output/model-Q8_0.gguf
```

### deploy_ollama.py

| 参数 | 类型 | 默认值 | 说明 |
|------|------|--------|------|
| `--gguf` | str | - | GGUF 文件路径（默认自动查找） |
| `--output` | str | Modelfile | 输出路径 |
| `--temp` | float | 0.7 | 温度 |
| `--top-p` | float | 0.9 | top_p |
| `--num-ctx` | int | 2048 | 上下文长度 |
| `--gguf-dir` | str | gguf_output | GGUF 目录 |

```bash
# 自动生成 Modelfile（自动查找 GGUF）
python deploy_ollama.py

# 指定 GGUF 文件
python deploy_ollama.py --gguf gguf_output/model-Q8_0.gguf

# 自定义参数
python deploy_ollama.py --temp 0.5 --top-p 0.85 --num-ctx 4096

# 然后用 Ollama 部署
ollama create elysia -f Modelfile
ollama run elysia
```

### data_stats.py

```bash
python data_stats.py              # 默认分析 train_data.json
python data_stats.py other.json   # 分析指定文件
```

### evaluate.py

| 参数 | 类型 | 默认值 | 说明 |
|------|------|--------|------|
| `--mode` | str | all | 评估模式：ppl / role / multi / escape / all |
| `--model-path` | str | - | LoRA adapter 路径（默认从config读取） |
| `--eval-data` | str | eval_data.json | 独立评估数据文件（用于perplexity，须与训练集隔离） |
| `--output` | str | eval_results.json | 结果输出文件 |

```bash
# 完整评估（perplexity + 角色一致性 + 多轮对话 + 脱角色检测）
python evaluate.py

# 仅计算 perplexity（默认使用独立评估集 eval_data.json）
python evaluate.py --mode ppl

# 仅测试角色一致性
python evaluate.py --mode role

# 仅测试多轮对话
python evaluate.py --mode multi

# 仅测试脱角色检测
python evaluate.py --mode escape

# 指定 LoRA 路径
python evaluate.py --model-path lora_output
```

## 已修复的问题

| 问题 | 修复方案 |
|------|----------|
| base_model_path 指向 zjy8 | 改为相对路径 models/base_model（基于项目根目录解析） |
| train_config 与 README 不同步 | 统一为 r=32/alpha=64/2epoch/dropout=0.15 |
| 缺少 LoRA 合并脚本 | post_train.py 内置 merge_lora() |
| 硬编码绝对路径 | 所有路径从 config 读取，相对路径基于 config_utils.PROJECT_ROOT 解析 |
| Modelfile 写死绝对路径 | 改为相对路径 ./gguf_output/model-Q8_0.gguf |
| Modelfile 缺少 TEMPLATE | deploy_ollama.py 真正写入 Qwen2.5 ChatML 模板 |
| 评估集与训练集重叠 | evaluate.py 用例与 eval_data.json 全部在训练语料之外独立构造 |
| perplexity 在训练集上自评 | 改用独立评估集 eval_data.json，并对误用 train_data.json 告警 |
| 依赖下界过低 | transformers 下界 4.40.0 → 4.46.0（eval_strategy / processing_class） |
| 训练不可复现 | 新增 config_utils.set_seed()，TrainingArguments 加 seed/data_seed |
| 相对路径依赖 cwd | 抽出 config_utils.load_config()/resolve_path()，三个脚本统一复用 |
| 模块顶层副作用 | post_train.py 改为 init_paths() 惰性加载配置 |
| 词表缺失伪造 pad token | 改用 tokenizer.convert_ids_to_tokens() 还原真实词表，缺失即报错退出 |
| device_map 与 model.device 冲突 | 统一用 next(model.parameters()).device 取真实设备 |
| json.load(open(...)) 句柄泄漏 | 全部改为 with 语句 |
| mirostat 与 temp/top-p/top-k 冲突 | 按是否启用 mirostat 二选一传参 |
| data_path 死配置 | config 增加 raw_data_dir/data_path，prepare_data 与 train_lora 均真正读取 |
| kb_answer_map 死代码 | 已删除 |
| GPU 策略不一致 | 检测到模型落在 CPU 时与 check_gpu() 一致，直接报错退出 |
| token 估算粗糙 | data_stats.py 优先用真实 tokenizer，否则用保守系数并标注「估算值」 |
| except 静默吞错 | 逐条记录 warning 日志 |
| 无训练日志 | 文件+控制台双输出 + history JSON + atexit flush |
| 无 EarlyStopping | 添加 EarlyStoppingCallback (patience=3) |
| 无验证集评估 | eval_strategy="steps" + eval_loss |
| 缺少拒答训练 | 添加 20 条角色保护样本 |
| 台词匹配粗糙 | 加权打分系统（权重优先级） |
| 缺少 requirements.txt | 已创建 |
| 无数据质量校验 | validate_samples() 自动检查 + 重复检测 |
| 训练过拟合 | 降低 r/alpha，增大 dropout，减少 epoch，降低学习率 |
| max_seq_length 过短 | 512 → 1024 → 2048，支持多轮对话 |
| train_lora.py 代码重复 | 重构为公共函数，消除 ~100 行重复代码 |
| 评估工具用例太少 | 扩充到 21 个用例 + 3 组多轮对话 + 5 个脱角色检测 |
| 日志未正确 flush | 添加 atexit.register(logging.shutdown) |