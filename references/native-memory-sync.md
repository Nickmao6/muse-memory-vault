# Complementary Sync with Meta Muse Native `~/MEMORY.md`

Meta Muse ships with a native flat Markdown memory file at `~/MEMORY.md` (commonly `/home/hatch/MEMORY.md`). `muse-memory-vault` is designed to **complement**, never replace or clobber, that file.

---

## How the Boundary Works

`mem.py` manages **only** the text enclosed between these exact HTML comment markers:

```markdown
<!-- muse-memory-vault:start -->
## Memory Vault Index (Auto-Synced)
> Persistent vault: `/home/hatch/memory-vault` | Last synced: `2026-12-15T12:00:00Z`
> For detailed history, run `mem.py search "<query>"` instead of expanding this section.

- [profile] ★ **User Role & Tech Stack** (`prof-20261215-a1b2c3`): ...
- [preference] **Concise Chinese Answers** (`pref-20261215-d4e5f6`): ...
<!-- muse-memory-vault:end -->
```

### Guarantees
1. **Non-destructive**: Any headings, notes, facts, or commitments written by you or Meta Muse outside the markers are preserved byte-for-byte.
2. **Bounded token footprint**: At most 12 high-priority items (`pinned` or `importance >= 4` or core `profile`/`preference`) are rendered as single-line summaries (~95 chars each), preventing prompt bloat.
3. **Instant cold-start awareness**: Every new Meta Muse conversation automatically sees the core index via native `~/MEMORY.md` and knows to call `mem.py search` whenever deep recall is needed.
4. **Reversible at any time**: Running `mem.py unsync-native` removes only the bounded block and restores `~/MEMORY.md` cleanly.
