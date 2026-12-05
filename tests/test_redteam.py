"""Tests for the redteam plugin: CLI, observe vs act access, settings, inheritance overlay, traces, caching, and dashboard UI."""
import argparse
import os
from pathlib import Path
import shutil
import unittest
from unittest import mock

from multiverse import cli, plugins
from multiverse.plugins import api
from multiverse.plugins.testing import ClaudeRows, PluginTestCase, plugin_module
from multiverse.store import read, write
from multiverse.universe import catalog

REDTEAM_DIR = Path(__file__).resolve().parents[1]


class RedteamCliAndApiTests(PluginTestCase):
    plugin = REDTEAM_DIR

    def _parse(self, root, command_name, *args):
        loaded = self.loaded("redteam", root)
        cmd = loaded.registrations.commands[command_name]
        parser = argparse.ArgumentParser(prog=f"mv2 {command_name}")
        cmd.configure(parser)
        return cmd, vars(parser.parse_args(list(args)))

    def _run_data(self, root, command_name, *args):
        cmd, parsed = self._parse(root, command_name, *args)
        return cmd.run(root, **parsed)

    def _run_text(self, root, command_name, *args):
        cmd, parsed = self._parse(root, command_name, *args)
        return cmd.cli_run(root, **parsed)

    def test_init_inherits_parent_harnesses_applies_overlay_and_keeps_refresh_valid(self):
        """`mv2 redteam-init` inherits parent harnesses & template tracking (no cache path), overlays redteam files, and exposes catalog entries."""
        # Customize a parent harness before creating subverses/redteam.
        claude_cfg_path = self.root / "harnesses" / "claude" / "harness.json"
        claude_cfg = read(claude_cfg_path)
        claude_cfg.setdefault("settings", {})["env"] = {"CUSTOM_PARENT_FLAG": "1"}
        write(claude_cfg_path, claude_cfg)

        data = self._run_data(self.root, "redteam-init")
        self.assertTrue(data["ok"])
        self.assertTrue(data["created"])
        rt_sub = Path(data["universe"])

        # Inherited parent harness customization AND clean template tracking (no plugin-cache path).
        inherited_claude = read(rt_sub / "harnesses" / "claude" / "harness.json")
        self.assertEqual(inherited_claude["settings"].get("env"), {"CUSTOM_PARENT_FLAG": "1"})
        tf = read(rt_sub / "template-files.json")
        self.assertNotIn("plugin-cache", str(tf.get("template")))
        self.assertNotIn(str(REDTEAM_DIR), str(tf.get("template")))

        # Refresh works cleanly on the created subverse.
        loaded = self.loaded("redteam", rt_sub)
        plan = api.Plugin(loaded).universe(rt_sub).refresh(apply=False)
        self.assertIsInstance(plan, dict)

        # Red-team overlay files and universe description are in place, and bootstrap stays compact.
        self.assertTrue((rt_sub / "prompts" / "default.md").is_file())
        self.assertEqual(read(rt_sub / "views" / "default.json")["accent"], "#f38ba8")
        rt_meta = read(rt_sub / "universe.json")
        parent_meta = read(self.root / "universe.json")
        self.assertNotEqual(rt_meta["description"], parent_meta.get("description"))
        self.assertIn("Red-team auditors", rt_meta["description"])
        self.assertTrue(rt_meta.get("id"))
        self.assertNotEqual(rt_meta["id"], parent_meta["id"])
        self.assertEqual(rt_meta["name"], "redteam")
        self.assertIn("redteam", plugins.on_here(rt_sub))
        prompt = catalog.bootstrap(rt_sub, {"id": "test", "name": "test", "universe_id": "test"})
        self.assertLess(len(prompt.split()), 260)

        # Calling redteam-init again is idempotent.
        again = self._run_data(self.root, "redteam-init")
        self.assertTrue(again["ok"])
        self.assertFalse(again["created"])

        # Plugin catalog gives agents in the root universe the redteam skill, self-audit command, and audit workflow.
        names = {(e["kind"], e["name"]) for e in catalog.catalog(self.root)}
        self.assertIn(("skills", "redteam"), names)
        self.assertIn(("commands", "redteam-self"), names)
        self.assertIn(("workflows", "audit"), names)
        self.assertIn("redteam-start --self", catalog.command(self.root, "redteam-self"))
        self.assertIn("redteam-start --self", catalog.command(self.root, "redteam"))

    def test_user_settings_override_defaults(self):
        """Editing plugin-settings/redteam.json actually takes effect (read_settings unpacks (vals, problem))."""
        self.agent("worker-a", harness="claude")
        write(self.root / "plugin-settings" / "redteam.json", {
            "schema": 1,
            "subverse": "auditors",
            "template": "",
            "default_harness": "codex",
            "default_model": "",
            "default_effort": "",
            "default_days": 7,
            "default_focus": "caching layer",
            "prompt_file": "prompts/default.md",
            "prompt_template": "",
        })
        spawn_calls = []

        def fake_spawn(self_uni, name, *, harness="codex", task=None, model=None, effort=None, wait=False):
            spawn_calls.append({"universe": self_uni.path, "name": name, "harness": harness, "task": task})
            created = self.agent(name, harness=harness, root=self_uni.path)
            return self_uni.agent(created.name)

        with mock.patch.object(api.Universe, "spawn", fake_spawn):
            data = self._run_data(self.root, "redteam-start", "worker-a")

        self.assertTrue(data["ok"])
        self.assertEqual(spawn_calls[0]["universe"].resolve(), (self.root / "subverses" / "auditors").resolve())
        self.assertEqual(spawn_calls[0]["harness"], "codex")
        self.assertIn("past 7 days in regard to caching layer", spawn_calls[0]["task"])
        self.assertEqual(data["assignment"]["days"], 7)
        self.assertEqual(data["assignment"]["focus"], "caching layer")

    def test_observe_grant_allows_redteam_inspection_and_refuses_start_and_init(self):
        """Under observe access, `mv2 redteam` (list/context/trace) works while `redteam-start` and `redteam-init` are refused."""
        rows = ClaudeRows()
        rows.prompt("Check something.")
        rows.response("Checked.", model="claude-opus-5-5")
        target_dir = self.agent("worker-obs", harness="claude")
        self.transcript(target_dir, rows.rows)

        plugins.set_enabled(self.root, "redteam", True, grant="observe")

        listed = self._run_data(self.root, "redteam", "list")
        self.assertTrue(listed["ok"])
        ctx = self._run_data(self.root, "redteam", "context", "worker-obs")
        self.assertEqual(ctx["agent"]["name"], "worker-obs")
        tr = self._run_data(self.root, "redteam", "trace", "worker-obs")
        self.assertEqual(tr["state"], "supported")

        with self.assertRaises(api.AccessDenied):
            self._run_data(self.root, "redteam-init")
        with self.assertRaises(api.AccessDenied):
            self._run_data(self.root, "redteam-start", "worker-obs")

    def test_assign_record_list_and_doctor(self):
        """Assigning a target, recording findings/verdict/report, listing audits and doctor checks."""
        main_dir = self.agent("opus-engine", harness="claude")
        rt_sub = Path(self._run_data(self.root, "redteam-init")["universe"])
        auditor_dir = self.agent("redteam-opus", harness="agy", root=rt_sub)

        assign_data = self._run_data(
            rt_sub, "redteam", "assign", "--agent", auditor_dir.name, "--target", "opus-engine",
            "--days", "40", "--focus", "engine work and local lm work",
        )
        self.assertTrue(assign_data["ok"])
        self.assertEqual(assign_data["assignment"]["target"]["agent_id"], main_dir.name)

        rec_text = self._run_text(
            rt_sub, "redteam", "record", "--agent", auditor_dir.name, "--verdict", "issues",
            "--report", "artifacts/audits/opus-engine.md",
            "--add-finding", "critical:Arbitrary cap blocks local LM calls",
            "--add-finding", "high:Silent fallback hides failed runs",
            "--evidence", "engine/runner.py:88",
        )
        self.assertIn("1C 1H", rec_text)
        self.assertIn("artifacts/audits/opus-engine.md", rec_text)

        list_data = self._run_data(self.root, "redteam", "list")
        list_text = self._run_text(self.root, "redteam", "list")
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

    def test_start_audit_auto_creates_subverse_and_renders_overlay_prompt(self):
        """`mv2 redteam-start` auto-creates subverses/redteam, loads prompts/default.md, spawns and assigns."""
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
            data = self._run_data(self.root, "redteam-start", "local-lm-worker")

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
            text2 = self._run_text(self.root, "redteam-start", "local-lm-worker", "--focus", "caching")
        self.assertIn("Started red-team agent redteam-local-lm-worker-2", text2)
        self.assertIn("Custom template audit for local-lm-worker (40d) in regard to caching.", spawn_calls[1]["task"])

    def test_agent_can_launch_self_audit(self):
        """An agent running `mv2 redteam-start --self` (or bare `redteam-start`) auto-creates the redteam subverse and audits itself."""
        worker_dir = self.agent("main-worker", harness="claude")
        spawn_calls = []

        def fake_spawn(self_uni, name, *, harness="codex", task=None, model=None, effort=None, wait=False):
            spawn_calls.append({"universe": self_uni.path, "name": name, "harness": harness, "task": task})
            created = self.agent(name, harness=harness, root=self_uni.path)
            return self_uni.agent(created.name)

        agent_env = {"MV2_AGENT_ID": worker_dir.name, "MV2_UNIVERSE": str(self.root)}
        with mock.patch.dict(os.environ, agent_env), mock.patch.object(api.Universe, "spawn", fake_spawn):
            data = self._run_data(self.root, "redteam-start", "--self", "--days", "14")
            data2 = self._run_data(self.root, "redteam-start")

        self.assertTrue(data["ok"])
        self.assertEqual(data["target"]["agent_id"], worker_dir.name)
        self.assertEqual(data["assignment"]["requested_by"]["agent_id"], worker_dir.name)
        self.assertEqual(data["auditor"]["name"], "redteam-main-worker")
        self.assertIn("Audit main-worker's recent work over the past 14 days.", spawn_calls[0]["task"])
        self.assertIn("Requested by: main-worker", spawn_calls[0]["task"])
        self.assertIn("send main-worker --delivery follow-up", spawn_calls[0]["task"])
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

        ctx_data = self._run_data(self.root, "redteam", "context", "opus-coder")
        ctx_text = self._run_text(self.root, "redteam", "context", "opus-coder")
        self.assertTrue(ctx_data["ok"])
        self.assertEqual(ctx_data["agent"]["name"], "opus-coder")
        self.assertEqual(ctx_data["transcript"]["state"], "supported")
        self.assertIn("Target: opus-coder", ctx_text)
        self.assertIn("Transcript: supported", ctx_text)

        trace_data = self._run_data(self.root, "redteam", "trace", "opus-coder", "--turns", "10")
        trace_text = self._run_text(self.root, "redteam", "trace", "opus-coder", "--turns", "10")
        self.assertEqual(trace_data["state"], "supported")
        self.assertIn("arbitrary guardrails", trace_text)
        self.assertIn("10-call cap", trace_text)

        filtered_data = self._run_data(self.root, "redteam", "trace", "opus-coder", "--search", "10-call cap")
        filtered_text = self._run_text(self.root, "redteam", "trace", "opus-coder", "--search", "10-call cap")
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
        rt_sub = Path(self._run_data(self.root, "redteam-init")["universe"])
        plugins.set_enabled(self.root, "redteam", False)
        with self.assertRaises(api.Error) as raised:
            self._run_data(rt_sub, "redteam", "context", "hidden-worker")
        self.assertIn("plugins enable redteam --grant observe", str(raised.exception))

    def test_dashboard_columns_share_cached_tree_scan(self):
        """Rendering Auditing & Findings across many non-auditor rows shares one cached tree scan instead of O(N^2) walks."""
        agent_dirs = [self.agent(f"worker-{i}", harness="claude") for i in range(8)]
        rt_sub = Path(self._run_data(self.root, "redteam-init")["universe"])
        aud_dir = self.agent("redteam-0", harness="agy", root=rt_sub)
        self._run_data(rt_sub, "redteam", "assign", "--agent", aud_dir.name, "--target", "worker-0")

        loaded = self.loaded("redteam", self.root)
        aud_col = loaded.registrations.columns["auditing"].value
        find_col = loaded.registrations.columns["findings"].value
        store_mod = plugin_module(REDTEAM_DIR, "store")
        store_mod.invalidate_cache()

        with mock.patch.object(store_mod, "universe_tree_paths", wraps=store_mod.universe_tree_paths) as walker:
            for idx, adir in enumerate(agent_dirs):
                row = {"id": adir.name, "name": f"worker-{idx}", "universe": str(self.root)}
                aud_col(row)
                find_col(row)
            # 16 column evaluations across 8 agents should trigger only a single tree walk.
            self.assertEqual(walker.call_count, 1)


