"""Render an evaluation run as a Markdown baseline report.

A report is only useful if two of them can be diffed: same columns, same order,
same definitions. So the layout is fixed, the numbers come from
``metrics.collect_metrics`` (the spine), and the prose section is generated from
the numbers — not typed by hand, which is how baselines silently stop being true.
"""

from __future__ import annotations

import json
import platform
import subprocess
import sys
from collections.abc import Mapping, Sequence
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from .metrics import SuiteMetrics, TaskMetrics

DEFINITIONS = """\
| 指标 | 定义（全部来自事件主链，可从 `event_id=0` 重放复现） |
|---|---|
| `turns` | 一步一次派发 = 一条 `attempt.started`。不是模型消息数：上游一次调用内部循环几次我们不去猜 |
| `retries` | 同一步的第二次及以后的派发，来源只有崩溃或失败 |
| `tokens` | `attempt.succeeded` + `attempt.failed` 事件的 `tokens` 之和，即真实计费，失败也计入 |
| `wall_ms` | 该任务首条事件到末条事件的时间差 |
| `recovery` | 仅对中途被 SIGKILL 的任务定义：run 被 resumed **且** 任务成功 **且** 没有任何 step 成功两次 |
"""


def _git_sha(root: Path) -> str:
    try:
        out = subprocess.run(
            ["git", "rev-parse", "--short", "HEAD"],
            cwd=str(root),
            capture_output=True,
            text=True,
            timeout=10,
        )
        return out.stdout.strip() or "unknown"
    except (OSError, subprocess.SubprocessError):
        return "unknown"


def environment_meta(*, runtime: str, model: str, suite: str, root: Path) -> dict[str, Any]:
    try:
        from ... import __version__ as taskforge_version
    except ImportError:  # pragma: no cover
        taskforge_version = "unknown"
    return {
        "runtime": runtime,
        "model": model or "-",
        "suite": suite,
        "generated_at": datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds"),
        "python": sys.version.split()[0],
        "platform": f"{platform.system()} {platform.release()}",
        "git_sha": _git_sha(root),
        "taskforge": taskforge_version,
    }


def _cell(value: Any) -> str:
    return "" if value is None else str(value)


def _table(headers: Sequence[str], rows: Sequence[Sequence[Any]]) -> str:
    lines = ["| " + " | ".join(headers) + " |", "|" + "|".join(["---"] * len(headers)) + "|"]
    for row in rows:
        lines.append("| " + " | ".join(_cell(c).replace("|", "\\|") for c in row) + " |")
    return "\n".join(lines)


def render_markdown(suite: SuiteMetrics, results: Sequence[TaskMetrics], meta: Mapping[str, Any]) -> str:
    out: list[str] = []
    out.append("# TaskForge Evaluation Baseline")
    out.append("")
    out.append(f"- 生成时间：`{meta.get('generated_at')}`")
    out.append(f"- 运行时：`{meta.get('runtime')}`   模型：`{meta.get('model')}`   套件：`{meta.get('suite')}`")
    out.append(
        f"- Python `{meta.get('python')}`   平台 `{meta.get('platform')}`   "
        f"commit `{meta.get('git_sha')}`   taskforge `{meta.get('taskforge')}`",
    )
    out.append("")
    out.append("所有指标由 `taskforge.modules.eval.metrics.collect_metrics()` 折叠事件主链得到；"
               "每行下方的折叠区给出该用例的事件类型计数，可据此回到 `event` 表逐条核对。")
    out.append("")
    out.append("## 指标定义")
    out.append("")
    out.append(DEFINITIONS)
    out.append("## 用例结果")
    out.append("")
    out.append(
        _table(
            ["case", "expect", "got", "pass", "turns", "retries", "tokens", "wall_ms", "recovery"],
            [
                (
                    r.case_id or r.task_id,
                    r.expect,
                    r.status,
                    "PASS" if r.ok else "FAIL",
                    r.turns,
                    r.retries,
                    r.tokens,
                    r.wall_ms,
                    "-" if r.recovery_ok is None else ("yes" if r.recovery_ok else "NO"),
                )
                for r in results
            ],
        ),
    )
    out.append("")
    out.append("## 汇总")
    out.append("")
    out.append(
        _table(
            ["cases", "success_rate", "avg_turns", "avg_tokens", "avg_wall_ms", "retries", "tokens_total",
             "recovery_rate"],
            [
                (
                    suite.cases,
                    f"{suite.success_rate:.2%}",
                    suite.turns_avg,
                    suite.tokens_avg,
                    suite.wall_ms_avg,
                    suite.retries_total,
                    suite.tokens_total,
                    "-" if suite.recovery_rate is None else f"{suite.recovery_rate:.2%} ({suite.recovery_ok}/{suite.crash_cases})",
                ),
            ],
        ),
    )
    out.append("")
    out.append("## 逐用例事件摘要")
    out.append("")
    for r in results:
        digest = ", ".join(f"`{k}`×{v}" for k, v in r.event_digest.items()) or "（无事件）"
        detail = f"task=`{r.task_id}`  事件区间 `{r.first_event_id}..{r.last_event_id}`  {digest}"
        if r.error:
            detail += f"  \n**error**: `{r.error}`"
        out.append(f"<details><summary><code>{r.case_id}</code></summary>")
        out.append("")
        out.append(detail)
        out.append("")
        out.append("</details>")
        out.append("")
    out.append("## 结论")
    out.append("")
    out.append(_verdict(suite, results))
    out.append("")
    return "\n".join(out)


def _verdict(suite: SuiteMetrics, results: Sequence[TaskMetrics]) -> str:
    """Generated, not authored: says only what the numbers already say."""
    lines: list[str] = []
    passed = suite.succeeded
    lines.append(f"- 通过 {passed}/{suite.cases}（{suite.success_rate:.0%}）。")
    if suite.recovery_rate is not None:
        lines.append(
            f"- 崩溃恢复 {suite.recovery_ok}/{suite.crash_cases}（{suite.recovery_rate:.0%}）："
            "判定要求 `run.resumed` 出现、任务最终成功、且没有任何 step 成功两次。",
        )
    lines.append(
        f"- 平均 {suite.turns_avg} turn / {suite.tokens_avg} token / {suite.wall_ms_avg} ms 每个任务，"
        f"共 {suite.retries_total} 次重试。",
    )
    regressions = [r for r in results if not r.ok]
    if regressions:
        lines.append(
            "- 未达标用例：" + "、".join(f"`{r.case_id}`（got {r.status}）" for r in regressions)
            + "。先用 `python -m taskforge.cli status --db <case>/ledger.db --task <task_id>` 看事件链。",
        )
    return "\n".join(lines)


def write_report(
    out_dir: str | Path,
    suite: SuiteMetrics,
    results: Sequence[TaskMetrics],
    meta: Mapping[str, Any],
    *,
    stem: str | None = None,
) -> tuple[Path, Path]:
    directory = Path(out_dir)
    directory.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    name = stem or f"eval-{meta.get('runtime')}-{stamp}"
    md_path = directory / f"{name}.md"
    json_path = directory / f"{name}.json"
    md_path.write_text(render_markdown(suite, results, meta), encoding="utf-8")
    payload = {
        "meta": dict(meta),
        "suite": suite.as_dict(),
        "cases": [r.as_dict() for r in results],
    }
    json_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    return md_path, json_path
