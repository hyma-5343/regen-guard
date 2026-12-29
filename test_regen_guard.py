from contextlib import redirect_stdout
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

import regen_guard as guard


def document(value=b"count: 1\n", intro=b"Editorial introduction.\n", newline=b"\n"):
    return (intro + b"<!-- regen-guard:begin stats -->\n" + value
            + b"<!-- regen-guard:end stats -->\n" + b"Handwritten ending.\n").replace(b"\n", newline)


class WorkflowTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name) / "project"
        self.proposal = Path(self.temporary.name) / "proposal"
        self.root.mkdir()
        self.proposal.mkdir()
        self.policy = {"version": 1, "files": [
            {"path": "README.md", "blocks": ["stats"]},
            {"path": "asset.bin", "mode": "file"},
        ]}
        self.write_policy()
        for directory in (self.root, self.proposal):
            (directory / "README.md").write_bytes(document())
            (directory / "asset.bin").write_bytes(b"\x00\xffOriginal binary\x80")
        guard.execute("init", self.root)

    def write_policy(self):
        (self.root / guard.CONFIG).write_bytes(guard.encode_json(self.policy))

    def readme(self, data, directory=None):
        (directory or self.root).joinpath("README.md").write_bytes(data)

    def execute(self, command):
        return guard.execute(command, self.root, self.proposal)

    def snapshot(self):
        return {name: (self.root / name).read_bytes() for name in ("README.md", "asset.bin", guard.STATE)}

    def test_updates_only_declared_block_and_preserves_local_editorial_bytes(self):
        local = document(intro="手写标题与使用说明。\n".encode())
        self.readme(local)
        self.readme(document(b"count: 2\n", b"GENERATOR REWROTE THIS.\n"), self.proposal)
        result = self.execute("apply")
        self.assertEqual(result["status"], "applied")
        self.assertEqual((self.root / "README.md").read_bytes(), local.replace(b"count: 1", b"count: 2"))

    def test_check_is_read_only_and_allows_safe_updates(self):
        self.readme(document(b"count: 2\n"), self.proposal)
        before = self.snapshot()
        result = self.execute("check")
        self.assertEqual((result["status"], result["updates"]), ("safe", 1))
        self.assertEqual(self.snapshot(), before)

    def test_conflicting_block_blocks_all_files(self):
        self.readme(document(b"local override\n"))
        self.readme(document(b"generated update\n"), self.proposal)
        (self.proposal / "asset.bin").write_bytes(b"new image")
        before = self.snapshot()
        self.assertEqual(self.execute("apply")["status"], "conflict")
        self.assertEqual(self.snapshot(), before)

    def test_manually_changed_asset_conflicts_with_new_generated_asset(self):
        (self.root / "asset.bin").write_bytes(b"manually compressed")
        (self.proposal / "asset.bin").write_bytes(b"new generated image")
        before = self.snapshot()
        self.assertEqual(self.execute("apply")["status"], "conflict")
        self.assertEqual(self.snapshot(), before)

    def test_locally_edited_asset_is_preserved_when_generator_is_unchanged(self):
        (self.root / "asset.bin").write_bytes(b"manually compressed")
        self.readme(document(b"count: 2\n"), self.proposal)
        result = self.execute("apply")
        self.assertEqual(result["units"][1]["status"], "preserved")
        self.assertEqual((self.root / "asset.bin").read_bytes(), b"manually compressed")
        (self.proposal / "asset.bin").write_bytes(b"future new image")
        self.assertEqual(self.execute("check")["status"], "conflict")

    def test_local_block_is_preserved_when_generator_is_unchanged(self):
        local = document(b"local change\n")
        self.readme(local)
        self.assertEqual(self.execute("apply")["units"][0]["status"], "preserved")
        self.assertEqual((self.root / "README.md").read_bytes(), local)
        self.readme(document(b"future generator change\n"), self.proposal)
        self.assertEqual(self.execute("check")["status"], "conflict")

    def test_matching_local_and_proposal_can_be_adopted(self):
        self.readme(document(b"same change\n"))
        self.readme(document(b"same change\n"), self.proposal)
        self.assertEqual(self.execute("apply")["units"][0]["status"], "adopted")
        self.assertEqual(self.execute("check")["units"][0]["status"], "unchanged")

    def test_crlf_is_preserved_while_lf_proposal_is_inserted(self):
        self.readme(document(newline=b"\r\n"))
        self.readme(document(b"count: 2\n"), self.proposal)
        self.execute("apply")
        self.assertEqual((self.root / "README.md").read_bytes(), document(b"count: 2\n", newline=b"\r\n"))

    def test_bom_and_no_final_newline_outside_blocks_are_preserved(self):
        local = b"\xef\xbb\xbf" + document().rstrip(b"\n")
        self.readme(local)
        self.readme(document(b"count: 2\n"), self.proposal)
        self.execute("apply")
        self.assertEqual((self.root / "README.md").read_bytes(), local.replace(b"count: 1", b"count: 2"))

    def test_bom_before_first_marker_is_supported(self):
        self.readme(b"\xef\xbb\xbf" + document(intro=b""))
        self.readme(document(b"count: 2\n", intro=b""), self.proposal)
        self.execute("apply")
        self.assertEqual((self.root / "README.md").read_bytes(),
                         b"\xef\xbb\xbf" + document(b"count: 2\n", intro=b""))

    def test_merge_size_is_checked_after_combining_manual_and_generated_parts(self):
        self.readme(document(intro=b"x" * 170 + b"\n"))
        self.readme(document(b"y" * 190 + b"\n", intro=b"short\n"), self.proposal)
        before = self.snapshot()
        with patch.object(guard, "MAX_FILE", 320):
            with self.assertRaisesRegex(guard.GuardError, "merged output"):
                self.execute("apply")
        self.assertEqual(self.snapshot(), before)

    def test_reordered_multiple_blocks_follow_current_file_layout(self):
        first = b"<!-- regen-guard:begin first -->\nA\n<!-- regen-guard:end first -->\n"
        second = b"<!-- regen-guard:begin second -->\nB\n<!-- regen-guard:end second -->\n"
        self.policy["files"][0]["blocks"] = ["first", "second"]
        self.write_policy()
        (self.root / guard.STATE).unlink()
        self.readme(first + b"MANUAL\n" + second)
        guard.execute("init", self.root)
        self.readme(second.replace(b"B\n", b"BB\n") + first.replace(b"A\n", b"AA\n"), self.proposal)
        self.execute("apply")
        self.assertEqual((self.root / "README.md").read_bytes(),
                         first.replace(b"A\n", b"AA\n") + b"MANUAL\n" + second.replace(b"B\n", b"BB\n"))

    def test_apply_twice_is_idempotent(self):
        self.readme(document(b"count: 2\n"), self.proposal)
        self.execute("apply")
        before = self.snapshot()
        self.assertEqual(self.execute("apply")["updates"], 0)
        self.assertEqual(self.snapshot(), before)

    def test_changed_policy_is_rejected_without_writes(self):
        self.policy["files"].pop()
        self.write_policy()
        with self.assertRaisesRegex(guard.GuardError, "policy changed"):
            self.execute("apply")

    def test_baseline_cannot_be_silently_reset(self):
        with self.assertRaisesRegex(guard.GuardError, "already exists"):
            guard.execute("init", self.root)

    def test_missing_proposed_file_rejects_entire_update(self):
        (self.proposal / "asset.bin").unlink()
        before = self.snapshot()
        with self.assertRaises(guard.GuardError):
            self.execute("apply")
        self.assertEqual(self.snapshot(), before)

    def test_identical_root_and_proposal_is_rejected(self):
        with self.assertRaisesRegex(guard.GuardError, "separate"):
            guard.execute("apply", self.root, self.root)

    def test_undeclared_proposed_files_are_ignored(self):
        (self.proposal / "unexpected.txt").write_text("extra")
        self.execute("apply")
        self.assertFalse((self.root / "unexpected.txt").exists())

    def test_current_file_edit_after_preflight_is_rejected(self):
        self.readme(document(b"count: 2\n"), self.proposal)
        plan = guard.make_plan(self.root, self.proposal)
        self.readme(document(intro=b"Edited after plan.\n"))
        before = self.snapshot()
        with self.assertRaisesRegex(guard.GuardError, "changed after preflight"):
            guard.apply_plan(self.root, plan)
        self.assertEqual(self.snapshot(), before)

    def test_stale_baseline_after_preflight_is_rejected(self):
        self.readme(document(b"count: 2\n"), self.proposal)
        plan = guard.make_plan(self.root, self.proposal)
        (self.root / guard.STATE).write_bytes(b"changed")
        with self.assertRaisesRegex(guard.GuardError, "changed after preflight"):
            guard.apply_plan(self.root, plan)

    def test_second_write_failure_rolls_back_first_file_and_baseline(self):
        self.readme(document(b"count: 2\n"), self.proposal)
        (self.proposal / "asset.bin").write_bytes(b"new binary")
        original = guard.atomic_write
        before = self.snapshot()
        failed = False

        def once(root, name, data):
            nonlocal failed
            if name == "asset.bin" and not failed:
                failed = True
                raise OSError("simulated storage failure")
            return original(root, name, data)

        with patch.object(guard, "atomic_write", side_effect=once):
            with self.assertRaisesRegex(guard.GuardError, "rolled back"):
                self.execute("apply")
        self.assertEqual(self.snapshot(), before)
        self.assertFalse((self.root / guard.JOURNAL).exists())

    def interrupted(self):
        self.readme(document(b"count: 2\n"), self.proposal)
        original = guard.atomic_write

        def crash(root, name, data):
            if name == guard.STATE:
                raise KeyboardInterrupt
            return original(root, name, data)

        with patch.object(guard, "atomic_write", side_effect=crash):
            with self.assertRaises(KeyboardInterrupt):
                self.execute("apply")

    def test_interruption_leaves_journal_and_recovery_restores_bytes(self):
        before = self.snapshot()
        self.interrupted()
        self.assertTrue((self.root / guard.JOURNAL).is_file())
        with self.assertRaisesRegex(guard.GuardError, "run recover"):
            self.execute("check")
        self.assertEqual(guard.execute("recover", self.root)["status"], "rolled_back")
        self.assertEqual(self.snapshot(), before)

    def test_recovery_refuses_to_clobber_changes_made_after_crash(self):
        self.interrupted()
        self.readme(document(b"Edited after interruption.\n"))
        before = self.snapshot()
        with self.assertRaisesRegex(guard.GuardError, "recovery refused"):
            guard.execute("recover", self.root)
        self.assertEqual(self.snapshot(), before)

    def test_recovery_refuses_forged_target(self):
        self.interrupted()
        path = self.root / guard.JOURNAL
        journal = json.loads(path.read_bytes())
        journal["entries"][0]["path"] = "../outside.txt"
        path.write_bytes(guard.encode_json(journal))
        with self.assertRaisesRegex(guard.GuardError, "invalid recovery target"):
            guard.execute("recover", self.root)

    def test_recover_without_interruption_is_noop(self):
        self.assertEqual(guard.execute("recover", self.root)["status"], "nothing_to_recover")

    def test_links_are_rejected_for_proposals_when_available(self):
        link = self.proposal / "README.md"
        link.unlink()
        try:
            link.symlink_to(self.root / "README.md")
        except OSError:
            self.skipTest("OS does not allow unprivileged symlinks")
        with self.assertRaisesRegex(guard.GuardError, "links"):
            self.execute("apply")

    def test_lock_is_exclusive_and_releases_after_failure(self):
        with guard.locked(self.root):
            with self.assertRaisesRegex(guard.GuardError, "lock"):
                with guard.locked(self.root):
                    self.fail("second lock acquired")
        with guard.locked(self.root):
            pass

    def test_json_report_excludes_contents_and_absolute_paths(self):
        buffer = io.StringIO()
        with redirect_stdout(buffer):
            code = guard.main(["check", "--root", str(self.root), "--proposal", str(self.proposal), "--json"])
        self.assertEqual(code, 0)
        self.assertNotIn(str(self.root), buffer.getvalue())
        self.assertNotIn("Original binary", buffer.getvalue())
        self.assertEqual(json.loads(buffer.getvalue())["status"], "safe")

    def test_cli_real_entry_point_and_conflict_exit_code(self):
        self.readme(document(b"local\n"))
        self.readme(document(b"upstream\n"), self.proposal)
        result = subprocess.run([sys.executable, "-B", str(Path(guard.__file__)), "apply",
                                 "--root", str(self.root), "--proposal", str(self.proposal), "--json"],
                                capture_output=True, text=True, encoding="utf-8", timeout=15)
        self.assertEqual(result.returncode, 1, result.stderr)
        self.assertEqual(json.loads(result.stdout)["status"], "conflict")

    def test_corrupt_baseline_fails_with_redacted_json_error(self):
        (self.root / guard.STATE).write_bytes(b"not JSON")
        buffer = io.StringIO()
        with redirect_stdout(buffer):
            code = guard.main(["check", "--root", str(self.root), "--proposal", str(self.proposal), "--json"])
        self.assertEqual(code, 2)
        self.assertEqual(json.loads(buffer.getvalue())["status"], "error")
        self.assertNotIn(str(self.root), buffer.getvalue())


