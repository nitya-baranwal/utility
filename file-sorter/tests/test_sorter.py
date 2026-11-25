import io
import json
import os
import shutil
import sys
import tempfile
import unittest
import unittest.mock
from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import file_sorter as fs  # noqa: E402


def touch(path: Path, content: str = "x", mtime: datetime | None = None) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content)
    if mtime is not None:
        ts = mtime.timestamp()
        os.utime(path, (ts, ts))
    return path


def snapshot(root: Path) -> dict:
    """Map of relative path -> file content for every file under root."""
    return {
        p.relative_to(root).as_posix(): p.read_text()
        for p in sorted(root.rglob("*"))
        if p.is_file()
    }


def run_cli(*argv) -> tuple[int, str]:
    buf = io.StringIO()
    code = fs.main(list(argv), out=buf)
    return code, buf.getvalue()


class TempDirTestCase(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name).resolve()

    def tearDown(self):
        self._tmp.cleanup()


class CategorizeTests(unittest.TestCase):
    def test_receipt_keywords_case_insensitive(self):
        for name in ["receipt.pdf", "Amazon_INVOICE.png", "Electric-Bill.txt",
                     "bank_Statement_2024.csv", "RECEIPT", "billing.zip"]:
            with self.subTest(name=name):
                self.assertEqual(fs.categorize(name), "Receipts")

    def test_extension_categories(self):
        cases = {
            "photo.jpg": "Images", "a.JPEG": "Images", "b.png": "Images",
            "c.webp": "Images", "d.HEIC": "Images", "e.gif": "Images",
            "f.pdf": "Documents", "g.doc": "Documents", "h.docx": "Documents",
            "i.txt": "Documents", "j.md": "Documents",
            "k.csv": "Spreadsheets", "l.xlsx": "Spreadsheets", "m.xls": "Spreadsheets",
            "n.zip": "Archives", "o.tar": "Archives", "p.tar.gz": "Archives",
            "q.rar": "Archives",
        }
        for name, expected in cases.items():
            with self.subTest(name=name):
                self.assertEqual(fs.categorize(name), expected)

    def test_misc_fallback(self):
        for name in ["script.py", "noextension", "movie.mp4", "data.json"]:
            with self.subTest(name=name):
                self.assertEqual(fs.categorize(name), "Misc")

    def test_receipt_beats_extension(self):
        self.assertEqual(fs.categorize("invoice_scan.jpg"), "Receipts")


class UniqueDestinationTests(TempDirTestCase):
    def test_free_name_unchanged(self):
        dest = self.root / "a.txt"
        self.assertEqual(fs.unique_destination(dest, set()), dest)

    def test_existing_file_gets_suffix_before_extension(self):
        touch(self.root / "a.txt")
        touch(self.root / "a_1.txt")
        self.assertEqual(fs.unique_destination(self.root / "a.txt", set()),
                         self.root / "a_2.txt")

    def test_reserved_names_are_respected(self):
        dest = self.root / "a.txt"
        result = fs.unique_destination(dest, {dest})
        self.assertEqual(result, self.root / "a_1.txt")

    def test_no_extension(self):
        touch(self.root / "README")
        self.assertEqual(fs.unique_destination(self.root / "README", set()),
                         self.root / "README_1")

    def test_multi_dot_suffix_goes_before_last_extension(self):
        touch(self.root / "backup.tar.gz")
        self.assertEqual(fs.unique_destination(self.root / "backup.tar.gz", set()),
                         self.root / "backup.tar_1.gz")


