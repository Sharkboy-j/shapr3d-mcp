"""Чтение экспортированных .shapr по реализации CzechPrint3D/shapr3d-bridge.

Сведения о формате, авторах и лицензиях приведены в THIRD_PARTY_LICENSES.md.
"""

import contextlib
import json
import math
import shutil
import sqlite3
import struct
import tempfile
import zipfile
import zlib
from pathlib import Path

PARAMETERS = json.loads((Path(__file__).parent / "data" / "operation_parameters.json").read_text(encoding="utf-8"))
NEWEST_TESTED_SCHEMA = 343000
NAMED_PARAMETERS_SINCE = 203000
CURVES = {0: "line", 1: "arc", 2: "circle", 3: "spline", 5: "ellipse"}
MAX_DATABASE = 2 * 1024**3
MAX_RATIO = 100
OPERATORS = "+-*/"

_NUMBERS = {0xCA: ">f", 0xCB: ">d", 0xCC: ">B", 0xCD: ">H", 0xCE: ">I", 0xCF: ">Q",
            0xD0: ">b", 0xD1: ">h", 0xD2: ">i", 0xD3: ">q"}
_SIZED = {0xD9: 1, 0xDA: 2, 0xDB: 4, 0xC4: 1, 0xC5: 2, 0xC6: 4}


def msgpack(b, i=0):
    """Декодирует одно значение MessagePack и возвращает следующую позицию."""
    t = b[i]
    i += 1
    if t < 0x80:
        return t, i
    if t >= 0xE0:
        return t - 256, i
    if t < 0x90:
        return _map(b, i, t & 15)
    if t < 0xA0:
        return _array(b, i, t & 15)
    if t < 0xC0:
        n = t & 31
        if i + n > len(b):
            raise ValueError("Truncated MessagePack string")
        return b[i:i + n].decode("utf-8", "replace"), i + n
    if t in (0xC0, 0xC2, 0xC3):
        return {0xC0: None, 0xC2: False, 0xC3: True}[t], i
    if t in _NUMBERS:
        n = struct.calcsize(_NUMBERS[t])
        return struct.unpack(_NUMBERS[t], b[i:i + n])[0], i + n
    if t in _SIZED:
        n = _SIZED[t]
        size = int.from_bytes(b[i:i + n], "big")
        if i + n + size > len(b):
            raise ValueError("Truncated MessagePack payload")
        s = b[i + n:i + n + size]
        return (s.decode("utf-8", "replace") if t >= 0xD9 else s), i + n + size
    if t in (0xDC, 0xDD):
        n = 2 if t == 0xDC else 4
        return _array(b, i + n, int.from_bytes(b[i:i + n], "big"))
    if t in (0xDE, 0xDF):
        n = 2 if t == 0xDE else 4
        return _map(b, i + n, int.from_bytes(b[i:i + n], "big"))
    raise ValueError(f"unknown MessagePack code {t:#x}")


def _array(b, i, n):
    if n > 100000 or n > len(b) - i:
        raise ValueError("Invalid array length")
    out = []
    for _ in range(n):
        v, i = msgpack(b, i)
        out.append(v)
    return out, i


def _map(b, i, n):
    if n > 100000 or n * 2 > len(b) - i:
        raise ValueError("Invalid map length")
    out = {}
    for _ in range(n):
        k, i = msgpack(b, i)
        out[str(k)], i = msgpack(b, i)
    return out, i


def _bytes(x):
    return b"" if x is None else x if isinstance(x, bytes) else str(x).encode("utf-8")


def _text(x):
    return _bytes(x).decode("utf-8", "replace")


def _name(x):
    """Имя без управляющих символов."""
    return "".join(c if c.isprintable() else " " for c in _text(x)[:200]).strip()


def _mm(x):
    length = float(x) * 1000
    if math.isfinite(length) == False:
        raise ValueError("Invalid length")
    return round(length, 6) + 0.0


_PARSE_ERRORS = (ValueError, TypeError, IndexError, KeyError, AttributeError, ArithmeticError,
                 RecursionError, struct.error)


