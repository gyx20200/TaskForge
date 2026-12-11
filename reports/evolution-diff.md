# 进化对比报告（with-skill vs without-skill）

| 项目 | 值 |
|---|---|
| 运行时 | `octop:default-model` |
| 模型 | `-` |
| 用例集 | `baseline` |
| 生成的 Skill | `crash-recovery-step-resume` |
| 生成时间 | 2026-12-11T13:05:39+08:00 |
| git | `12e4214` |

## 学到了什么

### `crash-recovery-step-resume` — Crash-Recovery Step Resume

- 描述：在进程被杀后重启时，先校验并复用上一次尝试已落盘的产物，避免重复步骤和重复副作用。
- 来源：case=`crash-recovery` step=`compose_report` attempts=2 thread=`tf-task_01M9HQQH1C82P8XZ7ZFS81F00F-r1`
- 文件：`skills/crash-recovery-step-resume/SKILL.md`

## 逐用例对比

| case | 结果 无/有 | tokens 无 | tokens 有 | Δtokens | Δ% | turns 无 | turns 有 | Δturns |
|---|---|---|---|---|---|---|---|---|
| `crash-recovery` | PASS/PASS | 63520 | 33608 | -29912 | -47.1% | 3 | 3 | +0 |
| `failure-path` | PASS/PASS | 27585 | 29520 | +1935 | +7.0% | 4 | 4 | +0 |
| `single-step` | PASS/PASS | 19426 | 19203 | -223 | -1.1% | 1 | 1 | +0 |
| `two-step` | PASS/PASS | 57064 | 30690 | -26374 | -46.2% | 2 | 2 | +0 |
| **合计** | 100%/100% | 167595 | 113021 | -54574 | -32.6% | 10 | 10 | +0 |

## 判定

**IMPROVED: fewer tokens and no more turns**

备注：

- pre-existing skills stashed to C:\Users\Username\Documents\deepseek-harness\default-workspace\taskforge\.tmp\skills-stash\20261211T130222-ab

## 读数须知

- 数字来自 `event` 主链折叠（`collect_metrics`），不是估算；每个用例的 ledger 在 `.state\evolve\evolve-20261211T130222/` 下，可逐条核对。
- baseline 跑在技能目录为空的工作区；with-skill 跑在装入新 Skill 之后。两轮唯一变量就是技能。
- 技能生效路径：上游 skills 中间件把 `skills/<slug>/SKILL.md` 注入系统提示，Agent 的行为变化才会体现在 turns / tokens 上。

> 真实模型的随机性意味着单次 A/B 有噪声；结论以 tokens 与 turns 的方向一致为准，必要时多跑几轮取中位数。