class PlanTests(TempDirTestCase):
    def test_plans_top_level_files_only(self):
        touch(self.root / "photo.png")
        touch(self.root / "nested" / "deep.pdf")
        moves = fs.plan_moves(self.root)
        self.assertEqual([(m.source.name, m.destination) for m in moves],
                         [("photo.png", self.root / "Images" / "photo.png")])

    def test_ignores_hidden_files_and_log(self):
        touch(self.root / ".DS_Store")
        touch(self.root / ".secret.pdf")
        touch(self.root / fs.LOG_NAME, "{}")
        self.assertEqual(fs.plan_moves(self.root), [])

    def test_ignores_symlinks(self):
        real = touch(self.root / "nested" / "real.txt")
        (self.root / "link.txt").symlink_to(real)
        self.assertEqual(fs.plan_moves(self.root), [])

    def test_plan_does_not_touch_filesystem(self):
        touch(self.root / "a.pdf")
        touch(self.root / "b.png")
        before = snapshot(self.root)
        fs.plan_moves(self.root, by_month=True)
        self.assertEqual(snapshot(self.root), before)
        self.assertEqual(sorted(p.name for p in self.root.iterdir()), ["a.pdf", "b.png"])

    def test_by_month_uses_mtime(self):
        touch(self.root / "old.jpg", mtime=datetime(2023, 4, 15, 12))
        touch(self.root / "invoice.pdf", mtime=datetime(2024, 12, 1, 12))
        dests = {m.source.name: m.destination for m in fs.plan_moves(self.root, by_month=True)}
        self.assertEqual(dests["old.jpg"], self.root / "Images" / "2023-04" / "old.jpg")
        self.assertEqual(dests["invoice.pdf"],
                         self.root / "Receipts" / "2024-12" / "invoice.pdf")

    def test_collision_with_existing_destination(self):
        touch(self.root / "Documents" / "notes.txt", "old")
        touch(self.root / "notes.txt", "new")
        (move,) = fs.plan_moves(self.root)
        self.assertEqual(move.destination, self.root / "Documents" / "notes_1.txt")

    def test_collision_within_same_plan(self):
        # "a.txt" is bumped to a_1.txt, so the real "a_1.txt" must not claim it too.
        touch(self.root / "Documents" / "a.txt", "existing")
        touch(self.root / "a.txt", "first")
        touch(self.root / "a_1.txt", "second")
        dests = {m.source.name: m.destination.name for m in fs.plan_moves(self.root)}
        self.assertEqual(dests, {"a.txt": "a_1.txt", "a_1.txt": "a_1_1.txt"})

    def test_by_month_collision(self):
        touch(self.root / "Images" / "2024-01" / "pic.png", "existing")
        touch(self.root / "pic.png", "incoming", mtime=datetime(2024, 1, 5))
        (move,) = fs.plan_moves(self.root, by_month=True)
        self.assertEqual(move.destination, self.root / "Images" / "2024-01" / "pic_1.png")


