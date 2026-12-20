import math
from pathlib import Path

import pytest

from shapr3d_mcp import server as s


@pytest.fixture(autouse=True)
def workspace(tmp_path, monkeypatch):
    monkeypatch.setattr(s, "WORKDIR", tmp_path)


def box(name="box", origin=None):
    return s.create_primitive(name, "box", {"length": 10, "width": 20, "height": 30}, origin)["files"][0]


@pytest.mark.parametrize("kind,dims,volume", [
    ("box", {"length": 10, "width": 20, "height": 30}, 6000),
    ("sphere", {"radius": 3}, 36 * math.pi),
    ("cylinder", {"radius": 3, "height": 10}, 90 * math.pi),
    ("cone", {"base_radius": 3, "top_radius": 0, "height": 10}, 30 * math.pi),
    ("torus", {"major_radius": 10, "minor_radius": 2}, 80 * math.pi**2),
])
def test_primitives(kind, dims, volume):
    out = s.create_primitive("part", kind, dims)
    assert Path(out["files"][0]).exists()
    assert s.measure_model(out["files"][0])["volume_mm3"] == pytest.approx(volume)


def test_measure_mass_and_distance():
    a, b = box(), box("other", [15, 0, 0])
    measured = s.measure_model(a, 7.85)
    assert measured["mass_g"] == pytest.approx(47.1)
    assert measured["center_of_mass_mm"] == pytest.approx([5, 10, 15])
    assert measured["area_mm2"] == pytest.approx(2200)
    assert s.measure_distance(a, b)["distance_mm"] == pytest.approx(5)


def test_transform_and_mirror_preserve_source():
    path = box()
    original = Path(path).read_bytes()
    moved = s.transform_model(path, "moved", [100, 0, 0], [0, 0, 90], 2)
    assert moved["stats"]["volume_mm3"] == pytest.approx(48000)
    assert moved["stats"]["bounding_box_mm"]["min"] == pytest.approx([60, 0, 0])
    reflected = s.mirror_model(path, "mirror", "YZ")
    assert reflected["stats"]["bounding_box_mm"]["min"] == pytest.approx([-10, 0, 0])
    assert Path(path).read_bytes() == original


@pytest.mark.parametrize("operation,volume", [("union", 9000), ("difference", 3000), ("intersection", 3000)])
def test_booleans(operation, volume):
    out = s.boolean_models([box(), box("other", [5, 0, 0])], operation, "result")
    assert out["stats"]["volume_mm3"] == pytest.approx(volume)


def test_split_assembly_extract_pattern():
    path = box()
    top = s.split_model(path, "top", offset_mm=10, keep="top")
    assert top["stats"]["volume_mm3"] == pytest.approx(4000)
    both = s.split_model(path, "both", offset_mm=10)
    assert both["stats"]["solids"] == 2
    assembly = s.assemble_models([{"path": path, "label": "first"},
                                  {"path": path, "label": "second", "translation_mm": [50, 0, 0]}], "assembly")
    assert assembly["stats"]["solids"] == 2
    extracted = s.extract_solids(assembly["files"][0], [1], "extracted")
    assert extracted["stats"]["volume_mm3"] == pytest.approx(6000)
    assert extracted["stats"]["bounding_box_mm"]["min"] == pytest.approx([50, 0, 0])
    patterned = s.pattern_model(path, "pattern", 3, [20, 0, 0])
    assert patterned["stats"]["solids"] == 3


def test_edge_operations_and_shell():
    path = box()
    edges = s.inspect_topology(path, "edges")
    assert edges["total"] == 12
    assert s.fillet_edges(path, "rounded", 1, [0])["stats"]["volume_mm3"] < 6000
    assert s.chamfer_edges(path, "chamfered", 1, [0])["stats"]["volume_mm3"] < 6000
    faces = s.inspect_topology(path)
    top = next(f["index"] for f in faces["items"] if f.get("normal") == [0, 0, 1])
    shelled = s.shell_model(path, "shell", -1, [top])
    assert shelled["stats"]["volume_mm3"] == pytest.approx(6000 - 8 * 18 * 29)


def test_holes():
    out = s.drill_holes(box(), "drilled", [[5, 10, -1]], 4, 32)
    assert out["stats"]["volume_mm3"] == pytest.approx(6000 - 120 * math.pi, abs=1e-3)
    assert not out["warnings"]


def test_bad_arguments_and_no_overwrite():
    path = box()
    with pytest.raises(FileExistsError):
        s.transform_model(path, "box")
    with pytest.raises(ValueError):
        s.transform_model(path, "invalid", scale=float("nan"))
    with pytest.raises(ValueError):
        s.extract_solids(path, [-1], "invalid")
    with pytest.raises(ValueError):
        s.create_primitive("invalid", "box", {"length": -1, "width": 2, "height": 3})
    with pytest.raises(ValueError):
        s.boolean_models([path, box("apart", [100, 0, 0])], "intersection", "empty")


def test_sketch_tools(tmp_path):
    sketch = s.create_sketch("drawing", [{"type": "circle", "center": [0, 0], "radius": 5},
                                         {"type": "line", "start": [0, 0], "end": [10, 0]}])
    assert s.inspect_sketch(sketch["file"])["total"] == 2
    moved = s.transform_sketch(sketch["file"], "shifted", [20, 0, 0], scale=2)
    report = s.inspect_sketch(moved["file"])
    assert report["entities"][0]["center"] == pytest.approx([20, 0, 0])
    assert report["entities"][0]["radius"] == pytest.approx(10)
    merged = s.merge_sketches([sketch["file"], moved["file"]], "merged")
    assert merged["entities"] == 4
    image = s.render_sketch(merged["file"], "preview", 400, 300)
    from PIL import Image
    with Image.open(image["file"]) as im:
        assert im.size == (400, 300)


def test_profile_extrude_revolve_section():
    polygon = [[0, 0], [10, 0], [10, 20], [0, 20]]
    out = s.extrude_profile(polygon, 30, "extruded")
    assert out["stats"]["volume_mm3"] == pytest.approx(6000)
    hollow = s.extrude_profile(polygon, 30, "with_hole", [[[2, 2], [4, 2], [4, 4], [2, 4]]])
    assert hollow["stats"]["volume_mm3"] == pytest.approx(5880)
    revolved = s.revolve_profile([[2, 0], [4, 0], [4, 10], [2, 10]], "revolved")
    assert revolved["stats"]["volume_mm3"] == pytest.approx(120 * math.pi, abs=1e-3)
    section = s.export_section_dxf(out["files"][0], "section", offset_mm=15)
    assert s.inspect_sketch(section["file"])["total"] == 4
