"""Target agent context and cross-harness transcript extraction for red-team auditors."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from pathlib import Path
import re
import subprocess

from multiverse.plugins import api


def _clip(text: str, limit: int = 800) -> str:
    cleaned = text.strip()
    if len(cleaned) <= limit:
        return cleaned
    return cleaned[: max(0, limit - 1)].rstrip() + "…"


def _parse_iso(value: str | None) -> datetime | None:
    if not value or not isinstance(value, str):
        return None
    raw = value.strip()
    if raw.endswith("Z"):
        raw = raw[:-1] + "+00:00"
    try:
        dt = datetime.fromisoformat(raw)
    except ValueError:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt


def _extract_blocks(content, *, include_tools: bool = False) -> list[str]:
    """Pull readable text and tool calls out of Claude, Codex, or Antigravity row payloads."""
    if isinstance(content, str):
        return [content] if content.strip() else []
    if not isinstance(content, list):
        return []
    parts: list[str] = []
    for block in content:
        if isinstance(block, str):
            if block.strip():
                parts.append(block)
            continue
        if not isinstance(block, dict):
            continue
        btype = str(block.get("type") or "")
        if btype in ("text", "input_text", "output_text"):
            text = block.get("text")
            if isinstance(text, str) and text.strip():
                parts.append(text)
        elif btype == "tool_use":
            name = block.get("name") or "tool"
            inp = block.get("input")
            if include_tools and inp is not None:
                parts.append(f"[tool_use: {name} {_clip(str(inp), 240)}]")
            else:
                parts.append(f"[tool_use: {name}]")
        elif btype == "tool_result":
            if include_tools:
                nested = _extract_blocks(block.get("content"), include_tools=True)
                err = " ERROR" if block.get("is_error") else ""
                summary = _clip(" ".join(nested), 300) if nested else ""
                parts.append(f"[tool_result{err}: {summary}]" if summary else f"[tool_result{err}]")
        elif btype == "thinking":
            if include_tools:
                thinking = block.get("thinking") or block.get("text")
                if isinstance(thinking, str) and thinking.strip():
                    parts.append(f"[thinking: {_clip(thinking, 240)}]")
    return parts


def extract_row_text(row: api.Row, *, include_tools: bool = False) -> str:
    """Best-effort human-readable text from a native Row across Claude, Codex and agy."""
    data = row.data
    if not isinstance(data, dict):
        return ""
    parts: list[str] = []
    # Claude JSONL shape: {"message": {"content": ...}}
    message = data.get("message")
    if isinstance(message, dict) and "content" in message:
        parts.extend(_extract_blocks(message.get("content"), include_tools=include_tools))
    # Codex rollout shape: {"payload": {"content": ..., "name": ..., "arguments": ..., "output": ...}}
    payload = data.get("payload")
    if isinstance(payload, dict):
        if "content" in payload:
            parts.extend(_extract_blocks(payload.get("content"), include_tools=include_tools))
        if isinstance(payload.get("text"), str) and payload["text"].strip():
            parts.append(payload["text"])
        if payload.get("type") == "function_call":
            name = payload.get("name") or "tool"
            args = payload.get("arguments") or ""
            if include_tools and args:
                parts.append(f"[tool_use: {name} {_clip(str(args), 240)}]")
            else:
                parts.append(f"[tool_use: {name}]")
        elif payload.get("type") == "function_call_output" and include_tools:
            out = payload.get("output") or ""
            parts.append(f"[tool_result: {_clip(str(out), 300)}]")
    # Antigravity / generic shape: {"content": ..., "text": ..., "tool_calls": ...}
    if "content" in data and not parts:
        parts.extend(_extract_blocks(data.get("content"), include_tools=include_tools))
    if isinstance(data.get("text"), str) and data["text"].strip() and not parts:
        parts.append(data["text"])
    tool_calls = data.get("tool_calls")
    if isinstance(tool_calls, list):
        for tc in tool_calls:
            if isinstance(tc, dict):
                name = tc.get("name") or "tool"
                args = tc.get("args")
                if include_tools and args is not None:
                    parts.append(f"[tool_use: {name} {_clip(str(args), 240)}]")
                else:
                    parts.append(f"[tool_use: {name}]")
    return "\n".join(p for p in parts if p).strip()


def git_summary(workspace: str | Path | None, *, days: int = 40, limit: int = 25) -> dict | None:
    """Return lightweight git branch, status, and recent commit info if `workspace` is a git repo."""
    if not workspace:
        return None
    path = Path(workspace)
    if not path.is_dir():
        return None
    try:
        probe = subprocess.run(
            ["git", "-C", str(path), "rev-parse", "--is-inside-work-tree"],
            capture_output=True,
            text=True,
            timeout=3,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    if probe.returncode != 0 or probe.stdout.strip() != "true":
        return None
    branch = ""
    dirty: list[str] = []
    commits: list[str] = []
    try:
        res = subprocess.run(
            ["git", "-C", str(path), "rev-parse", "--abbrev-ref", "HEAD"],
            capture_output=True,
            text=True,
            timeout=3,
        )
        if res.returncode == 0:
            branch = res.stdout.strip()
        status = subprocess.run(
            ["git", "-C", str(path), "status", "--short"],
            capture_output=True,
            text=True,
            timeout=3,
        )
        if status.returncode == 0:
            dirty = [line for line in status.stdout.splitlines() if line.strip()][:30]
        log = subprocess.run(
            [
                "git",
                "-C",
                str(path),
                "log",
                f"--since={max(1, int(days))} days ago",
                f"-n{max(1, int(limit))}",
                "--date=short",
                "--pretty=format:%h %ad %an: %s",
            ],
            capture_output=True,
            text=True,
            timeout=4,
        )
        if log.returncode == 0:
            commits = [line for line in log.stdout.splitlines() if line.strip()]
    except (OSError, subprocess.SubprocessError):
        pass
    return {"branch": branch, "dirty": dirty, "commits": commits}


def collect_context(mv, target, *, days: int = 40, history_limit: int = 15) -> dict:
    """Build a structured context packet for an auditor inspecting `target`."""
    session = target.session()
    workspace = str(session.workspace) if getattr(session, "workspace", None) else None
    harness_home = None
    harness_family = ""
    try:
        hinfo = mv.harness_info(target.universe, target.harness, agent=target)
        harness_family = hinfo.family
        harness_home = str(hinfo.home) if hinfo.home else None
    except api.Error:
        pass

    transcript_meta: dict = {"state": "unavailable", "reason": "not checked"}
    try:
        info = target.transcript()
        transcript_meta = {
            "state": info.state,
            "reason": info.reason,
            "format": info.format,
            "native_id": info.native_id,
            "generation": info.generation,
            "turns": info.turns,
            "rows": info.rows,
            "updated_at": info.updated_at,
            "earlier": [
                {
                    "generation": getattr(gen, "generation", None),
                    "native_id": getattr(gen, "native_id", None),
                    "readable": getattr(gen, "readable", None),
                    "started_at": getattr(gen, "started_at", None),
                    "ended_at": getattr(gen, "ended_at", None),
                }
                for gen in (info.earlier or ())
            ],
        }
    except api.Error as error:
        transcript_meta = {"state": "error", "reason": str(error)}

    messages: list[dict] = []
    try:
        messages = list(target.history(last=history_limit))
    except api.Error:
        pass

    usage_summary = None
    try:
        usage = target.usage()
        if isinstance(usage, dict) and usage.get("state") == "ok":
            val = usage.get("value") or {}
            usage_summary = {
                "model": val.get("model"),
                "effort": val.get("effort"),
                "observed_at": val.get("observed_at"),
                "context": val.get("context"),
            }
    except api.Error:
        pass

    return {
        "agent": {
            "id": target.id,
            "name": target.name,
            "harness": target.harness,
            "family": harness_family,
            "harness_home": harness_home,
            "universe": str(target.universe),
            "workspace": workspace,
            "live": target.live,
            "status": target.status,
            "phase": target.phase,
            "summary": target.summary,
            "task": target.task,
        },
        "usage": usage_summary,
        "transcript": transcript_meta,
        "messages": messages,
        "git": git_summary(workspace, days=days),
    }


def collect_trace(
    target,
    *,
    turns: int = 30,
    generation: str | None = None,
    all_generations: bool = False,
    include_tools: bool = False,
    search: str | None = None,
    days: int | None = None,
    max_chars: int = 1200,
) -> dict:
    """Read target agent turns & rows via mv2's native transcript API."""
    info = target.transcript() if generation is None else target.transcript(generation=generation)
    if info.state != "supported":
        return {
            "ok": True,
            "state": info.state,
            "reason": info.reason or "Transcript is not available for this agent.",
            "generations": [],
        }

    generations: list[str | None] = []
    if all_generations:
        for gen in info.earlier or ():
            token = getattr(gen, "generation", None)
            if token and getattr(gen, "readable", True):
                generations.append(token)
        generations.append(None)  # current generation last (newest)
    else:
        generations.append(generation)

    pattern = None
    if search:
        try:
            pattern = re.compile(search, re.IGNORECASE)
        except re.error:
            pattern = re.compile(re.escape(search), re.IGNORECASE)

    cutoff = None
    if days is not None and days > 0:
        cutoff = datetime.now(timezone.utc) - timedelta(days=days)

    gen_outputs = []
    for gen_token in generations:
        try:
            gen_info = target.transcript() if gen_token is None else target.transcript(generation=gen_token)
            if gen_info.state != "supported":
                gen_outputs.append({
                    "generation": gen_token or info.generation,
                    "native_id": gen_info.native_id,
                    "state": gen_info.state,
                    "reason": gen_info.reason,
                    "turns": [],
                })
                continue
            turn_page = target.transcript_turns(
                before=gen_info.end,
                limit=max(1, min(500, int(turns))),
                generation=gen_token,
            )
            # Read history rows in one bounded sweep instead of per-turn calls.
            selected_turns = list(turn_page.turns)
            if cutoff is not None:
                filtered = []
                for turn in selected_turns:
                    ts = _parse_iso(turn.at)
                    if ts is None or ts >= cutoff:
                        filtered.append(turn)
                selected_turns = filtered
            by_turn: dict[str, list[dict]] = {t.id: [] for t in selected_turns}
            if selected_turns:
                after_cursor = selected_turns[0].start
                wanted = set(by_turn)
                labels = (
                    ("prompt", "mid_turn", "command", "command_output", "response", "tool_result", "compaction")
                    if include_tools
                    else ("prompt", "mid_turn", "command", "response", "compaction")
                )
                for row in target.iter_transcript_rows(
                    after=after_cursor,
                    history=True,
                    labels=labels,
                    generation=gen_token,
                ):
                    if row.turn in wanted:
                        text = extract_row_text(row, include_tools=include_tools)
                        if not text:
                            continue
                        by_turn[row.turn].append({
                            "ref": row.ref,
                            "label": row.label,
                            "source": row.source,
                            "at": row.at,
                            "stop": row.stop,
                            "text": _clip(text, max_chars),
                        })
            formatted_turns = []
            for turn in selected_turns:
                entries = by_turn.get(turn.id) or []
                if pattern is not None:
                    blob = (turn.preview or "") + "\n" + "\n".join(e["text"] for e in entries)
                    if not pattern.search(blob):
                        continue
                formatted_turns.append({
                    "id": turn.id,
                    "kind": turn.kind,
                    "source": turn.source,
                    "at": turn.at,
                    "in_context": turn.in_context,
                    "preview": turn.preview,
                    "entries": entries,
                })
            gen_outputs.append({
                "generation": gen_info.generation,
                "native_id": gen_info.native_id,
                "state": gen_info.state,
                "total_turns": gen_info.turns,
                "turns": formatted_turns,
            })
        except api.Error as error:
            gen_outputs.append({
                "generation": gen_token or info.generation,
                "state": "error",
                "reason": str(error),
                "turns": [],
            })

    return {
        "ok": True,
        "state": "supported",
        "agent": target.name,
        "agent_id": target.id,
        "harness": target.harness,
        "generations": gen_outputs,
    }


