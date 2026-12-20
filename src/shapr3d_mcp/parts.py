"""Координаты экземпляров деталей в системе координат экспортированной сборки."""

from pathlib import Path


def bounds_mm(minimum, maximum) -> dict:
    import numpy as np

    lower = np.asarray(minimum, dtype=float)
    upper = np.asarray(maximum, dtype=float)
    return {
        "min_mm": lower.round(4).tolist(),
        "max_mm": upper.round(4).tolist(),
        "center_mm": ((lower + upper) / 2).round(4).tolist(),
        "size_mm": (upper - lower).round(4).tolist(),
    }


def _part(names: list[str], minimum, maximum, transform) -> dict:
    import numpy as np

    part = {"name": names[-1], "path": names, **bounds_mm(minimum, maximum)}
    matrix = np.asarray(transform).round(10)
    if np.array_equal(matrix, np.eye(3, 4)) is False:
        part["transform_mm"] = matrix.tolist()
    return part


def _parts_3mf(path: Path):
    import numpy as np
    from build123d import Mesher
    from lib3mf import Lib3MF

    # Mesher.read() сшивает каждую сетку в BRep и пропускает размещения экземпляров.
    model = Mesher().model
    model.QueryReader("3mf").ReadFromFile(str(path))
    unit = Lib3MF.ModelUnit
    scale = {
        unit.MicroMeter: 0.001, unit.MilliMeter: 1.0, unit.CentiMeter: 10.0,
        unit.Inch: 25.4, unit.Foot: 304.8, unit.Meter: 1000.0,
    }[model.GetUnit()]
    meshes = {}

    def visit(obj, placement, parent, names, ancestors):
        resource_id = obj.GetResourceID()
        if resource_id in ancestors:
            raise ValueError(f"Cyclic 3MF component reference: {resource_id}")
        name = obj.GetName() or obj.GetPartNumber() or f"Object {obj.GetModelResourceID()}"
        names = [*names, name]
        # 3MF хранит преобразование для вектора-строки. В ответе перенос в последнем столбце.
        local = np.eye(4)
        local[:3] = np.asarray(placement.Fields).T
        local[:3, 3] *= scale
        world = parent @ local
        if obj.IsComponentsObject():
            for i in range(obj.GetComponentCount()):
                component = obj.GetComponent(i)
                yield from visit(component.GetObjectResource(), component.GetTransform(),
                                 world, names, ancestors | {resource_id})
            return
        if obj.IsMeshObject() is False:
            raise ValueError(f"Unsupported 3MF object: {name}")
        if resource_id not in meshes:
            vertices = [tuple(vertex.Coordinates) for vertex in obj.GetVertices()]
            if len(vertices) == 0:
                raise ValueError(f"Empty 3MF mesh: {name}")
            meshes[resource_id] = np.asarray(vertices) * scale
        points = meshes[resource_id] @ world[:3, :3].T + world[:3, 3]
        part = _part(names, points.min(axis=0), points.max(axis=0), world[:3])
        part["object_id"] = obj.GetModelResourceID()
        yield part

    items = model.GetBuildItems()
    while items.MoveNext():
        item = items.GetCurrent()
        yield from visit(item.GetObjectResource(), item.GetObjectTransform(), np.eye(4), [], set())


