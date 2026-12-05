"""Dashboard modal screens for launching, assigning, and configuring red-team audits."""
from __future__ import annotations

import asyncio
from pathlib import Path

from textual import work
from textual.containers import Horizontal, Vertical, VerticalScroll
from textual.widgets import Input, Label, Select, Static, TextArea

from multiverse.plugins import api
from multiverse.plugins.ui import Field, FieldScreen

from . import plugin, store

_DEFAULT = "__default__"

_DROPDOWN_CSS = """
.frow Select {
    width: 1fr;
    height: 1;
    border: none;
    background: $mv-surface0;
}
.frow Select > SelectCurrent {
    height: 1;
    border: none;
    padding: 0 1;
    background: $mv-surface0;
    color: $mv-text;
}
.frow Select > SelectCurrent Static#label {
    padding: 0;
}
.frow Select:focus > SelectCurrent {
    background: $mv-surface1;
    color: $mv-teal;
}
.frow Select > SelectOverlay {
    background: $mv-crust;
    border: solid $mv-overlay1;
}
"""


def _set_select_options(widget: Select, options: list[tuple[str, str]], value: str) -> None:
    """Replace a mounted Select's options and refresh its closed display label even when `value` is unchanged."""
    widget.set_options(options)
    widget.value = value
    try:
        current = widget.query_one("SelectCurrent")
    except Exception:
        return
    for label, opt_value in options:
        if opt_value == value:
            current.update(label)
            break


def _selected_agent_id(app) -> str | None:
    """Best-effort read of the currently selected agent row on the dashboard, if any."""
    selected = getattr(app, "selected", None)
    if isinstance(selected, dict) and selected.get("id"):
        return str(selected["id"])
    return None


def _fetch_model_choices(backend, scope: Path, harness: str) -> dict | None:
    """Ask mv2's dashboard backend for a harness's allowed models & efforts (same source as new-agent drafts)."""
    getter = getattr(backend, "model_choices", None)
    if not callable(getter):
        return None
    try:
        found = getter(scope, harness)
    except Exception:
        return None
    return found if isinstance(found, dict) and found.get("models") else None


def _model_select_options(info: dict | None, current_model: str) -> tuple[list[tuple[str, str]], str, bool]:
    """Return (options, selected_value, has_list) for the Model Select dropdown."""
    if not isinstance(info, dict) or not info.get("models"):
        return [("default", _DEFAULT)], _DEFAULT, False

    options: list[tuple[str, str]] = []
    unset_allowed = info.get("unset", True) is not False
    if unset_allowed:
        default_label = info.get("default_label")
        label = f"default ({api.text.clean(default_label)})" if default_label else "default"
        options.append((label, _DEFAULT))

    seen_values = {val for _, val in options}
    for model in info["models"]:
        mid = str(model.get("id") or "").strip()
        if not mid or mid in seen_values:
            continue
        mname = api.text.clean(model.get("name") or mid)
        clean_id = api.text.clean(mid)
        label = mname if mname == clean_id else f"{mname} ({clean_id})"
        options.append((label, mid))
        seen_values.add(mid)

    clean_current = (current_model or "").strip()
    if clean_current and clean_current not in seen_values and info.get("free_form", True):
        options.append((f"{api.text.clean(clean_current)} (custom)", clean_current))
        seen_values.add(clean_current)

    if clean_current and clean_current in seen_values:
        selected = clean_current
    elif unset_allowed:
        selected = _DEFAULT
    else:
        selected = options[0][1]
    return options, selected, True


def _effective_model(info: dict | None, selected_model: str) -> dict | None:
    """Resolve the model dict whose efforts apply (explicit model, or configured default_model when unset)."""
    if not isinstance(info, dict) or not info.get("models"):
        return None
    target_id = "" if selected_model in ("", _DEFAULT) else selected_model
    if not target_id:
        target_id = str(info.get("default_model") or "")
    if not target_id:
        return None
    for model in info["models"]:
        if str(model.get("id") or "") == target_id:
            return model
    return None


def _effort_select_options(
    info: dict | None,
    selected_model: str,
    current_effort: str,
) -> tuple[list[tuple[str, str]], str, bool]:
    """Return (options, selected_value, visible) for the Effort Select dropdown."""
    effective = _effective_model(info, selected_model)
    efforts = [str(e) for e in (effective.get("efforts") or ()) if e] if effective else []
    if not efforts:
        return [("default", _DEFAULT)], _DEFAULT, False

    effort_unset = effective.get("effort_unset", True) is not False
    options: list[tuple[str, str]] = [("default", _DEFAULT)] if effort_unset else []
    options.extend((e, e) for e in efforts)
    valid = {val for _, val in options}
    clean_current = (current_effort or "").strip()
    if clean_current and clean_current in valid:
        selected = clean_current
    elif effort_unset:
        selected = _DEFAULT
    else:
        selected = efforts[0]
    return options, selected, True


