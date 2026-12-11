"""Tests for the read-only dashboard.

The dashboard is a *view*: these tests pin the folded dict (structure and
numbers), the CLI wiring, and the two things a demo depends on — gate
rejections stay visible, and page content is HTML-escaped.
"""

from __future__ import annotations

import json
import shutil
import unittest
import uuid
from pathlib import Path

from taskforge.cli import main
from taskforge.core.db import connect, init_schema
from taskforge.dashboard import collect_dashboard, render_html

_TMP_BASE = Path(__file__).resolve().parents[1] / ".tmp" / "dashboard-tests"


class _TempCase(unittest.TestCase):
    def setUp(self) -> None:
        # Plain mkdir, not tempfile.TemporaryDirectory: on hardened Windows
        # setups mkdtemp's 0o700 ACL locks the creating process out again.
        self.root = _TMP_BASE / uuid.uuid4().hex[:10]
        self.root.mkdir(parents=True)
        self.reports = self.root / "reports"
        self.reports.mkdir()

    def tearDown(self) -> None:
        shutil.rmtree(self.root, ignore_errors=True)

    def report(self, name: str, **fields: object) -> Path:
        path = self.reports / f"{name}.json"
        path.write_text(json.dumps(fields), encoding="utf-8")
        return path


class CollectTests(_TempCase):
    def _evolution(self, name: str, verdict: str, cases: list[dict], *, gate=None, route=None) -> None:
        self.report(
            name,
            verdict=verdict,
            meta={"runtime": "octop:x", "model": "m", "suite": "baseline", "route_mode": "shape"},
            baseline={"tokens_total": sum(c["tokens_without"] for c in cases), "turns_avg": 2},
            evolved={"tokens_total": sum(c["tokens_with"] for c in cases), "turns_avg": 2},
            cases=cases,
            skills=[],
            notes=[],
            gate=gate,
            route=route,
        )

    def test_improved_report_folds_deltas(self) -> None:
        self._evolution(
            "improved",
            "IMPROVED: fewer tokens and no more turns",
            [
                {"case_id": "a", "tokens_without": 1000, "tokens_with": 800, "turns_without": 2, "turns_with": 2},
                {"case_id": "b", "tokens_without": 500, "tokens_with": 500, "turns_without": 1, "turns_with": 1},
            ],
        )
        data = collect_dashboard(self.reports)
        report = data["reports"][0]
        self.assertEqual(report["verdict_kind"], "IMPROVED")
        self.assertEqual(report["totals"]["delta_tokens"], -200)
        self.assertEqual(report["totals"]["delta_pct"], -13.3)
        self.assertEqual(report["cases"][0]["delta_tokens"], -200)
        self.assertEqual(data["summary"]["IMPROVED"], 1)
        self.assertEqual(data["summary"]["gate_rejected"], 0)

    def test_regression_is_flagged_not_hidden(self) -> None:
        self._evolution(
            "regressed",
            "REGRESSED: more tokens and no fewer turns",
            [{"case_id": "a", "tokens_without": 100, "tokens_with": 150, "turns_without": 1, "turns_with": 1}],
        )
        data = collect_dashboard(self.reports)
        report = data["reports"][0]
        self.assertEqual(report["verdict_kind"], "REGRESSED")
        self.assertGreater(report["totals"]["delta_tokens"], 0)
        self.assertEqual(data["summary"]["REGRESSED"], 1)

    def test_gate_rejection_survives(self) -> None:
        self._evolution(
            "gated",
            "NEUTRAL: gate rejected the learned skill (with-skill arm not run)",
            [{"case_id": "a", "tokens_without": 100, "tokens_with": 100, "turns_without": 1, "turns_with": 1}],
            gate=[{"slug": "leak", "passed": False, "headline": "rejected: tokens over ratio", "reasons": ["tokens 150 > 110"]}],
        )
        data = collect_dashboard(self.reports)
        gate = data["reports"][0]["gates"][0]
        self.assertFalse(gate["passed"])
        self.assertEqual(gate["slug"], "leak")
        self.assertEqual(data["summary"]["gate_rejected"], 1)
        page = render_html(data)
        self.assertIn("leak", page)
        self.assertIn("tokens 150 &gt; 110", page)

    def test_eval_suite_reports_are_skipped(self) -> None:
        self.report("suite", meta={"runtime": "simulated"}, summary={"success_rate": 1.0})
        self.assertIsInstance(json.loads((self.reports / "suite.json").read_text()), dict)
        self.assertEqual(collect_dashboard(self.reports)["reports"], [])

    def test_route_and_skill_metadata_kept(self) -> None:
        self._evolution(
            "routed",
            "IMPROVED: fewer tokens and no more turns",
            [{"case_id": "a", "tokens_without": 10, "tokens_with": 9, "turns_without": 1, "turns_with": 1}],
            route={"mode": "shape", "events": [{"case": "a", "step": "s", "attempt": 1, "staged": ["k"]}]},
        )
        report = collect_dashboard(self.reports)["reports"][0]
        self.assertEqual(report["route_mode"], "shape")
        self.assertEqual(report["route_events"][0]["staged"], ["k"])

    def test_page_chrome_is_chinese(self) -> None:
        self._evolution(
            "localized",
            "REGRESSED: more tokens and no fewer turns",
            [{"case_id": "a", "tokens_without": 100, "tokens_with": 150, "turns_without": 1, "turns_with": 1}],
            gate=[{"slug": "leak", "passed": False, "headline": "h", "reasons": ["tokens 150 > 110"]}],
        )
        page = render_html(collect_dashboard(self.reports))
        for text in ("TaskForge 数据看板", "报告总数", "实验报告详情", "基线（无技能）", "Token 变化", "安装期门禁"):
            self.assertIn(text, page)
        self.assertIn("退化", page)
        self.assertIn("拒绝", page)


