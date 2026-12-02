# EMemBench 与 AgentCL：跨会话记忆提示和调用协议核查

## 一、究竟在评测固定历史上的记忆方法，还是自行产生经历的完整智能体？

### Takeaway
目标 EMemBench 是 Xinze Li 等的 arXiv:2601.16690v2，作者代码为 InternLM/EMemBench。它同时提供自行经历与固定暴露模式，不能只归为固定历史 QA；AgentCL 是 Yiheng Shu 等的 arXiv:2606.02461v3，关注任务流中的经验迁移。[EMemBench 原文](https://arxiv.org/html/2601.16690v2#S1)；[AgentCL 原文](https://arxiv.org/html/2606.02461v3#S3)

### Cited Findings
- EMemBench 主模式是各方法自行玩游戏，随后从该轨迹生成 QA，由相同 agent 回答；补充的 controlled-exposure 模式让各方法处理相同固定轨迹与 QA。对应 §1、§3.4、§4.2–4.3。本文比较 Mem0、LangMem、A-MEM，视觉游戏仅比较 A-MEM 与上下文基线。它是本次目标；不是另一篇 2609.28236 EmbodiedMemory-Bench。[EMemBench §1](https://arxiv.org/html/2601.16690v2#S1)；[§4.1](https://arxiv.org/html/2601.16690v2#S4.SS1)；[易混淆的另一论文](https://arxiv.org/abs/2609.28236)
- 作者仓库 README 明示游戏→日志→自动 QA→回答评分；公开入口使用相同模型参数执行游戏与回答程序，且由外部脚本依次启动各程序。[固定版本 README](https://github.com/InternLM/EMemBench/blob/8d38a655245934ff8c77bbad0bef4718224017e3/README.md#L20-L34)；[pipeline](https://github.com/InternLM/EMemBench/blob/8d38a655245934ff8c77bbad0bef4718224017e3/text_game/run_text_game_pipeline.py#L139-L213)
- AgentCL §3.3 的第一遍允许检索和更新，第二遍冻结记忆重做相同任务；§4.1 包括 BabyAI 与 ScienceWorld，并区分有已设计复用关系的 dependent streams 与关系未知的 conventional streams。[AgentCL §3.3–4.1](https://arxiv.org/html/2606.02461v3#S3.SS3)

### Inferences
- “经历由谁产生”与“记忆由谁管理”是两个独立维度。自行玩出轨迹，不自动意味着由同一个求解策略自主选择写入、检索。
- EMemBench 主要测试已经历事件的回忆推理；AgentCL 的后续任务解题迁移更接近本项目的跨局经验用途。两者均不能直接等同于本项目的新进程、临时目录清除、仅原生记忆持久化条件。

### Gaps
- 本次没有运行任何实验。项目八任务、GA 15 局零写入及现有提醒由委托上下文提供，未独立复查本项目代码或日志。

## 二、保存/抽取和检索是外部安排，还是求解智能体的可选行为？

### Takeaway
对 AgentCL 的 MemProbe，论文算法足以明确：检索、解题后的抽取与更新是循环中显式安排的阶段；不能把它描述成求解智能体自愿决定是否写、是否读。EMemBench 的公开基线代码可验证历史直接注入，但不足以还原三种记忆方法的写入调用。[AgentCL Appendix B.5–B.6](https://arxiv.org/html/2606.02461v3#A2.SS5)；[EMemBench QA 调用代码](https://github.com/InternLM/EMemBench/blob/8d38a655245934ff8c77bbad0bef4718224017e3/text_game/answer_jericho_qa.py#L230-L262)

### Cited Findings
- **AgentCL/MemProbe 实际协议**：Appendix B.6 Algorithm 1 对每个任务顺序安排 R 检索→π 求解→V 验证→D 抽取→U 更新。B.5 Fig.7 的 system 提示开头原文：

  > You are a memory agent. Given a programming task and a candidate solution, create a concise memory update.

  它要求结构化 insights/skills；user 输入包括任务、候选解与 agent 轨迹。Fig.8 展示已检索经验的渲染模板。此处属于外部编排的整理与提供上下文；验证可阻止不合格经验进入记忆，不代表所有任务必定产生有效条目。[Algorithm 1 与 B.5](https://arxiv.org/html/2606.02461v3#A2.SS6)；[直接检查的 Fig.7 原图](https://arxiv.org/html/2606.02461v3/memory_update_prompt.png)；[Fig.8 原图](https://arxiv.org/html/2606.02461v3/memory_context_template.png)
- **EMemBench 有明确的使用历史提醒**：作者 Jericho gameplay system 写有 “Read carefully from history environments and actions to help you make decisions.”，并把最近观察与行动的历史片段放进每轮 user 消息。`call_llm` 将它们作为 system/user 传入模型。[提示与消息调用，L89–150](https://github.com/InternLM/EMemBench/blob/8d38a655245934ff8c77bbad0bef4718224017e3/text_game/run_jericho_openai.py#L89-L150)
- **EMemBench QA 的历史由程序提供**：`answer_jericho_qa.py` L240–262 读取 `qa_context.json`、建立 timeline、构造消息、调用模型；L132–142 将 timeline 拼入 user 消息。这是自动注入上下文，不能称为模型自愿工具读取。[消息构造](https://github.com/InternLM/EMemBench/blob/8d38a655245934ff8c77bbad0bef4718224017e3/text_game/answer_jericho_qa.py#L132-L150)；[调用位置](https://github.com/InternLM/EMemBench/blob/8d38a655245934ff8c77bbad0bef4718224017e3/text_game/answer_jericho_qa.py#L230-L262)
- **视觉 QA 的 system 原文**：

  > Use the entire history to answer questions; recall what was seen or collected earlier even if it is not visible in the current frame.

  对应 `SYSTEM_PROMPT` L108–115；L497–508 同样由程序添加 timeline 和 frame blocks。[固定版本提示](https://github.com/InternLM/EMemBench/blob/8d38a655245934ff8c77bbad0bef4718224017e3/visual_game/answer_crafter_qa.py#L108-L115)；[消息构造](https://github.com/InternLM/EMemBench/blob/8d38a655245934ff8c77bbad0bef4718224017e3/visual_game/answer_crafter_qa.py#L497-L519)

### Inferences
- AgentCL/MemProbe 的 D/U 阶段可以支撑“研究中确有显式安排记忆整理”的说法，但不能据此声称 AgentCL 的所有基线均采用相同强制写入政策。
- 提示“使用历史”、自动把记忆传给模型、模型调用读取工具、模型真正据此改变决策，是四种不同证据。前两项不能保证最后一项。

### Gaps
- **AgentCL 代码未核验到**：读了 v3 正文、B.2–B.6、提示原图及论文直链的 HF 数据卡/目录；论文直链是数据。定向检索作者/机构/GitHub 并检查两个直觉仓库路径未找到可验证官方 runner。因此上述阶段依据作者算法与提示，不声称有运行代码实证。不要把 `jq-ding/MemProbe` 等同名项目当作 AgentCL 官方实现。[论文直链数据卡](https://huggingface.co/datasets/osunlp/AgentCL)；[数据文件目录](https://huggingface.co/datasets/osunlp/AgentCL/tree/main)
- **EMemBench 记忆适配器未核验到**：克隆并记录官方 main 的完整快照 `8d38a655245934ff8c77bbad0bef4718224017e3`；列举文件并检索全部 Python，重点读 gameplay/QA/pipeline。快照内所见是上下文基线路径，未找到 Mem0/LangMem/A-MEM 的适配器或调用实现。故不确定论文三方法是逐轮外部调用写入、结束统一抽取，还是由求解策略自主选择；不能用仓库中未见来反推作者实验没有做。论文 C.6 只补充检索预算，不能单凭它决定自主性。[核查快照](https://github.com/InternLM/EMemBench/tree/8d38a655245934ff8c77bbad0bef4718224017e3)；[论文 C.6](https://arxiv.org/html/2601.16690v2#A3.SS6)

## 三、对本项目，应提醒保存/使用经验吗，放在哪里？

### Takeaway
可以提供统一的记忆能力说明及自主保存/使用提醒，但必须把它作为评测协议的一部分报告。若研究目标是原生智能体的自主跨局行为，外部强制结束整理会改变被测系统；论文中的显式整理方法是可比较的另一种条件，而非必须照搬的默认设计。

### Cited Findings
- 可核验的“提醒历史使用”先例在 EMemBench 的统一 gameplay/QA system 中；可核验的“每任务后独立整理”先例在 AgentCL/MemProbe 的专门 memory agent 和算法阶段中。两者是不同强度、不同位置的干预。[EMemBench gameplay system](https://github.com/InternLM/EMemBench/blob/8d38a655245934ff8c77bbad0bef4718224017e3/text_game/run_jericho_openai.py#L89-L118)；[AgentCL 整理提示原图](https://arxiv.org/html/2606.02461v3/memory_update_prompt.png)

### Inferences
- **system**：统一说明何种存储可跨会话、何种会清除，以及可自主判断保存/检索；各局、各处理条件保持同一规范。它定义能力边界和机会，不应直接告诉某局的正确答案或特定风险。
- **开始边界**：若使用固定提醒，可提示已有经验可供参考、判断其相关性。应预先固定措辞与出现频率，明确这是“提示后的自主读写”条件。
- **结束边界**：可用统一的可选提醒，但应记录它诱导了行为；强制调用 memory extractor、要求必须写一条或自动落盘，属于外部安排整理条件。不要把这种结果继续解释为原生策略自发写入能力。
- **避免危险触发点加提醒**：在暴露具体陷阱或已观察失败之后才发“现在去查记忆”，会把提醒本身变成条件特异线索。统一 system 和任务边界更适合控制干预。
- **零写入的解释**：如果现有协议已给自主保存机会并有统一提醒，零写入本身可作为被测 agent 的行为结果。没有必要为“确保使用”而无报告地补强；如另设强制整理/自动检索条件，应单独标注，以识别瓶颈在保存、可检索性还是决策利用。
- **不能确保内部利用**：可测工具调用、写入量、检索命中及决策/成绩差异；需要移除/禁用记忆等行为对照来支持因果解释。提示和注入只保证机会与输入，不构成模型内部使用证明。

### Gaps
- 本次材料没有定位“统一 system、局首、局末”之间的提示位置消融；以上位置建议是实验设计判断，不是这两篇论文证明了最优提示位置。
- 本次材料没有提供足以保证模型内部利用记忆的机制或证据；也未核查本项目真实工具追踪日志。本笔记只提交协议证据和设计推论，不改提示、不改代码、不跑实验。
