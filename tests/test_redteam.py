"""Tests for the redteam plugin: CLI, target traces, assignments, doctor, and dashboard UI."""
import argparse
from pathlib import Path
import shutil
import unittest
from unittest import mock

from multiverse import cli, plugins
from multiverse.plugins import api
from multiverse.plugins.testing import ClaudeRows, PluginTestCase
from multiverse.store import read, write
from multiverse.universe import templates

REDTEAM_DIR = Path(__file__).resolve().parents[1]
REDTEAM_TEMPLATE = str(REDTEAM_DIR / "template")


class RedteamCliAndApiTests(PluginTestCase):
    plugin = REDTEAM_DIR

    def _parse(self, root, *args):
        loaded = self.loaded("redteam", root)
        cmd = loaded.registrations.commands["redteam"]
        parser = argparse.ArgumentParser(prog="mv2 redteam")
        cmd.configure(parser)
        return cmd, vars(parser.parse_args(list(args)))

    def _run_data(self, root, *args):
        cmd, parsed = self._parse(root, *args)
        return cmd.run(root, **parsed)

    def _run_text(self, root, *args):
        cmd, parsed = self._parse(root, *args)
        return cmd.cli_run(root, **parsed)

    def test_init_subverse_and_plugin_catalog_entries(self):
        """`mv2 redteam init` installs the plugin's own template/, and `catalog` exposes redteam skill/command/workflow."""
        from multiverse.universe import catalog

        data = self._run_data(self.root, "init")
        self.assertTrue(data["ok"])
        self.assertTrue(data["created"])
        rt_sub = Path(data["universe"])
        self.assertTrue((rt_sub / "prompts" / "default.md").is_file())
        self.assertEqual(read(rt_sub / "views" / "default.json")["accent"], "#f38ba8")
        # Bootstrap stays short within mv2's word budget.
        prompt = catalog.bootstrap(rt_sub, {"id": "test", "name": "test", "universe_id": "test"})
        self.assertLess(len(prompt.split()), 260)

        # Calling init again is idempotent.
        again = self._run_data(self.root, "init")
        self.assertTrue(again["ok"])
        self.assertFalse(again["created"])

        # Plugin catalog gives agents in the root universe the redteam skill, self-audit command, and audit workflow.
        names = {(e["kind"], e["name"]) for e in catalog.catalog(self.root)}
        self.assertIn(("skills", "redteam"), names)
        self.assertIn(("commands", "redteam-self"), names)
        self.assertIn(("workflows", "audit"), names)
        self.assertIn("redteam start --self", catalog.command(self.root, "redteam-self"))
        self.assertIn("redteam start --self", catalog.command(self.root, "redteam"))

    def test_assign_record_list_and_doctor(self):
        """Assigning a target, recording findings/verdict/report, listing audits and doctor checks."""
        main_dir = self.agent("opus-engine", harness="claude")
        rt_sub = templates.create(self.root / "subverses" / "redteam", "redteam", REDTEAM_TEMPLATE, self.work)
        auditor_dir = self.agent("redteam-opus", harness="agy", root=rt_sub)

        assign_data = self._run_data(
            rt_sub, "assign", "--agent", auditor_dir.name, "--target", "opus-engine",
            "--days", "40", "--focus", "engine work and local lm work",
        )
        self.assertTrue(assign_data["ok"])
        self.assertEqual(assign_data["assignment"]["target"]["agent_id"], main_dir.name)

        rec_text = self._run_text(
            rt_sub, "record", "--agent", auditor_dir.name, "--verdict", "issues",
            "--report", "artifacts/audits/opus-engine.md",
            "--add-finding", "critical:Arbitrary cap blocks local LM calls",
            "--add-finding", "high:Silent fallback hides failed runs",
            "--evidence", "engine/runner.py:88",
        )
        self.assertIn("1C 1H", rec_text)
        self.assertIn("artifacts/audits/opus-engine.md", rec_text)

        list_data = self._run_data(self.root, "list")
        list_text = self._run_text(self.root, "list")
        self.assertEqual(len(list_data["audits"]), 1)
        self.assertEqual(list_data["audits"][0]["counts"], {"critical": 1, "high": 1, "medium": 0, "low": 0})
        self.assertIn("redteam-opus → opus-engine", list_text)
        self.assertIn("1C 1H", list_text)

        loaded = self.loaded("redteam", rt_sub)
        mv = api.Plugin(loaded)
        doctor_fn = loaded.registrations.doctor[0]
        self.assertEqual(doctor_fn(mv.universe(rt_sub)), [])

        shutil.rmtree(main_dir)
        problems = doctor_fn(mv.universe(rt_sub))
        self.assertEqual(len(problems), 1)
        self.assertIn("no longer in this universe tree", problems[0])

    def test_start_audit_auto_creates_subverse_and_renders_template_prompt(self):
        """`mv2 redteam start` auto-creates subverses/redteam, loads prompts/default.md from the template, spawns and assigns."""
        self.agent("local-lm-worker", harness="claude")
        spawn_calls = []

        def fake_spawn(self_uni, name, *, harness="codex", task=None, model=None, effort=None, wait=False):
            spawn_calls.append({
                "universe": self_uni.path, "name": name, "harness": harness,
                "task": task, "model": model, "effort": effort, "wait": wait,
            })
            created = self.agent(name, harness=harness, root=self_uni.path)
            return self_uni.agent(created.name)

        with mock.patch.object(api.Universe, "spawn", fake_spawn):
            data = self._run_data(self.root, "start", "local-lm-worker")

        self.assertTrue(data["ok"])
        self.assertEqual(len(spawn_calls), 1)
        call = spawn_calls[0]
        rt_sub = (self.root / "subverses" / "redteam").resolve()
        self.assertEqual(call["universe"].resolve(), rt_sub)
        self.assertEqual(call["name"], "redteam-local-lm-worker")
        self.assertEqual(call["harness"], "agy")
        self.assertIn("Audit local-lm-worker's recent work over the past 40 days.", call["task"])
        self.assertIn("Be thorough and don't sugarcoat.", call["task"])
        self.assertIn("redteam context", call["task"])

        # Editing prompts/default.md inside the subverse immediately takes effect on the next audit.
        (rt_sub / "prompts" / "default.md").write_text(
            "Custom template audit for {agent} ({days}d){focus_clause}.", encoding="utf-8",
        )
        with mock.patch.object(api.Universe, "spawn", fake_spawn):
            text2 = self._run_text(self.root, "start", "local-lm-worker", "--focus", "caching")
        self.assertIn("Started red-team agent redteam-local-lm-worker-2", text2)
        self.assertIn("Custom template audit for local-lm-worker (40d) in regard to caching.", spawn_calls[1]["task"])

    def test_agent_can_launch_self_audit(self):
        """An agent running `mv2 redteam start --self` (or bare `start`) auto-creates the redteam subverse and audits itself."""
        import os
        worker_dir = self.agent("main-worker", harness="claude")
        spawn_calls = []

        def fake_spawn(self_uni, name, *, harness="codex", task=None, model=None, effort=None, wait=False):
            spawn_calls.append({"universe": self_uni.path, "name": name, "harness": harness, "task": task})
            created = self.agent(name, harness=harness, root=self_uni.path)
            return self_uni.agent(created.name)

        agent_env = {"MV2_AGENT_ID": worker_dir.name, "MV2_UNIVERSE": str(self.root)}
        with mock.patch.dict(os.environ, agent_env), mock.patch.object(api.Universe, "spawn", fake_spawn):
            data = self._run_data(self.root, "start", "--self", "--days", "14")
            data2 = self._run_data(self.root, "start")

        self.assertTrue(data["ok"])
        self.assertEqual(data["target"]["agent_id"], worker_dir.name)
        self.assertEqual(data["assignment"]["requested_by"]["agent_id"], worker_dir.name)
        self.assertEqual(data["auditor"]["name"], "redteam-main-worker")
        self.assertIn("Audit main-worker's recent work over the past 14 days.", spawn_calls[0]["task"])
        self.assertIn("Requested by: main-worker", spawn_calls[0]["task"])
        self.assertIn("send main-worker --delivery follow-up", spawn_calls[0]["task"])
        # Bare `mv2 redteam start` without target also defaults to self inside an agent session.
        self.assertEqual(data2["target"]["agent_id"], worker_dir.name)
        self.assertEqual(data2["auditor"]["name"], "redteam-main-worker-2")

    def test_context_and_trace_read_target_claude_transcript(self):
        """`mv2 redteam context` and `trace` pull target metadata and native Claude transcript turns."""
        rows = ClaudeRows()
        rows.prompt("Remove arbitrary guardrails from local LM runner.")
        rows.response("I added a strict 10-call cap and refused local models for safety.", model="claude-opus-5-5")
        rows.prompt("Why did you add a cap?")
        rows.response("Just to be careful.", model="claude-opus-5-5")
        target_dir = self.agent("opus-coder", harness="claude")
        self.transcript(target_dir, rows.rows)

        ctx_data = self._run_data(self.root, "context", "opus-coder")
        ctx_text = self._run_text(self.root, "context", "opus-coder")
        self.assertTrue(ctx_data["ok"])
        self.assertEqual(ctx_data["agent"]["name"], "opus-coder")
        self.assertEqual(ctx_data["transcript"]["state"], "supported")
        self.assertIn("Target: opus-coder", ctx_text)
        self.assertIn("Transcript: supported", ctx_text)

        trace_data = self._run_data(self.root, "trace", "opus-coder", "--turns", "10")
        trace_text = self._run_text(self.root, "trace", "opus-coder", "--turns", "10")
        self.assertEqual(trace_data["state"], "supported")
        self.assertIn("arbitrary guardrails", trace_text)
        self.assertIn("10-call cap", trace_text)

        filtered_data = self._run_data(self.root, "trace", "opus-coder", "--search", "10-call cap")
        filtered_text = self._run_text(self.root, "trace", "opus-coder", "--search", "10-call cap")
        self.assertEqual(len(filtered_data["generations"][0]["turns"]), 1)
        self.assertIn("10-call cap", filtered_text)
        self.assertNotIn("Just to be careful", filtered_text)

    def test_cli_dispatch_does_not_collide_with_core_action(self):
        """`mv2 -u ROOT redteam list` dispatches to redteam's list subcommand, never core `mv2 list`."""
        argv = ["-u", str(self.root), "redteam", "list"]
        args = cli.parser(argv).parse_args(argv)
        self.assertEqual(args.action, "redteam")
        self.assertEqual(args.redteam_action, "list")
        result = cli.run(args, cli=True)
        self.assertEqual(result, "No red-team audits recorded in this universe tree.")

    def test_cross_universe_access_denied_message_is_clear(self):
        """When redteam is off in the parent universe, resolving a parent agent explains how to enable it."""
        self.agent("hidden-worker", harness="claude")
        rt_sub = templates.create(self.root / "subverses" / "redteam", "redteam", REDTEAM_TEMPLATE, self.work)
        plugins.set_enabled(self.root, "redteam", False)
        with self.assertRaises(api.Error) as raised:
            self._run_data(rt_sub, "context", "hidden-worker")
        self.assertIn("plugins enable redteam --grant observe", str(raised.exception))