class ApplyTests(TempDirTestCase):
    def make_mixed(self):
        touch(self.root / "receipt-coffee.jpg", "r")
        touch(self.root / "cat.png", "img")
        touch(self.root / "report.pdf", "doc")
        touch(self.root / "budget.xlsx", "sheet")
        touch(self.root / "backup.zip", "zip")
        touch(self.root / "script.sh", "misc")
        touch(self.root / ".hidden", "h")
        (self.root / "Existing Folder").mkdir()

    def test_apply_moves_everything_into_categories(self):
        self.make_mixed()
        fs.apply_moves(self.root, fs.plan_moves(self.root))
        self.assertEqual(snapshot(self.root), {
            ".hidden": "h",
            "Archives/backup.zip": "zip",
            "Documents/report.pdf": "doc",
            "Images/cat.png": "img",
            "Misc/script.sh": "misc",
            "Receipts/receipt-coffee.jpg": "r",
            "Spreadsheets/budget.xlsx": "sheet",
            fs.LOG_NAME: (self.root / fs.LOG_NAME).read_text(),
        })
        self.assertTrue((self.root / "Existing Folder").is_dir())

    def test_never_overwrites(self):
        touch(self.root / "Documents" / "a.txt", "original")
        touch(self.root / "Documents" / "a_1.txt", "original 1")
        touch(self.root / "a.txt", "incoming")
        fs.apply_moves(self.root, fs.plan_moves(self.root))
        docs = self.root / "Documents"
        self.assertEqual((docs / "a.txt").read_text(), "original")
        self.assertEqual((docs / "a_1.txt").read_text(), "original 1")
        self.assertEqual((docs / "a_2.txt").read_text(), "incoming")

    def test_apply_refuses_if_destination_appears_after_planning(self):
        touch(self.root / "a.txt", "incoming")
        moves = fs.plan_moves(self.root)
        touch(self.root / "Documents" / "a.txt", "sneaky")
        with self.assertRaises(FileExistsError):
            fs.apply_moves(self.root, moves)
        self.assertEqual((self.root / "a.txt").read_text(), "incoming")
        self.assertEqual((self.root / "Documents" / "a.txt").read_text(), "sneaky")

    def test_log_records_pairs_and_created_dirs(self):
        touch(self.root / "a.pdf", mtime=datetime(2022, 7, 1))
        touch(self.root / "Images" / "keep.png")  # pre-existing folder
        touch(self.root / "b.png", mtime=datetime(2022, 8, 1))
        fs.apply_moves(self.root, fs.plan_moves(self.root, by_month=True))
        log = json.loads((self.root / fs.LOG_NAME).read_text())
        self.assertEqual(log["version"], fs.LOG_VERSION)
        self.assertEqual(len(log["runs"]), 1)
        run = log["runs"][0]
        self.assertEqual(run["moves"], [
            ["a.pdf", "Documents/2022-07/a.pdf"],
            ["b.png", "Images/2022-08/b.png"],
        ])
        # Images/ existed already, so only its month subfolder is recorded.
        self.assertEqual(run["created_dirs"],
                         ["Documents", "Documents/2022-07", "Images/2022-08"])
        datetime.fromisoformat(run["timestamp"])

    def test_successive_runs_append_to_log(self):
        touch(self.root / "a.pdf")
        fs.apply_moves(self.root, fs.plan_moves(self.root))
        touch(self.root / "b.pdf")
        fs.apply_moves(self.root, fs.plan_moves(self.root))
        log = json.loads((self.root / fs.LOG_NAME).read_text())
        self.assertEqual(len(log["runs"]), 2)

    def test_partial_failure_still_logged(self):
        touch(self.root / "a.pdf", "a")
        touch(self.root / "b.pdf", "b")
        moves = fs.plan_moves(self.root)
        touch(self.root / "Documents" / "b.pdf", "blocker")  # second move will fail
        with self.assertRaises(FileExistsError):
            fs.apply_moves(self.root, moves)
        log = json.loads((self.root / fs.LOG_NAME).read_text())
        self.assertEqual(log["runs"][0]["moves"], [["a.pdf", "Documents/a.pdf"]])


