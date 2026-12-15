# Memory Taxonomy & Write-Gate Rubric

Use this rubric to keep `~/memory-vault/` high-signal, structured, and easy to retrieve.

---

## 1. The Six Memory Types

| Type | ID Prefix | Decay Half-Life | What Belongs Here |
| :--- | :--- | :--- | :--- |
| `profile` | `prof-` | 365 days (floor 0.88) | Stable facts about the user: role, skills, timezone, languages, background, long-term goals. |
| `preference` | `pref-` | 365 days (floor 0.85) | Explicit likes/dislikes, communication tone, formatting rules, tool/stack preferences, workflow guardrails. |
| `project` | `proj-` | 90 days (floor 0.55) | Ongoing projects, repository locations, goals, milestones, constraints, architecture context. |
| `decision` | `dec-` | 180 days (floor 0.65) | Important decisions and **why** they were made (so future sessions do not re-litigate settled choices). |
| `knowledge` | `know-` | 180 days (floor 0.65) | Reusable lessons learned, environment quirks, troubleshooting pitfalls, domain conventions, non-sensitive login hints. |
| `episode` | `epi-` | 45 days (floor 0.35) | Notable dated events, completed deliveries, meetings, or turning points worth remembering for a few months. |

---

## 2. Importance Scale (1–5)

- **5 — Core Anchor**: Fundamental identity, strict boundaries, or flagship long-term directives. Consider `--pin`. Automatically synced to `L0_CORE.md` and `~/MEMORY.md`.
- **4 — High Value**: Recurring preferences, primary active projects, or major architectural decisions. Automatically synced to `L0_CORE.md` and `~/MEMORY.md`.
- **3 — Standard Durable (Default)**: Useful project facts, reusable pitfalls, solid decisions. Retrieved on demand via `search`.
- **2 — Low Priority**: Contextual details that may expire within a few months. Eligible for archival during consolidation if untouched.
- **1 — Minor**: Borderline notes; prefer `mem.py journal` instead unless structured tags are needed.

---

## 3. Write-Gate Checklist

Before calling `mem.py add`, check:
1. **Will this still matter 2 weeks from now?** If no, skip or put a one-liner in `journal`.
2. **Is it self-contained?** Future sessions will not have today's chat transcript. Write clear titles and include *context + conclusion + rationale*.
3. **Does it supersede an existing fact?** If the user switched tools, changed goals, or reversed an earlier preference, use `mem.py supersede <old_id>` rather than leaving two conflicting active cards.
4. **Is it free of secrets?** Never record passwords, API keys, private keys, or OTPs. Record only non-sensitive pointers (e.g., which vault entry name to use).
