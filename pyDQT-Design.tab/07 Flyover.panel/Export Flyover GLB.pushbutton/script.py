# -*- coding: utf-8 -*-
__title__ = "Flyover\nGLB"
__doc__ = """Export the active 3D view to a georeferenced .glb for the DQT Site Flyover page.

- Geometry in metres, glTF axes (Y up), one node per Revit category.
- The chosen level becomes ground (0 m) in the flyover.
- SVY21 position of the model origin and the true-north rotation are read from
  the project's shared coordinates and stored inside the file, so the flyover
  page places the model automatically.
"""
__author__ = "Dang Quoc Truong - DQT"
try: __import__("dqt_usage").log_use(__file__)  # pyDQT usage log
except Exception: pass

import os
import sys
import math
import datetime

import clr
clr.AddReference("PresentationFramework")
clr.AddReference("PresentationCore")
clr.AddReference("WindowsBase")

from System.IO import MemoryStream
from System.Text import Encoding
from System.Windows.Markup import XamlReader
from System.Windows import MessageBox
from Microsoft.Win32 import SaveFileDialog

import Autodesk.Revit.DB as DB
from pyrevit import revit, forms, script

SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
if SCRIPT_DIR not in sys.path:
    sys.path.insert(0, SCRIPT_DIR)
import glb_writer  # noqa: E402

doc = revit.doc
FT = 0.3048  # feet -> metres
TOOL_NAME = "Export Flyover GLB"
GREY = (0.78, 0.78, 0.78, 1.0)


def _id(eid):
    """ElementId -> int on every Revit version (IntegerValue was removed in 2026)."""
    return eid.Value if hasattr(eid, "Value") else eid.IntegerValue


# --------------------------------------------------------------------------
# Help page
# --------------------------------------------------------------------------
def _open_help_page(html_filename):
    """Open this tool's page from the shared _Flyover_Help folder in the
    default browser. Returns True on success, False if the caller should
    fall back to the in-app help text (e.g. the folder went missing)."""
    try:
        panel_dir = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        path = os.path.join(panel_dir, "_Flyover_Help", html_filename)
        if not os.path.isfile(path):
            return False
        os.startfile(path)
        return True
    except Exception:
        return False


HELP_TEXT = (
    "Export Flyover GLB\n\n"
    "1. Open the 3D view to export (hide what you don't want, use a section box if needed).\n"
    "2. Run the tool, pick the ground level and the output file.\n"
    u"3. Export. Load the .glb in the Site Flyover page (section 4 \u00b7 3D model).\n\n"
    "The file stores the SVY21 position and true-north rotation from the project's "
    "shared coordinates, so the page places the model by itself."
)


# --------------------------------------------------------------------------
# Shared coordinates (SVY21)
# --------------------------------------------------------------------------
def _close(a, b, tol=0.01):
    return abs(a - b) < tol


def get_georef():
    """Return dict with SVY21 E/N (m) of the internal origin, its shared elevation (m)
    and the bearing of project north (internal +Y) clockwise from true north (deg)."""
    loc = doc.ActiveProjectLocation
    pp = loc.GetProjectPosition(DB.XYZ.Zero)
    tr = loc.GetTotalTransform()
    to_shared = None
    for t in (tr, tr.Inverse):
        o = t.OfPoint(DB.XYZ.Zero)
        if _close(o.X, pp.EastWest) and _close(o.Y, pp.NorthSouth):
            to_shared = t
            break
    if to_shared is not None:
        o = to_shared.OfPoint(DB.XYZ.Zero)
        n = to_shared.OfPoint(DB.XYZ(0, 100, 0))
        bearing = math.degrees(math.atan2(n.X - o.X, n.Y - o.Y))
        e, nn, z = o.X, o.Y, o.Z
    else:  # fallback: trust ProjectPosition
        bearing = -math.degrees(pp.Angle)
        e, nn, z = pp.EastWest, pp.NorthSouth, pp.Elevation
    bearing = (bearing + 540.0) % 360.0 - 180.0
    return {"E": e * FT, "N": nn * FT, "Z": z * FT, "rot": bearing}


