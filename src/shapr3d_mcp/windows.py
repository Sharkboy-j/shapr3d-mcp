"""Windows UI Automation bridge for the standard Shapr3D app.

No private application database, injected code or patched application binaries.
Selectors are based on the English UI of Shapr3D 26.231.12704.0.
"""
from __future__ import annotations

import json
import subprocess
import sys
import time
from pathlib import Path


def desktop():
    if sys.platform != "win32":
        raise RuntimeError("This tool requires Windows.")
    from pywinauto import Desktop
    return Desktop(backend="uia")


def windows():
    import psutil
    result = []
    for w in desktop().windows():
        try:
            process = psutil.Process(w.process_id())
            if "shapr3d" in process.name().casefold() or (
                process.name().casefold() == "applicationframehost.exe" and w.window_text() == "Shapr3D"
            ):
                result.append(w)
        except (psutil.Error, RuntimeError):
            continue
    return result


def window():
    candidates = [w for w in windows() if w.window_text() == "Shapr3D"]
    if len(candidates) != 1:
        raise RuntimeError(f"Expected one Shapr3D main window, found {len(candidates)}. Close extra windows or launch the app.")
    return candidates[0]


def find_id(root, automation_id, **filters):
    # UIAWrapper.descendants does not support WindowSpecification's auto_id.
    return [c for c in root.descendants(**filters)
            if c.element_info.automation_id == automation_id]


def by_id(root, automation_id, **filters):
    values = find_id(root, automation_id, **filters)
    if len(values) != 1:
        raise RuntimeError(f"Expected one UI control '{automation_id}', found {len(values)}. Inspect the current dialog.")
    return values[0]


def click(control):
    if not control.is_visible() or not control.is_enabled():
        raise RuntimeError("The requested control is hidden or disabled.")
    rect = control.rectangle()
    if rect.width() <= 0 or rect.height() <= 0:
        raise RuntimeError("The requested control is outside the visible viewport.")
    control.click_input()


def wait_id(root, automation_id, timeout=5):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        found = find_id(root, automation_id)
        if len(found) == 1:
            return found[0]
        time.sleep(0.1)
    raise RuntimeError(f"Control '{automation_id}' did not appear; inspect Shapr3D for a modal or subscription prompt.")


def installed_app():
    if sys.platform != "win32":
        raise RuntimeError("This tool requires Windows.")
    cmd = "Get-AppxPackage -Name Shapr3D.Shapr3D | Select-Object Name,Version,PackageFamilyName | ConvertTo-Json -Compress"
    proc = subprocess.run(["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", cmd],
                          capture_output=True, text=True, timeout=15, creationflags=subprocess.CREATE_NO_WINDOW)
    if proc.returncode:
        raise RuntimeError("Unable to query the installed Shapr3D package.")
    data = json.loads(proc.stdout.strip()) if proc.stdout.strip() else None
    if isinstance(data, list):
        raise RuntimeError("Multiple Shapr3D packages found.")
    return data


def status():
    import win32gui
    found = windows()
    app = installed_app()
    return {"installed": app is not None, "version": app.get("Version") if app else None,
            "running": bool(found), "frontmost": any(w.handle == win32gui.GetForegroundWindow() for w in found),
            "windows": [{"handle": w.handle, "title": w.window_text()} for w in found], "platform": "win32"}


def activate():
    found = windows()
    if not found:
        app = installed_app()
        if not app:
            raise RuntimeError("Shapr3D is not installed for this Windows user.")
        subprocess.Popen(["explorer.exe", "shell:AppsFolder\\" + app["PackageFamilyName"] + "!App"])
        deadline = time.monotonic() + 15
        while time.monotonic() < deadline and not windows():
            time.sleep(0.25)
    w = window()
    w.set_focus()
    return w


