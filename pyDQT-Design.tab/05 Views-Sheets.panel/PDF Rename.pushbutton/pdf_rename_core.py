# -*- coding: utf-8 -*-
"""Rule engine for DQT PDF Rename.

Pure Python (no Revit, no WPF) so it can be tested outside Revit; works in
IronPython 2.7 and CPython 3.

Rules, applied to each file's name (without its extension, which is kept)
in this order:
  1. Find / Replace  (plain text or regular expression, optional ignore case)
  2. Pattern         tokens filled in, e.g. "{sheet_number}_{sheet_name}"
  3. Case            keep / UPPER / lower / Title
  4. Spaces          replaced by a given text (empty = keep spaces)
  5. Clean-up        characters Windows forbids become "_"
"""
import io
import os
import re
import datetime

ILLEGAL = re.compile(r'[\\/:*?"<>|\x00-\x1f]')
TOKEN = re.compile(r"\{([^{}]+)\}")
CASES = ("keep", "upper", "lower", "title")

# token -> description, in the order the UI lists them
TOKENS = [
    ("{name}", "file name after Find / Replace"),
    ("{n}", "running number (Start / Digits)"),
    ("{sheet_number}", "number of the sheet found in the file name"),
    ("{sheet_name}", "name of that sheet"),
    ("{revision}", "current revision of that sheet"),
    ("{revision_date}", "current revision date of that sheet"),
    ("{p:Parameter}", "any parameter of that sheet, e.g. {p:Drawn By}"),
    ("{project_number}", "Project Information - Project Number"),
    ("{project_name}", "Project Information - Project Name"),
    ("{date}", "today, yyyyMMdd"),
]
SHEET_TOKENS = ("sheet_number", "sheet_name", "revision", "revision_date")

# statuses; only OK and CASE rows are renamed
OK = "OK"
CASE_ONLY = "OK (case only)"
UNCHANGED = "Unchanged"
DUPLICATE = "Duplicate new name"
EXISTS = "A file with the new name already exists"
NO_SHEET = "No sheet number found in the file name"
EMPTY = "New name is empty"
BAD_TOKEN = "Unknown token"
BAD_REGEX = "Invalid regular expression"


class Row(object):
    """One PDF in the preview. Attributes are bound by the WPF grid."""

    def __init__(self, path):
        self.path = path
        self.folder = os.path.dirname(path)
        self.old_name = os.path.basename(path)
        self.ext = os.path.splitext(self.old_name)[1]   # kept as is
        self.new_name = self.old_name
        self.sheet = ""
        self.status = UNCHANGED
        self.kind = "same"     # ok / same / error  (row colour in the grid)

    @property
    def new_path(self):
        return os.path.join(self.folder, self.new_name)

    @property
    def will_rename(self):
        return self.status in (OK, CASE_ONLY)


def _natural_key(s):
    return [int(t) if t.isdigit() else t.lower() for t in re.split(r"(\d+)", s)]


# file-type choices: label -> extensions ("*" = every file)
FILE_TYPES = [
    ("PDF (*.pdf)", (".pdf",)),
    ("CAD (*.dwg, *.dxf)", (".dwg", ".dxf")),
    ("DWG (*.dwg)", (".dwg",)),
    ("DXF (*.dxf)", (".dxf",)),
    ("PDF + CAD (*.pdf, *.dwg, *.dxf)", (".pdf", ".dwg", ".dxf")),
    ("All files (*.*)", ("*",)),
]


def _wanted(name, exts):
    if name.startswith("~dqt_") or name == LOG_NAME:
        return False
    return "*" in exts or os.path.splitext(name)[1].lower() in exts


def list_pdfs(folder, subfolders=False, exts=(".pdf",)):
    """Full paths of the files with these extensions in folder, natural-sorted."""
    exts = tuple(e.lower() for e in exts)
    out = []
    if not folder or not os.path.isdir(folder):
        return out
    if subfolders:
        for root, _dirs, files in os.walk(folder):
            for f in files:
                if _wanted(f, exts):
                    out.append(os.path.join(root, f))
    else:
        for f in os.listdir(folder):
            p = os.path.join(folder, f)
            if _wanted(f, exts) and os.path.isfile(p):
                out.append(p)
    out.sort(key=lambda p: (_natural_key(os.path.dirname(p)), _natural_key(os.path.basename(p))))
    return out


