#!/usr/bin/env python
"""端到端 Demo：两阶段任务跑到一半被 SIGKILL，重启后自动续跑。

它做四件事，全部用真实进程 + 真实数据库，没有任何 mock：

  阶段 1  启动 worker，执行 step1 成功后，在 step2 执行途中 TerminateProcess 自杀
          （SIGKILL 等价：不跑 finally、不跑 atexit、不 flush 缓冲）
  阶段 2  不做任何清理，直接读数据库：看到一条"脏"的 running attempt
  阶段 3  重新启动同一个 worker，它 boot() 时自己发现脏数据并续跑
  阶段 4  校验：已完成的 step1 没有被重跑；step2 是 attempt 2；任务变 succeeded

运行：  python demo/two_phase_crash.py
"""

from __future__ import annotations

import os
import shutil
import sqlite3
import subprocess
import sys
from pathlib import Path
from typing import Any

# 本 demo 会打印 ✅/❌，Windows 控制台默认 GBK 编不出来；显式切 UTF-8。
for _stream in (sys.stdout, sys.stderr):
    if hasattr(_stream, "reconfigure"):
        try:
            _stream.reconfigure(encoding="utf-8", errors="replace")
        except (ValueError, OSError):  # pragma: no cover - exotic consoles
            pass

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from taskforge.cli import open_ledger, render_task  # noqa: E402

STATE = ROOT / "demo" / ".state"
WORK = ROOT / "demo" / ".work"
DB = STATE / "taskforge.db"
JOURNAL = WORK / "journal.log"
REPORT = WORK / "work" / "report.md"
PARTIAL = WORK / "work" / "report.md.partial"

FAILURES: list[str] = []


def banner(title: str) -> None:
    print()
    print("=" * 78)
    print(title)
    print("=" * 78)


def check(label: str, condition: bool, detail: Any = "") -> None:
    if condition:
        print(f"  ✅ {label}")
    else:
        FAILURES.append(label)
        print(f"  ❌ {label}  {detail}")


def run_cli(*extra: str) -> subprocess.CompletedProcess[str]:
    env = os.environ.copy()
    env["PYTHONPATH"] = str(ROOT) + (os.pathsep + env["PYTHONPATH"] if env.get("PYTHONPATH") else "")
    env["PYTHONIOENCODING"] = "utf-8"
    return subprocess.run(
        [sys.executable, "-m", "taskforge.cli", "run", "--db", str(DB), "--workdir", str(WORK), *extra],
        cwd=str(ROOT),
        env=env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
    )


def rows(sql: str, params: tuple[Any, ...] = ()) -> list[sqlite3.Row]:
    conn = sqlite3.connect(DB)
    conn.row_factory = sqlite3.Row
    try:
        return list(conn.execute(sql, params).fetchall())
    finally:
        conn.close()


def journal_count(needle: str) -> int:
    if not JOURNAL.is_file():
        return 0
    return sum(1 for line in JOURNAL.read_text(encoding="utf-8").splitlines() if needle in line)


