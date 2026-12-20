import subprocess
import sys
import tempfile
import unittest
from pathlib import Path


CHECKER = Path(__file__).resolve().parents[1] / "check_closed_loop.py"


class ReviewAttemptsTest(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.run_cli("--init")
        self.task = self.root / "queue" / "001_task.md"
        self.task.write_text("測試任務\n", encoding="utf-8")
        self.reply = self.root / "inbox" / "001_reply.md"
        self.history = self.root / "queue" / ".relay-001.jsonl"

    def run_cli(self, *args, status=0):
        result = subprocess.run(
            [sys.executable, "-X", "utf8", str(CHECKER), "--dir", str(self.root), *args],
            capture_output=True,
            encoding="utf-8",
            timeout=15,
        )
        self.assertEqual(result.returncode, status, result.stdout + result.stderr)
        return result.stdout

    def prepare(self, package="001"):
        output = self.run_cli("--prepare", package)
        lines = [line for line in output.splitlines() if line.startswith("送審版本：")]
        self.assertEqual(len(lines), 1, output)
        self.assertRegex(lines[0], rf"\A送審版本：{package}/[0-9a-f]{{32}}\Z")
        return lines[0]

    def save_reply(self, version, verdict="通過", path=None):
        header = f"{version}\n" if version is not None else ""
        (path or self.reply).write_text(
            f"{header}結論：{verdict}\n逐項判定：已核對\n瑕疵清單：無\n",
            encoding="utf-8",
        )

    def summary(self, archived=0, revision=0, open_packages=0, status=0):
        output = self.run_cli(status=status)
        for label, count in (
            ("可歸檔（通過）", archived),
            ("需修訂（退回重跑）", revision),
            ("未閉環（待處理）", open_packages),
        ):
            self.assertRegex(output, rf"{label}\s*：{count} 包")
        return output

    def test_valid_pass_and_revision(self):
        version = self.prepare()
        self.save_reply(version)
        self.summary(archived=1)
        self.save_reply(version, "修改後通過")
        self.summary(revision=1)

    def test_reprepare_without_changes_rejects_previous_reply(self):
        attachment = self.task.with_name("001_sample.bin")
        attachment.write_bytes(b"\x00\xff")
        watched = (self.task, attachment, self.reply)
        first = self.prepare()
        self.save_reply(first)
        self.summary(archived=1)
        before = [path.read_bytes() for path in watched]
        history_before = self.history.read_bytes()
        second = self.prepare()
        self.assertNotEqual(second, first)
        self.assertTrue(self.history.read_bytes().startswith(history_before))
        self.assertEqual([path.read_bytes() for path in watched], before)
        self.summary(open_packages=1, status=1)
        self.save_reply(second)
        self.summary(archived=1)

    def test_package_changes_require_new_preparation(self):
        attachment = self.task.with_name("001_sample.bin")
        added = self.task.with_name("001_extra.bin")
        renamed = self.task.with_name("001_renamed.bin")
        attachment.write_bytes(b"\x00\xfe")
        changes = {
            "task content": lambda: self.task.write_text("更新任務\n", encoding="utf-8"),
            "binary content": lambda: attachment.write_bytes(b"\x00\xff"),
            "add": lambda: added.write_bytes(b"new"),
            "remove": added.unlink,
            "rename": lambda: attachment.rename(renamed),
        }
        self.save_reply(self.prepare())
        for name, change in changes.items():
            with self.subTest(change=name):
                change()
                self.summary(open_packages=1, status=1)
                self.save_reply(self.prepare())
                self.summary(archived=1)

    def test_reply_version_is_exactly_one_first_line(self):
        version = self.prepare()
        for header in (None, f"{version}\n{version}", f"{version}x", f"\n{version}"):
            with self.subTest(header=header):
                self.save_reply(header)
                self.summary(open_packages=1, status=1)

    def test_reply_version_cannot_be_copied_across_ids(self):
        self.task.with_name("002_task.md").write_bytes(self.task.read_bytes())
        first = self.prepare()
        self.prepare("002")
        self.save_reply(first)
        self.save_reply(first, path=self.reply.with_name("002_reply.md"))
        self.summary(archived=1, open_packages=1, status=1)

    def test_package_file_limit_excludes_history(self):
        for number in range(9):
            self.task.with_name(f"001_{number}.bin").write_bytes(b"sample")
        self.save_reply(self.prepare())
        self.summary(archived=1)
        self.task.with_name("001_extra.bin").write_bytes(b"sample")
        self.run_cli("--prepare", "001", status=1)
        self.summary(open_packages=1, status=1)

    def test_prepared_task_waits_for_reply(self):
        self.prepare()
        self.summary(open_packages=1)

    def test_missing_or_damaged_history_cannot_archive_reply(self):
        self.save_reply(self.prepare())
        self.summary(archived=1)
        self.history.write_text("{\n", encoding="utf-8")
        self.summary(open_packages=1, status=1)
        self.history.unlink()
        self.summary(open_packages=1, status=1)

    def test_incomplete_last_record_never_falls_back_to_old_pass(self):
        self.save_reply(self.prepare())
        self.prepare()
        damaged = self.history.read_bytes()[:-5]
        self.history.write_bytes(damaged)
        self.summary(open_packages=1, status=1)
        self.run_cli("--prepare", "001", status=1)
        self.assertEqual(self.history.read_bytes(), damaged)

    def test_checks_are_read_only_and_other_reviewers_remain_current(self):
        self.task.with_name("001b_task.md").write_bytes(self.task.read_bytes())
        self.save_reply(self.prepare())
        other = self.prepare("001b")
        self.save_reply(other, path=self.reply.with_name("001b_reply.md"))
        self.summary(archived=2)
        self.prepare()
        before = self.history.read_bytes()
        self.summary(archived=1, open_packages=1, status=1)
        self.assertEqual(self.history.read_bytes(), before)

    def test_exact_version_does_not_override_failed_checks(self):
        self.save_reply(self.prepare())
        original = self.reply.read_text(encoding="utf-8")
        self.reply.write_text(original.replace("已核對", "1 FAIL"), encoding="utf-8")
        self.summary(open_packages=1, status=1)


if __name__ == "__main__":
    unittest.main()