def format_context_text(packet: dict) -> str:
    agent = packet["agent"]
    lines = [
        f"Target: {agent['name']} ({agent['id']})",
        f"Harness: {agent['harness']} (family: {agent['family'] or 'custom'})",
        f"State: live={agent['live']} status={agent['status']} phase={agent['phase'] or '—'}",
        f"Universe: {agent['universe']}",
        f"Workspace: {agent['workspace'] or '—'}",
    ]
    if agent.get("harness_home"):
        lines.append(f"Harness home: {agent['harness_home']}")
    if agent.get("summary"):
        lines.append(f"Summary: {agent['summary']}")
    if agent.get("task"):
        lines.append(f"Initial task: {_clip(agent['task'], 400)}")
    usage = packet.get("usage")
    if usage:
        model = usage.get("model") or "—"
        effort = f" ({usage['effort']})" if usage.get("effort") else ""
        lines.append(f"Observed model: {model}{effort}")
    tr = packet.get("transcript") or {}
    lines.append(
        f"Transcript: {tr.get('state')} · turns={tr.get('turns') or 0} · "
        f"earlier_generations={len(tr.get('earlier') or [])}"
        + (f" · native_id={tr['native_id']}" if tr.get("native_id") else "")
    )
    if tr.get("reason"):
        lines.append(f"  reason: {tr['reason']}")
    git = packet.get("git")
    if git:
        lines.append(f"Git: branch={git['branch'] or '—'} · dirty={len(git['dirty'])} · recent_commits={len(git['commits'])}")
        for commit in git["commits"][:15]:
            lines.append(f"  {commit}")
        if git["dirty"]:
            lines.append("  Dirty files:")
            for item in git["dirty"][:15]:
                lines.append(f"    {item}")
    messages = packet.get("messages") or []
    if messages:
        lines.append(f"Recent inbox messages ({len(messages)}):")
        for msg in messages[-8:]:
            sender = msg.get("from") or "unknown"
            at = msg.get("at") or ""
            text = _clip(str(msg.get("text") or ""), 200)
            lines.append(f"  [{at}] {sender}: {text}")
    return "\n".join(lines)


def format_trace_text(result: dict) -> str:
    if result.get("state") != "supported":
        return f"Transcript unavailable ({result.get('state')}): {result.get('reason') or 'no details'}"
    lines = [f"Transcript for {result['agent']} ({result['harness']}):"]
    shown_any = False
    for gen in result.get("generations") or []:
        header = f"=== Generation {gen.get('native_id') or gen.get('generation') or 'current'} (state={gen.get('state')}, total_turns={gen.get('total_turns')}) ==="
        lines.append(header)
        if gen.get("reason"):
            lines.append(f"  {gen['reason']}")
        for idx, turn in enumerate(gen.get("turns") or [], 1):
            shown_any = True
            at = f" {turn['at']}" if turn.get("at") else ""
            lines.append(f"\n--- Turn {idx} [{turn['kind']}]{at} (id={turn['id']}) ---")
            entries = turn.get("entries") or []
            if not entries and turn.get("preview"):
                lines.append(f"  preview: {turn['preview']}")
            for entry in entries:
                tag = entry["label"]
                if entry.get("source"):
                    tag = f"{tag}/{entry['source']}"
                lines.append(f"[{tag}] {entry['text']}")
    if not shown_any:
        lines.append("(no matching turns)")
    return "\n".join(lines)
