"""Static, read-only dashboard for TaskForge.

``collect_dashboard`` folds the JSON reports — and, when present, the ledger —
into one plain dict; ``render_html`` turns that dict into a single
self-contained HTML file (no server, no third-party dependency).

Deliberately a *view*: it never writes to the ledger and never triggers a run.
All judgement (IMPROVED/REGRESSED, gate reasons) is read back from the report
artifacts the CLI already produced, so the page cannot disagree with
``evolution-diff.md``.
"""

from __future__ import annotations

import html
import json
import re
import sqlite3
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

_VERDICT_KINDS = ("IMPROVED", "REGRESSED", "NEUTRAL")


def collect_dashboard(
    reports_dir: str | Path = "reports",
    db_path: str | Path | None = None,
    skills_dir: str | Path | None = "skills",
) -> dict[str, Any]:
    """Fold reports, ledger and installed skills into one dashboard dict."""
    report_dir = Path(reports_dir)
    reports = [entry for path in sorted(report_dir.glob("*.json")) if (entry := _load_report(path))]
    return {
        "generated_at": datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds"),
        "reports_dir": str(report_dir),
        "reports": reports,
        "tasks": _load_tasks(db_path),
        "skills": _load_skills(skills_dir, report_dir),
        "summary": _summary(reports),
    }


def render_html(data: dict[str, Any], *, title: str = "TaskForge 数据看板") -> str:
    """Render the dict from :func:`collect_dashboard` as one HTML document."""
    parts = [
        "<!DOCTYPE html>",
        '<html lang="zh-CN"><head><meta charset="utf-8">',
        f"<title>{_esc(title)}</title>",
        "<style>" + _STYLE + "</style>",
        "</head><body>",
        f'<header><h1>{_esc(title)}</h1>',
        f'<p class="muted">生成于 {_esc(data["generated_at"])} · '
        f'共 {len(data["reports"])} 份报告（来源 <code>{_esc(data["reports_dir"])}</code>）</p>',
        "</header>",
        _summary_strip(data["summary"]),
        _tasks_section(data["tasks"]),
        _skills_section(data["skills"]),
        "<h2>实验报告详情</h2>",
    ]
    parts.extend(_report_card(report) for report in data["reports"])
    parts.append(
        '<footer class="muted">只读视图：报告解析自 JSON，任务读取自账本（只读打开）。'
        "本页不写入任何状态。</footer>"
    )
    parts.append("</body></html>")
    return "\n".join(parts)


def write_dashboard(
    out: str | Path,
    *,
    reports_dir: str | Path = "reports",
    db_path: str | Path | None = None,
    skills_dir: str | Path | None = "skills",
) -> Path:
    path = Path(out)
    path.parent.mkdir(parents=True, exist_ok=True)
    data = collect_dashboard(reports_dir, db_path, skills_dir)
    path.write_text(render_html(data), encoding="utf-8")
    return path


# --------------------------------------------------------------------------- #
# collection
# --------------------------------------------------------------------------- #
def _load_report(path: Path) -> dict[str, Any] | None:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None
    if not isinstance(data, dict) or not isinstance(data.get("cases"), list):
        return None  # an eval-suite report, not an A/B report
    meta = data.get("meta") if isinstance(data.get("meta"), dict) else {}
    baseline = data.get("baseline") if isinstance(data.get("baseline"), dict) else {}
    evolved = data.get("evolved") if isinstance(data.get("evolved"), dict) else {}
    route = data.get("route") if isinstance(data.get("route"), dict) else {}
    cases = [_case_row(case) for case in data["cases"] if isinstance(case, dict)]
    return {
        "name": path.stem,
        "path": str(path),
        "kind": "evolution",
        "generated_at": meta.get("generated_at"),
        "verdict": str(data.get("verdict") or ""),
        "verdict_kind": _verdict_kind(data.get("verdict")),
        "runtime": meta.get("runtime"),
        "model": meta.get("model"),
        "suite": meta.get("suite"),
        "reused_skill": meta.get("reused_skill"),
        "route_mode": route.get("mode") or meta.get("route_mode") or "off",
        "totals": _totals(baseline, evolved),
        "cases": cases,
        "gates": [g for g in (data.get("gate") or []) if isinstance(g, dict)],
        "route_events": [e for e in (route.get("events") or []) if isinstance(e, dict)],
        "skills": [s for s in (data.get("skills") or []) if isinstance(s, dict)],
        "notes": [str(n) for n in (data.get("notes") or [])],
    }


