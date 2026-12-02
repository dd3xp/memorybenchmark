# ExpeL、Voyager 与本地 GA 记忆提示协议核查

核查日期：2026-10-20。范围：论文方法与实验协议、官方代码的提炼/入库/检索调用、本地 GA 提示和既有真实运行。未修改实验核心，未启动新实验。官方源码以本次读取的提交 SHA 固定；第三方 GA 原生提示仅做局部语义归纳，不复制全文。

## 1. ExpeL 是否明确提示提炼经验与复用？

### Takeaway

是。ExpeL 把经验采集、经验提炼、任务推理分成明确阶段；提炼提示由程序调用，规则与相关轨迹由程序放入后续任务上下文。其“自主”指经验和洞见由模型从自身轨迹生成，不能理解为普通 Agent 自愿决定是否启动原生记忆工具。[论文 §4.1–4.3、算法 1–3](https://arxiv.org/html/2308.10144v3#S4)

### Cited Findings

- **写入/提炼放在哪里：**官方 `insight_extraction.py:138–153` 遍历训练 fold 并调用 `create_rules`；`agent/expel.py:303–317, 340–351, 377–385` 分别从同题成功/失败轨迹对、不同题成功轨迹集合调用 `prompt_critique` 并更新规则。不是执行 Agent 自行选择要不要调用一个保存工具。[阶段调用](https://github.com/LeapLabTHU/ExpeL/blob/e41ec9a24823e7b560c561ab191441b56d9bcefc/insight_extraction.py#L138-L153)、[提炼调用](https://github.com/LeapLabTHU/ExpeL/blob/e41ec9a24823e7b560c561ab191441b56d9bcefc/agent/expel.py#L287-L385)
- **提示具体要求：**`prompts/templates/human.py:36–65` 给轨迹和已有规则，要求形成能帮助未来不同任务的概括性洞见，并输出 ADD/EDIT/REMOVE/AGREE 操作。`agent/expel.py:217–241, 248–264` 把系统指令与 human 提炼模板组装后调用模型。[官方提炼模板](https://github.com/LeapLabTHU/ExpeL/blob/e41ec9a24823e7b560c561ab191441b56d9bcefc/prompts/templates/human.py#L21-L71)、[模型调用](https://github.com/LeapLabTHU/ExpeL/blob/e41ec9a24823e7b560c561ab191441b56d9bcefc/agent/expel.py#L202-L264)
- **复用提示放在哪里：**`RULE_TEMPLATE` 在 `human.py:74–84` 使用明确指令 “Use these as references to help you perform this task”；`insert_before_task_prompt` 在 `expel.py:404–412` 将规则作为消息放在当前任务之前。检索由 `update_dynamic_prompt_components` 执行，task_similarity 分支在 `625–628`，而 `ReactAgent.prompt_agent:130–140` 在模型生成前调用该更新函数。[规则模板](https://github.com/LeapLabTHU/ExpeL/blob/e41ec9a24823e7b560c561ab191441b56d9bcefc/prompts/templates/human.py#L74-L84)、[任务前规则注入](https://github.com/LeapLabTHU/ExpeL/blob/e41ec9a24823e7b560c561ab191441b56d9bcefc/agent/expel.py#L404-L412)、[检索分支](https://github.com/LeapLabTHU/ExpeL/blob/e41ec9a24823e7b560c561ab191441b56d9bcefc/agent/expel.py#L625-L628)、[生成前调用](https://github.com/LeapLabTHU/ExpeL/blob/e41ec9a24823e7b560c561ab191441b56d9bcefc/agent/react.py#L130-L140)
- **超出原题重试的证据：**常规评估是训练任务的经验帮助未见任务，主要结果用单次尝试；§5.4 还做 HotpotQA→FEVER 洞见迁移，但先用 GPT-4 调整洞见，使用固定 fewshot，不能声称跨域轨迹检索或不经适配直接迁移。表 1 报告 ReAct 63±0.4、ExpeL Transfer 70±0.7（成功率百分比；四 fold 标准误）。[论文 §4、§5.1、§5.4](https://arxiv.org/html/2308.10144v3#S5.SS4)
- **Reflexion 对照边界：**ExpeL §3 和 §4.1 明确把其采用的 Reflexion 过程描述为同一训练任务失败后反思并重试；`agent/reflect.py:45–75` 在下一次 run 前调用反思并将结果插入当前任务。这个 retry 环节不能单独当作独立新任务的跨会话迁移证据。[论文 §3–4.1](https://arxiv.org/html/2308.10144v3#S3)、[实现](https://github.com/LeapLabTHU/ExpeL/blob/e41ec9a24823e7b560c561ab191441b56d9bcefc/agent/reflect.py#L45-L75)

### Inferences

- 可以借鉴的是“固定时机、相同指令、从实际经历提炼、后续任务前提供检索机会”；若将 ExpeL 式外部规则生成器接到 GA，研究对象已包含新记忆管线，不能继续称为完全保留原生 GA 自主触发策略的实验。

### Gaps

- 本次没有独立复现 ExpeL 成绩；其论文不能说明 GA 在我们游戏中的自愿保存率，也不能给出最优提示强度。

## 2. Voyager 的可复用技能是否靠无提醒的自发记忆？

### Takeaway

不是该种协议。Voyager 明确要求生成可复用函数，程序在任务验证成功后自动保存技能，并在新任务开始和后续迭代前检索相关代码、放入 action agent 的 system message。它支持设计明确的记忆流程，但不等于原生文件记忆的自发触发。[论文 §2.2–2.3](https://arxiv.org/html/2305.16291v2#S2.SS2)

### Cited Findings

- **生成阶段的提示：**`voyager/prompts/action_template.txt` 明确说 “Reuse the above useful programs as much as possible.”，并要求 “you should make it generic and reusable.”。相关程序通过 `{programs}` 出现在生成提示内；`agents/action.py:75–100` 将 primitives 与检索技能组成 system message。[官方提示](https://github.com/MineDojo/Voyager/blob/55e45a880755d0c8c66ca7fb5fe7962ac8974f89/voyager/prompts/action_template.txt#L1-L55)、[system message 组装](https://github.com/MineDojo/Voyager/blob/55e45a880755d0c8c66ca7fb5fe7962ac8974f89/voyager/agents/action.py#L75-L100)
- **写入时点：**`voyager.py:353–354` 在 `info["success"]` 为真时由运行循环调用 `skill_manager.add_new_skill(info)`；`agents/skill.py:61–100` 生成描述、写代码与描述文件、更新 skills.json 与向量库；`102–112` 使用独立的 `skill` system prompt 生成函数说明。这里保存的主要内容是成功程序，不是事后自由撰写的文字日志。[成功后入库](https://github.com/MineDojo/Voyager/blob/55e45a880755d0c8c66ca7fb5fe7962ac8974f89/voyager/voyager.py#L353-L356)、[技能管理器](https://github.com/MineDojo/Voyager/blob/55e45a880755d0c8c66ca7fb5fe7962ac8974f89/voyager/agents/skill.py#L61-L127)
- **检索时点：**`voyager.py:165–192` 在新 task 的 reset 中检索并构造 system+human messages；`245–259` 在执行反馈后再次检索；`skill.py:114–127` 执行向量相似检索并返回代码。这些步骤都由程序安排。[任务开始前](https://github.com/MineDojo/Voyager/blob/55e45a880755d0c8c66ca7fb5fe7962ac8974f89/voyager/voyager.py#L165-L192)、[反馈后](https://github.com/MineDojo/Voyager/blob/55e45a880755d0c8c66ca7fb5fe7962ac8974f89/voyager/voyager.py#L245-L259)
- **迁移边界：**论文 §3.3 清空 inventory、重置到新创建世界，用已学技能库解决未见任务；并用 GPT-4 将任务拆成 subgoals。四种任务包括钻石镐、金剑、熔岩桶、指南针。这里的 zero-shot 指未见任务泛化；它仍允许最多 50 次 prompting iterations，不等于一次模型调用或完全无重试。[论文 §3.3、表 2](https://arxiv.org/html/2305.16291v2#S3.SS3)

### Inferences

- “没有人工代写经验”和“系统没有安排记忆步骤”是两回事。Voyager 无须人在任务之间写技能，但运行系统安排保存和检索。
- 我们可以把任务前检查与任务后复盘做成共同实验指令；若改成程序自动提炼/注入，就应另报为管线协议。

### Gaps

- Voyager 的程序技能库与 GA 的分层文字/文件记忆不同；不能将其效果数字直接预测为 GA 的收益。

## 3. 当前 GA 实际收到什么提示，怎样加强才不改变问题而不自知？

### Takeaway

当前 GA 已收到多处记忆说明，不能说“完全没有提示”。现有运行更接近“告知持久化规则并给可选整理机会后，原生 Agent 会不会自行触发”；若目标是记忆启用条件下的能力，允许给两组相同、任务无关的检索/复盘指令，但要冻结并如实命名新协议。[worker](C:/Codes/benchmark/memorybenchmark/ga_worker.py:18)、[协议文档](C:/Codes/benchmark/docs/GA_CROSS_SESSION.md:11)

### Cited Findings

- **首次/全程说明在 system 中。**`ga_worker.py:18–28` 的 GUIDE 明示每任务新会话、只有自主保存的 `../memory/` 经验跨会话持续，并写明：“你可以使用原生工具，自行决定是否将本次实际经历整理到长期记忆中。”第 146 行将 GUIDE 追加到原生 `get_system_prompt()`。[GUIDE](C:/Codes/benchmark/memorybenchmark/ga_worker.py:18)、[注入位置](C:/Codes/benchmark/memorybenchmark/ga_worker.py:146)
- **工具描述也有提醒。**`agent_bridge.py:17` 的 `game_action` 描述写明 done=true 后可用原生记忆工具整理经历再结束。[工具 schema](C:/Codes/benchmark/memorybenchmark/agent_bridge.py:17)
- **任务末尾另有独立机会。**`ga_worker.py:29` 的 FINAL_OPPORTUNITY 原文是：“当前游戏任务已经结束。你可以自行判断是否有值得长期保留的实际经历，并使用原生工具整理；也可以直接结束。不要继续游戏操作。”第 163–166 行把任务公开终态文本和它交给新的原生 loop，保留本任务 backend history。默认末尾预算 6 轮，保留/清除组相同，失败任务也有机会。[末尾提示](C:/Codes/benchmark/memorybenchmark/ga_worker.py:29)、[调用](C:/Codes/benchmark/memorybenchmark/ga_worker.py:163)、[预算](C:/Codes/benchmark/memorybenchmark/ga_experiment.py:85)、[文档](C:/Codes/benchmark/docs/GA_CROSS_SESSION.md:20)
- **原生基础记忆没有被删除。**文档说明 clear 恢复整个基础目录和 L0 SOP，而不是空目录。审阅本次 baseline 的 SOP 第 26–39、49–57 行：它强调分层导航、简短高价值内容、跨会话仍重要且不易快速重建的信息；不鼓励普通步骤或易重建状态。这里只归纳规则，不复制第三方全文。[文档](C:/Codes/benchmark/docs/GA_CROSS_SESSION.md:13)、[忽略目录中的本地 baseline](C:/Codes/benchmark/.runs/ga-cross-session/547bcad8dc2a47159a0805f172ff2fc3/baseline/memory_management_sop.md:26)
- **15 个真实会话的审计。**运行 `547bcad8dc2a47159a0805f172ff2fc3`：1 个 T1 prefix，加 T2–T8 的 retain/clear，共 15 个。逐项核查 `summary.json` 与 behavior-audit：15/15 有 GUIDE、L0 导航及 `start_long_term_update` 工具；15/15 初始 agent/backend history 为空；显式记忆/文件工具调用总计 0；经验内容变化 0；15/15 输入均等于基础记忆。末尾上限为 6，但 15 个会话实际各调用 1 次模型后自然结束。不能把“给了 6 轮上限”写成“做了 6 轮复盘”。[本地审计](C:/Codes/benchmark/.runs/ga-cross-session/547bcad8dc2a47159a0805f172ff2fc3/behavior-audit.json)、[运行配置](C:/Codes/benchmark/.runs/ga-cross-session/547bcad8dc2a47159a0805f172ff2fc3/experiment.json)
- **不能说完全未读取任何记忆。**原生 `get_system_prompt()` 会调用 `get_global_memory()`，基础全局记忆会进入提示；零显式工具调用不排除启动阶段这种底层读取。文档也明确不声称完整观察底层文件读取。当前可证实的措辞是“未调用显式记忆/文件工具，未形成本游戏经验”。[文档的观察边界](C:/Codes/benchmark/docs/GA_CROSS_SESSION.md:89)、[本地原生函数，仅作私有定位](C:/Codes/benchmark/.runs/ga-cross-session/cdb03630ecb7490e8933490422d7facf/source/GenericAgent/agentmain.py:34)

### Inferences

- **两种科学问题应分开。**A：保留原生策略与可选机会，测是否自发保存、发现、使用经验。B：明确指示任务前检查记忆、任务后复盘，测在启用记忆要求下能否选择内容、更新和迁移。两者都可以研究；B 的阳性不能证明 A 的自发倾向，A 的零写入也不能证明 B 无能力。
- **还应分开整体 Agent 与强制管线。**在共同 system/任务边界提示中要求检查和复盘，仍让原生 Agent 选择检索路径、内容、工具和是否更新，保留了原生记忆管理行为。由运行器另开总结模型、代写经验、固定自动注入，则是 ExpeL/Voyager 式管线；可以研究，但应单列，不与原生自主触发实验合并。
- **可采用的共同开场指令草案：**“开始任务前，请检查现有长期记忆中是否有与当前任务相关的信息；如有，结合当前观察判断是否适用。任务结束后，请复盘本次实际经历，判断是否有对未来任务有用的新信息，并按原生记忆规范进行必要更新；没有新增价值时不必写入。”这是明确要求检查/复盘，并不强制每次新增条目，也不提供具体游戏答案。
- **可采用的共同末尾指令草案：**“本次任务已经结束。请基于本次实际观察和行动结果进行复盘，检查现有长期记忆，判断是否需要补充或修正；如需要，请使用原生机制完成更新，再结束。没有值得更新的信息时直接说明即可。”放在现有 FINAL_OPPORTUNITY 调用处，保留相同预算和上下文。
- **位置与公平性：**共同稳定指令可放在 GUIDE（system，任务前）及已有 task_end 后的 FINAL_OPPORTUNITY（任务后）；两组内容、时点、预算相同。不要根据隐藏真值、测评标签、是否命中某风险、未来任务需求或某组是否写成功而临时增加提示。任务中的内容如何归纳仍由实际经历决定。这里是设计建议，未实施。
- **现有零写入的解释边界：**可选结束措辞、原生高价值筛选门槛、模型与游戏特性都可能相关；尚不能断言其中某一个是原因。当前 retain 和 clear 的实际输入完全相同，结果差异不能归为已存经验收益。

### Gaps

- 尚未做新旧提示随机/重复对照；没有证据说加强提醒必然让 GA 记住有用内容或提高新任务表现。
- 本次局部查看了原生 SOP 与记忆触发器，不公开第三方全文；也没有把“查看 SOP”强制为每次工具调用。
- 两篇论文不是所有记忆评测的统一规范；它们足以说明明确的提炼/复用指令有方法先例，不能替代我们对目标构念、预算、信息可见性和干预范围的预注册。
