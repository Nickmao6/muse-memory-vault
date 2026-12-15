# Memory Consolidation Playbook

Periodic consolidation ("sleep maintenance") prevents memory bloat, promotes valuable journal notes into structured cards, and resolves overlapping or stale facts.

---

## Step 1: Run Dry-Run Diagnostics

```bash
python3 <skill>/scripts/mem.py doctor --json
python3 <skill>/scripts/mem.py consolidate --stale-days 90 --json
```

If `doctor` reports an index drift (`index_sync: warn`), run:

```bash
python3 <skill>/scripts/mem.py rebuild --json
```

---

## Step 2: Distill Recent Journal Entries

```bash
python3 <skill>/scripts/mem.py journal --lines 30 --json
```

Review recent lines:
- Promote any recurring preference, settled decision, or reusable lesson into a proper card using `mem.py add`.
- Leave transient daily notes in `journal/YYYY-MM.md` as historical log.

---

## Step 3: Resolve Duplicate or Conflicting Candidates

For each pair in `duplicate_candidates`:
1. Inspect both cards with `mem.py get <id> --no-touch --json`.
2. Decide one of three actions:
   - **Same fact, better phrasing**: Merge content into the stronger card via `mem.py update <keep_id> ...`, then archive or purge the duplicate via `mem.py forget <drop_id>`.
   - **Newer fact replaces older fact**: Run `mem.py supersede <old_id> ...` (or mark the older one superseded).
   - **Distinct facts that merely share vocabulary**: Leave both active.

---

## Step 4: Archive Stale Low-Priority Cards

Review `stale_candidates` (unpinned cards with `importance <= 2`, not `profile`/`preference`, untouched for 90+ days):
- If they are genuinely outdated, archive them cleanly:
  ```bash
  python3 <skill>/scripts/mem.py consolidate --stale-days 90 --apply-archive --json
  ```
- Archived cards remain on disk under `entries/` and can still be searched with `--status all` or reactivated via `update <id> --status active`.

---

## Step 5: Optional Snapshot Backup

After a major cleanup, create a fresh verified snapshot:

```bash
python3 <skill>/scripts/mem.py backup --json
```
