#!/usr/bin/env python3
"""
muse-memory-vault: Local-first persistent long-term memory engine for Meta Muse.

Zero external dependencies (Python 3.9+ standard library only).
Architecture:
  - Human-readable Markdown cards with YAML frontmatter as the Source of Truth
  - SQLite FTS5 with mixed CJK (Chinese/Japanese/Korean) + Latin tokenization for fast retrieval
  - Importance, recency decay, pinning, and access-frequency hybrid ranking
  - Controlled sync of a compact core index into Meta Muse's native ~/MEMORY.md
  - SHA-256 verified snapshot backup & restore, consolidation, and health checks
"""

from __future__ import annotations

import argparse
import datetime as dt
import hashlib
import io
import json
import math
import os
import re
import secrets
import shutil
import sqlite3
import sys
import tarfile
import tempfile
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple

SCHEMA_VERSION = 1

VALID_TYPES = ("profile", "preference", "project", "decision", "knowledge", "episode")
TYPE_PREFIX = {
    "profile": "prof",
    "preference": "pref",
    "project": "proj",
    "decision": "dec",
    "knowledge": "know",
    "episode": "epi",
}
TYPE_LABELS = {
    "profile": "Identity & Profile",
    "preference": "Preferences & Guardrails",
    "project": "Active Projects",
    "decision": "Key Decisions",
    "knowledge": "Learned Knowledge & Pitfalls",
    "episode": "Important Episodes",
}
VALID_STATUSES = ("active", "superseded", "archived")

# Half-life (days) and floor multiplier per memory category
DECAY_PROFILE: Dict[str, Tuple[float, float]] = {
    "profile": (365.0, 0.88),
    "preference": (365.0, 0.85),
    "decision": (180.0, 0.65),
    "knowledge": (180.0, 0.65),
    "project": (90.0, 0.55),
    "episode": (45.0, 0.35),
}

NATIVE_START_MARKER = "<!-- muse-memory-vault:start -->"
NATIVE_END_MARKER = "<!-- muse-memory-vault:end -->"

# High-confidence secret patterns (avoid false positives on everyday personal info)
SECRET_PATTERNS: List[Tuple[str, re.Pattern[str]]] = [
    ("private_key_block", re.compile(r"-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----")),
    ("openai_or_api_sk", re.compile(r"\bsk-(?:proj-|live-|test-)?[A-Za-z0-9_-]{20,}\b")),
    ("github_pat", re.compile(r"\b(?:ghp|gho|ghu|ghs|ghr)_[A-Za-z0-9]{20,}\b")),
    ("github_fine_grained_pat", re.compile(r"\bgithub_pat_[A-Za-z0-9_]{20,}\b")),
    ("aws_access_key", re.compile(r"\b(?:AKIA|ASIA)[0-9A-Z]{16}\b")),
    ("slack_token", re.compile(r"\bxox[baprs]-[A-Za-z0-9-]{10,}\b")),
    ("google_api_key", re.compile(r"\bAIza[0-9A-Za-z_-]{35}\b")),
    (
        "plaintext_password_en",
        re.compile(r"(?i)\b(?:password|passwd|pwd|secret_key|api_secret)\s*[:=：]\s*['\"]?[^\s'\",;]{4,}"),
    ),
    (
        "plaintext_password_zh",
        re.compile(r"(?:登录密码|开机密码|银行卡密码|账户密码|账号密码|支付密码|密码)\s*[:=：]\s*['\"]?[^\s'\",;，。；]{4,}"),
    ),
]

CJK_RUN_RE = re.compile(r"[\u4e00-\u9fff\u3040-\u30ff\uac00-\ud7af]+")
LATIN_RUN_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.+-]*")


# ---------------------------------------------------------------------------
# Time, atomic I/O, and path safety utilities
# ---------------------------------------------------------------------------


def utc_now_iso() -> str:
    return dt.datetime.now(dt.timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def parse_iso_utc(value: Optional[str]) -> dt.datetime:
    if not value:
        return dt.datetime.now(dt.timezone.utc)
    s = value.strip()
    if s.endswith("Z"):
        s = s[:-1] + "+00:00"
    try:
        parsed = dt.datetime.fromisoformat(s)
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=dt.timezone.utc)
        return parsed.astimezone(dt.timezone.utc)
    except ValueError:
        return dt.datetime.now(dt.timezone.utc)


def atomic_write_text(path: Path, content: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=".tmp_", suffix=".md", dir=str(path.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as handle:
            handle.write(content)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp_name, path)
    except Exception:
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        raise


def is_ephemeral_path(path: Path) -> Tuple[bool, str]:
    """Detect whether a path resides in common ephemeral/temporary locations."""
    resolved = path.expanduser().resolve()
    posix = resolved.as_posix().lower()

    ephemeral_roots = ["/tmp", "/var/tmp", "/dev/shm", "/run", "/private/tmp"]
    for root in ephemeral_roots:
        if posix == root or posix.startswith(root + "/"):
            return True, f"Path '{resolved}' is inside ephemeral directory '{root}'"

    sys_tmp = Path(tempfile.gettempdir()).expanduser().resolve()
    try:
        resolved.relative_to(sys_tmp)
        return True, f"Path '{resolved}' is inside system temporary directory '{sys_tmp}'"
    except ValueError:
        pass

    return False, ""


def default_vault_dir() -> Path:
    env_dir = os.environ.get("MUSE_MEMORY_VAULT_DIR")
    if env_dir:
        return Path(env_dir).expanduser()
    return Path.home() / "memory-vault"


def default_native_memory_file() -> Path:
    env_file = os.environ.get("MUSE_NATIVE_MEMORY_FILE")
    if env_file:
        return Path(env_file).expanduser()
    return Path.home() / "MEMORY.md"


def detect_secrets(text: str) -> List[str]:
    hits: List[str] = []
    for name, pattern in SECRET_PATTERNS:
        if pattern.search(text):
            hits.append(name)
    return hits


# ---------------------------------------------------------------------------
# Mixed CJK + Latin tokenizer for SQLite FTS5 & similarity matching
# ---------------------------------------------------------------------------


def tokenize_text(text: str, *, include_unigrams_for_cjk: bool = True) -> List[str]:
    """
    Tokenize mixed Chinese/Japanese/Korean and Latin text without external libs.
    - Latin/digit identifiers are lowercased and split on separators (_, -, ., +).
    - CJK runs produce overlapping bigrams (for high-precision phrase recall)
      plus optional single-character unigrams (for fallback recall).
    """
    if not text:
        return []
    tokens: List[str] = []

    for m in LATIN_RUN_RE.finditer(text):
        raw = m.group(0).lower().strip("._+-")
        if not raw:
            continue
        tokens.append(raw)
        parts = [p for p in re.split(r"[_.+-]+", raw) if p]
        if len(parts) > 1:
            tokens.extend(parts)

    for m in CJK_RUN_RE.finditer(text):
        run = m.group(0)
        n = len(run)
        if n == 1:
            tokens.append(run)
        else:
            for i in range(n - 1):
                tokens.append(run[i : i + 2])
            if include_unigrams_for_cjk:
                for ch in run:
                    tokens.append(ch)

    return tokens


def tokenize_for_index(text: str) -> str:
    return " ".join(tokenize_text(text, include_unigrams_for_cjk=True))


def tokenize_for_query(text: str) -> List[str]:
    """
    For queries, keep Latin tokens and CJK bigrams (or single CJK char if length==1)
    to avoid noisy single-character false hits.
    """
    raw_tokens = tokenize_text(text, include_unigrams_for_cjk=False)
    seen: set[str] = set()
    ordered: List[str] = []
    for tok in raw_tokens:
        if tok not in seen:
            seen.add(tok)
            ordered.append(tok)
    return ordered


def dice_similarity(text_a: str, text_b: str) -> float:
    set_a = set(tokenize_for_query(text_a))
    set_b = set(tokenize_for_query(text_b))
    if not set_a or not set_b:
        return 0.0
    overlap = len(set_a & set_b)
    return (2.0 * overlap) / (len(set_a) + len(set_b))


# ---------------------------------------------------------------------------
# Minimal, strict YAML Frontmatter serializer & parser (zero dependencies)
# ---------------------------------------------------------------------------


def _format_yaml_value(value: Any) -> str:
    if value is None:
        return "null"
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, (int, float)):
        return str(value)
    if isinstance(value, list):
        items = [json.dumps(str(v), ensure_ascii=False) for v in value]
        return "[" + ", ".join(items) + "]"
    s = str(value)
    # Quote strings safely as JSON strings (valid YAML 1.2 scalar)
    if (
        s == ""
        or any(ch in s for ch in [":", "#", "[", "]", "{", "}", ",", "\n", "\r", '"', "'"])
        or s[0] in (" ", "-", "?", "*", "&", "!", "|", ">", "%", "@", "`")
        or s[-1] == " "
        or s.lower() in ("true", "false", "null", "yes", "no", "~")
    ):
        return json.dumps(s, ensure_ascii=False)
    return s


