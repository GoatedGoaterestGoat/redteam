---
name: redteam
description: Launch and manage red-team audits against yourself or another agent.
---

Use `"$MV2_CLI" redteam-start` to spawn an independent auditor in the `redteam` subverse to review your own work or another agent's work, traces, git commits, and results.

## Launch an audit against yourself

```sh
"$MV2_CLI" redteam-start --self
"$MV2_CLI" redteam-start --self --days 14 --focus "auth and retries"
"$MV2_CLI" redteam-start --self --harness agy --model gemini-4-neon
```

This automatically:
1. Creates `subverses/redteam` inheriting your parent universe's harnesses and applying the redteam overlay if it does not exist yet.
2. Spawns a fresh auditor (`redteam-<your-name>`) with `prompts/default.md` rendered for you.
3. Gives the auditor access to your workspace, git history, inbox, and transcripts via `"$MV2_CLI" redteam context` and `"$MV2_CLI" redteam trace`.
4. Instructs the auditor to send its summary back to you via `"$MV2_CLI" send --delivery follow-up` when finished.

After launching a self-audit, end your turn (or continue unrelated work) and wait for the auditor's follow-up message with findings.

## Launch an audit against another agent

```sh
"$MV2_CLI" redteam-start AGENT_NAME --days 40 --focus "scope"
```

## Check active and completed audits (works at `observe` access too)

```sh
"$MV2_CLI" redteam list
"$MV2_CLI" redteam context AGENT_NAME
"$MV2_CLI" redteam trace AGENT_NAME --all-generations
```

## Create the redteam subverse without spawning yet

```sh
"$MV2_CLI" redteam-init
```
