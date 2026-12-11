# 阶段三最终状态（Phase 3 Release Snapshot）

> 锚点：`e9ccf26`（main，2026-12-11）· CI `test (windows-latest, 3.13)` 绿 · 全量 42 tests OK
> 起点：`40adb51`（阶段二收尾，2026-12-09）
> 区间规模：7 个 commit，51 个文件，+5,234 / −15 行
> 远程：https://github.com/gyx20200/TaskForge

## 1. Commit 序列（阶段三）

| # | Commit | 主题 | 关键内容 |
|---|---|---|---|
| 1 | `12e4214` | feat(evolution): learn skills from the event spine, then prove them with A/B | 新增 `modules/evolution/` 七个模块（types / extractor / distill / registry / ab / report / `__init__`）；`OctopRuntime.execute(prompt=)` 支持自定义 prompt；`run_suite(skill_router=)`；真机 baseline 报告入库 |
| 2 | `0b4e224` | fix(evolution): no brace clash in the distill prompt, spec-safe slugs | `str.format` → `str.replace`（JSON 大括号 `KeyError`）；`sanitize_slug` 统一实现；证据技能 `skills/crash-recovery-step-resume/` 与 evolution-diff 报告入库 |
| 3 | `da0e1dc` | feat(evolution): --reuse-skill to re-measure one lesson across rounds | 复测同一份技能（不重新蒸馏）；报告区分「生成的 Skill / 复用的 Skill」；复用技能按规范重渲染 |
| 4 | `a57d5aa` | feat(evolution): 技能注入按任务形态路由 | `router.py`：`off/shape/late/retry` 四种注入路由；`run_suite`/`RuntimeSpec` 传递 router；报告增「技能注入」行与 `route` 事件；4 轮全量 A/B 数据（ab-run2..4）入库 |
| 5 | `159c00b` | feat(evolve): --cases 定点采样 | `filter_cases()` + `--cases`（按选择器顺序、未知名 SystemExit）；shape 3 轮定点数据（route-run1..3）入库；README 记录"方差在规划步"结论 |
| 6 | `8de98fa` | feat(evolution): gate learned skills on their own case before the A/B | `gate.py` + `EVAL.json` sidecar（安装期、三判据、1.10× 余量）；被拒进 attic；全拒时 with-skill 轮不跑；`--no-gate`；报告门禁行；蒸馏 prompt 收紧（≤800 字、祈使句、禁发散词） |
| 7 | `e9ccf26` | feat(evolve): make shape routing the default; late rejected by paired sampling | CLI 默认 `--route-skills shape`；README 决策表与配对采样表；cr-shape1..5 / cr-late1..3 共 16 份证据入库 |

## 2. 新增文件

| 文件 | 行数 | 作用 |
|---|---|---|
| `taskforge/modules/evolution/__init__.py` | 39 | 公共出口（SkillDraft / TraceRecord / 各组件） |
| `taskforge/modules/evolution/types.py` | 108 | `SkillDraft`（SKILL.md 渲染）、`TraceRecord`、`slug_from` / `sanitize_slug` |
| `taskforge/modules/evolution/extractor.py` | 158 | 只读打开 baseline ledger → `TraceRecord`；`summarize()` 生成蒸馏摘要 |
| `taskforge/modules/evolution/distill.py` | 200 | `TemplateDistiller`（离线确定性）与 `AgentDistiller`（走 `OctopRuntime`，真实 Agent 蒸馏）；`parse_skill_json` |
| `taskforge/modules/evolution/registry.py` | 159 | `skills/<slug>/SKILL.md` 安装 / attic 回滚 / stash-restore / `load_draft` |
| `taskforge/modules/evolution/router.py` | 160 | `SkillRouter`：shape / late / retry 三种条件注入（staging → 跑完恢复） |
| `taskforge/modules/evolution/gate.py` | 168 | `GateSpec` / `GateOutcome` / `EVAL.json` 读写 / `evaluate_gate`（三判据） |
| `taskforge/modules/evolution/ab.py` | 333 | `run_evolution()`：baseline → 学习（或复用）→ 门禁 → with-skill → compare/judge → 报告 |
| `taskforge/modules/evolution/report.py` | 249 | `reports/evolution-diff.md` 渲染（逐用例 Δ、判定、门禁、路由、读数须知） |
| `tests/test_evolution.py` | — | 23 个测试：registry / distill 解析 / simulated A/B / 复用 / 路由 / `--cases` / 门禁 / CLI 默认 |
| `skills/crash-recovery-step-resume/SKILL.md` | — | 真机学习产出的证据技能（`--reuse-skill` 复测对象） |
| `reports/`（阶段三新增 33 份） | — | 见 §4 证据索引 |

对既有文件的增量（非新增）：`taskforge/cli.py`（`evolve` 子命令与全部开关）、`taskforge/adapters/octop.py`（`execute(prompt=)`）、`taskforge/adapters/simulated.py`、`taskforge/modules/eval/runner.py`（`skill_router`）、`taskforge/modules/eval/runtime.py`、`README.md` §11。

