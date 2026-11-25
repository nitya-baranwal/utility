# file-sorter

Sort the top-level files in a folder into category subfolders. Python 3 standard library only, no install step.

**It runs as a preview by default.** Nothing moves until you pass `--apply`.

## Categories

| Folder         | Rule                                                              |
| -------------- | ----------------------------------------------------------------- |
| `Receipts`     | name contains `receipt`, `invoice`, `bill` or `statement` (any case). This is checked before the extension, so `invoice.pdf` goes here |
| `Images`       | `.jpg .jpeg .png .webp .heic .gif`                                |
| `Documents`    | `.pdf .doc .docx .txt .md`                                        |
| `Spreadsheets` | `.csv .xlsx .xls`                                                 |
| `Archives`     | `.zip .tar .gz .rar`                                              |
| `Misc`         | everything else                                                   |

Hidden files (names starting with `.`), subfolders and symlinks are left alone.

## Usage

```bash
# Preview what would happen (the default; changes nothing)
python3 file_sorter.py ~/Downloads

# Sort for real
python3 file_sorter.py ~/Downloads --apply

# Nest by last-modified month: Images/2025-03/photo.jpg
python3 file_sorter.py ~/Downloads --by-month --apply

# Preview an undo of the most recent sort, then run it
python3 file_sorter.py ~/Downloads --undo
python3 file_sorter.py ~/Downloads --undo --apply
```

## Safety

- **No overwrites.** If `Documents/notes.txt` already exists, the incoming file becomes `notes_1.txt`, then `notes_2.txt`, and so on.
- **History log.** Each `--apply` adds a run to `.file-sorter-log.json` in the target folder. The run lists every `[source, destination]` pair (paths relative to the folder) and every folder the sort created.
- **Undo.** `--undo --apply` moves the files from the most recent run back to where they were. Then it cleans up folders. It looks at every folder that held a sorted file and every folder above it, up to but not including the target folder (for example `Receipts/2026-11`, then `Receipts`). Working from the deepest folder up, it deletes each one only if it is completely empty. A folder that still holds any file or subfolder is kept, including one you added after sorting. Run undo again to undo the run before that. A file is skipped, and stays in the log, if something now sits at its original path. When every run has been undone, the log file is deleted.
- If a move fails partway through, the moves that already happened are still logged, so you can undo them.

## Tests

```bash
python3 -m unittest discover -s tests -v
```

Each test runs in its own `tempfile.TemporaryDirectory`, so no real folder is touched.

### Sandbox end-to-end check

```bash
python3 scripts/sandbox_test.py          # run, then delete the sandbox
python3 scripts/sandbox_test.py --keep   # keep the sandbox folder to look around
```

The script makes a new temporary folder and fills it with sample files: `invoice_oct.pdf`, `photo.png`, `notes.txt`, `budget.csv`, files from several months, and a `Documents/2026-11/notes.txt` that already exists so name clashes get tested. It runs the real CLI through `--dry-run`, `--apply --by-month` and `--undo --apply`, and checks the folder after each step. A second run adds a file after sorting and checks that its folder is kept on undo. It prints PASS or FAIL for each check and exits non-zero if any check fails. It only works inside the folder it creates.
