# -*- coding: utf-8 -*-
__title__ = "PDF/CAD\nRename"
__doc__ = """Batch-rename PDF and CAD (DWG/DXF) files in a folder by rules.

Find / Replace (text or regex), a name pattern with tokens such as
{sheet_number}, {sheet_name}, {revision}, {n} or any sheet parameter
{p:Name}, letter case and space replacement. Preview before renaming;
the last rename in a folder can be undone.
"""
__author__ = "Dang Quoc Truong - DQT"
try: __import__("dqt_usage").log_use(__file__)  # pyDQT usage log
except Exception: pass

import io
import os
import re
import datetime

# ==========================================================================
# RULE ENGINE - pure Python (no Revit, no WPF), testable outside Revit.
# Rule engine for DQT PDF Rename.
# 
# Pure Python (no Revit, no WPF) so it can be tested outside Revit; works in
# IronPython 2.7 and CPython 3.
# 
# Rules, applied to each file's name (without its extension, which is kept)
# in this order:
#   1. Find / Replace  (plain text or regular expression, optional ignore case)
#   2. Pattern         tokens filled in, e.g. "{sheet_number}_{sheet_name}"
#   3. Case            keep / UPPER / lower / Title
#   4. Spaces          replaced by a given text (empty = keep spaces)
#   5. Clean-up        characters Windows forbids become "_"
# ==========================================================================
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
# ================================ END RULE ENGINE =========================


import clr
clr.AddReference("PresentationFramework")
clr.AddReference("PresentationCore")
clr.AddReference("WindowsBase")

from System.IO import MemoryStream
from System.Text import Encoding
from System.Windows.Markup import XamlReader
from System.Windows import MessageBox, MessageBoxButton, MessageBoxResult
from System.Collections.Generic import List

import Autodesk.Revit.DB as DB
from pyrevit import revit, forms, script

TOOL_NAME = "PDF / CAD Rename"
CASE_LABELS = ("Keep", "UPPER", "lower", "Title")


def _open_help_page(html_filename):
    """Open this tool's page from the panel's _Views-Sheets_Help folder.
    Returns False if the caller should fall back to the in-app text."""
    try:
        panel_dir = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        path = os.path.join(panel_dir, "_Views-Sheets_Help", html_filename)
        if not os.path.isfile(path):
            return False
        os.startfile(path)
        return True
    except Exception:
        return False


HELP_TEXT = (
    "PDF / CAD Rename\n\n"
    "1. Pick the folder and the file type (PDF, DWG, DXF...).\n"
    "2. Set the rules: Find / Replace, Pattern (tokens), Case, Spaces.\n"
    "3. Check the preview (red rows are skipped), then Rename.\n\n"
    "Tokens: {name} {n} {sheet_number} {sheet_name} {revision} "
    "{revision_date} {p:Parameter} {project_number} {project_name} {date}.\n"
    "Sheet tokens need the sheet number to appear in the file name.\n"
    "Undo last reverts the last rename made in the folder."
)


# --------------------------------------------------------------------------
# Revit data (sheets, project) - optional: works without an open model
# --------------------------------------------------------------------------
def _param_text(elem, name):
    try:
        p = elem.LookupParameter(name)
        if p is None or not p.HasValue:
            return None if p is None else ""
        if p.StorageType == DB.StorageType.String:
            return p.AsString() or ""
        return p.AsValueString() or ""
    except Exception:
        return None


def _bip_text(elem, bip):
    try:
        p = elem.get_Parameter(bip)
        if p is None:
            return ""
        return (p.AsString() or p.AsValueString() or "") if p.HasValue else ""
    except Exception:
        return ""


def collect_revit_data():
    doc = None
    try:
        doc = revit.doc
    except Exception:
        pass
    if doc is None:
        return [], {}
    sheets = []
    for s in DB.FilteredElementCollector(doc).OfClass(DB.ViewSheet):
        try:
            if s.IsPlaceholder:
                continue
        except Exception:
            pass
        sheets.append({
            "sheet_number": s.SheetNumber or "",
            "sheet_name": s.Name or "",
            "revision": _bip_text(s, DB.BuiltInParameter.SHEET_CURRENT_REVISION),
            "revision_date": _bip_text(s, DB.BuiltInParameter.SHEET_CURRENT_REVISION_DATE),
            "param": (lambda name, _s=s: _param_text(_s, name)),
        })
    project = {}
    try:
        pi = doc.ProjectInformation
        project = {"project_number": pi.Number or "", "project_name": pi.Name or ""}
    except Exception:
        pass
    return sheets, project


