"""Structured CAD operations. All results are new files in the workspace."""
from __future__ import annotations

import math
from pathlib import Path


def finite(value, name="value", positive=False):
    value = float(value)
    if not math.isfinite(value) or (positive and value <= 0):
        raise ValueError(f"{name} must be finite" + (" and positive." if positive else "."))
    return value


def vector(value, name="vector"):
    if len(value) != 3:
        raise ValueError(f"{name} must contain three numbers.")
    return tuple(finite(x, name) for x in value)


def plane_at(name="XY", offset=0):
    from build123d import Plane
    planes = {"XY": Plane.XY, "XZ": Plane.XZ, "YZ": Plane.YZ}
    if name.upper() not in planes:
        raise ValueError("plane must be XY, XZ or YZ; offset follows its normal.")
    return planes[name.upper()].offset(finite(offset, "offset"))


def indices(values, size, name):
    if not values or len(set(values)) != len(values) or any(type(i) is not int or i < 0 or i >= size for i in values):
        raise ValueError(f"{name} must be unique zero-based indices in 0..{size - 1}.")
    return values


class Operations:
    def __init__(self, server):
        self.s = server

    def load(self, path):
        src = self.s._resolve(path)
        if src.suffix.lower() not in {".step", ".stp", ".brep", ".iges", ".igs", ".stl"}:
            raise ValueError("Use STEP, BREP, IGES or STL. Use inspect_parts for placed 3MF assemblies.")
        if not src.is_file():
            raise FileNotFoundError(src)
        return self.s._import_any(src)

    def output(self, name, suffixes):
        base = self.s.WORKDIR / self.s._safe_name(name)
        if any((base.parent / (base.name + "." + ext)).exists() for ext in suffixes):
            raise FileExistsError(f"Output '{name}' already exists; choose a new name.")
        return base

    def save(self, shape, name, formats=None):
        formats = [f.lower().lstrip(".") for f in (formats or ["step"])]
        if not set(formats) <= {"step", "brep", "stl", "3mf", "gltf", "glb"}:
            raise ValueError("Unsupported output format.")
        if not shape.solids() or not shape.is_valid:
            raise ValueError("Operation produced no valid solid geometry; no output written.")
        suffixes = formats + (["bin"] if "gltf" in formats else [])
        base = self.output(name, suffixes)
        self.s._quiet_occt()
        files = self.s._export(shape, base, formats)
        return {"files": files, "stats": self.s._shape_stats(shape),
                "note": "New CAD file; import STEP into Shapr3D. Native history is not created."}

    def solid(self, path, index=0):
        solids = list(self.load(path).solids())
        indices([index], len(solids), "solid_index")
        return solids[index]


