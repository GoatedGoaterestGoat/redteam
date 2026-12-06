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

_DEFAULT_PREFIX = "__default__:"

_FORM_CSS = """
.rt-row {
    height: 1;
}
.rt-label {
    width: 16;
    max-width: 40%;
    color: $mv-subtext0;
}
.rt-row Input {
    width: 1fr;
    height: 1;
    border: none;
    padding: 0 1;
    background: $mv-surface0;
}
.rt-row Input:focus {
    background: $mv-surface1;
    border: none;
}
.rt-row Select {
    width: 1fr;
    height: 1;
    border: none;
    background: $mv-surface0;
}
.rt-row Select:focus {
    background: $mv-surface1;
}
"""


def _is_default_token(value: object) -> bool:
    return value is None or value is Select.NULL or str(value).startswith(_DEFAULT_PREFIX)


def _selected_agent_id(app) -> str | None:
    """Best-effort read of the currently selected agent row on the dashboard, if any."""
    selected = getattr(app, "selected", None)
    if isinstance(selected, dict) and selected.get("id"):
        return str(selected["id"])
    return None


def _fetch_model_catalog(
    scope: Path,
    harness: str,
    fallback_scope: Path | None = None,
    *,
    resolve_model: str | None = None,
) -> dict:
    """Read a harness's allowed models & efforts via the public plugin API (`universe.harness(name).models()`)."""
    empty = {
        "models": [],
        "aliases": {},
        "free_form": True,
        "unset": True,
        "default_model": None,
        "default_label": None,
        "error": None,
    }
    if plugin.mv is None or not harness:
        return empty

    def _query(target_scope: Path):
        h = plugin.mv.universe(target_scope).harness(harness)
        return target_scope, h, h.models()

    try:
        used_scope, h, catalog = _query(scope)
    except api.AccessDenied:
        if fallback_scope is not None and fallback_scope != scope:
            try:
                used_scope, h, catalog = _query(fallback_scope)
            except (api.ModelsUnavailable, api.Error) as exc:
                return {**empty, "error": str(exc)}
        else:
            return empty
    except (api.ModelsUnavailable, api.Error) as exc:
        return {**empty, "error": str(exc)}

    h_settings = {}
    try:
        info = plugin.mv.harness_info(used_scope, harness)
        if isinstance(getattr(info, "settings", None), dict):
            h_settings = info.settings
    except api.Error:
        h_settings = {}
    model_names = h_settings.get("model_names") if isinstance(h_settings.get("model_names"), dict) else {}

    narrowed = not catalog.free_form
    models_list = []
    by_id: dict[str, dict] = {}
    alias_map: dict[str, str] = {}
    catalog_default_model = None
    catalog_default_label = None
    for m in catalog.models:
        mid = str(m.id)
        efforts = [str(e) for e in (m.efforts or ()) if e]
        effort_unset = True
        if narrowed and efforts:
            try:
                effort_unset = bool(h.check(mid, effort=None).ok)
            except api.Error:
                effort_unset = True
        display_name = str(model_names.get(mid) or m.name or mid)
        entry = {
            "id": mid,
            "name": display_name,
            "aliases": [str(a) for a in (getattr(m, "aliases", ()) or ()) if a],
            "efforts": efforts,
            "default": bool(m.default),
            "effort_unset": effort_unset,
        }
        models_list.append(entry)
        by_id[mid] = entry
        for alias in entry["aliases"]:
            alias_map.setdefault(alias, mid)
        if m.default and catalog_default_model is None:
            catalog_default_model = mid
            catalog_default_label = display_name

    # Resolve any saved alias (e.g. "sonnet") not already in aliases via public harness.check().
    for candidate in (resolve_model, h_settings.get("model")):
        raw = str(candidate or "").strip()
        if not raw or raw in by_id or raw in alias_map:
            continue
        try:
            chk = h.check(raw, effort=None)
            if chk.ok and chk.model and chk.model in by_id:
                alias_map[raw] = chk.model
        except api.Error:
            pass

    configured_model = str(h_settings.get("model") or "").strip()
    if configured_model:
        resolved_cfg = alias_map.get(configured_model, configured_model)
        if resolved_cfg in by_id:
            default_model = resolved_cfg
            default_label = str(model_names.get(configured_model) or by_id[resolved_cfg]["name"])
        elif not narrowed:
            default_model = None
            default_label = str(model_names.get(configured_model) or configured_model)
        else:
            default_model = None
            default_label = None
    elif not narrowed:
        default_model = catalog_default_model
        default_label = catalog_default_label
    else:
        default_model = None
        default_label = None

    unset_allowed = (not narrowed) or (default_model is not None)
    return {
        "models": models_list,
        "aliases": alias_map,
        "free_form": bool(catalog.free_form),
        "unset": unset_allowed,
        "default_model": default_model,
        "default_label": default_label,
        "error": None,
    }