class UndoTests(TempDirTestCase):
    def test_undo_restores_files_and_removes_created_dirs(self):
        touch(self.root / "pic.jpg", "p", mtime=datetime(2021, 3, 3))
        touch(self.root / "notes.md", "n", mtime=datetime(2021, 4, 4))
        touch(self.root / ".keep", "k")
        before = snapshot(self.root)
        fs.apply_moves(self.root, fs.plan_moves(self.root, by_month=True))
        self.assertNotEqual(snapshot(self.root), before)

        result = fs.undo_last_run(self.root, dry_run=False)
        self.assertEqual(len(result.restored), 2)
        self.assertEqual(snapshot(self.root), before)
        self.assertEqual(sorted(p.name for p in self.root.iterdir()),
                         [".keep", "notes.md", "pic.jpg"])
        self.assertFalse((self.root / fs.LOG_NAME).exists())

    def test_undo_keeps_preexisting_and_nonempty_folders(self):
        touch(self.root / "Documents" / "mine.txt", "mine")
        touch(self.root / "new.txt", "new")
        touch(self.root / "pic.png", "pic")
        fs.apply_moves(self.root, fs.plan_moves(self.root))
        touch(self.root / "Images" / "added-later.png", "later")

        fs.undo_last_run(self.root, dry_run=False)
        self.assertEqual((self.root / "Documents" / "mine.txt").read_text(), "mine")
        self.assertEqual((self.root / "new.txt").read_text(), "new")
        self.assertEqual((self.root / "pic.png").read_text(), "pic")
        self.assertTrue((self.root / "Images" / "added-later.png").exists())

    def test_undo_dry_run_changes_nothing(self):
        touch(self.root / "a.pdf")
        fs.apply_moves(self.root, fs.plan_moves(self.root))
        after_sort = snapshot(self.root)
        result = fs.undo_last_run(self.root, dry_run=True)
        self.assertEqual(snapshot(self.root), after_sort)
        self.assertEqual(result.restored,
                         [(self.root / "Documents" / "a.pdf", self.root / "a.pdf")])
        self.assertEqual(result.removed_dirs, [self.root / "Documents"])

    def test_undo_only_reverts_most_recent_run(self):
        touch(self.root / "a.pdf")
        fs.apply_moves(self.root, fs.plan_moves(self.root))
        touch(self.root / "b.png")
        fs.apply_moves(self.root, fs.plan_moves(self.root))

        fs.undo_last_run(self.root, dry_run=False)
        self.assertTrue((self.root / "b.png").exists())
        self.assertTrue((self.root / "Documents" / "a.pdf").exists())
        self.assertFalse((self.root / "Images").exists())

        fs.undo_last_run(self.root, dry_run=False)
        self.assertTrue((self.root / "a.pdf").exists())
        self.assertFalse((self.root / "Documents").exists())
        self.assertFalse((self.root / fs.LOG_NAME).exists())

    def test_undo_skips_when_original_path_is_occupied(self):
        touch(self.root / "a.txt", "sorted")
        fs.apply_moves(self.root, fs.plan_moves(self.root))
        touch(self.root / "a.txt", "new file with same name")

        result = fs.undo_last_run(self.root, dry_run=False)
        self.assertEqual(result.restored, [])
        self.assertEqual(len(result.skipped), 1)
        self.assertEqual((self.root / "a.txt").read_text(), "new file with same name")
        self.assertEqual((self.root / "Documents" / "a.txt").read_text(), "sorted")
        # The unrestored entry stays in the log for a later retry.
        log = json.loads((self.root / fs.LOG_NAME).read_text())
        self.assertEqual(log["runs"][0]["moves"], [["a.txt", "Documents/a.txt"]])

    def test_undo_skips_files_that_were_deleted(self):
        touch(self.root / "a.txt")
        touch(self.root / "b.txt")
        fs.apply_moves(self.root, fs.plan_moves(self.root))
        (self.root / "Documents" / "a.txt").unlink()
        result = fs.undo_last_run(self.root, dry_run=False)
        self.assertEqual([orig.name for _, orig in result.restored], ["b.txt"])
        self.assertEqual(len(result.skipped), 1)
        self.assertFalse((self.root / "Documents").exists())

    def test_undo_without_log_raises(self):
        with self.assertRaises(FileNotFoundError):
            fs.undo_last_run(self.root)

    def test_undo_with_corrupt_log_raises(self):
        touch(self.root / fs.LOG_NAME, json.dumps(["nope"]))
        with self.assertRaises(ValueError):
            fs.undo_last_run(self.root)