# --------------------------------------------------------------------------
# UI
# --------------------------------------------------------------------------
XAML = """<Window
    xmlns="http://schemas.microsoft.com/winfx/2006/xaml/presentation"
    xmlns:x="http://schemas.microsoft.com/winfx/2006/xaml"
    Title="%%TITLE%%" Height="720" Width="980" MinHeight="560" MinWidth="820"
    WindowStartupLocation="CenterScreen" Background="#FFFFFF">
  <Window.Resources>
    <Style x:Key="DqtButton" TargetType="Button">
      <Setter Property="Background" Value="#F0CC88"/>
      <Setter Property="Foreground" Value="#5D4E37"/>
      <Setter Property="BorderBrush" Value="#D4B87A"/>
      <Setter Property="BorderThickness" Value="1"/>
      <Setter Property="Padding" Value="14,6"/>
      <Setter Property="Margin" Value="4"/>
      <Setter Property="FontWeight" Value="SemiBold"/>
      <Setter Property="Cursor" Value="Hand"/>
      <Setter Property="Template">
        <Setter.Value>
          <ControlTemplate TargetType="Button">
            <Border x:Name="bd" CornerRadius="4"
                    Background="{TemplateBinding Background}"
                    BorderBrush="{TemplateBinding BorderBrush}"
                    BorderThickness="{TemplateBinding BorderThickness}">
              <ContentPresenter HorizontalAlignment="Center" VerticalAlignment="Center"
                                Margin="{TemplateBinding Padding}"/>
            </Border>
            <ControlTemplate.Triggers>
              <Trigger Property="IsMouseOver" Value="True">
                <Setter TargetName="bd" Property="Background" Value="#E4D2A8"/>
              </Trigger>
              <Trigger Property="IsPressed" Value="True">
                <Setter TargetName="bd" Property="Background" Value="#D4B87A"/>
              </Trigger>
              <Trigger Property="IsEnabled" Value="False">
                <Setter TargetName="bd" Property="Opacity" Value="0.5"/>
              </Trigger>
            </ControlTemplate.Triggers>
          </ControlTemplate>
        </Setter.Value>
      </Setter>
    </Style>
    <Style x:Key="Lbl" TargetType="TextBlock">
      <Setter Property="Foreground" Value="#5D4E37"/>
      <Setter Property="FontWeight" Value="SemiBold"/>
      <Setter Property="VerticalAlignment" Value="Center"/>
      <Setter Property="Margin" Value="0,0,8,0"/>
    </Style>
    <Style TargetType="TextBox">
      <Setter Property="Height" Value="26"/>
      <Setter Property="BorderBrush" Value="#E0E0E0"/>
      <Setter Property="VerticalContentAlignment" Value="Center"/>
    </Style>
  </Window.Resources>

  <Grid>
    <Grid.RowDefinitions>
      <RowDefinition Height="Auto"/>
      <RowDefinition Height="Auto"/>
      <RowDefinition Height="*"/>
      <RowDefinition Height="Auto"/>
      <RowDefinition Height="Auto"/>
    </Grid.RowDefinitions>

    <Border Grid.Row="0" Background="#F0CC88" BorderBrush="#D4B87A"
            BorderThickness="0,0,0,2" Padding="16,12">
      <TextBlock Text="%%TITLE%%" Foreground="#5D4E37" FontSize="18" FontWeight="Bold"/>
    </Border>

    <StackPanel Grid.Row="1" Margin="16,12,16,4">
      <DockPanel>
        <TextBlock Text="Folder" Style="{StaticResource Lbl}" Width="80"/>
        <ComboBox x:Name="TypeCombo" DockPanel.Dock="Right" Width="210" Height="26" Margin="10,0,0,0"/>
        <CheckBox x:Name="SubCheck" DockPanel.Dock="Right" Content="Include subfolders"
                  VerticalAlignment="Center" Margin="10,0,0,0" Foreground="#333333"/>
        <Button x:Name="BrowseBtn" DockPanel.Dock="Right" Content="Browse..."
                Style="{StaticResource DqtButton}" Margin="6,0,0,0" Padding="10,3"/>
        <TextBox x:Name="FolderBox"/>
      </DockPanel>

      <Border BorderBrush="#E0E0E0" BorderThickness="1" Background="#FAF3E0"
              Padding="10,8" Margin="0,10,0,0">
        <Grid>
          <Grid.ColumnDefinitions>
            <ColumnDefinition Width="80"/>
            <ColumnDefinition Width="*"/>
            <ColumnDefinition Width="Auto"/>
            <ColumnDefinition Width="*"/>
          </Grid.ColumnDefinitions>
          <Grid.RowDefinitions>
            <RowDefinition Height="Auto"/>
            <RowDefinition Height="Auto"/>
            <RowDefinition Height="Auto"/>
          </Grid.RowDefinitions>

          <TextBlock Grid.Row="0" Grid.Column="0" Text="Find" Style="{StaticResource Lbl}"/>
          <TextBox x:Name="FindBox" Grid.Row="0" Grid.Column="1" Margin="0,0,0,6"/>
          <TextBlock Grid.Row="0" Grid.Column="2" Text="Replace with" Style="{StaticResource Lbl}" Margin="12,0,8,6"/>
          <DockPanel Grid.Row="0" Grid.Column="3" Margin="0,0,0,6">
            <CheckBox x:Name="CaseInsCheck" DockPanel.Dock="Right" Content="Ignore case"
                      VerticalAlignment="Center" Margin="8,0,0,0" Foreground="#333333"/>
            <CheckBox x:Name="RegexCheck" DockPanel.Dock="Right" Content="Regex"
                      VerticalAlignment="Center" Margin="8,0,0,0" Foreground="#333333"/>
            <TextBox x:Name="ReplaceBox"/>
          </DockPanel>

          <TextBlock Grid.Row="1" Grid.Column="0" Text="Pattern" Style="{StaticResource Lbl}"/>
          <TextBox x:Name="PatternBox" Grid.Row="1" Grid.Column="1" Margin="0,0,0,6"/>
          <TextBlock Grid.Row="1" Grid.Column="2" Text="Insert token" Style="{StaticResource Lbl}" Margin="12,0,8,6"/>
          <ComboBox x:Name="TokenCombo" Grid.Row="1" Grid.Column="3" Height="26" Margin="0,0,0,6"/>

          <TextBlock Grid.Row="2" Grid.Column="0" Text="Case" Style="{StaticResource Lbl}"/>
          <StackPanel Grid.Row="2" Grid.Column="1" Orientation="Horizontal">
            <ComboBox x:Name="CaseCombo" Width="90" Height="26"/>
            <TextBlock Text="Spaces to" Style="{StaticResource Lbl}" Margin="14,0,6,0"/>
            <TextBox x:Name="SpacesBox" Width="50" ToolTip="Leave empty to keep spaces; e.g. _ or -"/>
          </StackPanel>
          <TextBlock Grid.Row="2" Grid.Column="2" Text="Numbering {n}" Style="{StaticResource Lbl}" Margin="12,0,8,0"/>
          <StackPanel Grid.Row="2" Grid.Column="3" Orientation="Horizontal">
            <TextBlock Text="Start" Foreground="#333333" VerticalAlignment="Center" Margin="0,0,6,0"/>
            <TextBox x:Name="StartBox" Width="50"/>
            <TextBlock Text="Digits" Foreground="#333333" VerticalAlignment="Center" Margin="12,0,6,0"/>
            <TextBox x:Name="DigitsBox" Width="40"/>
          </StackPanel>
        </Grid>
      </Border>
      <TextBlock x:Name="InfoText" Foreground="#666666" FontSize="11" Margin="0,6,0,0" TextWrapping="Wrap"/>
    </StackPanel>

    <DataGrid x:Name="PreviewGrid" Grid.Row="2" Margin="16,6,16,4" AutoGenerateColumns="False"
              IsReadOnly="True" CanUserAddRows="False" HeadersVisibility="Column"
              GridLinesVisibility="Horizontal" HorizontalGridLinesBrush="#E0E0E0"
              BorderBrush="#D4B87A" Background="#FFFFFF" SelectionMode="Extended">
      <DataGrid.ColumnHeaderStyle>
        <Style TargetType="DataGridColumnHeader">
          <Setter Property="Background" Value="#F0CC88"/>
          <Setter Property="Foreground" Value="#5D4E37"/>
          <Setter Property="FontWeight" Value="SemiBold"/>
          <Setter Property="Padding" Value="6,4"/>
          <Setter Property="BorderBrush" Value="#D4B87A"/>
          <Setter Property="BorderThickness" Value="0,0,1,1"/>
        </Style>
      </DataGrid.ColumnHeaderStyle>
      <DataGrid.RowStyle>
        <Style TargetType="DataGridRow">
          <Setter Property="Foreground" Value="#333333"/>
          <Style.Triggers>
            <DataTrigger Binding="{Binding kind}" Value="error">
              <Setter Property="Background" Value="#FBE3E3"/>
            </DataTrigger>
            <DataTrigger Binding="{Binding kind}" Value="same">
              <Setter Property="Foreground" Value="#999999"/>
            </DataTrigger>
          </Style.Triggers>
        </Style>
      </DataGrid.RowStyle>
      <DataGrid.Columns>
        <DataGridTextColumn Header="Current name" Binding="{Binding old_name}" Width="2*"/>
        <DataGridTextColumn Header="New name" Binding="{Binding new_name}" Width="2*"/>
        <DataGridTextColumn Header="Sheet" Binding="{Binding sheet}" Width="*"/>
        <DataGridTextColumn Header="Status" Binding="{Binding status}" Width="*"/>
      </DataGrid.Columns>
    </DataGrid>

    <DockPanel Grid.Row="3" Margin="12,4,12,8" LastChildFill="False">
      <Button x:Name="HelpBtn" DockPanel.Dock="Left" Content="?" Width="34"
              Style="{StaticResource DqtButton}" Padding="0,6"/>
      <Button x:Name="UndoBtn" DockPanel.Dock="Left" Content="Undo last rename"
              Style="{StaticResource DqtButton}"/>
      <TextBlock x:Name="SummaryText" DockPanel.Dock="Left" Foreground="#5D4E37"
                 VerticalAlignment="Center" Margin="12,0,0,0"/>
      <Button x:Name="CloseBtn" DockPanel.Dock="Right" Content="Close" Style="{StaticResource DqtButton}"/>
      <Button x:Name="RenameBtn" DockPanel.Dock="Right" Content="Rename" Style="{StaticResource DqtButton}"/>
    </DockPanel>

    <Border Grid.Row="4" Background="#FFFFFF" BorderBrush="#E0E0E0"
            BorderThickness="0,1,0,0" Padding="12,6">
      <TextBlock Text="Dang Quoc Truong - DQT (c) 2026" Foreground="#5D4E37"
                 FontSize="11" HorizontalAlignment="Right"/>
    </Border>
  </Grid>
</Window>"""


