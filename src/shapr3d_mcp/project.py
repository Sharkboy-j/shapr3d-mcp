"""Чтение окна моделирования Shapr3D через macOS Accessibility."""

import re
import time
from collections import defaultdict, deque
from contextlib import contextmanager

import ApplicationServices as ax
from AppKit import NSRunningApplication

from .parts import bounds_mm

_ITEMS = "com.shapr3d.shapr.accessibility.items."


def _attr(element, attribute, default=None):
    status, result = ax.AXUIElementCopyAttributeValue(element, attribute, None)
    return result if status == ax.kAXErrorSuccess and result is not None else default


def _children(element):
    return _attr(element, "AXChildren", ())


def _find(root, identifier):
    pending = deque([root])
    while pending:
        element = pending.popleft()
        if _attr(element, "AXIdentifier") == identifier:
            return element
        pending.extend(_children(element))
    return None


def _window():
    if ax.AXIsProcessTrusted() == False:
        raise PermissionError("macOS Accessibility access is required for the MCP host.")
    apps = NSRunningApplication.runningApplicationsWithBundleIdentifier_("com.shapr3d.shapr")
    if len(apps) != 1:
        raise RuntimeError("Open one Shapr3D instance and focus a modeling project.")
    app = ax.AXUIElementCreateApplication(apps[0].processIdentifier())
    window = _attr(app, "AXFocusedWindow")
    if window is None or _attr(window, "AXIdentifier") != "SceneWindow" or _attr(window, "AXSheets"):
        raise RuntimeError("Focus a Shapr3D modeling window and close any dialogs.")
    return window


def _view(window):
    view = _find(window, _ITEMS + "view")
    if view is None:
        raise RuntimeError("Open the Items sidebar in Shapr3D.")
    return view


def _position(element):
    position = _attr(element, "AXPosition")
    if position is None:
        raise RuntimeError("Shapr3D changed the Items list during capture. Read it again.")
    return ax.AXValueGetValue(position, ax.kAXValueCGPointType, None)[1]


def _rows(view, after=None, parent_indent=None):
    groups = list(_children(view))
    if after is not None:
        groups = groups[groups.index(after) + 1:]
    for group in groups:
        cells = list(_children(group))
        label = next((c for c in cells if _attr(c, "AXRole") == "AXStaticText"), None)
        if label is None:
            continue
        name = _attr(label, "AXDescription") or _attr(label, "AXValue")
        if name is None:
            continue
        indent = round(_position(label).x)
        if parent_indent is not None and indent <= parent_indent:
            break
        row = {"name": str(name), "kind": "item", "indent": indent}
        # AXExpanded у простых тел тоже возвращает False, но отсутствует в списке атрибутов.
        if "AXExpanded" in (ax.AXUIElementCopyAttributeNames(group, None)[1] or ()):
            row.update(kind="folder", expanded=bool(_attr(group, "AXExpanded")))
        for cell in cells:
            if cell == label:
                continue
            if _find(cell, _ITEMS + "showButton") is not None:
                row["hidden"] = True
            button = _find(cell, _ITEMS + "hideButton")
            if button is not None and _attr(button, "AXDescription") == "Eye half closed":
                row["partially_hidden"] = True
        yield group, row


def _hierarchy(rows):
    # Catalyst отдаёт плоский список. Отступ текста задаёт уровень строки в панели Items.
    roots, stack = [], []
    for row in rows:
        indent = row.pop("indent")
        while stack and stack[-1][0] >= indent:
            stack.pop()
        parent = stack[-1][1] if stack else roots
        parent.append(row)
        if row.get("expanded"):
            row["children"] = []
            stack.append((indent, row["children"]))
    return roots


def _disclose(group, expanded):
    if bool(_attr(group, "AXExpanded")) == expanded:
        return
    action_name = "Expand content" if expanded else "Collapse content"
    actions = ax.AXUIElementCopyActionNames(group, None)[1] or ()
    action = next((a for a in actions if a.startswith("Name:" + action_name + "\n")), None)
    if action is None or ax.AXUIElementPerformAction(group, action) != ax.kAXErrorSuccess:
        raise RuntimeError(f"Shapr3D does not expose {action_name} for this folder.")
    deadline = time.monotonic() + 1.5
    while time.monotonic() < deadline:
        time.sleep(0.04)
        if _attr(group, "AXExpanded") == expanded:
            # AXExpanded переключается раньше, чем Catalyst удаляет прежние строки.
            time.sleep(0.23)
            return
    raise TimeoutError(f"Items did not finish {action_name}.")