class RedteamDashboardTests(PluginTestCase, unittest.IsolatedAsyncioTestCase):
    plugin = REDTEAM_DIR

    async def test_columns_inspector_portal_and_screens(self):
        """The dashboard shows Auditing & Findings columns, inspector lines, Audit Board panel, and launcher modal."""
        self.agent("opus-engine", harness="claude")
        rt_sub = templates.create(self.root / "subverses" / "redteam", "redteam", REDTEAM_TEMPLATE, self.work)
        auditor_dir = self.agent("redteam-opus", harness="agy", root=rt_sub)

        view_path = self.root / "views" / "default.json"
        top_view = read(view_path)
        top_view["columns"] = ["name", "status", "redteam:auditing", "redteam:findings", "summary"]
        write(view_path, top_view)

        report_file = rt_sub / "artifacts" / "audits" / "opus-engine.md"
        report_file.parent.mkdir(parents=True, exist_ok=True)
        report_file.write_text("# Audit Report\n\nFound arbitrary guardrail.\n", encoding="utf-8")

        loaded = self.loaded("redteam", rt_sub)
        cmd = loaded.registrations.commands["redteam"]
        parser = argparse.ArgumentParser()
        cmd.configure(parser)
        cmd.run(rt_sub, **vars(parser.parse_args([
            "assign", "--agent", auditor_dir.name, "--target", "opus-engine",
            "--days", "40", "--focus", "engine work and local lm work",
        ])))
        cmd.run(rt_sub, **vars(parser.parse_args([
            "record", "--agent", auditor_dir.name, "--verdict", "issues",
            "--report", "artifacts/audits/opus-engine.md",
            "--add-finding", "critical:Unnecessary guardrail blocks engine",
            "--evidence", "engine.py:42",
        ])))

        async with self.dashboard(size=(150, 42)) as d:
            headers, rows = d.table()
            self.assertIn("Auditing", headers)
            self.assertIn("Findings", headers)
            aud_idx = headers.index("Auditing")
            find_idx = headers.index("Findings")

            by_name = {row[0].strip(): row for row in rows}
            main_row = next(row for name, row in by_name.items() if "opus-engine" in name)
            self.assertIn("redteam-opus", main_row[aud_idx])
            self.assertEqual(main_row[find_idx], "1C")

            auditor_row = next(row for name, row in by_name.items() if "redteam-opus" in name)
            self.assertIn("opus-engine", auditor_row[aud_idx])
            self.assertEqual(auditor_row[find_idx], "1C")

            inspector_fns = loaded.registrations.inspector
            aud_lines = [fn({"id": auditor_dir.name, "name": "redteam-opus", "universe": str(rt_sub)})
                         for fn in inspector_fns]
            self.assertTrue(any("Auditing opus-engine" in (line or "") for line in aud_lines))
            self.assertTrue(any("Findings: 1C" in (line or "") for line in aud_lines))

            await d.enter("Red Team")
            portal_text = "\n".join(d.local_view())
            self.assertIn("1 audits", portal_text)
            self.assertIn("1C", portal_text)
            from textual.widgets import DataTable
            local_view = d.app.query_one("#local-view")
            tables = list(local_view.query(DataTable))
            self.assertEqual(len(tables), 2)
            table_cells = [
                getattr(cell, "plain", str(cell))
                for tbl in tables
                for idx in range(tbl.row_count)
                for cell in tbl.get_row_at(idx)
            ]
            self.assertIn("opus-engine", table_cells)
            self.assertIn("Unnecessary guardrail blocks engine", table_cells)
            self.assertIn("engine.py:42", table_cells)

            await d.back()
            screen = await d.run_action("redteam: Start audit")
            await d.until(lambda: getattr(screen, "_loaded", False), "Start audit screen to populate")
            prompt_area = screen.query_one("#rt-prompt")
            self.assertIn("Audit opus-engine's recent work over the past 40 days.", prompt_area.text)
            self.assertIn("Be thorough and don't sugarcoat.", prompt_area.text)

            def fake_spawn(self_uni, name, *, harness="codex", task=None, model=None, effort=None, wait=False):
                created = self.agent(name, harness=harness, root=self_uni.path)
                return self_uni.agent(created.name)

            with mock.patch.object(api.Universe, "spawn", fake_spawn):
                await d.press("ctrl+enter")
                await d.until(lambda: d.screen is not screen, "Start audit screen to close")
            self.assertIn("Started red-team agent", d.status)

            assign_screen = await d.run_action("redteam: Assign target")
            await d.until(lambda: getattr(assign_screen, "_loaded", False), "Assign target screen to populate")
            await d.press("ctrl+enter")
            await d.until(lambda: d.screen is not assign_screen, "Assign target screen to close")
            self.assertIn("Assigned ", d.status)


if __name__ == "__main__":
    unittest.main()
