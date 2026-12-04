"""Persistent audit assignments, findings and fast cached reads for dashboard cells."""
from __future__ import annotations

import json
import os
from pathlib import Path
import re
import threading
import time

from multiverse.plugins import api

ASSIGNMENT_FILE = "assignment.json"
VERDICTS = ("auditing", "issues", "clean", "blocked")
SEVERITIES = ("critical", "high", "medium", "low")
SEVERITY_SHORT = {"critical": "C", "high": "H", "medium": "M", "low": "L"}
DEFAULT_PROMPT = (
    "Audit {agent}'s recent work over the past {days} days{focus_clause}. "
    "Cross-check its conversation traces, git history, code changes, and reported results "
    "against what the user asked for. Hunt for deviations from the plan, unnecessary guardrails "
    "or arbitrary blocks, silent bugs, shortcuts, half-wired abstractions, and unreported or "
    "misleading outcomes. Be thorough and don't sugarcoat."
)

SCAN_TTL = 0.5  # seconds: share one tree scan across all dashboard column cells in a single refresh

_cache_lock = threading.Lock()
_file_cache: dict[str, tuple[tuple[int, int] | None, dict | None]] = {}
_scan_cache: dict[str, tuple[float, list[tuple[Path, str, str, dict]], dict[str, list[tuple[Path, str, str, dict]]], dict[tuple[str, str], list[tuple[Path, str, str, dict]]]]] = {}


def invalidate_cache() -> None:
    with _cache_lock:
        _scan_cache.clear()


def assignment_path(agent_dir: Path | str) -> Path:
    return Path(agent_dir) / "redteam" / ASSIGNMENT_FILE


def read_assignment(agent_dir: Path | str) -> dict | None:
    """Read an agent's assignment.json with mtime/size caching; returns None if absent or invalid."""
    path = assignment_path(agent_dir)
    key = str(path)
    try:
        st = path.stat()
        stamp: tuple[int, int] | None = (st.st_mtime_ns, st.st_size)
    except OSError:
        with _cache_lock:
            _file_cache.pop(key, None)
        return None
    with _cache_lock:
        cached = _file_cache.get(key)
        if cached is not None and cached[0] == stamp:
            return cached[1]
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        data = None
    if not isinstance(data, dict) or data.get("schema") != 1:
        data = None
    with _cache_lock:
        _file_cache[key] = (stamp, data)
    return data


def read_assignment_raw(agent_dir: Path | str) -> tuple[dict | None, str | None]:
    """Uncached read returning (data, error_reason) for doctor checks."""
    path = assignment_path(agent_dir)
    if not path.exists():
        return None, None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as error:
        return None, f"{path.name}: {error}"
    if not isinstance(data, dict) or data.get("schema") != 1:
        return None, f"{path.name}: expected a schema 1 object"
    return data, None


def write_assignment(mv, agent, record: dict) -> dict:
    """Atomically write an auditor's assignment.json under its plugin state dir."""
    state_dir = mv.agent_state_dir(agent)
    api.files.ensure_dir(state_dir)
    payload = dict(record)
    payload["schema"] = 1
    payload["updated_at"] = api.files.now()
    payload.setdefault("assigned_at", payload["updated_at"])
    payload["counts"] = normalized_counts(payload)
    target = state_dir / ASSIGNMENT_FILE
    api.files.write_json(target, payload)
    with _cache_lock:
        _file_cache.pop(str(target), None)
        _scan_cache.clear()
    return payload


def normalized_counts(record: dict) -> dict[str, int]:
    """Keep severity counts consistent with recorded findings and explicit overrides."""
    counts = {sev: 0 for sev in SEVERITIES}
    raw_counts = record.get("counts")
    if isinstance(raw_counts, dict):
        for sev in SEVERITIES:
            val = raw_counts.get(sev, 0)
            if isinstance(val, int) and not isinstance(val, bool) and val >= 0:
                counts[sev] = val
    findings = record.get("findings")
    if isinstance(findings, list) and findings:
        from_items = {sev: 0 for sev in SEVERITIES}
        for item in findings:
            if isinstance(item, dict):
                sev = str(item.get("severity", "")).lower()
                if sev in from_items and str(item.get("status", "open")).lower() != "dismissed":
                    from_items[sev] += 1
        for sev in SEVERITIES:
            counts[sev] = max(counts[sev], from_items[sev])
    return counts


