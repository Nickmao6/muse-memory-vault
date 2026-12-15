#!/usr/bin/env python3
"""Comprehensive test suite for muse-memory-vault (scripts/mem.py)."""

from __future__ import annotations

import io
import json
import os
import subprocess
import sys
import tarfile
import tempfile
import unittest
from pathlib import Path

ROOT_DIR = Path(__file__).resolve().parent.parent
SCRIPTS_DIR = ROOT_DIR / "scripts"
sys.path.insert(0, str(SCRIPTS_DIR))

import mem  # noqa: E402


class TestMuseMemoryVault(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory(prefix="muse_mem_test_")
        self.base = Path(self.tmp.name)
        self.vault_dir = self.base / "vault"
        self.native_file = self.base / "MEMORY.md"
        self.vault = mem.MemoryVault(
            vault_dir=self.vault_dir,
            native_memory_file=self.native_file,
            allow_ephemeral=True,
        )
        self.vault.init(sync_native=True)

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def test_ephemeral_path_guard(self) -> None:
        guarded = mem.MemoryVault(
            vault_dir=self.base / "blocked_vault",
            native_memory_file=self.native_file,
            allow_ephemeral=False,
        )
        with self.assertRaises(RuntimeError):
            guarded.init()
        report = guarded.doctor()
        self.assertFalse(report["healthy"])
        path_check = next(c for c in report["checks"] if c["name"] == "persistent_storage_path")
        self.assertEqual(path_check["status"], "fail")

    def test_mixed_cjk_and_latin_search(self) -> None:
        self.vault.add(
            entry_type="preference",
            title="沟通与界面偏好",
            content="平时喜欢深色主题界面，回复尽量用简洁直接的中文，给出可执行命令。",
            tags=["style", "中文", "主题"],
            importance=5,
            pinned=True,
        )
        self.vault.add(
            entry_type="project",
            title="西门子博途自动化项目 TIA-Portal-MCP",
            content="正在开发一个开源 MCP 服务，通过 Openness 自动创建项目并导入 SCL/LAD 代码。",
            tags=["tia-portal", "mcp", "automation"],
            importance=4,
        )
        self.vault.add(
            entry_type="knowledge",
            title="SQLite 中文分词踩坑记录",
            content="默认 unicode61 分词器对连续中文不切词，需要做二元切分 bigram 才能准确检索。",
            tags=["sqlite", "fts5", "中文检索"],
            importance=3,
        )

        # Pure Chinese phrase search
        r1 = self.vault.search("深色主题 简洁中文")
        self.assertTrue(len(r1) >= 1)
        self.assertEqual(r1[0]["title"], "沟通与界面偏好")

        # Pure English identifier search
        r2 = self.vault.search("TIA-Portal Openness")
        self.assertTrue(len(r2) >= 1)
        self.assertEqual(r2[0]["type"], "project")

        # Mixed Chinese + English search
        r3 = self.vault.search("SQLite 中文分词")
        self.assertTrue(len(r3) >= 1)
        self.assertEqual(r3[0]["title"], "SQLite 中文分词踩坑记录")

        # Verify access_count incremented on recall
        fetched = self.vault.get(r1[0]["id"], touch=False)
        self.assertGreaterEqual(fetched["access_count"], 1)

    def test_duplicate_detection_and_merge(self) -> None:
        first = self.vault.add(
            entry_type="preference",
            title="代码缩进偏好",
            content="Python 项目统一使用 4 空格缩进并优先用标准库。",
            tags=["python"],
            importance=4,
        )
        self.assertEqual(first["action"], "created")

        dup = self.vault.add(
            entry_type="preference",
            title="代码缩进偏好",
            content="Python 项目统一使用 4 空格缩进，尽量优先用标准库。",
            tags=["python", "style"],
            importance=4,
        )
        self.assertEqual(dup["action"], "duplicate_detected")

        merged = self.vault.add(
            entry_type="preference",
            title="代码缩进偏好",
            content="Python 项目统一使用 4 空格缩进，尽量优先用标准库并带类型注解。",
            tags=["python", "style", "typing"],
            importance=4,
            merge=True,
        )
        self.assertEqual(merged["action"], "merged")
        self.assertEqual(merged["entry"]["id"], first["id"])
        self.assertIn("typing", merged["entry"]["tags"])

    def test_supersede_preserves_history_without_polluting_active_search(self) -> None:
        old = self.vault.add(
            entry_type="preference",
            title="主力后端开发语言",
            content="目前日常主力使用 Go 语言写所有后端服务。",
            tags=["backend", "language"],
            importance=4,
        )
        new = self.vault.supersede(
            old["id"],
            title="主力后端开发语言（已切换）",
            content="现在主力切换为 Python 3 结合 FastAPI 写后端服务，不再优先用 Go。",
        )
        self.assertEqual(new["action"], "created")
        self.assertEqual(new["superseded"], old["id"])

        old_card = self.vault.get(old["id"], touch=False)
        self.assertEqual(old_card["status"], "superseded")
        self.assertEqual(old_card["superseded_by"], new["id"])

        active_hits = self.vault.search("主力后端开发语言")
        ids = [h["id"] for h in active_hits]
        self.assertIn(new["id"], ids)
        self.assertNotIn(old["id"], ids)

        all_hits = self.vault.search("主力后端开发语言", status="all")
        self.assertIn(old["id"], [h["id"] for h in all_hits])

    def test_native_memory_non_destructive_sync_and_unsync(self) -> None:
        original_native = (
            "# Native Meta Muse Memory\n\n"
            "## Facts\n"
            "- User prefers UTC+8 timezone.\n\n"
            "## Commitments\n"
            "- Finish weekly summary every Friday.\n"
        )
        self.native_file.write_text(original_native, encoding="utf-8")

        self.vault.add(
            entry_type="profile",
            title="GitHub 账号",
            content="用户的常用 GitHub 账号是 Nickmao6。",
            importance=5,
            pinned=True,
            sync_native=True,
        )

        synced_text = self.native_file.read_text(encoding="utf-8")
        self.assertIn("- User prefers UTC+8 timezone.", synced_text)
        self.assertIn("- Finish weekly summary every Friday.", synced_text)
        self.assertIn(mem.NATIVE_START_MARKER, synced_text)
        self.assertIn(mem.NATIVE_END_MARKER, synced_text)
        self.assertIn("Nickmao6", synced_text)

        # Re-sync must replace in place, not duplicate marker blocks
        self.vault.sync_native_memory()
        synced_again = self.native_file.read_text(encoding="utf-8")
        self.assertEqual(synced_again.count(mem.NATIVE_START_MARKER), 1)
        self.assertEqual(synced_again.count(mem.NATIVE_END_MARKER), 1)

        # Unsync must remove only the marker block and leave native content intact
        unsync_res = self.vault.unsync_native_memory()
        self.assertTrue(unsync_res["removed"])
        cleaned = self.native_file.read_text(encoding="utf-8")
        self.assertNotIn(mem.NATIVE_START_MARKER, cleaned)
        self.assertIn("- User prefers UTC+8 timezone.", cleaned)
        self.assertIn("- Finish weekly summary every Friday.", cleaned)

    def test_secret_guard_blocks_credentials_but_allows_safe_hints(self) -> None:
        with self.assertRaises(PermissionError):
            self.vault.add(
                entry_type="knowledge",
                title="OpenAI Key",
                content="My key is sk-proj-abcdefghijklmnopqrstuvwxyz123456",
            )
        with self.assertRaises(PermissionError):
            self.vault.add(
                entry_type="knowledge",
                title="登录凭据",
                content="公司内网登录密码: SuperSecret999",
            )

        # Non-sensitive password vault pointer should pass cleanly
        safe = self.vault.add(
            entry_type="knowledge",
            title="公司门户登录提示",
            content="登录公司门户时，请通过 Meta Muse 的 1Password 连接器选用名为 WorkPortal 的条目。",
            tags=["login-hint"],
            importance=3,
        )
        self.assertEqual(safe["action"], "created")

    def test_forget_archive_and_purge(self) -> None:
        c1 = self.vault.add(
            entry_type="episode",
            title="临时测试事件A",
            content="这是一条将被归档的测试事件。",
            importance=3,
        )
        c2 = self.vault.add(
            entry_type="profile",
            title="临时测试画像B",
            content="这是一条将被彻底删除的敏感测试记录。",
            importance=5,
            pinned=True,
        )

        self.vault.forget(c1["id"], mode="archive")
        self.assertEqual(self.vault.get(c1["id"], touch=False)["status"], "archived")
        active_ids = [h["id"] for h in self.vault.search("临时测试事件A")]
        self.assertNotIn(c1["id"], active_ids)
        all_ids = [h["id"] for h in self.vault.search("临时测试事件A", status="all")]
        self.assertIn(c1["id"], all_ids)

        self.vault.forget(c2["id"], mode="purge")
        self.assertIsNone(self.vault.find_entry_file(c2["id"]))
        self.assertNotIn("临时测试画像B", self.native_file.read_text(encoding="utf-8"))

    def test_consolidate_archives_only_stale_low_priority_non_profile(self) -> None:
        old_episode = self.vault.add(
            entry_type="episode",
            title="去年一次普通会议",
            content="讨论了某个临时排期细节。",
            importance=2,
        )
        old_pref = self.vault.add(
            entry_type="preference",
            title="长期饮食习惯",
            content="不吃香菜，喜欢清淡口味。",
            importance=2,
        )
        # Backdate both cards by 150 days
        old_ts = "2026-01-01T00:00:00Z"
        for cid in (old_episode["id"], old_pref["id"]):
            p = self.vault.find_entry_file(cid)
            assert p is not None
            entry = mem.parse_entry_markdown(p.read_text(encoding="utf-8"), fallback_path=p)
            entry["created_at"] = old_ts
            entry["updated_at"] = old_ts
            entry["last_accessed"] = old_ts
            self.vault._write_entry(entry)

        self.vault.add_journal("完成了长期记忆引擎核心测试编写")

        report = self.vault.consolidate(stale_days=90, apply_archive=True, sync_native=True)
        self.assertIn(old_episode["id"], report["archived_ids"])
        self.assertNotIn(old_pref["id"], report["archived_ids"])
        self.assertEqual(report["recent_journal_count"], 1)

    def test_backup_restore_and_integrity_checks(self) -> None:
        added = self.vault.add(
            entry_type="decision",
            title="采用双轨存储架构",
            content="使用 Markdown 作为唯一真源，SQLite FTS5 作为可重建检索引擎。",
            tags=["architecture"],
            importance=5,
            pinned=True,
        )
        self.vault.add_journal("启动 muse-memory-vault 仓库发布准备")

        bak = self.vault.backup()
        archive_path = Path(bak["archive"])
        self.assertTrue(archive_path.exists())
        self.assertGreaterEqual(bak["file_count"], 3)

        # Restore into a brand-new vault directory (simulating VM Factory Reset recovery)
        recovered_dir = self.base / "recovered_vault"
        recovered_native = self.base / "RECOVERED_MEMORY.md"
        recovered = mem.MemoryVault(
            vault_dir=recovered_dir,
            native_memory_file=recovered_native,
            allow_ephemeral=True,
        )
        res = recovered.restore(archive_path, strategy="merge", sync_native=True)
        self.assertEqual(res["indexed_entries"], 1)

        hits = recovered.search("双轨存储架构")
        self.assertEqual(len(hits), 1)
        self.assertEqual(hits[0]["id"], added["id"])
        self.assertIn("采用双轨存储架构", recovered_native.read_text(encoding="utf-8"))

        # Tampered archive checksum must be rejected
        tampered = self.base / "tampered.tar.gz"
        with tarfile.open(archive_path, "r:gz") as src_tar, tarfile.open(tampered, "w:gz") as dst_tar:
            for member in src_tar.getmembers():
                raw = src_tar.extractfile(member).read()
                if member.name.endswith(".md") and "entries/" in member.name:
                    raw += b"\nTAMPERED\n"
                info = tarfile.TarInfo(name=member.name)
                info.size = len(raw)
                dst_tar.addfile(info, io.BytesIO(raw))

        with self.assertRaises(ValueError):
            recovered.restore(tampered, strategy="replace")

        # Tar Slip path traversal archive must be rejected
        evil = self.base / "evil.tar.gz"
        with tarfile.open(evil, "w:gz") as tar:
            payload = b"evil"
            info = tarfile.TarInfo(name="../escape.txt")
            info.size = len(payload)
            tar.addfile(info, io.BytesIO(payload))
        with self.assertRaises(ValueError):
            recovered.restore(evil)

    def test_index_rebuild_and_cli_end_to_end(self) -> None:
        cmd_base = [
            sys.executable,
            str(SCRIPTS_DIR / "mem.py"),
            "--vault-dir",
            str(self.vault_dir),
            "--native-memory",
            str(self.native_file),
            "--allow-ephemeral",
            "--json",
        ]
        p_add = subprocess.run(
            cmd_base
            + [
                "add",
                "--type",
                "project",
                "--title",
                "CLI 端到端测试项目",
                "--content",
                "验证命令行接口、JSON 输出以及删除 SQLite 后的无损重建。",
                "--tags",
                "cli,e2e",
                "--importance",
                "4",
            ],
            capture_output=True,
            text=True,
            encoding="utf-8",
            check=True,
        )
        added = json.loads(p_add.stdout)
        self.assertEqual(added["action"], "created")

        # Delete SQLite index file completely and rebuild from Markdown cards
        os.unlink(self.vault.db_path)
        p_rebuild = subprocess.run(cmd_base + ["rebuild"], capture_output=True, text=True, encoding="utf-8", check=True)
        rebuilt = json.loads(p_rebuild.stdout)
        self.assertEqual(rebuilt["indexed"], 1)

        p_search = subprocess.run(
            cmd_base + ["search", "无损重建"], capture_output=True, text=True, encoding="utf-8", check=True
        )
        hits = json.loads(p_search.stdout)
        self.assertEqual(len(hits), 1)
        self.assertEqual(hits[0]["id"], added["id"])

        p_stats = subprocess.run(cmd_base + ["stats"], capture_output=True, text=True, encoding="utf-8", check=True)
        stats = json.loads(p_stats.stdout)
        self.assertEqual(stats["by_status"]["active"], 1)


if __name__ == "__main__":
    unittest.main(verbosity=2)