def _scan(view, expand_folders, warnings):
    deadline = time.monotonic() + 44
    rows = []

    def traverse(groups, depth):
        for group, row in groups:
            rows.append(row)
            if expand_folders == False or row.get("expanded") is not False:
                continue
            if depth >= 20 or time.monotonic() > deadline:
                warnings.add("Folder scan limit reached. Some folders remain collapsed.")
                continue
            try:
                _disclose(group, True)
                children = list(_rows(view, group, row["indent"]))
                if children:
                    row.update(expanded=True, originally_collapsed=True)
                    traverse(children, depth + 1)
                else:
                    warnings.add("Some folders exposed no children in the current view.")
            except (ValueError, RuntimeError, TimeoutError) as error:
                warnings.add(f"Partial scan at {row['name']}: {error}")
            finally:
                _disclose(group, False)

    traverse(list(_rows(view)), 0)
    return rows


def _select_filter(window, identifier, retry=True):
    status, pid = ax.AXUIElementGetPid(window, None)
    if status != ax.kAXErrorSuccess:
        raise RuntimeError("Shapr3D window is no longer available.")
    app = NSRunningApplication.runningApplicationWithProcessIdentifier_(pid)
    if app is None:
        raise RuntimeError("Shapr3D closed during capture.")
    if app.isActive() == False:
        app.activateWithOptions_(0)
        time.sleep(0.3)
    if _window() != window:
        raise RuntimeError("The Shapr3D window changed.")
    button = _find(window, _ITEMS + "button.typeFilter")
    title = {"all_items": "All Items", "sketches": "Sketches"}[identifier]
    if button is not None and _attr(button, "AXValue") == title:
        return
    if button is None or ax.AXUIElementPerformAction(button, "AXPress") != ax.kAXErrorSuccess:
        raise RuntimeError("The Shapr3D Items filter could not be opened.")
    deadline = time.monotonic() + 2
    option = None
    time.sleep(0.3)
    while time.monotonic() < deadline:
        option = _find(window, identifier)
        if option is not None:
            if ax.AXUIElementPerformAction(option, "AXPress") == ax.kAXErrorSuccess:
                time.sleep(0.4)
                while time.monotonic() < deadline:
                    time.sleep(0.06)
                    selector = _find(window, _ITEMS + "button.typeFilter")
                    if selector is not None and _attr(selector, "AXValue") == title:
                        return
            break
        time.sleep(0.05)
    # В Catalyst после смены фильтра второе открытие меню иногда не создаёт AXMenu.
    if retry and option is None and _window() == window:
        toggle_id = "CommonApp.SideMenuHeader.ToggleItemsSidebarButton"
        _view(window)
        toggle = _find(window, toggle_id)
        if toggle is not None and ax.AXUIElementPerformAction(toggle, "AXPress") == ax.kAXErrorSuccess:
            time.sleep(0.45)
            if _find(window, _ITEMS + "view") is None:
                toggle = _find(window, toggle_id)
                if toggle is None or ax.AXUIElementPerformAction(toggle, "AXPress") != ax.kAXErrorSuccess:
                    raise RuntimeError("Reopen the Shapr3D Items panel.")
                time.sleep(0.45)
            return _select_filter(window, identifier, retry=False)
    reason = "menu unavailable" if option is None else "selection not reflected in the sidebar"
    raise RuntimeError(f"Shapr3D could not select the Items filter {identifier}: {reason}.")


@contextmanager
def _sketch_filter(window, requested, current):
    if requested == False or current == "Sketches":
        yield
        return
    if current != "All Items":
        raise RuntimeError("Select All Items before requesting the Sketches filter.")
    try:
        _select_filter(window, "sketches")
        yield
    finally:
        selector = _find(window, _ITEMS + "button.typeFilter")
        if selector is not None and _window() == window and _attr(selector, "AXValue") == "Sketches":
            _select_filter(window, "all_items")


