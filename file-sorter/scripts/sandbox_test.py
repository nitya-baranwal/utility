#!/usr/bin/env python3
"""End-to-end sandbox check for file-sorter.

Creates a throwaway folder of sample files, runs the real CLI through
dry-run -> apply --by-month -> undo, and checks the folder state after each
step. It only ever touches the sandbox it creates itself; there is no way to
point it at another folder.

    python3 scripts/sandbox_test.py          # run, then delete the sandbox
    python3 scripts/sandbox_test.py --keep   # leave the sandbox for inspection
"""

from __future__ import annotations

import argparse
import os
import shutil
import subprocess
import sys
import tempfile
from datetime import datetime
from pathlib import Path

SORTER = Path(__file__).resolve().parent.parent / "file_sorter.py"
LOG_NAME = ".file-sorter-log.json"

# name -> (contents, modified time). Months are fixed so results are stable.
SAMPLE_FILES = {
    "invoice_oct.pdf": ("invoice", datetime(2026, 10, 15, 12)),
    "photo.png": ("png", datetime(2026, 11, 2, 12)),
    "notes.txt": ("incoming notes", datetime(2026, 11, 5, 12)),
    "notes_1.txt": ("incoming notes 1", datetime(2026, 11, 6, 12)),
    "budget.csv": ("csv", datetime(2025, 12, 31, 12)),
    "report.md": ("old report", datetime(2025, 12, 1, 12)),
    "archive.zip": ("zip", datetime(2026, 9, 1, 12)),
    "setup.sh": ("misc", datetime(2026, 11, 20, 12)),
    ".DS_Store": ("hidden", datetime(2026, 11, 20, 12)),
}
# Already in the sandbox before sorting: forces duplicate-name handling and
# must survive the undo because it still holds the user's file.
PREEXISTING = {"Documents/2026-11/notes.txt": "user's own notes"}

EXPECTED_AFTER_APPLY = {
    ".DS_Store": "hidden",
    "Archives/2026-09/archive.zip": "zip",
    "Documents/2025-12/report.md": "old report",
    "Documents/2026-11/notes.txt": "user's own notes",
    "Documents/2026-11/notes_1.txt": "incoming notes",      # notes.txt, bumped
    "Documents/2026-11/notes_1_1.txt": "incoming notes 1",  # notes_1.txt, bumped
    "Images/2026-11/photo.png": "png",
    "Misc/2026-11/setup.sh": "misc",
    "Receipts/2026-10/invoice_oct.pdf": "invoice",
    "Spreadsheets/2025-12/budget.csv": "csv",
}


class Checker:
    def __init__(self):
        self.failures = 0

    def check(self, ok: bool, label: str, detail: str = "") -> None:
        print(f"  {'PASS' if ok else 'FAIL'}  {label}")
        if not ok:
            self.failures += 1
            if detail:
                print("        " + detail.replace("\n", "\n        "))


def files(root: Path) -> dict[str, str]:
    """Every file under root (except the log) mapped to its contents."""
    return {
        p.relative_to(root).as_posix(): p.read_text()
        for p in sorted(root.rglob("*"))
        if p.is_file() and p.name != LOG_NAME
    }


def dirs(root: Path) -> list[str]:
    return sorted(p.relative_to(root).as_posix() for p in root.rglob("*") if p.is_dir())


def populate(root: Path) -> None:
    for rel, content in PREEXISTING.items():
        path = root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content)
    for name, (content, mtime) in SAMPLE_FILES.items():
        path = root / name
        path.write_text(content)
        os.utime(path, (mtime.timestamp(), mtime.timestamp()))


def run(root: Path, *flags: str) -> subprocess.CompletedProcess:
    cmd = [sys.executable, str(SORTER), str(root), *flags]
    print(f"\n$ file-sorter <sandbox> {' '.join(flags)}".rstrip())
    proc = subprocess.run(cmd, capture_output=True, text=True)
    for line in (proc.stdout + proc.stderr).splitlines():
        print(f"    {line}")
    return proc


def diff(expected, actual) -> str:
    return f"expected: {expected}\nactual:   {actual}"


def scenario_round_trip(root: Path, c: Checker) -> None:
    print("\n== Scenario 1: dry-run, apply --by-month, undo ==")
    original = files(root)
    original_dirs = dirs(root)

    proc = run(root, "--dry-run")
    c.check(proc.returncode == 0, "dry-run exits 0")
    c.check(files(root) == original and dirs(root) == original_dirs,
            "dry-run leaves the sandbox unchanged")
    c.check(not (root / LOG_NAME).exists(), "dry-run writes no log")

    proc = run(root)
    c.check("[dry-run]" in proc.stdout and files(root) == original,
            "no flags behaves as dry-run")

    proc = run(root, "--apply", "--by-month")
    c.check(proc.returncode == 0, "apply exits 0")
    after = files(root)
    c.check(after == EXPECTED_AFTER_APPLY, "files land in Category/YYYY-MM/",
            diff(EXPECTED_AFTER_APPLY, after))
    c.check((root / "Documents/2026-11/notes.txt").read_text() == "user's own notes",
            "pre-existing notes.txt was not overwritten")
    c.check((root / LOG_NAME).exists(), "apply writes the log")

    sorted_state = files(root)
    proc = run(root, "--undo")
    c.check(proc.returncode == 0 and files(root) == sorted_state,
            "undo without --apply only previews")

    proc = run(root, "--undo", "--apply")
    c.check(proc.returncode == 0, "undo exits 0")
    restored = files(root)
    c.check(restored == original, "every file is back at its original path",
            diff(original, restored))
    expected_dirs = ["Documents", "Documents/2026-11"]
    c.check(dirs(root) == expected_dirs,
            "empty category/month folders removed; folder with user file kept",
            diff(expected_dirs, dirs(root)))
    c.check(not (root / LOG_NAME).exists(), "log removed after full undo")


def scenario_new_file_blocks_cleanup(root: Path, c: Checker) -> None:
    print("\n== Scenario 2: file added after sorting keeps its folder ==")
    original = files(root)
    run(root, "--apply", "--by-month")
    (root / "Images/2026-11/added-later.png").write_text("new")

    proc = run(root, "--undo", "--apply")
    c.check(proc.returncode == 0, "undo exits 0")
    expected = dict(original, **{"Images/2026-11/added-later.png": "new"})
    c.check(files(root) == expected, "sorted files restored, new file left in place",
            diff(expected, files(root)))
    expected_dirs = ["Documents", "Documents/2026-11", "Images", "Images/2026-11"]
    c.check(dirs(root) == expected_dirs,
            "Images/2026-11 and Images kept; all other created folders removed",
            diff(expected_dirs, dirs(root)))


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--keep", action="store_true",
                        help="don't delete the sandbox folder afterwards")
    args = parser.parse_args()

    sandbox = Path(tempfile.mkdtemp(prefix="file-sorter-sandbox-")).resolve()
    print(f"Sandbox: {sandbox}")
    checker = Checker()
    try:
        round_trip = sandbox / "round-trip"
        round_trip.mkdir()
        populate(round_trip)
        scenario_round_trip(round_trip, checker)

        new_file = sandbox / "new-file"
        new_file.mkdir()
        populate(new_file)
        scenario_new_file_blocks_cleanup(new_file, checker)
    finally:
        if args.keep:
            print(f"\nKept sandbox at {sandbox}")
        else:
            shutil.rmtree(sandbox, ignore_errors=True)
            print("\nSandbox removed.")

    if checker.failures:
        print(f"{checker.failures} check(s) FAILED")
        return 1
    print("All sandbox checks passed.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
