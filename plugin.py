"""Bundled redteam plugin: audit assignments, target trace helpers, dashboard columns, panel and launcher."""
from __future__ import annotations

from datetime import datetime, timezone
import json
from pathlib import Path

from multiverse.plugins import api

from . import store, traces

mv = None  # bound during register(mv)


# Settings & universe helpers -------------------------------------------------

SUBVERSE_DESCRIPTION = "Red-team auditors reviewing other agents' work, traces, code, and decisions."


def read_settings(root: Path | str) -> dict:
    """Effective redteam settings for `root`, falling back to defaults."""
    base = {
        "schema": 1,
        "subverse": "redteam",
        "template": "",
        "default_harness": "agy",
        "default_model": "",
        "default_effort": "",
        "default_days": 40,
        "default_focus": "",
        "prompt_file": "prompts/default.md",
        "prompt_template": "",
    }
    if mv is None:
        return base
    try:
        vals, problem = mv.settings.read(root)
        if not problem and isinstance(vals, dict):
            base.update({k: v for k, v in vals.items() if v is not None})
    except api.Error:
        pass
    return base


def _iter_tree_agents(root: Path | str):
    """Yield (Universe, Agent) across every universe in the tree where redteam has observe access."""
    top = store.top_universe_path(root)
    denied: list[Path] = []
    found = []
    for uni_path in store.universe_tree_paths(top):
        uni = mv.universe(uni_path)
        try:
            for agent in uni.agents(recursive=False):
                found.append((uni, agent))
        except api.AccessDenied:
            denied.append(uni_path)
        except api.Error:
            continue
    return found, denied


def list_tree_agents(root: Path | str):
    """Public helper for screens and CLI: returns ([(Universe, Agent)], denied_paths)."""
    return _iter_tree_agents(root)


def resolve_target(root: Path | str, reference: str, *, target_universe: str | None = None):
    """Find a target Agent by ID or name in `target_universe` or anywhere in the universe tree."""
    ref = (reference or "").strip()
    if not ref:
        raise api.Error("Target agent name or ID is required.")
    if target_universe:
        uni = mv.universe(target_universe)
        try:
            return uni, uni.agent(ref)
        except api.AccessDenied as error:
            raise api.Error(
                f"redteam needs at least observe access in {uni.name} to inspect {ref}: "
                f"run `mv2 -u {uni.path} plugins enable redteam --grant observe`"
            ) from None
    found, denied = _iter_tree_agents(root)
    exact_id = [(u, a) for u, a in found if a.id == ref]
    if exact_id:
        return exact_id[0]
    exact_name = [(u, a) for u, a in found if a.name == ref]
    if len(exact_name) == 1:
        return exact_name[0]
    if len(exact_name) > 1:
        root_resolved = Path(root).resolve()
        in_root = [(u, a) for u, a in exact_name if u.path.resolve() == root_resolved]
        if len(in_root) == 1:
            return in_root[0]
        top_resolved = store.top_universe_path(root)
        in_top = [(u, a) for u, a in exact_name if u.path.resolve() == top_resolved]
        if len(in_top) == 1:
            return in_top[0]
        choices = ", ".join(f"{a.name} ({u.name}: {a.id[:8]})" for u, a in exact_name)
        raise api.Error(f"Multiple agents named {ref!r}: {choices}. Pass --target-universe or full agent ID.")
    prefix = [(u, a) for u, a in found if a.id.startswith(ref)]
    if len(prefix) == 1:
        return prefix[0]
    if denied:
        hint = ", ".join(str(p) for p in denied)
        raise api.Error(
            f"No accessible agent matching {ref!r}. redteam is off in: {hint}. "
            f"Enable it there with `mv2 -u <UNIVERSE> plugins enable redteam --grant observe`."
        )
    raise api.Error(f"No agent matching {ref!r} found in this universe tree.")


def resolve_auditor(root: Path | str, auditor_ref: str | None = None):
    """Resolve the red-team auditor agent (explicit ref, or current agent inside an agent session)."""
    if auditor_ref:
        return resolve_target(root, auditor_ref)
    current = mv.current_agent()
    if current is not None:
        return mv.universe(current.universe), current
    raise api.Error("Specify --agent AUDITOR (or run this command from inside a red-team agent session).")


def available_harnesses(uni_path: Path | str) -> list[str]:
    """Names of harnesses configured in `uni_path`."""
    harnesses_dir = Path(uni_path) / "harnesses"
    if not harnesses_dir.is_dir():
        return []
    names = []
    for child in sorted(harnesses_dir.iterdir()):
        if child.is_dir() and (child / "harness.json").is_file():
            names.append(child.name)
    return names


def pick_harness(uni_path: Path | str, requested: str | None, settings: dict) -> str:
    configured = available_harnesses(uni_path)
    if requested:
        if configured and requested not in configured:
            raise api.Error(f"Harness {requested!r} is not configured in {uni_path} (available: {', '.join(configured)})")
        return requested
    default = str(settings.get("default_harness") or "").strip()
    if default and (not configured or default in configured):
        return default
    for preferred in ("agy", "claude", "codex", "pi"):
        if preferred in configured:
            return preferred
    if configured:
        return configured[0]
    return "codex"