def _parse_yaml_scalar(raw: str) -> Any:
    s = raw.strip()
    if s == "" or s in ("null", "~", "None"):
        return None
    if s == "true":
        return True
    if s == "false":
        return False
    if s.startswith("[") and s.endswith("]"):
        try:
            parsed = json.loads(s)
            if isinstance(parsed, list):
                return [str(x) for x in parsed]
        except json.JSONDecodeError:
            inner = s[1:-1].strip()
            if not inner:
                return []
            return [item.strip().strip("'\"") for item in inner.split(",") if item.strip()]
    if (s.startswith('"') and s.endswith('"')) or (s.startswith("'") and s.endswith("'")):
        if s.startswith('"'):
            try:
                return json.loads(s)
            except json.JSONDecodeError:
                return s[1:-1]
        return s[1:-1]
    if re.fullmatch(r"-?\d+", s):
        return int(s)
    if re.fullmatch(r"-?\d+\.\d+", s):
        return float(s)
    return s


FRONTMATTER_KEY_ORDER = [
    "id",
    "type",
    "title",
    "tags",
    "importance",
    "pinned",
    "status",
    "confidence",
    "created_at",
    "updated_at",
    "last_accessed",
    "access_count",
    "source",
    "supersedes",
    "superseded_by",
]


def serialize_entry_markdown(entry: Dict[str, Any]) -> str:
    lines = ["---"]
    for key in FRONTMATTER_KEY_ORDER:
        lines.append(f"{key}: {_format_yaml_value(entry.get(key))}")
    lines.append("---")
    lines.append("")
    body = (entry.get("content") or "").strip()
    if body:
        lines.append(body)
        lines.append("")
    return "\n".join(lines)


def parse_entry_markdown(raw_text: str, fallback_path: Optional[Path] = None) -> Dict[str, Any]:
    text = raw_text.replace("\r\n", "\n")
    meta: Dict[str, Any] = {}
    body = text.strip()

    if text.startswith("---\n"):
        end_idx = text.find("\n---\n", 4)
        if end_idx == -1 and text.endswith("\n---"):
            end_idx = len(text) - 4
        if end_idx != -1:
            fm_block = text[4:end_idx]
            body = text[end_idx + 5 :].strip()
            current_list_key: Optional[str] = None
            for line in fm_block.splitlines():
                if not line.strip() or line.strip().startswith("#"):
                    continue
                if current_list_key and re.match(r"^\s*-\s+", line):
                    val = re.sub(r"^\s*-\s+", "", line).strip()
                    meta.setdefault(current_list_key, []).append(_parse_yaml_scalar(val))
                    continue
                current_list_key = None
                if ":" in line:
                    key, val = line.split(":", 1)
                    key = key.strip()
                    val_stripped = val.strip()
                    if val_stripped == "":
                        meta[key] = []
                        current_list_key = key
                    else:
                        meta[key] = _parse_yaml_scalar(val_stripped)

    # Normalize defaults
    now = utc_now_iso()
    entry_type = str(meta.get("type") or "knowledge").lower()
    if entry_type not in VALID_TYPES:
        entry_type = "knowledge"
    status = str(meta.get("status") or "active").lower()
    if status not in VALID_STATUSES:
        status = "active"
    tags = meta.get("tags")
    if isinstance(tags, str):
        tags = [t.strip() for t in tags.split(",") if t.strip()]
    elif not isinstance(tags, list):
        tags = []
    tags = [str(t).strip() for t in tags if str(t).strip()]

    entry_id = str(meta.get("id") or (fallback_path.stem if fallback_path else generate_id(entry_type)))
    importance = int(meta.get("importance") or 3)
    importance = max(1, min(5, importance))
    confidence = float(meta.get("confidence") if meta.get("confidence") is not None else 0.9)
    confidence = max(0.0, min(1.0, confidence))

    return {
        "id": entry_id,
        "type": entry_type,
        "title": str(meta.get("title") or entry_id),
        "tags": tags,
        "importance": importance,
        "pinned": bool(meta.get("pinned", False)),
        "status": status,
        "confidence": round(confidence, 3),
        "created_at": str(meta.get("created_at") or now),
        "updated_at": str(meta.get("updated_at") or meta.get("created_at") or now),
        "last_accessed": str(meta.get("last_accessed") or meta.get("updated_at") or now),
        "access_count": int(meta.get("access_count") or 0),
        "source": str(meta.get("source") or "user-chat"),
        "supersedes": meta.get("supersedes") or None,
        "superseded_by": meta.get("superseded_by") or None,
        "content": body,
    }


def generate_id(entry_type: str) -> str:
    prefix = TYPE_PREFIX.get(entry_type, "mem")
    stamp = dt.datetime.now(dt.timezone.utc).strftime("%Y%m%d")
    rand = secrets.token_hex(3)
    return f"{prefix}-{stamp}-{rand}"


# ---------------------------------------------------------------------------
# Core MemoryVault class
# ---------------------------------------------------------------------------