def _case_row(case: dict[str, Any]) -> dict[str, Any]:
    without = _int(case.get("tokens_without"))
    with_skill = _int(case.get("tokens_with"))
    delta = with_skill - without
    return {
        "case_id": str(case.get("case_id") or "?"),
        "ok_without": bool(case.get("ok_without")),
        "ok_with": bool(case.get("ok_with")),
        "tokens_without": without,
        "tokens_with": with_skill,
        "delta_tokens": delta,
        "delta_pct": round(delta / without * 100, 1) if without else None,
        "turns_without": _int(case.get("turns_without")),
        "turns_with": _int(case.get("turns_with")),
        "wall_ms_without": _int(case.get("wall_ms_without")),
        "wall_ms_with": _int(case.get("wall_ms_with")),
    }


def _totals(baseline: dict[str, Any], evolved: dict[str, Any]) -> dict[str, Any]:
    without = _int(baseline.get("tokens_total"))
    with_skill = _int(evolved.get("tokens_total"))
    delta = with_skill - without
    return {
        "baseline_tokens": without,
        "evolved_tokens": with_skill,
        "delta_tokens": delta,
        "delta_pct": round(delta / without * 100, 1) if without else None,
        "baseline_turns": _int(baseline.get("turns_avg")),
        "evolved_turns": _int(evolved.get("turns_avg")),
    }


def _summary(reports: list[dict[str, Any]]) -> dict[str, Any]:
    kinds = {kind: 0 for kind in _VERDICT_KINDS}
    rejected = 0
    for report in reports:
        if report["verdict_kind"] in kinds:
            kinds[report["verdict_kind"]] += 1
        rejected += sum(1 for gate in report["gates"] if not gate.get("passed"))
    return {"reports": len(reports), **kinds, "gate_rejected": rejected}


def _load_tasks(db_path: str | Path | None) -> dict[str, Any]:
    if not db_path:
        return {"available": False, "reason": "未提供账本路径", "tasks": []}
    path = Path(db_path)
    if not path.exists():
        return {"available": False, "reason": f"账本文件不存在：{path}", "tasks": []}
    try:
        conn = sqlite3.connect(f"file:{path.as_posix()}?mode=ro", uri=True)
        try:
            rows = conn.execute(
                """
                SELECT t.task_id, t.title, t.status, t.updated_at,
                       (SELECT COUNT(*) FROM attempt a
                          JOIN step s2 ON a.step_id = s2.step_id
                          JOIN task_run r2 ON s2.run_id = r2.run_id
                         WHERE r2.task_id = t.task_id) AS attempts,
                       (SELECT COUNT(*) FROM step s
                          JOIN task_run r ON s.run_id = r.run_id
                         WHERE r.task_id = t.task_id) AS steps,
                       (SELECT COUNT(*) FROM step s
                          JOIN task_run r ON s.run_id = r.run_id
                         WHERE r.task_id = t.task_id AND s.status = 'succeeded') AS done,
                       (SELECT r.status FROM task_run r
                         WHERE r.task_id = t.task_id
                         ORDER BY r.attempt_no DESC LIMIT 1) AS run_status
                  FROM task t
                 ORDER BY t.updated_at DESC
                 LIMIT 50
                """
            ).fetchall()
        finally:
            conn.close()
    except sqlite3.Error as exc:  # empty file / different schema — degrade, don't crash
        return {"available": False, "reason": f"账本无法读取：{exc}", "tasks": []}
    return {
        "available": True,
        "reason": "",
        "tasks": [
            {
                "task_id": row[0],
                "title": row[1],
                "status": row[2],
                "updated_at": row[3],
                "attempts": row[4],
                "steps_total": row[5],
                "steps_done": row[6],
                "run_status": row[7],
            }
            for row in rows
        ],
    }


def _load_skills(skills_dir: str | Path | None, reports_dir: Path) -> dict[str, Any]:
    """Installed skills (from SKILL.md dirs) plus gate evidence found in reports."""
    skills: list[dict[str, Any]] = []
    root = Path(skills_dir) if skills_dir else None
    if root and root.is_dir():
        for path in sorted(root.glob("*/SKILL.md")):
            meta = _frontmatter(path)
            attic = sorted(p.name for p in (path.parent / "attic").glob("*") if p.is_dir())
            skills.append(
                {
                    "slug": path.parent.name,
                    "name": meta.get("name") or path.parent.name,
                    "description": meta.get("description") or "",
                    "attic": attic,
                }
            )
    learned = [
        {"slug": s.get("slug"), "name": s.get("name"), "description": s.get("description")}
        for report in _iter_reports(reports_dir)
        for s in (report.get("skills") or [])
        if isinstance(s, dict)
    ]
    seen: set[str] = set()
    learned = [s for s in learned if not (s["slug"] in seen or seen.add(s["slug"]))]
    return {"installed": skills, "learned": learned}


