# Multiverse Red Team (`redteam`)

A plugin for [Multiverse (`mv2`)](https://github.com/GoatedGoaterestGoat/multiverse) that adds red-team and audit workflows so dedicated auditor agents can review main agents' code, git history, and conversation traces without sugarcoating.

## Install

From an `mv2` checkout:

```sh
mv2 plugins install redteam
mv2 plugins enable redteam --grant act
mv2 redteam-init
```

Or install directly from GitHub:

```sh
mv2 plugins install https://github.com/GoatedGoaterestGoat/redteam.git
mv2 plugins enable redteam --grant act
mv2 redteam-init
```

`mv2 redteam-init` (or your first `mv2 redteam-start`) creates `subverses/redteam` by **inheriting from your parent universe** (preserving your custom harnesses, model subsets, flags, and `mv2 refresh` tracking) and overlaying only the redteam `bootstrap.md`, `#f38ba8` view, `prompts/default.md`, and `workflows/audit/`. The plugin also exposes `skills/redteam`, `commands/redteam-self`, and `workflows/audit` through `mv2 catalog`.

## Access levels

- **`observe` (minimum):** enables dashboard columns (`Auditing`, `Findings`), inspector lines, and all `mv2 redteam` commands (`list`, `context`, `trace`, `assign`, `record`).
- **`act` (requested):** also enables `mv2 redteam-init`, `mv2 redteam-start`, the **redteam: Audit selected agent** palette action, and the **redteam: Start audit** launcher screen.

## What it adds

- **Dashboard columns:**
  - `Auditing` (`redteam:auditing`): shows `→ <target>` on red-team auditors, `← <auditor>` on main agents being audited, and active/total audit counts on subverse folders.
  - `Findings` (`redteam:findings`): shows compact severity summaries (`2C 1H`, `clean`, `auditing`, `blocked`) on auditors, audited targets, and subverse folders.
- **Inspector lines:** target agent, harness, lookback window, focus, verdict, finding count, and report path.
- **Dashboard command palette (`Ctrl-p`):**
  - **redteam: Audit selected agent:** immediately start a red-team auditor targeting the currently highlighted agent using the top universe's configured defaults (auto-creating `subverses/redteam` if needed).
  - **redteam: Start audit:** pick a target agent, customize the auditor name, choose harness/model/effort from live harness model dropdowns, set lookback/focus, edit the rendered prompt from `prompts/default.md`, and launch the auditor.
  - **redteam: Assign target:** bind or update an existing agent's audit assignment.
- **Dashboard settings (`P` → `redteam` → `Enter`):** configure the red-team subverse, auditor name prefix (`name_prefix`), default harness/model/effort (with live dropdowns), lookback window, focus, and prompt template. Audit defaults are always read from the **top universe's** `plugin-settings/redteam.json` (unless started with `--subverse .`).
- **CLI:**
  - `mv2 redteam-init [--subverse NAME]` (`act`) — create `subverses/redteam` inheriting parent harnesses with the redteam overlay.
  - `mv2 redteam-start [TARGET | --self]` (`act`) — spawn a red-team auditor targeting `TARGET` (or the current agent inside an agent session), auto-creating `subverses/redteam` if needed.
  - `mv2 redteam list` (`observe`) — list all recorded audits across the universe tree.
  - `mv2 redteam context [TARGET]` (`observe`) — summarize target metadata, harness home, workspace git commits/status, inbox history, and transcript status.
  - `mv2 redteam trace [TARGET] [--turns N] [--all-generations] [--include-tools] [--search PATTERN]` (`observe`) — read target transcripts across Claude, Codex, and Antigravity CLI via `mv2`'s native transcript API.
  - `mv2 redteam assign --target TARGET [--agent AUDITOR]` (`observe`) — bind an existing agent to `TARGET`.
  - `mv2 redteam record --verdict issues|clean --add-finding severity:title --evidence ... --report ...` (`observe`) — update dashboard findings and report links.

## Testing

From an `mv2` checkout (with `PYTHONPATH` pointing at `mv2`'s `src/`):

```sh
PYTHONPATH=/path/to/multiverse/src /path/to/multiverse/.venv/bin/python -m unittest discover -s tests -v
```
