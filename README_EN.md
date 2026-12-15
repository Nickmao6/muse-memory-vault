# muse-memory-vault

English | [简体中文](README.md)

A **local-first, persistent long-term memory Skill** designed specifically for **Meta Muse**'s cloud VM (following the open Agent Skills / `SKILL.md` specification).

**Zero third-party dependencies** (Python 3.9+ standard library only). Uses **human-readable Markdown cards** as the Source of Truth, **SQLite FTS5 with mixed CJK + Latin tokenization** for fast ranked recall, **non-destructive index sync** with Meta Muse's native `~/MEMORY.md`, conflict superseding, periodic consolidation, and **SHA-256 verified snapshot backup & restore**.

---

## Why `muse-memory-vault`?

Meta Muse provides each user a persistent home directory (`~/` such as `/home/hatch/`) that survives normal VM reboots and sleep cycles, along with a flat `~/MEMORY.md`. Over time, a single flat file hits four limits:

1. **Context Bloat**: Stuffing every fact into `~/MEMORY.md` crowds out prompt space.
2. **Contradicting Facts**: Outdated preferences and new decisions sit side by side and confuse recall.
3. **Poor CJK / Phrase Recall**: Details left out of `MEMORY.md` are hard to retrieve cleanly across sessions.
4. **Ephemeral Path & Reset Risk**: Writing to `/tmp` loses files on reboot, and a manual VM Reset clears disk state.

### Key Capabilities
- **Persistence Guard**: Defaults to `~/memory-vault/` and refuses ephemeral paths like `/tmp` or `/var/tmp`.
- **Dual-Track Storage**:
  - Atomic Markdown cards (`profile`, `preference`, `project`, `decision`, `knowledge`, `episode`) with YAML frontmatter.
  - Custom mixed CJK (bigram + unigram) and Latin tokenizer powering SQLite FTS5 with hybrid ranking (`BM25 × coverage × importance × category decay × access boost`). Fully rebuildable from Markdown via `rebuild`.
- **Non-Destructive Native `~/MEMORY.md` Sync**: Maintains only a compact summary block bounded by `<!-- muse-memory-vault:start -->` and `<!-- muse-memory-vault:end -->`, leaving all user/native content untouched. Removable anytime via `unsync-native`.
- **Full Memory Lifecycle**: Duplicate detection (`--merge`), audited history evolution (`supersede`), periodic cleanup (`consolidate`), soft/hard forgetting (`forget`), and high-confidence secret guarding.
- **SHA-256 Snapshot Backup & Restore**: Tar-slip-safe `.tar.gz` backups with per-file SHA-256 manifests and `merge` / `replace` recovery strategies.

---

## Quick Install on Meta Muse

### Option 1: Ask Meta Muse Directly
Send this prompt to Meta Muse:

> Please install and enable my long-term memory skill `muse-memory-vault`:
> 1. Clone `https://github.com/Nickmao6/muse-memory-vault` to `~/.config/muse/skills/muse-memory-vault`
> 2. Run `bash ~/.config/muse/skills/muse-memory-vault/scripts/install_to_muse.sh`
> 3. Read `SKILL.md` and use this workflow whenever we record, recall, update, organize, forget, or back up long-term memories.

### Option 2: Shell One-Liner on the Cloud VM
```bash
git clone https://github.com/Nickmao6/muse-memory-vault.git ~/.config/muse/skills/muse-memory-vault
bash ~/.config/muse/skills/muse-memory-vault/scripts/install_to_muse.sh
```

---

## CLI Quick Reference

```bash
MEM="python3 ~/.config/muse/skills/muse-memory-vault/scripts/mem.py"

$MEM init --json
$MEM doctor --json
$MEM add --type preference --title "Coding Style" --content "Prefer Python standard library" --tags "python,style" --importance 4 --pin --json
$MEM search "Python coding style" --top 6 --json
$MEM supersede <old_id> --title "Updated Stack" --content "Switched primary stack to Rust" --json
$MEM journal "Completed architecture review"
$MEM consolidate --stale-days 90 --json
$MEM forget <id> --mode archive --json
$MEM backup --json
$MEM restore ~/memory-vault/backups/vault-backup-YYYYMMDD-HHMMSS.tar.gz --strategy merge --json
$MEM rebuild --json
```

---

## Security & Credentials Boundary

Never store plaintext passwords, API keys, private keys, or OTPs in long-term memory. Use Meta Muse's native secure credential vault or 1Password connector for authentication; store only non-sensitive pointers (e.g., which vault item name to select) in `muse-memory-vault`.

---

## Running Tests

```bash
python3 -m unittest discover -s tests -v
```

---

## License

[MIT License](LICENSE)