def _iter_reports(reports_dir: Path) -> list[dict[str, Any]]:
    report = _load_report
    return [entry for path in sorted(reports_dir.glob("*.json")) if (entry := report(path))]


def _frontmatter(path: Path) -> dict[str, str]:
    try:
        text = path.read_text(encoding="utf-8")
    except OSError:
        return {}
    match = re.search(r"^---\s*\n(.*?)\n---", text, re.DOTALL)
    if not match:
        return {}
    meta: dict[str, str] = {}
    for line in match.group(1).splitlines():
        key, _, value = line.partition(":")
        if key.strip() in {"name", "description"} and value.strip():
            meta[key.strip()] = value.strip().strip("\"'")
    return meta


# --------------------------------------------------------------------------- #
# rendering
# --------------------------------------------------------------------------- #
def _summary_strip(summary: dict[str, Any]) -> str:
    return (
        '<section class="strip">'
        + "".join(
            f'<div class="stat"><b>{value}</b><span>{label}</span></div>'
            for label, value in (
                ("报告总数", summary.get("reports", 0)),
                ("改进 (IMPROVED)", summary.get("IMPROVED", 0)),
                ("退化 (REGRESSED)", summary.get("REGRESSED", 0)),
                ("持平 (NEUTRAL)", summary.get("NEUTRAL", 0)),
                ("门禁拒绝", summary.get("gate_rejected", 0)),
            )
        )
        + "</section>"
    )


def _tasks_section(tasks: dict[str, Any]) -> str:
    if not tasks.get("available"):
        return f'<p class="muted">账本：{_esc(tasks.get("reason") or "不可用")}</p>'
    rows = "".join(
        "<tr>"
        f"<td><code>{_esc(task['task_id'])}</code></td>"
        f"<td>{_esc(task['title'])}</td>"
        f"<td>{_badge(task['status'])}</td>"
        f"<td>{task['steps_done']}/{task['steps_total']}</td>"
        f"<td>{task['attempts']}</td>"
        f"<td class='muted'>{_esc(str(task['updated_at'] or ''))}</td>"
        "</tr>"
        for task in tasks["tasks"]
    )
    if not rows:
        return '<p class="muted">账本：暂无任务。</p>'
    return (
        "<h2>任务运行状态</h2><table><thead><tr><th>任务</th><th>标题</th><th>状态</th>"
        "<th>步骤</th><th>尝试次数</th><th>更新时间</th></tr></thead><tbody>"
        + rows
        + "</tbody></table>"
    )


def _skills_section(skills: dict[str, Any]) -> str:
    cards = "".join(
        f'<div class="skill"><b>{_esc(skill["slug"])}</b>'
        + (f'<span class="attic">归档 {len(skill["attic"])}</span>' if skill["attic"] else "")
        + f'<p>{_esc(skill["description"][:240])}</p></div>'
        for skill in skills.get("installed") or []
    )
    learned = "".join(
        f'<li><code>{_esc(skill.get("slug") or "?")}</code> {_esc(skill.get("name") or "")}</li>'
        for skill in skills.get("learned") or []
    )
    if not cards and not learned:
        return ""
    return (
        "<h2>经验技能库</h2>"
        + (f'<div class="skills">{cards}</div>' if cards else "")
        + (f'<p class="muted">在以下报告中提取/验证：</p><ul>{learned}</ul>' if learned else "")
    )


def _report_card(report: dict[str, Any]) -> str:
    totals = report["totals"]
    meta = " · ".join(
        part
        for part in (
            report.get("runtime"),
            report.get("model"),
            f'用例集 {report.get("suite")}' if report.get("suite") else None,
            f'技能注入 {_route_label(report["route_mode"])}',
            f'复用 {report.get("reused_skill")}' if report.get("reused_skill") else None,
            report.get("generated_at"),
        )
        if part
    )
    parts = [
        f'<article class="report"><h3>{_esc(report["name"])} {_verdict_badge(report)}</h3>',
        f'<p class="muted">{_esc(meta)}</p>',
        _totals_row(totals),
        _case_bars(report["cases"]),
    ]
    if report["gates"]:
        parts.append(_gate_block(report["gates"]))
    if report["route_events"]:
        parts.append(_route_block(report["route_events"]))
    if report["skills"]:
        parts.append(
            '<p class="muted">本轮学习/使用的技能：'
            + ", ".join(_esc(str(skill.get("slug"))) for skill in report["skills"])
            + "</p>"
        )
    if report["notes"]:
        parts.append('<ul class="notes">' + "".join(f"<li>{_esc(n)}</li>" for n in report["notes"]) + "</ul>")
    parts.append("</article>")
    return "\n".join(parts)