def read_items(window=None, expand_folders=False, sketches_only=False):
    if window is None:
        window = _window()
    title = str(_attr(window, "AXTitle", ""))
    _view(window)
    selector = _find(window, _ITEMS + "button.typeFilter")
    search = _find(window, _ITEMS + "searchField")
    current_filter = str(_attr(selector, "AXValue", "")) if selector is not None else ""
    query = str(_attr(search, "AXValue", "")) if search is not None else ""
    warnings = set()
    with _sketch_filter(window, sketches_only, current_filter):
        rows = _scan(_view(window), expand_folders, warnings)
        if sketches_only or current_filter == "Sketches":
            current_filter = "Sketches"
            for row in rows:
                if row["kind"] == "item":
                    # Пустые папки тоже проходят фильтр Sketches и не имеют AXExpanded.
                    row["kind"] = ("probable_sketch" if re.fullmatch(r"Sketch\s+\d+", row["name"])
                                   else "sketch_or_empty_folder")
            warnings.add("Sketches also shows empty folders. probable_sketch uses the default name. "
                         "Use inspect_design for exact sketch types and planes.")
    if _window() != window or _attr(window, "AXTitle") != title:
        raise RuntimeError("The active project changed during capture.")
    return {
        "project": title,
        "filter": current_filter,
        "search": query,
        "scope": "Rows exposed by Items. Closed folders and offscreen rows may be omitted.",
        "row_count": len(rows),
        "items": _hierarchy(rows),
        "warnings": sorted(warnings),
    }


def attach_geometry(report, geometry):
    def key(name):
        return " ".join(name.casefold().replace("_", " ").split())

    def leaves(rows):
        for row in rows:
            if row.get("hidden"):
                continue
            if row["kind"] == "item":
                yield row
            yield from leaves(row.get("children", ()))

    rows = defaultdict(list)
    parts = defaultdict(list)
    for row in leaves(report["items"]):
        rows[key(row["name"])].append(row)
    for part in geometry["parts"]:
        parts[key(part["name"])].append(part)

    # У 3MF и Items нет общего идентификатора. Повторяющиеся имена не связываем по порядку.
    unmatched = []
    for name, instances in parts.items():
        if name and len(rows[name]) == 1 and len(instances) == 1:
            rows[name][0]["geometry_by_name"] = instances[0]
        else:
            unmatched.extend(instances)
    for row in report["items"]:
        _group_bounds(row)
    report["geometry"] = {
        "source": geometry["source"], "format": geometry["format"],
        "part_count": len(geometry["parts"]), "matched_count": len(geometry["parts"]) - len(unmatched),
        "unmatched_parts": unmatched,
        "coordinates": "World XYZ bounding boxes in mm. Center is the box midpoint. Mesh bounds are approximate.",
    }


def _group_bounds(row):
    part = row.get("geometry_by_name")
    if part is not None:
        return [part]
    parts = [part for child in row.get("children", ()) for part in _group_bounds(child)]
    if len(parts) > 1:
        minimum = [min(part["min_mm"][i] for part in parts) for i in range(3)]
        maximum = [max(part["max_mm"][i] for part in parts) for i in range(3)]
        row["matched_bounds"] = {"part_count": len(parts), **bounds_mm(minimum, maximum)}
    return parts


def filter_items(report, name):
    # Сначала сопоставляем всю сборку, иначе фильтр может сделать повторяющееся имя уникальным.
    term = name.casefold()

    def matching(rows):
        for row in rows:
            if term in row["name"].casefold():
                yield row
            elif row.get("children"):
                children = list(matching(row["children"]))
                if children:
                    yield {k: v for k, v in row.items() if k != "matched_bounds"} | {"children": children}

    report["items"] = list(matching(report["items"]))
    report["name_filter"] = name
    if "geometry" in report:
        geometry = report["geometry"]
        geometry["unmatched_parts"] = [part for part in geometry["unmatched_parts"]
                                       if term in "/".join(part["path"]).casefold()]
