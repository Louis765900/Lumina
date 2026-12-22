"""Lumi's guided tour: steps, progress kept in settings, buttons, placement."""

from __future__ import annotations

import os
import time

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

pytest.importorskip("PyQt6.QtWidgets")

from PyQt6.QtCore import QRect

from app.core.settings import load_settings, save_settings, validate_settings
from app.ui import tutorial
from app.ui.tutorial import (
    ILLUSTRATIONS,
    LUMI_DIR,
    STEPS,
    place_card,
    save_tour_state,
    should_autostart,
    tour_state,
)


def _pump(app, ms: int = 120) -> None:
    from PyQt6.QtCore import QCoreApplication, QEvent

    end = time.monotonic() + ms / 1000
    while time.monotonic() < end:
        app.processEvents()
        QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete.value)
        time.sleep(0.005)


# ── Content and settings ──────────────────────────────────────────────────────


def test_six_steps_one_illustration_each():
    assert len(STEPS) == 6
    assert [s.illustration for s in STEPS] == list(ILLUSTRATIONS)
    for name in ILLUSTRATIONS:
        assert (LUMI_DIR / f"{name}.png").is_file()
    assert STEPS[0].title == "Bonjour, moi c\u2019est Lumi !"
    assert STEPS[-1].title == "Gardez l\u2019original intact"


def test_settings_keep_tour_keys():
    clean = validate_settings({"tutorial_done": True, "tutorial_step": 3})
    assert clean["tutorial_done"] is True and clean["tutorial_step"] == 3
    bad = validate_settings({"tutorial_done": "yes", "tutorial_step": -2})
    assert bad["tutorial_done"] is False and bad["tutorial_step"] == 0
    assert validate_settings({"tutorial_step": True})["tutorial_step"] == 0


def test_progress_is_saved_and_resumed(tmp_path):
    path = tmp_path / "settings.json"
    save_settings({"first_launch_done": True, "accepted_disclaimer": True}, path)
    assert should_autostart(path)
    save_tour_state(False, 4, path)
    assert tour_state(path) == (False, 4)
    s = load_settings(path)
    assert s["first_launch_done"] is True  # other settings untouched
    save_tour_state(True, 4, path)
    assert tour_state(path) == (True, 0)
    assert not should_autostart(path)


def test_out_of_range_step_restarts(tmp_path):
    path = tmp_path / "settings.json"
    save_settings({"tutorial_step": 42}, path)
    assert tour_state(path) == (False, 0)


def test_unwritable_settings_do_not_break_the_tour(tmp_path, monkeypatch):
    def boom(*a, **k):
        raise OSError("read-only")

    monkeypatch.setattr(tutorial, "save_settings", boom)
    save_tour_state(False, 2, tmp_path / "settings.json")  # no exception


# ── Card placement ────────────────────────────────────────────────────────────


def test_card_goes_beside_the_target_without_covering_it():
    bounds = QRect(20, 20, 1240, 720)
    target = QRect(260, 100, 900, 80)
    spot = place_card((600, 180), target, bounds, ("below", "above"))
    assert not spot.intersects(target)
    assert bounds.contains(spot)
    assert spot.top() > target.bottom()


def test_card_above_a_target_at_the_bottom_right():
    bounds = QRect(20, 20, 1240, 720)
    target = QRect(1090, 700, 160, 36)
    spot = place_card((600, 180), target, bounds, ("above", "left"))
    assert spot.bottom() < target.top()
    assert spot.right() == target.right()


def test_card_stays_inside_a_small_window_and_covers_least():
    bounds = QRect(20, 20, 600, 400)
    target = QRect(20, 20, 600, 380)  # nearly everything
    spot = place_card((560, 160), target, bounds, ("below", "above"))
    assert bounds.contains(spot)


# ── The overlay on the real window ────────────────────────────────────────────


@pytest.fixture
def window(qapp, monkeypatch):
    from app.ui import main_window as mw

    # No disk probing during the test.
    monkeypatch.setattr(mw.HomeScreen, "refresh_disks", lambda self: None)
    win = mw.MainWindow()
    win.resize(1200, 760)
    win.show()
    _pump(qapp, 150)
    yield win
    if win._tour is not None:
        win._tour.finish()
    win.hide()
    win.deleteLater()
    _pump(qapp, 50)