def parse_finding_spec(spec: str) -> tuple[str, str]:
    """Parse 'severity:title' (or default to 'high' if severity omitted)."""
    text = (spec or "").strip()
    if not text:
        raise api.Error("Finding text cannot be empty")
    prefix, sep, rest = text.partition(":")
    if sep and prefix.strip().lower() in SEVERITIES:
        title = rest.strip()
        if not title:
            raise api.Error("Finding title cannot be empty after severity prefix")
        return prefix.strip().lower(), title
    return "high", text


def next_finding_id(findings: list[dict]) -> str:
    highest = 0
    for item in findings:
        match = re.fullmatch(r"RT-(\d+)", str(item.get("id", "")))
        if match:
            highest = max(highest, int(match.group(1)))
    return f"RT-{highest + 1}"


def format_counts(counts: dict | None, verdict: str | None = None) -> str:
    """Compact cell text like '2C 1H', 'clean', 'blocked', or 'auditing'."""
    parts = []
    if isinstance(counts, dict):
        for sev in SEVERITIES:
            num = counts.get(sev, 0)
            if isinstance(num, int) and not isinstance(num, bool) and num > 0:
                parts.append(f"{num}{SEVERITY_SHORT[sev]}")
    if parts:
        return " ".join(parts)
    verdict_clean = str(verdict or "").strip().lower()
    if verdict_clean in ("clean", "blocked", "issues", "auditing"):
        return verdict_clean
    return "auditing"


def load_prompt_template(
    audit_uni_path: Path | str | None,
    fallback_root: Path | str | None,
    settings: dict,
) -> str:
    """Resolve the audit prompt template: explicit inline setting -> template Markdown file -> built-in default."""
    inline = str(settings.get("prompt_template") or "").strip()
    if inline:
        return inline
    rel = str(settings.get("prompt_file") or "prompts/default.md").strip()
    if rel:
        for base in (audit_uni_path, fallback_root):
            if not base:
                continue
            root = Path(base).resolve()
            candidate = (root / rel).resolve()
            try:
                candidate.relative_to(root)
            except ValueError:
                continue
            if candidate.is_file():
                try:
                    text = candidate.read_text(encoding="utf-8").strip()
                except OSError:
                    text = ""
                if text:
                    return text
    return DEFAULT_PROMPT


def render_prompt(
    template: str,
    *,
    agent: str,
    focus: str = "",
    days: int = 40,
    target_harness: str = "",
    target_workspace: str = "",
) -> str:
    """Fill known placeholders safely without crashing on literal braces in custom prompts."""
    clean_focus = (focus or "").strip()
    values = {
        "agent": agent,
        "focus": clean_focus or "recent work",
        "focus_clause": f" in regard to {clean_focus}" if clean_focus else "",
        "days": str(days),
        "target_harness": target_harness or "unknown",
        "target_workspace": target_workspace or "",
    }
    text = template or DEFAULT_PROMPT
    for key, val in values.items():
        text = text.replace("{" + key + "}", val)
    return text.strip()


def slugify(name: str) -> str:
    cleaned = re.sub(r"[^a-z0-9-]+", "-", (name or "").lower()).strip("-")
    return cleaned or "target"


def top_universe_path(scope: Path | str) -> Path:
    """Walk up `.multiverse/subverses/NAME` directories to find the top universe directory."""
    current = Path(scope).resolve()
    while (
        current.parent.name == "subverses"
        and (current.parent.parent / "universe.json").is_file()
    ):
        current = current.parent.parent
    return current


def universe_tree_paths(root: Path | str) -> list[Path]:
    """Return `root` and all nested subverse paths without importing internal core modules."""
    found: list[Path] = []
    stack = [Path(root).resolve()]
    while stack:
        current = stack.pop(0)
        if not (current / "universe.json").is_file():
            continue
        found.append(current)
        subverses_dir = current / "subverses"
        if subverses_dir.is_dir():
            try:
                children = sorted(
                    entry.path
                    for entry in os.scandir(subverses_dir)
                    if entry.is_dir(follow_symlinks=False)
                )
            except OSError:
                children = []
            for child in children:
                stack.append(Path(child))
    return found