class MemoryVault:
    def __init__(
        self,
        vault_dir: Path,
        native_memory_file: Optional[Path] = None,
        allow_ephemeral: bool = False,
    ) -> None:
        self.vault_dir = vault_dir.expanduser().resolve()
        self.native_memory_file = (
            native_memory_file.expanduser().resolve()
            if native_memory_file is not None
            else default_native_memory_file().expanduser().resolve()
        )
        self.allow_ephemeral = allow_ephemeral
        self.entries_dir = self.vault_dir / "entries"
        self.journal_dir = self.vault_dir / "journal"
        self.backups_dir = self.vault_dir / "backups"
        self.core_file = self.vault_dir / "L0_CORE.md"
        self.meta_file = self.vault_dir / "vault.json"
        self.db_path = self.vault_dir / "index.sqlite"

    def _assert_persistent(self) -> None:
        if self.allow_ephemeral:
            return
        ephemeral, reason = is_ephemeral_path(self.vault_dir)
        if ephemeral:
            raise RuntimeError(
                f"{reason}. Refusing to store long-term memory in a temporary path that may be wiped on VM reboot. "
                "Use a persistent home directory (e.g. ~/memory-vault) or pass --allow-ephemeral to override."
            )

    def _connect(self) -> sqlite3.Connection:
        self.vault_dir.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(str(self.db_path))
        conn.row_factory = sqlite3.Row
        self._ensure_schema(conn)
        return conn

    def _ensure_schema(self, conn: sqlite3.Connection) -> None:
        conn.execute("PRAGMA journal_mode=WAL;")
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS memories (
                id TEXT PRIMARY KEY,
                type TEXT NOT NULL,
                title TEXT NOT NULL,
                tags_json TEXT NOT NULL,
                importance INTEGER NOT NULL,
                pinned INTEGER NOT NULL,
                status TEXT NOT NULL,
                confidence REAL NOT NULL,
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL,
                last_accessed TEXT NOT NULL,
                access_count INTEGER NOT NULL,
                source TEXT NOT NULL,
                supersedes TEXT,
                superseded_by TEXT,
                content TEXT NOT NULL,
                rel_path TEXT NOT NULL
            )
            """
        )
        conn.execute(
            """
            CREATE VIRTUAL TABLE IF NOT EXISTS memories_fts USING fts5(
                id UNINDEXED,
                title_tok,
                tags_tok,
                body_tok,
                tokenize='unicode61'
            )
            """
        )
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS vault_state (
                key TEXT PRIMARY KEY,
                value TEXT NOT NULL
            )
            """
        )
        conn.commit()

    def entry_path(self, entry_type: str, entry_id: str) -> Path:
        return self.entries_dir / entry_type / f"{entry_id}.md"

    def find_entry_file(self, entry_id: str) -> Optional[Path]:
        for t in VALID_TYPES:
            p = self.entry_path(t, entry_id)
            if p.exists():
                return p
        return None

    def init(self, *, sync_native: bool = True) -> Dict[str, Any]:
        self._assert_persistent()
        self.vault_dir.mkdir(parents=True, exist_ok=True)
        for t in VALID_TYPES:
            (self.entries_dir / t).mkdir(parents=True, exist_ok=True)
        self.journal_dir.mkdir(parents=True, exist_ok=True)
        self.backups_dir.mkdir(parents=True, exist_ok=True)

        gitignore = self.vault_dir / ".gitignore"
        if not gitignore.exists():
            atomic_write_text(
                gitignore,
                "index.sqlite\nindex.sqlite-wal\nindex.sqlite-shm\nbackups/\n.tmp_*\n",
            )

        if not self.meta_file.exists():
            meta = {
                "schema_version": SCHEMA_VERSION,
                "created_at": utc_now_iso(),
                "last_consolidated_at": None,
                "native_memory_file": str(self.native_memory_file),
            }
            atomic_write_text(self.meta_file, json.dumps(meta, indent=2, ensure_ascii=False) + "\n")

        conn = self._connect()
        conn.close()

        rebuilt = self.rebuild_index()
        core_info = self.render_core_summary()
        native_info = self.sync_native_memory() if sync_native else {"synced": False}

        return {
            "vault_dir": str(self.vault_dir),
            "indexed_entries": rebuilt["indexed"],
            "core_file": str(self.core_file),
            "core_lines": core_info["lines"],
            "native_sync": native_info,
        }

    def _upsert_index(self, conn: sqlite3.Connection, entry: Dict[str, Any], rel_path: str) -> None:
        tags_str = " ".join(entry.get("tags") or [])
        conn.execute(
            """
            INSERT INTO memories (
                id, type, title, tags_json, importance, pinned, status, confidence,
                created_at, updated_at, last_accessed, access_count, source,
                supersedes, superseded_by, content, rel_path
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(id) DO UPDATE SET
                type=excluded.type,
                title=excluded.title,
                tags_json=excluded.tags_json,
                importance=excluded.importance,
                pinned=excluded.pinned,
                status=excluded.status,
                confidence=excluded.confidence,
                created_at=excluded.created_at,
                updated_at=excluded.updated_at,
                last_accessed=excluded.last_accessed,
                access_count=excluded.access_count,
                source=excluded.source,
                supersedes=excluded.supersedes,
                superseded_by=excluded.superseded_by,
                content=excluded.content,
                rel_path=excluded.rel_path
            """,
            (
                entry["id"],
                entry["type"],
                entry["title"],
                json.dumps(entry.get("tags") or [], ensure_ascii=False),
                int(entry["importance"]),
                1 if entry.get("pinned") else 0,
                entry["status"],
                float(entry["confidence"]),
                entry["created_at"],
                entry["updated_at"],
                entry["last_accessed"],
                int(entry["access_count"]),
                entry["source"],
                entry.get("supersedes"),
                entry.get("superseded_by"),
                entry["content"],
                rel_path,
            ),
        )
        conn.execute("DELETE FROM memories_fts WHERE id = ?", (entry["id"],))
        conn.execute(
            "INSERT INTO memories_fts (id, title_tok, tags_tok, body_tok) VALUES (?, ?, ?, ?)",
            (
                entry["id"],
                tokenize_for_index(entry["title"]),
                tokenize_for_index(tags_str),
                tokenize_for_index(entry["content"]),
            ),
        )

    def _write_entry(self, entry: Dict[str, Any], conn: Optional[sqlite3.Connection] = None) -> Path:
        path = self.entry_path(entry["type"], entry["id"])
        atomic_write_text(path, serialize_entry_markdown(entry))
        rel_path = path.relative_to(self.vault_dir).as_posix()
        own_conn = conn is None
        if own_conn:
            conn = self._connect()
        try:
            self._upsert_index(conn, entry, rel_path)
            if own_conn:
                conn.commit()
        finally:
            if own_conn:
                conn.close()
        return path

    def _row_to_entry(self, row: sqlite3.Row) -> Dict[str, Any]:
        return {
            "id": row["id"],
            "type": row["type"],
            "title": row["title"],
            "tags": json.loads(row["tags_json"]),
            "importance": row["importance"],
            "pinned": bool(row["pinned"]),
            "status": row["status"],
            "confidence": row["confidence"],
            "created_at": row["created_at"],
            "updated_at": row["updated_at"],
            "last_accessed": row["last_accessed"],
            "access_count": row["access_count"],
            "source": row["source"],
            "supersedes": row["supersedes"],
            "superseded_by": row["superseded_by"],
            "content": row["content"],
            "rel_path": row["rel_path"],
        }

    def rebuild_index(self) -> Dict[str, Any]:
        self._assert_persistent()
        self.entries_dir.mkdir(parents=True, exist_ok=True)
        conn = self._connect()
        count = 0
        errors: List[str] = []
        try:
            conn.execute("DELETE FROM memories")
            conn.execute("DELETE FROM memories_fts")
            for md_file in sorted(self.entries_dir.rglob("*.md")):
                try:
                    entry = parse_entry_markdown(md_file.read_text(encoding="utf-8"), fallback_path=md_file)
                    rel_path = md_file.relative_to(self.vault_dir).as_posix()
                    self._upsert_index(conn, entry, rel_path)
                    count += 1
                except Exception as exc:
                    errors.append(f"{md_file}: {exc}")
            conn.execute(
                "INSERT OR REPLACE INTO vault_state (key, value) VALUES ('last_rebuilt_at', ?)",
                (utc_now_iso(),),
            )
            conn.commit()
        finally:
            conn.close()
        return {"indexed": count, "errors": errors}

    def find_similar_active(
        self,
        title: str,
        content: str,
        *,
        entry_type: Optional[str] = None,
        exclude_id: Optional[str] = None,
        min_score: float = 0.35,
    ) -> List[Dict[str, Any]]:
        conn = self._connect()
        try:
            if entry_type:
                rows = conn.execute(
                    "SELECT * FROM memories WHERE status = 'active' AND type = ?", (entry_type,)
                ).fetchall()
            else:
                rows = conn.execute("SELECT * FROM memories WHERE status = 'active'").fetchall()
        finally:
            conn.close()

        probe = f"{title}\n{content}"
        matches: List[Dict[str, Any]] = []
        for row in rows:
            if exclude_id and row["id"] == exclude_id:
                continue
            cand_text = f"{row['title']}\n{row['content']}"
            sim_full = dice_similarity(probe, cand_text)
            sim_title = dice_similarity(title, row["title"])
            sim = max(sim_full, 0.7 * sim_title + 0.3 * sim_full)
            if sim >= min_score:
                matches.append(
                    {
                        "id": row["id"],
                        "type": row["type"],
                        "title": row["title"],
                        "similarity": round(sim, 3),
                        "updated_at": row["updated_at"],
                    }
                )
        matches.sort(key=lambda item: item["similarity"], reverse=True)
        return matches[:5]

    def add(
        self,
        *,
        entry_type: str,
        title: str,
        content: str,
        tags: Sequence[str] = (),
        importance: int = 3,
        pinned: bool = False,
        confidence: float = 0.9,
        source: str = "user-chat",
        supersedes: Optional[str] = None,
        merge: bool = False,
        force: bool = False,
        allow_sensitive: bool = False,
        sync_native: bool = False,
    ) -> Dict[str, Any]:
        self._assert_persistent()
        if not self.entries_dir.exists():
            self.init(sync_native=False)

        entry_type = entry_type.lower().strip()
        if entry_type not in VALID_TYPES:
            raise ValueError(f"Invalid type '{entry_type}'. Must be one of: {', '.join(VALID_TYPES)}")
        title = title.strip()
        content = content.strip()
        if not title or not content:
            raise ValueError("Both --title and --content must be non-empty.")

        importance = max(1, min(5, int(importance)))
        confidence = max(0.0, min(1.0, float(confidence)))
        clean_tags = list(dict.fromkeys([t.strip() for t in tags if t and t.strip()]))

        if not allow_sensitive:
            secret_hits = detect_secrets(f"{title}\n{content}")
            if secret_hits:
                raise PermissionError(
                    "Blocked potential sensitive secret/password from plaintext memory "
                    f"(matched: {', '.join(secret_hits)}). Store actual credentials in Meta Muse's secure "
                    "password vault / 1Password instead, and only record a non-sensitive hint here. "
                    "Pass --allow-sensitive only if this is a harmless non-secret example."
                )

        similar = self.find_similar_active(title, content, entry_type=entry_type, exclude_id=supersedes)
        if similar and similar[0]["similarity"] >= 0.78 and not force and not supersedes:
            top = similar[0]
            if merge:
                updated = self.update(
                    top["id"],
                    title=title,
                    content=content,
                    tags=clean_tags if clean_tags else None,
                    importance=importance,
                    pinned=pinned if pinned else None,
                    allow_sensitive=allow_sensitive,
                    sync_native=sync_native,
                )
                return {
                    "action": "merged",
                    "entry": updated["entry"],
                    "similarity": top["similarity"],
                }
            return {
                "action": "duplicate_detected",
                "message": (
                    f"Highly similar active memory already exists ({top['id']}: {top['title']}, "
                    f"similarity={top['similarity']}). Use --merge to update it, --supersedes {top['id']} "
                    "to replace it with history, or --force to create a separate card."
                ),
                "similar": similar,
            }

        now = utc_now_iso()
        entry_id = generate_id(entry_type)
        entry: Dict[str, Any] = {
            "id": entry_id,
            "type": entry_type,
            "title": title,
            "tags": clean_tags,
            "importance": importance,
            "pinned": bool(pinned),
            "status": "active",
            "confidence": round(confidence, 3),
            "created_at": now,
            "updated_at": now,
            "last_accessed": now,
            "access_count": 0,
            "source": source,
            "supersedes": supersedes,
            "superseded_by": None,
            "content": content,
        }

        conn = self._connect()
        superseded_old: Optional[str] = None
        try:
            if supersedes:
                old_file = self.find_entry_file(supersedes)
                if not old_file:
                    raise FileNotFoundError(f"Cannot supersede unknown memory id '{supersedes}'")
                old_entry = parse_entry_markdown(old_file.read_text(encoding="utf-8"), fallback_path=old_file)
                old_entry["status"] = "superseded"
                old_entry["superseded_by"] = entry_id
                old_entry["updated_at"] = now
                self._write_entry(old_entry, conn=conn)
                superseded_old = supersedes

            path = self._write_entry(entry, conn=conn)
            conn.commit()
        finally:
            conn.close()

        self.render_core_summary()
        native_info = None
        if sync_native or pinned or importance >= 4:
            native_info = self.sync_native_memory()

        return {
            "action": "created",
            "id": entry_id,
            "path": str(path),
            "superseded": superseded_old,
            "potential_conflicts": [m for m in similar if m["id"] != supersedes],
            "native_sync": native_info,
            "entry": entry,
        }

    def get(self, entry_id: str, *, touch: bool = True) -> Dict[str, Any]:
        path = self.find_entry_file(entry_id)
        if not path:
            raise FileNotFoundError(f"Memory '{entry_id}' not found.")
        entry = parse_entry_markdown(path.read_text(encoding="utf-8"), fallback_path=path)
        if touch:
            entry["last_accessed"] = utc_now_iso()
            entry["access_count"] = int(entry.get("access_count", 0)) + 1
            self._write_entry(entry)
        entry["path"] = str(path)
        return entry

    def update(
        self,
        entry_id: str,
        *,
        title: Optional[str] = None,
        content: Optional[str] = None,
        append_content: Optional[str] = None,
        tags: Optional[Sequence[str]] = None,
        importance: Optional[int] = None,
        pinned: Optional[bool] = None,
        status: Optional[str] = None,
        allow_sensitive: bool = False,
        sync_native: bool = False,
    ) -> Dict[str, Any]:
        self._assert_persistent()
        path = self.find_entry_file(entry_id)
        if not path:
            raise FileNotFoundError(f"Memory '{entry_id}' not found.")
        entry = parse_entry_markdown(path.read_text(encoding="utf-8"), fallback_path=path)

        if title is not None and title.strip():
            entry["title"] = title.strip()
        if content is not None and content.strip():
            entry["content"] = content.strip()
        if append_content is not None and append_content.strip():
            entry["content"] = (entry["content"].rstrip() + "\n\n" + append_content.strip()).strip()
        if tags is not None:
            merged_tags = list(dict.fromkeys([t.strip() for t in tags if t and t.strip()]))
            entry["tags"] = merged_tags
        if importance is not None:
            entry["importance"] = max(1, min(5, int(importance)))
        if pinned is not None:
            entry["pinned"] = bool(pinned)
        if status is not None:
            status_clean = status.lower().strip()
            if status_clean not in VALID_STATUSES:
                raise ValueError(f"Invalid status '{status_clean}'.")
            entry["status"] = status_clean

        if not allow_sensitive:
            secret_hits = detect_secrets(f"{entry['title']}\n{entry['content']}")
            if secret_hits:
                raise PermissionError(
                    f"Blocked potential secret/password update (matched: {', '.join(secret_hits)})."
                )

        entry["updated_at"] = utc_now_iso()
        self._write_entry(entry)
        self.render_core_summary()
        native_info = self.sync_native_memory() if (sync_native or entry["pinned"] or entry["importance"] >= 4) else None
        return {"action": "updated", "entry": entry, "native_sync": native_info}

    def supersede(
        self,
        old_id: str,
        *,
        title: str,
        content: str,
        tags: Optional[Sequence[str]] = None,
        importance: Optional[int] = None,
        pinned: Optional[bool] = None,
        source: str = "user-chat",
        allow_sensitive: bool = False,
        sync_native: bool = True,
    ) -> Dict[str, Any]:
        old_file = self.find_entry_file(old_id)
        if not old_file:
            raise FileNotFoundError(f"Memory '{old_id}' not found.")
        old_entry = parse_entry_markdown(old_file.read_text(encoding="utf-8"), fallback_path=old_file)
        return self.add(
            entry_type=old_entry["type"],
            title=title or old_entry["title"],
            content=content,
            tags=tags if tags is not None else old_entry["tags"],
            importance=importance if importance is not None else old_entry["importance"],
            pinned=pinned if pinned is not None else old_entry["pinned"],
            source=source,
            supersedes=old_id,
            force=True,
            allow_sensitive=allow_sensitive,
            sync_native=sync_native,
        )

    def forget(self, entry_id: str, *, mode: str = "archive", sync_native: bool = True) -> Dict[str, Any]:
        self._assert_persistent()
        path = self.find_entry_file(entry_id)
        if not path:
            raise FileNotFoundError(f"Memory '{entry_id}' not found.")

        if mode == "archive":
            res = self.update(entry_id, status="archived", pinned=False, sync_native=sync_native)
            return {"action": "archived", "id": entry_id, "native_sync": res.get("native_sync")}
        if mode == "purge":
            path.unlink()
            conn = self._connect()
            try:
                conn.execute("DELETE FROM memories WHERE id = ?", (entry_id,))
                conn.execute("DELETE FROM memories_fts WHERE id = ?", (entry_id,))
                conn.commit()
            finally:
                conn.close()
            self.render_core_summary()
            native_info = self.sync_native_memory() if sync_native else None
            return {"action": "purged", "id": entry_id, "native_sync": native_info}
        raise ValueError("Invalid forget mode. Use 'archive' or 'purge'.")

    def list_entries(
        self,
        *,
        entry_type: Optional[str] = None,
        status: str = "active",
        tag: Optional[str] = None,
        pinned_only: bool = False,
        limit: int = 50,
    ) -> List[Dict[str, Any]]:
        if not self.db_path.exists():
            return []
        conn = self._connect()
        clauses: List[str] = []
        params: List[Any] = []
        if status and status != "all":
            clauses.append("status = ?")
            params.append(status)
        if entry_type:
            clauses.append("type = ?")
            params.append(entry_type)
        if pinned_only:
            clauses.append("pinned = 1")

        where = ("WHERE " + " AND ".join(clauses)) if clauses else ""
        sql = f"SELECT * FROM memories {where} ORDER BY pinned DESC, importance DESC, updated_at DESC LIMIT ?"
        params.append(limit * 3 if tag else limit)
        try:
            rows = conn.execute(sql, params).fetchall()
        finally:
            conn.close()

        items = [self._row_to_entry(r) for r in rows]
        if tag:
            tag_lower = tag.lower()
            items = [it for it in items if any(t.lower() == tag_lower for t in it["tags"])]
        return items[:limit]

    def search(
        self,
        query: str,
        *,
        entry_type: Optional[str] = None,
        tag: Optional[str] = None,
        status: str = "active",
        top: int = 8,
        touch: bool = True,
    ) -> List[Dict[str, Any]]:
        if not self.db_path.exists():
            return []
        q_terms = tokenize_for_query(query)
        if not q_terms:
            return self.list_entries(entry_type=entry_type, status=status, tag=tag, limit=top)

        # Escape quotes inside FTS5 tokens safely
        fts_expr = " OR ".join('"' + t.replace('"', '""') + '"' for t in q_terms)

        conn = self._connect()
        clauses = ["memories_fts MATCH ?"]
        params: List[Any] = [fts_expr]
        if status and status != "all":
            clauses.append("m.status = ?")
            params.append(status)
        if entry_type:
            clauses.append("m.type = ?")
            params.append(entry_type)

        sql = f"""
            SELECT m.*, bm25(memories_fts, 3.0, 2.0, 1.0) AS raw_bm25
            FROM memories_fts
            JOIN memories m ON m.id = memories_fts.id
            WHERE {' AND '.join(clauses)}
            LIMIT 80
        """
        try:
            rows = conn.execute(sql, params).fetchall()
        finally:
            conn.close()

        now = dt.datetime.now(dt.timezone.utc)
        q_set = set(q_terms)
        scored: List[Dict[str, Any]] = []

        for row in rows:
            entry = self._row_to_entry(row)
            if tag and not any(t.lower() == tag.lower() for t in entry["tags"]):
                continue

            doc_tokens = set(
                tokenize_text(
                    f"{entry['title']} {' '.join(entry['tags'])} {entry['content']}",
                    include_unigrams_for_cjk=True,
                )
            )
            matched = len(q_set & doc_tokens)
            coverage = matched / max(1, len(q_set))

            raw_bm25 = float(row["raw_bm25"]) if row["raw_bm25"] is not None else -1.0
            rel_score = 1.0 + math.log1p(max(0.0, -raw_bm25))

            imp_factor = 0.60 + 0.15 * entry["importance"]
            if entry["pinned"]:
                imp_factor *= 1.25

            half_life, floor_val = DECAY_PROFILE.get(entry["type"], (120.0, 0.5))
            if entry["pinned"]:
                half_life, floor_val = (365.0, 0.9)
            last_ref = max(parse_iso_utc(entry["updated_at"]), parse_iso_utc(entry["last_accessed"]))
            age_days = max(0.0, (now - last_ref).total_seconds() / 86400.0)
            recency = max(floor_val, math.pow(0.5, age_days / half_life))

            access_factor = 1.0 + 0.08 * math.log1p(entry["access_count"])
            final_score = rel_score * (0.45 + 0.55 * coverage) * imp_factor * recency * access_factor

            entry["score"] = round(final_score, 4)
            entry["coverage"] = round(coverage, 3)
            scored.append(entry)

        scored.sort(key=lambda item: item["score"], reverse=True)
        results = scored[:top]

        if touch and results:
            now_iso = utc_now_iso()
            conn = self._connect()
            try:
                for item in results:
                    p = self.find_entry_file(item["id"])
                    if p and p.exists():
                        fresh = parse_entry_markdown(p.read_text(encoding="utf-8"), fallback_path=p)
                        fresh["last_accessed"] = now_iso
                        fresh["access_count"] = int(fresh.get("access_count", 0)) + 1
                        self._write_entry(fresh, conn=conn)
                        item["access_count"] = fresh["access_count"]
                        item["last_accessed"] = now_iso
                conn.commit()
            finally:
                conn.close()

        return results

    def add_journal(self, note: str, *, allow_sensitive: bool = False) -> Dict[str, Any]:
        self._assert_persistent()
        note = note.strip()
        if not note:
            raise ValueError("Journal note cannot be empty.")
        if not allow_sensitive:
            hits = detect_secrets(note)
            if hits:
                raise PermissionError(
                    f"Blocked potential secret/password from journal (matched: {', '.join(hits)})."
                )
        self.journal_dir.mkdir(parents=True, exist_ok=True)
        now = dt.datetime.now(dt.timezone.utc)
        month_file = self.journal_dir / f"{now.strftime('%Y-%m')}.md"
        stamp = now.strftime("%Y-%m-%d %H:%M UTC")
        existing = month_file.read_text(encoding="utf-8") if month_file.exists() else f"# Memory Journal ({now.strftime('%Y-%m')})\n\n"
        updated = existing.rstrip() + f"\n- [{stamp}] {note}\n"
        atomic_write_text(month_file, updated)
        return {"file": str(month_file), "timestamp": stamp, "note": note}

    def read_recent_journal(self, lines: int = 20) -> Dict[str, Any]:
        if not self.journal_dir.exists():
            return {"files": [], "entries": []}
        files = sorted(self.journal_dir.glob("*.md"), reverse=True)
        collected: List[str] = []
        used_files: List[str] = []
        for f in files:
            used_files.append(str(f))
            raw_lines = [ln for ln in f.read_text(encoding="utf-8").splitlines() if ln.startswith("- ")]
            collected = raw_lines + collected
            if len(collected) >= lines:
                break
        return {"files": used_files, "entries": collected[-lines:]}

    def _select_core_entries(self, max_items: int = 18) -> List[Dict[str, Any]]:
        if not self.db_path.exists():
            return []
        conn = self._connect()
        try:
            rows = conn.execute(
                """
                SELECT * FROM memories
                WHERE status = 'active'
                  AND (pinned = 1 OR importance >= 4 OR type IN ('profile', 'preference'))
                ORDER BY pinned DESC, importance DESC, updated_at DESC
                LIMIT ?
                """,
                (max_items,),
            ).fetchall()
        finally:
            conn.close()
        return [self._row_to_entry(r) for r in rows]

    def render_core_summary(self, max_items: int = 18) -> Dict[str, Any]:
        items = self._select_core_entries(max_items=max_items)
        by_type: Dict[str, List[Dict[str, Any]]] = {}
        for it in items:
            by_type.setdefault(it["type"], []).append(it)

        lines = [
            "# L0 Core Long-Term Memory",
            "",
            f"- Updated: `{utc_now_iso()}`",
            f"- Vault: `{self.vault_dir}`",
            f"- Core highlights shown: {len(items)} (use `mem.py search \"<query>\"` for full recall)",
            "",
        ]
        if not items:
            lines.append("_No high-priority memories yet. Important profile facts, preferences, projects, and decisions will appear here automatically._")
            lines.append("")
        else:
            for t in ("profile", "preference", "project", "decision", "knowledge", "episode"):
                group = by_type.get(t)
                if not group:
                    continue
                lines.append(f"## {TYPE_LABELS[t]}")
                for it in group:
                    pin = " [PIN]" if it["pinned"] else ""
                    snippet = " ".join(it["content"].splitlines()).strip()
                    if len(snippet) > 140:
                        snippet = snippet[:137].rstrip() + "..."
                    lines.append(f"- **{it['title']}**{pin} (`{it['id']}`): {snippet}")
                lines.append("")

        text = "\n".join(lines).rstrip() + "\n"
        atomic_write_text(self.core_file, text)
        return {"file": str(self.core_file), "count": len(items), "lines": len(lines)}

    def sync_native_memory(self, max_items: int = 12) -> Dict[str, Any]:
        """
        Safely maintain a compact auto-synced index inside Meta Muse's native ~/MEMORY.md
        bounded by HTML comment markers. Content outside the markers is NEVER altered.
        """
        items = self._select_core_entries(max_items=max_items)
        block_lines = [
            NATIVE_START_MARKER,
            "## Memory Vault Index (Auto-Synced)",
            f"> Persistent vault: `{self.vault_dir}` | Last synced: `{utc_now_iso()}`",
            "> For detailed history, run `mem.py search \"<query>\"` instead of expanding this section.",
            "",
        ]
        if not items:
            block_lines.append("- _(Vault initialized; no high-priority entries synced yet.)_")
        else:
            for it in items:
                pin = " ★" if it["pinned"] else ""
                snippet = " ".join(it["content"].splitlines()).strip()
                if len(snippet) > 95:
                    snippet = snippet[:92].rstrip() + "..."
                block_lines.append(f"- [{it['type']}]{pin} **{it['title']}** (`{it['id']}`): {snippet}")
        block_lines.append(NATIVE_END_MARKER)
        block = "\n".join(block_lines)

        target = self.native_memory_file
        if target.exists():
            original = target.read_text(encoding="utf-8").replace("\r\n", "\n")
            start_idx = original.find(NATIVE_START_MARKER)
            end_idx = original.find(NATIVE_END_MARKER)
            if start_idx != -1 and end_idx != -1 and end_idx > start_idx:
                end_after = end_idx + len(NATIVE_END_MARKER)
                updated = original[:start_idx] + block + original[end_after:]
            else:
                sep = "\n\n" if original.strip() else ""
                updated = original.rstrip() + sep + block + "\n"
        else:
            updated = "# Memory\n\n" + block + "\n"

        atomic_write_text(target, updated)
        return {
            "synced": True,
            "file": str(target),
            "synced_items": len(items),
        }

    def unsync_native_memory(self) -> Dict[str, Any]:
        target = self.native_memory_file
        if not target.exists():
            return {"removed": False, "reason": "Native MEMORY.md does not exist."}
        original = target.read_text(encoding="utf-8").replace("\r\n", "\n")
        start_idx = original.find(NATIVE_START_MARKER)
        end_idx = original.find(NATIVE_END_MARKER)
        if start_idx == -1 or end_idx == -1 or end_idx <= start_idx:
            return {"removed": False, "reason": "No muse-memory-vault marker block found."}
        before = original[:start_idx].rstrip()
        after = original[end_idx + len(NATIVE_END_MARKER) :].lstrip()
        if before and after:
            cleaned = before + "\n\n" + after
        else:
            cleaned = (before or after)
        cleaned = cleaned.rstrip() + "\n" if cleaned.strip() else ""
        atomic_write_text(target, cleaned)
        return {"removed": True, "file": str(target)}

    def consolidate(
        self,
        *,
        stale_days: int = 90,
        apply_archive: bool = False,
        sync_native: bool = True,
    ) -> Dict[str, Any]:
        self._assert_persistent()
        now = dt.datetime.now(dt.timezone.utc)
        active = self.list_entries(status="active", limit=1000)

        stale_candidates: List[Dict[str, Any]] = []
        archived_ids: List[str] = []
        for it in active:
            if it["pinned"] or it["importance"] >= 3 or it["type"] in ("profile", "preference"):
                continue
            last_ref = max(parse_iso_utc(it["updated_at"]), parse_iso_utc(it["last_accessed"]))
            age_days = (now - last_ref).total_seconds() / 86400.0
            if age_days >= stale_days:
                stale_candidates.append(
                    {
                        "id": it["id"],
                        "type": it["type"],
                        "title": it["title"],
                        "age_days": round(age_days, 1),
                        "importance": it["importance"],
                    }
                )
                if apply_archive:
                    self.update(it["id"], status="archived", sync_native=False)
                    archived_ids.append(it["id"])

        # Detect duplicate/overlapping active pairs
        duplicate_pairs: List[Dict[str, Any]] = []
        n = len(active)
        for i in range(n):
            for j in range(i + 1, n):
                if active[i]["type"] != active[j]["type"]:
                    continue
                sim = dice_similarity(
                    f"{active[i]['title']}\n{active[i]['content']}",
                    f"{active[j]['title']}\n{active[j]['content']}",
                )
                if sim >= 0.62:
                    duplicate_pairs.append(
                        {
                            "a_id": active[i]["id"],
                            "a_title": active[i]["title"],
                            "b_id": active[j]["id"],
                            "b_title": active[j]["title"],
                            "similarity": round(sim, 3),
                        }
                    )
        duplicate_pairs.sort(key=lambda x: x["similarity"], reverse=True)

        core_info = self.render_core_summary()
        native_info = self.sync_native_memory() if sync_native else {"synced": False}
        recent_journal = self.read_recent_journal(lines=15)

        if self.meta_file.exists():
            meta = json.loads(self.meta_file.read_text(encoding="utf-8"))
        else:
            meta = {"schema_version": SCHEMA_VERSION, "created_at": utc_now_iso()}
        meta["last_consolidated_at"] = utc_now_iso()
        atomic_write_text(self.meta_file, json.dumps(meta, indent=2, ensure_ascii=False) + "\n")

        return {
            "active_reviewed": len(active),
            "stale_candidates": stale_candidates,
            "archived_ids": archived_ids,
            "duplicate_candidates": duplicate_pairs[:10],
            "recent_journal_count": len(recent_journal["entries"]),
            "core_summary": core_info,
            "native_sync": native_info,
        }

    def backup(self, output_path: Optional[Path] = None) -> Dict[str, Any]:
        self._assert_persistent()
        self.backups_dir.mkdir(parents=True, exist_ok=True)
        stamp = dt.datetime.now(dt.timezone.utc).strftime("%Y%m%d-%H%M%S")
        archive_path = (
            output_path.expanduser().resolve()
            if output_path is not None
            else self.backups_dir / f"vault-backup-{stamp}.tar.gz"
        )
        archive_path.parent.mkdir(parents=True, exist_ok=True)

        files_to_pack: List[Path] = []
        for sub in (self.entries_dir, self.journal_dir):
            if sub.exists():
                files_to_pack.extend(sorted(p for p in sub.rglob("*.md") if p.is_file()))
        for single in (self.core_file, self.meta_file):
            if single.exists():
                files_to_pack.append(single)

        checksums: Dict[str, str] = {}
        for f in files_to_pack:
            rel = f.relative_to(self.vault_dir).as_posix()
            checksums[rel] = hashlib.sha256(f.read_bytes()).hexdigest()

        manifest = {
            "schema_version": SCHEMA_VERSION,
            "created_at": utc_now_iso(),
            "file_count": len(checksums),
            "checksums": checksums,
        }
        manifest_bytes = (json.dumps(manifest, indent=2, ensure_ascii=False) + "\n").encode("utf-8")

        with tarfile.open(archive_path, "w:gz") as tar:
            info = tarfile.TarInfo(name="manifest.json")
            info.size = len(manifest_bytes)
            info.mtime = int(dt.datetime.now(dt.timezone.utc).timestamp())
            tar.addfile(info, io.BytesIO(manifest_bytes))
            for f in files_to_pack:
                rel = f.relative_to(self.vault_dir).as_posix()
                tar.add(f, arcname=rel)

        return {
            "archive": str(archive_path),
            "file_count": len(checksums),
            "size_bytes": archive_path.stat().st_size,
            "sha256": hashlib.sha256(archive_path.read_bytes()).hexdigest(),
        }

    def restore(
        self,
        archive_path: Path,
        *,
        strategy: str = "merge",
        sync_native: bool = True,
    ) -> Dict[str, Any]:
        self._assert_persistent()
        archive_path = archive_path.expanduser().resolve()
        if not archive_path.exists():
            raise FileNotFoundError(f"Backup archive not found: {archive_path}")
        if strategy not in ("merge", "replace"):
            raise ValueError("Strategy must be 'merge' or 'replace'.")

        with tempfile.TemporaryDirectory(prefix="muse_vault_restore_") as tmp_dir:
            tmp_root = Path(tmp_dir)
            with tarfile.open(archive_path, "r:gz") as tar:
                for member in tar.getmembers():
                    if not member.isfile():
                        continue
                    # Strict path traversal protection (Tar Slip defense)
                    member_path = Path(member.name)
                    if member_path.is_absolute() or ".." in member_path.parts:
                        raise ValueError(f"Unsafe path in archive: {member.name}")
                    dest = (tmp_root / member_path).resolve()
                    dest.relative_to(tmp_root.resolve())
                    dest.parent.mkdir(parents=True, exist_ok=True)
                    src = tar.extractfile(member)
                    if src is not None:
                        dest.write_bytes(src.read())

            manifest_file = tmp_root / "manifest.json"
            if not manifest_file.exists():
                raise ValueError("Invalid backup archive: missing manifest.json")
            manifest = json.loads(manifest_file.read_text(encoding="utf-8"))
            checksums: Dict[str, str] = manifest.get("checksums") or {}

            for rel, expected_hash in checksums.items():
                extracted = tmp_root / rel
                if not extracted.exists():
                    raise ValueError(f"Backup archive corrupted: missing '{rel}'")
                actual_hash = hashlib.sha256(extracted.read_bytes()).hexdigest()
                if actual_hash != expected_hash:
                    raise ValueError(
                        f"Checksum mismatch for '{rel}': expected {expected_hash[:12]}, got {actual_hash[:12]}"
                    )

            safety_backup = None
            if strategy == "replace":
                if self.entries_dir.exists() and any(self.entries_dir.rglob("*.md")):
                    safety_backup = self.backup()["archive"]
                if self.entries_dir.exists():
                    shutil.rmtree(self.entries_dir)
                if self.journal_dir.exists():
                    shutil.rmtree(self.journal_dir)

            self.vault_dir.mkdir(parents=True, exist_ok=True)
            for t in VALID_TYPES:
                (self.entries_dir / t).mkdir(parents=True, exist_ok=True)
            self.journal_dir.mkdir(parents=True, exist_ok=True)

            restored_files = 0
            skipped_older = 0
            for rel in checksums:
                src_file = tmp_root / rel
                dst_file = self.vault_dir / rel
                if strategy == "merge" and dst_file.exists() and rel.startswith("entries/") and rel.endswith(".md"):
                    cur_entry = parse_entry_markdown(dst_file.read_text(encoding="utf-8"), fallback_path=dst_file)
                    inc_entry = parse_entry_markdown(src_file.read_text(encoding="utf-8"), fallback_path=src_file)
                    if parse_iso_utc(cur_entry["updated_at"]) > parse_iso_utc(inc_entry["updated_at"]):
                        skipped_older += 1
                        continue
                dst_file.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(src_file, dst_file)
                restored_files += 1

        rebuilt = self.rebuild_index()
        core_info = self.render_core_summary()
        native_info = self.sync_native_memory() if sync_native else {"synced": False}

        return {
            "strategy": strategy,
            "verified_files": len(checksums),
            "restored_files": restored_files,
            "skipped_older": skipped_older,
            "safety_backup": safety_backup,
            "indexed_entries": rebuilt["indexed"],
            "core_lines": core_info["lines"],
            "native_sync": native_info,
        }

    def stats(self) -> Dict[str, Any]:
        if not self.db_path.exists():
            return {"initialized": False, "vault_dir": str(self.vault_dir)}
        conn = self._connect()
        try:
            by_status = {
                row["status"]: row["cnt"]
                for row in conn.execute("SELECT status, COUNT(*) AS cnt FROM memories GROUP BY status").fetchall()
            }
            by_type = {
                row["type"]: row["cnt"]
                for row in conn.execute(
                    "SELECT type, COUNT(*) AS cnt FROM memories WHERE status='active' GROUP BY type"
                ).fetchall()
            }
            pinned_count = conn.execute(
                "SELECT COUNT(*) FROM memories WHERE status='active' AND pinned=1"
            ).fetchone()[0]
        finally:
            conn.close()

        meta = json.loads(self.meta_file.read_text(encoding="utf-8")) if self.meta_file.exists() else {}
        backups = sorted(self.backups_dir.glob("*.tar.gz")) if self.backups_dir.exists() else []
        disk_bytes = sum(p.stat().st_size for p in self.vault_dir.rglob("*") if p.is_file())

        return {
            "initialized": True,
            "vault_dir": str(self.vault_dir),
            "by_status": by_status,
            "active_by_type": by_type,
            "pinned_active": pinned_count,
            "backup_count": len(backups),
            "latest_backup": str(backups[-1]) if backups else None,
            "last_consolidated_at": meta.get("last_consolidated_at"),
            "disk_bytes": disk_bytes,
        }

    def doctor(self) -> Dict[str, Any]:
        checks: List[Dict[str, Any]] = []
        ok = True

        ephemeral, reason = is_ephemeral_path(self.vault_dir)
        checks.append(
            {
                "name": "persistent_storage_path",
                "status": "fail" if ephemeral else "pass",
                "detail": reason if ephemeral else f"Persistent path OK: {self.vault_dir}",
            }
        )
        if ephemeral:
            ok = False

        # SQLite FTS5 capability check
        try:
            mem_conn = sqlite3.connect(":memory:")
            mem_conn.execute("CREATE VIRTUAL TABLE _t USING fts5(x)")
            mem_conn.close()
            checks.append({"name": "sqlite_fts5", "status": "pass", "detail": f"SQLite {sqlite3.sqlite_version} FTS5 available"})
        except Exception as exc:
            ok = False
            checks.append({"name": "sqlite_fts5", "status": "fail", "detail": str(exc)})

        # Markdown vs SQLite consistency
        md_count = len(list(self.entries_dir.rglob("*.md"))) if self.entries_dir.exists() else 0
        db_count = 0
        if self.db_path.exists():
            conn = self._connect()
            try:
                db_count = conn.execute("SELECT COUNT(*) FROM memories").fetchone()[0]
            finally:
                conn.close()
        in_sync = md_count == db_count
        checks.append(
            {
                "name": "index_sync",
                "status": "pass" if in_sync else "warn",
                "detail": f"Markdown cards={md_count}, SQLite indexed={db_count}"
                + ("" if in_sync else " (run 'mem.py rebuild' to resync)"),
            }
        )

        # Native MEMORY.md marker check
        if self.native_memory_file.exists():
            raw = self.native_memory_file.read_text(encoding="utf-8")
            has_start = NATIVE_START_MARKER in raw
            has_end = NATIVE_END_MARKER in raw
            if has_start and has_end:
                detail = f"Synced marker block healthy in {self.native_memory_file}"
                st = "pass"
            elif has_start or has_end:
                detail = f"Broken marker block in {self.native_memory_file}; run 'mem.py consolidate' to repair"
                st = "warn"
            else:
                detail = f"{self.native_memory_file} exists (not yet synced; run 'mem.py consolidate' to link)"
                st = "info"
        else:
            detail = f"{self.native_memory_file} not found yet (will be created on sync)"
            st = "info"
        checks.append({"name": "native_memory_sync", "status": st, "detail": detail})

        return {"healthy": ok, "vault_dir": str(self.vault_dir), "checks": checks}


