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

        # Explicit --template base still replaces base's generic placeholder description.
        explicit = self._run_data(self.root, "redteam-init", "--subverse", "redteam-base", "--template", "base")
        self.assertTrue(explicit["created"])
        explicit_meta = read(Path(explicit["universe"]) / "universe.json")
        self.assertIn("Red-team auditors", explicit_meta["description"])
        self.assertNotEqual(explicit_meta["description"], "A small place for agents to work together.")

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

            # Quick palette action on an auditor row refuses politely instead of auditing an auditor.
            d.select("redteam-opus")
            with mock.patch.object(api.Universe, "spawn", fake_spawn):
                await d.run_action("redteam: Audit selected agent")
            self.assertIn("is an auditor", d.status)
            self.assertEqual(len(spawn_calls), 0)

            d.select("opus-engine")
            with mock.patch.object(api.Universe, "spawn", fake_spawn):
                await d.run_action("redteam: Audit selected agent")
            self.assertIn("Started red-team agent", d.status)
            self.assertIn("auditing opus-engine", d.status)
            self.assertEqual(spawn_calls[-1]["name"], "redteam-opus-engine")

            # Start audit modal: non-colliding suggested name, editable custom name, and public-API
            # Harness / Model / Effort Select dropdowns.
            from textual.widgets import Input, Select
            screen = await d.run_action("redteam: Start audit")
            await d.until(lambda: getattr(screen, "_loaded", False), "Start audit screen to populate")
            await d.settle()
            prompt_area = screen.query_one("#rt-prompt")
            self.assertIn("Audit opus-engine's recent work over the past 40 days.", prompt_area.text)
            self.assertIn("Be thorough and don't sugarcoat.", prompt_area.text)

            name_input = screen.query_one("#rt-name", Input)
            self.assertEqual(name_input.value, "redteam-opus-engine-2")
            name_input.value = "my-custom-auditor"

            harness_sel = screen.query_one("#rt-harness", Select)
            model_sel = screen.query_one("#rt-model", Select)
            effort_sel = screen.query_one("#rt-effort", Select)
            self.assertTrue(screen.rows["model"].display)
            harness_sel.value = "claude"
            await d.until(lambda: "claude" in screen._model_cache, "claude model choices to load")
            await d.settle()
            claude_models = [m["id"] for m in (screen._model_cache["claude"] or {}).get("models", [])]
            self.assertTrue(claude_models)
            chosen_model = next((m for m in claude_models if "opus-5-5" in m), claude_models[0])
            model_sel.value = chosen_model
            await d.settle()
            chosen_effort = None
            if screen.rows["effort"].display:
                efforts = list(
                    next(m for m in screen._model_cache["claude"]["models"] if m["id"] == chosen_model).get("efforts") or ()
                )
                if efforts:
                    chosen_effort = "high" if "high" in efforts else efforts[0]
                    effort_sel.value = chosen_effort
                    await d.settle()

            with mock.patch.object(api.Universe, "spawn", fake_spawn):
                await d.press("ctrl+enter")
                await d.until(lambda: d.screen is not screen, "Start audit screen to close")
            self.assertIn("Started red-team agent my-custom-auditor", d.status)
            self.assertEqual(spawn_calls[-1]["name"], "my-custom-auditor")
            self.assertEqual(spawn_calls[-1]["harness"], "claude")
            self.assertEqual(spawn_calls[-1]["model"], chosen_model)
            self.assertEqual(spawn_calls[-1]["effort"], chosen_effort)

            # Settings screen under P -> redteam -> Enter exposes dropdowns and configurable name prefix.
            settings_screen = await d.open_settings("redteam")
            await d.until(lambda: getattr(settings_screen, "_loaded", False), "Settings screen to populate")
            await d.settle()
            settings_screen.query_one("#rts-prefix", Input).value = "audit"
            settings_screen.query_one("#rts-harness", Select).value = "claude"
            await d.until(lambda: "claude" in settings_screen._model_cache, "settings claude models to load")
            await d.settle()
            settings_screen.query_one("#rts-model", Select).value = chosen_model
            await d.settle()
            if chosen_effort:
                settings_screen.query_one("#rts-effort", Select).value = chosen_effort
                await d.settle()
            await d.press("ctrl+enter")
            await d.until(lambda: d.screen is not settings_screen, "Settings screen to save")
            saved_settings = read(self.root / "plugin-settings" / "redteam.json")
            self.assertEqual(saved_settings["name_prefix"], "audit")
            self.assertEqual(saved_settings["default_harness"], "claude")
            self.assertEqual(saved_settings["default_model"], chosen_model)
            self.assertEqual(saved_settings["default_effort"], chosen_effort or "")
            await d.press("escape")
            await d.settle()

            # Reopening Settings without edits MUST preserve saved model & effort (no async mount wipe).
            reopened = await d.open_settings("redteam")
            await d.until(lambda: getattr(reopened, "_loaded", False), "Settings screen to reopen")
            await d.settle()
            self.assertEqual(reopened._selected_model_value(), chosen_model)
            self.assertEqual(reopened._selected_effort_value(), chosen_effort or "")
            await d.press("ctrl+enter")
            await d.until(lambda: d.screen is not reopened, "Reopened Settings screen to save")
            after_reopen = read(self.root / "plugin-settings" / "redteam.json")
            self.assertEqual(after_reopen["default_model"], chosen_model)
            self.assertEqual(after_reopen["default_effort"], chosen_effort or "")
            await d.press("escape")
            await d.settle()

            # Saved name_prefix & defaults take effect on the next quick audit action.
            d.select("opus-engine")
            with mock.patch.object(api.Universe, "spawn", fake_spawn):
                await d.run_action("redteam: Audit selected agent")
            self.assertEqual(spawn_calls[-1]["name"], "audit-opus-engine")
            self.assertEqual(spawn_calls[-1]["harness"], "claude")
            self.assertEqual(spawn_calls[-1]["model"], chosen_model)
            self.assertEqual(spawn_calls[-1]["effort"], chosen_effort)

            assign_screen = await d.run_action("redteam: Assign target")
            await d.until(lambda: getattr(assign_screen, "_loaded", False), "Assign target screen to populate")
            await d.press("ctrl+enter")
            await d.until(lambda: d.screen is not assign_screen, "Assign target screen to close")
            self.assertIn("Assigned ", d.status)

    async def test_start_audit_switching_target_updates_name_and_prompt_and_preserves_saved_defaults(self):
        """Switching Target in Start audit updates name & prompt even after mount events settle; saved defaults load intact."""
        alpha_dir = self.agent("alpha", harness="claude")
        beta_dir = self.agent("beta", harness="codex")
        write(self.root / "plugin-settings" / "redteam.json", {
            "schema": 1,
            "subverse": "redteam",
            "name_prefix": "redteam",
            "template": "",
            "default_harness": "claude",
            "default_model": "claude-opus-5-5",
            "default_effort": "high",
            "default_days": 14,
            "default_focus": "",
            "prompt_file": "prompts/default.md",
            "prompt_template": "",
        })
        spawn_calls = []

        def fake_spawn(self_uni, name, *, harness="codex", task=None, model=None, effort=None, wait=False):
            spawn_calls.append({"name": name, "harness": harness, "model": model, "effort": effort, "task": task})
            created = self.agent(name, harness=harness, root=self_uni.path)
            return self_uni.agent(created.name)

        from textual.widgets import Input, Select
        async with self.dashboard(size=(132, 36)) as d:
            d.select("alpha")
            screen = await d.run_action("redteam: Start audit")
            await d.until(lambda: getattr(screen, "_loaded", False), "Start audit to load")
            await d.settle()

            # Saved defaults survive initial mount events intact.
            self.assertEqual(screen._current_harness(), "claude")
            self.assertEqual(screen._selected_model_value(), "claude-opus-5-5")
            self.assertEqual(screen._selected_effort_value(), "high")
            self.assertEqual(screen.query_one("#rt-name", Input).value, "redteam-alpha")
            self.assertIn("Audit alpha's recent work over the past 14 days.", screen.query_one("#rt-prompt").text)

            # Switch Target from alpha -> beta without touching name or prompt.
            screen.query_one("#rt-target", Select).value = beta_dir.name
            await d.settle()
            self.assertEqual(screen.query_one("#rt-name", Input).value, "redteam-beta")
            self.assertIn("Audit beta's recent work over the past 14 days.", screen.query_one("#rt-prompt").text)
            self.assertNotIn("Audit alpha's", screen.query_one("#rt-prompt").text)

            with mock.patch.object(api.Universe, "spawn", fake_spawn):
                await d.press("ctrl+enter")
                await d.until(lambda: d.screen is not screen, "Start audit to close")
            self.assertEqual(spawn_calls[-1]["name"], "redteam-beta")
            self.assertIn("Audit beta's recent work", spawn_calls[-1]["task"])
            self.assertNotIn("Audit alpha's", spawn_calls[-1]["task"])
            self.assertEqual(spawn_calls[-1]["model"], "claude-opus-5-5")
            self.assertEqual(spawn_calls[-1]["effort"], "high")

    async def test_top_universe_defaults_schema1_effort_clear_broken_models_and_narrow_assign(self):
        """Defaults come from top universe across subverses; schema-1 harness drops saved effort; broken settings.models surfaces error; AssignTarget works at 40 cols."""
        write(self.root / "plugin-settings" / "redteam.json", {
            "schema": 1,
            "subverse": "redteam",
            "name_prefix": "top",
            "template": "",
            "default_harness": "claude",
            "default_model": "claude-opus-5-5",
            "default_effort": "high",
            "default_days": 7,
            "default_focus": "",
            "prompt_file": "prompts/default.md",
            "prompt_template": "",
        })
        # Create a schema-1 harness with no model catalog.
        write(self.root / "harnesses" / "standin" / "harness.json", {
            "schema": 1,
            "spawn": ["true"],
            "description": "Stand-in harness without model catalog",
        })
        foo_sub = self.subverse("foo")
        plugins.set_enabled(foo_sub, "redteam", True, grant="act")
        self.agent("sub-worker", harness="claude", root=foo_sub)
        self.agent("main-worker", harness="claude")

        # Create redteam subverse with different local settings that should NOT override top universe's defaults.
        loaded_root = self.loaded("redteam", self.root)
        init_cmd = loaded_root.registrations.commands["redteam-init"]
        p = argparse.ArgumentParser()
        init_cmd.configure(p)
        rt_sub = Path(init_cmd.run(self.root, **vars(p.parse_args([])))["universe"])
        write(rt_sub / "plugin-settings" / "redteam.json", {
            "schema": 1,
            "subverse": "redteam",
            "name_prefix": "ignored",
            "template": "",
            "default_harness": "codex",
            "default_model": "",
            "default_effort": "",
            "default_days": 99,
            "default_focus": "",
            "prompt_file": "prompts/default.md",
            "prompt_template": "",
        })

        spawn_calls = []

        def fake_spawn(self_uni, name, *, harness="codex", task=None, model=None, effort=None, wait=False):
            spawn_calls.append({"name": name, "harness": harness, "model": model, "effort": effort, "task": task})
            created = self.agent(name, harness=harness, root=self_uni.path)
            return self_uni.agent(created.name)

        from textual.widgets import Input, Select, Static
        async with self.dashboard(size=(132, 36)) as d:
            # Quick action on subverse agent uses TOP universe defaults (top prefix, claude, 7 days).
            d.select("sub-worker")
            with mock.patch.object(api.Universe, "spawn", fake_spawn):
                await d.run_action("redteam: Audit selected agent")
            self.assertEqual(spawn_calls[-1]["name"], "top-sub-worker")
            self.assertEqual(spawn_calls[-1]["harness"], "claude")
            self.assertEqual(spawn_calls[-1]["model"], "claude-opus-5-5")
            self.assertEqual(spawn_calls[-1]["effort"], "high")
            self.assertIn("past 7 days", spawn_calls[-1]["task"])

            # Switching StartAuditScreen to schema-1 harness without models clears saved Claude effort!
            d.select("main-worker")
            screen = await d.run_action("redteam: Start audit")
            await d.until(lambda: getattr(screen, "_loaded", False), "Start audit to load")
            await d.settle()
            screen.query_one("#rt-harness", Select).value = "standin"
            await d.until(lambda: "standin" in screen._model_cache, "standin models check to settle")
            await d.settle()
            self.assertFalse(screen.rows["model"].display)
            self.assertTrue(screen.rows["model_custom"].display)
            self.assertFalse(screen.rows["effort"].display)
            screen.query_one("#rt-model-custom", Input).value = "standin-v1"
            await d.settle()
            with mock.patch.object(api.Universe, "spawn", fake_spawn):
                await d.press("ctrl+enter")
                await d.until(lambda: d.screen is not screen, "Start audit on standin to close")
            self.assertEqual(spawn_calls[-1]["harness"], "standin")
            self.assertEqual(spawn_calls[-1]["model"], "standin-v1")
            self.assertIsNone(spawn_calls[-1]["effort"])

            # Broken settings.models in harness.json surfaces the error instead of hiding it.
            claude_cfg_path = rt_sub / "harnesses" / "claude" / "harness.json"
            claude_cfg = read(claude_cfg_path)
            claude_cfg.setdefault("settings", {})["models"] = {"not-a-real-model": {}}
            write(claude_cfg_path, claude_cfg)
            bad_screen = await d.run_action("redteam: Start audit")
            await d.until(lambda: getattr(bad_screen, "_loaded", False), "Start audit with bad models to load")
            await d.settle()
            err_text = str(bad_screen.query_one(".cerror", Static).render())
            self.assertIn("settings.models", err_text)
            await d.press("escape")
            await d.settle()

        # AssignTargetScreen keeps choice values visible at 40 columns.
        async with self.dashboard(size=(40, 24)) as d_narrow:
            assign = await d_narrow.run_action("redteam: Assign target")
            await d_narrow.until(lambda: getattr(assign, "_loaded", False), "Assign target at 40 cols to load")
            await d_narrow.settle()
            self.assertGreaterEqual(assign.widgets["target"].size.width, 16)
            self.assertGreaterEqual(assign.widgets["verdict"].size.width, 16)
            await d_narrow.press("escape")

        # Starting via CLI directly from inside subverses/redteam still uses TOP universe defaults,
        # and falling back from a missing default_harness does NOT leak its saved model/effort.
        rt_loaded = self.loaded("redteam", rt_sub)
        start_cmd = rt_loaded.registrations.commands["redteam-start"]
        sp = argparse.ArgumentParser()
        start_cmd.configure(sp)
        # Restore valid claude config first, then test starting from inside rt_sub.
        write(claude_cfg_path, {"schema": 2, "adapter": "claude", "settings": {"model": "claude-opus-5-5"}})
        with mock.patch.object(api.Universe, "spawn", fake_spawn):
            start_cmd.run(rt_sub, **vars(sp.parse_args(["main-worker"])))
        self.assertEqual(spawn_calls[-1]["harness"], "claude")
        self.assertEqual(spawn_calls[-1]["model"], "claude-opus-5-5")
        self.assertEqual(spawn_calls[-1]["effort"], "high")
        self.assertIn("past 7 days", spawn_calls[-1]["task"])

        # Now remove claude from rt_sub so pick_harness falls back to agy/codex: Claude's saved model/effort must NOT follow.
        shutil.rmtree(rt_sub / "harnesses" / "claude")
        with mock.patch.object(api.Universe, "spawn", fake_spawn):
            start_cmd.run(rt_sub, **vars(sp.parse_args(["main-worker"])))
        self.assertNotEqual(spawn_calls[-1]["harness"], "claude")
        self.assertIsNone(spawn_calls[-1]["model"])
        self.assertIsNone(spawn_calls[-1]["effort"])

    async def test_settings_preserves_effort_for_alias_and_missing_catalog_and_harness_default_label(self):
        """Saving Settings unchanged preserves saved effort for model aliases ('sonnet') and harnesses without a model catalog;
        'default' label reflects harness.json settings.model and narrowed lists without settings.model disallow unset."""
        self.agent("worker-1", harness="claude")
        write(self.root / "harnesses" / "standin" / "harness.json", {
            "schema": 1,
            "spawn": ["true"],
            "description": "Stand-in without models",
        })
        # Case 1: Saved alias 'sonnet' + effort 'high' -> resolves via catalog aliases, shows Effort='high', preserves both unchanged.
        write(self.root / "plugin-settings" / "redteam.json", {
            "schema": 1,
            "subverse": "redteam",
            "name_prefix": "redteam",
            "template": "",
            "default_harness": "claude",
            "default_model": "sonnet",
            "default_effort": "high",
            "default_days": 40,
            "default_focus": "",
            "prompt_file": "prompts/default.md",
            "prompt_template": "",
        })
        # Also set harness.json settings.model = 'sonnet' to verify default label reflects harness.json (not Opus 5.5).
        claude_cfg = self.root / "harnesses" / "claude" / "harness.json"
        write(claude_cfg, {"schema": 2, "adapter": "claude", "settings": {"model": "sonnet"}})

        async with self.dashboard(size=(132, 36)) as d:
            settings_screen = await d.open_settings("redteam")
            await d.until(lambda: getattr(settings_screen, "_loaded", False), "Settings for alias to load")
            await d.settle()
            self.assertTrue(settings_screen.rows["effort"].display)
            self.assertEqual(settings_screen._selected_effort_value(), "high")
            info = settings_screen._model_cache["claude"]
            self.assertIn("Sonnet", info["default_label"] or "")
            self.assertNotIn("Opus", info["default_label"] or "")
            await d.press("ctrl+enter")
            await d.until(lambda: d.screen is not settings_screen, "Settings alias save to close")
            saved = read(self.root / "plugin-settings" / "redteam.json")
            self.assertEqual(saved["default_model"], "sonnet")
            self.assertEqual(saved["default_effort"], "high")
            await d.press("escape")
            await d.settle()

            # Case 2: Saved harness with no model catalog + saved effort 'high' -> effort row hidden, Ctrl+Enter preserves 'high'.
            write(self.root / "plugin-settings" / "redteam.json", {
                **saved,
                "default_harness": "standin",
                "default_model": "custom-x",
                "default_effort": "high",
            })
            settings2 = await d.open_settings("redteam")
            await d.until(lambda: getattr(settings2, "_loaded", False), "Settings for standin to load")
            await d.settle()
            self.assertFalse(settings2.rows["effort"].display)
            await d.press("ctrl+enter")
            await d.until(lambda: d.screen is not settings2, "Settings standin save to close")
            saved2 = read(self.root / "plugin-settings" / "redteam.json")
            self.assertEqual(saved2["default_model"], "custom-x")
            self.assertEqual(saved2["default_effort"], "high")
            await d.press("escape")
            await d.settle()

            # Case 3: Narrowed settings.models with NO settings.model -> 'default' is NOT offered (unset=False).
            write(claude_cfg, {
                "schema": 2,
                "adapter": "claude",
                "settings": {"models": {"claude-opus-5-5": {"efforts": ["high", "max"]}}},
            })
            write(self.root / "plugin-settings" / "redteam.json", {
                **saved,
                "default_harness": "claude",
                "default_model": "",
                "default_effort": "",
            })
            start_screen = await d.run_action("redteam: Start audit")
            await d.until(lambda: getattr(start_screen, "_loaded", False), "Start audit narrowed to load")
            await d.settle()
            narrowed_info = start_screen._model_cache["claude"]
            self.assertFalse(narrowed_info["unset"])
            self.assertEqual(start_screen._selected_model_value(), "claude-opus-5-5")
            self.assertEqual(start_screen._selected_effort_value(), "high")
            await d.press("escape")


if __name__ == "__main__":
    unittest.main()
