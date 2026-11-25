#!/usr/bin/env python3
"""file-sorter: sort the top-level files in a folder into category subfolders.

Runs as a dry run by default. Pass --apply to actually move files.
Every applied sort is logged to .file-sorter-log.json so it can be undone.
"""

from __future__ import annotations

import argparse
import json
import shutil
import sys
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

LOG_NAME = ".file-sorter-log.json"
LOG_VERSION = 1

RECEIPT_KEYWORDS = ("receipt", "invoice", "bill", "statement")

# Order matters only for readability; extensions are unique across categories.
EXTENSION_CATEGORIES = {
    "Images": {".jpg", ".jpeg", ".png", ".webp", ".heic", ".gif"},
    "Documents": {".pdf", ".doc", ".docx", ".txt", ".md"},
    "Spreadsheets": {".csv", ".xlsx", ".xls"},
    "Archives": {".zip", ".tar", ".gz", ".rar"},
}
RECEIPTS = "Receipts"
MISC = "Misc"
CATEGORIES = (RECEIPTS, *EXTENSION_CATEGORIES, MISC)


@dataclass(frozen=True)
class Move:
    source: Path
    destination: Path


# --------------------------------------------------------------------------- #
# Planning
# --------------------------------------------------------------------------- #

def categorize(filename: str) -> str:
    """Return the category folder name for a file name.

    Receipt keywords win over extensions, so "invoice.pdf" goes to Receipts.
    """
    lower = filename.lower()
    if any(keyword in lower for keyword in RECEIPT_KEYWORDS):
        return RECEIPTS
    suffix = Path(lower).suffix
    for category, extensions in EXTENSION_CATEGORIES.items():
        if suffix in extensions:
            return category
    return MISC


def month_folder(path: Path) -> str:
    """YYYY-MM of the file's last-modified time (local time)."""
    return datetime.fromtimestamp(path.stat().st_mtime).strftime("%Y-%m")


def unique_destination(dest: Path, reserved: set[Path]) -> Path:
    """Return dest, or dest with _1, _2, ... before the extension if taken.

    A name is taken if it exists on disk or was already claimed earlier in
    the same plan (``reserved``).
    """
    if not dest.exists() and dest not in reserved:
        return dest
    stem, suffix = dest.stem, dest.suffix
    counter = 1
    while True:
        candidate = dest.with_name(f"{stem}_{counter}{suffix}")
        if not candidate.exists() and candidate not in reserved:
            return candidate
        counter += 1


def iter_sortable_files(target: Path):
    """Yield top-level regular files, skipping hidden files and symlinks."""
    for entry in sorted(target.iterdir()):
        if entry.name.startswith("."):
            continue
        if entry.is_symlink() or not entry.is_file():
            continue
        yield entry


def plan_moves(target: Path, by_month: bool = False) -> list[Move]:
    """Work out every move without touching the filesystem."""
    target = Path(target)
    reserved: set[Path] = set()
    moves: list[Move] = []
    for source in iter_sortable_files(target):
        folder = target / categorize(source.name)
        if by_month:
            folder = folder / month_folder(source)
        destination = unique_destination(folder / source.name, reserved)
        reserved.add(destination)
        moves.append(Move(source, destination))
    return moves


# --------------------------------------------------------------------------- #
# Log handling
# --------------------------------------------------------------------------- #

def log_path(target: Path) -> Path:
    return Path(target) / LOG_NAME


def load_log(target: Path) -> dict:
    path = log_path(target)
    if not path.exists():
        return {"version": LOG_VERSION, "runs": []}
    with path.open("r", encoding="utf-8") as fh:
        data = json.load(fh)
    if not isinstance(data, dict) or not isinstance(data.get("runs"), list):
        raise ValueError(f"{path} is not a valid file-sorter log")
    return data