def register(s):
    ops = Operations(s)

    @s.mcp.tool()
    def create_primitive(name: str, kind: str, dimensions: dict,
                         origin_mm: list[float] | None = None, formats: list[str] | None = None) -> dict:
        """Create a solid without code: box(length,width,height), cylinder(radius,height),
        cone(base_radius,top_radius,height), sphere(radius), torus(major_radius,minor_radius).
        Lengths are mm. Box origin is its minimum corner; cylinders/cones start at the base.
        """
        from build123d import Solid, Plane
        p = Plane(origin=vector(origin_mm or [0, 0, 0]))
        fields = {"box": ("length", "width", "height"), "cylinder": ("radius", "height"),
                  "cone": ("base_radius", "top_radius", "height"), "sphere": ("radius",),
                  "torus": ("major_radius", "minor_radius")}
        if kind not in fields or set(dimensions) != set(fields[kind]):
            raise ValueError(f"kind and dimensions must match: {fields}")
        d = {k: finite(v, k, positive=k != "top_radius") for k, v in dimensions.items()}
        if d.get("top_radius", 0) < 0 or (kind == "torus" and d["major_radius"] <= d["minor_radius"]):
            raise ValueError("Invalid cone or torus radii.")
        return ops.save(getattr(Solid, "make_" + kind)(**d, plane=p), name, formats)

    @s.mcp.tool()
    def transform_model(path: str, name: str, translation_mm: list[float] | None = None,
                        rotation_deg: list[float] | None = None, scale: float = 1,
                        formats: list[str] | None = None) -> dict:
        """Uniform scale about world origin, then rotate X/Y/Z in degrees, then translate. Writes a copy."""
        from build123d import Axis
        shape = ops.load(path).scale(finite(scale, "scale", True))
        for axis, angle in zip((Axis.X, Axis.Y, Axis.Z), vector(rotation_deg or [0, 0, 0])):
            if angle:
                shape = shape.rotate(axis, angle)
        return ops.save(shape.translate(vector(translation_mm or [0, 0, 0])), name, formats)

    @s.mcp.tool()
    def mirror_model(path: str, name: str, plane: str = "YZ", offset_mm: float = 0,
                     keep_original: bool = False) -> dict:
        """Mirror about XY/XZ/YZ at an offset along its normal; optionally keep both copies."""
        from build123d import Compound
        shape = ops.load(path)
        mirrored = shape.mirror(plane_at(plane, offset_mm))
        return ops.save(Compound(children=[shape, mirrored]) if keep_original else mirrored, name)

    @s.mcp.tool()
    def boolean_models(paths: list[str], operation: str, name: str) -> dict:
        """Union, difference (first minus all others), or intersection of 2..100 CAD files."""
        if not 2 <= len(paths) <= 100 or operation not in {"union", "difference", "intersection"}:
            raise ValueError("Choose union/difference/intersection and provide 2..100 paths.")
        shapes = [ops.load(p) for p in paths]
        warnings = []
        if operation == "union":
            shape = s.kernel.make_fuse(warnings)(*shapes)
        elif operation == "difference":
            shape = s.kernel.make_cut(warnings)(*shapes)
        else:
            shape = s.kernel.solidify(shapes[0])
            for other in shapes[1:]:
                shape = shape.intersect(s.kernel.solidify(other))
                if shape is None or not shape.solids():
                    raise ValueError("Intersection is empty; no file written.")
        return ops.save(shape, name) | {"warnings": warnings}

    @s.mcp.tool()
    def split_model(path: str, name: str, plane: str = "XY", offset_mm: float = 0,
                    keep: str = "both") -> dict:
        """Split solids by a plane; keep positive-normal top, bottom, or both halves."""
        from build123d import split, Keep
        if keep not in {"top", "bottom", "both"}:
            raise ValueError("keep must be top, bottom or both.")
        result = split(list(ops.load(path).solids()), bisect_by=plane_at(plane, offset_mm),
                       keep={"top": Keep.TOP, "bottom": Keep.BOTTOM, "both": Keep.BOTH}[keep])
        return ops.save(result, name)

    @s.mcp.tool()
    def assemble_models(parts: list[dict], name: str) -> dict:
        """Build a labelled assembly from 1..100 parts: {path,label,translation_mm,rotation_deg}.
        Rotations are world X/Y/Z about origin, then translation. Parts remain separate solids.
        """
        from build123d import Axis, Compound
        if not 1 <= len(parts) <= 100:
            raise ValueError("Provide 1..100 parts.")
        shapes = []
        for i, part in enumerate(parts):
            shape = ops.load(part["path"])
            for axis, angle in zip((Axis.X, Axis.Y, Axis.Z), vector(part.get("rotation_deg", [0, 0, 0]))):
                shape = shape.rotate(axis, angle)
            shape = shape.translate(vector(part.get("translation_mm", [0, 0, 0])))
            shape.label = str(part.get("label", f"part_{i}"))
            shapes.append(shape)
        return ops.save(Compound(children=shapes), name)

    @s.mcp.tool()
    def extract_solids(path: str, solid_indices: list[int], name: str) -> dict:
        """Save selected zero-based solids as a separate model; indices come from inspect_model."""
        from build123d import Compound
        solids = list(ops.load(path).solids())
        selected = [solids[i] for i in indices(solid_indices, len(solids), "solid_indices")]
        return ops.save(Compound(children=selected), name)

    @s.mcp.tool()
    def pattern_model(path: str, name: str, count: int, step_mm: list[float] | None = None,
                      angle_step_deg: float = 0, axis_origin_mm: list[float] | None = None,
                      axis_direction: list[float] | None = None) -> dict:
        """Create 1..200 separate copies. Copy i rotates by i*angle then translates by i*step.
        Set step for a linear array, angle for a circular array, both for a helical array.
        """
        from build123d import Axis, Compound
        if not 1 <= count <= 200:
            raise ValueError("count must be 1..200.")
        step = vector(step_mm or [0, 0, 0])
        direction = vector(axis_direction or [0, 0, 1])
        if math.hypot(*direction) == 0:
            raise ValueError("axis_direction must be nonzero.")
        axis = Axis(vector(axis_origin_mm or [0, 0, 0]), direction)
        angle = finite(angle_step_deg)
        shape = ops.load(path)
        copies = [shape.rotate(axis, i * angle).translate([i * v for v in step]) for i in range(count)]
        for i, copy in enumerate(copies):
            copy.label = f"copy_{i}"
        return ops.save(Compound(children=copies), name)

    @s.mcp.tool()
    def measure_model(path: str, density_g_cm3: float | None = None) -> dict:
        """Surface area, summed solid volume, volume-weighted center of mass and optional mass.
        Assembly overlaps are counted per solid, not subtracted. Density is grams/cm³.
        """
        shape = ops.load(path)
        solids = list(shape.solids())
        volume = sum(x.volume for x in solids)
        center = [sum(tuple(x.center())[j] * x.volume for x in solids) / volume for j in range(3)] if volume else None
        result = s._shape_stats(shape) | {"area_mm2": shape.area, "volume_mm3": volume,
                                       "center_of_mass_mm": center, "valid": shape.is_valid,
                                       "volume_policy": "sum of solids; overlaps counted more than once"}
        if density_g_cm3 is not None:
            result["mass_g"] = volume * finite(density_g_cm3, "density_g_cm3", True) / 1000
        return result

    @s.mcp.tool()
    def measure_distance(first_path: str, second_path: str) -> dict:
        """Minimum geometric distance and closest world XYZ points between two CAD files."""
        a, b = ops.load(first_path), ops.load(second_path)
        distance, p, q = a.distance_to_with_closest_points(b)
        return {"distance_mm": distance, "first_point_mm": list(p), "second_point_mm": list(q)}

    @s.mcp.tool()
    def inspect_topology(path: str, kind: str = "faces", solid_index: int = 0,
                         offset: int = 0, limit: int = 100) -> dict:
        """Page through faces or edges with zero-based IDs, center, type, area/length and normals.
        IDs are valid for this exact input file and solid only; re-inspect after each edit.
        """
        if kind not in {"faces", "edges"} or offset < 0 or not 1 <= limit <= 500:
            raise ValueError("Use faces/edges, non-negative offset and limit 1..500.")
        shape = ops.solid(path, solid_index)
        values = list(getattr(shape, kind)())
        result = []
        for i, item in enumerate(values[offset:offset + limit], offset):
            row = {"index": i, "type": item.geom_type.name, "center_mm": list(item.center())}
            row["area_mm2" if kind == "faces" else "length_mm"] = item.area if kind == "faces" else item.length
            if kind == "faces" and item.geom_type.name == "PLANE":
                row["normal"] = list(item.normal_at())
            result.append(row)
        end = offset + len(result)
        return {"kind": kind, "solid_index": solid_index, "total": len(values), "items": result,
                "next_offset": end if end < len(values) else None}

    def edit_solid(path, solid_index, edit, name):
        from build123d import Compound
        solids = list(ops.load(path).solids())
        indices([solid_index], len(solids), "solid_index")
        solids[solid_index] = edit(solids[solid_index])
        return ops.save(Compound(children=solids), name)

    @s.mcp.tool()
    def fillet_edges(path: str, name: str, radius_mm: float, edge_indices: list[int], solid_index: int = 0) -> dict:
        """Round selected edges of a solid. Use inspect_topology(kind='edges') for current indices."""
        radius = finite(radius_mm, "radius_mm", True)
        def edit(solid):
            edges = list(solid.edges())
            return solid.fillet(radius, [edges[i] for i in indices(edge_indices, len(edges), "edge_indices")])
        return edit_solid(path, solid_index, edit, name)

    @s.mcp.tool()
    def chamfer_edges(path: str, name: str, distance_mm: float, edge_indices: list[int], solid_index: int = 0) -> dict:
        """Apply a symmetric chamfer to selected edges; preserves unselected solids."""
        distance = finite(distance_mm, "distance_mm", True)
        def edit(solid):
            edges = list(solid.edges())
            return solid.chamfer(distance, None, [edges[i] for i in indices(edge_indices, len(edges), "edge_indices")])
        return edit_solid(path, solid_index, edit, name)

    @s.mcp.tool()
    def shell_model(path: str, name: str, thickness_mm: float, opening_face_indices: list[int], solid_index: int = 0) -> dict:
        """Hollow a solid through selected faces. Negative thickness shells inward, positive outward."""
        thickness = finite(thickness_mm, "thickness_mm")
        if not thickness:
            raise ValueError("thickness_mm must be nonzero.")
        def edit(solid):
            faces = list(solid.faces())
            return solid.offset_3d([faces[i] for i in indices(opening_face_indices, len(faces), "opening_face_indices")], thickness)
        return edit_solid(path, solid_index, edit, name)

    @s.mcp.tool()
    def drill_holes(path: str, name: str, centers_mm: list[list[float]], diameter_mm: float,
                    depth_mm: float, direction: list[float] | None = None) -> dict:
        """Subtract 1..200 cylindrical holes from world start points along a direction (default +Z).
        Choose starts outside the material and sufficient depth for through holes.
        """
        from build123d import Solid, Plane
        if not 1 <= len(centers_mm) <= 200:
            raise ValueError("Provide 1..200 centers.")
        radius = finite(diameter_mm, "diameter_mm", True) / 2
        depth = finite(depth_mm, "depth_mm", True)
        direction = vector(direction or [0, 0, 1])
        if math.hypot(*direction) == 0:
            raise ValueError("direction must be nonzero.")
        cutters = [Solid.make_cylinder(radius, depth, Plane(origin=vector(c), z_dir=direction)) for c in centers_mm]
        warnings = []
        shape = s.kernel.make_cut(warnings)(ops.load(path), *cutters)
        return ops.save(shape, name) | {"warnings": warnings}

    # Expose callables for direct tests while registration stays modular.
    return {f.__name__: f for f in (create_primitive, transform_model, mirror_model, boolean_models,
            split_model, assemble_models, extract_solids, pattern_model, measure_model, measure_distance,
            inspect_topology, fillet_edges, chamfer_edges, shell_model, drill_holes)}