def match_sheet(stem, sheets):
    """The sheet whose number appears in stem as a whole word (not inside a
    longer number/word); the longest number wins (A-101 beats 101).
    sheets: list of dicts with at least "sheet_number"."""
    s = stem.lower()
    best = None
    for sh in sheets:
        num = (sh.get("sheet_number") or "").strip().lower()
        if not num or (best is not None and len(num) <= len(best["sheet_number"].strip())):
            continue
        for m in re.finditer(re.escape(num), s):
            a, b = m.start(), m.end()
            before = s[a - 1] if a > 0 else ""
            after = s[b] if b < len(s) else ""
            if not before.isalnum() and not after.isalnum():
                best = sh
                break
    return best


def _apply_case(text, case):
    if case == "upper":
        return text.upper()
    if case == "lower":
        return text.lower()
    if case == "title":
        return " ".join(w[:1].upper() + w[1:].lower() for w in text.split(" "))
    return text


def build_preview(paths, opts, sheets=None, project=None, today=None):
    """Rows with the new name and status for every path.

    opts keys: pattern, find, replace, regex, ignore_case, case, spaces,
               start, digits
    sheets   : list of dicts: sheet_number, sheet_name, revision,
               revision_date, and optionally "param": callable(name) -> str
    project  : dict: project_number, project_name
    """
    sheets = sheets or []
    project = project or {}
    pattern = opts.get("pattern") or "{name}"
    find = opts.get("find") or ""
    replace = opts.get("replace") or ""
    case = opts.get("case") or "keep"
    spaces = opts.get("spaces")
    try:
        start = int(opts.get("start", 1))
    except (TypeError, ValueError):
        start = 1
    try:
        digits = max(1, min(6, int(opts.get("digits", 2))))
    except (TypeError, ValueError):
        digits = 2
    today = today or datetime.date.today()

    rx = None
    rx_error = None
    if find:
        flags = re.IGNORECASE if opts.get("ignore_case") else 0
        try:
            rx = re.compile(find if opts.get("regex") else re.escape(find), flags)
        except re.error as e:
            rx_error = str(e)

    needs_sheet = any(t.lower() in SHEET_TOKENS or t.lower().startswith("p:")
                      for t in TOKEN.findall(pattern))

    rows = []
    for i, path in enumerate(paths):
        row = Row(path)
        rows.append(row)
        stem = os.path.splitext(row.old_name)[0]
        if rx_error:
            row.status, row.kind = BAD_REGEX + ": " + rx_error, "error"
            continue
        if rx is not None:
            # regex replacement uses \1 / \g<name>; plain text is literal
            repl = replace if opts.get("regex") else replace.replace("\\", "\\\\")
            try:
                stem = rx.sub(repl, stem)
            except (re.error, IndexError) as e:
                row.status, row.kind = BAD_REGEX + ": " + str(e), "error"
                continue

        sheet = match_sheet(os.path.splitext(row.old_name)[0], sheets) if sheets else None
        if sheet is not None:
            row.sheet = "{0} - {1}".format(sheet.get("sheet_number", ""), sheet.get("sheet_name", ""))
        if needs_sheet and sheet is None:
            row.status, row.kind = NO_SHEET, "error"
            continue

        values = {
            "name": stem,
            "n": str(start + i).zfill(digits),
            "date": today.strftime("%Y%m%d"),
            "project_number": project.get("project_number", ""),
            "project_name": project.get("project_name", ""),
        }
        if sheet is not None:
            for k in SHEET_TOKENS:
                values[k] = sheet.get(k, "") or ""
        unknown = []

        def fill(m):
            key = m.group(1)
            low = key.lower()
            if low in values:
                return values[low]
            if low.startswith("p:") and sheet is not None and sheet.get("param"):
                v = sheet["param"](key[2:].strip())
                if v is not None:
                    return v
            unknown.append(m.group(0))
            return m.group(0)

        new = TOKEN.sub(fill, pattern)
        if unknown:
            row.status, row.kind = BAD_TOKEN + ": " + ", ".join(unknown), "error"
            continue
        new = _apply_case(new, case)
        if spaces is not None and spaces != "":
            new = new.replace(" ", spaces)
        new = ILLEGAL.sub("_", new).strip().rstrip(". ")
        if not new:
            row.status, row.kind = EMPTY, "error"
            continue
        row.new_name = new + row.ext
        row.status, row.kind = OK, "ok"

    _check_conflicts(rows)
    return rows