class UndoCleanupTests(TempDirTestCase):
    """Empty-folder cleanup after --undo."""

    def sort_and_undo(self, by_month=True):
        fs.apply_moves(self.root, fs.plan_moves(self.root, by_month=by_month))
        return fs.undo_last_run(self.root, dry_run=False)

    def dirs(self):
        return sorted(p.relative_to(self.root).as_posix()
                      for p in self.root.rglob("*") if p.is_dir())

    def test_parent_dirs_are_deepest_first_and_exclude_root(self):
        folders = fs.destination_parent_dirs(self.root, [
            "Receipts/2026-11/a.pdf", "Receipts/2026-10/b.pdf",
            "Images/c.png", "top-level.txt",
        ])
        rel = [f.relative_to(self.root).as_posix() for f in folders]
        self.assertEqual(rel, ["Receipts/2026-11", "Receipts/2026-10", "Receipts", "Images"])
        self.assertNotIn(self.root, folders)

    def test_empty_category_and_month_folders_are_removed(self):
        touch(self.root / "invoice_oct.pdf", mtime=datetime(2026, 10, 3))
        touch(self.root / "invoice_nov.pdf", mtime=datetime(2026, 11, 3))
        touch(self.root / "photo.png", mtime=datetime(2026, 11, 9))
        touch(self.root / "budget.csv", mtime=datetime(2025, 12, 1))
        result = self.sort_and_undo()
        self.assertEqual(self.dirs(), [])
        removed = [d.relative_to(self.root).as_posix() for d in result.removed_dirs]
        # Month folders go before their category folder.
        self.assertLess(removed.index("Receipts/2026-11"), removed.index("Receipts"))
        self.assertLess(removed.index("Receipts/2026-10"), removed.index("Receipts"))
        self.assertEqual(set(removed), {
            "Receipts/2026-10", "Receipts/2026-11", "Receipts",
            "Images/2026-11", "Images", "Spreadsheets/2025-12", "Spreadsheets",
        })

    def test_flat_category_folders_are_removed(self):
        touch(self.root / "a.pdf")
        touch(self.root / "b.zip")
        self.sort_and_undo(by_month=False)
        self.assertEqual(self.dirs(), [])

    def test_folder_with_newly_added_file_is_kept(self):
        touch(self.root / "photo.png", mtime=datetime(2026, 11, 1))
        touch(self.root / "cat.gif", mtime=datetime(2026, 10, 1))
        fs.apply_moves(self.root, fs.plan_moves(self.root, by_month=True))
        touch(self.root / "Images" / "2026-11" / "new.png", "added after sort")

        fs.undo_last_run(self.root, dry_run=False)
        self.assertEqual(self.dirs(), ["Images", "Images/2026-11"])
        self.assertEqual((self.root / "Images" / "2026-11" / "new.png").read_text(),
                         "added after sort")
        self.assertTrue((self.root / "photo.png").exists())
        self.assertTrue((self.root / "cat.gif").exists())

    def test_folder_with_new_empty_subfolder_is_kept(self):
        touch(self.root / "a.pdf", mtime=datetime(2026, 11, 1))
        fs.apply_moves(self.root, fs.plan_moves(self.root, by_month=True))
        (self.root / "Documents" / "2026-11" / "mine").mkdir()
        fs.undo_last_run(self.root, dry_run=False)
        self.assertEqual(self.dirs(),
                         ["Documents", "Documents/2026-11", "Documents/2026-11/mine"])

    def test_folder_with_unrestorable_file_is_kept(self):
        touch(self.root / "notes.txt", "sorted", mtime=datetime(2026, 11, 1))
        touch(self.root / "pic.png", mtime=datetime(2026, 11, 1))
        fs.apply_moves(self.root, fs.plan_moves(self.root, by_month=True))
        touch(self.root / "notes.txt", "blocks the restore")

        result = fs.undo_last_run(self.root, dry_run=False)
        self.assertEqual(len(result.skipped), 1)
        self.assertEqual(self.dirs(), ["Documents", "Documents/2026-11"])
        self.assertEqual((self.root / "Documents" / "2026-11" / "notes.txt").read_text(),
                         "sorted")

    def test_preexisting_folder_with_files_is_kept(self):
        touch(self.root / "Documents" / "mine.txt", "mine")
        touch(self.root / "a.pdf", mtime=datetime(2026, 11, 1))
        self.sort_and_undo()
        self.assertEqual(self.dirs(), ["Documents"])
        self.assertEqual((self.root / "Documents" / "mine.txt").read_text(), "mine")

    def test_preexisting_receipts_folder_survives_apply_preview_and_undo(self):
        old_mtime = datetime(2024, 1, 15, 12)
        old_receipt = touch(self.root / "Receipts" / "old_receipt.pdf",
                            "keep me", mtime=old_mtime)
        touch(self.root / "invoice_oct.pdf", "invoice", mtime=datetime(2026, 10, 3))
        touch(self.root / "photo.png", "png", mtime=datetime(2026, 11, 2))
        before = snapshot(self.root)

        def assert_old_receipt_untouched():
            self.assertEqual(old_receipt.read_text(), "keep me")
            self.assertEqual(old_receipt.stat().st_mtime, old_mtime.timestamp())

        # Apply: new month folders created inside the existing Receipts/.
        code, _ = run_cli(str(self.root), "--apply", "--by-month")
        self.assertEqual(code, 0)
        assert_old_receipt_untouched()
        self.assertTrue((self.root / "Receipts" / "2026-10" / "invoice_oct.pdf").exists())
        self.assertTrue((self.root / "Images" / "2026-11" / "photo.png").exists())
        after_apply = snapshot(self.root)

        # Undo preview: reports the right cleanup and changes nothing.
        code, out = run_cli(str(self.root), "--undo")
        self.assertEqual(code, 0)
        self.assertEqual(snapshot(self.root), after_apply)
        assert_old_receipt_untouched()
        for folder in ["Receipts/2026-10/", "Images/2026-11/", "Images/"]:
            self.assertIn(f"[dry-run] remove empty folder {folder}\n", out)
        self.assertNotIn("remove empty folder Receipts/\n", out)
        preview = fs.undo_last_run(self.root, dry_run=True)
        self.assertNotIn(self.root / "Receipts", preview.removed_dirs)

        # Undo: files restored, empty new folders gone, Receipts/ preserved.
        code, _ = run_cli(str(self.root), "--undo", "--apply")
        self.assertEqual(code, 0)
        assert_old_receipt_untouched()
        self.assertEqual(snapshot(self.root), before)
        self.assertEqual(self.dirs(), ["Receipts"])
        self.assertFalse((self.root / fs.LOG_NAME).exists())

    def test_unrelated_empty_folders_are_untouched(self):
        (self.root / "Empty Project").mkdir()
        (self.root / "Misc" / "unrelated").mkdir(parents=True)
        touch(self.root / "a.pdf")
        self.sort_and_undo(by_month=False)
        self.assertEqual(self.dirs(), ["Empty Project", "Misc", "Misc/unrelated"])

    def test_dry_run_predicts_the_same_cleanup(self):
        touch(self.root / "invoice.pdf", mtime=datetime(2026, 10, 3))
        touch(self.root / "photo.png", mtime=datetime(2026, 11, 1))
        touch(self.root / "notes.md", mtime=datetime(2026, 11, 1))
        fs.apply_moves(self.root, fs.plan_moves(self.root, by_month=True))
        touch(self.root / "Images" / "2026-11" / "keep.png")

        preview = fs.undo_last_run(self.root, dry_run=True)
        actual = fs.undo_last_run(self.root, dry_run=False)
        self.assertEqual(preview.removed_dirs, actual.removed_dirs)
        self.assertNotIn(self.root / "Images", actual.removed_dirs)

    def test_log_paths_escaping_target_are_ignored(self):
        outside = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, outside, True)
        touch(outside / "victim" / "file.txt", "outside")
        (outside / "empty").mkdir()
        rel_out = os.path.relpath(outside, self.root)
        touch(self.root / fs.LOG_NAME, json.dumps({"version": 1, "runs": [{
            "timestamp": "2026-11-25T00:00:00",
            "moves": [
                ["stolen.txt", f"{rel_out}/victim/file.txt"],
                ["x.txt", f"{rel_out}/empty/x.txt"],
            ],
            "created_dirs": [],
        }]}))
        result = fs.undo_last_run(self.root, dry_run=False)
        self.assertEqual(result.restored, [])
        self.assertEqual(result.removed_dirs, [])
        self.assertEqual((outside / "victim" / "file.txt").read_text(), "outside")
        self.assertTrue((outside / "empty").is_dir())
        self.assertFalse((self.root / "stolen.txt").exists())
        self.assertTrue(self.root.is_dir())


