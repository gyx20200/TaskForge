"""Skill Evolution Engine tests: registry mechanics + a full simulated A/B.

The A/B test is deliberately end-to-end: baseline run → extraction from the
baseline ledgers → install → evolved run → diff report. It exercises every
piece the CLI does, without an LLM.
"""

from __future__ import annotations

import json
import shutil
import unittest
import uuid
from pathlib import Path

from taskforge.cli import filter_cases
from taskforge.modules.eval import RuntimeSpec, get_suite, run_suite
from taskforge.modules.evolution import (
    ExperienceExtractor,
    SkillDraft,
    SkillRegistry,
    TemplateDistiller,
    TraceRecord,
    collect_from_dirs,
    run_evolution,
)
from taskforge.modules.evolution.distill import _build_prompt, _sanitize_slug, parse_skill_json
from taskforge.modules.evolution.gate import GateSpec, evaluate_gate, load_spec, write_spec
from taskforge.modules.evolution.report import write_diff
from taskforge.modules.evolution.router import SkillRouter
from taskforge.modules.eval.metrics import TaskMetrics

_TMP_BASE = Path(__file__).resolve().parents[1] / ".tmp" / "evolution-tests"


def _record(case_id: str = "case-a", **overrides: object) -> TraceRecord:
    values: dict[str, object] = {
        "case_id": case_id,
        "task_id": "task_1",
        "goal": "collect the facts",
        "step_name": "compose_report",
        "attempts": 1,
        "output": {"artifact": "report.md"},
        "retried": False,
        "tokens": 120,
        "thread_id": "tf-task_1-r1",
    }
    values.update(overrides)
    return TraceRecord(**values)  # type: ignore[arg-type]


class _TempCase(unittest.TestCase):
    def setUp(self) -> None:
        # Plain mkdir, not tempfile.TemporaryDirectory: on hardened Windows
        # setups mkdtemp's 0o700 ACL locks the creating process out again.
        self.tmp = _TMP_BASE / f"{uuid.uuid4().hex[:10]}"
        self.tmp.mkdir(parents=True)

    def tearDown(self) -> None:
        shutil.rmtree(self.tmp, ignore_errors=True)


class SkillRegistryTests(_TempCase):
    def test_duplicate_slugs_are_suffixed_not_overwritten(self) -> None:
        registry = SkillRegistry(self.tmp / "skills")
        drafts = [
            SkillDraft(slug="case-a-compose-report", name="A report", description="d", body="# body a"),
            SkillDraft(slug="case-b-compose-report", name="B report", description="d", body="# body b"),
        ]
        registry.install(drafts[0])
        registry.install(drafts[1])
        self.assertEqual(registry.active_slugs(), ["case-a-compose-report", "case-b-compose-report"])

    def test_install_writes_octop_skill_format_and_round_trips(self) -> None:
        registry = SkillRegistry(self.tmp / "skills")
        draft = ExperienceExtractor(TemplateDistiller()).extract([_record()], limit=1)[0]
        path = registry.install(draft)

        text = path.read_text(encoding="utf-8")
        self.assertTrue(text.startswith("---\nname: "))
        self.assertIn(draft.description, text)
        self.assertIn("## Procedure", text)
        self.assertEqual(draft.provenance["case"], "case-a")

        loaded = registry.load_draft(draft.slug)
        self.assertIsNotNone(loaded)
        self.assertEqual(loaded.slug, draft.slug)
        self.assertEqual(loaded.provenance["task_id"], "task_1")

    def test_stash_hides_skills_and_restore_brings_them_back(self) -> None:
        registry = SkillRegistry(self.tmp / "skills")
        draft = ExperienceExtractor(TemplateDistiller()).extract([_record()], limit=1)[0]
        registry.install(draft)

        stash = registry.stash(tag="ab")
        self.assertIsNotNone(stash)
        self.assertEqual(registry.active_slugs(), [])
        self.assertTrue(list(stash.rglob("SKILL.md")))

        registry.restore(stash)
        self.assertEqual(registry.active_slugs(), [draft.slug])

    def test_rollback_moves_skill_to_attic(self) -> None:
        registry = SkillRegistry(self.tmp / "skills")
        draft = ExperienceExtractor(TemplateDistiller()).extract([_record()], limit=1)[0]
        registry.install(draft)

        attic = registry.rollback(draft.slug)
        self.assertIsNotNone(attic)
        self.assertTrue(attic.is_dir())
        self.assertEqual(registry.active_slugs(), [])
        self.assertFalse(registry.root.joinpath(draft.slug).exists())