@contextlib.contextmanager
def _database(path):
    if path.suffix.lower() != ".shapr":
        raise ValueError("Select a .shapr export.")
    with tempfile.TemporaryDirectory(prefix="shapr3d-") as directory:
        database = Path(directory) / "workspace"
        with zipfile.ZipFile(path) as archive:
            if any(member.flag_bits & 1 for member in archive.infolist()):
                raise ValueError("Encrypted .shapr archives are unsupported.")
            if archive.namelist().count("workspace") != 1:
                raise ValueError("Expected a single workspace database in the .shapr export.")
            entry = archive.getinfo("workspace")
            if entry.file_size > MAX_DATABASE or (
                entry.file_size > 50000000 and entry.file_size > MAX_RATIO * entry.compress_size
            ):
                raise ValueError("The design database exceeds the size or compression limit.")
            with archive.open(entry) as source, database.open("xb") as target:
                header = source.read(16)
                if header != b"SQLite format 3\x00":
                    raise ValueError("Unsupported or encrypted workspace database.")
                target.write(header)
                shutil.copyfileobj(source, target)
        uri = database.as_uri() + "?mode=ro&immutable=1"
        with contextlib.closing(sqlite3.connect(uri, uri=True)) as connection:
            connection.execute("PRAGMA trusted_schema=OFF")
            connection.execute("PRAGMA query_only=ON")
            yield connection


def _plane(row):
    if any(v is None or math.isfinite(v) == False for v in row):
        return None
    normal, u = row[3:6], row[6:9]
    if any(abs(math.hypot(*axis) - 1) > 0.00001 for axis in (normal, u)):
        return None
    if abs(math.sumprod(normal, u)) > 0.00001:
        return None
    a, b, c = normal
    x, y, z = u
    return {"origin_mm": [_mm(v) for v in row[:3]], "normal": list(normal),
            "u_axis": list(u), "v_axis": [b*z-c*y, c*x-a*z, a*y-b*x]}


