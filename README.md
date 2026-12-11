# TaskForge

> 面向长周期复杂任务的自进化 AI Agent Harness 与 Multi-Agent Runtime
>
> 构建在 [Octop Harness](https://github.com/TencentCloud/octop-harness) 之上，**零侵入**：不 fork、不 patch、不向上游提 PR。

**阶段一已完成：TaskRun Manager（长周期任务管理与可靠执行）**
—— 用户提交多步骤任务 → 自动拆解成 plan → 逐步执行并落盘状态 → 进程被 `SIGKILL` 后重启自动续跑，已完成的工作不重跑。

---

## 1. 一句话定位

| | 负责什么 |
|---|---|
| **Octop Harness**（上游，不动） | 一次会话怎么跑完：Agent Runtime、Memory、MCP、工具、中间件链、**thread 级 LangGraph checkpoint**、子 Agent、Skill 加载 |
| **TaskForge**（本仓库） | 一个**任务**怎么活下来、怎么变强、怎么被证明：任务生命周期、崩溃恢复、经验演化、系统评测 |

上游的持久化粒度是 *thread*：它能把一个会话回滚到断点。它**没有** task 这个概念——没有"哪些任务还没跑完、该由谁重新拉起"的扫描循环，也没有"这个任务的第 3 步失败了要不要重试第 4 步"的决策。那个缺失的循环，就是 TaskForge 的立身之本。

## 2. 快速开始

```bash
# 只需标准库，Python 3.12+（本仓库在 3.13.5 上验证）
python -m taskforge.cli run --crash-on compose_report   # 第一次：跑到 step 2 故意 SIGKILL 自杀
python -m taskforge.cli run                            # 第二次：自动续跑
python -m taskforge.cli status                         # 看完整账本：task/run/steps/attempts/checkpoint 链/事件流
python -m taskforge.cli probe                          # 若已装上游：打印实际 API 签名，确认适配器能绑定
python -m taskforge.cli probe --call                   # 真发一次请求，打印返回对象结构（排查 tokens/duration 恒 0）

# 阶段二：评测基线（走与生产完全相同的提交入口）
python -m taskforge.cli eval --suite baseline --runtime simulated --name baseline-simulated
#   -> reports/baseline-simulated.md/.json：4 个用例（单步 / 两步 / 崩溃恢复 / 失败路径）

# 真实上游（需要 API Key；octop-harness 已装，或自带 agent 工厂）
$env:TASKFORGE_AGENT_FACTORY="my_agent:build_agent"   # 可选：你已能成功构建的 HarnessAgent
python -m taskforge.cli eval --suite baseline --runtime octop --model <model-id> --name baseline-octop

python demo/two_phase_crash.py                         # 端到端演示（开进程、真 kill、真重启、逐条断言）

# 演示看板：把 reports/*.json + 账本折叠成一个自包含 HTML（只读、零依赖）
python -m taskforge.cli dashboard --reports reports --db .state/taskforge.db --open

python -m unittest discover -t . -s tests -v           # 51 个测试
```

`demo/two_phase_crash.py` 的真实输出（截取）：

```
阶段 1 · 第一次运行：执行到 step 2 时被 SIGKILL
  │ [worker] step=collect_data succeeded checkpoint=ckpt-c67405fee931 duration=1ms
  │ [worker] dispatch step=compose_report attempt=1 thread=tf-task_...-r1
  │ [crash] hard-killing self (exit=137) — simulating SIGKILL
  ✅ 进程以 137 退出（= SIGKILL，128+9）

阶段 2 · 不做任何清理，直接看数据库留下了什么
  ✅ task 仍是 running（没人替它收尾）
  ✅ step1 collect_data 已 succeeded
  ✅ step2 compose_report 卡在 running
  ✅ 存在 1 条状态为 running 的脏 attempt
  ✅ 残留半成品 report.md.partial（side effect 不可回滚）

阶段 3 · 重新启动 worker：boot() 先自我修复，再续跑
  │ [worker] boot: recovered 1 run(s), 1 interrupted attempt(s), re-queued 1 step(s): ['compose_report']
  │ [worker] dispatch step=compose_report attempt=2 thread=tf-task_...-r1 (resumed from ckpt-c67405fee931)

阶段 4 · 校验：恢复的正确性
  ✅ step1 只被派发过 1 次（已完成的工作没被重跑）
  ✅ step2 被派发过 2 次（第 1 次中断 + 第 2 次成功）
  ✅ compose_report 的 attempt 轨迹 = interrupted → succeeded
  ✅ collect_data 的 side effect 只执行了 1 次
✅ 全部断言通过
```

## 3. 目录结构

```
taskforge/
├── taskforge/
│   ├── core/                 # 无业务逻辑，只有账本
│   │   ├── schema.sql        #   5 张表：task / task_run / step / attempt / event
│   │   ├── db.py             #   连接、WAL、synchronous=FULL、BEGIN IMMEDIATE
│   │   ├── state.py          #   4 台状态机，非法跃迁直接抛异常
│   │   ├── ledger.py         #   唯一允许写状态的类；每次写状态都在同一事务里写事件
│   │   ├── ids.py            #   时间有序 ID
│   │   └── crash.py          #   SIGKILL 等价物（TerminateProcess，不跑 finally）
│   ├── adapters/             # 运行时适配层
│   │   ├── base.py           #   AgentRuntime 协议：execute(StepRequest) -> StepResult
│   │   ├── octop.py          #   ★ 全仓库唯一 import octop_harness 的文件
│   │   └── simulated.py      #   离线确定性运行时（演示/测试用，模拟 thread + checkpoint）
│   ├── modules/
│   │   ├── taskrun/          #   阶段一：plan 数据结构（planner.py）
│   │   ├── eval/             #   阶段二：benchmark 运行器 + 指标 + 报告
│   │   │   ├── cases.py      #     用例 = plan + 期望终态 + 可选故障注入（崩溃/失败）
│   │   │   ├── runner.py     #     与生产同一入口：每个用例都走 Worker.submit -> drive
│   │   │   ├── case_runner.py#     崩溃用例的"阶段 1"子进程（真 SIGKILL，不是模拟）
│   │   │   ├── runtime.py    #     simulated / octop 选择 + CrashRuntime 故障包装
│   │   │   ├── metrics.py    #     只从 event 主链折叠出指标，可从 event_id=0 复现
│   │   │   └── report.py     #     固定列的 Markdown baseline（两次运行可直接 diff）
│   │   └── evolution/        #   阶段三：经验蒸馏、注册、路由、门禁、A/B
│   │       ├── extractor.py  #     只读事件主链，折叠 trace 并摘要
│   │       ├── distill.py    #     trace -> SKILL.md（离线模板 / 真机 Agent）
│   │       ├── registry.py   #     install / attic 回滚 / stash
│   │       ├── router.py     #     按任务形态注入（shape 默认）
│   │       ├── gate.py       #     EVAL.json 三判据安装期门禁
│   │       ├── ab.py         #     baseline -> 学习 -> 门禁 -> with-skill -> 判定
│   │       └── report.py     #     evolution-diff.md
│   ├── worker.py             # boot(恢复) -> submit(落计划) -> drive(claim/dispatch/close)
│   ├── dashboard.py          # 只读静态看板：reports/*.json + 账本 -> 单文件 HTML
│   └── cli.py                # run / status / eval / evolve / dashboard / probe
├── demo/two_phase_crash.py   # 真进程 + 真 SIGKILL 的端到端演示
├── reports/                  # 生成的 baseline / A-B 报告（可提交、可 diff）
└── tests/                    # 状态机 + 恢复 + 评测 + 进化闭环 + 看板
```

## 4. 统一事件主链（The Single Spine）

**问题**：三大模块如果各写各的表，等于三套真相。Skill Evolution 看到的"任务成功"和 Evaluation 算出来的"任务成功率"会不一致，演化就失去了基线。

**做法**：只有一条事件链，所有状态变更与事件**在同一事务内**写入：

```
Ledger.create_task / start_run / set_plan / claim_next_step / finish_attempt / finalize_run
        │
        ├── UPDATE task | task_run | step | attempt      ← 投影：给读路径用，O(1)
        └── INSERT INTO event(...)                       ← 事实：给消费者用，append-only
                          ↑
              同一个 BEGIN IMMEDIATE ... COMMIT 里
```

结论直接可推：**你看到的事件所描述的状态，一定已经落盘了**。进程在 `COMMIT` 之前死，投影和事件一起消失（读者只会看到"这一步还在 running"）；`COMMIT` 之后死，两者一起在。不存在"事件说有、状态没有"的裂缝。

事件表长这样（`core/schema.sql`）：`event_id`（自增，天然全序）、`ts`、`type`、`task_id`/`run_id`/`step_id`/`attempt_id`（四层定位）、`payload`（JSON）。`consumer_cursor` 表记录每个消费者读到哪一条，因此 Skill Evolution 和 Evaluation 可以**离线、按自己的节奏、可重放地**消费，不影响 worker 的写入路径。

一次两阶段任务的完整事件序列（来自 demo，event_id 1–23）：

```
1  task.created           7  run.started          13 attempt.started(resumed=false)
2  run.created            8  step.started         14 attempt.interrupted   ← 崩溃在这里
3  task.running           9  attempt.started      15 step.requeued(next_attempt=2)
4  step.planned           10 attempt.succeeded    16 run.interrupted
5  step.planned           11 step.succeeded       17 run.resumed
6  run.planned            12 step.started         18 attempt.started(resumed=true)
                          19 …                   22 run.succeeded
                          20 attempt.succeeded    23 task.succeeded
                          21 step.succeeded
```

**为什么这对阶段二/三至关重要**：`attempt.interrupted` → `step.requeued` → `attempt.started(resumed=true)` 这条链，正是阶段二的 Evaluation 计算"恢复成功率""平均重试次数"的数据源；而 `step.succeeded` 里带 `duration_ms` / `tokens`，就是 Skill 排序与 Benchmark 的原始特征。阶段三的经验与阶段二的数字**都不允许**写任何状态表——它们只读这条链，然后产出 SKILL.md 和评测报告。这条规矩写进了模块的 docstring 里。

## 5. task_id 如何映射到 checkpoint_id

四层，逐层推导，**不保存任何"应该由上游持有"的会话状态**：

```
task          task_id            用户意图，跨 run 存活
  └─ task_run  run_id            一次执行尝试；一个 run 独占一个 thread
       └─ thread_id              = "tf-" + task_id + "-r" + run.attempt_no   ← 推导，不存
            └─ checkpoint_id     上游 LangGraph 的快照令牌，由 attempt 记录
```

1. **`thread_id` 是推导出来的，不是记住的**（`core/ledger.py::thread_id_for`）。崩溃后 worker 从账本读出 `task_id` 和 `run.attempt_no`，就地重算出同一个 `tf-task_xxx-r1`，用它去挂上游的 checkpoint 命名空间。因此不存在"thread id 存在哪、丢了怎么办"这类问题——它不属于任何进程的私有状态。
2. **一个 run 一个 thread**。任务失败要重跑，就开 `attempt_no=2` 的新 run、新 thread，旧 run 的 checkpoint 链原样保留（审计用）。
3. **checkpoint 是可观测证据，不是控制信号**。`attempt` 表同时记 `checkpoint_in`（这次续跑是从哪个快照接上的）和 `checkpoint_out`（这次跑完产生了哪个快照）；`task_run.checkpoint_id` 只做"最新快照"的便捷指针。
4. **续跑 = 重挂 thread + 派发未完成的 step**。上游负责"会话回到断点"，TaskForge 负责"决定还有哪一步没做完"。二者职责严格分开：我们不序列化 LangGraph state，也不自己造断点。

`python -m taskforge.cli status` 会把这条链原样打印成表格：

```
checkpoint chain  task_id -> run_id -> thread_id -> checkpoint_id
run  thread_id                              step            attempt  attempt_status  ckpt_in            ckpt_out
1    tf-task_01M9…-r1                       collect_data    1        succeeded                           ckpt-c67405fee931
1    tf-task_01M9…-r1                       compose_report  1        interrupted
1    tf-task_01M9…-r1                       compose_report  2        succeeded       ckpt-c67405fee931   ckpt-8da4c5c8ae2c
```

## 6. 崩溃语义（诚实版）

**没有 exactly-once。** 任何在"进程"与"外部世界"之间做协调的系统都做不到。TaskForge 提供的是 **at-least-once 派发 + 明确记录的 attempt 号**，并把幂等责任放在正确的层：

| 崩溃窗口 | 数据库里留下什么 | 恢复动作 | 副作用后果 |
|---|---|---|---|
| COMMIT 之前 | 什么都没有；step 仍是 ready | 重新派发，attempt_no 不变 | 无（副作用还没发生） |
| 派发后、副作用前 | attempt=running | 标记 interrupted → requeue → attempt_no+1 | 无 |
| 副作用后、COMMIT 前 | attempt=running（脏） | 同上 | **副作用可能发生两次** |

第三行就是 demo 里留下 `report.md.partial` 的场景。我们的对策不是假装消灭它，而是：

* 每一步都拿到 `StepRequest.idempotency_key = "{step_id}:{attempt_no}"`，有副作用的外部调用（发邮件、下单、写外部系统）应当用它去重；
* 账本保留完整的 attempt 轨迹，重复执行的痕迹可见、可审计（`attempts` 表 + `attempt.interrupted` 事件）；
* 文件类产物使用"临时文件 + 原子 rename"（`adapters/simulated.py::_save_thread` 就是这么做的），让"半成品"永远不冒充成品。

## 7. 三个不变量（改代码前请先读这一节）

1. **状态表只能由 `Ledger` 写，且必须成对写事件。** 绕过 `_emit` 的写入会让事件链说谎，阶段二的经验和阶段三的数字就全部失真。
2. **单个 attempt 只能被关闭一次。** `finish_attempt` 检查 `attempt` 的当前状态并走状态机，重复关闭会抛 `IllegalTransition`。
3. **单写者假设**（当前阶段）。`recover()` 把"所有 open attempt"都当成"上一个死掉的进程留下的"，这在单进程下永远成立。加第二个 worker 时，这里必须换成 lease：`attempt` 加 `lease_owner` + `lease_expires_at`，只回收过期租约。改动只涉及 `recover()` 一个函数，其余不变——这也是当初选"单 worker 起步"却没把假设埋进各处的收益。

## 8. 零侵入：与上游的唯一接触面

```
adapters/octop.py  ← 整个仓库唯一 import octop_harness 的地方
```

其余 3000 行只认识 `AgentRuntime` 协议（`execute` / `checkpoint_of`）。接真实上游只要三行：

```python
from taskforge.adapters.octop import OctopRuntime
runtime = OctopRuntime(agent=my_configured_harness_agent)   # 或 agent_factory=lambda: build_agent()
worker  = Worker(ledger, runtime)
```

我们没有硬编码上游 `call()` 的签名。原因：`HarnessAgent.call` 在 v0.9 → v1.0 之间变过形，硬编码要么在下次升级时炸，要么逼我们永久钉版本。`OctopRuntime` 改用 `inspect.signature` 在运行时判定 `thread_id` 关键字是否被接受，`python -m taskforge.cli probe` 会把装好的版本和真实签名打出来——**绑定失败在一条命令内暴露，而不是凌晨三点的堆栈**。

**同步的账本，异步的 Agent。** 上游 `HarnessAgent.call` 是协程。一个未被 await 的协程是真值——它会让每一步都"成功"：耗时 0ms、tokens 0、checkpoint 空，而事件主链会把这段虚构原样记下来。所以适配器里有一层 `_AsyncBridge`：一条守护线程上跑一个事件循环，worker 侧用 `run_coroutine_threadsafe(...).result()` 阻塞等待。结果是 TaskForge 保持同步（账本不该"为了异步而异步"），上游保持它自己的异步世界，且**多次派发复用同一个事件循环**（连接池与客户端不会被每次重建）。

由此有一条看门狗式判据：**任何一次真实模型调用，`tokens` 与 `duration_ms` 都必须大于 0**。它们恒为 0 时，第一个该怀疑的不是模型，而是适配器没有等到结果。

**token 的出处只有一个：最后一条 AI 消息。** 上游默认协议返回的是 LangGraph 的图状态 `{"messages": [...]}`，其中状态级 `usage` 字段恒为 0；真实用量挂在 `AIMessage.usage_metadata`（或 `response_metadata["token_usage"]`）上。适配器因此先逆序找最后一条带非零用量的 assistant 消息，找不到才回退到状态级 usage。同一条规则也决定了 `output.text`：取最后一条 assistant 消息的 content，而不是把整个状态字典序列化成字符串。若上游某次发布又换了形状，`python -m taskforge.cli probe --call` 会真发一次请求，并把返回对象的字段树打印出来。

**skill 根目录由适配器补齐。** 上游 skills 中间件对每个不存在的根目录告警一次，而新工作区里 `skills/` 与 `_builtin_skills/` 都还不存在。适配器在首次解析 Agent 时按 `agent.config.workspace_dir` 建好这两个空目录；内容仍归上游（`_builtin_skills/` 会在 init 时被同步），TaskForge 不往里写任何东西。仓库只提交 `skills/.gitkeep`，`_builtin_skills/` 是运行期目录，已 gitignore。

已有的能力一律不重造：模型、工具、MCP、memory、子 Agent、checkpoint 都留在上游。TaskForge 只补三样上游确实没有的东西。

## 9. 为什么不直接用 Temporal / Prefect / Celery

它们的抽象单位是"工作流节点"，TaskForge 的单位是"一个 Agent 任务在一次会话里的执行"，而且必须与上游的 **thread checkpoint** 对齐。引入它们意味着把执行语义外包给第二个调度器，恢复时还要在"Temporal 的重试"和"LangGraph 的 checkpoint"之间对账——这正是零侵入原则要避免的双重真相。

现阶段要的语义其实很窄：单机、单 worker、可恢复、可审计。SQLite + 一张事件表就够，而且**语义边界是我们自己定义的**（见第 6、7 节）。将来若需要分布式执行，替换的是 `worker.py` 这一个文件（把 `claim_next_step` 换成带租约的版本），账本语义和事件链不用动——消费者不受影响。

## 10. 阶段二：Evaluation Engine（薄版，已实现）

**顺序是刻意的：先有度量，再加能力。** 没有 baseline，"Skill Evolution 让 Agent 变强了"就是一句无法证伪的话。

三条设计约束，缺一条数字就不可信：

1. **用例是数据**（`cases.py`）：plan + 期望终态 + 可选故障注入。runner 不能"帮"用例通过，它只能提交用户也会提交的计划。
2. **与生产同一入口**：每个用例都调用 `Worker.submit` → `Worker.drive`，runner 不写任何账本行。
3. **指标只来自事件主链**：`collect_metrics()` 折叠 `event` 表；任意数字都能回到 `event_id` 逐条核对。（定义见下表与 `reports/baseline-simulated.md` 顶部。）

| 指标 | 定义 |
|---|---|
| `turns` | 一次派发 = 一条 `attempt.started`。**不是**模型消息数——上游一次调用内部循环几次，我们不去猜 |
| `retries` | 同一步的第二次及以后派发，来源只有崩溃或失败 |
| `tokens` | `attempt.succeeded` + `attempt.failed` 事件的 `tokens` 之和：真实计费，失败也计入 |
| `wall_ms` | 该任务首条事件到末条事件的时间差 |
| `recovery` | 仅对中途被 SIGKILL 的任务定义：`run.resumed` 出现 **且** 任务最终成功 **且** 没有任何 step 成功两次 |

**崩溃用例怎么做到"真的崩"**：`case_runner` 在子进程里把执行交给 `CrashRuntime`，在目标 step 的第一次派发**之前** `hard_kill()`；父进程随后重新打开同一个 SQLite 文件，`Worker.boot()` 恢复、再 `drive()` 跑完。所以 `attempt.interrupted` / `step.requeued` / `run.resumed` 都是真实发生的事件。若子进程没有以 137 退出，runner 直接判该用例失败——"假崩溃"得到的恢复率没有意义。

**失败注入在运行时边界，而不是在模拟器里**：`FailRuntime` 由 `build_runtime` 统一包住被测运行时，所以 failure-path 用例在 `--runtime octop` 下也是真的失败、真的重试、真的记 `attempt.failed`——"只有模拟器会失败"的用例证明不了生产行为。

**simulated 基线（4/4，恢复 1/1）**：`reports/baseline-simulated.md`

为什么 simulated 也值得发布：它验证的是**评测管道本身**——成功、失败、崩溃恢复三种记账都对。换成真模型时只改 `--runtime`，报告格式不变，两次报告可直接 diff。

**真实上游 baseline（待在本机执行）**：

```bash
python -m taskforge.cli eval --suite baseline --runtime octop --model <model-id> --name baseline-octop
```

`--runtime octop` 需要 `octop-harness` 已安装。若其默认构造方式与你手上的版本不符（上游各版本构造差异较大），用零侵入逃生门——把你**已经能成功构建**的 agent 交给 TaskForge：

```bash
$env:TASKFORGE_AGENT_FACTORY="my_module:build_agent"   # 返回配置好的 HarnessAgent
python -m taskforge.cli eval --suite baseline --runtime octop --name baseline-octop
```

TaskForge 只需要它的 `.call(prompt, thread_id=...)` 与 checkpoint 暴露；模型、Key、工具、memory 全归你。

## 11. 阶段三：Skill Evolution Engine（已实现）

一条闭环，每一步都可审计：

```
event 主链 ──► ExperienceExtractor ──► 蒸馏 ──► skills/<slug>/SKILL.md
                    ▲                              │
                    │                              ▼
              A/B 报告 ◄── 同一 suite 跑两遍 ◄── 上游 skills 中间件自动装载
```

**四个判断，决定了这条闭环可信与否：**

1. **baseline 必须真的没有技能。** 进化跑之前先把已有 Skill 整体 stash 到 `.tmp/skills-stash/`，跑完 baseline 再恢复——否则"without-skill"只是自我声明。
2. **只从 baseline 自己的账本里学。** 提取读的是刚才那轮 `case/ledger.db`，每条 Skill 的 frontmatter 都带 `metadata.taskforge.source_case/source_task/source_step/source_thread`，学到的经验永远能指回它来自哪次执行。
3. **一次进化只产出一条连贯的经验。** 多用例时选"重试最多"的用例作为课代表（`ab.py::_pick_lesson_case`），而不是把四个任务的过程糅进一份 Procedure。
4. **装进去、量一遍、不行就撤。** 同一 suite、同一工作区、只差一个 Skill 目录；判定 REGRESSED 时自动把新 Skill 移入 `.taskforge/attic/`，目录里留个尸体供人复查。

**产出物长这样**（`skills/<slug>/SKILL.md`，上游 `skills/` 根按约定自动发现，不需要任何注册表）：

```markdown
---
name: "Procedure: crash-recovery"
description: "Learned from 2 successful step(s) of crash-recovery."
metadata:
  taskforge:
    source_case: "crash-recovery"
    source_step: "compose_report"
---
## When to use
## Procedure
## Pitfalls
```

**跑法**（先模拟器验证管道，再用真模型取证）：

```bash
python -m taskforge.cli evolve --runtime simulated                    # 秒级，Δ 恒为 0
python -m taskforge.cli evolve --runtime octop --model <model-id>    # 真模型，看 tokens/turns 的真实变化
```

`--runtime octop` 时蒸馏交给真实 Agent（`AgentDistiller`，走 `OctopRuntime`，prompt 要求只返回 JSON）；`--runtime simulated` 用确定性的 `TemplateDistiller`，不需要 Key。

**复测噪声（同一份技能，不重新蒸馏）**：

```bash
python -m taskforge.cli evolve --runtime octop --model <model-id> \
  --reuse-skill crash-recovery-step-resume \
  --runs .state/evolve-run2 --reports reports --name ab-run2
```

`--reuse-skill <slug>` 跳过 extract→install，只把已有的 `skills/<slug>` 重新装回 with-skill 轮。这样对比的是"同一份技能"，模型噪声和技能质量不再混在一起；连跑 3 轮方向一致，才说明结论稳。每轮**务必换 `--runs` 目录**（ledger 不混用）；跑完 `git checkout -- skills` 清掉遗留技能再进下一轮。只想盯一个高方差用例时加 `--cases crash-recovery`（逗号分隔可多选），省掉无关用例的开销。

**为什么会有 `--route-skills`（真机 4 轮暴露的问题）**：4 轮的合计降幅是 -32.6% / -35.0% / +24.7% / -9.8%——机制有效，但单轮方差极大。更关键的是单步用例 `single-step`：它不需要任何"续跑"经验，却在其中 2 轮里 with-skill 多花 1.8 万 / 1.1 万 tokens（基线本身在 1.2 万–1.9 万波动，两者区间交叠，不能算铁证，但方向很可疑）。结论：**全局无差别注入会让无关任务"过度思考"**；硬门禁能拦"烂技能"，拦不住"好技能污染无关任务"。

所以注入按任务形态路由（`skills/` 内容不变，只在每次 dispatch 前后 staging，跑完工作区恢复原状）：

| 模式 | 规则 | 适用场景 |
|---|---|---|
| `shape` | 多步计划 / 已进入重试的计划注入；单步首试不注入 | **默认**（定点配对采样的胜者） |
| `off` | 对所有 dispatch 注入（上游默认行为） | 对照 / 复现原始实验 |
| `late` | 同一线程的第二次 dispatch 起注入（拿到续跑证据才注入） | 已用数据否决，仅留作对照 |
| `retry` | 仅 `attempt_no > 1` 注入 | 最保守；会漏掉 two-step 靠"续跑"获得的收益 |

```bash
python -m taskforge.cli evolve --runtime octop --model <model-id> \
  --reuse-skill crash-recovery-step-resume \
  --runs .state/evolve-route1 --name route-run1
```

`--route-skills` 默认已是 `shape`；要复现上游默认注入行为用 `--route-skills off`。

报告多一行 `| 技能注入 | 多步/重试任务（shape 路由） |`，JSON 里有 `route` 段（逐 dispatch 的 staged 技能），可以审计"哪一步真的看到了技能"。路由只改变 with-skill 轮"谁看到 skills/"，对比逻辑一行未动——它是控制变量，不是收益来源。

**shape vs late 定点配对采样（`--cases crash-recovery`，报告 `reports/cr-shape*.md` / `reports/cr-late*.md`）**：

| 模式 | 轮次 | Δtokens（crash-recovery） | 中位数 |
|---|---|---|---|
| `shape` | 5 | -120 / -38,085 / -1,523 / -40,167 / -14,361 | **-14,361**（5/5 为负） |
| `late` | 3 | +1,580 / -43,937 / +5,688 | **+1,580**（2 正 1 负） |

结论：**保留 shape，放弃 late，shape 设为默认**。late 在第一步不注入，反而丢掉了 `collect_data` 里"技能提供了取数捷径"的那部分收益；此前 route-run3 的 +38.5k 暴涨经配对采样证实是**模型随机性**（同一用例的 baseline 本身就到过 100k 量级），不是注入导致。单步用例在 shape 下不注入，其 ±5k–8.5k 的 Δ 就是纯底噪（route 三轮实测），不再算作"技能污染"。要看单例分布时用 `--cases` 定点重采样（如 `--cases crash-recovery` 跑 5 轮/arm），不要用整轮合计下结论。

**安装期门禁（硬门禁，默认开启）**：一个技能在进入 with-skill 轮之前，必须先在**它自己的来源用例**上跑赢门禁——否则直接进 `.taskforge/attic`，根本不给它污染 A/B 的机会。门禁契约是技能目录里的 sidecar：

```json
// skills/<slug>/EVAL.json
{"case": "crash-recovery", "expect": "succeeded", "samples": 1, "max_token_ratio": 1.10, "max_turns_ratio": 1.0}
```

判定三条，任一不满足即拒：结果 ≠ `expect`；`turns` 超过基线 × `max_turns_ratio`；`tokens` 超过基线 × `max_token_ratio`（默认 1.10，给模型噪声留 10% 余量）。基线就是本轮 baseline 已产出的同用例度量，**门禁不额外跑对照**，成本只多一次该用例；被拒的技能连同 `EVAL.json` 一起进 attic，报告里记 `gate REJECTED` 与具体原因，全部被拒时 with-skill 轮不跑、判定为 `NEUTRAL: gate rejected the learned skill`。

为什么放在**安装期**而不是注入期：一个 eval 用例就是一次完整 dispatch（数万 tokens），每次 dispatch 都跑门禁会把"省 token"的技能变成"翻倍成本"。放在安装期则每个候选只付一次，契约同时留档为 `EVAL.json`（不上 `SKILL.md` frontmatter，避免上游 loader 解析风险）。默认 1.10 / 1.0 这两个比率可用 `--gate-token-ratio` / `--gate-turns-ratio` 收紧；`reports/gate-demo.md` 是一份被拒示例（`demo/gate_rejection.py` 用真实 `evaluate_gate` 与真实报告 writer 生成，数值为固定的演示值，不消耗模型 token）。`--no-gate` 保留逃生门（直通 A/B，不写契约）；`--reuse-skill` 模式跳过门禁（技能已被接受过）。报告新增 `| 门禁 | ... |` 行与「安装期门禁（EVAL.json）」小节。

**报告** `reports/evolution-diff.md` 包含：学到了什么（含来源）、逐用例 tokens/turns 的 无→有 对比与 Δ、合计、判定、读数须知。判定以 **tokens 为主、turns 为辅**：TOKENS 降且 turns 不增才叫 IMPROVED。

**诚实性声明（报告里会原样出现）**：simulated 是确定性的，加载 Skill 不会改变它的输出，所以 Δ 恒为 0——这只证明流水线能跑通，**不能**证明技能有效。要证明效果，必须 `--runtime octop`；单次 A/B 有模型噪声，方向一致才下结论。

## 12. 演示看板（只读静态页）

`python -m taskforge.cli dashboard` 把 `reports/*.json` 与（可选）账本折叠成一个自包含 HTML 文件，不启服务、不装依赖：

* **A/B 报告卡**：判定徽章（IMPROVED/REGRESSED/NEUTRAL）、合计 Δ tokens/Δ%、逐用例 CSS 条形对比（baseline 灰、evolved 绿=降、红=涨）、turns 变化；
* **安装期门禁**：被拒技能、slug、`headline` 与逐条拒绝原因（直接读报告里的 `gate` 数组）；
* **路由**：`route.events` 里每次命中的 case/step/attempt/staged 技能；
* **任务表**：账本只读打开（`mode=ro`），展示 task 状态、steps 完成度、attempts、最近更新时间；
* **技能区**：`skills/<slug>/SKILL.md` 的 frontmatter 摘要与 `attic/` 计数。

```bash
python -m taskforge.cli dashboard --reports reports --db .state/taskforge.db --out reports/dashboard.html --open
```

边界：**只读视图**。不写账本、不触发运行；判定与门禁原因直接来自报告 JSON，不会和 `evolution-diff.md` 打架。`--db` 可省略（只渲染报告）；账本不存在时页面降级提示而不是报错。生成的 `reports/dashboard.html` 不进版本库，按当期数据重新生成即可。

## 13. 已知缺口（明确不做，避免误读）

* **真实上游 baseline 已产出**（真机 4/4，见 `reports/baseline-octop-*.md`）；安装 `octop-harness` 依赖网络，`--agent-factory` 逃生门保留。
* 计划是手写的（`two_phase_report_plan`），LLM 自动拆解在后续阶段；planner 返回类型 `PlanSpec` 已固定，替换不改下游。
* 没有并行步骤调度（依赖是"全部成功才放行"，顺序执行）。
* 没有取消/暂停的用户入口（状态机里的 `cancelled` 已预留）。
* 评测目前 4 个用例、单次运行：没有多次重复的方差；A/B 已实现（第 11 节），`--reuse-skill` 可把同一份技能复测多轮，真机结论以多轮方向为准。
* 技能注入路由（`--route-skills`）只按"计划步数 / 派发顺序 / 是否重试"判断，不做语义分类；`late` 已被定点采样否决，保留为对照；frontmatter 触发条件或轻量分类器是后续增强。
* 门禁（`EVAL.json`）每个技能只跑来源用例 1 次（`samples: 1`），不做多采样统计；语义级"这条经验是否适用于当前任务"仍靠路由/后续分类器，不靠门禁。
* 单写者假设（见第 7 节），不含分布式锁。