class DistillParsingTests(unittest.TestCase):
    def test_parse_skill_json_accepts_fenced_and_bare_shapes(self) -> None:
        fenced = '```json\n{"skills": [{"slug": "x-y", "name": "X", "description": "d", "body": "# b"}]}\n```'
        drafts = parse_skill_json(fenced)
        self.assertEqual(len(drafts), 1)
        self.assertEqual(drafts[0].slug, "x-y")

        bare = json.dumps([{"slug": "p-q", "name": "P", "description": "d", "body": "# b"}])
        self.assertEqual(parse_skill_json(bare)[0].slug, "p-q")

        self.assertEqual(parse_skill_json("not json"), [])

    def test_slug_sanitizer_makes_names_spec_compliant(self) -> None:
        self.assertEqual(_sanitize_slug("Two Step!"), "two-step")
        self.assertEqual(_sanitize_slug("  My_Skill  "), "my-skill")
        self.assertEqual(_sanitize_slug("中文技能"), "")

    def test_parse_skill_json_sanitizes_noncompliant_fields(self) -> None:
        drafts = parse_skill_json(
            json.dumps({"slug": "", "name": "Two Step Recovery", "description": "d", "body": "# b"})
        )
        self.assertEqual(drafts[0].slug, "two-step-recovery")
        self.assertEqual(drafts[0].name, "two-step-recovery")

        # A model that answers a non-ASCII name still yields a valid skill: the
        # slug becomes the name, because sanitizing the name would leave "".
        drafts = parse_skill_json(
            json.dumps({"slug": "retry-first", "name": "重试优先", "description": "d", "body": "# b"})
        )
        self.assertEqual(drafts[0].slug, "retry-first")
        self.assertEqual(drafts[0].name, "retry-first")

    def test_distill_prompt_keeps_its_json_example_verbatim(self) -> None:
        prompt = _build_prompt([_record()])
        # A .format()-based fill would try to read `{slug}` and raise KeyError.
        self.assertIn('"slug": "kebab-case-slug"', prompt)
        self.assertIn("compose_report", prompt)
        self.assertNotIn("{digest}", prompt)


class SimulatedAbTests(_TempCase):
    def test_ab_is_deterministic_and_keeps_the_skill(self) -> None:
        registry = SkillRegistry(self.tmp / "skills")
        spec = RuntimeSpec(kind="simulated")
        evolution = run_evolution(
            get_suite("baseline"),
            spec,
            registry=registry,
            distiller=TemplateDistiller(),
            runs_root=self.tmp / "runs",
            log=lambda _line: None,
        )

        self.assertTrue(evolution.evolved.ok, [r.detail for r in evolution.evolved.results if not r.ok])
        self.assertEqual(
            [row.case_id for row in evolution.comparisons],
            ["crash-recovery", "failure-path", "single-step", "two-step"],
        )
        self.assertEqual(len(evolution.skills), 1)
        self.assertEqual(registry.active_slugs(), [evolution.skills[0].slug])

        # The simulator is deterministic: the same work costs the same tokens.
        self.assertEqual(evolution.tokens_with, evolution.tokens_without)
        self.assertEqual(evolution.turns_with, evolution.turns_without)
        self.assertEqual(evolution.verdict, "NEUTRAL: no measurable change")

        md_path, json_path = write_diff(
            evolution,
            suite="baseline",
            spec=spec,
            registry=registry,
            reports_dir=self.tmp / "reports",
        )
        md = md_path.read_text(encoding="utf-8")
        self.assertIn("进化对比报告", md)
        self.assertIn(evolution.skills[0].slug, md)
        self.assertIn("模拟器", md)  # the simulated caveat must be stated, not hidden
        payload = json.loads(json_path.read_text(encoding="utf-8"))
        self.assertEqual(payload["verdict"], evolution.verdict)
        self.assertEqual(len(payload["cases"]), 4)

    def test_collect_reads_the_retried_step_from_a_real_ledger(self) -> None:
        case = next(case for case in get_suite("baseline") if case.case_id == "crash-recovery")
        run_suite([case], RuntimeSpec(kind="simulated"), self.tmp / "crash", log=lambda _line: None)

        records = collect_from_dirs([self.tmp / "crash" / case.case_id])
        retried = [record for record in records if record.retried]
        self.assertTrue(retried)
        self.assertEqual(retried[0].step_name, "compose_report")
        self.assertGreaterEqual(retried[0].attempts, 2)


