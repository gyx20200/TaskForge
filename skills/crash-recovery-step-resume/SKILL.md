---
name: "Crash-Recovery Step Resume"
description: "在进程被杀后重启时，先校验并复用上一次尝试已落盘的产物，避免重复步骤和重复副作用。"
version: 0.1.0
metadata:
  taskforge:
    slug: "crash-recovery-step-resume"
    source_case: "crash-recovery"
    source_task: "task_01M9HQQH1C82P8XZ7ZFS81F00F"
    source_step: "compose_report"
    source_thread: "tf-task_01M9HQQH1C82P8XZ7ZFS81F00F-r1"
---
## Steps
1. 重启后先读任务计划，确认进程死亡时正在执行的步骤。
2. 重新派发该步骤前，先列出工作区，找上一次尝试可能已写入的产物。
3. 检查有无 `.partial`/临时残片：没有残片、或有已定稿的兄弟文件，说明写入已完成。
4. 低成本校验产物：能正常解析，覆盖输入要求的全部条目，结构完整、结尾未被截断，且与上游输入文件一致。
5. 校验通过就复用：不重写，不重采集，不产生新的 side effect。
6. 校验失败或被截断时，只重做该步骤（或缺失部分），绝不重跑已完成的上游步骤。
7. 汇报时标注 `resumed` / `reused_prior_output`，并写一句幂等说明（复用了什么、为何安全）。
8. 标记完成前确认该步骤自身的产出要求仍被复用产物满足。

## Pitfalls
- 别假设被杀步骤没有产出：写入可能在 kill 前已提交，先看 mtime 和内容。
- 别只看文件是否存在：崩溃后可能留下空文件或截断文件，要核对大小与结尾。
- 别为了保险重跑已完成的上游步骤，那会重复产生副作用。
- 别静默复用：必须显式记录 `resumed=true` 和复用理由。
