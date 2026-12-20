"""Known-geometry DXF fixtures; these are not exports from Shapr3D."""

import math

import ezdxf
import pytest
from ezdxf import units

from shapr3d_mcp.sketches import inspect_sketch


def save_dxf(tmp_path, doc):
    path = tmp_path / "sketch.dxf"
    doc.saveas(path)
    return path


@pytest.mark.parametrize("unit,factor", [(units.MM, 1), (units.IN, 25.4),
                                         (units.M, 1000), (9, 0.0254),
                                         (21, 1200000 / 3937)])
def test_units_scale_coordinates_and_radii(tmp_path, unit, factor):
    doc = ezdxf.new("R2010", units=unit)
    doc.modelspace().add_line((1, 2, 3), (4, 5, 6))
    doc.modelspace().add_circle((2, 3, 4), 2)
    path = save_dxf(tmp_path, doc)
    before = path.read_bytes()

    result = inspect_sketch(path)

    assert result["units"] == "mm"
    assert result["mm_per_unit"] == pytest.approx(factor)
    line, circle = result["entities"]
    assert line["start"] == pytest.approx([factor, 2 * factor, 3 * factor])
    assert line["end"] == pytest.approx([4 * factor, 5 * factor, 6 * factor])
    assert circle["radius"] == pytest.approx(2 * factor)
    assert path.read_bytes() == before


@pytest.mark.parametrize("version,unit", [("R2010", 0), ("R12", units.M)])
def test_unknown_units_are_not_silently_reported_as_mm(tmp_path, version, unit):
    doc = ezdxf.new(version, units=unit)
    doc.modelspace().add_line((1, 2), (3, 4))
    result = inspect_sketch(save_dxf(tmp_path, doc))
    assert result["units"] == "drawing_units"
    assert result["mm_per_unit"] is None
    assert result["entities"][0]["end"] == [3, 4, 0]


def test_arc_on_tilted_plane_has_world_endpoints(tmp_path):
    doc = ezdxf.new("R2010", units=units.MM)
    # OCS X = (-1, 0, 0), Y = (0, -s, s), Z = (0, s, s).
    s = math.sqrt(0.5)
    doc.modelspace().add_arc((1, 2, 3), 4, 0, 90,
                            dxfattribs={"extrusion": (0, s, s)})
    arc = inspect_sketch(save_dxf(tmp_path, doc))["entities"][0]
    assert arc["center"] == pytest.approx([-1, s, 5 * s])
    assert arc["start"] == pytest.approx([-5, s, 5 * s])
    assert arc["end"] == pytest.approx([-1, -3 * s, 9 * s])
    assert arc["normal"] == pytest.approx([0, s, s])
    assert arc["ocs_x_axis"] == pytest.approx([-1, 0, 0])
    assert (arc["start_deg_ocs"], arc["end_deg_ocs"]) == (0, 90)


def test_polyline_preserves_elevation_and_bulges(tmp_path):
    doc = ezdxf.new("R2010", units=units.IN)
    doc.modelspace().add_lwpolyline([(1, 2, 0.5), (3, 4, 0)], format="xyb",
                                  close=True, dxfattribs={"elevation": 5})
    poly = inspect_sketch(save_dxf(tmp_path, doc))["entities"][0]
    assert poly["closed"]
    assert poly["vertices"][0] == pytest.approx([25.4, 50.8, 127])
    assert poly["bulges"] == [0.5, 0]
    assert not poly["truncated"]


def test_layer_filter_pagination_and_unsupported_entities(tmp_path):
    doc = ezdxf.new("R2010", units=units.MM)
    doc.layers.new("Sketch")
    model = doc.modelspace()
    expected = [model.add_line((i, 0), (i, 1), dxfattribs={"layer": "Sketch"}).dxf.handle
                for i in range(5)]
    model.add_point((0, 0))
    path = save_dxf(tmp_path, doc)
    handles = []
    offset = 0
    while offset is not None:
        page = inspect_sketch(path, layer="sKeTcH", offset=offset, limit=2)
        assert page["total"] == 5
        assert page["layers"]["0"] == 1
        assert not page["page_incomplete"]
        handles.extend(e["handle"] for e in page["entities"])
        offset = page["next_offset"]
    assert handles == expected
    unsupported = inspect_sketch(path, layer="0")
    assert unsupported["unsupported_types"] == {"POINT": 1}
    assert unsupported["page_incomplete"]
    assert unsupported["entities"][0]["unsupported"]
    assert inspect_sketch(path, offset=100)["next_offset"] is None


def test_array_truncation_is_explicit(tmp_path):
    doc = ezdxf.new("R2010", units=units.MM)
    doc.modelspace().add_lwpolyline([(i, i) for i in range(140)])
    page = inspect_sketch(save_dxf(tmp_path, doc))
    poly = page["entities"][0]
    assert poly["vertex_count"] == 140
    assert len(poly["vertices"]) == len(poly["bulges"]) == 128
    assert poly["truncated"] and page["page_incomplete"]


def test_response_budget_does_not_skip_entities(tmp_path):
    doc = ezdxf.new("R2010", units=units.MM)
    model = doc.modelspace()
    expected = [model.add_lwpolyline([(i + 0.123456789, i + 0.987654321)
                                    for i in range(128)]).dxf.handle
                for _ in range(12)]
    path = save_dxf(tmp_path, doc)
    offset = 0
    handles = []
    pages = 0
    while offset is not None:
        page = inspect_sketch(path, offset=offset)
        assert page["returned"] > 0
        handles.extend(e["handle"] for e in page["entities"])
        next_offset = page["next_offset"]
        assert next_offset is None or next_offset > offset
        offset = next_offset
        pages += 1
    assert pages > 1
    assert handles == expected
