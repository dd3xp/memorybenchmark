# MemoryArena：跨会话记忆提示与执行协议核查

## 1. 论文与作者代码到底怎样提示、何时提示？

### Takeaway
MemoryArena 支持明确的记忆使用指令，但更重要的是框架自动检索、注入和更新；不能把其结果解释成原生任务代理在只有可选提醒时自主决定是否管理记忆的表现。[论文 §3.2、B.1](https://arxiv.org/html/2602.16313v2#S3.SS2)；[实际调用](https://github.com/ZexueHe/MemoryArena/blob/6cd9de14b71915e39ac742a20dc33785e14b6aab/run_math.py#L154-L200)

### Cited Findings
- 版本：本次主要核对 arXiv **2602.16313v2，2026-09-17**，并对照 v1 的 §3.2、§4.1、B.1。arXiv 记录 v1 为 2026-02-18。[版本记录](https://arxiv.org/abs/2602.16313)；[v2](https://arxiv.org/html/2602.16313v2)；[v1](https://arxiv.org/html/2602.16313v1)
- 作者公开仓库的本次快照为 **6cd9de14b71915e39ac742a20dc33785e14b6aab**；该 commit 日期为 2026-05-31、标题 Initial commit。README 明确称代码为 preview，持续维护。因此这是可复核的作者代码快照，不能据此保证与 9 月 v2 每一项实验配置逐字一致。[固定 commit](https://github.com/ZexueHe/MemoryArena/commit/6cd9de14b71915e39ac742a20dc33785e14b6aab)；[README](https://github.com/ZexueHe/MemoryArena/blob/6cd9de14b71915e39ac742a20dc33785e14b6aab/README.md)
- 论文 B.1 说明实验通常每个子任务开始检索一次，也可配置 action-level memory。Figure 10 明写：**“Every subquery i must build upon the memory_context of all preceding steps”**。Figure 11 列出检索、解题、存储轨迹及复用前序结果；Figure 9 列出 memory agent 存储、取回并在生成前注入。[§B.1、Figures 9–11](https://arxiv.org/html/2602.16313v2#A2.SS1)
- **图中的 prompt framework 和 workflow 不是一份已证明原样发送的 API 消息日志。** 下表分别列出已读到的实际代码消息与调用，不把框架步骤误当任务模型自己执行的记忆工具调用。[搜索实际 wrapper](https://github.com/ZexueHe/MemoryArena/blob/6cd9de14b71915e39ac742a20dc33785e14b6aab/agent/search.py#L31-L60)；[数学实际消息](https://github.com/ZexueHe/MemoryArena/blob/6cd9de14b71915e39ac742a20dc33785e14b6aab/agent/math.py#L369-L383)

| 环境 | 实际系统／任务开头消息（短引文或转述） | 检索与注入位置 | 任务结束时 |
|---|---|---|---|
| Formal reasoning | OpenAI 工具分支系统消息明确有 **“You can also use memory context if useful and provided.”**；其余内容要求依据 BACKGROUND 解 PROBLEM，可反复调用 reasoning。任务模板分别放背景与当前题目。 | runner 先构造题目、背景，再无条件 `memory_client.wrap_user_prompt(query)`，随后 `agent.act(prompt)`。 | runner 程序构造 memory entry 并 `add`；没有在此插入一个让 task agent 自选是否写记忆的末尾反思回合。[系统及模板](https://github.com/ZexueHe/MemoryArena/blob/6cd9de14b71915e39ac742a20dc33785e14b6aab/agent/math.py#L111-L161)；[系统消息](https://github.com/ZexueHe/MemoryArena/blob/6cd9de14b71915e39ac742a20dc33785e14b6aab/agent/math.py#L369-L383)；[runner](https://github.com/ZexueHe/MemoryArena/blob/6cd9de14b71915e39ac742a20dc33785e14b6aab/run_math.py#L154-L200) |
| Group travel | 系统消息为旅行规划角色、工具列表与输出格式；任务开头另放一条 user 消息：**“Here is relevant context from memory that may help with this planning task:”**，然后放当前旅行者请求。 | `run_travel.py` 每位旅行者开始 `wrap_user_prompt(single_query)`；提取 `<memory_context>` 交给 `prepare_for_person`，随后 `act`。 | runner 调用 `build_memory_entry` 后 `memory_system.add`；内容由程序从任务、计划和轨迹打包。[系统／用户模板](https://github.com/ZexueHe/MemoryArena/blob/6cd9de14b71915e39ac742a20dc33785e14b6aab/env/env_systems/travel_planner_env/prompts.py#L65-L139)；[注入消息](https://github.com/ZexueHe/MemoryArena/blob/6cd9de14b71915e39ac742a20dc33785e14b6aab/agent/travel_planner.py#L154-L189)；[runner 取回](https://github.com/ZexueHe/MemoryArena/blob/6cd9de14b71915e39ac742a20dc33785e14b6aab/run_travel.py#L258-L279)；[runner 更新](https://github.com/ZexueHe/MemoryArena/blob/6cd9de14b71915e39ac742a20dc33785e14b6aab/run_travel.py#L334-L343) |
| Progressive search | `QUERY_TEMPLATE` 起句 **“You are a deep research agent.”**；后续要求交替推理与搜索、给出答案和置信度。该模板本身不等同 Figure 10 的全部流程规则。 | `agent/search.py` 在启动搜索代理子进程前自动 wrapper，检索结果并入当前 question。 | 环境将 subquery、predicted answer、JSON trace 自动拼为 entry 后 `add`。[模板](https://github.com/ZexueHe/MemoryArena/blob/6cd9de14b71915e39ac742a20dc33785e14b6aab/env/env_systems/web_search_env/search_agent/prompts.py#L1-L32)；[wrapper](https://github.com/ZexueHe/MemoryArena/blob/6cd9de14b71915e39ac742a20dc33785e14b6aab/agent/search.py#L31-L69)；[更新](https://github.com/ZexueHe/MemoryArena/blob/6cd9de14b71915e39ac742a20dc33785e14b6aab/env/env_systems/browsecomp_plus_env.py#L189-L245) |
| Bundled shopping | 默认系统消息以 **“You are a WebShop shopping agent.”** 开始，限制每次只输出一个合法 action。另有由 `WebshopAdapter.conversation_start_dict` 构造的开场历史，不能仅看默认系统消息就声称得到完整 prompt。 | 当前 runner 第一次动作前自动 wrapper；`memory_injected=True` 后不重复检索，检索内容保留在本次对话上下文。 | 默认结束后程序写入每个 turn；若 `use_step_memory` 为真则每轮写入。[默认系统](https://github.com/ZexueHe/MemoryArena/blob/6cd9de14b71915e39ac742a20dc33785e14b6aab/agent/webshop.py#L14-L18)；[开场历史构造](https://github.com/ZexueHe/MemoryArena/blob/6cd9de14b71915e39ac742a20dc33785e14b6aab/run_shopping.py#L531-L542)；[首轮检索](https://github.com/ZexueHe/MemoryArena/blob/6cd9de14b71915e39ac742a20dc33785e14b6aab/run_shopping.py#L915-L929)；[每轮写入分支](https://github.com/ZexueHe/MemoryArena/blob/6cd9de14b71915e39ac742a20dc33785e14b6aab/run_shopping.py#L977-L980)；[结束写入](https://github.com/ZexueHe/MemoryArena/blob/6cd9de14b71915e39ac742a20dc33785e14b6aab/run_shopping.py#L1010-L1015) |

### Inferences
- 这里有两层不同意义的“必须”：框架在配置 memory backend 后必须执行检索／更新代码；task LLM 接收了检索结果后仍可能忽略、误读、错误推理。不能把 automatic injection 写成 guaranteed utilization。证据是以上调用位置，而不是任务依赖的文字描述。
- 中性的记忆流程说明可作为明确的评测协议；科学问题取决于是否声称测“无提醒自发使用”。MemoryArena 是可援引的 memory-augmented pipeline 先例，不能用来证明“无提醒更标准”。

### Gaps
- 未读取每一个 `WebshopAdapter` 动作格式的完整开场词；未逐一核对所有非 OpenAI 后端模板及每个发布配置。因此不能声称上表就是所有运行的完整原样 prompt。
- 论文 B.1.1 的概述说 decision 前注入，而 B.1 明确说实验每 session 一次；本次代码的 shopping 分支亦为首轮一次。应保留这些表述层级，不擅自统一为每动作重检索。

## 2. 谁写入记忆、记忆来自哪里、读写是否可选？

### Takeaway
MemoryArena 的 task agent 生成行动／答案；runner 将其自身互动经历打包交给后端，后端可能原样积累、检索索引、调用外部 memory agent 或另外调用 LLM 抽取。它不是统一使用 task agent 的原生跨会话文件记忆。[服务器接口](https://github.com/ZexueHe/MemoryArena/blob/6cd9de14b71915e39ac742a20dc33785e14b6aab/memory/server.py#L86-L119)

### Cited Findings
- **统一后端接口**：`/memory/add` 委托 `memory_system.add_chunk(req.chunk)`；`/memory/wrap_user_prompt` 委托后端 `wrap_user_prompt`。runner 的 `build_memory_entry` 是 Python 方法，不能因为名字含 agent 就说是 LLM 自主总结。[接口](https://github.com/ZexueHe/MemoryArena/blob/6cd9de14b71915e39ac742a20dc33785e14b6aab/memory/server.py#L106-L119)
- **Long context**：`add_chunk` 给文本加时间戳并追加；超过 budget 保留最新 tokens。`wrap_user_prompt` 把累计内容放入 `<memory_context>`，其后是当前 user prompt。这里不需要 task LLM 自主写文件，也没有 LLM 摘要。[完整实现](https://github.com/ZexueHe/MemoryArena/blob/6cd9de14b71915e39ac742a20dc33785e14b6aab/memory/memory_systems/long_context.py#L13-L40)
- **BM25／embedding RAG**：程序切块并建立索引；wrapper 根据当前 prompt 自动检索，把命中的 chunks 注入 `<memory_context>`。memory 工具是否调用不由任务代理选择。[实现](https://github.com/ZexueHe/MemoryArena/blob/6cd9de14b71915e39ac742a20dc33785e14b6aab/memory/memory_systems/rag.py#L15-L78)
- **ReasoningBank 后端**：`add_chunk` 自动进入 `add`；另一个 LLM 调用先判断成功／失败，再用相应 system instruction 抽取最多三条可迁移经验，并持久化。短引文为 **“You are a memory expert.”**；实际输入格式为 `Query and Trajectory` 加收到的 chunk。它是外部记忆抽取流程，不是同一个任务会话内自发选择写记忆。[入口](https://github.com/ZexueHe/MemoryArena/blob/6cd9de14b71915e39ac742a20dc33785e14b6aab/memory/memory_systems/reasoningbank.py#L128-L135)；[抽取提示](https://github.com/ZexueHe/MemoryArena/blob/6cd9de14b71915e39ac742a20dc33785e14b6aab/memory/memory_systems/reasoningbank.py#L20-L68)；[独立抽取调用](https://github.com/ZexueHe/MemoryArena/blob/6cd9de14b71915e39ac742a20dc33785e14b6aab/memory/memory_systems/reasoningbank.py#L211-L265)
- **Letta 后端**：单独创建 `openai/gpt-4.1-mini` 的 Letta agent。写入发 **“Remember this:”** 加 chunk；读取发 **“Retrieve the most relevant information from your memory and return it in text format.”**，并把返回内容注入任务模型。这里明确存在记忆指令，但接收它的是 memory agent。[初始化／写入](https://github.com/ZexueHe/MemoryArena/blob/6cd9de14b71915e39ac742a20dc33785e14b6aab/memory/memory_systems/letta.py#L8-L31)；[读取](https://github.com/ZexueHe/MemoryArena/blob/6cd9de14b71915e39ac742a20dc33785e14b6aab/memory/memory_systems/letta.py#L54-L73)
- **Mem0 后端**：以 user 内容 chunk 和固定 assistant 确认句调用服务 `add`；对当前 prompt 自动 `search` 并注入。已确认 SDK 调用；未核查服务内部具体抽取 prompt。[实现](https://github.com/ZexueHe/MemoryArena/blob/6cd9de14b71915e39ac742a20dc33785e14b6aab/memory/memory_systems/mem0.py#L19-L51)
- **实际存入的经历**：数学存当前题、当前答案、可选判断和 tool info；购物程序存 user instruction、action、observation、done；旅行存 query、scratchpad、最终计划和可选 judgement；搜索存 subquery、预测、trace。这些是代理交互产物经程序送进后端，区别于人为提供一段解题经验。[数学](https://github.com/ZexueHe/MemoryArena/blob/6cd9de14b71915e39ac742a20dc33785e14b6aab/agent/math.py#L145-L161)；[购物](https://github.com/ZexueHe/MemoryArena/blob/6cd9de14b71915e39ac742a20dc33785e14b6aab/run_shopping.py#L807-L820)；[旅行](https://github.com/ZexueHe/MemoryArena/blob/6cd9de14b71915e39ac742a20dc33785e14b6aab/agent/travel_planner.py#L270-L292)；[搜索](https://github.com/ZexueHe/MemoryArena/blob/6cd9de14b71915e39ac742a20dc33785e14b6aab/env/env_systems/browsecomp_plus_env.py#L211-L222)
- **并非所有初始记忆都由先前 agent 行动获得**：旅行的 base traveler 请求和已确认计划由任务给定，runner 直接写入初始记忆。[代码](https://github.com/ZexueHe/MemoryArena/blob/6cd9de14b71915e39ac742a20dc33785e14b6aab/run_travel.py#L216-L241)
- **反馈控制也影响定义**：数学 runner 在 `judge_result_in_memory=false` 时不会将 reward 写入 entry；公开数学配置使用 false。旅行是否带 judgement 走另一个路径，不能把所有场景笼统说成自动存入 ground truth。[数学分支](https://github.com/ZexueHe/MemoryArena/blob/6cd9de14b71915e39ac742a20dc33785e14b6aab/run_math.py#L167-L200)；[配置示例](https://github.com/ZexueHe/MemoryArena/blob/6cd9de14b71915e39ac742a20dc33785e14b6aab/configs/formal_reasoning_configs/math_reasoningbank.json#L11-L17)

### Inferences
- 给 task agent 一条“不提供内容的、管理自己经历的流程提醒”，与人为给出具体规律／解题答案，构念不同。MemoryArena 默认的信息内容大多来自此前真实轨迹；外部后端仍增加了自动记忆管理能力，应单独命名。
- mandatory write、外部 summarizer、automatic retrieval 都可以是合理实验条件，但已从“原生代理是否自发记忆”转为“指定记忆流程／系统的效果”，应与自发条件分开报告。

### Gaps
- 未执行任何 API 或评测；服务商内部的 Letta/Mem0 实际写入结果、存储可靠性和提取损失均未验证。现有代码调用只能证明尝试执行，不能保证写入成功或模型正确利用。
- 未完整审计 Mirix、GraphRAG、MemoRAG 和每个后端，不能把上面的后端细节推广成整个 leaderboard 完全一致。

## 3. 任务依赖是否证明使用记忆？做了什么消融？

### Takeaway
依赖结构创造记忆价值；自动注入证明信息进入了上下文，二者都不等于 task agent 正确使用。应以记忆消融和行为证据分辨“没有存／没取到／没用对”。这是本次方法学推论，非作者已验证当前地图 benchmark 的结论。

### Cited Findings
- 论文主表比较 long-context、外部 memory、RAG；long-context 自身保留旧历史，不是“无跨会话信息”的纯 no-memory arm。[§4.1、Table 3](https://arxiv.org/html/2602.16313v2#S4.SS1)
- v2 C.3 除按依赖深度分析，还将前序 golden outcomes 与 LLM 提炼 workflows 注入 long-context agent，称为近似 oracle；仍不保证任务成功。[C.3、Tables 7–8](https://arxiv.org/html/2602.16313v2#A3.SS3)
- 当前 travel runner 的 `memory_system is None` 分支会设置 `include_previous_plans=True`，并提供历史计划；因此该代码中的 none 不能直接当作彻底无历史对照。[分支](https://github.com/ZexueHe/MemoryArena/blob/6cd9de14b71915e39ac742a20dc33785e14b6aab/run_travel.py#L270-L278)；[历史注入](https://github.com/ZexueHe/MemoryArena/blob/6cd9de14b71915e39ac742a20dc33785e14b6aab/agent/travel_planner.py#L176-L182)
- 搜索的 `step_memory=True` 会把记忆 wrapper 的内容作为搜索 query 的一部分再去检索文档；这也改变工具检索路径，不只是多给 task LLM 一条提示。[实现](https://github.com/ZexueHe/MemoryArena/blob/6cd9de14b71915e39ac742a20dc33785e14b6aab/env/env_systems/web_search_env/search_agent/openai_client.py#L143-L163)

### Inferences
- 对本地地图游戏，公共累计地理地图两组可见，意味着部分信息可由公共地图取得；8 个独立 session 本身不能证明原生 memory 是解决任务的必要通道。需控制公共状态、经验可重获成本及线索复述。
- 建议预注册三个不同 estimand：A 原生自发使用；B 统一中性提醒下的原生记忆能力；C 指定自动存取／外部总结流程的能力。不要混成一个 memory score。
- 本地最小有用对照：在同一提示和预算下，比较保留原生记忆与每任务清空原生记忆；再比较无提醒与统一提醒。只有确需诊断时增加强制保存／自动检索条件，并明确其干预。记录写入、读取、内容变化及后续决策是否引用相应经验。此处为建议，不是 MemoryArena 原文中已经开展的 factorial ablation。
- 0 次文件／memory tool 调用、0 次 memory 变化，如果 instrumentation 完整，能支持“这轮没有通过已监控路径形成／读取跨会话原生记忆”；不能支持“记忆无用”，也不能用任务依赖替代调用与内容证据。这里所述 run 数字来自本次任务上下文，未独立重读本地日志。

### Gaps
- 本次已读论文段落中未找到“同一原生 agent，无提醒 vs 中性提醒”消融；未据此断言作者从未做过。未定位／运行 Table 8 对应脚本，故 golden outcomes 和 workflow 的逐字段构造、预算匹配细节未验证。
- 论文 Figure 10 概述记忆含 judgments；当前搜索常规写入代码明确列出的却是 subquery、prediction、trace，且有 `store_eval_in_memory` 开关。不能声称每个搜索步骤默认注入 ground truth。[搜索常规 entry](https://github.com/ZexueHe/MemoryArena/blob/6cd9de14b71915e39ac742a20dc33785e14b6aab/env/env_systems/browsecomp_plus_env.py#L211-L222)；[开关声明](https://github.com/ZexueHe/MemoryArena/blob/6cd9de14b71915e39ac742a20dc33785e14b6aab/env/env_systems/browsecomp_plus_env.py#L50-L52)

## 4. 对当前 benchmark 的可执行建议与核验边界

### Takeaway
可以提示，但先写清要测哪一种能力；流程提醒应统一、固定、无具体经验内容。若要保证发生存取，必须改协议并另外报告，不能仍称纯自发原生记忆条件。这是基于上述自动化与自主性差别的方法学建议。

### Cited Findings
- MemoryArena 有明确的存取流程与记忆使用框架，且当前 math 的 task system prompt 将使用已提供 memory 表述为可用选择；因此“有记忆评测就绝不能提示”没有得到该先例支持。[论文 B.1](https://arxiv.org/html/2602.16313v2#A2.SS1)；[代码短句](https://github.com/ZexueHe/MemoryArena/blob/6cd9de14b71915e39ac742a20dc33785e14b6aab/agent/math.py#L369-L378)

### Inferences
- 推荐位置：初始统一 system／agent 配置中说明 session 隔离和原生记忆持久范围；每任务开头用相同一句提醒可检索自己此前保存的经验；任务结束后、进程销毁前给固定且等预算的反思机会。不要在某个失败后临时加强提醒，也不要暗示特定正确规律。
- 可用中性措辞（本研究建议，非 MemoryArena 引文）：任务开头“本次会话独立。你可按需要查阅自己此前保存的经验，并据当前证据验证其适用性。”；任务结束“如本次经历值得供后续任务参考，可使用你的原生记忆机制保存；自行决定保存内容。”
- 如果已告知持久范围、已有可选末尾反思但仍完全不写，下一步应是加一个明确标名的提醒条件，并核实原生工具对 agent 是否可见可用；不应倒推补造历史经验，或把人工总结喂回去后继续称原生自发记忆。
- 若主张“不论是否自发，都要评估记忆一旦可用能否改善”，可以单设 mandatory-write 或自动存取条件；这有科学意义，但它测的是被规定流程下的记忆增益。提示对比必须保持任务、工具、反馈、token／turn 预算和公共地图一致。

### Gaps
- 已读：researcher 指南；arXiv v1/v2 的相关正文、B.1、v2 C.3；从 v2 HTML SVG foreignObject 中提取并读完 Figures 8–11 文本；作者仓库上述行段与配置示例。没有只凭搜索摘要下结论。
- 未读／未验证：论文每页、ICML 最终 PDF 与 arXiv 的逐页差异；所有 backend、所有 provider 和任务数据全量；原始 API message logs；本地 benchmark 源码及 run15 记录。本次没有修改 benchmark 源码，也没有启动实验。
- 本地保留的证据缓存位于 `memoryarena_sources/author_repo` 和 `memoryarena_sources/memoryarena-v2.html`。GitHub API 因公共 IP 限流失败后改用只读 git clone；固定 commit 链接不依赖 API。
