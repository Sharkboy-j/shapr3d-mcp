"""Временный экспорт текущего проекта через диалоги Shapr3D на macOS."""

import shutil
import time
import uuid
import zipfile
from pathlib import Path

import ApplicationServices as ax
from AppKit import NSRunningApplication

from .project import _attr, _children, _find


def _wait(read, description, timeout=5):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        result = read()
        if result:
            return result
        time.sleep(0.1)
    raise TimeoutError(f"Shapr3D export timed out waiting for {description}.")


def _press(element, description):
    if element is None or _attr(element, "AXEnabled", True) == False:
        raise RuntimeError(f"Unavailable Shapr3D control: {description}")
    if ax.AXUIElementPerformAction(element, "AXPress") != ax.kAXErrorSuccess:
        raise RuntimeError(f"Cannot press Shapr3D control: {description}")


def _set_text(field, text):
    if ax.AXUIElementSetAttributeValue(field, "AXValue", text) != ax.kAXErrorSuccess:
        raise RuntimeError(f"Cannot fill {_attr(field, 'AXIdentifier')}.")
    _wait(lambda: _attr(field, "AXValue") == text, f"text in {_attr(field, 'AXIdentifier')}")


def export_snapshot(window, directory: Path, *, native: bool = False) -> Path:
    suffix = "shapr" if native else "3mf"
    downloads = Path.home() / "Downloads"
    if downloads.is_dir() == False or downloads.is_symlink():
        raise RuntimeError("The live exporter needs the local Downloads folder.")
    target = downloads / f"shapr3d-mcp-{uuid.uuid4().hex}.{suffix}"
    status, pid = ax.AXUIElementGetPid(window, None)
    if status != ax.kAXErrorSuccess:
        raise RuntimeError("Cannot identify the Shapr3D process.")
    running = NSRunningApplication.runningApplicationWithProcessIdentifier_(pid)
    if running is None or running.bundleIdentifier() != "com.shapr3d.shapr":
        raise RuntimeError("The selected window does not belong to Shapr3D.")
    app = ax.AXUIElementCreateApplication(pid)
    title = _attr(window, "AXTitle")
    if _attr(window, "AXIdentifier") != "SceneWindow" or _attr(window, "AXSheets"):
        raise RuntimeError("Focus a Shapr3D project and close its dialogs first.")
    if _attr(app, "AXFrontmost") != True:
        running.activateWithOptions_(0)
    _wait(lambda: _attr(app, "AXFrontmost"), "Shapr3D activation")

    def modal():
        if _attr(app, "AXFrontmost") != True or _attr(window, "AXTitle") != title:
            raise RuntimeError("Shapr3D lost focus or the project changed.")
        focused = _attr(app, "AXFocusedWindow")
        if focused is not None and focused != window and _attr(focused, "AXIdentifier") == "SceneWindow":
            raise RuntimeError("The focused Shapr3D project changed.")
        sheet = window
        for _ in range(5):
            sheets = _attr(sheet, "AXSheets") or [
                child for child in _children(sheet) if _attr(child, "AXRole") == "AXSheet"
            ]
            if len(sheets) == 0:
                break
            sheet = sheets[-1]
        if sheet == window and focused is not None and focused != window:
            sheet = focused
        return sheet

    def control(identifier, timeout=5):
        def locate():
            sheet = modal()
            return _find(sheet, identifier) if sheet != window else None
        return _wait(locate, identifier, timeout)

    if modal() != window or _attr(app, "AXFocusedWindow") != window:
        raise RuntimeError("The requested project is not the active Shapr3D window.")
    bar = _attr(app, "AXMenuBar")
    menu = _find(bar, "com.apple.menu.file") if bar is not None else None
    if menu is None:
        raise RuntimeError("Cannot locate the Shapr3D File menu.")
    command = _find(menu, "export…")
    if command is None:
        _press(menu, "File")
        command = _wait(lambda: _find(menu, "export…"), "Export…")
    if modal() != window:
        raise RuntimeError("Unexpected dialog before export.")
    _press(command, "Export…")

    cell = "formatShapr" if native else "formatThreeMf"
    format_cell = control("com.shapr3d.shapr.accessibility.export.cells." + cell)
    if "AXPress" not in (ax.AXUIElementCopyActionNames(format_cell, None)[1] or ()):
        format_cell = _attr(format_cell, "AXParent")
    export_sheet = modal()
    buttons = "com.shapr3d.shapr.uILibraryAccessibility.sheet.button."
    try:
        _press(format_cell, suffix)
        if native == False:
            prefix = "com.shapr3d.shapr.accessibility.export.options.field."
            for option in ("includeHiddenShapes", "eachGroupIntoSeparateFile"):
                toggle = control(prefix + option)
                if str(_attr(toggle, "AXValue")).lower() not in ("0", "false", "off"):
                    raise RuntimeError(f"Turn off {option} in Shapr3D before exporting.")
        primary = control(buttons + "primary")
        if native:
            try:
                _wait(lambda: _attr(primary, "AXEnabled"), "native export", 2)
            except TimeoutError as error:
                raise RuntimeError("Native .shapr export is unavailable. Use read_open_project "
                                   "for Items and 3MF, or supply an exported .shapr file.") from error
        if _attr(primary, "AXDescription") != "Export" or export_sheet != modal():
            raise RuntimeError("Export is not available in this Shapr3D dialog.")
        _press(primary, "Export")
    except (RuntimeError, TimeoutError):
        if modal() == export_sheet:
            cancel = _find(export_sheet, buttons + "cancel")
            if cancel is not None:
                _press(cancel, "Cancel export")
        raise

    panel = control("save-panel", 20)

    def downloads_item():
        if modal() != panel:
            return None
        for menu in _children(popup):
            for item in _children(menu):
                if (_attr(item, "AXIdentifier") == "retargetFromMenuItem:"
                        and _attr(item, "AXTitle") == downloads.name):
                    return item
        return None

    try:
        popup = control("where popup")
        if _attr(popup, "AXValue") != downloads.name:
            _press(popup, "Where")
            _press(_wait(downloads_item, "Downloads in Where"), "Downloads")
            _wait(lambda: _attr(popup, "AXValue") == downloads.name, "the Downloads folder")

        filename = control("saveAsNameTextField")
        shown = str(_attr(filename, "AXValue", ""))
        expected = target.name if shown.lower().endswith(target.suffix) else target.stem
        _set_text(filename, expected)
        save = control("OKButton")
        if (modal() != panel or _attr(popup, "AXValue") != downloads.name
                or _attr(filename, "AXValue") != expected or target.exists() or target.is_symlink()):
            raise RuntimeError("The export directory or file name changed. Nothing was saved.")
        _press(save, "Save")
    except (RuntimeError, TimeoutError):
        if modal() == panel:
            cancel = _find(panel, "CancelButton")
            if cancel is not None:
                _press(cancel, "Cancel save")
        raise

    def finished():
        if target.is_file() and target.is_symlink() == False and zipfile.is_zipfile(target):
            return target
        return None

    _wait(finished, f"the completed export {target.name}", 25)
    return Path(shutil.move(target, directory / target.name))