# --------------------------------------------------------------------------
# Geometry export
# --------------------------------------------------------------------------
COLOUR_MODES = ("material", "clay", "view")
COLOUR_LABELS = ("Material colours (shading colour of each material)",
                 "Plain white / clay (like Hidden Line)",
                 "View overrides (element / filter / category colours, else material)")
CLAY = (0.93, 0.93, 0.91)


def _ogs_colour(ogs):
    """OverrideGraphicSettings -> (rgb or None, alpha or None), or None if it
    sets neither a surface colour nor transparency."""
    if ogs is None:
        return None
    rgb = None
    for name in ("SurfaceForegroundPatternColor", "SurfaceBackgroundPatternColor",
                 "ProjectionFillColor"):
        c = getattr(ogs, name, None)
        try:
            if c is not None and c.IsValid:
                rgb = (c.Red / 255.0, c.Green / 255.0, c.Blue / 255.0)
                break
        except Exception:
            pass
    alpha = None
    try:
        if ogs.Transparency:
            alpha = 1.0 - ogs.Transparency / 100.0
    except Exception:
        pass
    if rgb is None and alpha is None:
        return None
    return (rgb, alpha)


class ViewOverrides(object):
    """Colour an element the way the view's graphic overrides do:
    element override (host only) > first matching filter > category."""

    def __init__(self, view):
        self.view = view
        self.filters = []   # (kind, categories or ids, ElementFilter, colour)
        self._cat = {}
        try:
            fids = list(view.GetOrderedFilters())   # Revit 2021+: top wins
        except Exception:
            fids = list(view.GetFilters())
        for fid in fids:
            try:
                if not view.GetFilterVisibility(fid):
                    continue
                if hasattr(view, "GetIsFilterEnabled") and not view.GetIsFilterEnabled(fid):
                    continue
                col = _ogs_colour(view.GetFilterOverrides(fid))
                if col is None:
                    continue
                fe = doc.GetElement(fid)
                if isinstance(fe, DB.ParameterFilterElement):
                    cats = set(_id(c) for c in fe.GetCategories())
                    self.filters.append(("param", cats, fe.GetElementFilter(), col))
                elif isinstance(fe, DB.SelectionFilterElement):
                    ids = set(_id(i) for i in fe.GetElementIds())
                    self.filters.append(("sel", ids, None, col))
            except Exception:
                continue

    def colour(self, e, is_host):
        if is_host:
            try:
                col = _ogs_colour(self.view.GetElementOverrides(e.Id))
                if col is not None:
                    return col
            except Exception:
                pass
        cat = e.Category
        cid = _id(cat.Id) if cat is not None else None
        for kind, keys, ef, col in self.filters:
            try:
                if kind == "sel":
                    if is_host and _id(e.Id) in keys:
                        return col
                elif cid in keys and (ef is None or ef.PassesFilter(e)):
                    return col
            except Exception:
                continue
        if cat is None:
            return None
        if cid not in self._cat:
            try:
                self._cat[cid] = _ogs_colour(self.view.GetCategoryOverrides(cat.Id))
            except Exception:
                self._cat[cid] = None
        return self._cat[cid]