class Design:
    def __init__(self, connection):
        self.connection = connection
        self.warnings = []
        self.tables = {r[0] for r in connection.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        if self.tables.isdisjoint({"HistoryTreeNodes", "HistoryFolders", "SketchControllers"}):
            raise ValueError("Unsupported Shapr3D workspace schema.")
        self.settings = {_text(k): v for k, v in self.rows("Settings", "SettingName, SettingValue")}
        self.schema = self._int("SchemaVersion")
        if self.schema is None or self.schema > NEWEST_TESTED_SCHEMA or self.schema < NAMED_PARAMETERS_SINCE:
            self.warn("Unverified schema version. Parameter names are omitted.")
        self.nodes = {}
        for node_id, kind, props in self.rows("HistoryTreeNodes", "HistoryTreeNodeID, HistoryTreeNodeType, Properties"):
            try:
                raw = _bytes(props)
                payload = json.loads(raw) if raw.lstrip()[:1] == b"{" else msgpack(raw)[0]
                self.nodes[node_id] = (kind, payload)
            except _PARSE_ERRORS:
                self.warn("Some history nodes could not be decoded.")
        try:
            self.suppressed = set(json.loads(_text(self.settings.get("HistorySuppressedNodes")) or "{}").get("nodes") or [])
        except _PARSE_ERRORS:
            self.warn("Unknown suppression state.")
            self.suppressed = None
        self.sketches = {}
        columns = ("SketchID, Name, IsHidden, PlaneCenterX, PlaneCenterY, PlaneCenterZ, "
                   "PlaneNormX, PlaneNormY, PlaneNormZ, PlaneUDirX, PlaneUDirY, PlaneUDirZ")
        for sid, name, hidden, *axes in self.rows("SketchControllers", columns, "ORDER BY SketchID"):
            try:
                plane = _plane(axes)
            except _PARSE_ERRORS:
                plane = None
            self.sketches[sid] = {"id": sid, "name": _name(name), "hidden": bool(hidden),
                                  "plane": plane, "curve_count": 0}
        for sid, count in self.rows("SketchCurves", "SketchID, count(*)", "GROUP BY SketchID"):
            if sid in self.sketches:
                self.sketches[sid]["curve_count"] = count
        self.folders = {}
        for fid, name, hidden, kids in self.rows("HistoryFolders", "FolderID, FolderName, Hidden, NamedChildren"):
            try:
                elements = json.loads(_text(kids) or "{}").get("elements") or []
                if isinstance(elements, list) == False or any(isinstance(e, dict) == False for e in elements):
                    raise ValueError()
            except _PARSE_ERRORS:
                self.warn("Some folder entries could not be decoded.")
                elements = []
            self.folders[_folder_key(fid)] = {"name": _name(name), "hidden": bool(hidden), "elements": elements}

    def warn(self, message):
        if message not in self.warnings:
            self.warnings.append(message)

    def rows(self, table, columns, suffix="", args=()):
        if table not in self.tables:
            self.warn(f"Missing table: {table}")
            return
        try:
            yield from self.connection.execute(f"SELECT {columns} FROM {table} {suffix}", args)
        except sqlite3.Error:
            self.warn(f"Cannot read {table} in this workspace schema.")

    def _int(self, key):
        v = self.settings.get(key)
        try:
            return v if isinstance(v, int) else int(_text(v))
        except (TypeError, ValueError):
            return None

    def step(self, i, details=False):
        node = self.nodes.get(i)
        if node is None or node[0] != 2:
            return None
        v = node[1]
        if isinstance(v, dict):
            name, op, params = v.get("stepName"), v.get("functionName"), v.get("parameters") or []
        else:
            k = next((k for k in range(len(v) - 1) if isinstance(v[k], str) and isinstance(v[k + 1], str)), None)
            if k is None:
                return None
            name, op = v[k], v[k + 1]
            params = v[k + 2] if len(v) > k + 2 and isinstance(v[k + 2], list) else []
        step = {"id": i, "name": _name(name), "operation": _name(op), "parameter_count": len(params),
                "suppressed": i in self.suppressed if self.suppressed is not None else None}
        if details == False:
            return step
        known_schema = NAMED_PARAMETERS_SINCE <= (self.schema or 0) <= NEWEST_TESTED_SCHEMA
        names = PARAMETERS.get(op, []) if known_schema else []
        out = []
        for n, pid in enumerate(params):
            known = names[n] if n < len(names) else {}
            try:
                node = self.nodes.get(int(pid), (None, None))
                formula = self.formula(int(pid)) if node[0] in (2, 5) else None
                parameter = {"formula": formula} if formula else _parameter(node[1])
                if "values" in known and "option" in parameter:
                    parameter["meaning"] = known["values"].get(str(parameter["option"]))
            except _PARSE_ERRORS:
                parameter = {"unreadable": True}
            out.append({"name": known.get("label") or known.get("name") or f"#{n}", **parameter})
        return step | {"parameters": out}

    def formula(self, i, depth=0):
        """Расчётное значение, если удалось прочитать формулу."""
        kind, v = self.nodes.get(i, (None, None))
        try:
            if depth > 8:
                return None
            if kind == 5:
                return _name(v[0])
            if kind == 3:
                q = _parameter(v)
                return f"{q['mm']:g} mm" if "mm" in q else f"{q['deg']:g}°" if "deg" in q else f"{q['si_value']:g}" if "si_value" in q else None
            if kind == 2 and v[3] == "ArithmeticBinaryOperation":
                a, b = (self.formula(int(x), depth + 1) for x in v[4][1:3])
                text = f"{a} {OPERATORS[_parameter(self.nodes[v[4][0]][1])['option']]} {b}"
                return (f"({text})" if depth else text) if a and b and len(text) <= 500 else None
            if kind == 2 and v[3] == "ApplyUnit":
                number = self.formula(int(v[4][0]), depth + 1)
                unit = _parameter(self.nodes[v[4][1]][1]).get("option")
                return number and (f"{number} mm" if unit == 0 else f"{number} (unit {unit})")
        except (TypeError, IndexError, KeyError, ValueError):
            pass
        return None

    def order(self):
        """Порядок шагов и переменных в истории."""
        for t, v in self.nodes.values():
            if t == 0:
                return [int(x) for x in next((x for x in (v.values() if isinstance(v, dict) else v) if isinstance(x, list)), [])]
        return []

    def history(self):
        try:
            order = self.order()
        except _PARSE_ERRORS:
            order = []
        if len(order) == 0 and self.nodes:
            self.warn("No history order found. Listing operation nodes in database order.")
            order = [i for i, (kind, _) in self.nodes.items() if kind == 2]
        for i in order:
            try:
                step = self.step(i)
                if step:
                    yield step
            except _PARSE_ERRORS:
                self.warn("Some history steps could not be decoded.")

    def tree(self):
        nested = {_element_id(e) for f in self.folders.values() for e in f["elements"] if e.get("type") == 0}
        roots = [k for k, f in self.folders.items() if f["name"] == "root"] or [
            k for k in self.folders if k not in nested]
        pending = [(key, None, False) for key in reversed(roots)]
        seen = set()
        while pending:
            key, parent, hidden = pending.pop()
            if key in seen:
                self.warn("Repeated folder references omitted.")
                continue
            seen.add(key)
            folder = self.folders[key]
            hidden = hidden or folder["hidden"]
            yield {"kind": "folder", "id": key, "parent": parent, "name": folder["name"], "hidden": hidden}
            for entry in folder["elements"]:
                kind, ref = entry.get("type"), _element_id(entry)
                if kind == 0 and ref in self.folders:
                    pending.append((ref, key, hidden))
                elif kind == 2 and ref.isdecimal() and len(ref) < 20 and int(ref) in self.sketches:
                    sketch = self.sketches[int(ref)]
                    sketch["hidden"] = hidden or sketch["hidden"]
                    yield {"kind": "sketch", "parent": key, "id": sketch["id"],
                           "name": sketch["name"], "hidden": sketch["hidden"]}
                else:
                    label = {5: "image", 6: "body or plane"}.get(kind, "unknown")
                    yield {"kind": label, "id": ref[:100], "parent": key, "type": kind}
        if len(seen) < len(self.folders):
            self.warn("Some folders are disconnected or cyclic.")


def _element_id(e):
    ref = e.get("id", "")
    return _folder_key(ref) if e.get("type") == 0 else str(ref)


def _folder_key(fid):
    """Идентификаторы папок хранятся как 16 байт или текст, в ссылках они шестнадцатеричные."""
    if isinstance(fid, bytes):
        try:
            s = fid.decode("ascii")
        except UnicodeDecodeError:
            return fid.hex()
        if len(fid) == 16 and s.isprintable() == False:
            return fid.hex()
        fid = s
    return str(fid).lower().replace("-", "")


def _parameter(v):
    """Числовые параметры шага в миллиметрах и градусах."""
    try:
        tagged = v[0][0]
        tag, payload = tagged[0], (tagged[1] if len(tagged) > 1 else None)
    except (TypeError, IndexError, KeyError):
        return {"unreadable": True}
    try:
        if tag == 12:
            unit, si = payload
            if unit[0] == 1:
                return {"mm": _mm(si)}
            if unit[0] == 2:
                return {"deg": round(math.degrees(si), 6) + 0.0}
            return {"si_value": si, "unit": unit}
        if tag == 1:
            return {"bool": bool(payload)}
        if tag == 2:
            return {"option": payload}
        if tag == 9:
            return {"references": len(payload) if isinstance(payload, list) else 0}
        if tag == 10:
            return {"sketch_id": payload}
        if tag in (7, 11):
            return {"reference": payload}
        if tag == 0:
            return {"empty": True}
        if tag == 6:
            return {"position_mm": [_mm(x) for x in payload[0]], "directions": payload[1:]}
    except (TypeError, IndexError, ValueError):
        pass
    return {"unsupported": True}


def curve(cid, data):
    """Кривая в локальных координатах эскиза (мм)."""
    try:
        d = json.loads(_text(data))
    except ValueError:
        return {"id": cid, "type": "unreadable"}

    def pt(b):
        return [_mm(b["x"]), _mm(b["y"])]

    k = {"id": cid, "type": CURVES.get(d.get("type"), f"type {d.get('type')}")}
    try:
        if d["type"] == 0:
            a, b = pt(d["start"]), pt(d["end"])
            k.update({"from": a, "to": b, "length_mm": round(math.dist(a, b), 6)})
        elif d["type"] == 1:
            s, a, b = pt(d["center"]), pt(d["start"]), pt(d["end"])
            k.update({"center": s, "from": a, "to": b, "radius_mm": round(math.dist(s, a), 6)})
        elif d["type"] == 2:
            k.update({"center": pt(d["center"]), "radius_mm": _mm(d["radius"]), "diameter_mm": _mm(2 * d["radius"])})
        elif d["type"] == 3:
            k.update({"degree": d.get("degree"), "control_points": [pt(b) for b in d["controlPoints"][:128]],
                      "truncated": len(d["controlPoints"]) > 128})
        elif d["type"] == 5:
            k.update({"center": pt(d["center"]), "major_radius_mm": _mm(d["majorRadius"]), "minor_radius_mm": _mm(d["minorRadius"]),
                      "direction": [d["direction"]["x"], d["direction"]["y"]]})
        else:
            k["unsupported"] = True
    except (KeyError, TypeError):
        k["unreadable"] = True
    return k


def _curve_geometry(cid, data, plane):
    try:
        uv = curve(cid, data)
        result = {"id": uv.pop("id"), "type": uv.pop("type"), "uv": uv}
        if plane:
            def xyz(pair):
                u, v = pair
                return [round(o + u*x + v*y, 6) for o, x, y in
                        zip(plane["origin_mm"], plane["u_axis"], plane["v_axis"])]

            points = {k: xyz(uv[k]) for k in ("from", "to", "center") if k in uv}
            if "control_points" in uv:
                points["control_points"] = [xyz(pair) for pair in uv["control_points"]]
            if points:
                result["xyz_mm"] = points
        return result
    except _PARSE_ERRORS:
        return {"id": cid, "unreadable": True}


def _page(result, collections, offset, limit):
    # Общий размер страницы для всех списков, чтобы offset не пропускал элементы.
    total = max(map(len, collections.values()), default=0)
    remaining = 32000
    pages = {name: [] for name in collections}
    end = offset
    for i in range(offset, min(offset + limit, total)):
        row = {}
        for name, items in collections.items():
            if i >= len(items):
                continue
            item = items[i]
            try:
                encoded = json.dumps(item, allow_nan=False, ensure_ascii=False)
                if len(encoded) > 16000:
                    raise ValueError()
                remaining -= len(encoded)
                row[name] = item
            except _PARSE_ERRORS:
                row[name] = {"index": i, "error": "Unsupported or oversized item."}
        if remaining < 0 and i > offset:
            break
        for name, item in row.items():
            pages[name].append(item)
        end = i + 1
    return result | pages | {"offset": offset, "next_offset": end if end < total else None,
                             "totals": {k: len(v) for k, v in collections.items()}}


def inspect_design(path: Path, sketch_id: int | None = None, step_id: int | None = None,
                   offset: int = 0, limit: int = 100) -> dict:
    """Читает данные экспортированного проекта без доступа к рабочей базе Shapr3D."""
    if sketch_id is not None and step_id is not None:
        raise ValueError("Specify either sketch_id or step_id.")
    if offset < 0 or limit < 1 or limit > 500:
        raise ValueError("offset must be non-negative and limit must be 1..500.")
    try:
        with _database(path) as connection:
            design = Design(connection)
            tree = list(design.tree())
            history = []
            after_breakpoint = False
            for operation in design.history():
                if operation["operation"] == "UserBreakpoint":
                    after_breakpoint = True
                    continue
                if after_breakpoint:
                    operation["after_breakpoint"] = True
                    design.warn("History includes steps after the rollback point. They may not affect the current model.")
                history.append(operation)
            result = {
                "file": str(path), "schema": design.schema, "warnings": design.warnings,
                "parasolid": _name(design.settings.get("Latest_ParasolidVersion")
                                   or design.settings.get("Create_ParasolidVersion")),
                "sketch_count": len(design.sketches), "history_count": len(history),
                "limitations": "Undocumented .shapr export. Tree entries may include removed items. "
                               "Bodies and planes cannot be distinguished. Use STEP for solid geometry.",
            }
            if sketch_id is not None:
                sketch = design.sketches.get(sketch_id)
                if sketch is None:
                    raise ValueError(f"No sketch with id {sketch_id}.")
                if sketch["plane"] is None:
                    design.warn("No valid sketch plane. Only local UV coordinates are available.")
                result.update(sketch=sketch, units="mm")
                rows = design.rows("SketchCurves", "CurveID, Data",
                                   "WHERE SketchID=? ORDER BY CurveID LIMIT ? OFFSET ?", (sketch_id, limit, offset))
                curves = [_curve_geometry(cid, data, sketch["plane"]) for cid, data in rows]
                page = _page(result, {"curves": curves}, 0, limit)
                end = offset + len(page["curves"])
                page.update(offset=offset, totals={"curves": sketch["curve_count"]},
                            next_offset=end if end > offset and end < sketch["curve_count"] else None)
                return page
            if step_id is not None:
                step = design.step(step_id, details=True)
                if step is None:
                    raise ValueError(f"No history step with id {step_id}.")
                if any(op["id"] == step_id and op.get("after_breakpoint") for op in history):
                    step["after_breakpoint"] = True
                parameters = step.pop("parameters")
                return _page(result | {"step": step}, {"parameters": parameters}, offset, limit)
            sections = {"tree": tree, "history": history, "sketches": list(design.sketches.values())}
            if "Metadata" in design.tables:
                sections["body_names_in_history"] = sorted({
                    _name(row[0]) for row in design.rows("Metadata", "Data", "WHERE MetadataTypeID=0")
                })
            return _page(result, sections, offset, limit)
    except (sqlite3.Error, zipfile.BadZipFile, zlib.error, NotImplementedError, EOFError) as error:
        raise ValueError("Unreadable .shapr archive or SQLite workspace.") from error
    except (TypeError, KeyError, AttributeError, IndexError, ArithmeticError, RecursionError, struct.error) as error:
        raise ValueError("Unsupported .shapr workspace structure.") from error