def universe_display_name(scope: Path | str) -> str:
    path = Path(scope)
    try:
        data = json.loads((path / "universe.json").read_text(encoding="utf-8"))
        if isinstance(data, dict) and data.get("name"):
            return str(data["name"])
    except (OSError, ValueError):
        pass
    return path.name


def _tree_index(scope: Path | str, *, use_cache: bool = False):
    """Build or reuse a short-TTL snapshot of assignments and reverse target maps for `scope`."""
    key = str(Path(scope).resolve())
    now = time.monotonic()
    if use_cache:
        with _cache_lock:
            cached = _scan_cache.get(key)
            if cached is not None and (now - cached[0]) < SCAN_TTL:
                return cached[1], cached[2], cached[3]

    results: list[tuple[Path, str, str, dict]] = []
    by_target_id: dict[str, list[tuple[Path, str, str, dict]]] = {}
    by_target_name: dict[tuple[str, str], list[tuple[Path, str, str, dict]]] = {}
    for uni in universe_tree_paths(scope):
        agents_dir = uni / "state" / "agents"
        if not agents_dir.is_dir():
            continue
        try:
            entries = sorted(
                (entry.name, Path(entry.path))
                for entry in os.scandir(agents_dir)
                if entry.is_dir(follow_symlinks=False)
            )
        except OSError:
            continue
        for agent_id, agent_dir in entries:
            record = read_assignment(agent_dir)
            if record is None:
                continue
            auditor_name = _read_agent_name(agent_dir) or agent_id[:8]
            item = (uni, agent_id, auditor_name, record)
            results.append(item)
            target = record.get("target")
            if isinstance(target, dict):
                rec_id = target.get("agent_id")
                if rec_id:
                    by_target_id.setdefault(str(rec_id), []).append(item)
                elif target.get("name"):
                    t_uni = str(Path(target.get("universe") or uni).resolve())
                    by_target_name.setdefault((t_uni, str(target["name"])), []).append(item)

    with _cache_lock:
        _scan_cache[key] = (now, results, by_target_id, by_target_name)
    return results, by_target_id, by_target_name


def scan_assignments(scope: Path | str, *, cached: bool = False) -> list[tuple[Path, str, str, dict]]:
    """Scan all assignment.json files in the universe tree rooted at `scope`.

    Returns [(universe_path, auditor_id, auditor_name, assignment_dict)].
    Pass `cached=True` from dashboard columns to share one tree walk across all rows in a refresh.
    """
    results, _by_id, _by_name = _tree_index(scope, use_cache=cached)
    return results


def _read_agent_name(agent_dir: Path) -> str | None:
    props_path = agent_dir / "properties.json"
    key = f"props:{props_path}"
    try:
        st = props_path.stat()
        stamp: tuple[int, int] | None = (st.st_mtime_ns, st.st_size)
    except OSError:
        with _cache_lock:
            _file_cache.pop(key, None)
        return None
    with _cache_lock:
        cached = _file_cache.get(key)
        if cached is not None and cached[0] == stamp:
            return cached[1].get("name") if isinstance(cached[1], dict) else None
    try:
        data = json.loads(props_path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        data = None
    name = data.get("name") if isinstance(data, dict) else None
    with _cache_lock:
        _file_cache[key] = (stamp, {"name": name} if isinstance(name, str) else None)
    return name if isinstance(name, str) else None


def auditors_for_target(
    tree_root: Path | str,
    target_id: str,
    target_name: str,
    target_universe: Path | str,
    *,
    cached: bool = True,
) -> list[tuple[Path, str, str, dict]]:
    """Find every red-team auditor in `tree_root` currently targeting this agent in O(1) via cached tree index."""
    _results, by_id, by_name = _tree_index(tree_root, use_cache=cached)
    target_uni_str = str(Path(target_universe).resolve())
    matched = [item for item in by_id.get(target_id, ()) if item[1] != target_id]
    for item in by_name.get((target_uni_str, target_name), ()):
        if item[1] != target_id and item not in matched:
            matched.append(item)
    return matched


def sum_counts(records: list[dict]) -> dict[str, int]:
    totals = {sev: 0 for sev in SEVERITIES}
    for record in records:
        counts = normalized_counts(record)
        for sev in SEVERITIES:
            totals[sev] += counts[sev]
    return totals
