Launch a red-team audit against yourself right now:

1. Run `"$MV2_CLI" redteam start --self` (pass `--focus '...'` or `--days N` if the user specified a scope or window below).
2. Report that you started the audit with `"$MV2_CLI" report --phase working --summary 'Waiting on red-team audit'` (or `--phase blocked --blocked-on <auditor>` if you are pausing until findings arrive).
3. Tell the user the auditor name and subverse, then end your turn so the auditor's follow-up findings arrive cleanly.