## 3. 测试矩阵（42 tests）

| 测试文件 | 数量 | 覆盖维度 | 关键断言 |
|---|---|---|---|
| `tests/test_evolution.py` | 23 | 进化闭环 + 文件系统副作用 | 安装格式/回滚/容量、A/B 报告零 Δ、复用重装、路由条件注入、`--cases` 顺序与报错、门禁三判据与 `EVAL.json`、CLI 默认 shape |
| `tests/test_octop_adapter.py` | 8 | 真机适配器（无网络，stub agent） | 同步/异步 call 都收口、tokens 取最终 AI message、workspace_dir 与 skills 根、stdin 输入、超时/异常包装 |
| `tests/test_eval.py` | 5 | 指标从事件主链折叠 | 成功率/turns/tokens/recovery 由 `event` 表推出、报告段落、`event_digest` 可复核 |
| `tests/test_recovery.py` | 3 | kill -9 恢复 | SIGKILL 后 `run.resumed`、checkpoint 链、产物落盘、不重复计费 |
| `tests/test_state.py` | 3 | 状态机与 legacy 数据 | attempt 记录、旧库 key 兼容、failed→ready 判定 |
| **合计** | **42** | | 命令：`python -m unittest discover -s tests -t . -q` |

## 4. 证据索引（`reports/`）

| 文件组 | 份数 | 证明什么 |
|---|---|---|
| `baseline-octop.{md,json}` | 2 | 真机 4/4 通过、恢复 1/1（阶段二收尾时产出） |
| `ab-run2..4.{md,json}` | 6 | 全量 A/B 4 轮：-32.6% / -35.0% / +24.7% / -9.8%（机制有效、方差大） |
| `evolution-diff.{md,json}×2` | 3 | 同一 lesson 的闭环产物（simulated 与真机各一次） |
| `route-run1..3.{md,json}` | 6 | shape 全量 3 轮：two-step 三轮全降；单步 ±8.5k 底噪；crash 第三轮暴涨在规划步 |
| `cr-shape1..5.{md,json}` | 10 | 定点配对采样：5/5 为负，中位数 -14,361 |
| `cr-late1..3.{md,json}` | 6 | 定点配对采样：中位数 +1,580，late 被否决 |

## 5. 复现入口

```bash
# 零依赖：simulated 全链路（默认 shape 路由 + 安装期门禁）
python -m taskforge.cli evolve --skills-dir .tmp/skills --runs .tmp/runs --name demo

# 真机 baseline（需要 octop-harness 与 provider key）
python -m taskforge.cli eval --runtime octop --model <model-id> --reports reports

# 真机 A/B：学一次 → 门禁 → with-skill
python -m taskforge.cli evolve --runtime octop --model <model-id> \
  --runs .state/evolve-run1 --name ab-run1

# 同一份技能复测（噪声隔离）
python -m taskforge.cli evolve --runtime octop --model <model-id> \
  --reuse-skill crash-recovery-step-resume --runs .state/evolve-run2 --name ab-run2

# 定点采样高方差用例
python -m taskforge.cli evolve --runtime octop --model <model-id> \
  --cases crash-recovery --runs .state/evolve-cr1 --name cr-shape1
```

## 6. 交付引用数据

1. **机制有效**：4 轮全量 A/B 合计 -32.6% / -35.0% / +24.7% / -9.8%（均值约 -13%，单轮方差大）。
2. **收益定位**：`two-step` 4 轮里 3 轮显著下降（-46% / -66% / -29%）；`crash-recovery` 的恢复步三轮稳降。
3. **方差来源**：规划步 + 模型随机性（baseline 自身到过 100k 量级）；单步 ±5k–8.5k 为纯底噪。
4. **路由**：shape 5/5 为负（中位数 -14,361）；late 中位数 +1,580 被否决，shape 成为 CLI 默认。
5. **门禁**：安装期三判据（结果 / turns / tokens ≤1.10×），拦"烂技能"；与路由互补——路由管"该不该看"，门禁管"值不值得留"。
6. **剩余缺口**：门禁 `samples: 1` 不做统计显著性（后续可双跑取中位数）；路由为结构规则，无语义分类器（v1 刻意不引入额外 LLM 调用成本）。

## 7. 设计不变量（供架构评审引用）

- **零侵入**：未改上游任何代码；`task_id` 与上游 `thread_id` 通过 `tf-{task_id}-r{run_attempt_no}` 双向映射，checkpoint 仍在 `StepResult.checkpoint_id` 里由上游产出。
- **事件主链是唯一事实源**：所有指标（turns / tokens / recovery）只从 `event` 表折叠，不估读上游返回值。
- **执行工具与实验接口分离**：CLI 默认 `shape`；`run_evolution()` 库默认仍是 `off`，外部脚本做控制变量不会被默认值污染。
