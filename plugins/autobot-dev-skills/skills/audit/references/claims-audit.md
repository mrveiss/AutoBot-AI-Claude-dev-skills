When to use: Check whether the capabilities AutoBot's README and docs claim are really wired, refresh the
verification report, and file an issue for each broken claim. Use after a feature lands or is removed, after a docs
change that adds claims, or when someone reports a documented capability that does not work.

# Claims Audit

Works in AutoBot-AI. The scripts live there in `.claude/skills/claims-audit/`; this file says how to use them.

- **Inventory:** `docs/verification-inventory.json`, the source for the report.
- **Report:** `docs/verification.md`, generated from the inventory. Never edit it by hand.

**Do not run `extract_claims.py` or `verify_claims.py` until AutoBot #24319 is closed.** They overwrite the
inventory in a format the other two scripts cannot read, and lose IDs and issue links. Do steps 1 and 2 below
yourself instead.

## Steps

Work in a worktree: steps 2 to 4 change tracked files.

### 1. Collect claims

Read the capability statements in `README.md`, `docs/architecture/` and `docs/developer/`. Code is evidence, not a
source of claims.

Match each one to an existing inventory entry first. Keep that entry's `id` and `discovery_issue`; correct its
`source` line if the text moved. Add an entry only for a claim that has none.

### 2. Verify each claim

Look for the strongest evidence, and open the file you cite:

| Evidence `kind` | Where |
|---|---|
| `endpoint` | A route in `autobot-backend/api/` |
| `router` | That module registered in `autobot-backend/initialization/router_registry/` |
| `service` | A service in the compose files or Ansible roles |
| `test` | A test that exercises the capability |
| `implementation` | Code for it, with no route or service found |

Set `status`:

- `wired`: a registered endpoint, or a defined service.
- `partial`: code exists but part of the wiring is missing, or it lives somewhere other than the docs say.
- `broken`: nothing found, or the code cannot be reached.

If a search could not run, leave the old status and say so in `notes`. A failed search is not a broken claim.

Write the entry in this format, which the scripts in steps 3 and 4 read:

```json
{
  "id": "fastapi-rest-api",
  "capability": "FastAPI REST API",
  "claim": "Backend (FastAPI API server)",
  "source": {"file": "README.md", "line": 188},
  "evidence": [{"kind": "implementation", "file": "autobot-backend/main.py", "line": 1}],
  "status": "wired",
  "notes": "Why this status"
}
```

Then update `meta.generated_at` and `summary` (`total`, `wired`, `partial`, `broken`) so the counts match the entries.

### 3. Generate the report

From the repository root:

```bash
python3 .claude/skills/claims-audit/generate_report.py
```

### 4. File issues for broken claims

```bash
python3 .claude/skills/claims-audit/file_issues.py --repo mrveiss/AutoBot-AI --dry-run
```

The script's own duplicate check can miss an issue it filed earlier. Search open and closed issues for each claim it
lists, and put any match in that entry's `discovery_issue`. Then run it again without `--dry-run`; it files the rest
and records their links in the inventory. Give each new issue its milestone, phase label and parent, then run step 3
again so the report shows the links.

## Result

Report the counts per status, the issues filed with links, and any claim you could not check.
