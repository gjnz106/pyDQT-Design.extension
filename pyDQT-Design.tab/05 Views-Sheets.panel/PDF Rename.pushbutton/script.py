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

import os
import sys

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

SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
if SCRIPT_DIR not in sys.path:
    sys.path.insert(0, SCRIPT_DIR)
import pdf_rename_core as core  # noqa: E402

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
        for tok, desc in core.TOKENS:
            self.token_combo.Items.Add(tok + "   " + desc)
        self.token_combo.SelectedIndex = 0
        for label in CASE_LABELS:
            self.case_combo.Items.Add(label)
        for label, _exts in core.FILE_TYPES:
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
        labels = [t[0] for t in core.FILE_TYPES]
        ft = get("file_type", labels[0])
        self.type_combo.SelectedIndex = labels.index(ft) if ft in labels else 0
        self.find_box.Text = get("find", "")
        self.replace_box.Text = get("replace", "")
        self.regex_check.IsChecked = get("regex", "0") == "1"
        self.icase_check.IsChecked = get("ignore_case", "1") == "1"
        self.pattern_box.Text = get("pattern", "{sheet_number}_{sheet_name}")
        try:
            self.case_combo.SelectedIndex = core.CASES.index(get("case", "keep"))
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
            cfg.file_type = core.FILE_TYPES[max(0, self.type_combo.SelectedIndex)][0]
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
            "case": core.CASES[ci] if 0 <= ci < len(core.CASES) else "keep",
            "spaces": self.spaces_box.Text or "",
            "start": (self.start_box.Text or "1").strip(),
            "digits": (self.digits_box.Text or "2").strip(),
        }

    def _scan(self):
        folder = (self.folder_box.Text or "").strip()
        ti = self.type_combo.SelectedIndex
        exts = core.FILE_TYPES[ti][1] if 0 <= ti < len(core.FILE_TYPES) else (".pdf",)
        self.paths = core.list_pdfs(folder, bool(self.sub_check.IsChecked), exts)
        self._preview()

    def _preview(self):
        if self._busy:
            return
        self.rows = core.build_preview(self.paths, self._opts(), self.sheets, self.project)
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
        tok = core.TOKENS[i - 1][0]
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
        done, errors = core.rename(self.rows, folder)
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
        count, errors = core.undo(folder)
        self._scan()
        msg = "Restored {0} file name(s).".format(count)
        if errors:
            msg += "\n\n" + "\n".join(errors[:10])
        MessageBox.Show(msg, "DQT - " + TOOL_NAME)

    def show(self):
        self.win.ShowDialog()


RenameWindow().show()
