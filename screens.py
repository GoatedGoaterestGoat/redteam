"""Dashboard modal screens for launching and assigning red-team audits."""
from __future__ import annotations

import asyncio
from pathlib import Path

from textual import work
from textual.containers import Vertical, VerticalScroll
from textual.widgets import Label, Static, TextArea

from multiverse.plugins import api
from multiverse.plugins.ui import Field, FieldScreen

from . import plugin, store


def _selected_agent_id(app) -> str | None:
    """Best-effort read of the currently selected agent row on the dashboard, if any."""
    selected = getattr(app, "selected", None)
    if isinstance(selected, dict) and selected.get("id"):
        return str(selected["id"])
    return None


class StartAuditScreen(FieldScreen):
    """Modal screen (`Ctrl-p -> redteam: Start audit`) to spawn a red-team auditor."""

    DEFAULT_CSS = FieldScreen.DEFAULT_CSS + """
    StartAuditScreen > Vertical {
        width: 92;
        max-width: 96%;
        height: auto;
        max-height: 92%;
        background: $mv-mantle;
        border: tall $mv-red;
        padding: 1 2;
    }
    StartAuditScreen .rt-title {
        color: $mv-red;
        text-style: bold;
        margin-bottom: 1;
    }
    StartAuditScreen .rt-hint {
        color: $mv-overlay1;
        margin-top: 1;
    }
    StartAuditScreen #rt-scroll {
        height: auto;
        max-height: 28;
    }
    StartAuditScreen .rt-prompt-label {
        color: $mv-subtext0;
        margin-top: 1;
    }
    StartAuditScreen #rt-prompt {
        height: 6;
        margin-top: 0;
        background: $mv-surface0;
        border: none;
    }
    """

    def __init__(self, root, backend):
        super().__init__(root, backend)
        self._targets: dict[str, tuple] = {}  # agent_id -> (uni_path, uni_name, agent)
        self._settings = plugin.read_settings(self.root)
        self._prompt_dirty = False
        self._name_dirty = False
        self._syncing = False
        self._loaded = False

    def compose(self):
        with Vertical():
            yield Label("Start Red-Team Audit", classes="rt-title", markup=False)
            yield Static("Loading agents…", id="rt-loading", classes="cwarn", markup=False)
            yield VerticalScroll(id="rt-scroll")
            yield Label("Audit prompt (editable)", classes="rt-prompt-label", markup=False)
            yield TextArea("", id="rt-prompt")
            yield Static("", classes="cerror", markup=False)
            yield Static("Tab: next field · ←/→: pick · Ctrl+Enter: start audit · Esc: cancel",
                         classes="rt-hint", markup=False)

    def on_mount(self):
        self._load_choices()

    @work(exclusive=True)
    async def _load_choices(self):
        def fetch():
            found, denied = plugin.list_tree_agents(self.root)
            top = store.top_universe_path(self.root)
            subverse_name = str(self._settings.get("subverse") or "redteam")
            audit_path = top / "subverses" / subverse_name
            harnesses = plugin.available_harnesses(audit_path if audit_path.is_dir() else self.root)
            if not harnesses:
                harnesses = plugin.available_harnesses(top) or ["agy", "claude", "codex"]
            return found, denied, harnesses

        try:
            found, denied, harnesses = await asyncio.to_thread(fetch)
        except Exception as error:
            self._load_failed(str(error))
            return
        self._populate(found, denied, harnesses)

    def _load_failed(self, message: str):
        self.query_one("#rt-loading", Static).display = False
        self.error(message)

    def _populate(self, found, denied, harnesses: list[str]):
        loading = self.query_one("#rt-loading", Static)
        if not found:
            loading.update("No target agents found in this universe tree.")
            if denied:
                self.error(
                    f"redteam is off in {', '.join(str(p) for p in denied)}; "
                    "enable it there with at least observe access."
                )
            return

        loading.display = False
        selected_id = _selected_agent_id(self.app)

        # Prefer non-auditor agents first, while keeping all agents selectable.
        ordered = []
        for uni, agent in found:
            is_auditor = store.read_assignment(agent.directory) is not None
            ordered.append((is_auditor, uni, agent))
        ordered.sort(key=lambda item: (item[0], item[1].name.lower(), item[2].name.lower()))

        target_options = []
        for _is_auditor, uni, agent in ordered:
            self._targets[agent.id] = (uni.path, uni.name, agent)
            target_options.append((agent.id, f"{agent.name} ({uni.name} · {agent.harness})"))

        initial_target = selected_id if selected_id in self._targets else target_options[0][0]
        default_harness = str(self._settings.get("default_harness") or "agy")
        if default_harness not in harnesses:
            default_harness = harnesses[0]
        harness_options = tuple((h, h) for h in harnesses)

        target_agent = self._targets[initial_target][2]
        default_days = str(self._settings.get("default_days", 40))
        default_focus = str(self._settings.get("default_focus") or "")

        items = [
            Field("target", ("target",), "Target agent", "choice", options=tuple(target_options), initial=initial_target),
            Field("name", ("name",), "Auditor name", "text", placeholder="auto",
                  initial=f"redteam-{store.slugify(target_agent.name)}"),
            Field("harness", ("harness",), "Harness", "choice", options=harness_options, initial=default_harness),
            Field("model", ("model",), "Model", "text", placeholder="(harness default)",
                  initial=str(self._settings.get("default_model") or "")),
            Field("effort", ("effort",), "Effort", "text", placeholder="default",
                  initial=str(self._settings.get("default_effort") or "")),
            Field("days", ("days",), "Lookback (days)", "int", placeholder="40", initial=default_days),
            Field("focus", ("focus",), "Focus", "text", placeholder="(optional, e.g. auth or runtime)",
                  initial=default_focus),
        ]

        scroll = self.query_one("#rt-scroll", VerticalScroll)
        self._syncing = True
        try:
            for row in self.field_rows(items):
                scroll.mount(row)
            self._loaded = True
            self._sync_prompt()
        finally:
            self._syncing = False
        if "target" in self.widgets:
            self.widgets["target"].focus()

    def _current_target(self):
        if not self._loaded or "target" not in self.widgets:
            return None
        return self._targets.get(self.widgets["target"].value)

    def _sync_prompt(self):
        info = self._current_target()
        if not info:
            return
        _uni_path, _uni_name, agent = info
        if not self._name_dirty and "name" in self.widgets:
            self.widgets["name"].value = f"redteam-{store.slugify(agent.name)}"
        if not self._prompt_dirty:
            days_raw = self.widgets["days"].value.strip() if "days" in self.widgets else "40"
            try:
                days = max(1, int(days_raw))
            except ValueError:
                days = int(self._settings.get("default_days", 40))
            focus = self.widgets["focus"].value.strip() if "focus" in self.widgets else ""
            session = agent.session()
            workspace = str(session.workspace) if getattr(session, "workspace", None) else ""
            top = store.top_universe_path(self.root)
            subverse_name = str(self._settings.get("subverse") or "redteam")
            audit_path = top / "subverses" / subverse_name
            audit_settings = plugin.read_settings(audit_path) if audit_path.is_dir() else self._settings
            template = store.load_prompt_template(audit_path if audit_path.is_dir() else None, self.root, audit_settings)
            rendered = store.render_prompt(
                template,
                agent=agent.name,
                focus=focus,
                days=days,
                target_harness=agent.harness,
                target_workspace=workspace,
            )
            self.query_one("#rt-prompt", TextArea).load_text(rendered)

    def on_input_changed(self, event):
        if not self._loaded or self._syncing:
            return
        if "name" in self.widgets and event.input is self.widgets["name"]:
            self._name_dirty = True
        self._syncing = True
        try:
            self._sync_prompt()
        finally:
            self._syncing = False
        super().on_input_changed(event)

    def on_choice_changed(self, event):
        if not self._loaded or self._syncing:
            return
        self._syncing = True
        try:
            self._sync_prompt()
        finally:
            self._syncing = False
        super().on_choice_changed(event)

    def on_text_area_changed(self, event):
        if self._loaded and not self._syncing:
            self._prompt_dirty = True

    def action_save(self):
        if self.saving or not self._loaded:
            return
        vals = self.values()
        target_id = vals.get("target")
        if not target_id or target_id not in self._targets:
            self.error("Pick a target agent first.")
            return
        days_text = str(vals.get("days") or "").strip()
        try:
            days = int(days_text) if days_text else int(self._settings.get("default_days", 40))
            if days < 1:
                raise ValueError
        except ValueError:
            self.error("Lookback (days) must be a positive whole number.")
            return
        prompt_text = self.query_one("#rt-prompt", TextArea).text.strip()
        if not prompt_text:
            self.error("Audit prompt cannot be empty.")
            return
        target_uni_path, _uni_name, _agent = self._targets[target_id]
        name = str(vals.get("name") or "").strip() or None
        harness = str(vals.get("harness") or "").strip() or None
        model = str(vals.get("model") or "").strip() or None
        effort = str(vals.get("effort") or "").strip() or None
        focus = str(vals.get("focus") or "").strip()
        self.saving = True
        self.error("")
        self._launch_audit(
            target_id=target_id,
            target_uni_path=str(target_uni_path),
            name=name,
            harness=harness,
            model=model,
            effort=effort,
            days=days,
            focus=focus,
            prompt_text=prompt_text,
        )

    @work(exclusive=True)
    async def _launch_audit(
        self,
        *,
        target_id: str,
        target_uni_path: str,
        name: str | None,
        harness: str | None,
        model: str | None,
        effort: str | None,
        days: int,
        focus: str,
        prompt_text: str,
    ):
        try:
            result = await asyncio.to_thread(
                plugin.start_audit,
                self.root,
                target_ref=target_id,
                target_universe=target_uni_path,
                name=name,
                harness=harness,
                model=model,
                effort=effort,
                focus=focus,
                days=days,
                prompt=prompt_text,
            )
        except Exception as error:
            self._launch_failed(str(error))
            return
        aud = result["auditor"]
        tgt = result["target"]
        self.saving = False
        self.dismiss(f"Started red-team agent {aud['name']} ({aud['harness']}) auditing {tgt['name']}.")

    def _launch_failed(self, message: str):
        self.saving = False
        self.error(message)


