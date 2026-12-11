"""Render ``reports/evolution-diff.md``: the evidence page for one lesson.

Every number here is folded from the event spine by the eval engine; the diff
only subtracts. The report states which skill was measured, where it came from,
and what the A/B actually compared — so a reader can re-run it.
"""

from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from ..eval.report import environment_meta

_REPO_ROOT = Path(__file__).resolve().parents[3]

_SIMULATED_NOTE = (
    "> **注意：本次 A/B 跑在 `simulated` 运行时上。** 模拟器是确定性的，"
    "加载 Skill 不会改变它的输出，所以 Δ 恒为 0——这证明的是流水线能跑通，"
    "**不是**技能无效。要看到真实效果：`--runtime octop --model <model>`。"
)


def report_meta(evolution: Any, *, suite: str, spec: Any, registry: Any) -> dict[str, Any]:
    meta = environment_meta(runtime=spec.label(), model=spec.model or "-", suite=suite, root=_REPO_ROOT)
    meta["skills"] = [draft.slug for draft in evolution.skills]
    if getattr(evolution, "reused_skill", None):
        meta["reused_skill"] = evolution.reused_skill
    meta["verdict"] = evolution.verdict
    meta["run_dir"] = str(evolution.run_dir or "")
    route_mode = getattr(evolution, "route_mode", "off")
    if route_mode != "off":
        events = list(getattr(evolution, "route_events", []) or [])
        meta["route_mode"] = route_mode
        meta["staged_attempts"] = sum(1 for event in events if event.get("staged"))
    return meta


def render_diff(evolution: Any, *, suite: str, spec: Any, registry: Any) -> str:
    meta = report_meta(evolution, suite=suite, spec=spec, registry=registry)
    reused = getattr(evolution, "reused_skill", None)
    skill_label = "复用的 Skill" if reused else "生成的 Skill"
    lines: list[str] = [
        "# 进化对比报告（with-skill vs without-skill）",
        "",
        "| 项目 | 值 |",
        "|---|---|",
        f"| 运行时 | `{meta['runtime']}` |",
        f"| 模型 | `{meta['model']}` |",
        f"| 用例集 | `{meta['suite']}` |",
        f"| 技能注入 | {_route_label(getattr(evolution, 'route_mode', 'off'))} |",
        f"| 门禁 | {_gate_label(evolution)} |",
        f"| {skill_label} | {', '.join(f'`{s}`' for s in meta['skills']) or '（无）'} |",
        f"| 生成时间 | {meta['generated_at']} |",
        f"| git | `{meta['git_sha']}` |",
        "",
        "## 学到了什么" if not reused else "## 被复用的技能",
        "",
    ]
    if not evolution.skills:
        lines += ["本次没有提取到可用技能。", ""]
    for draft in evolution.skills:
        source = draft.provenance or {}
        lines += [
            f"### `{draft.slug}` — {draft.name}",
            "",
            f"- 描述：{draft.description or '（无）'}",
            f"- 来源：case=`{source.get('case', '-')}` step=`{source.get('step', '-')}` "
            f"attempts={source.get('attempts', '-')} thread=`{source.get('thread_id', '-')}`",
            f"- 文件：`skills/{draft.slug}/SKILL.md`",
            "",
        ]

    if evolution.gates:
        lines += [
            "## 安装期门禁（EVAL.json）",
            "",
            "| skill | 门禁用例 | 结果 | tokens 基线→门禁 |",
            "|---|---|---|---|",
        ]
        for gate_outcome in evolution.gates:
            lines.append(
                f"| `{gate_outcome.slug}` | `{gate_outcome.spec.case}` | "
                f"{'PASS' if gate_outcome.passed else 'REJECTED'} | "
                f"{gate_outcome.baseline_tokens}→{gate_outcome.gate_tokens} |",
            )
        for gate_outcome in evolution.gates:
            if gate_outcome.reasons:
                lines.append(f"- `{gate_outcome.slug}`：{'；'.join(gate_outcome.reasons)}")
        lines.append("")

    lines += [
        "## 逐用例对比",
        "",
        "| case | 结果 无/有 | tokens 无 | tokens 有 | Δtokens | Δ% | turns 无 | turns 有 | Δturns |",
        "|---|---|---|---|---|---|---|---|---|",
    ]
    for row in evolution.comparisons:
        pct = "" if row.tokens_pct is None else f"{row.tokens_pct:+.1f}%"
        lines.append(
            "| {case} | {a}/{b} | {tw} | {th} | {dt} | {pct} | {uw} | {uh} | {du} |".format(
                case=f"`{row.case_id}`",
                a="PASS" if row.ok_without else "FAIL",
                b="PASS" if row.ok_with else "FAIL",
                tw=row.tokens_without,
                th=row.tokens_with,
                dt=f"{row.tokens_delta:+d}",
                pct=pct,
                uw=row.turns_without,
                uh=row.turns_with,
                du=f"{row.turns_delta:+d}",
            ),
        )
    total_tokens = evolution.tokens_with - evolution.tokens_without
    total_turns = evolution.turns_with - evolution.turns_without
    lines += [
        f"| **合计** | {_rate(evolution.baseline)}/{_rate(evolution.evolved)} | "
        f"{evolution.tokens_without} | {evolution.tokens_with} | {total_tokens:+d} | "
        f"{_pct(total_tokens, evolution.tokens_without)} | {evolution.turns_without} | "
        f"{evolution.turns_with} | {total_turns:+d} |",
        "",
        "## 判定",
        "",
        f"**{evolution.verdict}**",
        "",
    ]
    if evolution.notes:
        lines += ["备注：", ""]
        lines += [f"- {note}" for note in evolution.notes]
        lines.append("")

    lines += [
        "## 读数须知",
        "",
        "- 数字来自 `event` 主链折叠（`collect_metrics`），不是估算；每个用例的 ledger 在 "
        f"`{meta['run_dir'] or '-'}/` 下，可逐条核对。",
    ]
    if reused:
        lines.append(
            "- baseline 跑在技能目录为空的工作区；with-skill 跑在重新装入同一份 Skill 之后"
            "（本轮不重新蒸馏）。两轮唯一变量仍是这份技能的在场，因此适合复测噪声。"
        )
    else:
        lines.append("- baseline 跑在技能目录为空的工作区；with-skill 跑在装入新 Skill 之后。两轮唯一变量就是技能。")
    if getattr(evolution, "route_mode", "off") != "off":
        lines.append(
            "- 技能注入按任务形态路由：`single-step` 这类首试即成功的单步任务在**技能目录为空**的"
            "工作区里运行，其 Δtokens 应≈0；只有需要续跑/重试的尝试才看得到技能文本。"
            "因此收益应集中在多步用例上，而单步用例不再承担技能文本税。"
        )
    lines += [
        "- 技能生效路径：上游 skills 中间件把 `skills/<slug>/SKILL.md` 注入系统提示，"
        "Agent 的行为变化才会体现在 turns / tokens 上。",
        "",
    ]
    if spec.kind == "simulated":
        lines += [_SIMULATED_NOTE, ""]
    else:
        lines += [
            "> 真实模型的随机性意味着单次 A/B 有噪声；结论以 tokens 与 turns 的方向一致为准，"
            "必要时多跑几轮取中位数。",
            "",
        ]
    return "\n".join(lines)