# ---------------------------------------------------------------------------
# Pretty output formatters & CLI
# ---------------------------------------------------------------------------


def _read_content_arg(raw: str) -> str:
    if raw == "-":
        return sys.stdin.read()
    return raw


def _print_result(data: Any, as_json: bool) -> None:
    if as_json:
        print(json.dumps(data, indent=2, ensure_ascii=False))
        return
    if isinstance(data, list):
        if not data:
            print("(no matching memories)")
            return
        for item in data:
            pin = " [PIN]" if item.get("pinned") else ""
            score = f" | score={item['score']}" if "score" in item else ""
            tags = f" | tags={','.join(item['tags'])}" if item.get("tags") else ""
            print(f"- [{item['type']}]{pin} {item['title']} (`{item['id']}` | imp={item['importance']}{score}{tags})")
            snippet = " ".join(str(item.get("content", "")).splitlines()).strip()
            if len(snippet) > 180:
                snippet = snippet[:177].rstrip() + "..."
            print(f"    {snippet}")
        return
    print(json.dumps(data, indent=2, ensure_ascii=False))


def build_parser() -> argparse.ArgumentParser:
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("--json", dest="json", action="store_true", default=argparse.SUPPRESS, help="Output structured JSON")

    parser = argparse.ArgumentParser(
        prog="mem.py",
        description="muse-memory-vault: Persistent long-term memory CLI for Meta Muse.",
    )
    parser.add_argument("--vault-dir", type=Path, default=None, help="Override vault directory (default: ~/memory-vault)")
    parser.add_argument(
        "--native-memory", type=Path, default=None, help="Override Meta Muse native MEMORY.md path (default: ~/MEMORY.md)"
    )
    parser.add_argument(
        "--allow-ephemeral",
        action="store_true",
        help="Allow storing vault in a temporary directory (for testing only)",
    )
    parser.add_argument("--json", dest="json", action="store_true", default=False, help="Output structured JSON")

    sub = parser.add_subparsers(dest="command", required=True)

    p_init = sub.add_parser("init", parents=[common], help="Initialize persistent memory vault")
    p_init.add_argument("--no-sync-native", action="store_true", help="Do not sync index block into ~/MEMORY.md")

    p_add = sub.add_parser("add", parents=[common], help="Store a new long-term memory card")
    p_add.add_argument("--type", required=True, choices=VALID_TYPES)
    p_add.add_argument("--title", required=True)
    p_add.add_argument("--content", required=True, help="Memory content, or '-' to read from stdin")
    p_add.add_argument("--tags", default="", help="Comma-separated tags")
    p_add.add_argument("--importance", type=int, default=3, choices=[1, 2, 3, 4, 5])
    p_add.add_argument("--pin", action="store_true", help="Pin to L0 core summary and native MEMORY.md")
    p_add.add_argument("--confidence", type=float, default=0.9)
    p_add.add_argument("--source", default="user-chat")
    p_add.add_argument("--supersedes", default=None, help="Old memory ID replaced by this memory")
    p_add.add_argument("--merge", action="store_true", help="Merge into duplicate if similarity >= 0.78")
    p_add.add_argument("--force", action="store_true", help="Create new card even if similar card exists")
    p_add.add_argument("--allow-sensitive", action="store_true", help="Bypass secret-pattern guard (use carefully)")
    p_add.add_argument("--sync-native", action="store_true", help="Force immediate sync to ~/MEMORY.md")

    p_search = sub.add_parser("search", parents=[common], help="Hybrid CJK+Latin ranked search across memories")
    p_search.add_argument("query", help="Search keywords or natural-language phrase")
    p_search.add_argument("--type", choices=VALID_TYPES, default=None)
    p_search.add_argument("--tag", default=None)
    p_search.add_argument("--status", choices=(*VALID_STATUSES, "all"), default="active")
    p_search.add_argument("--top", type=int, default=8)
    p_search.add_argument("--no-touch", action="store_true", help="Do not increment access_count")

    p_get = sub.add_parser("get", parents=[common], help="Read full details of one memory card by ID")
    p_get.add_argument("id")
    p_get.add_argument("--no-touch", action="store_true")

    p_list = sub.add_parser("list", parents=[common], help="List memory cards")
    p_list.add_argument("--type", choices=VALID_TYPES, default=None)
    p_list.add_argument("--status", choices=(*VALID_STATUSES, "all"), default="active")
    p_list.add_argument("--tag", default=None)
    p_list.add_argument("--pinned", action="store_true")
    p_list.add_argument("--limit", type=int, default=30)

    p_upd = sub.add_parser("update", parents=[common], help="Update an existing memory card in place")
    p_upd.add_argument("id")
    p_upd.add_argument("--title", default=None)
    p_upd.add_argument("--content", default=None)
    p_upd.add_argument("--append", default=None, help="Append text to existing content")
    p_upd.add_argument("--tags", default=None, help="Replace tags (comma-separated)")
    p_upd.add_argument("--importance", type=int, choices=[1, 2, 3, 4, 5], default=None)
    p_upd.add_argument("--pin", dest="pinned", action="store_true", default=None)
    p_upd.add_argument("--unpin", dest="pinned", action="store_false")
    p_upd.add_argument("--status", choices=VALID_STATUSES, default=None)
    p_upd.add_argument("--allow-sensitive", action="store_true")
    p_upd.add_argument("--sync-native", action="store_true")

    p_sup = sub.add_parser("supersede", parents=[common], help="Replace an outdated memory while preserving audit history")
    p_sup.add_argument("old_id")
    p_sup.add_argument("--title", default="")
    p_sup.add_argument("--content", required=True)
    p_sup.add_argument("--tags", default=None)
    p_sup.add_argument("--importance", type=int, choices=[1, 2, 3, 4, 5], default=None)
    p_sup.add_argument("--pin", dest="pinned", action="store_true", default=None)
    p_sup.add_argument("--unpin", dest="pinned", action="store_false")
    p_sup.add_argument("--source", default="user-chat")
    p_sup.add_argument("--allow-sensitive", action="store_true")

    p_forget = sub.add_parser("forget", parents=[common], help="Archive or permanently purge a memory")
    p_forget.add_argument("id")
    p_forget.add_argument("--mode", choices=("archive", "purge"), default="archive")
    p_forget.add_argument("--no-sync-native", action="store_true")

    p_journal = sub.add_parser("journal", parents=[common], help="Append or read lightweight monthly event journal")
    p_journal.add_argument("note", nargs="?", default=None, help="Event note to append (omit to read recent entries)")
    p_journal.add_argument("--lines", type=int, default=20, help="Lines to show when reading journal")
    p_journal.add_argument("--allow-sensitive", action="store_true")

    p_cons = sub.add_parser("consolidate", parents=[common], help="Refresh L0_CORE.md, sync ~/MEMORY.md, find duplicates & stale memories")
    p_cons.add_argument("--stale-days", type=int, default=90)
    p_cons.add_argument("--apply-archive", action="store_true", help="Automatically archive stale low-importance memories")
    p_cons.add_argument("--no-sync-native", action="store_true")

    p_bak = sub.add_parser("backup", parents=[common], help="Create a SHA-256 verified .tar.gz snapshot of all Markdown memories")
    p_bak.add_argument("--out", type=Path, default=None, help="Custom output .tar.gz file path")

    p_res = sub.add_parser("restore", parents=[common], help="Verify and restore memories from a .tar.gz snapshot")
    p_res.add_argument("archive", type=Path)
    p_res.add_argument("--strategy", choices=("merge", "replace"), default="merge")
    p_res.add_argument("--no-sync-native", action="store_true")

    sub.add_parser("unsync-native", parents=[common], help="Cleanly remove the auto-synced block from ~/MEMORY.md")
    sub.add_parser("rebuild", parents=[common], help="Rebuild SQLite FTS5 index from Markdown cards")
    sub.add_parser("stats", parents=[common], help="Show vault statistics")
    sub.add_parser("doctor", parents=[common], help="Check persistence path, SQLite FTS5, index sync, and native MEMORY.md")

    return parser


