# Multiverse Red Team (`redteam`)

A plugin for [Multiverse (`mv2`)](https://github.com/GoatedGoaterestGoat/multiverse) that adds red-team and audit workflows so dedicated auditor agents can review main agents' code, git history, and conversation traces without sugarcoating.

## Install

From an `mv2` checkout:

```sh
mv2 plugins install redteam
mv2 plugins enable redteam
mv2 redteam init
```

Or install directly from GitHub:

```sh
mv2 plugins install https://github.com/GoatedGoaterestGoat/redteam.git
mv2 plugins enable redteam
mv2 redteam init
```

The plugin ships its own subverse template in `template/` (copied into `subverses/redteam/` by `mv2 redteam init` or automatically on your first `mv2 redteam start`) and exposes `skills/redteam`, `commands/redteam-self`, and `workflows/audit` through `mv2 catalog`.

## What it adds

- **Dashboard columns:**
  - `Auditing` (`redteam:auditing`): shows `→ <target>` on red-team auditors, `← <auditor>` on main agents being audited, and active/total audit counts on subverse folders.
  - `Findings` (`redteam:findings`): shows compact severity summaries (`2C 1H`, `clean`, `auditing`, `blocked`) on auditors, audited targets, and subverse folders.
- **Inspector lines:** target agent, harness, lookback window, focus, verdict, finding count, and report path.
- **Audit Board portal panel (`board`):** summary metrics, Audits table, Findings table, and clickable Markdown report previews inside the `Red Team` subverse portal.
- **Dashboard modal screens (`Ctrl-p`):**
  - **redteam: Start audit:** pick a target agent (pre-selected from the current row), configure harness/model/effort/lookback/focus, edit the rendered prompt, auto-create `subverses/redteam` if needed, and launch the auditor.
  - **redteam: Assign target:** bind or update an existing agent's audit assignment.
- **CLI (`mv2 redteam`):**
  - `mv2 redteam start [TARGET | --self]` — spawn a red-team auditor targeting `TARGET` (or the current agent when run from inside an agent session), auto-creating `subverses/redteam` from the `redteam` template if needed and rendering `prompts/default.md`.
  - `mv2 redteam assign --target TARGET [--agent AUDITOR]` — bind an existing agent to `TARGET`.
  - `mv2 redteam context [TARGET]` — summarize target metadata, harness home, workspace git commits/status, inbox history, and transcript status.
  - `mv2 redteam trace [TARGET] [--turns N] [--all-generations] [--include-tools] [--search PATTERN]` — read target transcripts across Claude, Codex, and Antigravity CLI via `mv2`'s native transcript API.
  - `mv2 redteam record --verdict issues|clean --add-finding severity:title --evidence ... --report ...` — update dashboard findings and report links.
  - `mv2 redteam list` — list all recorded audits across the universe tree.

## Testing

From an `mv2` checkout (with `PYTHONPATH` pointing at `mv2`'s `src/`):

```sh
PYTHONPATH=/path/to/multiverse/src /path/to/multiverse/.venv/bin/python -m unittest discover -s tests -v
```