class Collector(object):
    def __init__(self, ground_ft, mode="material"):
        self.gz = ground_ft
        self.mode = mode
        self.force = None      # (rgb or None, alpha or None) for the current element
        self.groups = {}       # category -> {mat_index: {"pos": [], "idx": []}}
        self.materials = []
        self._mat_index = {}   # key -> index
        self._mat_color = {}   # material id int -> rgba or None

    # ---- materials
    def _rgba_of_material(self, mid, src_doc=None):
        src_doc = src_doc or doc
        key = (src_doc.GetHashCode(), _id(mid))
        if key in self._mat_color:
            return self._mat_color[key]
        rgba = None
        if key[1] > 0:
            m = src_doc.GetElement(mid)
            if isinstance(m, DB.Material):
                c = m.Color
                if c is not None and c.IsValid:
                    rgba = (c.Red / 255.0, c.Green / 255.0, c.Blue / 255.0,
                            1.0 - m.Transparency / 100.0)
        self._mat_color[key] = rgba
        return rgba

    def _mat(self, mid, cat, src_doc=None):
        rgba = self._rgba_of_material(mid, src_doc) if mid is not None else None
        if rgba is None and cat is not None and cat.Material is not None:
            rgba = self._rgba_of_material(cat.Material.Id, src_doc)
        if rgba is None:
            rgba = GREY
        if self.mode == "clay":
            rgba = CLAY + (rgba[3],)   # keep glass see-through
        elif self.force is not None:
            rgb, alpha = self.force
            rgba = (rgb or rgba[:3]) + (rgba[3] if alpha is None else alpha,)
        key = tuple(round(v, 3) for v in rgba)
        if key not in self._mat_index:
            self._mat_index[key] = len(self.materials)
            name = "mat_%d" % len(self.materials)
            self.materials.append({"name": name, "rgba": rgba})
        return self._mat_index[key]

    # ---- meshes
    def _bucket(self, cat_name, mat):
        g = self.groups.setdefault(cat_name, {})
        return g.setdefault(mat, {"pos": [], "idx": []})

    def _add_mesh(self, mesh, cat_name, mat, tf=None):
        if mesh is None or mesh.NumTriangles == 0:
            return
        b = self._bucket(cat_name, mat)
        pos, idx = b["pos"], b["idx"]
        base = len(pos) // 3
        gz = self.gz
        for p in mesh.Vertices:
            if tf is not None:  # linked model -> host coordinates
                p = tf.OfPoint(p)
            # Revit (X east, Y north, Z up) -> glTF (X, Z up, -Y)
            pos.append(p.X * FT)
            pos.append((p.Z - gz) * FT)
            pos.append(-p.Y * FT)
        for i in range(mesh.NumTriangles):
            t = mesh.get_Triangle(i)
            idx.append(base + t.get_Index(0))
            idx.append(base + t.get_Index(1))
            idx.append(base + t.get_Index(2))

    def add_geometry(self, geom, cat, src_doc=None, tf=None):
        cat_name = cat.Name if cat is not None else "Other"
        for g in geom:
            if isinstance(g, DB.Solid):
                if g.Faces.Size == 0:
                    continue
                for f in g.Faces:
                    try:
                        mesh = f.Triangulate()
                    except Exception:
                        continue
                    self._add_mesh(mesh, cat_name, self._mat(f.MaterialElementId, cat, src_doc), tf)
            elif isinstance(g, DB.Mesh):
                self._add_mesh(g, cat_name, self._mat(g.MaterialElementId, cat, src_doc), tf)
            elif isinstance(g, DB.GeometryInstance):
                inst = g.GetInstanceGeometry()
                if inst is not None:
                    self.add_geometry(inst, cat, src_doc, tf)

    def as_groups(self):
        out = []
        for cat_name in sorted(self.groups.keys()):
            prims = []
            for mat, b in self.groups[cat_name].items():
                prims.append({"pos": b["pos"], "idx": b["idx"], "mat": mat})
            out.append({"name": cat_name, "prims": prims})
        return out


def _is_model(e):
    cat = e.Category
    return cat is not None and cat.CategoryType == DB.CategoryType.Model


def _link_elements(li, view):
    """Elements of a loaded link visible in the host view, as work items
    (element, link document, link -> host transform). None if not loaded."""
    ldoc = li.GetLinkDocument()
    if ldoc is None:
        return None
    tf = li.GetTotalTransform()
    try:  # Revit 2024+: linked elements visible in the host view
        elems = DB.FilteredElementCollector(doc, view.Id, li.Id) \
            .WhereElementIsNotElementType().ToElements()
    except Exception:  # older API: everything in the link
        elems = DB.FilteredElementCollector(ldoc) \
            .WhereElementIsNotElementType().ToElements()
    return [(e, ldoc, tf) for e in elems
            if _is_model(e) and not isinstance(e, DB.RevitLinkInstance)]