def _resolve_model_id(info: dict | None, model_name: str) -> str:
    clean = (model_name or "").strip()
    if not clean or not isinstance(info, dict):
        return clean
    aliases = info.get("aliases") or {}
    return str(aliases.get(clean, clean))


def _model_select_options(
    info: dict | None,
    current_model: str,
    default_token: str,
) -> tuple[list[tuple[str, str]], str, bool]:
    """Return (options, selected_value, has_list) for the Model Select dropdown."""
    if not isinstance(info, dict) or not info.get("models"):
        return [("default", default_token)], default_token, False

    options: list[tuple[str, str]] = []
    unset_allowed = info.get("unset", True) is not False
    if unset_allowed:
        default_label = info.get("default_label")
        label = f"default ({api.text.clean(default_label)})" if default_label else "default"
        options.append((label, default_token))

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
    resolved_current = _resolve_model_id(info, clean_current)
    if resolved_current and resolved_current in seen_values:
        selected = resolved_current
    elif clean_current and info.get("free_form", True):
        options.append((f"{api.text.clean(clean_current)} (custom)", clean_current))
        seen_values.add(clean_current)
        selected = clean_current
    elif unset_allowed:
        selected = default_token
    else:
        selected = options[0][1]
    return options, selected, True


def _effective_model(info: dict | None, selected_model: str) -> dict | None:
    """Resolve the model dict whose efforts apply (explicit model, or configured default_model when unset)."""
    if not isinstance(info, dict) or not info.get("models"):
        return None
    target_id = "" if _is_default_token(selected_model) or not selected_model else _resolve_model_id(info, selected_model)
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
    default_token: str,
) -> tuple[list[tuple[str, str]], str, bool]:
    """Return (options, selected_value, visible) for the Effort Select dropdown."""
    effective = _effective_model(info, selected_model)
    efforts = [str(e) for e in (effective.get("efforts") or ()) if e] if effective else []
    if not efforts:
        return [("default", default_token)], default_token, False

    effort_unset = effective.get("effort_unset", True) is not False
    options: list[tuple[str, str]] = [("default", default_token)] if effort_unset else []
    options.extend((e, e) for e in efforts)
    valid = {val for _, val in options}
    clean_current = (current_effort or "").strip()
    if clean_current and clean_current in valid:
        selected = clean_current
    elif effort_unset:
        selected = default_token
    else:
        selected = efforts[0]
    return options, selected, True