def _totals_row(totals: dict[str, Any]) -> str:
    pct = totals["delta_pct"]
    sign = "+" if (totals["delta_tokens"] or 0) > 0 else ""
    return (
        '<div class="totals">'
        f'<div><span>基线（无技能）</span><b>{_num(totals["baseline_tokens"])}</b></div>'
        f'<div><span>进化（有技能）</span><b>{_num(totals["evolved_tokens"])}</b></div>'
        f'<div class="{_delta_class(pct)}"><span>Token 变化</span>'
        f'<b>{sign}{_num(totals["delta_tokens"])} ({sign}{pct}%)</b></div>'
        f'<div><span>轮次</span><b>{totals["baseline_turns"]} → {totals["evolved_turns"]}</b></div>'
        "</div>"
    )


def _case_bars(cases: list[dict[str, Any]]) -> str:
    rows = []
    for case in cases:
        peak = max(case["tokens_without"], case["tokens_with"], 1)
        rows.append(
            f'<div class="case"><div class="case-id"><code>{_esc(case["case_id"])}</code>'
            f'<span class="{_delta_class(case["delta_pct"])}">'
            f'{_sign(case["delta_tokens"])}{_num(case["delta_tokens"])}</span></div>'
            + _bar(case["tokens_without"], peak, "基线", "gray")
            + _bar(case["tokens_with"], peak, "进化", "green" if case["delta_tokens"] <= 0 else "red")
            + "</div>"
        )
    return '<div class="cases">' + "".join(rows) + "</div>"


def _bar(tokens: int, peak: int, label: str, color: str) -> str:
    width = max(1, round(tokens / peak * 100))
    return (
        f'<div class="bar-row"><span class="bar-label">{label}</span>'
        f'<span class="bar {color}" style="width:{width}%"></span>'
        f'<span class="bar-num">{_num(tokens)}</span></div>'
    )


def _gate_block(gates: list[dict[str, Any]]) -> str:
    rows = []
    for gate in gates:
        reasons = gate.get("reasons") or []
        passed = bool(gate.get("passed"))
        rows.append(
            f'<div class="gate {_gate_class(passed)}">'
            f'<b>{_esc(str(gate.get("slug")))}</b> — {_esc("通过" if passed else "拒绝")}'
            f'<p>{_esc(str(gate.get("headline") or ""))}</p>'
            + ("<ul>" + "".join(f"<li>{_esc(str(r))}</li>" for r in reasons) + "</ul>" if reasons else "")
            + "</div>"
        )
    return '<div class="gates"><h4>安装期门禁</h4>' + "".join(rows) + "</div>"


def _route_block(events: list[dict[str, Any]]) -> str:
    items = "".join(
        f'<li><code>{_esc(str(event.get("case")))}</code> · 步骤 <code>{_esc(str(event.get("step")))}</code>'
        f' · 第 {event.get("attempt")} 次 · 注入 {_esc(", ".join(event.get("staged") or []))}</li>'
        for event in events
    )
    return '<div class="route"><h4>技能路由</h4><ul>' + items + "</ul></div>"


# --------------------------------------------------------------------------- #
# small helpers
# --------------------------------------------------------------------------- #
def _verdict_badge(report: dict[str, Any]) -> str:
    if not report.get("verdict"):
        return '<span class="badge muted">基线</span>'
    return _badge(report["verdict_kind"])


def _verdict_kind(verdict: Any) -> str:
    text = str(verdict or "").upper()
    for kind in _VERDICT_KINDS:
        if text.startswith(kind):
            return kind
    return "OTHER"


def _delta_class(pct: Any) -> str:
    if pct is None:
        return "muted"
    return "bad" if pct > 0 else ("good" if pct < 0 else "muted")


def _gate_class(passed: bool) -> str:
    return "passed" if passed else "rejected"


def _num(value: Any) -> str:
    try:
        return f"{int(value):,}"
    except (TypeError, ValueError):
        return str(value)


def _sign(value: Any) -> str:
    try:
        return "+" if int(value) > 0 else ""
    except (TypeError, ValueError):
        return ""


def _int(value: Any) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return 0


def _esc(value: Any) -> str:
    return html.escape(str(value if value is not None else ""))


