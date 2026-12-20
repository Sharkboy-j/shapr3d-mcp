# Shapr3D MCP Server

An MCP server that lets AI assistants (Claude, etc.) model real CAD parts and
work with [Shapr3D](https://www.shapr3d.com/).

## How it works

Shapr3D has **no public API or scripting interface** (it's a
[long-standing community request](https://discourse.shapr3d.com/t/mcp-api/37502)).
The server combines three workflows.

1. **Real CAD kernel inside the server.** Models are built programmatically
   with [build123d](https://build123d.readthedocs.io/) on the OpenCascade
   B-rep kernel — the same class of geometry Shapr3D uses (Parasolid-like
   solids, not meshes).
2. **STEP file exchange.** Generated models export as STEP, which Shapr3D
   imports as fully **editable solid bodies**. Files you export *from*
   Shapr3D (STEP/IGES/STL) can be inspected, modified, and converted.
3. **macOS and Windows app bridges.** Read the Items sidebar, launch Shapr3D,
   open files, check its state or capture the modeling window. macOS uses
   Accessibility for tree traversal and live exports; Windows UI Automation
   exposes visible Items and experimental native import/export workflows.

```
AI assistant ──MCP──▶ this server ──build123d/OCCT──▶ model.step ──▶ Shapr3D
                          ▲                                            │
                          └────────── STEP/STL export from app ◀───────┘
```

## Tools

| Tool | Purpose |
|---|---|
| `create_model` | Build a model from a build123d script (optionally fed by a shared `params_file`), export STEP/STL/3MF/glTF/GLB/BREP |
| `modify_model` | Import an existing file (e.g. Shapr3D STEP export), edit it in code, re-export |
| `run_model_file` | Build from a script file (versionable), with `load_cad` (cached vendor CAD), `include`, `export_part`, checked `cut`/`fuse` |
| `detect_clash` | Pairwise interference check; names assembly parts, separates `expected` overlaps (threads, hoses), reports `near_miss_mm` gaps |
| `query_features` | Cylinders (hole/boss, radius, axis, length) and planes of a part or region - read real dimensions off vendor CAD |
| `section_view` | 2-D cross-section PNG on XY/XZ/YZ, parts coloured, areas listed |
| `quick_look` | One progress sheet: coloured iso + front render and a section, for showing the user as you go |
| `diff_models` | What changed between two versions (e.g. after the user edited in Shapr3D): added/removed regions, new/removed faces |
| `inspect_model` | Solids, bounding box, volume, face/edge counts; per-part inventory for labelled assemblies |
| `read_open_project` | Active Items hierarchy, Sketches filter and optional world bounds from live 3MF or a local STEP/3MF |
| `inspect_parts` | World bounds and placements per instance in STEP or 3MF, with name filtering and pagination |
| `inspect_design` | Read a compatible .shapr export for its tree, history, parameters, sketch planes and curves |
| `inspect_sketch` | Inspect DXF layers, modelspace curves and coordinates |
| `convert_model` | Read STEP / IGES / STL / BREP / 3MF, write STEP / STL / 3MF / glTF / GLB / BREP |
| `render_preview` | Shaded PNG preview (iso / standard views / custom angle, optional edge overlay) without opening any app |
| `list_models` | List files in the models workspace |
| `open_in_shapr3d` | Open a file in Shapr3D (STEP imports as editable bodies) |
| `activate_shapr3d` / `shapr3d_status` | Launch / check the app |
| `screenshot_shapr3d` | Capture the Shapr3D window |
| `build123d_guide` | Modeling syntax cheat sheet for the AI |

### Extended tools

The server now registers **59 tools**. See [TOOLS.md](TOOLS.md) for the full
catalog, input conventions, Windows workflow and verification limits.
New structured tools create CAD primitives, transform and combine models,
measure mass and distances, split/extract/pattern solids, drill holes,
fillet/chamfer edges, shell solids, extrude/revolve polygons, create/transform/
merge/render DXF sketches, export sections, query SHAPR constraints, compare
project metadata and export complete reports. These write exchange files;
they do not create native Shapr3D feature history.

New output tools refuse existing filenames. Use a fresh name for each version.
Their inputs and results use millimetres except `transform_sketch`, whose
translation uses the DXF's original units, and raw SHAPR constraint records.

## Setup

Requires Python 3.13+ and [uv](https://docs.astral.sh/uv/).
CAD modeling and file inspection are tested on Windows. The app bridge supports
macOS Accessibility and Windows UI Automation (English Shapr3D 26.231).
Windows reads exposed Items rows and provides native import/export dialogs;
automatic full tree traversal and live geometry snapshots remain macOS-only.

```sh
uv sync
```

On Windows, stop the running MCP server before updating its environment:
Windows can lock the `shapr3d-mcp.exe` entry point during package updates.
Restart the MCP client after updates to reload the tool catalog.

### Claude Code

A project-scoped [.mcp.json](.mcp.json) is included — opening this folder in
Claude Code picks it up automatically. To register it globally:

```sh
claude mcp add shapr3d -s user -- uv run --directory "<path-to-this-folder>" shapr3d-mcp
```

### Claude Desktop

Add to `~/Library/Application Support/Claude/claude_desktop_config.json`:

```json
{
  "mcpServers": {
    "shapr3d": {
      "command": "uv",
      "args": ["run", "--directory", "<path-to-this-folder>", "shapr3d-mcp"]
    }
  }
}
```

## Typical workflow

1. Ask the AI to model something ("design a wall bracket for a 2-inch pipe,
   4 mounting holes for M5 bolts").
2. It writes a build123d script via `create_model`, checks it with
   `render_preview`, and opens the STEP in Shapr3D via `open_in_shapr3d`.
3. You confirm the Import Preferences dialog in Shapr3D (Quality is fine;
   STEP carries mm units) and edit freely — the bodies are native,
   editable solids.
4. To AI-edit an existing design: export STEP from Shapr3D, then ask the AI
   to `inspect_model` / `modify_model` it.

Generated files live in `models/` (override with `SHAPR3D_MCP_WORKDIR`).

## Reading the open project

Open the Items sidebar in a Shapr3D modeling window. The host needs macOS
Accessibility permission. The current selectors target the English interface.
Use All Items and clear the search box for the broadest coverage.

| MCP call | Result |
|---|---|
| `read_open_project()` | Passive snapshot of the exposed rows, including current filter and search |
| `read_open_project(expand_folders=True, with_coordinates=True)` | Traverse folders and match visible bodies to a fresh local 3MF |
| `read_open_project(expand_folders=True, geometry_path="rack.step", name="Shelf")` | Use an existing export and return matching branches with their ancestors |
| `read_open_project(expand_folders=True, sketches_only=True)` | Read the Sketches filter and restore All Items |
| `inspect_design(path="rack.shapr")` | List archive entries and IDs. Pass `sketch_id` for curves or `step_id` for parameters |
| `inspect_sketch(path="profiles.dxf", layer="0")` | Read exported geometry in the drawing coordinate system |

Folder traversal and filtering temporarily change the sidebar. Live export
activates Shapr3D and uses its Export and Save dialogs. Leave the app undisturbed
until the call finishes. Keep **Include Hidden Items** and **Save Each First-Level
Item Separately** off for 3MF. The exporter uses a unique file in Downloads,
moves it to temporary storage and discards it after reading. A failed or
interrupted save may leave a file named `shapr3d-mcp-<uuid>` there.

Only unique names are matched. Inspect `geometry.unmatched_parts` and
`warnings` when folders are collapsed, names repeat or a scan reaches its
time limit. Folder bounds cover matched descendants. Bounds are XYZ in mm,
aligned to the world axes. The center is the midpoint of the bounds.
3MF accuracy depends on mesh quality. STEP preserves solid geometry.

The Sketches filter also shows empty folders, so default sketch names are
marked `probable_sketch` and other leaves remain ambiguous. Omit the path
in `inspect_design()` to request a fresh native export where available.
Export availability depends on the Shapr3D plan.

## Development

```sh
uv run pytest
```

The suite exercises the modeling tools directly (no MCP transport, no
Shapr3D app needed) in a throwaway workspace.

## Limitations

- The read-only `.shapr` parser depends on an undocumented file format.
  Unsupported schemas and encrypted archives may be unreadable. See
  [third-party credits](THIRD_PARTY_LICENSES.md).
- Parametric history doesn't survive the round-trip (a STEP file is the
  final solid, not the feature tree). Shapr3D's direct-modeling tools work
  on imported solids regardless.
- In-app actions (sketching, export) happen via the user or OS-level
  computer-use automation; there is no app API to drive.

## License

[MIT](LICENSE)

## Implementation notes

[Sources, integration decisions, observed results and open work (Russian)](RESEARCH.md)