class _ModelPickerMixin:
    """Shared Harness / Model / Effort dropdown plumbing backed by mv2's backend.model_choices()."""

    def _init_model_picker(self, model_scope: Path):
        self._model_scope = model_scope
        self._model_cache: dict[str, dict | None] = {}
        self._has_model_list = False
        self._has_efforts = False

    def _select_row(self, key: str, label: str, options: list[tuple[str, str]], value: str, widget_id: str) -> Horizontal:
        widget = Select(options, value=value, allow_blank=False, compact=True, id=widget_id)
        self.widgets[key] = widget
        row = Horizontal(Label(label, classes="flabel", markup=False), widget, classes="frow")
        self.rows[key] = row
        return row

    def _input_row(self, key: str, label: str, value: str, placeholder: str, widget_id: str) -> Horizontal:
        widget = Input(value=value, placeholder=placeholder, id=widget_id)
        self.widgets[key] = widget
        row = Horizontal(Label(label, classes="flabel", markup=False), widget, classes="frow")
        self.rows[key] = row
        return row

    def _current_harness(self) -> str:
        widget = self.widgets.get("harness")
        if widget is None or widget.value is Select.NULL:
            return ""
        return str(widget.value)

    def _selected_model_value(self) -> str:
        if self._has_model_list:
            widget = self.widgets.get("model")
            if widget is None or widget.value in (Select.NULL, _DEFAULT):
                return ""
            return str(widget.value).strip()
        custom = self.widgets.get("model_custom")
        return str(custom.value).strip() if custom is not None else ""

    def _selected_effort_value(self) -> str:
        if not self._has_efforts:
            return ""
        widget = self.widgets.get("effort")
        if widget is None or widget.value in (Select.NULL, _DEFAULT):
            return ""
        return str(widget.value).strip()

    def _apply_model_choices(
        self,
        harness: str,
        info: dict | None,
        *,
        preferred_model: str | None = None,
        preferred_effort: str | None = None,
    ):
        self._model_cache[harness] = info
        current_model = preferred_model if preferred_model is not None else self._selected_model_value()
        current_effort = preferred_effort if preferred_effort is not None else self._selected_effort_value()
        model_opts, model_val, has_list = _model_select_options(info, current_model)
        self._has_model_list = has_list

        prev_syncing = self._syncing
        self._syncing = True
        try:
            model_select = self.widgets["model"]
            _set_select_options(model_select, model_opts, model_val)
            self.rows["model"].display = has_list

            custom_input = self.widgets["model_custom"]
            if not has_list:
                custom_input.value = current_model
            self.rows["model_custom"].display = not has_list

            self._apply_effort_choices(info, model_val if has_list else "", current_effort)
        finally:
            self._syncing = prev_syncing

    def _apply_effort_choices(self, info: dict | None, selected_model: str, current_effort: str):
        effort_opts, effort_val, visible = _effort_select_options(info, selected_model, current_effort)
        self._has_efforts = visible
        effort_select = self.widgets["effort"]
        _set_select_options(effort_select, effort_opts, effort_val)
        self.rows["effort"].display = visible

    @work(group="model-choices", exclusive=True)
    async def _load_models_for_harness(
        self,
        harness: str,
        *,
        preferred_model: str | None = None,
        preferred_effort: str | None = None,
    ):
        if harness in self._model_cache:
            info = self._model_cache[harness]
        else:
            info = await asyncio.to_thread(_fetch_model_choices, self.backend, self._model_scope, harness)
        if not self._loaded or self._current_harness() != harness:
            return
        self._apply_model_choices(
            harness,
            info,
            preferred_model=preferred_model,
            preferred_effort=preferred_effort,
        )