def ui_snapshot(limit=500):
    if not 1 <= limit <= 2000:
        raise ValueError("limit must be 1..2000.")
    w = window()
    pending = [(w, 0)]
    rows = []
    depth_truncated = False
    while pending and len(rows) < limit:
        control, depth = pending.pop()
        info = control.element_info
        rows.append({"name": info.name, "automation_id": info.automation_id,
                     "type": info.control_type, "depth": depth,
                     "enabled": control.is_enabled(), "visible": control.is_visible()})
        children = control.children()
        if depth < 30:
            pending.extend((child, depth + 1) for child in reversed(children))
        elif children:
            depth_truncated = True
    return {"window": w.window_text(), "controls": rows, "truncated": bool(pending) or depth_truncated,
            "note": "UIA-exposed controls only. Offscreen or virtualized rows may be absent."}


def read_items(name=None):
    w = window()
    tree = by_id(w, "ItemsSidebar_TreeView")
    search = by_id(w, "ItemsSidebar_SearchBox").get_value()
    rows = []
    for row in tree.descendants(control_type="ListItem"):
        label = row.window_text()
        if name and name.casefold() not in label.casefold():
            continue
        rows.append({"name": label, "selected": row.is_selected(), "visible": row.is_visible(),
                     "kind": "unknown", "left_px": row.rectangle().left})
    return {"platform": "win32", "window": w.window_text(), "items": rows, "search": search,
            "item_count": len(rows), "complete": False,
            "warnings": ["Only currently exposed Items rows; collapsed folders and virtualized rows are not traversed.",
                         "Item type and hidden state are not inferred from icons; no live geometry export is attached."]}


EXPORT_FORMATS = {
    "shapr": ("Export_Model3DTab", "Export_Shapr"),
    "step": ("Export_Model3DTab", "Export_Step"),
    "iges": ("Export_Model3DTab", "Export_Iges"),
    "3mf": ("Export_Print3DTab", "Export_ThreeMF"),
    "stl": ("Export_Print3DTab", "Export_Stl"),
    "dxf": ("Export_SketchTab", "Export_DxfSketch"),
    "dwg": ("Export_SketchTab", "Export_DwgSketch"),
    "svg": ("Export_SketchTab", "Export_Svg"),
}


def prepare_export(format, name):
    if format not in EXPORT_FORMATS:
        raise ValueError(f"format must be one of {list(EXPORT_FORMATS)}")
    w = window()
    w.set_focus()
    if not find_id(w, "Export_Dialog"):
        if not find_id(w, "EditorPage_RenderPanel"):
            raise RuntimeError("Open a modeling project first.")
        w.type_keys("^+e")
    wait_id(w, "Export_Dialog")
    tab, item = EXPORT_FORMATS[format]
    click(by_id(w, tab))
    control = wait_id(w, item)
    try:
        control.parent().iface_scroll_item.ScrollIntoView()
    except (AttributeError, RuntimeError):
        pass
    # Select the containing ListItem via UIA; child Group clicks can leave
    # the previous format selected while the tab layout is still updating.
    item_control = control
    while item_control.element_info.control_type != "ListItem":
        item_control = item_control.parent()
        if item_control is None or item_control == w:
            raise RuntimeError("Export format has no selectable list item.")
    item_control.select()
    if not item_control.is_selected():
        raise RuntimeError("Export format selection was not confirmed.")
    by_id(w, "ExportSetting_FileName").set_edit_text(name)
    return {"state": "export_dialog_prepared", "format": format, "name": name,
            "next_step": "Review export options and finish the local Save dialog in Shapr3D. No file has been saved yet."}


def file_dialog(w, button_name, timeout=10):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        candidates = w.descendants(class_name="#32770", control_type="Window")
        for dialog in candidates:
            buttons = find_id(dialog, "1", control_type="Button")
            if len(buttons) == 1 and buttons[0].window_text().replace("&", "") == button_name:
                return dialog
        time.sleep(0.1)
    raise RuntimeError(f"Expected a native '{button_name}' file dialog owned by Shapr3D.")


def filename_field(dialog):
    fields = [c for c in dialog.descendants(control_type="Edit")
              if c.element_info.automation_id in {"1001", "1148"}]
    if len(fields) != 1:
        raise RuntimeError(f"Expected one file-name edit field, found {len(fields)}.")
    return fields[0]


