"""DXF authoring, previews and parametric profiles for STEP exchange."""
from __future__ import annotations

import math

from .cad_tools import Operations, finite, plane_at, vector


def polygon(points):
    from build123d import Wire
    if not 3 <= len(points) <= 10000:
        raise ValueError("A polygon needs 3..10000 XY points.")
    if any(len(p) != 2 for p in points):
        raise ValueError("Use XY pairs in mm.")
    return Wire.make_polygon([(finite(p[0]), finite(p[1]), 0) for p in points])


def profile(points, holes=None):
    from build123d import Face
    face = Face(polygon(points), [polygon(p) for p in (holes or [])])
    if not face.is_valid or face.area <= 0:
        raise ValueError("Profile is invalid, self-intersecting or empty.")
    return face


def register(s):
    ops = Operations(s)

    @s.mcp.tool()
    def create_sketch(name: str, entities: list[dict]) -> dict:
        """Write DXF in mm from 1..10000 entities: line(start,end), circle(center,radius),
        arc(center,radius,start_deg,end_deg), polyline(points,closed). Each has type and optional layer.
        Coordinates are XY pairs. Arc angles run counterclockwise in degrees.
        """
        import ezdxf
        if not 1 <= len(entities) <= 10000:
            raise ValueError("Provide 1..10000 entities.")
        doc = ezdxf.new("R2010", units=ezdxf.units.MM)
        model = doc.modelspace()
        def xy(p):
            if len(p) != 2:
                raise ValueError("Coordinates must be XY pairs.")
            return [finite(x) for x in p]
        for entity in entities:
            kind = entity["type"].lower()
            layer = str(entity.get("layer", "0"))
            if layer not in doc.layers:
                doc.layers.new(layer)
            attrs = {"layer": layer}
            if kind == "line":
                model.add_line(xy(entity["start"]), xy(entity["end"]), dxfattribs=attrs)
            elif kind in {"circle", "arc"}:
                center, radius = xy(entity["center"]), finite(entity["radius"], "radius", True)
                if kind == "circle":
                    model.add_circle(center, radius, dxfattribs=attrs)
                else:
                    model.add_arc(center, radius, finite(entity["start_deg"]), finite(entity["end_deg"]), dxfattribs=attrs)
            elif kind == "polyline":
                points = entity["points"]
                if not 2 <= len(points) <= 10000:
                    raise ValueError("Polyline needs 2..10000 points.")
                model.add_lwpolyline([xy(p) for p in points], close=bool(entity.get("closed", False)), dxfattribs=attrs)
            else:
                raise ValueError(f"Unsupported sketch entity: {kind}")
        out = ops.output(name, ["dxf"])
        out = out.parent / (out.name + ".dxf")
        doc.saveas(out)
        return {"file": str(out), "entities": len(model), "units": "mm"}

    @s.mcp.tool()
    def extrude_profile(points_mm: list[list[float]], height_mm: float, name: str,
                        holes_mm: list[list[list[float]]] | None = None,
                        plane: str = "XY", offset_mm: float = 0, taper_deg: float = 0) -> dict:
        """Extrude a closed polygon with optional polygon holes to STEP.
        XY pairs are local plane coordinates; height follows plane normal; taper is degrees.
        """
        from build123d import extrude
        height = finite(height_mm)
        if height == 0:
            raise ValueError("height_mm must be nonzero.")
        face = plane_at(plane, offset_mm) * profile(points_mm, holes_mm)
        return ops.save(extrude(face, amount=height, taper=finite(taper_deg)), name)

    @s.mcp.tool()
    def revolve_profile(points_mm: list[list[float]], name: str, angle_deg: float = 360,
                        axis_origin_mm: list[float] | None = None,
                        axis_direction: list[float] | None = None) -> dict:
        """Revolve an XY polygon around an in-plane axis (default world Y). Keep profile on one side of axis."""
        from build123d import Axis, revolve
        angle = finite(angle_deg, "angle_deg", True)
        if angle > 360:
            raise ValueError("angle_deg must be <= 360.")
        origin, direction = vector(axis_origin_mm or [0, 0, 0]), vector(axis_direction or [0, 1, 0])
        if abs(origin[2]) > 1e-9 or abs(direction[2]) > 1e-9 or math.hypot(*direction) == 0:
            raise ValueError("Revolution axis must be nonzero and lie in the XY profile plane.")
        return ops.save(revolve(profile(points_mm), Axis(origin, direction), angle), name)

    @s.mcp.tool()
    def export_section_dxf(path: str, name: str, plane: str = "XY", offset_mm: float = 0,
                           segment_length_mm: float = 0.5) -> dict:
        """Export a solid section as DXF polylines in local plane XY, mm.
        Curves are sampled, not exact arcs; segment_length_mm sets target arc-length spacing.
        Fails rather than silently truncating edges requiring over 10000 segments.
        """
        import ezdxf
        from build123d import section, PositionMode
        spacing = finite(segment_length_mm, "segment_length_mm", True)
        plane_obj = plane_at(plane, offset_mm)
        sketch = section(ops.load(path), section_by=plane_obj)
        edges = list(sketch.edges())
        if not edges:
            raise ValueError("Plane does not intersect the model.")
        doc = ezdxf.new("R2010", units=ezdxf.units.MM)
        for edge in edges:
            count = 1 if edge.geom_type.name == "LINE" else max(4, math.ceil(edge.length / spacing))
            if count > 10000:
                raise ValueError("Too many segments; increase segment_length_mm.")
            points = [plane_obj.to_local_coords(edge.position_at(i / count, PositionMode.LENGTH)) for i in range(count + 1)]
            doc.modelspace().add_lwpolyline([(p.X, p.Y) for p in points])
        base = ops.output(name, ["dxf"])
        out = base.parent / (base.name + ".dxf")
        doc.saveas(out)
        return {"file": str(out), "edge_count": len(edges), "units": "mm", "approximate_curves": True,
                "plane": plane, "offset_mm": offset_mm, "segment_length_mm": spacing}

    @s.mcp.tool()
    def render_sketch(path: str, name: str, width: int = 1200, height: int = 900) -> dict:
        """Render modelspace DXF to a PNG, including supported block inserts, using ezdxf."""
        import ezdxf
        import matplotlib
        matplotlib.use("Agg")
        from matplotlib import pyplot as plt
        from ezdxf.addons.drawing import Frontend, RenderContext
        from ezdxf.addons.drawing.matplotlib import MatplotlibBackend
        if not 100 <= width <= 4000 or not 100 <= height <= 4000:
            raise ValueError("width and height must be 100..4000.")
        doc = ezdxf.readfile(s._resolve(path))
        base = ops.output(name, ["png"])
        out = base.parent / (base.name + ".png")
        fig = plt.figure(figsize=(width / 100, height / 100), dpi=100)
        try:
            ax = fig.add_axes((0, 0, 1, 1))
            Frontend(RenderContext(doc), MatplotlibBackend(ax)).draw_layout(doc.modelspace(), finalize=True)
            fig.set_size_inches(width / 100, height / 100)
            fig.savefig(out, dpi=100)
        finally:
            plt.close(fig)
        return {"file": str(out), "width": width, "height": height}

    @s.mcp.tool()
    def transform_sketch(path: str, name: str, translation: list[float] | None = None,
                         rotation_deg: float = 0, scale: float = 1) -> dict:
        """Write a DXF copy: uniform scale about origin, Z rotation, then WCS translation in SOURCE units.
        Original units and paper space are preserved; transforms modelspace only.
        """
        import ezdxf
        from ezdxf import transform
        from ezdxf.math import Matrix44
        factor = finite(scale, "scale", True)
        matrix = Matrix44.chain(Matrix44.scale(factor), Matrix44.z_rotate(math.radians(finite(rotation_deg))),
                                Matrix44.translate(*vector(translation or [0, 0, 0])))
        doc = ezdxf.readfile(s._resolve(path))
        errors = transform.inplace(doc.modelspace(), matrix)
        if errors:
            raise ValueError("DXF transformation failed: " + "; ".join(errors.messages()[:10]))
        base = ops.output(name, ["dxf"])
        out = base.parent / (base.name + ".dxf")
        doc.saveas(out)
        return {"file": str(out), "source_insunits": doc.units, "entities": len(doc.modelspace())}

    @s.mcp.tool()
    def merge_sketches(paths: list[str], name: str) -> dict:
        """Merge modelspace from 2..50 DXFs with the SAME explicit units. Resolves block dependencies.
        Conflicting layer definitions use the first imported definition. Paper space is excluded.
        """
        import ezdxf
        from ezdxf.addons import Importer
        if not 2 <= len(paths) <= 50:
            raise ValueError("Provide 2..50 paths.")
        docs = [ezdxf.readfile(s._resolve(p)) for p in paths]
        if not docs[0].units or any(d.units != docs[0].units or d.dxfversion < "AC1015" for d in docs):
            raise ValueError("All DXFs must declare the same units and be R2000 or newer.")
        target = ezdxf.new("R2010", units=docs[0].units)
        for doc in docs:
            importer = Importer(doc, target)
            importer.import_modelspace()
            importer.finalize()
        base = ops.output(name, ["dxf"])
        out = base.parent / (base.name + ".dxf")
        target.saveas(out)
        return {"file": str(out), "entities": len(target.modelspace()), "insunits": target.units}

    return {f.__name__: f for f in (create_sketch, extrude_profile, revolve_profile, export_section_dxf,
                                   render_sketch, transform_sketch, merge_sketches)}