def next_auditor_name(audit_uni, target_name: str, requested: str | None = None) -> str:
    existing = set()
    try:
        existing = {a.name for a in audit_uni.agents(recursive=False)}
    except api.Error:
        pass
    base = (requested or f"redteam-{store.slugify(target_name)}").strip()
    if requested:
        if base in existing:
            raise api.Error(f"Agent {base!r} already exists in {audit_uni.name}")
        return base
    if base not in existing:
        return base
    idx = 2
    while f"{base}-{idx}" in existing:
        idx += 1
    return f"{base}-{idx}"


def _apply_overlay(child_path: Path, *, overwrite: bool = True) -> None:
    """Overlay redteam-specific definitions (bootstrap, view, starter prompt, audit workflow) onto a new subverse.

    Inheriting from the parent via `template=None` preserves custom harnesses, model subsets, and clean
    `template-files.json` refresh tracking (never recording a content-hashed plugin cache path).
    """
    overlay = Path(mv.directory) / "overlay"
    if overlay.is_dir():
        for src in sorted(overlay.rglob("*")):
            if not src.is_file():
                continue
            rel = src.relative_to(overlay)
            dest = child_path / rel
            if not overwrite and dest.exists():
                continue
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_bytes(src.read_bytes())

    plugins_file = child_path / "plugins.json"
    data = {"schema": 1, "enabled": {}}
    if plugins_file.is_file():
        try:
            existing = json.loads(plugins_file.read_text(encoding="utf-8"))
            if isinstance(existing, dict):
                data = existing
        except (OSError, ValueError):
            pass
    enabled = dict(data.get("enabled") or {}) if isinstance(data.get("enabled"), dict) else {}
    enabled["redteam"] = True
    data["schema"] = int(data.get("schema") or 1)
    data["enabled"] = enabled
    api.files.write_json(plugins_file, data)

    meta_file = child_path / "universe.json"
    if meta_file.is_file():
        try:
            meta = json.loads(meta_file.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            meta = None
        if isinstance(meta, dict) and (overwrite or not str(meta.get("description") or "").strip()):
            meta["description"] = SUBVERSE_DESCRIPTION
            api.files.write_json(meta_file, meta)


def resolve_audit_universe(root: Path | str, subverse_name: str | None, template_name: str | None = None, *, workspace: str | None = None):
    """Find or create the subverse where red-team auditors live."""
    root_path = Path(root).resolve()
    if subverse_name in (".", "here"):
        return mv.universe(root_path)
    wanted = (subverse_name or "redteam").strip()
    current_uni = mv.universe(root_path)
    if root_path.parent.name == "subverses" and root_path.name == wanted:
        return current_uni
    top_path = store.top_universe_path(root_path)
    candidate = top_path / "subverses" / wanted
    if (candidate / "universe.json").is_file():
        return mv.universe(candidate)
    top_uni = mv.universe(top_path)
    explicit_template = (template_name or "").strip() or None
    try:
        created = top_uni.subverse(wanted, template=explicit_template, workspace=workspace)
    except api.AccessDenied:
        raise api.Error(
            f"redteam needs act access in {top_uni.name} to create subverse {wanted!r}: "
            f"run `mv2 -u {top_uni.path} plugins grant redteam act` (or create it with `mv2 -u {top_uni.path} subverse {wanted}`)."
        ) from None
    _apply_overlay(created.path, overwrite=(explicit_template is None))
    return created


def build_task_prompt(
    user_prompt: str,
    *,
    target,
    target_workspace: str | None,
    focus: str,
    days: int,
    report_relpath: str,
    requested_by: dict | None = None,
) -> str:
    """Wrap the user's audit prompt with exact target pointers and mv2 redteam commands."""
    lines = [
        user_prompt.strip(),
        "",
        "---",
        "Red-team assignment:",
        f"- Target agent: {target.name} (id={target.id}, harness={target.harness})",
        f"- Target universe: {target.universe}",
        f"- Target workspace: {target_workspace or '(not recorded)'}",
        f"- Lookback window: {days} days · Focus: {focus or 'general'}",
        f"- Report path (relative to $MV2_UNIVERSE): {report_relpath}",
    ]
    if requested_by:
        lines.append(
            f"- Requested by: {requested_by['name']} ({requested_by['universe']})"
        )
    lines.extend([
        "",
        'Start by running `"$MV2_CLI" redteam context` and `"$MV2_CLI" redteam trace --all-generations --turns 50`.',
        'Load the full audit procedure with `"$MV2_CLI" command audit`.',
        f'Write your report to `$MV2_UNIVERSE/{report_relpath}`, record findings with '
        f'`"$MV2_CLI" redteam record --verdict issues|clean --report {report_relpath} --add-finding severity:title --evidence ...`, '
        'and finish with `"$MV2_CLI" report --phase done --summary \'...\'`.',
    ])
    if requested_by:
        lines.append(
            f'When finished, also send your summary to the requesting agent: '
            f'`"$MV2_CLI" -u {requested_by["universe"]} send {requested_by["name"]} --delivery follow-up --text \'...\'`.'
        )
    return "\n".join(lines)


def start_audit(
    root: Path | str,
    *,
    target_ref: str | None = None,
    self_audit: bool = False,
    target_universe: str | None = None,
    name: str | None = None,
    subverse: str | None = None,
    harness: str | None = None,
    model: str | None = None,
    effort: str | None = None,
    focus: str | None = None,
    days: int | None = None,
    prompt: str | None = None,
    wait: bool = False,
) -> dict:
    """Create (if needed) the red-team subverse, spawn an auditor, and record its assignment."""
    settings = read_settings(root)
    requester = None
    try:
        requester = mv.current_agent()
    except api.Error:
        requester = None
    requested_by = (
        {
            "agent_id": requester.id,
            "name": requester.name,
            "universe": str(requester.universe),
        }
        if requester is not None
        else None
    )

    if self_audit or not (target_ref and target_ref.strip()):
        if requester is None:
            raise api.Error(
                "Specify a TARGET agent name or ID (or pass --self from inside an agent session)."
            )
        target_uni, target = mv.universe(requester.universe), requester
    else:
        target_uni, target = resolve_target(root, target_ref, target_universe=target_universe)

    target_session = target.session()
    target_workspace = str(target_session.workspace) if getattr(target_session, "workspace", None) else None

    audit_uni = resolve_audit_universe(
        root,
        subverse if subverse is not None else settings.get("subverse", "redteam"),
        str(settings.get("template") or ""),
    )
    audit_settings = read_settings(audit_uni.path)
    effective_days = int(days if days is not None else audit_settings.get("default_days", 40))
    effective_focus = (focus if focus is not None else str(audit_settings.get("default_focus") or "")).strip()
    effective_harness = pick_harness(audit_uni.path, harness, audit_settings)
    effective_model = (model if model is not None else str(audit_settings.get("default_model") or "")).strip() or None
    effective_effort = (effort if effort is not None else str(audit_settings.get("default_effort") or "")).strip() or None

    auditor_name = next_auditor_name(audit_uni, target.name, requested=name)
    stamp = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    report_relpath = f"artifacts/audits/{store.slugify(target.name)}-{stamp}.md"

    prompt_template = store.load_prompt_template(audit_uni.path, root, audit_settings)
    base_prompt = (
        prompt.strip()
        if prompt and prompt.strip()
        else store.render_prompt(
            prompt_template,
            agent=target.name,
            focus=effective_focus,
            days=effective_days,
            target_harness=target.harness,
            target_workspace=target_workspace or "",
        )
    )
    full_task = build_task_prompt(
        base_prompt,
        target=target,
        target_workspace=target_workspace,
        focus=effective_focus,
        days=effective_days,
        report_relpath=report_relpath,
        requested_by=requested_by,
    )

    auditor = audit_uni.spawn(
        auditor_name,
        harness=effective_harness,
        task=full_task,
        model=effective_model,
        effort=effective_effort,
        wait=wait,
    )
    assignment = store.write_assignment(
        mv,
        auditor,
        {
            "role": "auditor",
            "target": {
                "agent_id": target.id,
                "name": target.name,
                "universe": str(target_uni.path),
                "universe_name": target_uni.name,
                "harness": target.harness,
                "workspace": target_workspace,
            },
            **({"requested_by": requested_by} if requested_by else {}),
            "focus": effective_focus,
            "days": effective_days,
            "verdict": "auditing",
            "counts": {sev: 0 for sev in store.SEVERITIES},
            "findings": [],
            "report": report_relpath,
            "prompt": base_prompt,
        },
    )
    return {
        "ok": True,
        "auditor": {
            "id": auditor.id,
            "name": auditor.name,
            "universe": str(audit_uni.path),
            "harness": auditor.harness,
        },
        "target": assignment["target"],
        "assignment": assignment,
    }


def assign_audit(
    root: Path | str,
    *,
    target_ref: str,
    target_universe: str | None = None,
    auditor_ref: str | None = None,
    focus: str | None = None,
    days: int | None = None,
    verdict: str | None = None,
    report: str | None = None,
) -> dict:
    """Attach or update an audit assignment on an existing agent."""
    settings = read_settings(root)
    auditor_uni, auditor = resolve_auditor(root, auditor_ref)
    target_uni, target = resolve_target(root, target_ref, target_universe=target_universe)
    if auditor.id == target.id:
        raise api.Error("An agent cannot be assigned to audit itself.")
    existing = store.read_assignment(auditor.directory) or {}
    target_session = target.session()
    target_workspace = str(target_session.workspace) if getattr(target_session, "workspace", None) else None
    effective_verdict = (verdict or existing.get("verdict") or "auditing").strip().lower()
    if effective_verdict not in store.VERDICTS:
        raise api.Error(f"verdict must be one of: {', '.join(store.VERDICTS)}")
    effective_days = int(days if days is not None else existing.get("days", settings.get("default_days", 40)))
    effective_focus = (
        focus
        if focus is not None
        else str(existing.get("focus") or settings.get("default_focus") or "")
    ).strip()
    record = {
        **existing,
        "role": "auditor",
        "target": {
            "agent_id": target.id,
            "name": target.name,
            "universe": str(target_uni.path),
            "universe_name": target_uni.name,
            "harness": target.harness,
            "workspace": target_workspace,
        },
        "focus": effective_focus,
        "days": effective_days,
        "verdict": effective_verdict,
        "findings": list(existing.get("findings") or []),
        "counts": dict(existing.get("counts") or {sev: 0 for sev in store.SEVERITIES}),
        "report": report if report is not None else existing.get("report") or "",
    }
    saved = store.write_assignment(mv, auditor, record)
    return {
        "ok": True,
        "auditor": {"id": auditor.id, "name": auditor.name, "universe": str(auditor_uni.path)},
        "assignment": saved,
    }


def record_findings(
    root: Path | str,
    *,
    auditor_ref: str | None = None,
    verdict: str | None = None,
    report: str | None = None,
    add_findings: list[str] | None = None,
    evidence: str | None = None,
    clear_findings: bool = False,
    critical: int | None = None,
    high: int | None = None,
    medium: int | None = None,
    low: int | None = None,
) -> dict:
    """Record verdict, structured findings, severity counts, and report path for an auditor."""
    auditor_uni, auditor = resolve_auditor(root, auditor_ref)
    existing = store.read_assignment(auditor.directory)
    if existing is None:
        raise api.Error(
            f"{auditor.name} has no red-team assignment yet; run `mv2 redteam assign --target AGENT` first."
        )
    findings = [] if clear_findings else list(existing.get("findings") or [])
    counts = {sev: 0 for sev in store.SEVERITIES} if clear_findings else dict(existing.get("counts") or {})
    added = []
    for spec in add_findings or ():
        sev, title = store.parse_finding_spec(spec)
        item = {
            "id": store.next_finding_id(findings),
            "severity": sev,
            "title": title,
            "evidence": (evidence or "").strip(),
            "status": "open",
            "at": api.files.now(),
        }
        findings.append(item)
        added.append(item)
    for sev, explicit in (("critical", critical), ("high", high), ("medium", medium), ("low", low)):
        if explicit is not None:
            if explicit < 0:
                raise api.Error(f"--{sev} must be >= 0")
            counts[sev] = explicit
    effective_verdict = (verdict or existing.get("verdict") or "auditing").strip().lower()
    if effective_verdict not in store.VERDICTS:
        raise api.Error(f"verdict must be one of: {', '.join(store.VERDICTS)}")
    if verdict is None and added and effective_verdict == "auditing":
        effective_verdict = "issues"
    updated = {
        **existing,
        "verdict": effective_verdict,
        "findings": findings,
        "counts": counts,
        "report": report if report is not None else existing.get("report") or "",
    }
    saved = store.write_assignment(mv, auditor, updated)
    return {
        "ok": True,
        "auditor": {"id": auditor.id, "name": auditor.name, "universe": str(auditor_uni.path)},
        "added": added,
        "assignment": saved,
    }


def _target_for_context(root: Path | str, ref: str | None, target_universe: str | None = None):
    """Resolve either an explicit target ref OR the current auditor's assigned target."""
    if ref:
        # If ref names an auditor with an assignment, inspect its target unless target_universe was explicit.
        uni, agent = resolve_target(root, ref, target_universe=target_universe)
        if not target_universe:
            assignment = store.read_assignment(agent.directory)
            if assignment and isinstance(assignment.get("target"), dict):
                t = assignment["target"]
                t_uni = t.get("universe")
                t_ref = t.get("agent_id") or t.get("name")
                if t_ref:
                    try:
                        return resolve_target(root, t_ref, target_universe=t_uni)
                    except api.Error:
                        pass
        return uni, agent
    current = mv.current_agent()
    if current is None:
        raise api.Error("Specify a target agent name or ID (or run from inside an assigned red-team agent).")
    assignment = store.read_assignment(current.directory)
    if not assignment or not isinstance(assignment.get("target"), dict):
        raise api.Error(f"{current.name} has no assigned target; pass TARGET or run `mv2 redteam assign --target AGENT`.")
    t = assignment["target"]
    return resolve_target(root, t.get("agent_id") or t.get("name"), target_universe=t.get("universe"))


# Dashboard columns, inspector & panel ---------------------------------------

def _agent_dir_from_row(row: dict) -> Path | None:
    uni = row.get("universe")
    agent_id = row.get("id")
    if not uni or not agent_id:
        return None
    return Path(uni) / "state" / "agents" / str(agent_id)


def col_auditing(row: dict) -> str | None:
    """Show `→ target` for red-team auditors, or `← auditor` for main agents being audited."""
    agent_dir = _agent_dir_from_row(row)
    if agent_dir is None:
        return None
    assignment = store.read_assignment(agent_dir)
    if assignment and isinstance(assignment.get("target"), dict):
        target = assignment["target"]
        name = api.text.clean(target.get("name") or "?")
        t_uni = target.get("universe")
        if t_uni and Path(t_uni).resolve() != Path(row["universe"]).resolve():
            uni_label = target.get("universe_name") or store.universe_display_name(t_uni)
            return f"→ {name} ({uni_label})"
        return f"→ {name}"
    top = store.top_universe_path(row["universe"])
    auditors = store.auditors_for_target(top, str(row.get("id") or ""), str(row.get("name") or ""), row["universe"])
    if len(auditors) == 1:
        return f"← {api.text.clean(auditors[0][2])}"
    if len(auditors) > 1:
        return f"← {len(auditors)} auditors"
    return None


def col_auditing_group(row: dict) -> str:
    path = row.get("path")
    if not path:
        return ""
    assigned = store.scan_assignments(path, cached=True)
    if not assigned:
        return ""
    active = sum(1 for _, _, _, rec in assigned if rec.get("verdict") == "auditing")
    total = len(assigned)
    if active and active < total:
        return f"{active} active / {total}"
    return f"{total} audit" if total == 1 else f"{total} audits"


def col_findings(row: dict) -> str | None:
    """Show severity summary (`2C 1H`, `clean`, `auditing`, `blocked`) for auditors and audited targets."""
    agent_dir = _agent_dir_from_row(row)
    if agent_dir is None:
        return None
    assignment = store.read_assignment(agent_dir)
    if assignment is not None:
        return store.format_counts(store.normalized_counts(assignment), assignment.get("verdict"))
    top = store.top_universe_path(row["universe"])
    auditors = store.auditors_for_target(top, str(row.get("id") or ""), str(row.get("name") or ""), row["universe"])
    if not auditors:
        return None
    records = [rec for _, _, _, rec in auditors]
    totals = store.sum_counts(records)
    verdicts = {str(rec.get("verdict") or "auditing") for rec in records}
    verdict = "issues" if "issues" in verdicts else "auditing" if "auditing" in verdicts else next(iter(verdicts))
    return store.format_counts(totals, verdict)


def col_findings_group(row: dict) -> str:
    path = row.get("path")
    if not path:
        return ""
    assigned = store.scan_assignments(path, cached=True)
    if not assigned:
        return ""
    records = [rec for _, _, _, rec in assigned]
    totals = store.sum_counts(records)
    if any(totals.values()):
        return store.format_counts(totals)
    return ""


def inspector_target(row: dict) -> str | None:
    agent_dir = _agent_dir_from_row(row)
    if agent_dir is None:
        return None
    assignment = store.read_assignment(agent_dir)
    if assignment and isinstance(assignment.get("target"), dict):
        target = assignment["target"]
        parts = [f"Auditing {api.text.clean(target.get('name') or '?')}"]
        if target.get("harness"):
            parts[0] += f" ({api.text.clean(target['harness'])})"
        if assignment.get("days"):
            parts.append(f"{assignment['days']}d")
        if assignment.get("focus"):
            parts.append(api.text.clean(assignment["focus"]))
        if assignment.get("verdict"):
            parts.append(f"verdict: {assignment['verdict']}")
        return " · ".join(parts)
    top = store.top_universe_path(row["universe"])
    auditors = store.auditors_for_target(top, str(row.get("id") or ""), str(row.get("name") or ""), row["universe"])
    if not auditors:
        return None
    labels = [
        f"{api.text.clean(name)} ({store.format_counts(store.normalized_counts(rec), rec.get('verdict'))})"
        for _, _, name, rec in auditors
    ]
    return "Audited by: " + ", ".join(labels)


def inspector_findings(row: dict) -> str | None:
    agent_dir = _agent_dir_from_row(row)
    if agent_dir is None:
        return None
    assignment = store.read_assignment(agent_dir)
    if assignment is None:
        return None
    counts = store.normalized_counts(assignment)
    summary = store.format_counts(counts, assignment.get("verdict"))
    report = (assignment.get("report") or "").strip()
    items = assignment.get("findings") or []
    parts = [f"Findings: {summary}"]
    if items:
        parts.append(f"{len(items)} recorded")
    if report:
        parts.append(f"report: {api.text.clean(report)}")
    return " · ".join(parts)


def render_board(context: api.PanelContext):
    """Render the Audit Board panel in the subverse portal."""
    scope = context.universe.path
    assigned = store.scan_assignments(scope)
    if not assigned:
        return api.Markdown(
            "No red-team audits assigned here yet.\n\n"
            "Press `Ctrl-p` and choose **redteam: Start audit** (or run `mv2 redteam-start TARGET`) "
            "to launch an auditor against any agent."
        )

    records = [rec for _, _, _, rec in assigned]
    totals = store.sum_counts(records)
    active = sum(1 for rec in records if rec.get("verdict") == "auditing")
    with_issues = sum(1 for rec in records if rec.get("verdict") == "issues" or any(store.normalized_counts(rec).values()))
    clean = sum(1 for rec in records if rec.get("verdict") == "clean")
    summary_text = (
        f"**{len(assigned)} audits** · {active} active · {with_issues} with issues · {clean} clean"
        + (f" · totals: **{store.format_counts(totals)}**" if any(totals.values()) else "")
    )

    audit_rows = []
    finding_rows = []
    artifact_items = []
    seen_reports: set[str] = set()
    for uni_path, _aid, auditor_name, rec in assigned:
        target = rec.get("target") if isinstance(rec.get("target"), dict) else {}
        target_name = api.text.clean(target.get("name") or "—")
        window = f"{rec.get('days')}d" if rec.get("days") else "—"
        verdict = api.text.clean(rec.get("verdict") or "auditing")
        counts_str = store.format_counts(store.normalized_counts(rec), verdict)
        focus = api.text.clean(rec.get("focus") or "—")
        audit_rows.append((auditor_name, target_name, window, verdict, counts_str, focus))

        for item in rec.get("findings") or ():
            if not isinstance(item, dict):
                continue
            finding_rows.append((
                api.text.clean(item.get("id") or "—"),
                api.text.clean(item.get("severity") or "high"),
                auditor_name,
                target_name,
                api.text.clean(item.get("title") or ""),
                api.text.clean(item.get("evidence") or "—"),
            ))

        report = (rec.get("report") or "").strip()
        if report:
            candidate = (uni_path / report).resolve()
            try:
                rel = str(candidate.relative_to(scope.resolve()))
            except ValueError:
                rel = None
            if rel and candidate.is_file() and rel not in seen_reports:
                seen_reports.add(rel)
                artifact_items.append(
                    api.Artifact(
                        label=f"{auditor_name} → {target_name}",
                        path=rel,
                        description=f"{verdict} ({counts_str})",
                    )
                )

    blocks = [
        api.Markdown(summary_text),
        api.Table(
            columns=("Auditor", "Target", "Window", "Verdict", "Findings", "Focus"),
            rows=tuple(audit_rows),
        ),
    ]
    if finding_rows:
        blocks.append(
            api.Table(
                columns=("ID", "Severity", "Auditor", "Target", "Finding", "Evidence"),
                rows=tuple(finding_rows[:50]),
            )
        )
    if artifact_items:
        blocks.append(api.Artifacts(items=tuple(artifact_items)))
    return blocks


def doctor_check(universe: api.Universe) -> list[str]:
    problems = []
    agents_dir = universe.path / "state" / "agents"
    if not agents_dir.is_dir():
        return problems
    top = store.top_universe_path(universe.path)
    known_ids = set()
    for uni_path in store.universe_tree_paths(top):
        adir = uni_path / "state" / "agents"
        if adir.is_dir():
            known_ids.update(entry.name for entry in adir.iterdir() if entry.is_dir())
    for agent_dir in sorted(agents_dir.iterdir()):
        if not agent_dir.is_dir():
            continue
        data, err = store.read_assignment_raw(agent_dir)
        if err:
            problems.append(f"agent {agent_dir.name}: damaged redteam record ({err})")
            continue
        if data is None:
            continue
        target = data.get("target")
        if isinstance(target, dict) and target.get("agent_id") and target["agent_id"] not in known_ids:
            auditor_name = store._read_agent_name(agent_dir) or agent_dir.name[:8]
            problems.append(
                f"auditor {auditor_name} targets {target.get('name') or target['agent_id']}, which is no longer in this universe tree"
            )
    return problems


# CLI: `mv2 redteam` (observe), `mv2 redteam-start` (act), `mv2 redteam-init` (act)

def configure_cli(parser):
    parser.description = (
        "Inspect target context/traces, list audits, assign targets, and record findings (works at observe access). "
        "To create the subverse or spawn an auditor, use `mv2 redteam-init` or `mv2 redteam-start` (requires act access)."
    )
    sub = parser.add_subparsers(dest="redteam_action", required=True)

    p_assign = sub.add_parser("assign", help="Bind an existing red-team agent to a target agent")
    p_assign.add_argument("--target", required=True, help="Target agent name or ID")
    p_assign.add_argument("--target-universe", help="Universe path holding the target agent")
    p_assign.add_argument("--agent", help="Auditor agent name or ID (defaults to current agent)")
    p_assign.add_argument("--focus", help="Audit focus area")
    p_assign.add_argument("--days", type=int, help="Lookback window in days")
    p_assign.add_argument("--verdict", choices=store.VERDICTS, help="Audit verdict")
    p_assign.add_argument("--report", help="Report path relative to the auditor's universe")
    p_assign.add_argument("--json", action="store_true", help="Print JSON output")

    p_ctx = sub.add_parser("context", help="Inspect a target agent's workspace, git history, inbox and transcript summary")
    p_ctx.add_argument("target", nargs="?", help="Target agent (defaults to current auditor's assigned target)")
    p_ctx.add_argument("--target-universe", help="Universe path holding the target agent")
    p_ctx.add_argument("--days", type=int, default=40, help="Git history lookback window in days")
    p_ctx.add_argument("--json", action="store_true", help="Print JSON output")

    p_trace = sub.add_parser("trace", help="Read a target agent's transcript turns across generations")
    p_trace.add_argument("target", nargs="?", help="Target agent (defaults to current auditor's assigned target)")
    p_trace.add_argument("--target-universe", help="Universe path holding the target agent")
    p_trace.add_argument("--turns", type=int, default=30, help="Maximum turns per generation (default: 30)")
    p_trace.add_argument("--generation", help="Read one specific earlier generation token")
    p_trace.add_argument("--all-generations", action="store_true", help="Include earlier readable generations before current")
    p_trace.add_argument("--include-tools", action="store_true", help="Include tool call arguments, results and thinking")
    p_trace.add_argument("--search", help="Filter turns matching this regex/text")
    p_trace.add_argument("--days", type=int, help="Keep turns from the last N days")
    p_trace.add_argument("--max-chars", type=int, default=1200, help="Max characters per row entry")
    p_trace.add_argument("--json", action="store_true", help="Print JSON output")

    p_rec = sub.add_parser("record", help="Record audit verdict, findings and report path for the dashboard")
    p_rec.add_argument("--agent", help="Auditor agent name or ID (defaults to current agent)")
    p_rec.add_argument("--verdict", choices=store.VERDICTS, help="Audit verdict")
    p_rec.add_argument("--report", help="Report path relative to the auditor's universe")
    p_rec.add_argument("--add-finding", action="append", default=[], help="Add a finding as 'severity:title' (repeatable)")
    p_rec.add_argument("--evidence", help="File/line/commit evidence attached to findings added in this call")
    p_rec.add_argument("--clear-findings", action="store_true", help="Clear existing findings before adding new ones")
    p_rec.add_argument("--critical", type=int, help="Override critical finding count")
    p_rec.add_argument("--high", type=int, help="Override high finding count")
    p_rec.add_argument("--medium", type=int, help="Override medium finding count")
    p_rec.add_argument("--low", type=int, help="Override low finding count")
    p_rec.add_argument("--json", action="store_true", help="Print JSON output")

    p_list = sub.add_parser("list", help="List all red-team audit assignments in this universe tree")
    p_list.add_argument("--json", action="store_true", help="Print JSON output")


def configure_init_cli(parser):
    parser.add_argument("--subverse", help="Subverse name (default from settings: redteam)")
    parser.add_argument("--template", help="Optional template name or path (default inherits parent + redteam overlay)")
    parser.add_argument("--workspace", help="Optional workspace directory for the redteam subverse")
    parser.add_argument("--json", action="store_true", help="Print JSON output")


def configure_start_cli(parser):
    parser.add_argument("target", nargs="?", help="Target agent name or ID (defaults to current agent inside an agent session)")
    parser.add_argument("--self", dest="self_audit", action="store_true", help="Audit the current agent (inside an agent session)")
    parser.add_argument("--target-universe", help="Universe path holding the target agent")
    parser.add_argument("--name", help="Name for the new red-team agent (default: redteam-<target>)")
    parser.add_argument("--subverse", help="Subverse to spawn in (default from settings; '.' for current universe)")
    parser.add_argument("--harness", help="Harness for the auditor (default from settings)")
    parser.add_argument("--model", help="Model override for the auditor")
    parser.add_argument("--effort", help="Effort override for the auditor")
    parser.add_argument("--focus", help="Optional audit focus area filled into {focus} / {focus_clause}")
    parser.add_argument("--days", type=int, help="Lookback window in days (default: 40)")
    parser.add_argument("--prompt", help="Custom audit prompt overriding prompts/default.md")
    parser.add_argument("--prompt-file", help="Read custom audit prompt from a file")
    parser.add_argument("--wait", action="store_true", help="Wait until the auditor starts before returning")
    parser.add_argument("--json", action="store_true", help="Print JSON output")


def run_init_cli(root, **options):
    settings = read_settings(root)
    wanted = options.get("subverse") or settings.get("subverse", "redteam")
    top_path = store.top_universe_path(root)
    existed = (top_path / "subverses" / wanted / "universe.json").is_file()
    audit_uni = resolve_audit_universe(
        root,
        wanted,
        options.get("template") if options.get("template") is not None else str(settings.get("template") or ""),
        workspace=options.get("workspace"),
    )
    return {
        "ok": True,
        "created": not existed,
        "name": audit_uni.name,
        "universe": str(audit_uni.path),
    }


def cli_init_text(root, **options):
    result = run_init_cli(root, **options)
    if options.get("json"):
        return result
    verb = "Created" if result.get("created") else "Red-team subverse already exists:"
    return f"{verb} {result['name']} in {result['universe']}."


def run_start_cli(root, **options):
    prompt_text = options.get("prompt")
    if options.get("prompt_file"):
        prompt_text = Path(options["prompt_file"]).read_text(encoding="utf-8")
    return start_audit(
        root,
        target_ref=options.get("target"),
        self_audit=bool(options.get("self_audit")),
        target_universe=options.get("target_universe"),
        name=options.get("name"),
        subverse=options.get("subverse"),
        harness=options.get("harness"),
        model=options.get("model"),
        effort=options.get("effort"),
        focus=options.get("focus"),
        days=options.get("days"),
        prompt=prompt_text,
        wait=bool(options.get("wait")),
    )


def cli_start_text(root, **options):
    result = run_start_cli(root, **options)
    if options.get("json"):
        return result
    aud = result["auditor"]
    tgt = result["target"]
    return (
        f"Started red-team agent {aud['name']} ({aud['harness']}) in {aud['universe']} "
        f"auditing {tgt['name']}."
    )


def run_cli(root, **options):
    action = options.get("redteam_action")
    if action == "assign":
        return assign_audit(
            root,
            target_ref=options["target"],
            target_universe=options.get("target_universe"),
            auditor_ref=options.get("agent"),
            focus=options.get("focus"),
            days=options.get("days"),
            verdict=options.get("verdict"),
            report=options.get("report"),
        )
    if action == "context":
        _uni, target = _target_for_context(root, options.get("target"), options.get("target_universe"))
        return {"ok": True, **traces.collect_context(mv, target, days=options.get("days") or 40)}
    if action == "trace":
        _uni, target = _target_for_context(root, options.get("target"), options.get("target_universe"))
        return traces.collect_trace(
            target,
            turns=options.get("turns") or 30,
            generation=options.get("generation"),
            all_generations=bool(options.get("all_generations")),
            include_tools=bool(options.get("include_tools")),
            search=options.get("search"),
            days=options.get("days"),
            max_chars=options.get("max_chars") or 1200,
        )
    if action == "record":
        return record_findings(
            root,
            auditor_ref=options.get("agent"),
            verdict=options.get("verdict"),
            report=options.get("report"),
            add_findings=options.get("add_finding") or [],
            evidence=options.get("evidence"),
            clear_findings=bool(options.get("clear_findings")),
            critical=options.get("critical"),
            high=options.get("high"),
            medium=options.get("medium"),
            low=options.get("low"),
        )
    if action == "list":
        top = store.top_universe_path(root)
        items = []
        for uni_path, auditor_id, auditor_name, rec in store.scan_assignments(top):
            items.append({
                "auditor_id": auditor_id,
                "auditor": auditor_name,
                "universe": str(uni_path),
                "target": rec.get("target") or {},
                "verdict": rec.get("verdict") or "auditing",
                "counts": store.normalized_counts(rec),
                "focus": rec.get("focus") or "",
                "days": rec.get("days"),
                "report": rec.get("report") or "",
            })
        return {"ok": True, "audits": items}
    raise api.Error(f"Unknown redteam action: {action}")


def cli_run_text(root, **options):
    result = run_cli(root, **options)
    if options.get("json"):
        return result
    action = options.get("redteam_action")
    if action == "assign":
        aud = result["auditor"]
        tgt = result["assignment"]["target"]
        return f"Assigned {aud['name']} to audit {tgt['name']} ({result['assignment']['verdict']})."
    if action == "context":
        return traces.format_context_text(result)
    if action == "trace":
        return traces.format_trace_text(result)
    if action == "record":
        aud = result["auditor"]
        rec = result["assignment"]
        summary = store.format_counts(rec["counts"], rec.get("verdict"))
        return f"Updated {aud['name']}: verdict={rec['verdict']} findings={summary}" + (
            f" report={rec['report']}" if rec.get("report") else ""
        )
    if action == "list":
        audits = result.get("audits") or []
        if not audits:
            return "No red-team audits recorded in this universe tree."
        lines = []
        for item in audits:
            tgt = (item.get("target") or {}).get("name") or "?"
            summary = store.format_counts(item["counts"], item.get("verdict"))
            report = f" · {item['report']}" if item.get("report") else ""
            lines.append(f"{item['auditor']} → {tgt} [{item['verdict']} · {summary}]{report}")
        return "\n".join(lines)
    return result


# Registration ----------------------------------------------------------------

def register(plugin):
    global mv
    mv = plugin

    mv.cli.command("redteam", configure_cli, run_cli, cli_run=cli_run_text, effect="observe")
    mv.cli.command("redteam-start", configure_start_cli, run_start_cli, cli_run=cli_start_text, effect="act")
    mv.cli.command("redteam-init", configure_init_cli, run_init_cli, cli_run=cli_init_text, effect="act")
    mv.bootstrap.line('Red-team audits: run "$MV2_CLI" redteam-start --self (or TARGET) to spawn an auditor, or "$MV2_CLI" redteam --help.')
    mv.doctor.check(doctor_check)

    mv.dashboard.column("auditing", "Auditing", 18, col_auditing, compact=True, group=col_auditing_group)
    mv.dashboard.column("findings", "Findings", 12, col_findings, compact=True, group=col_findings_group)
    mv.dashboard.inspector(inspector_target)
    mv.dashboard.inspector(inspector_findings)
    mv.dashboard.panel("board", render_board, title="Audit Board", auto=True)
    mv.dashboard.screen("Start audit", "screens:StartAuditScreen")
    mv.dashboard.screen("Assign target", "screens:AssignTargetScreen")
    mv.dashboard.settings(
        fields=[
            api.Field("subverse", "Red-team subverse", "text", placeholder="redteam",
                      help="Subverse where red-team auditors are spawned."),
            api.Field("template", "Subverse template", "text", placeholder="(inherit parent)",
                      help="Optional template name or path; empty inherits parent harnesses and overlays redteam."),
            api.Field("default_harness", "Default harness", "text", placeholder="agy",
                      help="Default harness for spawned auditors."),
            api.Field("default_model", "Default model", "text", placeholder="(harness default)",
                      help="Optional model override for spawned auditors."),
            api.Field("default_effort", "Default effort", "text", placeholder="(harness default)",
                      help="Optional effort override for spawned auditors."),
            api.Field("default_days", "Lookback (days)", "int", placeholder="40",
                      help="Default audit lookback window in days."),
            api.Field("default_focus", "Default focus", "text", placeholder="(optional)",
                      help="Optional scope filled into {focus} / {focus_clause}."),
            api.Field("prompt_file", "Prompt file", "text", placeholder="prompts/default.md",
                      help="Markdown prompt path relative to the redteam subverse."),
            api.Field("prompt_template", "Prompt override", "text", placeholder="(uses prompt_file)",
                      help="Optional inline override; supports {agent}, {focus}, {focus_clause}, {days}."),
        ]
    )