def export(view, ground_ft, include_links, path, colour_mode="material"):
    opts = DB.Options()
    opts.View = view
    opts.ComputeReferences = False
    opts.IncludeNonVisibleObjects = False

    elems = [e for e in DB.FilteredElementCollector(doc, view.Id)
             .WhereElementIsNotElementType().ToElements()]
    # work items: (element, its document, transform to host or None)
    keep = []
    links = []
    for e in elems:
        if isinstance(e, DB.RevitLinkInstance):
            # Links are handled separately: the link instance's own geometry
            # read with the host view in Options comes back empty, and its
            # category (RVT Links) is not a Model category.
            if include_links:
                links.append(e)
            continue
        if _is_model(e):
            keep.append((e, doc, None))
    link_info = []
    for li in links:
        items = _link_elements(li, view)
        link_info.append((li.Name, len(items) if items is not None else None))
        keep.extend(items or [])

    # linked elements have no view of their own in the link document
    opts_link = DB.Options()
    opts_link.ComputeReferences = False
    opts_link.IncludeNonVisibleObjects = False
    try:
        opts_link.DetailLevel = view.DetailLevel
    except Exception:
        pass

    col = Collector(ground_ft, colour_mode)
    vo = ViewOverrides(view) if colour_mode == "view" else None
    skipped = 0
    with forms.ProgressBar(title="DQT - Export Flyover GLB ({value} of {max_value})",
                           cancellable=True, step=20) as pb:
        for i, (e, src_doc, tf) in enumerate(keep):
            if pb.cancelled:
                return None
            try:
                geom = e.get_Geometry(opts if tf is None else opts_link)
                if geom is not None:
                    col.force = vo.colour(e, tf is None) if vo is not None else None
                    col.add_geometry(geom, e.Category, src_doc, tf)
            except Exception:
                skipped += 1
            pb.update_progress(i + 1, len(keep))

    groups = col.as_groups()
    if not groups:
        return {"elements": len(keep), "verts": 0, "tris": 0, "skipped": skipped,
                "links": link_info}

    geo = get_georef()
    extras = {"dqt_flyover": {
        "version": 1,
        "units": "m",
        "up": "Y",
        "crs": "SVY21 (project shared coordinates)",
        "origin_E": round(geo["E"], 3),
        "origin_N": round(geo["N"], 3),
        "rotation_deg": round(geo["rot"], 4),
        "ground_shared_elev_m": round(geo["Z"] + ground_ft * FT, 3),
        "source": doc.Title,
        "view": view.Name,
        "colour_mode": colour_mode,
        "exported": datetime.datetime.now().strftime("%Y-%m-%d %H:%M"),
    }}
    nv, nt = glb_writer.write_glb(path, groups, col.materials, extras,
                                  generator="DQT Tools - Export Flyover GLB")
    return {"elements": len(keep), "verts": nv, "tris": nt, "skipped": skipped,
            "cats": len(groups), "geo": geo, "links": link_info}


