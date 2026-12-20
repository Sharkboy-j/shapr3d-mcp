"""End-to-end test over the real MCP stdio transport.

Spawns the server as a subprocess and talks JSON-RPC to it with the mcp
client library — the same path Claude Code / Claude Desktop use. Anything
that corrupts stdout (e.g. OCCT chatter) breaks the session itself, so this
also guards transport purity.
"""

import asyncio
import json
import os
import sys
from datetime import timedelta
from pathlib import Path

import pytest

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

WORKDIR = Path(os.environ["SHAPR3D_MCP_WORKDIR"])

EXPECTED_TOOLS = {
    "create_model", "modify_model", "inspect_model", "convert_model",
    "render_preview", "list_models", "open_in_shapr3d", "shapr3d_status",
    "activate_shapr3d", "screenshot_shapr3d", "build123d_guide",
    "run_model_file", "query_features", "section_view", "quick_look",
    "diff_models", "detect_clash", "read_open_project", "inspect_parts",
    "inspect_design", "inspect_sketch",
    "create_primitive", "transform_model", "mirror_model", "boolean_models", "split_model",
    "assemble_models", "extract_solids", "pattern_model", "measure_model", "measure_distance",
    "inspect_topology", "fillet_edges", "chamfer_edges", "shell_model", "drill_holes",
    "create_sketch", "extrude_profile", "revolve_profile", "export_section_dxf", "render_sketch",
    "transform_sketch", "merge_sketches", "search_design", "export_design_report", "compare_designs",
    "inspect_design_constraints", "export_design_sketch", "read_shapr3d_ui", "select_shapr3d_item",
    "search_shapr3d_items", "toggle_shapr3d_panel", "prepare_shapr3d_export", "cancel_shapr3d_export",
    "save_shapr3d_export", "submit_shapr3d_export", "confirm_shapr3d_import", "undo_shapr3d", "get_server_capabilities",
}


def _payload(result) -> dict:
    if result.structuredContent is not None:
        sc = result.structuredContent
        return sc.get("result", sc) if isinstance(sc, dict) else sc
    return json.loads(result.content[0].text)


def test_tools_over_real_stdio_transport():
    import ezdxf
    from build123d import Box
    from OCP.IGESControl import IGESControl_Writer

    iges = WORKDIR / "transport_probe.iges"
    writer = IGESControl_Writer()
    writer.AddShape(Box(10, 10, 10).wrapped)
    assert writer.Write(str(iges))

    dxf = ezdxf.new("R2010", units=ezdxf.units.IN)
    dxf.modelspace().add_arc((0, 0), 2, 0, 90)
    dxf.saveas(WORKDIR / "transport_sketch.dxf")

    async def run():
        params = StdioServerParameters(
            command=sys.executable,
            args=["-c", "from shapr3d_mcp import main; main()"],
            env={**os.environ, "SHAPR3D_MCP_WORKDIR": str(WORKDIR)},
        )
        async with stdio_client(params) as (read, write):
            async with ClientSession(
                read, write, read_timeout_seconds=timedelta(seconds=30)
            ) as session:
                await session.initialize()

                tools = await session.list_tools()
                assert EXPECTED_TOOLS <= {t.name for t in tools.tools}

                # IGES first, before any export has run in the server
                # process: OCCT reader chatter on stdout would kill the
                # JSON-RPC stream right here if it regressed.
                res = await session.call_tool(
                    "inspect_model", {"path": "transport_probe.iges"}
                )
                assert not res.isError
                assert _payload(res)["bounding_box_mm"]["size"] == [10, 10, 10]

                res = await session.call_tool(
                    "create_model",
                    {"name": "transport_box", "script": "result = Box(10, 10, 10)"},
                )
                assert not res.isError
                payload = _payload(res)
                assert payload["stats"]["volume_mm3"] == 1000
                assert Path(payload["files"][0]).exists()

                res = await session.call_tool(
                    "inspect_sketch", {"path": "transport_sketch.dxf"}
                )
                assert not res.isError
                sketch = _payload(res)
                assert sketch["units"] == "mm"
                assert sketch["entities"][0]["radius"] == pytest.approx(50.8)
                assert not sketch["page_incomplete"]

                res = await session.call_tool("create_primitive", {
                    "name": "transport_cylinder", "kind": "cylinder",
                    "dimensions": {"radius": 2, "height": 10},
                })
                assert not res.isError
                cylinder_path = _payload(res)["files"][0]
                res = await session.call_tool("measure_model", {"path": cylinder_path, "density_g_cm3": 1})
                assert not res.isError
                import math
                assert _payload(res)["mass_g"] == pytest.approx(40 * math.pi / 1000)
                res = await session.call_tool("get_server_capabilities", {})
                assert not res.isError
                assert set(_payload(res)["tools"]) == {t.name for t in tools.tools}

    asyncio.run(run())