class ParserTests(unittest.TestCase):
    def test_unsafe_and_nonportable_paths(self):
        for name in ("../secret", "/absolute", "C:/secret", "docs\\file", "a//b", "a/./b",
                     ".git/config", ".regen-guard/state.json", ".regen-guard.json",
                     "CON.txt", "docs/nul", "space.", "space ", "a\nfile"):
            with self.subTest(name=name), self.assertRaises(guard.GuardError):
                guard.relative_path(name)

    def test_unicode_relative_paths_are_supported(self):
        self.assertEqual(guard.relative_path("文档/介绍.md"), "文档/介绍.md")

    def test_malformed_nested_duplicate_and_missing_markers(self):
        begin = b"<!-- regen-guard:begin stats -->\n"
        end = b"<!-- regen-guard:end stats -->\n"
        for data in (begin, end, begin + begin + end + end, begin + end + begin + end,
                     b"text " + begin + end, begin + b"<!-- regen-guard:end other -->\n"):
            with self.subTest(data=data), self.assertRaises(guard.GuardError):
                guard.spans(data)

    def test_invalid_text_encoding_and_bare_cr(self):
        for data in (b"\xff", b"hello\x00", b"hello\rworld"):
            with self.subTest(data=data), self.assertRaises(guard.GuardError):
                guard.spans(data)

    def test_duplicate_json_keys_are_rejected(self):
        with self.assertRaisesRegex(guard.GuardError, "duplicate JSON key"):
            guard.decode_json(b'{"version":1,"version":2}')


if __name__ == "__main__":
    unittest.main()