# --------------------------------------------------------------------------
# UI
# --------------------------------------------------------------------------
XAML = """<Window
    xmlns="http://schemas.microsoft.com/winfx/2006/xaml/presentation"
    xmlns:x="http://schemas.microsoft.com/winfx/2006/xaml"
    Title="%%TITLE%%" Height="530" Width="560"
    WindowStartupLocation="CenterScreen"
    Background="#FFFFFF" ResizeMode="NoResize">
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
            </ControlTemplate.Triggers>
          </ControlTemplate>
        </Setter.Value>
      </Setter>
    </Style>
  </Window.Resources>

  <Grid>
    <Grid.RowDefinitions>
      <RowDefinition Height="Auto"/>
      <RowDefinition Height="*"/>
      <RowDefinition Height="Auto"/>
      <RowDefinition Height="Auto"/>
    </Grid.RowDefinitions>

    <Border x:Name="HeaderBorder" Grid.Row="0" Background="#F0CC88"
            BorderBrush="#D4B87A" BorderThickness="0,0,0,2" Padding="16,12">
      <TextBlock Text="%%TITLE%%" Foreground="#5D4E37" FontSize="18" FontWeight="Bold"/>
    </Border>

    <StackPanel Grid.Row="1" Margin="16,12,16,4">
      <TextBlock Text="3D view" Foreground="#5D4E37" FontWeight="SemiBold"/>
      <TextBlock x:Name="ViewText" Foreground="#333333" Margin="0,2,0,8"/>

      <TextBlock Text="Shared coordinates (SVY21) of the model origin" Foreground="#5D4E37" FontWeight="SemiBold"/>
      <Border BorderBrush="#E0E0E0" BorderThickness="1" Background="#FAF3E0" Padding="8,6" Margin="0,2,0,8">
        <TextBlock x:Name="GeoText" Foreground="#333333" TextWrapping="Wrap"/>
      </Border>

      <TextBlock Text="Ground level (becomes 0 m in the flyover)" Foreground="#5D4E37" FontWeight="SemiBold"/>
      <ComboBox x:Name="LevelCombo" Margin="0,2,0,8" Height="26" BorderBrush="#E0E0E0"/>

      <TextBlock Text="Colours" Foreground="#5D4E37" FontWeight="SemiBold"/>
      <ComboBox x:Name="ColourCombo" Margin="0,2,0,8" Height="26" BorderBrush="#E0E0E0"/>

      <CheckBox x:Name="LinksCheck" Content="Include linked models (slower, bigger file)"
                Foreground="#333333" Margin="0,2,0,10"/>

      <TextBlock Text="Output file" Foreground="#5D4E37" FontWeight="SemiBold"/>
      <DockPanel Margin="0,2,0,0">
        <Button x:Name="BrowseBtn" DockPanel.Dock="Right" Content="Browse..."
                Style="{StaticResource DqtButton}" Margin="6,0,0,0" Padding="10,3"/>
        <TextBox x:Name="PathBox" Height="26" BorderBrush="#E0E0E0" VerticalContentAlignment="Center"/>
      </DockPanel>
    </StackPanel>

    <DockPanel Grid.Row="2" Margin="12,4,12,8" LastChildFill="False">
      <Button x:Name="HelpBtn" DockPanel.Dock="Left" Content="?" Width="34"
              Style="{StaticResource DqtButton}" Padding="0,6"/>
      <Button x:Name="CancelBtn" DockPanel.Dock="Right" Content="Cancel" Style="{StaticResource DqtButton}"/>
      <Button x:Name="ExportBtn" DockPanel.Dock="Right" Content="Export GLB" Style="{StaticResource DqtButton}"/>
    </DockPanel>

    <Border Grid.Row="3" Background="#FFFFFF" BorderBrush="#E0E0E0"
            BorderThickness="0,1,0,0" Padding="12,6">
      <TextBlock Text="Dang Quoc Truong - DQT (c) 2026" Foreground="#5D4E37"
                 FontSize="11" HorizontalAlignment="Right"/>
    </Border>
  </Grid>
</Window>"""


