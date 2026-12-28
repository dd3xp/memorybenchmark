# Luna 主实验矩阵

2026-12-28 确定主实验范围。每个「框架 × 模型 × 地图」只取一次原跑。两套框架、两代模型各跑相同的 12 张图，共 **48 组、1,440 道委托**。

| 框架 | 模型 | 沿用已封存地图 | 本批新增地图 | 新增委托 | 授权配置 |
| --- | --- | ---: | ---: | ---: | --- |
| Hermes | GPT-6 Luna | 12 | 0 | 0 | [原跑](../config/authorized-unified-flexibility-luna6-task-only-retain.json) |
| GA v11 | GPT-6 Luna | 12 | 0 | 0 | [原跑](../config/authorized-unified-flexibility-ga-review11-luna6-retain.json) |
| Hermes | GPT-5.6 Luna | 1 | 11 | 348 | [本批](../config/authorized-main-hermes-luna56-retain.json) |
| GA v11 | GPT-5.6 Luna | 0 | 12 | 360 | [本批](../config/authorized-main-ga11-luna56-retain.json) |

## 执行条件

- 每张图使用[统一题表 1.2](UNIFIED_CURRICULUM.md)，同图的地图文件、站点、题序和预算一致。Easy、Normal、Hard、Lunatic 各 3 图，每图分别为 12、24、36、48 题。
- 仅保留组，多步移动，high，272,000 上下文。每题上限为 400 次主调用、6 次收尾、352 个游戏步骤。有效时间和基础设施等待分别限 604,800 秒。两条新队列各限 4 图，合计上限 8 图。可用资源不足时暂缓补位。
- 每张图从该框架的原始基线开始，跨题保留记忆，框架、模型、地图之间相互隔离。任务说明不额外提示使用记忆。GA v11 沿用经过卡普林试验的通用记忆策略，区别于原版 GenericAgent。每个框架沿用 GPT-6 原跑的原生包及执行代码，新批次带入已提交的 Windows 创建锁修复。
- Hermes 5.6 沿用[卡普林无额外提示试跑](../config/authorized-capulin-task-only-retain.json)。该次已封存，重遇首选为 6/24。排除带记忆提示的试跑、反事实世界、其他 GA 版本和清除组。[尼斯湖](NESSIE_STABILITY.md)与[安第斯](ANDES_REPLICATIONS.md)的额外复测独立报告，保留第一次结果，无论复测分数高低。

## 读数

每图按「资料 × 原子工序」排除计划首遇，每次重遇只计第一次处理，答错或未到达均记 0。四档每图分母分别为 24、48、72、96。每个框架与模型组合有 720 次计划重遇，四个组合共 2,880 次。按图列出分子、分母与成功率，汇总时标明权重。[D1–D4](RETAINED_SCORING.md) 分别报告分数与可评估性。原始委托交接、失败尝试和耗用单独记录。

主矩阵确定前已看到 GPT-6 结果及 Hermes 5.6 卡普林结果。卡普林参与 GA 策略开发，在 12 图结果之外单列剔除卡普林后的 11 图结果（每个组合 696 次重遇）。各组合分批运行，同图只有一次主实验观测，不能据此估计重复运行的波动或推断记忆机制的因果效果。