def open_file(path):
    path = Path(path).resolve()
    if not path.is_file() or path.suffix.lower() not in {".shapr", ".step", ".stp", ".iges", ".igs", ".stl", ".3mf", ".dxf", ".dwg"}:
        raise ValueError("Select an existing SHAPR/STEP/IGES/STL/3MF/DXF/DWG file.")
    w = window()
    if find_id(w, "Export_Dialog"):
        raise RuntimeError("Close the existing file/export dialog before importing.")
    if not find_id(w, "EditorPage_RenderPanel"):
        raise RuntimeError("Open a modeling project before importing.")
    if w.descendants(class_name="#32770", control_type="Window"):
        try:
            dialog = file_dialog(w, "Open", timeout=0.5)
        except RuntimeError as error:
            raise RuntimeError("Close the existing file dialog before importing.") from error
    else:
        w.set_focus()
        w.type_keys("^+p" if path.suffix.lower() == ".shapr" else "^+i")
        dialog = file_dialog(w, "Open")
    filename_field(dialog).set_edit_text(str(path))
    click(by_id(dialog, "1", control_type="Button"))
    return "Import requested in Shapr3D. Check the app for import options or errors; import completion is not inferred."


def save_export(path):
    path = Path(path).resolve()
    if path.exists():
        raise FileExistsError("Choose a new export filename; overwriting is disabled.")
    if not path.parent.is_dir():
        raise ValueError("Output directory must already exist.")
    w = window()
    dialog = file_dialog(w, "Save")
    field = by_id(dialog, "1001", control_type="Edit")
    proposed = Path(field.get_value())
    if not proposed.suffix or proposed.suffix.lower() != path.suffix.lower():
        raise ValueError("Output extension must match the format already selected in Save As.")
    if path.suffix.lower() not in {".shapr", ".step", ".stp", ".iges", ".igs", ".3mf", ".stl", ".dxf", ".dwg", ".svg"}:
        raise ValueError("Unsupported export extension.")
    field.set_edit_text(str(path))
    click(by_id(dialog, "1", control_type="Button"))
    deadline, previous, stable = time.monotonic() + 30, None, 0
    while time.monotonic() < deadline:
        size = path.stat().st_size if path.exists() else 0
        if size > 0 and size == previous:
            stable += 1
            if stable >= 3:
                return {"file": str(path), "size_bytes": size, "state": "saved",
                        "note": "File size stabilized. Validate with inspect_design/inspect_sketch/inspect_model."}
        else:
            stable = 0
        previous = size
        time.sleep(0.5)
    raise RuntimeError(f"Export completion was not confirmed. Inspect Shapr3D and {path} before retrying.")