def save_log(target: Path, data: dict) -> None:
    path = log_path(target)
    if not data["runs"]:
        if path.exists():
            path.unlink()
        return
    tmp = path.with_name(path.name + ".tmp")
    with tmp.open("w", encoding="utf-8") as fh:
        json.dump(data, fh, indent=2)
        fh.write("\n")
    tmp.replace(path)


def _rel(path: Path, target: Path) -> str:
    return path.relative_to(target).as_posix()


# --------------------------------------------------------------------------- #
# Apply / undo
# --------------------------------------------------------------------------- #

def _missing_parents(folder: Path, target: Path) -> list[Path]:
    """Folders between target and folder that don't exist yet, outermost first."""
    missing = []
    current = folder
    while current != target and not current.exists():
        missing.append(current)
        current = current.parent
    return list(reversed(missing))


def apply_moves(target: Path, moves: list[Move]) -> dict:
    """Perform the moves and append a run to the log.

    The log is written even if a move fails part-way, so whatever was moved
    can still be undone.
    """
    target = Path(target)
    run = {
        "timestamp": datetime.now().isoformat(timespec="seconds"),
        "moves": [],
        "created_dirs": [],
    }
    data = load_log(target)
    try:
        for move in moves:
            for folder in _missing_parents(move.destination.parent, target):
                folder.mkdir()
                run["created_dirs"].append(_rel(folder, target))
            # Re-check right before moving in case something changed.
            if move.destination.exists():
                raise FileExistsError(f"Refusing to overwrite {move.destination}")
            shutil.move(str(move.source), str(move.destination))
            run["moves"].append(
                [_rel(move.source, target), _rel(move.destination, target)]
            )
    finally:
        if run["moves"] or run["created_dirs"]:
            data["runs"].append(run)
            save_log(target, data)
    return run


@dataclass
class UndoResult:
    restored: list[tuple[Path, Path]]   # (current location, original location)
    skipped: list[tuple[Path, Path, str]]
    removed_dirs: list[Path]


def _is_strictly_inside(path: Path, target: Path) -> bool:
    """True if path resolves to somewhere below target (never target itself)."""
    try:
        resolved = path.resolve()
    except OSError:
        return False
    return resolved != target and target in resolved.parents


def destination_parent_dirs(target: Path, dest_rels) -> list[Path]:
    """Every folder between target and each destination, deepest first.

    For "Receipts/2026-11/a.pdf" this yields Receipts/2026-11 and Receipts.
    The target folder itself is never included.
    """
    folders: set[Path] = set()
    for dst_rel in dest_rels:
        folder = (target / dst_rel).parent
        while folder != target and target in folder.parents:
            folders.add(folder)
            folder = folder.parent
    return sorted(folders, key=lambda p: (len(p.parts), p.as_posix()), reverse=True)


def undo_last_run(target: Path, dry_run: bool = True) -> UndoResult:
    """Move files from the most recent run back, then remove empty folders.

    After restoring, every folder that held a destination of this run (and
    each of its ancestors below ``target``) is removed, deepest first, if it
    exists, is strictly inside ``target`` and is completely empty. Folders
    that still contain anything are left untouched.
    """
    target = Path(target).resolve()
    data = load_log(target)
    if not data["runs"]:
        raise FileNotFoundError(f"No sort history found in {log_path(target)}")
    run = data["runs"][-1]

    result = UndoResult([], [], [])
    remaining_moves = []
    for src_rel, dst_rel in reversed(run["moves"]):
        original, current = target / src_rel, target / dst_rel
        if not (_is_strictly_inside(original, target)
                and _is_strictly_inside(current, target)):
            result.skipped.append((current, original, "path is outside the target folder"))
            continue
        if not current.exists():
            result.skipped.append((current, original, "no longer exists"))
            continue
        if original.exists():
            result.skipped.append((current, original, "original path is occupied"))
            remaining_moves.append([src_rel, dst_rel])
            continue
        if not dry_run:
            original.parent.mkdir(parents=True, exist_ok=True)
            shutil.move(str(current), str(original))
        result.restored.append((current, original))

    restored_now = {cur for cur, _ in result.restored}
    removed: set[Path] = set()
    for folder in destination_parent_dirs(target, (d for _, d in run["moves"])):
        if folder.is_symlink() or not folder.is_dir():
            continue
        if not _is_strictly_inside(folder, target):
            continue
        if dry_run:
            # Empty once restorable files and removable subfolders are gone?
            empty = all(p in restored_now or p in removed for p in folder.iterdir())
        else:
            empty = not any(folder.iterdir())
        if empty:
            if not dry_run:
                folder.rmdir()
            removed.add(folder)
            result.removed_dirs.append(folder)

    if not dry_run:
        if remaining_moves:
            # Keep the entries we could not restore so the user can retry.
            run["moves"] = list(reversed(remaining_moves))
            run["created_dirs"] = [
                d for d in run.get("created_dirs", []) if (target / d).is_dir()
            ]
        else:
            data["runs"].pop()
        save_log(target, data)
    return result


