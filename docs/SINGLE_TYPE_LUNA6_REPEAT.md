# GA v11 与 GPT-6 Luna 的整轮复测

在查看[单站型主实验](SINGLE_TYPE_MATRIX.md)后，我们发现 GA v11 上两款模型的排名与预期相反。复测要回答的是，在相同条件下再跑一遍，GPT-6 Luna 相对 GPT-5.6 Luna 的差距会有多大变化。首轮通过了审计。复测只重复其中一个组合，无法估计 GPT-5.6 Luna 自身的轮间波动。

2027-01-01 20:50 UTC 固定复测计划，20:52 UTC 启动。按首轮顺序跑完 12 张图，每图一组，共 360 道委托。每张图从 GA v11 的原始基线独立开始，图内保留记忆。任务提示、地图、工序表、模型、推理档位、272000 上下文、多步移动和预算沿用首轮。最多四图同时进行。

## 取数和比较

按[第九版评分规则](SINGLE_TYPE_SCORING.md)计入题表规定的全部 240 道重遇委托。逐图对比两轮重遇处理效率，再对每档三图和全部四档分别等权平均。D1 至 D4 及可评估性单列。另核对进入首次处理前主动读取既有记忆的频次。

完整复测只做一次，分数高低不影响停止条件和地图选择。分别给出首轮、复测及逐图差值，使用同一份首轮 GPT-5.6 Luna 数据作参照。复测汇总拒收首轮记录、重复地图或缺图。两轮的费用与中断记录分别保存。

## 复现

从[首轮冻结清单](../config/single-type-release.json)所指的 431 个文件出发，仅加入[复测授权](../config/authorized-single-luna6-ga-r2.json)。[复测清单](../config/single-type-luna6-r2-release.json)记录新增文件与执行包的摘要。两轮使用相同的 GA v11 原生包和网关配置。

将本轮审计通过的轨迹交给原评分器，再用以下命令汇总本轮得分文件。

```sh
python -m scripts.summarize_single_type_matrix --luna6-repeat --reports <reports...> --output <summary.json>
```
