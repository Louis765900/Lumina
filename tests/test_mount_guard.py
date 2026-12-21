"""Keeping Windows away from a fragile disk during imaging (mountvol)."""

from __future__ import annotations

import sys

import pytest

from app.core import mount_guard


class FakeRunner:
    def __init__(self, fail: tuple[str, ...] = ()):
        self.calls: list[list[str]] = []
        self.fail = fail

    def __call__(self, cmd):
        self.calls.append(cmd)
        return 1 if any(f in cmd for f in self.fail) else 0


@pytest.fixture
def marker(tmp_path):
    return tmp_path / "Lumina" / "automount_disabled.flag"


def test_protect_removes_letters_and_turns_automount_off(marker, monkeypatch):
    monkeypatch.setenv("SYSTEMDRIVE", "C:")
    run = FakeRunner()
    off, failed = mount_guard.protect(["K:", "k:\\", "C:", "L"], runner=run, marker=marker)
    assert off is True
    assert failed == []
    assert run.calls == [
        ["mountvol", "K:", "/D"],
        ["mountvol", "L:", "/D"],
        ["mountvol", "/N"],
    ]  # never the system drive, each letter once
    assert marker.exists()


def test_failed_letter_is_reported(marker):
    run = FakeRunner(fail=("K:",))
    off, failed = mount_guard.protect(["K:"], runner=run, marker=marker)
    assert off is True
    assert failed == ["K:"]


def test_no_marker_when_automount_cannot_be_turned_off(marker):
    run = FakeRunner(fail=("/N",))
    off, _ = mount_guard.protect([], runner=run, marker=marker)
    assert off is False
    assert not marker.exists()
    # Nothing to restore: mountvol /E is not run.
    run2 = FakeRunner()
    assert mount_guard.restore(runner=run2, marker=marker) is True
    assert run2.calls == []


def test_restore_turns_automount_back_on_once(marker):
    mount_guard.protect([], runner=FakeRunner(), marker=marker)
    run = FakeRunner()
    assert mount_guard.restore(runner=run, marker=marker) is True
    assert run.calls == [["mountvol", "/E"]]
    assert not marker.exists()
    assert mount_guard.restore(runner=run, marker=marker) is True
    assert len(run.calls) == 1


def test_failed_restore_keeps_marker_for_next_start(marker):
    mount_guard.protect([], runner=FakeRunner(), marker=marker)
    assert mount_guard.restore(runner=FakeRunner(fail=("/E",)), marker=marker) is False
    assert marker.exists()


def test_runner_exception_is_not_fatal(marker):
    def boom(cmd):
        raise OSError("mountvol missing")

    off, failed = mount_guard.protect(["K:"], runner=boom, marker=marker)
    assert off is False
    assert failed == ["K:"]


@pytest.mark.skipif(sys.platform != "win32", reason="Windows registry")
def test_automount_state_is_readable_on_windows():
    assert mount_guard.automount_enabled() in (True, False)


# ── Imaging dialog ───────────────────────────────────────────────────────────

qtwidgets = pytest.importorskip("PyQt6.QtWidgets")


@pytest.fixture
def dialog(monkeypatch, qapp):
    # The shared qapp fixture (conftest) keeps the session's Qt platform:
    # forcing "offscreen" here would change it for every later UI test.
    from app.ui import imaging_dialog as mod

    app = qapp
    monkeypatch.setattr(mod.mount_guard, "supported", lambda: True)
    monkeypatch.setattr(mod._ListWorker, "start", lambda self: None)
    dlg = mod.ImagingDialog()
    yield mod, dlg, app
    dlg.deleteLater()


MAXTOR = {
    "device": "\\\\.\\PhysicalDrive7", "name": "Disque physique 7 — Maxtor 2B020H1",
    "size_gb": 19.1, "size_bytes": 20_496_236_544, "model": "Maxtor 2B020H1",
    "interface": "USB", "kind": "physical", "index": 7, "letters": [],
    "letters_known": False, "is_system": False,
}
STUCK_K = {"device": "K:", "name": "Disque Local (K:) — ne répond pas", "size_gb": 0.0,
           "size_bytes": 0, "model": "Volume (ne répond pas)", "interface": "SATA/NVMe",
           "kind": "logical", "responding": False}
GOOD_C = {"device": "C:", "name": "Disque Local (C:)", "size_gb": 930.0, "size_bytes": 1,
          "model": "Volume NTFS", "interface": "SATA/NVMe", "kind": "logical",
          "responding": True}


