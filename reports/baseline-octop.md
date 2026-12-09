# TaskForge Evaluation Baseline

- 生成时间：`2026-12-10T00:03:44+08:00`
- 运行时：`octop:deepseek-chat`   模型：`deepseek-chat`   套件：`baseline`
- Python `3.12.16`   平台 `Windows 11`   commit `40adb51`   taskforge `0.1.0`

所有指标由 `taskforge.modules.eval.metrics.collect_metrics()` 折叠事件主链得到；每行下方的折叠区给出该用例的事件类型计数，可据此回到 `event` 表逐条核对。

## 指标定义

| 指标 | 定义（全部来自事件主链，可从 `event_id=0` 重放复现） |
|---|---|
| `turns` | 一步一次派发 = 一条 `attempt.started`。不是模型消息数：上游一次调用内部循环几次我们不去猜 |
| `retries` | 同一步的第二次及以后的派发，来源只有崩溃或失败 |
| `tokens` | `attempt.succeeded` + `attempt.failed` 事件的 `tokens` 之和，即真实计费，失败也计入 |
| `wall_ms` | 该任务首条事件到末条事件的时间差 |
| `recovery` | 仅对中途被 SIGKILL 的任务定义：run 被 resumed **且** 任务成功 **且** 没有任何 step 成功两次 |

## 用例结果

| case | expect | got | pass | turns | retries | tokens | wall_ms | recovery |
|---|---|---|---|---|---|---|---|---|
| single-step | succeeded | succeeded | PASS | 1 | 0 | 19967 | 20156 | - |
| two-step | succeeded | succeeded | PASS | 2 | 0 | 42676 | 41601 | - |
| crash-recovery | succeeded | succeeded | PASS | 3 | 1 | 72027 | 82430 | yes |
| failure-path | failed | failed | PASS | 4 | 2 | 19214 | 8287 | - |

## 汇总

| cases | success_rate | avg_turns | avg_tokens | avg_wall_ms | retries | tokens_total | recovery_rate |
|---|---|---|---|---|---|---|---|
| 4 | 100.00% | 2.5 | 38471.0 | 38118.5 | 3 | 153884 | 100.00% (1/1) |

## 逐用例事件摘要

<details><summary><code>single-step</code></summary>

task=`task_01M9DRK3TBAXE9HV7QXVABBQ9M`  事件区间 `1..12`  `task.created`×1, `run.created`×1, `task.running`×1, `step.planned`×1, `run.planned`×1, `run.started`×1, `step.started`×1, `attempt.started`×1, `attempt.succeeded`×1, `step.succeeded`×1, `run.succeeded`×1, `task.succeeded`×1

</details>

<details><summary><code>two-step</code></summary>

task=`task_01M9DRKQGZMY6165PZ0Z2PGNNX`  事件区间 `1..17`  `step.planned`×2, `step.started`×2, `attempt.started`×2, `attempt.succeeded`×2, `step.succeeded`×2, `task.created`×1, `run.created`×1, `task.running`×1, `run.planned`×1, `run.started`×1, `run.succeeded`×1, `task.succeeded`×1

</details>

<details><summary><code>crash-recovery</code></summary>

task=`task_01M9DRN0BV3T175ZSHNHC10896`  事件区间 `1..23`  `step.started`×3, `attempt.started`×3, `step.planned`×2, `attempt.succeeded`×2, `step.succeeded`×2, `task.created`×1, `run.created`×1, `task.running`×1, `run.planned`×1, `run.started`×1, `attempt.interrupted`×1, `step.requeued`×1, `run.interrupted`×1, `run.resumed`×1, `run.succeeded`×1, `task.succeeded`×1

</details>

<details><summary><code>failure-path</code></summary>

task=`task_01M9DRQGWK34BRWC7HG36Y7D0D`  事件区间 `1..25`  `step.started`×4, `attempt.started`×4, `attempt.failed`×3, `step.planned`×2, `step.retry_scheduled`×2, `task.created`×1, `run.created`×1, `task.running`×1, `run.planned`×1, `run.started`×1, `attempt.succeeded`×1, `step.succeeded`×1, `step.failed`×1, `run.failed`×1, `task.failed`×1  
**error**: `RuntimeError: injected failure of step 'compose_report' on attempt 1`

</details>

## 结论

- 通过 4/4（100%）。
- 崩溃恢复 1/1（100%）：判定要求 `run.resumed` 出现、任务最终成功、且没有任何 step 成功两次。
- 平均 2.5 turn / 38471.0 token / 38118.5 ms 每个任务，共 3 次重试。