def write_diff(
    evolution: Any,
    *,
    suite: str,
    spec: Any,
    registry: Any,
    reports_dir: str | Path,
    stem: str = "evolution-diff",
) -> tuple[Path, Path]:
    out = Path(reports_dir)
    out.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    md_path = out / f"{stem}.md"
    json_path = out / f"{stem}-{stamp}.json"
    md_path.write_text(render_diff(evolution, suite=suite, spec=spec, registry=registry), encoding="utf-8")
    payload = {
        "meta": report_meta(evolution, suite=suite, spec=spec, registry=registry),
        "verdict": evolution.verdict,
        "skills": [
            {"slug": draft.slug, "name": draft.name, "description": draft.description,
             "provenance": dict(draft.provenance)}
            for draft in evolution.skills
        ],
        "cases": [
            {
                "case_id": row.case_id,
                "ok_without": row.ok_without,
                "ok_with": row.ok_with,
                "tokens_without": row.tokens_without,
                "tokens_with": row.tokens_with,
                "turns_without": row.turns_without,
                "turns_with": row.turns_with,
                "wall_ms_without": row.wall_ms_without,
                "wall_ms_with": row.wall_ms_with,
            }
            for row in evolution.comparisons
        ],
        "baseline": evolution.baseline.suite.as_dict(),
        "evolved": evolution.evolved.suite.as_dict(),
        "gate": [outcome.to_dict() for outcome in evolution.gates],
        "notes": evolution.notes,
    }
    if getattr(evolution, "route_mode", "off") != "off":
        payload["route"] = {
            "mode": evolution.route_mode,
            "events": list(getattr(evolution, "route_events", []) or []),
        }
    json_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    return md_path, json_path


def _rate(result: Any) -> str:
    return f"{result.suite.success_rate:.0%}"


def _pct(delta: int, base: int) -> str:
    if not base:
        return "-"
    return f"{delta / base * 100:+.1f}%"


def _route_label(route_mode: str) -> str:
    labels = {
        "off": "全部调用",
        "shape": "多步/重试任务（shape 路由）",
        "late": "续跑线程的第二次起（late 路由）",
        "retry": "仅重试尝试（retry 路由）",
    }
    return labels.get(route_mode, route_mode)


def _gate_label(evolution: Any) -> str:
    gates = list(getattr(evolution, "gates", []) or [])
    if not gates:
        return "未执行（`--no-gate`、复用模式或无可蒸馏技能）"
    rejected = [gate for gate in gates if not gate.passed]
    if rejected:
        return f"拒绝 {len(rejected)}/{len(gates)}：" + "；".join(
            f"`{gate.slug}` {'；'.join(gate.reasons)}" for gate in rejected
        )
    return "全部通过（" + "；".join(f"`{gate.slug}` {gate.spec.case}" for gate in gates) + "）"
