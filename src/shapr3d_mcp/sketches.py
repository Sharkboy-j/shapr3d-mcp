from __future__ import annotations

import json
from collections import Counter
from itertools import islice
from pathlib import Path

_ARRAY_LIMIT = 128


def inspect_sketch(path: Path, layer: str | None = None, offset: int = 0, limit: int = 100) -> dict:
    """Читает геометрию эскиза из пространства модели DXF без изменения файла."""
    import ezdxf
    from ezdxf import units
    from ezdxf.enums import InsertUnits
    from ezdxf.lldxf.const import DXF2000, DXFError

    if path.suffix.lower() != ".dxf":
        raise ValueError("Export the sketch as DXF before inspecting it.")
    if offset < 0 or limit < 1 or limit > 500:
        raise ValueError("offset must be non-negative and limit must be 1..500.")
    doc = ezdxf.readfile(path, errors="replace")
    # У файлов без HEADER ezdxf создаёт заголовок R12 с фиктивными метрами.
    code = doc.units if (doc.loaded_dxfversion or "") >= DXF2000 else 0
    try:
        factor = units.conversion_factor(code, units.MM) if code > 0 else None
    except (TypeError, ValueError):
        # Пропуски в таблице ezdxf для микродюймов, милов и геодезических единиц США.
        survey_foot = 1200000 / 3937
        factor = {
            InsertUnits.Microinches: 0.0000254, InsertUnits.Mils: 0.0254,
            InsertUnits.USSurveyFeet: survey_foot, InsertUnits.USSurveyInch: survey_foot / 12,
            InsertUnits.USSurveyYard: survey_foot * 3, InsertUnits.USSurveyMile: survey_foot * 5280,
        }.get(code)
    scale = factor or 1.0

    def point(coords):
        return [float(component) * scale for component in coords]

    def geometry(entity, kind):
        dxf = entity.dxf
        if kind == "LINE":
            return {"start": point(dxf.start), "end": point(dxf.end)}
        if kind in ("CIRCLE", "ARC"):
            ocs = entity.ocs()
            curve = dict(center=point(ocs.to_wcs(dxf.center)), radius=dxf.radius * scale,
                         normal=list(ocs.uz))
            if kind == "ARC":
                curve.update(start=point(entity.start_point), end=point(entity.end_point),
                             start_deg_ocs=dxf.start_angle, end_deg_ocs=dxf.end_angle,
                             ocs_x_axis=list(ocs.ux))
            return curve
        if kind == "ELLIPSE":
            return dict(center=point(dxf.center), major_axis=point(dxf.major_axis),
                        minor_axis=point(entity.minor_axis), ratio=dxf.ratio,
                        start_param_rad=dxf.start_param, end_param_rad=dxf.end_param)
        if kind in ("LWPOLYLINE", "POLYLINE"):
            if kind == "LWPOLYLINE":
                vertices = entity.vertices_in_wcs()
                bulges = (float(vertex[4]) for vertex in entity)
            else:
                vertices = entity.points_in_wcs()
                bulges = (vertex.dxf.bulge for vertex in entity.vertices)
            polyline = dict(closed=entity.is_closed, vertex_count=len(entity),
                            vertices=[point(p) for p in islice(vertices, _ARRAY_LIMIT)],
                            truncated=len(entity) > _ARRAY_LIMIT)
            if kind == "LWPOLYLINE" or entity.is_2d_polyline:
                polyline.update(normal=list(entity.ocs().uz), bulges=list(islice(bulges, _ARRAY_LIMIT)))
            return polyline
        if kind == "SPLINE":
            spline = dict(degree=dxf.degree, closed=entity.closed, flags=dxf.flags, truncated=False)
            for name in ("control_points", "fit_points", "knots", "weights"):
                sequence = getattr(entity, name)
                convert = point if name.endswith("_points") else float
                spline[name] = [convert(item) for item in islice(sequence, _ARRAY_LIMIT)]
                spline[name + "_count"] = len(sequence)
                if len(sequence) > _ARRAY_LIMIT:
                    spline["truncated"] = True
            for name in ("start_tangent", "end_tangent"):
                if dxf.hasattr(name):
                    spline[name] = point(dxf.get(name))
            return spline
        return {"unsupported": True}

    layers = Counter({entry.dxf.name: 0 for entry in doc.layers})
    counts, unsupported = Counter(), Counter()
    entities = []
    remaining = 32000
    total = 0
    for entity in doc.modelspace():
        name = getattr(entity.dxf, "layer", "0")
        layers[name] += 1
        if layer is not None and name.casefold() != layer.casefold():
            continue
        kind = entity.dxftype()
        if kind == "POLYLINE" and (entity.is_polygon_mesh or entity.is_poly_face_mesh):
            kind = entity.get_mode()
        elif kind == "POLYLINE" and entity.dxf.flags & (
            entity.CURVE_FIT_VERTICES_ADDED | entity.SPLINE_FIT_VERTICES_ADDED
        ):
            kind = "FITTED_POLYLINE"
        total += 1
        counts[kind] += 1
        if kind not in ("LINE", "ARC", "CIRCLE", "ELLIPSE", "LWPOLYLINE", "POLYLINE", "SPLINE"):
            unsupported[kind] += 1
        if total <= offset or len(entities) >= limit or remaining <= 0:
            continue
        identity = {"type": kind, "layer": name, "handle": entity.dxf.handle}
        try:
            record = identity | geometry(entity, kind)
            size = len(json.dumps(record, allow_nan=False, ensure_ascii=False))
        except (DXFError, ValueError, TypeError, ArithmeticError, IndexError) as error:
            record = identity | {"error": str(error)[:160]}
            size = len(json.dumps(record, ensure_ascii=False))
        remaining -= size
        if remaining >= 0 or len(entities) == 0:
            entities.append(record)

    end = offset + len(entities)
    return {
        "file": str(path), "insunits": code, "source_units": units.unit_name(code),
        "units": "mm" if factor is not None else "drawing_units", "mm_per_unit": factor,
        "coordinates": "DXF modelspace WCS XYZ. Arc angles are CCW in OCS. Bulges start at each vertex.",
        "limitations": "Exported curves only. No project placement, sketch constraints, widths, "
                       f"paper space or block expansion. Arrays are capped at {_ARRAY_LIMIT} entries.",
        "layers": dict(islice(layers.items(), 256)), "layer_count": len(layers),
        "layers_truncated": len(layers) > 256, "layer": layer, "total": total, "types": dict(counts),
        "unsupported_types": dict(unsupported), "offset": offset, "returned": len(entities),
        "page_incomplete": any(e.get("truncated") or e.get("unsupported") or "error" in e for e in entities),
        "next_offset": end if end < total else None, "entities": entities,
    }