# --------------------------------------------------------------------------- #
# CLI
# --------------------------------------------------------------------------- #

def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="file-sorter",
        description=(
            "Sort top-level files into Receipts, Images, Documents, "
            "Spreadsheets, Archives and Misc. Dry run by default."
        ),
    )
    parser.add_argument("directory", type=Path, help="folder to sort")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument(
        "--apply",
        action="store_true",
        help="actually move files (default is a dry-run preview)",
    )
    mode.add_argument(
        "--dry-run",
        action="store_true",
        default=True,
        help="preview only; this is the default unless --apply is given",
    )
    parser.add_argument(
        "--by-month",
        action="store_true",
        help="nest files in Category/YYYY-MM/ by last-modified date",
    )
    parser.add_argument(
        "--undo",
        action="store_true",
        help="reverse the most recent applied sort (combine with --apply to execute)",
    )
    return parser


def main(argv: list[str] | None = None, out=None) -> int:
    out = out or sys.stdout
    args = build_parser().parse_args(argv)
    dry_run = not args.apply
    target: Path = args.directory.expanduser().resolve()

    def say(msg: str = "") -> None:
        print(msg, file=out)

    if not target.is_dir():
        say(f"error: {target} is not a directory")
        return 2

    prefix = "[dry-run] " if dry_run else ""

    if args.undo:
        if args.by_month:
            say("note: --by-month is ignored with --undo")
        try:
            result = undo_last_run(target, dry_run=dry_run)
        except (FileNotFoundError, ValueError) as exc:
            say(f"error: {exc}")
            return 1
        for current, original in result.restored:
            say(f"{prefix}restore {_rel(current, target)} -> {_rel(original, target)}")
        for current, original, reason in result.skipped:
            say(f"{prefix}skip {_rel(current, target)}: {reason}")
        for folder in result.removed_dirs:
            say(f"{prefix}remove empty folder {_rel(folder, target)}/")
        verb = "Would restore" if dry_run else "Restored"
        say(f"{verb} {len(result.restored)} file(s), skipped {len(result.skipped)}.")
        if dry_run:
            say("Run again with --apply to perform the undo.")
        return 0

    moves = plan_moves(target, by_month=args.by_month)
    if not moves:
        say("Nothing to sort.")
        return 0
    for move in moves:
        say(f"{prefix}{_rel(move.source, target)} -> {_rel(move.destination, target)}")

    if dry_run:
        say(f"Would move {len(moves)} file(s). Run again with --apply to move them.")
        return 0

    try:
        apply_moves(target, moves)
    except OSError as exc:
        say(f"error: {exc}")
        say(f"Partial progress was logged to {LOG_NAME}; use --undo --apply to revert.")
        return 1
    say(f"Moved {len(moves)} file(s). Log written to {LOG_NAME}.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