def register(s):
    @s.mcp.tool()
    def read_shapr3d_ui(limit: int = 500) -> dict:
        """Windows: read UI Automation controls and stable automation IDs from the Shapr3D window."""
        return ui_snapshot(limit)

    @s.mcp.tool()
    def select_shapr3d_item(name: str) -> dict:
        """Windows: select exactly one currently exposed Items row by exact name. Does not edit geometry."""
        w = window()
        rows = [r for r in by_id(w, "ItemsSidebar_TreeView").descendants(control_type="ListItem") if r.window_text() == name]
        if len(rows) != 1:
            raise ValueError(f"Expected one exact visible item named '{name}', found {len(rows)}.")
        click(rows[0])
        return read_items(name)

    @s.mcp.tool()
    def search_shapr3d_items(text: str = "") -> dict:
        """Windows: set the Items search box; empty text clears it. Leaves the search active."""
        if len(text) > 200:
            raise ValueError("Search text is limited to 200 characters.")
        by_id(window(), "ItemsSidebar_SearchBox").set_edit_text(text)
        return {"search": text, "note": "Search changed; read_open_project after the UI refreshes."}

    @s.mcp.tool()
    def toggle_shapr3d_panel(panel: str) -> dict:
        """Windows: toggle items, history or project sidebar via its observed application control."""
        ids = {"items": "CommonApp.SideMenuHeader.ToggleItemsSidebarButton",
               "history": "MainMenu_Header_ToggleDesignHistorySidebarButton",
               "project": "CommonApp.SideMenuHeader.ToggleProjectSidebarButton"}
        if panel not in ids:
            raise ValueError("panel must be items, history or project.")
        click(by_id(window(), ids[panel]))
        return {"panel": panel, "action": "toggled", "note": "Use read_shapr3d_ui to inspect the resulting state."}

    @s.mcp.tool()
    def prepare_shapr3d_export(format: str, name: str) -> dict:
        """Windows: open the native export dialog and choose shapr/step/iges/3mf/stl/dxf/dwg/svg.
        Stops before saving. Subscription restrictions remain enforced by Shapr3D.
        """
        return prepare_export(format.lower(), s._safe_name(name))

    @s.mcp.tool()
    def cancel_shapr3d_export() -> dict:
        """Windows: cancel only an open native Export dialog. Does not close the project."""
        w = window()
        if not find_id(w, "Export_Dialog"):
            raise RuntimeError("No Export dialog is open.")
        click(by_id(w, "CloseButton"))
        return {"action": "export_cancel_requested"}

    @s.mcp.tool()
    def submit_shapr3d_export() -> dict:
        """Windows: submit the currently prepared native Export dialog to open Save As.
        Review format and options with screenshot_shapr3d first. Does not overwrite or save files.
        Follow with save_shapr3d_export and validate the exported file.
        """
        root = window()
        by_id(root, "Export_Dialog")
        click(by_id(root, "PrimaryButton"))
        return {"state": "export_submitted", "next_step": "Inspect Save As, then use save_shapr3d_export."}

    @s.mcp.tool()
    def confirm_shapr3d_import() -> dict:
        """Windows: accept the currently displayed Import Preferences with its current settings.
        Requires the exact Import Preferences heading and Import action. Inspect the dialog first.
        Does not suppress future dialogs; verify the imported Items after this request.
        """
        root = window()
        headings = root.descendants(title="Import Preferences", control_type="Text")
        if len(headings) != 1:
            raise RuntimeError("Expected the Import Preferences dialog.")
        button = by_id(root, "PrimaryButton", control_type="Button")
        if button.window_text() != "Import":
            raise RuntimeError("Expected an Import action; no button clicked.")
        click(button)
        return {"state": "import_confirmed", "note": "Read Items to verify completion."}

    @s.mcp.tool()
    def undo_shapr3d() -> dict:
        """Windows: undo ONE last modeling action in the active project.
        Use only when the last action is known, with no concurrent user editing.
        Refuses file/export/import-preferences dialogs. Read Items afterwards to verify.
        """
        root = window()
        if (root.descendants(class_name="#32770", control_type="Window")
                or find_id(root, "Export_Dialog")
                or root.descendants(title="Import Preferences", control_type="Text")):
            raise RuntimeError("Close the active dialog before undoing a modeling action.")
        if not find_id(root, "EditorPage_RenderPanel"):
            raise RuntimeError("Open a modeling project first.")
        root.set_focus()
        root.type_keys("^z")
        return {"state": "undo_requested", "count": 1, "note": "Verify the resulting project before any further undo."}

    @s.mcp.tool()
    def save_shapr3d_export(path: str) -> dict:
        """Windows: finish an already-open native Save As dialog for Shapr3D.
        Path must use the selected extension and must not exist. Saves locally and checks file size stability.
        Use prepare_shapr3d_export, review options, click Export in the app, then call this tool.
        """
        return save_export(s._resolve(path))

    return {f.__name__: f for f in (read_shapr3d_ui, select_shapr3d_item, search_shapr3d_items,
                                   toggle_shapr3d_panel, prepare_shapr3d_export, cancel_shapr3d_export,
                                   submit_shapr3d_export, confirm_shapr3d_import, undo_shapr3d,
                                   save_shapr3d_export)}