def test_tour_walks_every_step_and_records_the_end(qapp, window, tmp_path):
    path = tmp_path / "settings.json"
    assert window.maybe_start_tour(settings_path=path)
    tour = window._tour
    card = tour._card
    assert tour.isVisible() and tour.geometry() == window.rect()
    assert card.next_btn.text() == "Faire la visite →"
    assert not card.back_btn.isVisible()

    screens = []
    for i in range(len(STEPS)):
        _pump(qapp, 380)
        assert tour.step == i
        assert tour_state(path) == (False, i)
        assert card.title.text() == STEPS[i].title
        assert window.rect().contains(card.geometry())
        screens.append(window.current_screen())
        if i:
            assert card.back_btn.isVisible()
        if not STEPS[i].preview:
            assert not tour._ring.isNull(), f"step {i} circles nothing"
            avoid = tour._avoid
            # A long list (many partitions) may leave no free side: the card
            # then takes the corner that hides the least of it.
            if avoid.height() < window.height() * 0.5:
                assert not card.geometry().intersects(avoid), f"card hides step {i}"
        card.next_btn.click()
    assert screens == [s.screen for s in STEPS]
    _pump(qapp, 400)
    assert window._tour is None
    assert tour_state(path) == (True, 0)
    assert window.current_screen() == 0  # back where the tour started
    assert not window.maybe_start_tour(settings_path=path)


def test_back_skip_and_resume(qapp, window, tmp_path):
    path = tmp_path / "settings.json"
    window.start_tour(resume=False, settings_path=path)
    tour = window._tour
    tour.next()
    tour.next()
    tour.back()
    assert tour.step == 1
    # Closing Lumina here: the next launch resumes at step 2 (index 1).
    tour._closed = True
    tour.hide()
    tour.deleteLater()
    window.tour_closed()
    _pump(qapp, 50)
    assert tour_state(path) == (False, 1)
    assert window.maybe_start_tour(settings_path=path)
    assert window._tour.step == 1
    window._tour._card.skip_btn.click()
    _pump(qapp, 50)
    assert window._tour is None
    assert tour_state(path) == (True, 0)


def test_tour_can_be_replayed_from_the_sidebar(qapp, window, tmp_path, monkeypatch):
    path = tmp_path / "settings.json"
    save_tour_state(True, 0, path)
    started = []
    monkeypatch.setattr(
        window, "start_tour", lambda resume=True, settings_path=None: started.append(resume)
    )
    window._sidebar.tour_item.clicked.emit(-1)
    assert started == [False]


def test_tour_waits_for_a_running_scan(qapp, window, tmp_path, monkeypatch):
    from PyQt6.QtWidgets import QMessageBox

    monkeypatch.setattr(window._scan, "is_scanning", lambda: True)
    shown = []
    monkeypatch.setattr(QMessageBox, "information", lambda *a, **k: shown.append(a[2]))
    assert not window.start_tour(settings_path=tmp_path / "settings.json")
    assert window._tour is None
    assert shown and "analyse" in shown[0]


def test_tour_follows_window_resizes(qapp, window, tmp_path):
    window.start_tour(resume=False, settings_path=tmp_path / "settings.json")
    tour = window._tour
    _pump(qapp, 100)
    window.resize(980, 640)
    _pump(qapp, 150)
    assert tour.geometry() == window.rect()
    assert window.rect().contains(tour._card.geometry())
    assert tour._card.width() <= 600


def test_card_follows_a_target_that_moves_after_placement(qapp, window, tmp_path):
    """A layout that settles late (Windows fonts) moves the circled button: the
    card must follow at once, without waiting for the periodic check."""
    window.start_tour(resume=False, settings_path=tmp_path / "settings.json")
    tour = window._tour
    for _ in range(len(STEPS) - 1):
        tour.next()
    _pump(qapp, 400)
    tour._watch.stop()  # only the move events may trigger the new layout
    btn = window.screen_widget(2)._recover_btn
    holder = btn.parentWidget()
    lay = holder.layout()
    m = lay.contentsMargins()
    before = btn.mapTo(window, btn.rect().topLeft())
    lay.setContentsMargins(m.left(), m.top(), m.right() + 260, m.bottom())
    holder.setMinimumHeight(holder.height() + 70)
    _pump(qapp, 60)
    after = btn.mapTo(window, btn.rect().topLeft())
    assert after != before, "the test did not move the button"
    target = QRect(tour.mapFrom(window, after), btn.size())
    assert tour._avoid.contains(target)
    assert not tour._card.geometry().intersects(tour._avoid)


def test_card_is_placed_again_when_it_grows(qapp, window, tmp_path):
    """Text that wraps onto one more line (Windows fonts) makes the card taller
    after it was placed: it must not grow over the circled element."""
    from app.ui import tutorial

    window.start_tour(resume=False, settings_path=tmp_path / "settings.json")
    tour = window._tour
    for _ in range(len(STEPS) - 1):
        tour.next()
    _pump(qapp, 400)
    card = tour._card
    real_fit = tutorial._LumiCard.fit

    def taller(self, width):
        w, h = real_fit(self, width)
        self.setFixedHeight(h + 40)
        return w, h + 40

    tour._watch.stop()
    try:
        tutorial._LumiCard.fit = taller
        tour._relayout()
    finally:
        tutorial._LumiCard.fit = real_fit
    assert not card.geometry().intersects(tour._avoid)
