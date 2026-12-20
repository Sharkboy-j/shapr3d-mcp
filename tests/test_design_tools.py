import json
import sqlite3
import zipfile
from pathlib import Path

import pytest

from shapr3d_mcp import server as s
from shapr3d_mcp.design_tools import collect


def design(tmp_path, name="before", sketch_name="Sketch fixture"):
    db = tmp_path / (name + ".sqlite")
    with sqlite3.connect(db) as c:
        c.executescript('''
        CREATE TABLE Settings(SettingName TEXT, SettingValue TEXT);
        INSERT INTO Settings VALUES ('SchemaVersion', '343000');
        CREATE TABLE HistoryTreeNodes(HistoryTreeNodeID INTEGER, HistoryTreeNodeType INTEGER, Properties TEXT);
        CREATE TABLE SketchControllers(SketchID INTEGER, Name TEXT, IsHidden INTEGER,
          PlaneCenterX REAL, PlaneCenterY REAL, PlaneCenterZ REAL, PlaneNormX REAL, PlaneNormY REAL,
          PlaneNormZ REAL, PlaneUDirX REAL, PlaneUDirY REAL, PlaneUDirZ REAL);
        CREATE TABLE SketchCurves(SketchID INTEGER, CurveID INTEGER, Data TEXT);
        CREATE TABLE HistoryFolders(FolderID TEXT, FolderName TEXT, Hidden INTEGER, NamedChildren TEXT);
        CREATE TABLE Constraints(ConstraintID TEXT, SketchID INTEGER, Data TEXT, IsBroken INTEGER);
        ''')
        c.execute('INSERT INTO SketchControllers VALUES (1, ?, 0, 0, 0, .01, 0, 0, 1, 1, 0, 0)', (sketch_name,))
        c.execute('INSERT INTO HistoryFolders VALUES (?, ?, 0, ?)',
                  ('root-id', 'root', json.dumps({'elements': [{'type': 2, 'id': 1}]})))
        c.execute('INSERT INTO HistoryTreeNodes VALUES (1, 2, ?)',
                  (json.dumps({'stepName': 'Extrude fixture', 'functionName': 'Extrude', 'parameters': []}),))
        c.execute('INSERT INTO Constraints VALUES (?, 1, ?, 0)', ('c1', '{"type":21,"curve":1,"radius":0.01}'))
        c.executemany('INSERT INTO SketchCurves VALUES (1, ?, ?)',
                      [(i, json.dumps({'type': 0, 'start': {'x': 0, 'y': 0},
                                      'end': {'x': i / 1000, 'y': .005}})) for i in range(1, 602)])
    path = tmp_path / (name + '.shapr')
    with zipfile.ZipFile(path, 'w') as archive:
        archive.write(db, 'workspace')
    return path


def test_report_includes_all_curve_pages(tmp_path, monkeypatch):
    monkeypatch.setattr(s, 'WORKDIR', tmp_path)
    src = design(tmp_path)
    before = src.read_bytes()
    result = s.export_design_report(str(src), 'report', True)
    report = json.loads(Path(result['file']).read_text(encoding='utf-8'))
    curves = report['sketch_geometry'][0]['curves']
    assert len(curves) == 601
    assert curves[-1]['xyz_mm']['to'] == [601, 5, 10]
    assert src.read_bytes() == before
    with pytest.raises(FileExistsError):
        s.export_design_report(str(src), 'report')


def test_search_and_compare(tmp_path):
    a = design(tmp_path)
    b = design(tmp_path, 'after', 'Renamed sketch')
    found = s.search_design(str(a), 'fixture', limit=1)
    assert found['total'] == 3
    assert found['next_offset'] == 1
    assert s.compare_designs(str(a), str(a))['total'] == 0
    diff = s.compare_designs(str(a), str(b))
    assert diff['total'] == 2  # both Items tree and sketch metadata
    assert all(c['change'] == 'changed' for c in diff['changes'])


def test_curve_pages_preserve_world_coordinates(tmp_path):
    path = design(tmp_path)
    data = collect(path, sketch_id=1)
    assert data['sketch']['plane']['origin_mm'] == [0, 0, 10]
    assert len(data['curves']) == 601


def test_constraints_and_dxf_export(tmp_path, monkeypatch):
    monkeypatch.setattr(s, 'WORKDIR', tmp_path)
    path = design(tmp_path)
    constraints = s.inspect_design_constraints(str(path), sketch_id=1)
    assert constraints['total'] == 1
    assert constraints['constraints'][0]['Data']['radius'] == .01  # raw source units
    dxf = s.export_design_sketch(str(path), 1, 'sketch')
    assert dxf['complete'] and dxf['entities'] == 601
    assert s.inspect_sketch(dxf['file'])['total'] == 601
    assert dxf['plane']['origin_mm'] == [0, 0, 10]