def main(argv: Optional[Sequence[str]] = None) -> int:
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            try:
                stream.reconfigure(encoding="utf-8", errors="replace")
            except Exception:
                pass
    parser = build_parser()
    args = parser.parse_args(argv)

    vault = MemoryVault(
        vault_dir=args.vault_dir or default_vault_dir(),
        native_memory_file=args.native_memory or default_native_memory_file(),
        allow_ephemeral=args.allow_ephemeral,
    )

    try:
        cmd = args.command
        if cmd == "init":
            result = vault.init(sync_native=not args.no_sync_native)
        elif cmd == "add":
            tags = [t.strip() for t in args.tags.split(",") if t.strip()]
            result = vault.add(
                entry_type=args.type,
                title=args.title,
                content=_read_content_arg(args.content),
                tags=tags,
                importance=args.importance,
                pinned=args.pin,
                confidence=args.confidence,
                source=args.source,
                supersedes=args.supersedes,
                merge=args.merge,
                force=args.force,
                allow_sensitive=args.allow_sensitive,
                sync_native=args.sync_native,
            )
        elif cmd == "search":
            result = vault.search(
                args.query,
                entry_type=args.type,
                tag=args.tag,
                status=args.status,
                top=args.top,
                touch=not args.no_touch,
            )
        elif cmd == "get":
            result = vault.get(args.id, touch=not args.no_touch)
        elif cmd == "list":
            result = vault.list_entries(
                entry_type=args.type,
                status=args.status,
                tag=args.tag,
                pinned_only=args.pinned,
                limit=args.limit,
            )
        elif cmd == "update":
            tags = [t.strip() for t in args.tags.split(",") if t.strip()] if args.tags is not None else None
            result = vault.update(
                args.id,
                title=args.title,
                content=_read_content_arg(args.content) if args.content is not None else None,
                append_content=_read_content_arg(args.append) if args.append is not None else None,
                tags=tags,
                importance=args.importance,
                pinned=args.pinned,
                status=args.status,
                allow_sensitive=args.allow_sensitive,
                sync_native=args.sync_native,
            )
        elif cmd == "supersede":
            tags = [t.strip() for t in args.tags.split(",") if t.strip()] if args.tags is not None else None
            result = vault.supersede(
                args.old_id,
                title=args.title,
                content=_read_content_arg(args.content),
                tags=tags,
                importance=args.importance,
                pinned=args.pinned,
                source=args.source,
                allow_sensitive=args.allow_sensitive,
            )
        elif cmd == "forget":
            result = vault.forget(args.id, mode=args.mode, sync_native=not args.no_sync_native)
        elif cmd == "journal":
            if args.note is None:
                result = vault.read_recent_journal(lines=args.lines)
            else:
                result = vault.add_journal(_read_content_arg(args.note), allow_sensitive=args.allow_sensitive)
        elif cmd == "consolidate":
            result = vault.consolidate(
                stale_days=args.stale_days,
                apply_archive=args.apply_archive,
                sync_native=not args.no_sync_native,
            )
        elif cmd == "backup":
            result = vault.backup(output_path=args.out)
        elif cmd == "restore":
            result = vault.restore(args.archive, strategy=args.strategy, sync_native=not args.no_sync_native)
        elif cmd == "unsync-native":
            result = vault.unsync_native_memory()
        elif cmd == "rebuild":
            result = vault.rebuild_index()
        elif cmd == "stats":
            result = vault.stats()
        elif cmd == "doctor":
            result = vault.doctor()
        else:
            parser.error(f"Unknown command: {cmd}")
            return 2

        _print_result(result, as_json=args.json)
        return 0
    except Exception as exc:
        err = {"error": type(exc).__name__, "message": str(exc)}
        if args.json:
            print(json.dumps(err, indent=2, ensure_ascii=False), file=sys.stderr)
        else:
            print(f"Error ({type(exc).__name__}): {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