def test_dialog_warns_about_stuck_volume_and_preselects_disk(dialog):
    _mod, dlg, _ = dialog
    dlg._on_disks_listed([MAXTOR], [GOOD_C, STUCK_K])
    assert dlg._current_disk()["index"] == 7
    assert "K:" in dlg._protect_lbl.text()
    assert "lettre inconnue" in dlg._src_combo.itemText(0)
    labels = [dlg._src_combo.itemText(i) for i in range(dlg._src_combo.count())]
    assert any("K:" in x and "ne répond pas" in x for x in labels)


def test_protect_flow_and_restore_on_close(dialog, monkeypatch):
    mod, dlg, app = dialog
    dlg._on_disks_listed([MAXTOR], [GOOD_C, STUCK_K])
    asked = []
    monkeypatch.setattr(mod.QMessageBox, "question",
                        lambda *a, **k: (asked.append(a[2]), mod.QMessageBox.StandardButton.Yes)[1])
    monkeypatch.setattr(mod.QMessageBox, "information", lambda *a, **k: asked.append(a[2]))
    protected = []
    monkeypatch.setattr(mod.mount_guard, "protect",
                        lambda letters: (protected.append(list(letters)), (True, []))[1])
    restored = []
    monkeypatch.setattr(mod.mount_guard, "restore", lambda: restored.append(1) or True)

    dlg._on_protect()
    dlg._protect_worker.wait(5000)
    app.processEvents()

    assert protected == [["K:"]]
    assert dlg._protected is True
    assert "Protection active" in dlg._protect_lbl.text()
    assert any("Débranchez" in text for text in asked)

    dlg.reject()
    assert restored == [1]
    dlg.reject()
    assert restored == [1]  # once


def test_unresponsive_volume_cannot_be_imaged(dialog, monkeypatch):
    mod, dlg, _ = dialog
    dlg._on_disks_listed([], [STUCK_K])
    warned = []
    monkeypatch.setattr(mod.QMessageBox, "warning", lambda *a, **k: warned.append(a[2]))
    dlg._dst_edit.setText("/tmp/x.img")
    dlg._on_start()
    assert warned and "disque physique" in warned[0]
    assert dlg._worker is None


def test_media_first_is_on_by_default_and_shown_in_progress(dialog):
    mod, dlg, _ = dialog
    assert dlg._media_first.isChecked()
    p = mod.ImagingProgress(
        phase="files", position=0, size=20 * 2**30, rescued=2**30, bad=0,
        non_tried=19 * 2**30, non_trimmed=0, read_errors=3, rate_bps=1e6, elapsed_s=60,
        media_files=1234, media_bytes=3 * 2**30, media_saved=2**30,
    )
    dlg._on_progress(p, [])
    assert "photos et vidéos" in dlg._phase_lbl.text()
    assert "1234 fichiers" in dlg._stats.text()
    assert "reste" not in dlg._stats.text()


def test_existing_image_can_be_analysed_without_copying(dialog, tmp_path, monkeypatch):
    import json as _json

    _mod, dlg, _ = dialog
    assert not dlg._scan_btn.isEnabled()
    img = tmp_path / "maxtor.img"
    img.write_bytes(bytes(4096))
    (tmp_path / "maxtor.img.map.json").write_text(
        _json.dumps({"size": 4096, "ranges": [[0, 2048, "+"], [2048, 2048, "*"]]}),
        encoding="utf-8",
    )
    dlg._dst_edit.setText(str(img))
    assert dlg._scan_btn.isEnabled()
    assert dlg._image_incomplete(img)

    asked = []
    monkeypatch.setattr(
        _mod.QMessageBox, "question",
        lambda *a, **k: (asked.append(a[2]), _mod.QMessageBox.StandardButton.Yes)[1],
    )
    dlg._on_scan_image()
    assert asked and "pas terminée" in asked[0]
    assert dlg.scan_request["device"] == str(img)
    assert dlg.scan_request["kind"] == "image"
    assert dlg.scan_request["size_bytes"] == 4096


def test_missing_image_keeps_analyse_disabled(dialog, tmp_path):
    _mod, dlg, _ = dialog
    dlg._dst_edit.setText(str(tmp_path / "nope.img"))
    assert not dlg._scan_btn.isEnabled()