class ReuseSkillTests(_TempCase):
    def test_reuse_mode_measures_the_existing_skill_without_distilling(self) -> None:
        registry = SkillRegistry(self.tmp / "skills")
        registry.install(SkillDraft(slug="existing-skill", name="Two Step", description="d", body="# keep"))

        class ExplodingDistiller:
            def distill(self, records: object) -> str:  # pragma: no cover - must never run
                raise AssertionError("reuse mode must not distil")

        evolution = run_evolution(
            get_suite("baseline"),
            RuntimeSpec(kind="simulated"),
            registry=registry,
            distiller=ExplodingDistiller(),
            runs_root=self.tmp / "runs",
            reuse_skill="existing-skill",
            log=lambda _line: None,
        )

        self.assertEqual(evolution.reused_skill, "existing-skill")
        self.assertEqual([draft.slug for draft in evolution.skills], ["existing-skill"])
        self.assertEqual(evolution.verdict, "NEUTRAL: no measurable change")
        self.assertEqual(registry.active_slugs(), ["existing-skill"])

        # The loaded draft is re-rendered through the spec rules, so a legacy
        # title-case name becomes a compliant lowercase id.
        text = (registry.root / "existing-skill" / "SKILL.md").read_text(encoding="utf-8")
        self.assertIn('name: "two-step"', text)

        md_path, _ = write_diff(
            evolution,
            suite="baseline",
            spec=RuntimeSpec(kind="simulated"),
            registry=registry,
            reports_dir=self.tmp / "reports",
        )
        self.assertIn("复用的 Skill", md_path.read_text(encoding="utf-8"))

    def test_reuse_mode_rejects_an_unknown_slug(self) -> None:
        registry = SkillRegistry(self.tmp / "skills")
        with self.assertRaises(ValueError):
            run_evolution(
                get_suite("baseline"),
                RuntimeSpec(kind="simulated"),
                registry=registry,
                distiller=TemplateDistiller(),
                runs_root=self.tmp / "runs",
                reuse_skill="does-not-exist",
                log=lambda _line: None,
            )