class ExportWindow(object):
    def __init__(self, view, levels, geo):
        xaml = XAML.replace("%%TITLE%%", "DQT - " + TOOL_NAME)
        self.win = XamlReader.Load(MemoryStream(Encoding.UTF8.GetBytes(xaml)))
        self.levels = levels
        self.result = None
        f = self.win.FindName
        self.path_box = f("PathBox")
        self.level_combo = f("LevelCombo")
        self.links = f("LinksCheck")
        self.colour_combo = f("ColourCombo")
        for label in COLOUR_LABELS:
            self.colour_combo.Items.Add(label)
        self.colour_combo.SelectedIndex = 0

        f("ViewText").Text = view.Name
        msg = ("E " + str(round(geo["E"], 2)) + "   N " + str(round(geo["N"], 2)) +
               "   Elev " + str(round(geo["Z"], 2)) + " m\nProject north is " +
               str(round(geo["rot"], 2)) + " deg from true north (clockwise).")
        if not (0 < geo["E"] < 80000 and 0 < geo["N"] < 80000):
            msg += ("\nWarning: these values do not look like SVY21. Check Manage > "
                    "Coordinates, or place the model by hand in the flyover page.")
        f("GeoText").Text = msg

        best, best_d = 0, None
        for i, lv in enumerate(levels):
            self.level_combo.Items.Add(lv.Name + "   (" + str(round(lv.ProjectElevation * FT, 2)) + " m)")
            d = abs(lv.ProjectElevation)
            if best_d is None or d < best_d:
                best, best_d = i, d
        self.level_combo.Items.Add("Internal origin (Z = 0)")
        self.level_combo.SelectedIndex = best if levels else 0

        folder = os.path.dirname(doc.PathName) if doc.PathName else ""
        if not os.path.isdir(folder):  # unsaved or cloud model (BIM 360:// ...)
            folder = os.path.expanduser("~")
        name = "".join(c for c in (doc.Title + "_" + view.Name) if c.isalnum() or c in " ._-")
        self.path_box.Text = os.path.join(folder, name.strip() + ".glb")

        f("BrowseBtn").Click += self._on_browse
        f("HelpBtn").Click += self._on_help
        f("ExportBtn").Click += self._on_export
        f("CancelBtn").Click += lambda s, a: self.win.Close()

    def _on_browse(self, sender, args):
        dlg = SaveFileDialog()
        dlg.Filter = "Binary glTF (*.glb)|*.glb"
        dlg.FileName = os.path.basename(self.path_box.Text)
        d = os.path.dirname(self.path_box.Text)
        if os.path.isdir(d):
            dlg.InitialDirectory = d
        if dlg.ShowDialog():
            self.path_box.Text = dlg.FileName

    def _on_help(self, sender, args):
        if _open_help_page("export_flyover_glb.html"):
            return
        MessageBox.Show(HELP_TEXT, "DQT - " + TOOL_NAME)

    def _on_export(self, sender, args):
        path = (self.path_box.Text or "").strip()
        if not path.lower().endswith(".glb"):
            path += ".glb"
        if not os.path.isdir(os.path.dirname(path)):
            MessageBox.Show("The output folder does not exist.", "DQT - " + TOOL_NAME)
            return
        i = self.level_combo.SelectedIndex
        ground = self.levels[i].ProjectElevation if 0 <= i < len(self.levels) else 0.0
        ci = self.colour_combo.SelectedIndex
        self.result = {"path": path, "ground": ground, "links": bool(self.links.IsChecked),
                       "colours": COLOUR_MODES[ci] if 0 <= ci < len(COLOUR_MODES) else "material"}
        self.win.Close()

    def show(self):
        self.win.ShowDialog()
        return self.result


def main():
    view = doc.ActiveView
    if not isinstance(view, DB.View3D) or view.IsTemplate:
        forms.alert("Open the 3D view you want to export first.", title="DQT - " + TOOL_NAME)
        return
    levels = sorted(DB.FilteredElementCollector(doc).OfClass(DB.Level).ToElements(),
                    key=lambda l: l.ProjectElevation)
    geo = get_georef()
    opts = ExportWindow(view, list(levels), geo).show()
    if not opts:
        return
    res = export(view, opts["ground"], opts["links"], opts["path"], opts["colours"])
    if res is None:
        forms.alert("Export cancelled.", title="DQT - " + TOOL_NAME)
        return
    if res["tris"] == 0:
        forms.alert("Nothing to export: no model geometry is visible in this view.",
                    title="DQT - " + TOOL_NAME)
        return
    size_mb = os.path.getsize(opts["path"]) / 1048576.0
    out = script.get_output()
    out.print_md("### DQT - Export Flyover GLB")
    out.print_md("**File:** " + opts["path"])
    out.print_md("**Elements:** " + str(res["elements"]) + " &nbsp; **Categories:** " +
                 str(res["cats"]) + " &nbsp; **Triangles:** " + str(res["tris"]) +
                 " &nbsp; **Size:** " + str(round(size_mb, 1)) + " MB")
    out.print_md("**Colours:** " + COLOUR_LABELS[COLOUR_MODES.index(opts["colours"])])
    for name, n in res.get("links", []):
        if n is None:
            out.print_md("**Link not loaded, skipped:** " + name)
        else:
            out.print_md("**Link:** " + name + " - " + str(n) + " elements")
    if res["skipped"]:
        out.print_md("Skipped " + str(res["skipped"]) + " elements whose geometry could not be read.")
    if size_mb > 150:
        out.print_md("**Tip:** the file is large; hide MEP, furniture or interior elements "
                     "in the view for a smoother flyover.")
    out.print_md(u"Load it in the Site Flyover page, section 4 \u00b7 3D model. It places itself.")
    out.print_md("*Dang Quoc Truong - DQT (c) 2026*")


main()
