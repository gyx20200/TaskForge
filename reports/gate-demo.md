# 进化对比报告（with-skill vs without-skill）

| 项目 | 值 |
|---|---|
| 运行时 | `simulated` |
| 模型 | `-` |
| 用例集 | `baseline` |
| 技能注入 | 多步/重试任务（shape 路由） |
| 门禁 | 拒绝 1/1：`crash-recovery-compose-report` turns 4 > 基线 3×1；tokens 47860 = 基线 40120 的 1.19× > 1.1× |
| 生成的 Skill | `crash-recovery-compose-report` |
| 生成时间 | 2026-12-11T16:00:18+08:00 |
| git | `d500a95` |

## 学到了什么

### `crash-recovery-compose-report` — crash-recovery-compose-report

- 描述：Resume a crashed multi-step task and compose the final report in one pass.
- 来源：case=`-` step=`-` attempts=- thread=`-`
- 文件：`skills/crash-recovery-compose-report/SKILL.md`

## 安装期门禁（EVAL.json）

| skill | 门禁用例 | 结果 | tokens 基线→门禁 |
|---|---|---|---|
| `crash-recovery-compose-report` | `crash-recovery` | REJECTED | 40120→47860 |
- `crash-recovery-compose-report`：turns 4 > 基线 3×1；tokens 47860 = 基线 40120 的 1.19× > 1.1×

## 逐用例对比

| case | 结果 无/有 | tokens 无 | tokens 有 | Δtokens | Δ% | turns 无 | turns 有 | Δturns |
|---|---|---|---|---|---|---|---|---|
| `crash-recovery` | PASS/PASS | 40120 | 40120 | +0 | +0.0% | 3 | 3 | +0 |
| `failure-path` | PASS/PASS | 12300 | 12300 | +0 | +0.0% | 4 | 4 | +0 |
| `single-step` | PASS/PASS | 8900 | 8900 | +0 | +0.0% | 1 | 1 | +0 |
| `two-step` | PASS/PASS | 23450 | 23450 | +0 | +0.0% | 2 | 2 | +0 |
| **合计** | 100%/100% | 84770 | 84770 | +0 | +0.0% | 10 | 10 | +0 |

## 判定

**NEUTRAL: gate rejected the learned skill (with-skill arm not run)**

备注：

- gate REJECTED（turns 4 > 基线 3×1；tokens 47860 = 基线 40120 的 1.19× > 1.1×） for crash-recovery-compose-report
- gate rejected crash-recovery-compose-report; moved to C:\Users\Username\Documents\deepseek-harness\default-workspace\taskforge\.tmp\gate-demo\.taskforge\attic\crash-recovery-compose-report-20261211T160018
- no candidate skill survived the gate; the with-skill arm was not run
- demo fixture: metrics are fixed demo values; verdict and reasons come from the real evaluate_gate contract (1.10x tokens / 1.0x turns)

## 读数须知

- 数字来自 `event` 主链折叠（`collect_metrics`），不是估算；每个用例的 ledger 在 `-/` 下，可逐条核对。
- baseline 跑在技能目录为空的工作区；with-skill 跑在装入新 Skill 之后。两轮唯一变量就是技能。
- 技能注入按任务形态路由：`single-step` 这类首试即成功的单步任务在**技能目录为空**的工作区里运行，其 Δtokens 应≈0；只有需要续跑/重试的尝试才看得到技能文本。因此收益应集中在多步用例上，而单步用例不再承担技能文本税。
- 技能生效路径：上游 skills 中间件把 `skills/<slug>/SKILL.md` 注入系统提示，Agent 的行为变化才会体现在 turns / tokens 上。

> **注意：本次 A/B 跑在 `simulated` 运行时上。** 模拟器是确定性的，加载 Skill 不会改变它的输出，所以 Δ 恒为 0——这证明的是流水线能跑通，**不是**技能无效。要看到真实效果：`--runtime octop --model <model>`。