class SkillRoutingTests(_TempCase):
    def test_shape_mode_keeps_single_step_runs_clean_and_injects_multi_step_runs(self) -> None:
        registry = SkillRegistry(self.tmp / "skills")
        registry.install(SkillDraft(slug="lesson", name="lesson", description="d", body="# body"))
        router = SkillRouter(registry.root, mode="shape")

        router.prepare_case("single-step", total_steps=1)
        self.assertEqual(registry.active_slugs(), [])
        self.assertEqual(router.apply("collect_data", 1, thread_id="t1"), [])
        self.assertEqual(registry.active_slugs(), [])

        router.prepare_case("two-step", total_steps=2)
        self.assertEqual(router.apply("collect_data", 1, thread_id="t2"), ["lesson"])
        self.assertEqual(registry.active_slugs(), ["lesson"])

        router.finish()  # the workspace must look untouched after the round
        self.assertEqual(registry.active_slugs(), ["lesson"])

    def test_late_mode_injects_from_the_second_dispatch_of_a_thread(self) -> None:
        registry = SkillRegistry(self.tmp / "skills")
        registry.install(SkillDraft(slug="lesson", name="lesson", description="d", body="# body"))
        router = SkillRouter(registry.root, mode="late")
        router.prepare_case("two-step", total_steps=2)

        self.assertEqual(router.apply("collect_data", 1, thread_id="t1"), [])
        self.assertEqual(router.apply("compose_report", 1, thread_id="t1"), ["lesson"])
        self.assertEqual(router.apply("compose_report", 2, thread_id="t1"), ["lesson"])

    def test_routed_ab_injects_by_task_shape(self) -> None:
        registry = SkillRegistry(self.tmp / "skills")
        registry.install(SkillDraft(slug="existing-skill", name="existing", description="d", body="# body"))
        evolution = run_evolution(
            get_suite("baseline"),
            RuntimeSpec(kind="simulated"),
            registry=registry,
            distiller=TemplateDistiller(),
            runs_root=self.tmp / "runs",
            reuse_skill="existing-skill",
            route_skills="shape",
            log=lambda _line: None,
        )

        self.assertEqual(evolution.route_mode, "shape")
        staged_cases = {str(event["case"]) for event in evolution.route_events if event["staged"]}
        self.assertIn("crash-recovery", staged_cases)  # multi-step: needs continuity
        self.assertIn("two-step", staged_cases)
        self.assertNotIn("single-step", staged_cases)  # one-step: the lesson is noise there
        # Routing never leaves the workspace in a stashed state.
        self.assertEqual(registry.active_slugs(), ["existing-skill"])

        md_path, _ = write_diff(
            evolution,
            suite="baseline",
            spec=RuntimeSpec(kind="simulated"),
            registry=registry,
            reports_dir=self.tmp / "reports",
        )
        md = md_path.read_text(encoding="utf-8")
        self.assertIn("多步/重试任务（shape 路由）", md)
        self.assertIn("技能注入按任务形态路由", md)

    def test_routed_ab_rejects_an_unknown_mode(self) -> None:
        registry = SkillRegistry(self.tmp / "skills")
        with self.assertRaises(ValueError):
            run_evolution(
                get_suite("baseline"),
                RuntimeSpec(kind="simulated"),
                registry=registry,
                distiller=TemplateDistiller(),
                runs_root=self.tmp / "runs",
                route_skills="always",
                log=lambda _line: None,
            )


class CaseSelectionTests(_TempCase):
    def test_filter_keeps_selector_order_and_rejects_unknown_names(self) -> None:
        cases = get_suite("baseline")
        picked = filter_cases(cases, "two-step, crash-recovery")
        self.assertEqual([case.case_id for case in picked], ["two-step", "crash-recovery"])
        self.assertEqual(len(filter_cases(cases, "")), len(cases))
        self.assertEqual([case.case_id for case in filter_cases(cases, "single-step")], ["single-step"])

        with self.assertRaises(SystemExit) as ctx:
            filter_cases(cases, "nope")
        self.assertIn("available:", str(ctx.exception))


