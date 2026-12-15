---
name: muse-memory-vault
description: Persistent, searchable long-term memory system stored in Meta Muse's cloud VM home directory (~/memory-vault/) with hybrid CJK+Latin SQLite FTS5 recall, write-gating, conflict superseding, native ~/MEMORY.md index sync, periodic consolidation, and SHA-256 snapshot backup/restore. Use whenever the user shares lasting preferences, personal context, ongoing projects, key decisions, or asks to remember, recall, update, forget, organize, back up, or restore long-term memories across sessions.
license: MIT
compatibility: Meta Muse cloud VM (Linux with Python 3.9+ standard library; zero third-party dependencies). Compatible with any Agent Skills runtime.
metadata:
  version: "1.0.0"
  author: "Nickmao6"
  storage_default: "~/memory-vault"
  native_sync_target: "~/MEMORY.md"
---

# Muse Memory Vault — Long-Term Memory Skill

Maintain a **persistent, structured, human-readable, and fast-searchable long-term memory** on Meta Muse's cloud computer (`~/memory-vault/`) that complements Muse's native `~/MEMORY.md` without bloating context or losing data across VM reboots.

---

## 1. Storage & Script Location

- **Persistent Vault Root**: `~/memory-vault/` (override only with `MUSE_MEMORY_VAULT_DIR`, never inside `/tmp` or `/var/tmp`).
- **Source of Truth**: Plain Markdown cards in `~/memory-vault/entries/<type>/<id>.md` + monthly logs in `~/memory-vault/journal/YYYY-MM.md`.
- **Fast Index**: `~/memory-vault/index.sqlite` (SQLite FTS5 with mixed Chinese/Japanese/Korean + Latin tokenization; 100% rebuildable from Markdown).
- **CLI Script**: Run `scripts/mem.py` relative to this skill directory. Common install locations on Meta Muse VM:
  - `~/.config/muse/skills/muse-memory-vault/scripts/mem.py`
  - `~/.agents/skills/muse-memory-vault/scripts/mem.py`
  - `~/workspace/skills/muse-memory-vault/scripts/mem.py`

Let `MEM="python3 <path-to-skill>/scripts/mem.py"`. Always pass `--json` when you need to inspect structured output programmatically.

### First-Time Initialization
If `~/memory-vault/vault.json` does not exist, initialize it once:

```bash
$MEM init --json
$MEM doctor --json
```

Verify that `doctor` reports `persistent_storage_path: pass` and `sqlite_fts5: pass`.

---

## 2. Recall Protocol (When & How to Retrieve)

Trigger recall **before answering** whenever:
- A new session begins and personalized context helps;
- The user references past work, preferences, habits, or decisions (e.g., *"as usual"*, *"that project we discussed"*, *"remember my setup"*, *"按我的习惯"*, *"上次那个项目"*);
- You are about to make a choice that could conflict with an established user preference.

### Steps
1. **Check the compact L0 index first**: Muse's native `~/MEMORY.md` already holds the auto-synced high-priority summary block (`<!-- muse-memory-vault:start --> ... <!-- muse-memory-vault:end -->`). For slightly richer highlights, read `~/memory-vault/L0_CORE.md`.
2. **Search on demand (never dump all files)**:
   ```bash
   $MEM search "<keywords or Chinese/English phrase>" --top 6 --json
   ```
   Optional filters: `--type preference|project|decision|knowledge|profile|episode`, `--tag <tag>`, `--status active|all`.
3. **Fetch full card only when needed**:
   ```bash
   $MEM get <memory_id> --json
   ```
4. **Apply silently and naturally**: Use retrieved facts directly in your response without dumping raw JSON unless the user asks to inspect memory.

---

## 3. Remember Protocol (Write Gate & Conflict Resolution)

Do **not** save everything. Apply the write gate strictly (full rubric in `references/memory-taxonomy.md`):

| Decision | Examples | Action |
| :--- | :--- | :--- |
| **Save as Memory Card (`add`)** | Stable user profile, explicit preferences/dislikes, ongoing project specs, architectural/life decisions with rationale, hard-won lessons/pitfalls, anything the user explicitly asks to remember | `$MEM add --type ...` |
| **Save as Light Journal (`journal`)** | Minor daily progress, tentative ideas not yet settled, intermediate milestones | `$MEM journal "..."` |
| **Do NOT Save** | One-off Q&A, ephemeral debug stack traces, temporary facts valid only for this turn, plaintext passwords/tokens/API keys | Skip |