class _ModelPickerMixin:
    """Shared Harness / Model / Effort dropdown plumbing backed by mv2's public harness.models() API."""

    def _init_model_picker(self, model_scope: Path):
        self._model_scope = model_scope
        self._model_cache: dict[str, dict] = {}
        self._has_model_list = False
        self._has_efforts = False
        self._option_gen = 0
        self._last_harness = ""
        self._last_model = ""

    def _next_default_token(self) -> str:
        """Fresh default sentinel so Textual's public Select.value watcher always refreshes closed labels."""
        self._option_gen += 1
        return f"{_DEFAULT_PREFIX}{self._option_gen}"

    def _select_row(self, key: str, label: str, options: list[tuple[str, str]], value: str, widget_id: str) -> Horizontal:
        widget = Select(options, value=value, allow_blank=False, compact=True, id=widget_id)
        self.widgets[key] = widget
        row = Horizontal(Label(label, classes="rt-label", markup=False), widget, classes="rt-row")
        self.rows[key] = row
        return row

    def _input_row(self, key: str, label: str, value: str, placeholder: str, widget_id: str) -> Horizontal:
        widget = Input(value=value, placeholder=placeholder, id=widget_id)
        self.widgets[key] = widget
        row = Horizontal(Label(label, classes="rt-label", markup=False), widget, classes="rt-row")
        self.rows[key] = row
        return row

    def _current_harness(self) -> str:
        widget = self.widgets.get("harness")
        if widget is None or widget.value is Select.NULL:
            return self._last_harness
        return str(widget.value)

    def _selected_model_value(self) -> str:
        if self._has_model_list:
            widget = self.widgets.get("model")
            if widget is None or _is_default_token(widget.value):
                return ""
            return str(widget.value).strip()
        custom = self.widgets.get("model_custom")
        return str(custom.value).strip() if custom is not None else ""

    def _selected_effort_value(self) -> str:
        if not self._has_efforts:
            return ""
        widget = self.widgets.get("effort")
        if widget is None or _is_default_token(widget.value):
            return ""
        return str(widget.value).strip()

    def _apply_model_choices(
        self,
        harness: str,
        info: dict,
        *,
        preferred_model: str | None = None,
        preferred_effort: str | None = None,
    ):
        self._model_cache[harness] = info
        current_model = preferred_model if preferred_model is not None else self._selected_model_value()
        current_effort = preferred_effort if preferred_effort is not None else self._selected_effort_value()
        model_token = self._next_default_token()
        model_opts, model_val, has_list = _model_select_options(info, current_model, model_token)
        self._has_model_list = has_list

        model_select = self.widgets["model"]
        model_select.set_options(model_opts)
        model_select.value = model_val
        self.rows["model"].display = has_list

        custom_input = self.widgets["model_custom"]
        if not has_list:
            custom_input.value = current_model
        self.rows["model_custom"].display = not has_list

        normalized_model = "" if (not has_list or _is_default_token(model_val)) else model_val
        self._last_model = normalized_model
        self._apply_effort_choices(info, normalized_model, current_effort)

        if info.get("error"):
            self.error(str(info["error"]))
        else:
            self.error("")

    def _apply_effort_choices(self, info: dict | None, selected_model: str, current_effort: str):
        effort_token = self._next_default_token()
        effort_opts, effort_val, visible = _effort_select_options(info, selected_model, current_effort, effort_token)
        self._has_efforts = visible
        effort_select = self.widgets["effort"]
        effort_select.set_options(effort_opts)
        effort_select.value = effort_val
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
            info = await asyncio.to_thread(_fetch_model_catalog, self._model_scope, harness, self.root)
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

    DEFAULT_CSS = FieldScreen.DEFAULT_CSS + _FORM_CSS + """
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
        self._settings = plugin.read_audit_settings(self.root)
        self._audit_path: Path | None = None
        self._auto_name = ""
        self._auto_prompt = ""
        self._last_target = ""
        self._last_days = ""
        self._last_focus = ""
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
            settings = plugin.read_audit_settings(self.root)
            found, denied = plugin.list_tree_agents(self.root)
            top = store.top_universe_path(self.root)
            subverse_name = str(settings.get("subverse") or "redteam")
            audit_path = top / "subverses" / subverse_name
            model_scope = audit_path if (audit_path / "universe.json").is_file() else top
            harnesses = plugin.available_harnesses(model_scope)
            if not harnesses:
                harnesses = plugin.available_harnesses(top) or ["agy", "claude", "codex"]
            configured_harness = str(settings.get("default_harness") or "agy")
            default_harness = configured_harness if configured_harness in harnesses else harnesses[0]
            saved_model = str(settings.get("default_model") or "") if default_harness == configured_harness else ""
            initial_models = _fetch_model_catalog(
                model_scope, default_harness, self.root, resolve_model=saved_model
            )
            return settings, found, denied, harnesses, configured_harness, default_harness, model_scope, audit_path, initial_models

        try:
            (
                settings, found, denied, harnesses, configured_harness,
                default_harness, model_scope, audit_path, initial_models,
            ) = await asyncio.to_thread(fetch)
        except Exception as error:
            self._load_failed(str(error))
            return
        self._settings = settings
        self._audit_path = audit_path
        self._model_scope = model_scope
        self._populate(found, denied, harnesses, configured_harness, default_harness, initial_models)

    def _load_failed(self, message: str):
        self.query_one("#rt-loading", Static).display = False
        self.error(message)

    def _populate(
        self,
        found,
        denied,
        harnesses: list[str],
        configured_harness: str,
        default_harness: str,
        initial_models: dict,
    ):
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
        same_harness = (default_harness == configured_harness)
        default_model = str(self._settings.get("default_model") or "") if same_harness else ""
        default_effort = str(self._settings.get("default_effort") or "") if same_harness else ""
        default_days = str(self._settings.get("default_days", 40))
        default_focus = str(self._settings.get("default_focus") or "")

        model_token = self._next_default_token()
        effort_token = self._next_default_token()
        model_opts, model_val, has_model_list = _model_select_options(initial_models, default_model, model_token)
        normalized_model = "" if (not has_model_list or _is_default_token(model_val)) else model_val
        effort_opts, effort_val, has_efforts = _effort_select_options(
            initial_models, normalized_model, default_effort, effort_token
        )
        self._model_cache[default_harness] = initial_models
        self._has_model_list = has_model_list
        self._has_efforts = has_efforts
        self._last_harness = default_harness
        self._last_model = normalized_model
        self._last_target = initial_target
        self._last_days = default_days
        self._last_focus = default_focus
        self._auto_name = suggested_name

        scroll = self.query_one("#rt-scroll", VerticalScroll)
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
        self._sync_prompt(force=True)
        if initial_models.get("error"):
            self.error(str(initial_models["error"]))
        if "target" in self.widgets:
            self.widgets["target"].focus()

    def _current_target(self):
        if not self._loaded or "target" not in self.widgets:
            return None
        val = self.widgets["target"].value
        key = self._last_target if val is Select.NULL else str(val)
        return self._targets.get(key)

    def _sync_prompt(self, *, force: bool = False):
        info = self._current_target()
        if not info:
            return
        _uni_path, _uni_name, agent = info
        name_widget = self.widgets.get("name")
        if name_widget is not None and (force or name_widget.value == self._auto_name):
            name_prefix = str(self._settings.get("name_prefix") or "redteam")
            suggested = plugin.suggest_auditor_name(self._audit_path, agent.name, prefix=name_prefix)
            self._auto_name = suggested
            if name_widget.value != suggested:
                name_widget.value = suggested

        prompt_widget = self.query_one("#rt-prompt", TextArea)
        if force or prompt_widget.text == self._auto_prompt:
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
            self._auto_prompt = rendered
            if prompt_widget.text != rendered:
                prompt_widget.load_text(rendered)

    def on_input_changed(self, event):
        if not self._loaded:
            return
        if event.input is self.widgets.get("days"):
            if event.value != self._last_days:
                self._last_days = event.value
                self._sync_prompt()
        elif event.input is self.widgets.get("focus"):
            if event.value != self._last_focus:
                self._last_focus = event.value
                self._sync_prompt()

    def on_select_changed(self, event: Select.Changed):
        if not self._loaded:
            return
        if event.select is self.widgets.get("target"):
            target_val = "" if event.value is Select.NULL else str(event.value)
            if target_val and target_val != self._last_target:
                self._last_target = target_val
                self._sync_prompt()
        elif event.select is self.widgets.get("harness"):
            harness = self._current_harness()
            if harness and harness != self._last_harness:
                self._last_harness = harness
                self._load_models_for_harness(harness, preferred_model="", preferred_effort="")
        elif event.select is self.widgets.get("model"):
            selected_model = self._selected_model_value()
            if selected_model != self._last_model:
                self._last_model = selected_model
                info = self._model_cache.get(self._current_harness())
                self._apply_effort_choices(info, selected_model, self._selected_effort_value())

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
        # Pass explicit strings ("" when unset / unsupported) so saved defaults for another harness never leak.
        model = self._selected_model_value()
        effort = self._selected_effort_value()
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
        model: str,
        effort: str,
        days: int,
        focus: str,
        prompt_text: str,
    ):
        def _validate_and_start():
            if harness and model and plugin.mv is not None:
                try:
                    check = plugin.mv.universe(self._model_scope).harness(harness).check(
                        model, effort=effort or None
                    )
                    if not check.ok:
                        raise api.Error(check.reason or f"Model {model!r} is not accepted by harness {harness!r}")
                except api.ModelsUnavailable:
                    pass
            return plugin.start_audit(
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

        try:
            result = await asyncio.to_thread(_validate_and_start)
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
    """Settings screen (`P -> redteam -> Enter`) with public-API Harness, Model & Effort dropdowns."""

    DEFAULT_CSS = FieldScreen.DEFAULT_CSS + _FORM_CSS + """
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
        self._loaded = False
        self._init_model_picker(self.root)

    def compose(self):
        with Vertical():
            yield Label("Red-Team Settings", classes="rt-title", markup=False)
            yield Static("Loading harnesses and models…", id="rt-settings-loading", classes="cwarn", markup=False)
            yield Static("", id="rt-settings-note", classes="cwarn", markup=False)
            yield VerticalScroll(id="rt-settings-scroll")
            yield Static("", classes="cerror", markup=False)
            yield Static("Tab: next field · Enter/Space: dropdown · Ctrl+Enter: save · Esc: cancel",
                         classes="rt-hint", markup=False)

    def on_mount(self):
        self.query_one("#rt-settings-note", Static).display = False
        self._load_settings_choices()

    @work(exclusive=True)
    async def _load_settings_choices(self):
        def fetch():
            settings = plugin.read_settings(self.root)
            top = store.top_universe_path(self.root)
            subverse_name = str(settings.get("subverse") or "redteam")
            audit_path = top / "subverses" / subverse_name
            model_scope = audit_path if (audit_path / "universe.json").is_file() else self.root
            configured = plugin.available_harnesses(model_scope)
            if not configured:
                configured = plugin.available_harnesses(top) or ["agy", "claude", "codex"]
            harnesses = list(configured)
            default_harness = str(settings.get("default_harness") or "agy")
            missing_harness = default_harness not in configured
            if missing_harness:
                harnesses = [default_harness, *harnesses]
            initial_models = (
                _fetch_model_catalog(
                    model_scope,
                    default_harness,
                    self.root,
                    resolve_model=str(settings.get("default_model") or ""),
                )
                if not missing_harness
                else {"models": [], "aliases": {}, "free_form": True, "unset": True, "default_model": None, "default_label": None, "error": None}
            )
            notes = []
            if self.root.resolve() != top:
                top_name = top.name
                try:
                    top_name = plugin.mv.universe(top).name
                except Exception:
                    pass
                notes.append(f"Note: audits read defaults from the top universe ({top_name}) unless run with --subverse .")
            if missing_harness:
                notes.append(f"Default harness {default_harness!r} is not configured here; launches will fall back to another harness.")
            return settings, harnesses, default_harness, model_scope, initial_models, notes

        try:
            settings, harnesses, default_harness, model_scope, initial_models, notes = await asyncio.to_thread(fetch)
        except Exception as error:
            self.query_one("#rt-settings-loading", Static).display = False
            self.error(str(error))
            return
        self._settings = settings
        self._model_scope = model_scope
        self._populate(harnesses, default_harness, initial_models, notes)

    def _populate(self, harnesses: list[str], default_harness: str, initial_models: dict, notes: list[str]):
        self.query_one("#rt-settings-loading", Static).display = False
        note_widget = self.query_one("#rt-settings-note", Static)
        if notes:
            note_widget.update("\n".join(notes))
            note_widget.display = True
        else:
            note_widget.display = False

        default_model = str(self._settings.get("default_model") or "")
        default_effort = str(self._settings.get("default_effort") or "")
        model_token = self._next_default_token()
        effort_token = self._next_default_token()
        model_opts, model_val, has_model_list = _model_select_options(initial_models, default_model, model_token)
        normalized_model = "" if (not has_model_list or _is_default_token(model_val)) else model_val
        effort_opts, effort_val, has_efforts = _effort_select_options(
            initial_models, normalized_model, default_effort, effort_token
        )
        self._model_cache[default_harness] = initial_models
        self._has_model_list = has_model_list
        self._has_efforts = has_efforts
        self._last_harness = default_harness
        self._last_model = normalized_model
        self._initial_harness = default_harness
        self._initial_model_raw = default_model
        self._initial_model_resolved = normalized_model if has_model_list else default_model
        self._initial_effort = default_effort

        scroll = self.query_one("#rt-settings-scroll", VerticalScroll)
        rows = [
            self._input_row("subverse", "Audit subverse", str(self._settings.get("subverse") or "redteam"),
                            "redteam", "rts-subverse"),
            self._input_row("name_prefix", "Name prefix", str(self._settings.get("name_prefix") or "redteam"),
                            "redteam", "rts-prefix"),
            self._select_row("harness", "Harness", [(h, h) for h in harnesses], default_harness, "rts-harness"),
            self._select_row("model", "Model", model_opts, model_val, "rts-model"),
            self._input_row("model_custom", "Model", default_model, "(harness default)", "rts-model-custom"),
            self._select_row("effort", "Effort", effort_opts, effort_val, "rts-effort"),
            self._input_row("default_days", "Lookback (days)", str(self._settings.get("default_days", 40)),
                            "40", "rts-days"),
            self._input_row("default_focus", "Focus", str(self._settings.get("default_focus") or ""),
                            "(optional)", "rts-focus"),
            self._input_row("template", "Template", str(self._settings.get("template") or ""),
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
        if initial_models.get("error"):
            self.error(str(initial_models["error"]))
        if "subverse" in self.widgets:
            self.widgets["subverse"].focus()

    def on_select_changed(self, event: Select.Changed):
        if not self._loaded:
            return
        if event.select is self.widgets.get("harness"):
            harness = self._current_harness()
            if harness and harness != self._last_harness:
                self._last_harness = harness
                self._load_models_for_harness(harness, preferred_model="", preferred_effort="")
        elif event.select is self.widgets.get("model"):
            selected_model = self._selected_model_value()
            if selected_model != self._last_model:
                self._last_model = selected_model
                info = self._model_cache.get(self._current_harness())
                self._apply_effort_choices(info, selected_model, self._selected_effort_value())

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
        chosen_harness = self._current_harness() or "agy"
        chosen_model = self._selected_model_value()
        unchanged_selection = (
            chosen_harness == self._initial_harness
            and chosen_model == self._initial_model_resolved
        )
        saved_model = self._initial_model_raw if unchanged_selection else chosen_model
        if self._has_efforts:
            saved_effort = self._selected_effort_value()
        else:
            info = self._model_cache.get(chosen_harness)
            effective = _effective_model(info, chosen_model) if self._has_model_list else None
            # When the effort row is hidden (no model list or custom/unlisted model) and the user
            # didn't switch harness or model, keep the saved effort instead of wiping it.
            saved_effort = self._initial_effort if (effective is None and unchanged_selection) else ""
        changes = {
            "subverse": subverse,
            "name_prefix": str(self.widgets["name_prefix"].value or "").strip(),
            "default_harness": chosen_harness,
            "default_model": saved_model,
            "default_effort": saved_effort,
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
        max-width: 96%;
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
    AssignTargetScreen #rt-assign-scroll Label {
        width: 11;
    }
    """

    def __init__(self, root, backend):
        super().__init__(root, backend)
        self._agents: dict[str, tuple] = {}
        self._settings = plugin.read_audit_settings(self.root)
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
            Field("auditor", ("auditor",), "Auditor", "choice", options=tuple(options), initial=initial_auditor),
            Field("target", ("target",), "Target", "choice", options=tuple(options), initial=initial_target),
            Field("days", ("days",), "Lookback", "int", placeholder="40",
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