def _check_conflicts(rows):
    """Mark unchanged names, duplicate new names and clashes with files
    that stay where they are. Windows compares names without case."""
    seen = {}
    for r in rows:
        if r.status != OK:
            continue
        if r.new_name == r.old_name:
            r.status, r.kind = UNCHANGED, "same"
            continue
        if r.new_name.lower() == r.old_name.lower():
            r.status = CASE_ONLY
        seen.setdefault(r.new_path.lower(), []).append(r)
    for group in seen.values():
        if len(group) > 1:
            for r in group:
                r.status, r.kind = DUPLICATE, "error"
    # A name already on disk is free only if that file is itself renamed
    # away. Blocking one row can block the next, so repeat until stable.
    changed = True
    while changed:
        changed = False
        leaving = set(r.path.lower() for r in rows if r.status == OK)
        for r in rows:
            if r.status == OK and os.path.exists(r.new_path) \
                    and r.new_path.lower() not in leaving:
                r.status, r.kind = EXISTS, "error"
                changed = True


LOG_NAME = "_dqt_pdf_rename_log.txt"


def rename(rows, log_folder):
    """Rename every OK row in two steps (old -> temp -> new) so names can
    be swapped. Writes an undo log in log_folder. Returns (done, errors)."""
    todo = [r for r in rows if r.will_rename]
    errors = []
    temps = []
    for k, r in enumerate(todo):
        tmp = os.path.join(r.folder, "~dqt_tmp_{0}_{1}{2}".format(os.getpid(), k, r.ext))
        try:
            os.rename(r.path, tmp)
            temps.append((r, tmp))
        except Exception as e:
            errors.append("{0}: {1}".format(r.old_name, e))
    done = []
    for r, tmp in temps:
        try:
            os.rename(tmp, r.new_path)
            done.append(r)
        except Exception as e:
            errors.append("{0}: {1}".format(r.old_name, e))
            try:
                os.rename(tmp, r.path)   # put it back
            except Exception:
                errors.append("{0}: left as {1}".format(r.old_name, os.path.basename(tmp)))
    if done:
        try:
            with io.open(os.path.join(log_folder, LOG_NAME), "w", encoding="utf-8") as f:
                for r in done:
                    f.write(u"{0}\t{1}\n".format(r.new_path, r.path))
        except Exception as e:
            errors.append("Undo log not written: {0}".format(e))
    return done, errors


def undo(log_folder):
    """Revert the last rename logged in log_folder. Returns (count, errors)."""
    log = os.path.join(log_folder, LOG_NAME)
    if not os.path.isfile(log):
        return 0, ["No rename to undo in this folder."]
    pairs = []
    with io.open(log, "r", encoding="utf-8") as f:
        for line in f:
            parts = line.rstrip("\r\n").split("\t")
            if len(parts) == 2:
                pairs.append(parts)
    count, errors, temps = 0, [], []
    for k, (new, old) in enumerate(pairs):
        if not os.path.isfile(new):
            errors.append("{0}: not found".format(os.path.basename(new)))
            continue
        tmp = os.path.join(os.path.dirname(new), "~dqt_undo_{0}_{1}{2}".format(os.getpid(), k, os.path.splitext(new)[1]))
        try:
            os.rename(new, tmp)
            temps.append((tmp, new, old))
        except Exception as e:
            errors.append("{0}: {1}".format(os.path.basename(new), e))
    for tmp, new, old in temps:
        if os.path.exists(old):
            os.rename(tmp, new)
            errors.append("{0}: {1} exists again".format(os.path.basename(new), os.path.basename(old)))
            continue
        try:
            os.rename(tmp, old)
            count += 1
        except Exception as e:
            os.rename(tmp, new)
            errors.append("{0}: {1}".format(os.path.basename(new), e))
    if not errors:
        try:
            os.remove(log)
        except Exception:
            pass
    return count, errors