class LedgerTests(_TempCase):
    def _ledger(self, title: str = "Demo task") -> Path:
        db = self.root / "ledger.db"
        conn = connect(str(db))
        init_schema(conn)
        conn.execute(
            "INSERT INTO task (task_id,title,goal,status,tags,created_at,updated_at) VALUES (?,?,?,?,?,?,?)",
            ("t1", title, "goal", "succeeded", "[]", "2026-12-11T00:00:00Z", "2026-12-11T00:00:05Z"),
        )
        conn.execute(
            "INSERT INTO task_run (run_id,task_id,attempt_no,status,thread_id,plan,created_at) "
            "VALUES (?,?,?,?,?,?,?)",
            ("r1", "t1", 1, "succeeded", "tf-t1-r1", "[]", "2026-12-11T00:00:00Z"),
        )
        conn.execute(
            "INSERT INTO step (step_id,run_id,seq,name,kind,status,depends_on,input,attempt_count,created_at,updated_at) "
            "VALUES (?,?,?,?,?,?,?,?,?,?,?)",
            ("s1", "r1", 1, "collect_data", "agent", "succeeded", "[]", "{}", 2,
             "2026-12-11T00:00:00Z", "2026-12-11T00:00:05Z"),
        )
        conn.execute(
            "INSERT INTO attempt (attempt_id,run_id,step_id,attempt_no,status,thread_id,started_at) "
            "VALUES (?,?,?,?,?,?,?)",
            ("a1", "r1", "s1", 1, "succeeded", "tf-t1-r1", "2026-12-11T00:00:00Z"),
        )
        conn.commit()
        conn.close()
        return db

    def test_tasks_are_read_only_and_folded(self) -> None:
        db = self._ledger()
        data = collect_dashboard(self.reports, db)
        self.assertTrue(data["tasks"]["available"])
        task = data["tasks"]["tasks"][0]
        self.assertEqual(task["steps_done"], 1)
        self.assertEqual(task["steps_total"], 1)
        self.assertEqual(task["attempts"], 1)
        self.assertEqual(task["status"], "succeeded")

    def test_missing_ledger_degrades(self) -> None:
        data = collect_dashboard(self.reports, self.root / "nope.db")
        self.assertFalse(data["tasks"]["available"])
        self.assertIn("不存在", data["tasks"]["reason"])
        self.assertIn("账本", render_html(data))

    def test_page_escapes_html(self) -> None:
        db = self._ledger(title="<script>alert(1)</script>")
        page = render_html(collect_dashboard(self.reports, db))
        self.assertNotIn("<script>alert(1)</script>", page)
        self.assertIn("&lt;script&gt;", page)


class CliTests(_TempCase):
    def test_cli_writes_dashboard(self) -> None:
        self.report(
            "one",
            verdict="IMPROVED: fewer tokens and no more turns",
            meta={},
            baseline={"tokens_total": 10, "turns_avg": 1},
            evolved={"tokens_total": 9, "turns_avg": 1},
            cases=[{"case_id": "c", "tokens_without": 10, "tokens_with": 9, "turns_without": 1, "turns_with": 1}],
        )
        out = self.root / "out" / "dashboard.html"
        rc = main(["dashboard", "--reports", str(self.reports), "--out", str(out)])
        self.assertEqual(rc, 0)
        self.assertTrue(out.is_file())
        self.assertIn("<html", out.read_text(encoding="utf-8"))


if __name__ == "__main__":
    unittest.main()