class StartAuditScreen(_ModelPickerMixin, FieldScreen):
    """Modal screen (`Ctrl-p -> redteam: Start audit`) to spawn a red-team auditor."""

    DEFAULT_CSS = FieldScreen.DEFAULT_CSS + _DROPDOWN_CSS + """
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
        self._audit_path: Path | None = None
        self._prompt_dirty = False
        self._name_dirty = False
        self._syncing = False
        self._loaded = False
        self._init_model_picker(self.root)

    def compose(self):
        with Vertical():
            yield Label("Start Red-Team Audit", classes="rt-title", markup=False)
            yield Static("Loading agents…", id="rt-loading", classes="cwarn", markup=False)
            yield VerticalScroll(id="rt-scroll")
            yield Label("Audit prompt (editable)", classes="rt-prompt-label", markup=False)
            yield TextArea("", id="rt-prompt")
            yield Static("", classes="cerror", markup=False)
            yield Static("Tab: next field · Enter/Space: dropdown · Ctrl+Enter: start audit · Esc: cancel",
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
            model_scope = audit_path if (audit_path / "universe.json").is_file() else self.root
            harnesses = plugin.available_harnesses(model_scope)
            if not harnesses:
                harnesses = plugin.available_harnesses(top) or ["agy", "claude", "codex"]
            default_harness = str(self._settings.get("default_harness") or "agy")
            if default_harness not in harnesses:
                default_harness = harnesses[0]
            initial_models = _fetch_model_choices(self.backend, model_scope, default_harness)
            return found, denied, harnesses, default_harness, model_scope, audit_path, initial_models

        try:
            found, denied, harnesses, default_harness, model_scope, audit_path, initial_models = await asyncio.to_thread(fetch)
        except Exception as error:
            self._load_failed(str(error))
            return
        self._audit_path = audit_path
        self._model_scope = model_scope
        self._populate(found, denied, harnesses, default_harness, initial_models)

    def _load_failed(self, message: str):
        self.query_one("#rt-loading", Static).display = False
        self.error(message)

    def _populate(self, found, denied, harnesses: list[str], default_harness: str, initial_models: dict | None):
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

        target_options: list[tuple[str, str]] = []
        for _is_auditor, uni, agent in ordered:
            self._targets[agent.id] = (uni.path, uni.name, agent)
            target_options.append((f"{agent.name} ({uni.name} · {agent.harness})", agent.id))

        initial_target = selected_id if selected_id in self._targets else target_options[0][1]
        harness_options = [(h, h) for h in harnesses]

        target_agent = self._targets[initial_target][2]
        name_prefix = str(self._settings.get("name_prefix") or "redteam")
        suggested_name = plugin.suggest_auditor_name(self._audit_path, target_agent.name, prefix=name_prefix)
        default_model = str(self._settings.get("default_model") or "")
        default_effort = str(self._settings.get("default_effort") or "")
        default_days = str(self._settings.get("default_days", 40))
        default_focus = str(self._settings.get("default_focus") or "")

        model_opts, model_val, has_model_list = _model_select_options(initial_models, default_model)
        effort_opts, effort_val, has_efforts = _effort_select_options(
            initial_models, model_val if has_model_list else "", default_effort
        )
        self._model_cache[default_harness] = initial_models
        self._has_model_list = has_model_list
        self._has_efforts = has_efforts

        scroll = self.query_one("#rt-scroll", VerticalScroll)
        self._syncing = True
        try:
            rows = [
                self._select_row("target", "Target agent", target_options, initial_target, "rt-target"),
                self._input_row("name", "Auditor name", suggested_name, "auto", "rt-name"),
                self._select_row("harness", "Harness", harness_options, default_harness, "rt-harness"),
                self._select_row("model", "Model", model_opts, model_val, "rt-model"),
                self._input_row("model_custom", "Model", default_model, "(harness default)", "rt-model-custom"),
                self._select_row("effort", "Effort", effort_opts, effort_val, "rt-effort"),
                self._input_row("days", "Lookback (days)", default_days, "40", "rt-days"),
                self._input_row("focus", "Focus", default_focus, "(optional, e.g. auth or runtime)", "rt-focus"),
            ]
            for row in rows:
                scroll.mount(row)
            self.rows["model"].display = has_model_list
            self.rows["model_custom"].display = not has_model_list
            self.rows["effort"].display = has_efforts
            self._loaded = True
            self._sync_prompt()
        finally:
            self._syncing = False
        if "target" in self.widgets:
            self.widgets["target"].focus()

    def _current_target(self):
        if not self._loaded or "target" not in self.widgets:
            return None
        val = self.widgets["target"].value
        if val is Select.NULL:
            return None
        return self._targets.get(str(val))

    def _sync_prompt(self):
        info = self._current_target()
        if not info:
            return
        _uni_path, _uni_name, agent = info
        if not self._name_dirty and "name" in self.widgets:
            name_prefix = str(self._settings.get("name_prefix") or "redteam")
            self.widgets["name"].value = plugin.suggest_auditor_name(self._audit_path, agent.name, prefix=name_prefix)
        if not self._prompt_dirty:
            days_raw = self.widgets["days"].value.strip() if "days" in self.widgets else "40"
            try:
                days = max(1, int(days_raw))
            except ValueError:
                days = int(self._settings.get("default_days", 40))
            focus = self.widgets["focus"].value.strip() if "focus" in self.widgets else ""
            session = agent.session()
            workspace = str(session.workspace) if getattr(session, "workspace", None) else ""
            audit_path = self._audit_path if (self._audit_path and self._audit_path.is_dir()) else None
            template = store.load_prompt_template(audit_path, self.root, self._settings)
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
            return
        if event.input in (self.widgets.get("days"), self.widgets.get("focus")):
            self._syncing = True
            try:
                self._sync_prompt()
            finally:
                self._syncing = False

    def on_select_changed(self, event: Select.Changed):
        if not self._loaded or self._syncing:
            return
        if event.select is self.widgets.get("target"):
            self._syncing = True
            try:
                self._sync_prompt()
            finally:
                self._syncing = False
        elif event.select is self.widgets.get("harness"):
            harness = self._current_harness()
            if harness:
                self._load_models_for_harness(harness, preferred_model="", preferred_effort="")
        elif event.select is self.widgets.get("model"):
            harness = self._current_harness()
            info = self._model_cache.get(harness)
            self._syncing = True
            try:
                self._apply_effort_choices(info, self._selected_model_value(), self._selected_effort_value())
            finally:
                self._syncing = False

    def on_text_area_changed(self, event):
        if self._loaded and not self._syncing:
            self._prompt_dirty = True

    def action_save(self):
        if self.saving or not self._loaded:
            return
        target_val = self.widgets["target"].value
        target_id = None if target_val is Select.NULL else str(target_val)
        if not target_id or target_id not in self._targets:
            self.error("Pick a target agent first.")
            return
        days_text = str(self.widgets["days"].value or "").strip()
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
        name = str(self.widgets["name"].value or "").strip() or None
        harness = self._current_harness() or None
        model = self._selected_model_value() or None
        effort = self._selected_effort_value() or None
        focus = str(self.widgets["focus"].value or "").strip()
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


class SettingsScreen(_ModelPickerMixin, FieldScreen):
    """Settings screen (`P -> redteam -> Enter`) with mv2-backed Harness, Model & Effort dropdowns."""

    DEFAULT_CSS = FieldScreen.DEFAULT_CSS + _DROPDOWN_CSS + """
    SettingsScreen > Vertical {
        width: 90;
        max-width: 96%;
        height: auto;
        max-height: 90%;
        background: $mv-mantle;
        border: tall $mv-red;
        padding: 1 2;
    }
    SettingsScreen .rt-title {
        color: $mv-red;
        text-style: bold;
        margin-bottom: 1;
    }
    SettingsScreen .rt-hint {
        color: $mv-overlay1;
        margin-top: 1;
    }
    SettingsScreen #rt-settings-scroll {
        height: auto;
        max-height: 30;
    }
    """

    def __init__(self, root, backend):
        super().__init__(root, backend)
        self._settings = plugin.read_settings(self.root)
        self._syncing = False
        self._loaded = False
        self._init_model_picker(self.root)

    def compose(self):
        with Vertical():
            yield Label("Red-Team Settings", classes="rt-title", markup=False)
            yield Static("Loading harnesses and models…", id="rt-settings-loading", classes="cwarn", markup=False)
            yield VerticalScroll(id="rt-settings-scroll")
            yield Static("", classes="cerror", markup=False)
            yield Static("Tab: next field · Enter/Space: dropdown · Ctrl+Enter: save · Esc: cancel",
                         classes="rt-hint", markup=False)

    def on_mount(self):
        self._load_settings_choices()

    @work(exclusive=True)
    async def _load_settings_choices(self):
        def fetch():
            settings = plugin.read_settings(self.root)
            top = store.top_universe_path(self.root)
            subverse_name = str(settings.get("subverse") or "redteam")
            audit_path = top / "subverses" / subverse_name
            model_scope = audit_path if (audit_path / "universe.json").is_file() else self.root
            harnesses = plugin.available_harnesses(model_scope)
            if not harnesses:
                harnesses = plugin.available_harnesses(top) or ["agy", "claude", "codex"]
            default_harness = str(settings.get("default_harness") or "agy")
            if default_harness not in harnesses:
                harnesses = [default_harness, *harnesses]
            initial_models = _fetch_model_choices(self.backend, model_scope, default_harness)
            return settings, harnesses, default_harness, model_scope, initial_models

        try:
            settings, harnesses, default_harness, model_scope, initial_models = await asyncio.to_thread(fetch)
        except Exception as error:
            self.query_one("#rt-settings-loading", Static).display = False
            self.error(str(error))
            return
        self._settings = settings
        self._model_scope = model_scope
        self._populate(harnesses, default_harness, initial_models)

    def _populate(self, harnesses: list[str], default_harness: str, initial_models: dict | None):
        self.query_one("#rt-settings-loading", Static).display = False
        default_model = str(self._settings.get("default_model") or "")
        default_effort = str(self._settings.get("default_effort") or "")
        model_opts, model_val, has_model_list = _model_select_options(initial_models, default_model)
        effort_opts, effort_val, has_efforts = _effort_select_options(
            initial_models, model_val if has_model_list else "", default_effort
        )
        self._model_cache[default_harness] = initial_models
        self._has_model_list = has_model_list
        self._has_efforts = has_efforts

        scroll = self.query_one("#rt-settings-scroll", VerticalScroll)
        self._syncing = True
        try:
            rows = [
                self._input_row("subverse", "Red-team subverse", str(self._settings.get("subverse") or "redteam"),
                                "redteam", "rts-subverse"),
                self._input_row("name_prefix", "Auditor name prefix", str(self._settings.get("name_prefix") or "redteam"),
                                "redteam", "rts-prefix"),
                self._select_row("harness", "Default harness", [(h, h) for h in harnesses], default_harness, "rts-harness"),
                self._select_row("model", "Default model", model_opts, model_val, "rts-model"),
                self._input_row("model_custom", "Default model", default_model, "(harness default)", "rts-model-custom"),
                self._select_row("effort", "Default effort", effort_opts, effort_val, "rts-effort"),
                self._input_row("default_days", "Lookback (days)", str(self._settings.get("default_days", 40)),
                                "40", "rts-days"),
                self._input_row("default_focus", "Default focus", str(self._settings.get("default_focus") or ""),
                                "(optional)", "rts-focus"),
                self._input_row("template", "Subverse template", str(self._settings.get("template") or ""),
                                "(inherit parent)", "rts-template"),
                self._input_row("prompt_file", "Prompt file", str(self._settings.get("prompt_file") or "prompts/default.md"),
                                "prompts/default.md", "rts-prompt-file"),
                self._input_row("prompt_template", "Prompt override", str(self._settings.get("prompt_template") or ""),
                                "(uses prompt_file)", "rts-prompt-template"),
            ]
            for row in rows:
                scroll.mount(row)
            self.rows["model"].display = has_model_list
            self.rows["model_custom"].display = not has_model_list
            self.rows["effort"].display = has_efforts
            self._loaded = True
        finally:
            self._syncing = False
        if "subverse" in self.widgets:
            self.widgets["subverse"].focus()

    def on_select_changed(self, event: Select.Changed):
        if not self._loaded or self._syncing:
            return
        if event.select is self.widgets.get("harness"):
            harness = self._current_harness()
            if harness:
                self._load_models_for_harness(harness, preferred_model="", preferred_effort="")
        elif event.select is self.widgets.get("model"):
            harness = self._current_harness()
            info = self._model_cache.get(harness)
            self._syncing = True
            try:
                self._apply_effort_choices(info, self._selected_model_value(), self._selected_effort_value())
            finally:
                self._syncing = False

    def action_save(self):
        if self.saving or not self._loaded:
            return
        subverse = str(self.widgets["subverse"].value or "").strip()
        if not subverse:
            self.error("Red-team subverse cannot be empty.")
            return
        days_text = str(self.widgets["default_days"].value or "").strip()
        try:
            days = int(days_text)
            if days < 1 or days > 3650:
                raise ValueError
        except ValueError:
            self.error("Lookback (days) must be a whole number between 1 and 3650.")
            return
        changes = {
            "subverse": subverse,
            "name_prefix": str(self.widgets["name_prefix"].value or "").strip(),
            "default_harness": self._current_harness() or "agy",
            "default_model": self._selected_model_value(),
            "default_effort": self._selected_effort_value(),
            "default_days": days,
            "default_focus": str(self.widgets["default_focus"].value or "").strip(),
            "template": str(self.widgets["template"].value or "").strip(),
            "prompt_file": str(self.widgets["prompt_file"].value or "").strip() or "prompts/default.md",
            "prompt_template": str(self.widgets["prompt_template"].value or "").strip(),
        }
        self.saving = True
        self.error("")
        self._save_settings(changes)

    @work(exclusive=True)
    async def _save_settings(self, changes: dict):
        try:
            await asyncio.to_thread(plugin.mv.settings.edit, changes, self.root)
        except Exception as error:
            self.saving = False
            self.error(str(error))
            return
        self.saving = False
        self.dismiss("Red-team settings saved.")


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