def main() -> int:
    print("TaskForge 崩溃恢复 Demo")
    print(f"python = {sys.executable}")
    for path in (STATE, WORK):
        if path.exists():
            shutil.rmtree(path)
    STATE.mkdir(parents=True)
    WORK.mkdir(parents=True)

    # ---------------------------------------------------------------- 阶段 1
    banner("阶段 1 · 第一次运行：执行到 step 2 时被 SIGKILL")
    first = run_cli("--crash-on", "compose_report")
    for line in [ln for ln in (first.stdout or "").splitlines() if ln.strip()][:14]:
        print(f"  │ {line}")
    if first.stderr.strip():
        print("  │ stderr: " + first.stderr.strip().replace("\n", " ")[:300])
    # Windows: TerminateProcess(137) -> returncode 137.
    # POSIX:   os.kill(SIGKILL)      -> returncode -9 (killed by signal).
    expected = 137 if sys.platform == "win32" else -9
    check(
        f"进程以 {expected} 退出（= SIGKILL，未被任何清理逻辑拦截）",
        first.returncode == expected,
        f"returncode={first.returncode}",
    )

    # ---------------------------------------------------------------- 阶段 2
    banner("阶段 2 · 不做任何清理，直接看数据库留下了什么")
    task_id = str(rows("SELECT task_id FROM task LIMIT 1")[0]["task_id"])
    conn, ledger = open_ledger(DB)
    print(render_task(ledger, task_id, event_limit=12))
    conn.close()

    task_status = str(rows("SELECT status FROM task WHERE task_id=?", (task_id,))[0]["status"])
    run_status = str(rows("SELECT status FROM task_run WHERE task_id=?", (task_id,))[0]["status"])
    step_rows = {str(r["name"]): r for r in rows("SELECT * FROM step WHERE run_id=(SELECT run_id FROM task_run WHERE task_id=?)", (task_id,))}
    dirty = rows(
        "SELECT a.*, s.name AS step_name FROM attempt a JOIN step s ON s.step_id=a.step_id"
        " WHERE a.status='running'",
    )

    check("task 仍是 running（没人替它收尾）", task_status == "running", task_status)
    check("run 仍是 running（同上）", run_status == "running", run_status)
    check("step1 collect_data 已 succeeded", step_rows["collect_data"]["status"] == "succeeded", step_rows["collect_data"]["status"])
    check("step2 compose_report 卡在 running", step_rows["compose_report"]["status"] == "running", step_rows["compose_report"]["status"])
    check("存在 1 条状态为 running 的脏 attempt", len(dirty) == 1, f"got {len(dirty)}")
    if dirty:
        print(f"     → 脏 attempt: step={dirty[0]['step_name']} attempt_no={dirty[0]['attempt_no']}")
    succeeded_events = rows("SELECT payload FROM event WHERE type='step.succeeded'")
    check(
        "没有 compose_report 的 step.succeeded 事件（它确实没跑完）",
        all("compose_report" not in str(r["payload"]) for r in succeeded_events),
    )
    check("残留半成品 report.md.partial（side effect 不可回滚）", PARTIAL.is_file())

    # ---------------------------------------------------------------- 阶段 3
    banner("阶段 3 · 重新启动 worker：boot() 先自我修复，再续跑")
    second = run_cli()
    for line in (second.stdout or "").splitlines():
        if "[worker]" in line or "[sim]" in line:
            print(f"  │ {line}")
    check("第二次运行正常退出（0）", second.returncode == 0, f"returncode={second.returncode}\n{second.stderr[:500]}")

    # ---------------------------------------------------------------- 阶段 4
    banner("阶段 4 · 校验：恢复的正确性")
    task_status = str(rows("SELECT status FROM task WHERE task_id=?", (task_id,))[0]["status"])
    run_row = rows("SELECT * FROM task_run WHERE task_id=?", (task_id,))[0]
    attempts = rows(
        "SELECT a.*, s.name AS step_name FROM attempt a JOIN step s ON s.step_id=a.step_id ORDER BY s.seq, a.attempt_no",
    )
    report_step = {str(r["name"]): r for r in rows("SELECT * FROM step")}["compose_report"]

    check("task 最终 succeeded", task_status == "succeeded", task_status)
    check("run 最终 succeeded", str(run_row["status"]) == "succeeded", run_row["status"])
    check("全程只创建了 1 个 run（没有重头再来）", len(rows("SELECT * FROM task_run")) == 1)
    final_steps = {str(r["name"]): r for r in rows("SELECT * FROM step")}
    check(
        "step1 只被派发过 1 次（已完成的工作没被重跑）",
        int(final_steps["collect_data"]["attempt_count"]) == 1,
        final_steps["collect_data"]["attempt_count"],
    )
    check(
        "step2 被派发过 2 次（第 1 次中断 + 第 2 次成功）",
        int(final_steps["compose_report"]["attempt_count"]) == 2,
        final_steps["compose_report"]["attempt_count"],
    )
    statuses = [str(a["status"]) for a in attempts if str(a["step_name"]) == "compose_report"]
    check("compose_report 的 attempt 轨迹 = interrupted → succeeded", statuses == ["interrupted", "succeeded"], statuses)
    check("恢复时记录了 checkpoint_in（证明是续接而非重来）", any(a["checkpoint_in"] for a in attempts))
    check("report.md 已生成", REPORT.is_file())
    check("半成品 partial 已被成功的那次 attempt 清理", not PARTIAL.is_file())
    check("collect_data 的 side effect 只执行了 1 次", journal_count("start step=collect_data") == 1,
          f"journal hits={journal_count('start step=collect_data')}")
    check("恢复产生了 step.requeued 事件", any(r["type"] == "step.requeued" for r in rows("SELECT type FROM event")))
    check("恢复产生了 run.resumed 事件", any(r["type"] == "run.resumed" for r in rows("SELECT type FROM event")))

    banner("阶段 5 · 事件主链与 id 映射（这就是 Skill Evolution / Eval 将来读的东西）")
    conn, ledger = open_ledger(DB)
    print(render_task(ledger, task_id, event_limit=40))
    conn.close()

    print()
    print(f"task_id      = {task_id}")
    print(f"run_id       = {run_row['run_id']}  (attempt_no={run_row['attempt_no']})")
    print(f"thread_id    = {run_row['thread_id']}   <- 由 task_id + run.attempt_no 推导")
    print(f"latest ckpt  = {run_row['checkpoint_id']}")

    print()
    if FAILURES:
        print(f"❌ {len(FAILURES)} 项断言失败：")
        for item in FAILURES:
            print(f"   - {item}")
        return 1
    print("✅ 全部断言通过：SIGKILL 后未完成任务被自动续跑，已完成的工作没有被重复执行。")
    return 0


if __name__ == "__main__":
    sys.exit(main())