class GateTests(_TempCase):
    """The install-time gate: one real case decides whether a skill ships."""

    def _metrics(self, *, tokens: int, turns: int, status: str = "succeeded") -> TaskMetrics:
        return TaskMetrics(
            task_id="gate-task",
            case_id="crash-recovery",
            status=status,
            ok=status == "succeeded",
            tokens=tokens,
            turns=turns,
        )

    def test_spec_round_trips_through_eval_json(self) -> None:
        skill_dir = self.tmp / "skills" / "gate-skill"
        skill_dir.mkdir(parents=True)
        spec = GateSpec.for_case("two-step")
        write_spec(skill_dir, spec)
        self.assertEqual(json.loads((skill_dir / "EVAL.json").read_text(encoding="utf-8")), spec.to_dict())
        self.assertEqual(load_spec(skill_dir), spec)

    def test_gate_accepts_within_contract_and_rejects_blowups(self) -> None:
        spec = GateSpec.for_case("crash-recovery")
        baseline = self._metrics(tokens=40000, turns=3)

        passed = evaluate_gate(slug="s", spec=spec, baseline=baseline, gate=self._metrics(tokens=30000, turns=3))
        self.assertTrue(passed.passed)
        self.assertEqual(passed.tokens_delta, -10000)

        over = evaluate_gate(slug="s", spec=spec, baseline=baseline, gate=self._metrics(tokens=47000, turns=3))
        self.assertFalse(over.passed)
        self.assertIn("tokens", "；".join(over.reasons))

        wrong_outcome = evaluate_gate(
            slug="s", spec=spec, baseline=baseline, gate=self._metrics(tokens=100, turns=1, status="failed"),
        )
        self.assertFalse(wrong_outcome.passed)
        self.assertIn("failed", "；".join(wrong_outcome.reasons))

        extra_turns = evaluate_gate(slug="s", spec=spec, baseline=baseline, gate=self._metrics(tokens=30000, turns=4))
        self.assertFalse(extra_turns.passed)
        self.assertIn("turns", "；".join(extra_turns.reasons))

    def test_gate_tolerates_ten_percent_over_baseline(self) -> None:
        spec = GateSpec.for_case("crash-recovery")
        outcome = evaluate_gate(
            slug="s",
            spec=spec,
            baseline=self._metrics(tokens=40000, turns=3),
            gate=self._metrics(tokens=44000, turns=3),
        )
        self.assertTrue(outcome.passed)
        self.assertAlmostEqual(outcome.token_ratio or 0, 1.1)

    def test_gate_ratios_are_configurable(self) -> None:
        spec = GateSpec.for_case("crash-recovery", token_ratio=0.5, turns_ratio=0.9)
        self.assertEqual(spec.to_dict()["max_token_ratio"], 0.5)
        self.assertEqual(spec.to_dict()["max_turns_ratio"], 0.9)
        outcome = evaluate_gate(
            slug="s",
            spec=spec,
            baseline=self._metrics(tokens=40000, turns=3),
            gate=self._metrics(tokens=40000, turns=3),
        )
        self.assertFalse(outcome.passed)
        self.assertIn("0.5", "；".join(outcome.reasons))

    def test_learned_skill_ships_eval_contract_and_report_section(self) -> None:
        registry = SkillRegistry(self.tmp / "skills")
        evolution = run_evolution(
            get_suite("baseline"),
            RuntimeSpec(kind="simulated"),
            registry=registry,
            distiller=TemplateDistiller(),
            runs_root=self.tmp / "runs",
            log=lambda _line: None,
        )

        self.assertEqual(len(evolution.gates), 1)
        gate = evolution.gates[0]
        self.assertTrue(gate.passed, gate.reasons)
        self.assertEqual(gate.spec.case, "crash-recovery")  # the lesson case
        self.assertTrue((registry.root / gate.slug / "EVAL.json").is_file())

        md_path, json_path = write_diff(
            evolution,
            suite="baseline",
            spec=RuntimeSpec(kind="simulated"),
            registry=registry,
            reports_dir=self.tmp / "reports",
        )
        md = md_path.read_text(encoding="utf-8")
        self.assertIn("安装期门禁", md)
        self.assertIn("全部通过", md)
        payload = json.loads(json_path.read_text(encoding="utf-8"))
        self.assertEqual(payload["gate"][0]["slug"], gate.slug)

    def test_no_gate_skips_the_contract(self) -> None:
        registry = SkillRegistry(self.tmp / "skills")
        evolution = run_evolution(
            get_suite("baseline"),
            RuntimeSpec(kind="simulated"),
            registry=registry,
            distiller=TemplateDistiller(),
            runs_root=self.tmp / "runs",
            gate=False,
            log=lambda _line: None,
        )
        self.assertEqual(evolution.gates, [])
        self.assertEqual(len(evolution.skills), 1)
        self.assertFalse((registry.root / evolution.skills[0].slug / "EVAL.json").exists())


class RouteDefaultTests(unittest.TestCase):
    def test_cli_defaults_to_shape_routing(self) -> None:
        from taskforge.cli import build_parser

        self.assertEqual(build_parser().parse_args(["evolve"]).route_skills, "shape")
        self.assertEqual(build_parser().parse_args(["evolve", "--route-skills", "off"]).route_skills, "off")