def _parts_step(path: Path):
    from OCP.Bnd import Bnd_Box
    from OCP.BRepBndLib import BRepBndLib
    from OCP.IFSelect import IFSelect_RetDone
    from OCP.STEPCAFControl import STEPCAFControl_Reader
    from OCP.Standard import Standard_Failure
    from OCP.StepRepr import StepRepr_RepresentationItem
    from OCP.TCollection import TCollection_ExtendedString
    from OCP.TDataStd import TDataStd_Name
    from OCP.TDF import TDF_Label, TDF_LabelSequence
    from OCP.TDocStd import TDocStd_Document
    from OCP.TopAbs import TopAbs_SOLID
    from OCP.TopExp import TopExp_Explorer
    from OCP.TopLoc import TopLoc_Location
    from OCP.XCAFDoc import XCAFDoc_DocumentTool

    document = TDocStd_Document(TCollection_ExtendedString("XCAF"))
    shapes = XCAFDoc_DocumentTool.ShapeTool_s(document.Main())
    reader = STEPCAFControl_Reader()
    reader.SetNameMode(True)
    if reader.ReadFile(str(path)) != IFSelect_RetDone or reader.Transfer(document) is False:
        raise ValueError(f"Could not read STEP file: {path}")
    transfer = reader.Reader().WS().TransferReader()

    def label_name(label):
        attribute = TDataStd_Name()
        if label.FindAttribute(TDataStd_Name.GetID_s(), attribute):
            name = attribute.Get().ToExtString().strip()
            if name.startswith("=>[") is False:
                return name
        return ""

    def body_name(body):
        # STEP может хранить имена отдельных тел только в MANIFOLD_SOLID_BREP.
        try:
            entity = transfer.EntityFromShapeResult(body, 1)
        except Standard_Failure:
            return ""
        if isinstance(entity, StepRepr_RepresentationItem) and entity.Name() is not None:
            return entity.Name().ToCString().strip()
        return ""

    def visit(label, parent, names):
        definition = TDF_Label()
        if shapes.GetReferredShape_s(label, definition):
            parent = parent.Multiplied(shapes.GetLocation_s(label))
        else:
            definition = label
        definition_name = label_name(definition)
        name = label_name(label) or definition_name or f"Part {label.Tag()}"
        names = [*names, name]
        shape = shapes.GetShape_s(definition)
        if shape.IsNull():
            raise ValueError(f"Missing STEP geometry: {name}")
        if shapes.IsAssembly_s(definition):
            children = TDF_LabelSequence()
            shapes.GetComponents_s(definition, children)
            world = parent.Multiplied(shape.Location())
            for i in range(1, children.Length() + 1):
                yield from visit(children.Value(i), world, names)
            return
        bodies = []
        explorer = TopExp_Explorer(shape, TopAbs_SOLID)
        while explorer.More():
            bodies.append(explorer.Current())
            explorer.Next()
        for i, body in enumerate(bodies or [shape], 1):
            title = body_name(body) or (f"Solid {i}" if len(bodies) > 1 else "")
            body_path = [*names, title] if title and title != name else names
            placed = body.Moved(parent)
            bounds = Bnd_Box()
            BRepBndLib.AddOptimal_s(placed, bounds, False, False)
            if bounds.IsVoid():
                raise ValueError(f"Empty STEP geometry: {name}")
            limits = bounds.Get()
            placement = placed.Location().Transformation()
            matrix = [[placement.Value(row, col) for col in range(1, 5)] for row in range(1, 4)]
            part = _part(body_path, limits[:3], limits[3:], matrix)
            if definition_name and definition_name != name:
                part["definition_name"] = definition_name
            yield part

    roots = TDF_LabelSequence()
    shapes.GetFreeShapes(roots)
    for i in range(1, roots.Length() + 1):
        yield from visit(roots.Value(i), TopLoc_Location(), [])


def inspect_parts(path: Path) -> dict:
    """Вернуть мировые габариты экземпляров. Отсутствие transform_mm означает единичную матрицу."""
    path = path.resolve()
    if path.is_file() is False:
        raise FileNotFoundError(f"No such file: {path}")
    suffix = path.suffix.lower()
    if suffix == ".3mf":
        parts = list(_parts_3mf(path))
    elif suffix in {".step", ".stp"}:
        parts = list(_parts_step(path))
    else:
        raise ValueError(f"Expected a STEP or 3MF file: {path}")
    if len(parts) == 0:
        raise ValueError(f"No parts found in {path}")
    for index, part in enumerate(parts):
        part["index"] = index
    return {"source": str(path), "format": "3mf" if suffix == ".3mf" else "step", "parts": parts}
