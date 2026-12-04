# 实验判定与协议

> 本文是「多 Agent 到底值不值」的唯一判定依据。改动本文等于改动历史结论的可比性。
>
> 文中路径若无特别说明，均相对 `projects/swarmlab/`。

## 1. 唯一判定规则（预注册，不得事后修改）

一次多 Agent 相对单 Agent 基线的比较，**同时**满足以下三条才算「值得用」：

| 条件 | 阈值 | 说明 |
|---|---|---|
| 质量提升 | ≥ `0.10`（0-1 归一化绝对差） | 评分口径见 `swarmlab/graders.py` |
| token 成本倍数 | ≤ `1.5×` | 相对**同一任务集**的 `single` 基线 |
| p95 延迟倍数 | ≤ `2.0×` | 相对同任务集 `single` 基线 |

不满足即记为「不必要」，写进 `findings/index.md` 的「已否证结论」。

阈值写在各 `experiments/E0x/experiment.yaml` 的 `decision_rule` 里，**跑实验前写定**。
结论与假设冲突时，另开 `E0x` 新实验，**不许回头改旧实验的 hypothesis 或阈值**。

L3 应用选用哪种拓扑，必须有对应的 experiment 结论支撑，不许拍脑袋。

## 2. 三条铁律

1. **必须存在等成本基线。** 任何多 Agent 结论都要和 `single`（必要时加 `single_x2`）比。
   只报「多 Agent 质量更高」而没有成本对照的记录，不算结论。
2. **所有 LLM 调用必须经 `swarmlab.runner` 记账。** 禁止在实验脚本里裸调 `agent.run()`。
   绕过 runner 就拿不到 token 账，等于没有实验数据。
3. **结论必须附 `run_id`。** `findings/index.md` 里没有证据 run_id 的行，视为待验证假设。

## 3. 实验协议（可复现性 checklist）

跑任何实验前逐项确认，任一不满足则该批次数据作废：

- [ ] `experiments/E0x/experiment.yaml` 已写定 hypothesis 与 decision_rule
- [ ] 任务集文件名与内容未变（版本即文件名，改内容就换新名字）
- [ ] `doc/.env` 的 `SWARMS_MODEL` 与 `SWARMS_JUDGE_MODEL` 已确定，实验中途不改
- [ ] `temperature=0`（`swarmlab/config.py` 默认）
- [ ] 要写成结论：`repeats ≥ 3` 且任务数 ≥ 10；`repeats=1` 只能写进「初步观察」
- [ ] 任务集有区分度：基线 `single` 的质量均值不应接近 1.0（否则天花板效应，拓扑间看不出差异）
- [ ] judge 与被评模型不同（当前 `deepseek-flash` 被评，`deepseek-v4-pro` 评分）
- [ ] 先 `--dry-run`，再 `--limit 2` 小样本，最后全量

判定执行顺序固定：先看 `summary.md` 的质量列，再看成本倍数，最后看 p95；不要先看总排名。

小样本试跑的第一件事不是看结论，而是看**基线质量是否已经打满**。`single` 拿到 1.00 说明
任务对模型太简单，此时跑全量也是平线，应该先换更难的任务集或改细评分口径。

## 4. 新增一个实验的标准流程

1. 在 `findings/index.md` 的「待验证队列」登记假设
2. 建 `experiments/E0x_<短名>/experiment.yaml`，写死 hypothesis + decision_rule
3. 确认任务集足够（不够就新建 `tasks/suites/<name>.jsonl`，不要改旧的）
4. `python -m swarmlab.runner --exp experiments/E0x_<短名>/experiment.yaml --dry-run`
5. `--limit 2` 试跑 → 全量 → 把结论与 run_id 写进 `findings/index.md`

验收标准：`runs/<run_id>/summary.md` 能独立回答「这个实验的结论是什么」，不需要再翻代码。

## 5. 反模式

- 用多 Agent 处理单点事实查询、算术、单关键词抽取，并且不做负对照 —— 这类任务应当直接判「不必要」。
- 用扇出/扇入表达强依赖步骤（应该 `chain`）。
- 只跑多 Agent、不跑 `single`/`single_x2`，得出「效果不错」的结论。
- 拿基线已经打满分的任务集去比较拓扑 —— 天花板效应下「质量没变」验不了任何假设。
- 用 `repeats=1` 的单点差异（尤其小于 1.5× 的成本差）当结论；实测同配置两次可差 20%~50%。
- 把 judge 的 token 算进候选拓扑成本（会让多轮评判看起来更贵/更便宜）。judge 记账必须单独成列。
- 为了让结果好看而修改 `temperature`、任务集或评分标准。
- 在 `experiments/E0x/` 里写脚本调模型 —— 应改为新增 `swarmlab/topologies/` 下的拓扑。