class CliTests(TempDirTestCase):
    def test_default_is_dry_run(self):
        touch(self.root / "invoice.pdf")
        touch(self.root / "photo.png")
        before = snapshot(self.root)
        code, out = run_cli(str(self.root))
        self.assertEqual(code, 0)
        self.assertEqual(snapshot(self.root), before)
        self.assertIn("[dry-run] invoice.pdf -> Receipts/invoice.pdf", out)
        self.assertIn("[dry-run] photo.png -> Images/photo.png", out)
        self.assertIn("--apply", out)
        self.assertFalse((self.root / fs.LOG_NAME).exists())

    def test_explicit_dry_run_flag(self):
        touch(self.root / "a.pdf")
        before = snapshot(self.root)
        code, _ = run_cli(str(self.root), "--dry-run")
        self.assertEqual(code, 0)
        self.assertEqual(snapshot(self.root), before)

    def test_apply_and_dry_run_are_mutually_exclusive(self):
        with self.assertRaises(SystemExit), \
                unittest.mock.patch("sys.stderr", io.StringIO()):
            run_cli(str(self.root), "--apply", "--dry-run")

    def test_apply_moves_files(self):
        touch(self.root / "a.pdf")
        code, out = run_cli(str(self.root), "--apply")
        self.assertEqual(code, 0)
        self.assertTrue((self.root / "Documents" / "a.pdf").exists())
        self.assertTrue((self.root / fs.LOG_NAME).exists())
        self.assertNotIn("[dry-run]", out)

    def test_by_month_flag(self):
        touch(self.root / "a.csv", mtime=datetime(2020, 2, 2))
        code, _ = run_cli(str(self.root), "--apply", "--by-month")
        self.assertEqual(code, 0)
        self.assertTrue((self.root / "Spreadsheets" / "2020-02" / "a.csv").exists())

    def test_undo_requires_apply_to_execute(self):
        touch(self.root / "a.pdf")
        run_cli(str(self.root), "--apply")
        code, out = run_cli(str(self.root), "--undo")
        self.assertEqual(code, 0)
        self.assertIn("[dry-run] restore Documents/a.pdf -> a.pdf", out)
        self.assertTrue((self.root / "Documents" / "a.pdf").exists())

        code, out = run_cli(str(self.root), "--undo", "--apply")
        self.assertEqual(code, 0)
        self.assertTrue((self.root / "a.pdf").exists())
        self.assertFalse((self.root / "Documents").exists())

    def test_undo_without_history_errors(self):
        code, out = run_cli(str(self.root), "--undo", "--apply")
        self.assertEqual(code, 1)
        self.assertIn("No sort history", out)

    def test_empty_directory(self):
        code, out = run_cli(str(self.root), "--apply")
        self.assertEqual(code, 0)
        self.assertIn("Nothing to sort", out)
        self.assertFalse((self.root / fs.LOG_NAME).exists())

    def test_missing_directory(self):
        code, out = run_cli(str(self.root / "nope"))
        self.assertEqual(code, 2)
        self.assertIn("not a directory", out)

    def test_round_trip_restores_exact_state(self):
        for name in ["Bill_March.pdf", "IMG_001.HEIC", "data.csv", "x.rar",
                     "notes.md", "weird.bin", "statement.xlsx"]:
            touch(self.root / name, name)
        touch(self.root / "Documents" / "notes.md", "pre-existing")
        before = snapshot(self.root)
        run_cli(str(self.root), "--apply", "--by-month")
        run_cli(str(self.root), "--undo", "--apply")
        self.assertEqual(snapshot(self.root), before)


if __name__ == "__main__":
    unittest.main()
