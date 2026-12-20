"""Read-only queries over exported SHAPR files; never edits a Shapr3D database."""
from __future__ import annotations

import json

from .cad_tools import Operations
from .shapr_file import inspect_design, _database


def collect(path, **query):
    result = {}
    offset = 0
    while True:
        page = inspect_design(path, offset=offset, limit=500, **query)
        collections = page.get("totals", {})
        if not result:
            result = {k: v for k, v in page.items() if k not in collections and k not in {"offset", "next_offset"}}
            result.update({k: [] for k in collections})
        for key in collections:
            result[key].extend(page[key])
        following = page.get("next_offset")
        if following is None:
            return result
        if following <= offset:
            raise ValueError("SHAPR pagination did not advance.")
        offset = following


def register(s):
    ops = Operations(s)

    @s.mcp.tool()
    def search_design(path: str, query: str, section: str = "all", offset: int = 0, limit: int = 100) -> dict:
        """Search SHAPR tree, history and sketches by case-insensitive text. Read-only, paginated.
        Search operates on parsed export metadata, not on live or encrypted project storage.
        """
        if section not in {"all", "tree", "history", "sketches"} or not query.strip():
            raise ValueError("Provide query and section all/tree/history/sketches.")
        if offset < 0 or not 1 <= limit <= 500:
            raise ValueError("Use non-negative offset and limit 1..500.")
        data = collect(s._resolve(path))
        keys = ("tree", "history", "sketches") if section == "all" else (section,)
        matches = [{"section": key, "item": row} for key in keys for row in data.get(key, [])
                   if query.casefold() in json.dumps(row, ensure_ascii=False).casefold()]
        end = offset + limit
        return {"total": len(matches), "matches": matches[offset:end], "warnings": data["warnings"],
                "next_offset": end if end < len(matches) else None}

    @s.mcp.tool()
    def export_design_report(path: str, name: str, include_curves: bool = False) -> dict:
        """Write a complete paginated SHAPR metadata report to JSON; optionally include sketch UV/XYZ curves.
        Unsupported schemas and undecoded curves remain explicitly marked in the report.
        """
        src = s._resolve(path)
        base = ops.output(name, ["json"])
        report = collect(src)
        if include_curves:
            report["sketch_geometry"] = [collect(src, sketch_id=row["id"]) for row in report.get("sketches", [])]
        out = base.parent / (base.name + ".json")
        out.write_text(json.dumps(report, ensure_ascii=False, indent=2, allow_nan=False), encoding="utf-8")
        return {"file": str(out), "schema": report["schema"], "sketch_count": report["sketch_count"],
                "history_count": report["history_count"], "warnings": report["warnings"]}

    @s.mcp.tool()
    def compare_designs(before: str, after: str, offset: int = 0, limit: int = 100) -> dict:
        """Compare SHAPR metadata by local IDs: added/removed/changed tree, history and sketch records.
        IDs are meaningful across versions of the SAME project; this is not a solid-geometry comparison.
        """
        if offset < 0 or not 1 <= limit <= 500:
            raise ValueError("Use non-negative offset and limit 1..500.")
        a, b = collect(s._resolve(before)), collect(s._resolve(after))
        changes = []
        for section in ("tree", "history", "sketches"):
            def index(data):
                # Tree IDs may repeat across kinds and parent folders.
                return {(r.get("kind"), r.get("id"), r.get("parent")): r for r in data.get(section, [])}
            left, right = index(a), index(b)
            for key in sorted(left.keys() | right.keys(), key=str):
                if key not in left:
                    changes.append({"section": section, "change": "added", "after": right[key]})
                elif key not in right:
                    changes.append({"section": section, "change": "removed", "before": left[key]})
                elif left[key] != right[key]:
                    changes.append({"section": section, "change": "changed", "before": left[key], "after": right[key]})
        end = offset + limit
        return {"total": len(changes), "changes": changes[offset:end],
                "next_offset": end if end < len(changes) else None,
                "warnings": list(dict.fromkeys(a["warnings"] + b["warnings"])),
                "limitations": "Metadata only; curve coordinates and step parameter values are not compared. IDs must belong to the same project."}

    @s.mcp.tool()
    def inspect_design_constraints(path: str, sketch_id: int | None = None,
                                    source: str = "constraints", offset: int = 0, limit: int = 100) -> dict:
        """Read raw constraint records from a SHAPR export, optionally for one sketch.
        source=constraints or history. Numeric type codes and raw values retain source semantics;
        no guessed constraint names or unit conversion. This does not modify constraints.
        """
        if source not in {"constraints", "history"} or offset < 0 or not 1 <= limit <= 500:
            raise ValueError("source must be constraints/history, offset >= 0, limit 1..500.")
        table, cols = ("Constraints", ["ConstraintID", "SketchID", "Data", "IsBroken"]) if source == "constraints" else (
            "HistorySketchConstraints", ["DescriptorID", "SketchID", "ConstraintType", "MaterializedOrBrokenConstraintID", "Data"])
        with _database(s._resolve(path)) as c:
            existing = {row[1] for row in c.execute(f'PRAGMA table_info("{table}")')}
            if not set(cols) <= existing:
                raise ValueError(f"Unsupported or missing {table} table.")
            where, args = (" WHERE SketchID=?", [sketch_id]) if sketch_id is not None else ("", [])
            total = c.execute(f'SELECT count(*) FROM "{table}"' + where, args).fetchone()[0]
            rows = c.execute(f'SELECT {", ".join(cols)} FROM "{table}"' + where + f' ORDER BY {cols[0]} LIMIT ? OFFSET ?',
                             [*args, limit, offset])
            items = []
            remaining = 32000
            for row in rows:
                item = dict(zip(cols, row))
                for key, value in item.items():
                    if isinstance(value, bytes):
                        item[key] = value.decode("utf-8", "replace")
                try:
                    item["Data"] = json.loads(item["Data"])
                except (ValueError, TypeError):
                    item["Data"] = {"unreadable": True}
                size = len(json.dumps(item, ensure_ascii=False))
                if size > 16000:
                    item = {cols[0]: item[cols[0]], "error": "Oversized constraint record"}
                    size = len(json.dumps(item))
                if size > remaining and items:
                    break
                remaining -= size
                items.append(item)
        end = offset + len(items)
        return {"source": table, "total": total, "constraints": items,
                "next_offset": end if end < total else None,
                "limitations": "Raw undocumented records. Numeric type IDs and source units are not interpreted."}

    @s.mcp.tool()
    def export_design_sketch(path: str, sketch_id: int, name: str) -> dict:
        """Export supported SHAPR sketch lines/circles to a local-plane DXF in mm.
        Other curves are reported as skipped; no approximation of unknown arc/spline semantics.
        The original UV-to-world plane is returned for placement. Constraints are not transferred.
        """
        import ezdxf
        data = collect(s._resolve(path), sketch_id=sketch_id)
        doc = ezdxf.new("R2010", units=ezdxf.units.MM)
        skipped = []
        for curve in data["curves"]:
            uv = curve.get("uv", {})
            if curve.get("unreadable") or uv.get("unreadable"):
                skipped.append({"id": curve["id"], "reason": "unreadable"})
            elif curve["type"] == "line":
                doc.modelspace().add_line(uv["from"], uv["to"])
            elif curve["type"] == "circle":
                doc.modelspace().add_circle(uv["center"], uv["radius_mm"])
            else:
                skipped.append({"id": curve["id"], "reason": curve["type"]})
        if not len(doc.modelspace()):
            raise ValueError("No supported lines or circles in this sketch; no file written.")
        base = ops.output(name, ["dxf"])
        out = base.parent / (base.name + ".dxf")
        doc.saveas(out)
        return {"file": str(out), "entities": len(doc.modelspace()), "plane": data["sketch"]["plane"],
                "complete": not skipped, "skipped_count": len(skipped), "skipped": skipped[:100],
                "warnings": data["warnings"], "coordinates": "local sketch UV, mm; constraints not transferred"}

    return {f.__name__: f for f in (search_design, export_design_report, compare_designs,
                                   inspect_design_constraints, export_design_sketch)}
