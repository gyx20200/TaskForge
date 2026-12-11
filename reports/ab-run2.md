# 进化对比报告（with-skill vs without-skill）

| 项目 | 值 |
|---|---|
| 运行时 | `octop:default-model` |
| 模型 | `-` |
| 用例集 | `baseline` |
| 复用的 Skill | `crash-recovery-step-resume` |
| 生成时间 | 2026-12-11T13:32:41+08:00 |
| git | `da0e1dc` |

## 被复用的技能

### `crash-recovery-step-resume` — crash-recovery-step-resume

- 描述：在进程被杀后重启时，先校验并复用上一次尝试已落盘的产物，避免重复步骤和重复副作用。
- 来源：case=`crash-recovery` step=`compose_report` attempts=- thread=`tf-task_01M9HQQH1C82P8XZ7ZFS81F00F-r1`
- 文件：`skills/crash-recovery-step-resume/SKILL.md`

## 逐用例对比

| case | 结果 无/有 | tokens 无 | tokens 有 | Δtokens | Δ% | turns 无 | turns 有 | Δturns |
|---|---|---|---|---|---|---|---|---|
| `crash-recovery` | PASS/PASS | 67358 | 56301 | -11057 | -16.4% | 3 | 3 | +0 |
| `failure-path` | PASS/PASS | 29384 | 15123 | -14261 | -48.5% | 4 | 4 | +0 |
| `single-step` | PASS/PASS | 11951 | 29823 | +17872 | +149.5% | 1 | 1 | +0 |
| `two-step` | PASS/PASS | 96444 | 32137 | -64307 | -66.7% | 2 | 2 | +0 |
| **合计** | 100%/100% | 205137 | 133384 | -71753 | -35.0% | 10 | 10 | +0 |

## 判定

**IMPROVED: fewer tokens and no more turns**

备注：

- pre-existing skills stashed to C:\Users\Username\Documents\deepseek-harness\default-workspace\taskforge\.tmp\skills-stash\20261211T132935-ab
- reused pre-existing skill 'crash-recovery-step-resume'; no distillation this round

## 读数须知

- 数字来自 `event` 主链折叠（`collect_metrics`），不是估算；每个用例的 ledger 在 `.state\evolve-run2\evolve-20261211T132935/` 下，可逐条核对。
- baseline 跑在技能目录为空的工作区；with-skill 跑在重新装入同一份 Skill 之后（本轮不重新蒸馏）。两轮唯一变量仍是这份技能的在场，因此适合复测噪声。
- 技能生效路径：上游 skills 中间件把 `skills/<slug>/SKILL.md` 注入系统提示，Agent 的行为变化才会体现在 turns / tokens 上。

> 真实模型的随机性意味着单次 A/B 有噪声；结论以 tokens 与 turns 的方向一致为准，必要时多跑几轮取中位数。
