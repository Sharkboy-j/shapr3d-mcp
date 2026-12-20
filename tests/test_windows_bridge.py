"""Deterministic Windows bridge contracts, without clicking a user's app in CI."""
from pathlib import Path
from types import SimpleNamespace

import pytest

from shapr3d_mcp import windows as w
from shapr3d_mcp import server as s


def test_non_windows_fails_clearly(monkeypatch):
    monkeypatch.setattr(w.sys, "platform", "linux")
    with pytest.raises(RuntimeError, match="requires Windows"):
        w.desktop()
    assert s.shapr3d_status()["running"] is False


def test_window_ambiguity_is_not_guessed(monkeypatch):
    win = SimpleNamespace(window_text=lambda: "Shapr3D")
    monkeypatch.setattr(w, "windows", lambda: [win, win])
    with pytest.raises(RuntimeError, match="found 2"):
        w.window()


def test_duplicate_controls_are_rejected():
    control = SimpleNamespace(element_info=SimpleNamespace(automation_id="control"))
    root = SimpleNamespace(descendants=lambda: [control, control])
    with pytest.raises(RuntimeError, match="found 2"):
        w.by_id(root, "control")


def test_id_filter_uses_wrapper_supported_arguments():
    wanted = SimpleNamespace(element_info=SimpleNamespace(automation_id="wanted"))
    other = SimpleNamespace(element_info=SimpleNamespace(automation_id="other"))
    # Real UIAWrapper.descendants rejects auto_id; this signature catches it.
    root = SimpleNamespace(descendants=lambda control_type=None: [other, wanted])
    assert w.by_id(root, "wanted") is wanted
    assert w.find_id(root, "wanted", control_type="Button") == [wanted]


def test_hidden_control_is_not_clicked():
    control = SimpleNamespace(is_visible=lambda: False)
    with pytest.raises(RuntimeError, match="hidden"):
        w.click(control)


def test_import_rejects_bad_path_and_open_modal(tmp_path, monkeypatch):
    with pytest.raises(ValueError):
        w.open_file(tmp_path / "absent.step")
    path = tmp_path / "file.step"
    path.write_text("fixture")
    control = SimpleNamespace(element_info=SimpleNamespace(automation_id="Export_Dialog"))
    monkeypatch.setattr(w, "window", lambda: SimpleNamespace(descendants=lambda **kw: [control]))
    with pytest.raises(RuntimeError, match="existing"):
        w.open_file(path)


def test_save_does_not_overwrite_or_change_format(tmp_path, monkeypatch):
    path = tmp_path / "existing.step"
    path.write_text("original")
    with pytest.raises(FileExistsError):
        w.save_export(path)
    monkeypatch.setattr(w, "window", lambda: object())
    monkeypatch.setattr(w, "file_dialog", lambda *a: object())
    monkeypatch.setattr(w, "by_id", lambda *a, **kw: SimpleNamespace(get_value=lambda: "export.dxf"))
    with pytest.raises(ValueError, match="extension"):
        w.save_export(tmp_path / "wrong.step")


def test_save_waits_for_written_file(tmp_path, monkeypatch):
    output = tmp_path / "export.dxf"
    values = []
    field = SimpleNamespace(get_value=lambda: "export.dxf", set_edit_text=values.append)
    button = object()
    monkeypatch.setattr(w, "window", lambda: object())
    monkeypatch.setattr(w, "file_dialog", lambda *a: object())
    monkeypatch.setattr(w, "by_id", lambda root, ident, **kw: field if ident == "1001" else button)
    monkeypatch.setattr(w, "click", lambda control: output.write_text("saved contents"))
    monkeypatch.setattr(w.time, "sleep", lambda seconds: None)
    result = w.save_export(output)
    assert result["state"] == "saved"
    assert values == [str(output.resolve())]
    assert result["size_bytes"] == output.stat().st_size


def test_prepare_export_rejects_unknown_format_before_ui():
    with pytest.raises(ValueError, match="format"):
        w.prepare_export("exe", "bad")


def test_export_submit_requires_dialog_and_only_clicks_primary(monkeypatch):
    root, dialog, button = object(), object(), object()
    looked_up, clicked = [], []
    monkeypatch.setattr(w, "window", lambda: root)
    def lookup(parent, ident):
        assert parent is root
        looked_up.append(ident)
        return {"Export_Dialog": dialog, "PrimaryButton": button}[ident]
    monkeypatch.setattr(w, "by_id", lookup)
    monkeypatch.setattr(w, "click", clicked.append)
    assert s.submit_shapr3d_export()["state"] == "export_submitted"
    assert looked_up == ["Export_Dialog", "PrimaryButton"]
    assert clicked == [button]


def test_import_preferences_rejects_another_primary_action(monkeypatch):
    root = SimpleNamespace(descendants=lambda **kw: [object()])
    monkeypatch.setattr(w, "window", lambda: root)
    monkeypatch.setattr(w, "by_id", lambda *a, **kw: SimpleNamespace(window_text=lambda: "Delete"))
    with pytest.raises(RuntimeError, match="Expected an Import action"):
        s.confirm_shapr3d_import()


@pytest.mark.parametrize("ident", ["1001", "1148"])
def test_filename_supports_both_native_dialogs(ident):
    edit = SimpleNamespace(element_info=SimpleNamespace(automation_id=ident))
    root = SimpleNamespace(descendants=lambda control_type: [edit])
    assert w.filename_field(root) is edit


def test_undo_refuses_modal(monkeypatch):
    monkeypatch.setattr(w, "window", lambda: SimpleNamespace(descendants=lambda **kw: [object()]))
    with pytest.raises(RuntimeError, match="Close the active dialog"):
        s.undo_shapr3d()


def test_save_selects_edit_and_button_types(tmp_path, monkeypatch):
    path = tmp_path / "saved.step"
    root = object()
    field = SimpleNamespace(get_value=lambda: "model.step", set_edit_text=lambda _: None)
    button = object()
    seen = []
    def lookup(parent, ident, **filters):
        seen.append((ident, filters))
        return field if ident == "1001" else button
    monkeypatch.setattr(w, "window", lambda: root)
    monkeypatch.setattr(w, "file_dialog", lambda *a: root)
    monkeypatch.setattr(w, "by_id", lookup)
    monkeypatch.setattr(w, "click", lambda _: path.write_text("STEP"))
    monkeypatch.setattr(w.time, "sleep", lambda _: None)
    w.save_export(path)
    assert seen == [("1001", {"control_type": "Edit"}), ("1", {"control_type": "Button"})]


def test_platform_routing_keeps_windows_items_limitations_explicit(monkeypatch):
    monkeypatch.setattr(s.sys, "platform", "win32")
    monkeypatch.setattr(w, "read_items", lambda name: {"items": [name], "complete": False})
    assert s.read_open_project(name="part")["items"] == ["part"]
    with pytest.raises(ValueError, match="exposed"):
        s.read_open_project(expand_folders=True)