class AssignTargetScreen(FieldScreen):
    """Modal screen (`Ctrl-p -> redteam: Assign target`) to bind an existing agent to a target."""

    DEFAULT_CSS = FieldScreen.DEFAULT_CSS + """
    AssignTargetScreen > Vertical {
        width: 84;
        max-width: 94%;
        height: auto;
        max-height: 85%;
        background: $mv-mantle;
        border: tall $mv-red;
        padding: 1 2;
    }
    AssignTargetScreen .rt-title {
        color: $mv-red;
        text-style: bold;
        margin-bottom: 1;
    }
    AssignTargetScreen .rt-hint {
        color: $mv-overlay1;
        margin-top: 1;
    }
    """

    def __init__(self, root, backend):
        super().__init__(root, backend)
        self._agents: dict[str, tuple] = {}
        self._settings = plugin.read_settings(self.root)
        self._loaded = False

    def compose(self):
        with Vertical():
            yield Label("Assign Red-Team Target", classes="rt-title", markup=False)
            yield Static("Loading agents…", id="rt-assign-loading", classes="cwarn", markup=False)
            yield VerticalScroll(id="rt-assign-scroll")
            yield Static("", classes="cerror", markup=False)
            yield Static("Tab: next field · ←/→: pick · Ctrl+Enter: save · Esc: cancel",
                         classes="rt-hint", markup=False)

    def on_mount(self):
        self._load_agents()

    @work(exclusive=True)
    async def _load_agents(self):
        try:
            found, denied = await asyncio.to_thread(plugin.list_tree_agents, self.root)
        except Exception as error:
            self._load_failed(str(error))
            return
        self._populate(found, denied)

    def _load_failed(self, message: str):
        self.query_one("#rt-assign-loading", Static).display = False
        self.error(message)

    def _populate(self, found, denied):
        loading = self.query_one("#rt-assign-loading", Static)
        if len(found) < 2:
            loading.update("Need at least two accessible agents (an auditor and a target).")
            if denied:
                self.error(f"redteam is off in {', '.join(str(p) for p in denied)}.")
            return
        loading.display = False
        selected_id = _selected_agent_id(self.app)
        options = []
        for uni, agent in found:
            self._agents[agent.id] = (uni.path, uni.name, agent)
            options.append((agent.id, f"{agent.name} ({uni.name} · {agent.harness})"))

        initial_auditor = selected_id if selected_id in self._agents else options[0][0]
        existing = store.read_assignment(self._agents[initial_auditor][2].directory) or {}
        existing_target = (existing.get("target") or {}).get("agent_id")
        if existing_target in self._agents and existing_target != initial_auditor:
            initial_target = existing_target
        else:
            initial_target = next((aid for aid, _ in options if aid != initial_auditor), options[0][0])

        items = [
            Field("auditor", ("auditor",), "Auditor agent", "choice", options=tuple(options), initial=initial_auditor),
            Field("target", ("target",), "Target agent", "choice", options=tuple(options), initial=initial_target),
            Field("days", ("days",), "Lookback (days)", "int", placeholder="40",
                  initial=str(existing.get("days") or self._settings.get("default_days", 40))),
            Field("focus", ("focus",), "Focus", "text", placeholder="(optional)",
                  initial=str(existing.get("focus") or self._settings.get("default_focus") or "")),
            Field("verdict", ("verdict",), "Verdict", "choice",
                  options=tuple((v, v) for v in store.VERDICTS),
                  initial=str(existing.get("verdict") or "auditing")),
        ]
        scroll = self.query_one("#rt-assign-scroll", VerticalScroll)
        for row in self.field_rows(items):
            scroll.mount(row)
        self._loaded = True
        if "target" in self.widgets:
            self.widgets["target"].focus()

    def action_save(self):
        if self.saving or not self._loaded:
            return
        vals = self.values()
        auditor_id = vals.get("auditor")
        target_id = vals.get("target")
        if auditor_id == target_id:
            self.error("An agent cannot audit itself; pick a different target.")
            return
        days_text = str(vals.get("days") or "").strip()
        try:
            days = int(days_text) if days_text else int(self._settings.get("default_days", 40))
            if days < 1:
                raise ValueError
        except ValueError:
            self.error("Lookback (days) must be a positive whole number.")
            return
        self.saving = True
        self.error("")
        target_uni_path = str(self._agents[target_id][0])
        self._save_assignment(
            auditor_id=auditor_id,
            target_id=target_id,
            target_uni_path=target_uni_path,
            days=days,
            focus=str(vals.get("focus") or "").strip(),
            verdict=str(vals.get("verdict") or "auditing"),
        )

    @work(exclusive=True)
    async def _save_assignment(
        self,
        *,
        auditor_id: str,
        target_id: str,
        target_uni_path: str,
        days: int,
        focus: str,
        verdict: str,
    ):
        try:
            result = await asyncio.to_thread(
                plugin.assign_audit,
                self.root,
                target_ref=target_id,
                target_universe=target_uni_path,
                auditor_ref=auditor_id,
                days=days,
                focus=focus,
                verdict=verdict,
            )
        except Exception as error:
            self._save_failed(str(error))
            return
        aud = result["auditor"]
        tgt = result["assignment"]["target"]
        self.saving = False
        self.dismiss(f"Assigned {aud['name']} to audit {tgt['name']} ({verdict}).")

    def _save_failed(self, message: str):
        self.saving = False
        self.error(message)