### Saving a Memory Card
```bash
$MEM add \
  --type preference \
  --title "Short descriptive title" \
  --content "Clear, self-contained fact and why it matters." \
  --tags "tag1,tag2" \
  --importance 4 \
  --json
```

Use `--pin` only for high-value, long-lived anchors (core identity, strict output rules, flagship active projects) so `L0_CORE.md` and `~/MEMORY.md` stay crisp.

### Handling Duplicates & Changed Facts
Inspect the JSON returned by `add`:
1. **`action: "duplicate_detected"`**: A very similar active card already exists. Re-run with `--merge` to update it in place, or `--supersedes <old_id>` if the new fact replaces the old one.
2. **`potential_conflicts` is non-empty**: Inspect the listed IDs with `$MEM get <id>`. If the user's preference, status, or decision has changed, mark the old card superseded instead of leaving contradictory facts active:
   ```bash
   $MEM supersede <old_id> \
     --title "Updated title" \
     --content "New fact replacing the outdated one." \
     --json
   ```
   This sets the old card to `status: superseded` with `superseded_by: <new_id>` so history is preserved while normal searches only return the current truth.

---

## 4. Complementary Sync with Meta Muse Native `~/MEMORY.md`

See `references/native-memory-sync.md` for full contract.
- High-importance (`importance >= 4`) or pinned memories automatically refresh `~/memory-vault/L0_CORE.md` and the bounded index block inside `~/MEMORY.md`.
- **Never overwrite content outside `<!-- muse-memory-vault:start -->` and `<!-- muse-memory-vault:end -->`.**
- If the user ever wants to detach from `~/MEMORY.md`, run `$MEM unsync-native --json`.

---

## 5. Memory Consolidation ("Organize / Sleep")

When the user asks to organize, clean up, or review memories—or during a scheduled maintenance run—follow `references/consolidation-playbook.md`:

```bash
$MEM consolidate --json
```

Review:
1. **`recent_journal_count`**: Read `$MEM journal --lines 30 --json` and promote any durable insights into structured cards via `add`.
2. **`duplicate_candidates`**: Inspect overlapping pairs; merge or supersede redundant cards.
3. **`stale_candidates`**: Low-importance cards untouched for 90+ days. Ask the user or run `$MEM consolidate --apply-archive --json` to archive them cleanly (files remain recoverable).

---

## 6. Forget, Backup & Restore

### Forget on Request
When the user asks to forget or delete something:
1. Locate matching cards via `$MEM search "<topic>" --status all --json`.
2. Confirm scope if ambiguous, then run:
   - Soft archive (reversible): `$MEM forget <id> --mode archive --json`
   - Permanent removal (user says "completely delete/erase"): `$MEM forget <id> --mode purge --json`

### Snapshot Backup (Protection Against VM Factory Reset)
Normal VM reboots keep `~/memory-vault/`, but a manual Meta Muse **Reset** wipes the VM disk. Whenever the user asks to back up memories—or after major milestones—create a SHA-256 verified snapshot:

```bash
$MEM backup --json
```

Present the generated `.tar.gz` path (or export it as a downloadable Muse Artifact / sync it via an authorized external storage connector) so the user has an off-VM copy.

### Restore from Snapshot
```bash
$MEM restore /path/to/vault-backup-YYYYMMDD-HHMMSS.tar.gz --strategy merge --json
```
- `merge` (default): Safely merges entries, keeping whichever copy has the newer `updated_at`.
- `replace`: Automatically creates a safety backup of current data first, then restores the snapshot cleanly.
- Restore verifies every file's SHA-256 checksum, blocks path traversal, rebuilds `index.sqlite`, and refreshes `L0_CORE.md` and `~/MEMORY.md`.

---

## 7. Security & Credentials Boundary

- **Never store plaintext passwords, private keys, API keys, access tokens, OTP codes, or payment details** in memory cards or journals. `mem.py` enforces an automatic secret guard by default.
- For website logins and service credentials, direct the user to **Meta Muse's secure credential vault / 1Password connector**.
- You **may** store non-sensitive operational pointers (e.g., *"Use the `Company GitHub` entry in 1Password when logging into the work portal"*).