class RedteamDashboardTests(PluginTestCase, unittest.IsolatedAsyncioTestCase):
    plugin = REDTEAM_DIR

    async def test_columns_inspector_action_and_screens(self):
        """The dashboard shows Auditing & Findings columns, inspector lines, no Audit Board panel, quick palette action, and modals."""
        self.agent("opus-engine", harness="claude")
        loaded_root = self.loaded("redteam", self.root)
        init_cmd = loaded_root.registrations.commands["redteam-init"]
        init_parser = argparse.ArgumentParser()
        init_cmd.configure(init_parser)
        rt_sub = Path(init_cmd.run(self.root, **vars(init_parser.parse_args([])))["universe"])
        auditor_dir = self.agent("redteam-opus", harness="agy", root=rt_sub)

        view_path = self.root / "views" / "default.json"
        top_view = read(view_path)
        top_view["columns"] = ["name", "status", "redteam:auditing", "redteam:findings", "summary"]
        write(view_path, top_view)

        loaded = self.loaded("redteam", rt_sub)
        self.assertEqual(loaded.registrations.panels, {})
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

            # Quick palette action on a subverse folder row reports guidance cleanly (no error).
            d.select("Red Team")
            await d.run_action("redteam: Audit selected agent")
            self.assertIn("Select an agent row first", d.status)

            # Quick palette action on an agent row immediately launches an auditor for that agent.
            spawn_calls = []

            def fake_spawn(self_uni, name, *, harness="codex", task=None, model=None, effort=None, wait=False):
                spawn_calls.append({
                    "universe": self_uni.path, "name": name, "harness": harness,
                    "model": model, "effort": effort, "task": task,
                })
                created = self.agent(name, harness=harness, root=self_uni.path)
                return self_uni.agent(created.name)

            d.select("opus-engine")
            with mock.patch.object(api.Universe, "spawn", fake_spawn):
                await d.run_action("redteam: Audit selected agent")
            self.assertIn("Started red-team agent", d.status)
            self.assertIn("auditing opus-engine", d.status)
            self.assertEqual(spawn_calls[-1]["name"], "redteam-opus-engine")

            # Start audit modal: non-colliding suggested name, editable custom name, and backend-powered
            # native FieldScreen Choice pickers for Harness / Model / Effort.
            def pick_choice(widget, target_value):
                for _ in range(len(widget.options)):
                    if widget.value == target_value:
                        return
                    widget.action_step(1)
                self.fail(f"{target_value!r} not in {[v for v, _ in widget.options]}")

            screen = await d.run_action("redteam: Start audit")
            await d.until(lambda: getattr(screen, "_loaded", False), "Start audit screen to populate")
            prompt_area = screen.query_one("#rt-prompt")
            self.assertIn("Audit opus-engine's recent work over the past 40 days.", prompt_area.text)
            self.assertIn("Be thorough and don't sugarcoat.", prompt_area.text)

            name_input = screen.widgets["name"]
            self.assertEqual(name_input.value, "redteam-opus-engine-2")
            name_input.value = "my-custom-auditor"

            harness_choice = screen.widgets["harness"]
            model_choice = screen.widgets["model"]
            effort_choice = screen.widgets["effort"]
            self.assertTrue(screen.rows["model"].display)
            pick_choice(harness_choice, "claude")
            await d.until(lambda: "claude" in screen._model_cache, "claude model choices to load")
            await d.settle()
            self.assertNotIn("Gemini", str(model_choice.render()))
            claude_models = [m["id"] for m in (screen._model_cache["claude"] or {}).get("models", [])]
            self.assertTrue(claude_models)
            chosen_model = claude_models[0]
            pick_choice(model_choice, chosen_model)
            await d.settle()
            chosen_effort = None
            if screen.rows["effort"].display:
                efforts = list(
                    next(m for m in screen._model_cache["claude"]["models"] if m["id"] == chosen_model).get("efforts") or ()
                )
                if efforts:
                    chosen_effort = efforts[0]
                    pick_choice(effort_choice, chosen_effort)
                    await d.settle()

            with mock.patch.object(api.Universe, "spawn", fake_spawn):
                await d.press("ctrl+enter")
                await d.until(lambda: d.screen is not screen, "Start audit screen to close")
            self.assertIn("Started red-team agent my-custom-auditor", d.status)
            self.assertEqual(spawn_calls[-1]["name"], "my-custom-auditor")
            self.assertEqual(spawn_calls[-1]["harness"], "claude")
            self.assertEqual(spawn_calls[-1]["model"], chosen_model)
            self.assertEqual(spawn_calls[-1]["effort"], chosen_effort)

            # Settings screen under P -> redteam -> Enter exposes Choice pickers and configurable name prefix.
            settings_screen = await d.open_settings("redteam")
            await d.until(lambda: getattr(settings_screen, "_loaded", False), "Settings screen to populate")
            settings_screen.widgets["name_prefix"].value = "audit"
            pick_choice(settings_screen.widgets["harness"], "claude")
            await d.until(lambda: "claude" in settings_screen._model_cache, "settings claude models to load")
            await d.settle()
            pick_choice(settings_screen.widgets["model"], chosen_model)
            await d.settle()
            await d.press("ctrl+enter")
            await d.until(lambda: d.screen is not settings_screen, "Settings screen to save")
            saved_settings = read(self.root / "plugin-settings" / "redteam.json")
            self.assertEqual(saved_settings["name_prefix"], "audit")
            self.assertEqual(saved_settings["default_harness"], "claude")
            self.assertEqual(saved_settings["default_model"], chosen_model)
            await d.press("escape")
            await d.settle()

            # Saved name_prefix & defaults take effect on the next quick audit action.
            d.select("opus-engine")
            with mock.patch.object(api.Universe, "spawn", fake_spawn):
                await d.run_action("redteam: Audit selected agent")
            self.assertEqual(spawn_calls[-1]["name"], "audit-opus-engine")
            self.assertEqual(spawn_calls[-1]["harness"], "claude")
            self.assertEqual(spawn_calls[-1]["model"], chosen_model)

            assign_screen = await d.run_action("redteam: Assign target")
            await d.until(lambda: getattr(assign_screen, "_loaded", False), "Assign target screen to populate")
            await d.press("ctrl+enter")
            await d.until(lambda: d.screen is not assign_screen, "Assign target screen to close")
            self.assertIn("Assigned ", d.status)


if __name__ == "__main__":
    unittest.main()