class RenameWindow(object):
    def __init__(self):
        xaml = XAML.replace("%%TITLE%%", "DQT - " + TOOL_NAME)
        self.win = XamlReader.Load(MemoryStream(Encoding.UTF8.GetBytes(xaml)))
        f = self.win.FindName
        self.folder_box = f("FolderBox")
        self.sub_check = f("SubCheck")
        self.type_combo = f("TypeCombo")
        self.find_box = f("FindBox")
        self.replace_box = f("ReplaceBox")
        self.regex_check = f("RegexCheck")
        self.icase_check = f("CaseInsCheck")
        self.pattern_box = f("PatternBox")
        self.token_combo = f("TokenCombo")
        self.case_combo = f("CaseCombo")
        self.spaces_box = f("SpacesBox")
        self.start_box = f("StartBox")
        self.digits_box = f("DigitsBox")
        self.info_text = f("InfoText")
        self.grid = f("PreviewGrid")
        self.summary = f("SummaryText")
        self.rename_btn = f("RenameBtn")

        self.sheets, self.project = collect_revit_data()
        self.paths = []
        self.rows = []
        self._busy = True   # no previews while the controls are filled

        self.token_combo.Items.Add("(pick a token to insert)")
        for tok, desc in TOKENS:
            self.token_combo.Items.Add(tok + "   " + desc)
        self.token_combo.SelectedIndex = 0
        for label in CASE_LABELS:
            self.case_combo.Items.Add(label)
        for label, _exts in FILE_TYPES:
            self.type_combo.Items.Add(label)
        self._load_settings()
        self._busy = False

        for box in (self.find_box, self.replace_box, self.pattern_box,
                    self.spaces_box, self.start_box, self.digits_box):
            box.TextChanged += self._on_rule_changed
        for chk in (self.regex_check, self.icase_check):
            chk.Checked += self._on_rule_changed
            chk.Unchecked += self._on_rule_changed
        self.case_combo.SelectionChanged += self._on_rule_changed
        self.token_combo.SelectionChanged += self._on_token
        self.folder_box.TextChanged += self._on_folder_changed
        self.sub_check.Checked += self._on_folder_changed
        self.sub_check.Unchecked += self._on_folder_changed
        self.type_combo.SelectionChanged += self._on_folder_changed
        f("BrowseBtn").Click += self._on_browse
        f("HelpBtn").Click += self._on_help
        f("UndoBtn").Click += self._on_undo
        self.rename_btn.Click += self._on_rename
        f("CloseBtn").Click += lambda s, a: self.win.Close()
        self.win.Closing += lambda s, a: self._save_settings()

        n = len(self.sheets)
        self.info_text.Text = (
            ("Sheet tokens use the {0} sheets of the open model; ".format(n) if n else
             "No sheets found in the open model, so sheet tokens are not available; ")
            + "the sheet number must appear in the file name. "
              "Red rows are skipped; grey rows keep their name. "
              "CAD: renaming a DWG that other DWGs attach as an xref breaks that xref.")
        self._scan()

    # ---- settings (remembered between runs)
    def _load_settings(self):
        cfg = None
        try:
            cfg = script.get_config()
        except Exception:
            pass

        def get(name, default):
            try:
                v = getattr(cfg, name)
                return default if v is None else v
            except Exception:
                return default
        self.folder_box.Text = get("folder", "")
        self.sub_check.IsChecked = get("subfolders", "0") == "1"
        labels = [t[0] for t in FILE_TYPES]
        ft = get("file_type", labels[0])
        self.type_combo.SelectedIndex = labels.index(ft) if ft in labels else 0
        self.find_box.Text = get("find", "")
        self.replace_box.Text = get("replace", "")
        self.regex_check.IsChecked = get("regex", "0") == "1"
        self.icase_check.IsChecked = get("ignore_case", "1") == "1"
        self.pattern_box.Text = get("pattern", "{sheet_number}_{sheet_name}")
        try:
            self.case_combo.SelectedIndex = CASES.index(get("case", "keep"))
        except ValueError:
            self.case_combo.SelectedIndex = 0
        self.spaces_box.Text = get("spaces", "")
        self.start_box.Text = get("start", "1")
        self.digits_box.Text = get("digits", "2")

    def _save_settings(self):
        try:
            cfg = script.get_config()
            o = self._opts()
            cfg.folder = self.folder_box.Text or ""
            cfg.subfolders = "1" if self.sub_check.IsChecked else "0"
            cfg.file_type = FILE_TYPES[max(0, self.type_combo.SelectedIndex)][0]
            cfg.find = o["find"]
            cfg.replace = o["replace"]
            cfg.regex = "1" if o["regex"] else "0"
            cfg.ignore_case = "1" if o["ignore_case"] else "0"
            cfg.pattern = o["pattern"]
            cfg.case = o["case"]
            cfg.spaces = o["spaces"]
            cfg.start = self.start_box.Text or "1"
            cfg.digits = self.digits_box.Text or "2"
            script.save_config()
        except Exception:
            pass

    # ---- preview
    def _opts(self):
        ci = self.case_combo.SelectedIndex
        return {
            "pattern": self.pattern_box.Text or "",
            "find": self.find_box.Text or "",
            "replace": self.replace_box.Text or "",
            "regex": bool(self.regex_check.IsChecked),
            "ignore_case": bool(self.icase_check.IsChecked),
            "case": CASES[ci] if 0 <= ci < len(CASES) else "keep",
            "spaces": self.spaces_box.Text or "",
            "start": (self.start_box.Text or "1").strip(),
            "digits": (self.digits_box.Text or "2").strip(),
        }

    def _scan(self):
        folder = (self.folder_box.Text or "").strip()
        ti = self.type_combo.SelectedIndex
        exts = FILE_TYPES[ti][1] if 0 <= ti < len(FILE_TYPES) else (".pdf",)
        self.paths = list_pdfs(folder, bool(self.sub_check.IsChecked), exts)
        self._preview()

    def _preview(self):
        if self._busy:
            return
        self.rows = build_preview(self.paths, self._opts(), self.sheets, self.project)
        self.grid.ItemsSource = List[object](self.rows)
        n_ok = len([r for r in self.rows if r.will_rename])
        n_err = len([r for r in self.rows if r.kind == "error"])
        folder = (self.folder_box.Text or "").strip()
        if not folder:
            self.summary.Text = "Pick a folder."
        elif not os.path.isdir(folder):
            self.summary.Text = "Folder not found."
        else:
            self.summary.Text = "{0} file(s): {1} to rename, {2} skipped".format(
                len(self.rows), n_ok, n_err)
        self.rename_btn.IsEnabled = n_ok > 0

    def _on_rule_changed(self, sender, args):
        self._preview()

    def _on_folder_changed(self, sender, args):
        if not self._busy:
            self._scan()

    def _on_token(self, sender, args):
        i = self.token_combo.SelectedIndex
        if self._busy or i <= 0:
            return
        tok = TOKENS[i - 1][0]
        box = self.pattern_box
        pos = box.CaretIndex
        text = box.Text or ""
        box.Text = text[:pos] + tok + text[pos:]
        box.CaretIndex = pos + len(tok)
        self._busy = True
        self.token_combo.SelectedIndex = 0
        self._busy = False
        box.Focus()

    # ---- buttons
    def _on_browse(self, sender, args):
        try:
            folder = forms.pick_folder()
        except Exception:
            folder = None
        if folder:
            self.folder_box.Text = folder   # triggers a rescan

    def _on_help(self, sender, args):
        if _open_help_page("pdf_rename.html"):
            return
        MessageBox.Show(HELP_TEXT, "DQT - " + TOOL_NAME)

    def _on_rename(self, sender, args):
        todo = [r for r in self.rows if r.will_rename]
        if not todo:
            return
        if MessageBox.Show("Rename {0} file(s)?\n\nYou can revert it with "
                           "'Undo last rename'.".format(len(todo)),
                           "DQT - " + TOOL_NAME, MessageBoxButton.YesNo) != MessageBoxResult.Yes:
            return
        folder = (self.folder_box.Text or "").strip()
        done, errors = rename(self.rows, folder)
        self._scan()
        msg = "Renamed {0} of {1} file(s).".format(len(done), len(todo))
        if errors:
            msg += "\n\nProblems:\n" + "\n".join(errors[:10])
            if len(errors) > 10:
                msg += "\n... and {0} more".format(len(errors) - 10)
        MessageBox.Show(msg, "DQT - " + TOOL_NAME)

    def _on_undo(self, sender, args):
        folder = (self.folder_box.Text or "").strip()
        if not os.path.isdir(folder):
            MessageBox.Show("Pick the folder you renamed first.", "DQT - " + TOOL_NAME)
            return
        count, errors = undo(folder)
        self._scan()
        msg = "Restored {0} file name(s).".format(count)
        if errors:
            msg += "\n\n" + "\n".join(errors[:10])
        MessageBox.Show(msg, "DQT - " + TOOL_NAME)

    def show(self):
        self.win.ShowDialog()


RenameWindow().show()