_VERDICT_LABELS = {"IMPROVED": "改进", "REGRESSED": "退化", "NEUTRAL": "持平"}
_STATUS_LABELS = {
    "succeeded": "成功",
    "failed": "失败",
    "running": "运行中",
    "interrupted": "中断",
    "queued": "排队中",
    "planning": "规划中",
    "cancelled": "已取消",
}
_ROUTE_LABELS = {
    "off": "全部调用",
    "shape": "多步/重试任务",
    "late": "第二次调度起",
    "retry": "仅重试时",
}


def _route_label(mode: Any) -> str:
    return _ROUTE_LABELS.get(str(mode), str(mode))


def _badge(text: str) -> str:
    kind = _verdict_kind(text)
    css = {"IMPROVED": "good", "REGRESSED": "bad", "NEUTRAL": "muted"}.get(kind, "muted")
    label = _VERDICT_LABELS.get(kind) or _STATUS_LABELS.get(str(text), str(text))
    return f'<span class="badge {css}">{_esc(label)}</span>'


_STYLE = """
:root { color-scheme: light; }
* { box-sizing: border-box; }
body { margin: 0 auto; max-width: 1080px; padding: 32px 24px 64px;
  font: 15px/1.55 -apple-system, "Segoe UI", Roboto, "PingFang SC", "Microsoft YaHei", sans-serif;
  color: #1f2328; background: #f6f8fa; }
h1 { margin: 0 0 4px; font-size: 26px; }
h2 { margin: 36px 0 12px; font-size: 19px; }
h3 { margin: 0 0 6px; font-size: 16px; }
h4 { margin: 14px 0 6px; font-size: 13px; text-transform: uppercase; letter-spacing: .06em; color: #57606a; }
code { background: #eef1f4; border-radius: 4px; padding: 1px 5px; font-size: .92em; }
.muted { color: #6e7781; }
.badge { display: inline-block; padding: 2px 8px; border-radius: 10px; font-size: 12px; font-weight: 600; vertical-align: middle; }
.badge.good { background: #dafbe1; color: #116329; }
.badge.bad { background: #ffebe9; color: #a40e26; }
.badge.muted { background: #eaeef2; color: #57606a; }
.strip { display: flex; gap: 10px; margin: 18px 0 8px; flex-wrap: wrap; }
.stat { background: #fff; border: 1px solid #d0d7de; border-radius: 8px; padding: 10px 16px; min-width: 96px; }
.stat b { display: block; font-size: 20px; }
.stat span { font-size: 12px; color: #6e7781; }
.report { background: #fff; border: 1px solid #d0d7de; border-radius: 10px; padding: 18px 20px; margin: 14px 0; }
.totals { display: flex; gap: 24px; flex-wrap: wrap; margin: 10px 0 4px; }
.totals div span { display: block; font-size: 12px; color: #6e7781; }
.totals div b { font-size: 17px; }
.good { color: #1a7f37; } .bad { color: #cf222e; }
.case { margin: 14px 0 6px; }
.case-id { display: flex; justify-content: space-between; font-size: 13px; margin-bottom: 2px; }
.bar-row { display: flex; align-items: center; gap: 8px; font-size: 12px; margin: 2px 0; }
.bar-label { width: 56px; color: #6e7781; }
.bar { display: inline-block; height: 10px; border-radius: 3px; min-width: 2px; }
.bar.gray { background: #afb8c1; } .bar.green { background: #4ac26b; } .bar.red { background: #ff8182; }
.bar-num { color: #57606a; font-variant-numeric: tabular-nums; }
.gate { border-left: 3px solid #cf222e; background: #fff5f5; padding: 8px 12px; margin: 6px 0; border-radius: 4px; }
.gate.passed { border-color: #1a7f37; background: #f0fff4; }
.gates ul, .route ul { margin: 4px 0 0 18px; padding: 0; font-size: 13px; }
.notes { font-size: 12px; color: #6e7781; margin: 10px 0 0 18px; padding: 0; }
.skills { display: flex; flex-wrap: wrap; gap: 10px; }
.skill { background: #fff; border: 1px solid #d0d7de; border-radius: 8px; padding: 10px 14px; max-width: 320px; }
.skill p { margin: 4px 0 0; font-size: 13px; color: #57606a; }
.attic { margin-left: 8px; font-size: 11px; color: #9a6700; }
table { width: 100%; border-collapse: collapse; background: #fff; border: 1px solid #d0d7de; border-radius: 8px; }
th, td { text-align: left; padding: 7px 10px; border-bottom: 1px solid #eaeef2; font-size: 13px; }
th { background: #f6f8fa; font-weight: 600; }
footer { margin-top: 40px; font-size: 12px; }
"""
