"""Record the README screenshots and GIFs from the real app, offscreen.

    python scripts/make_screenshots.py

What is real: every screen is Lumina's own UI, the disk image is copied by
the real imager, scanned by the real engine (Python engine, so progress is
visible), and the files are really recovered. What is staged: the app runs
offscreen on a demo disk (scripts/demo_disk.py); the disk lists are fixed;
the demo "USB disk" is a file read slowly with a few unreadable areas, so
the imaging map shows what a worn disk looks like; window title bars, the
cursor and click ripples are drawn on the frames. Settings, history, the
image and recovered files live in a temporary folder.

Outputs: docs/screenshots/*.png (1280x800) and docs/gifs/*.gif (1000 px wide).
The scan stretch of scan.gif plays three times faster than it ran.
"""

from __future__ import annotations

import itertools
import os
import shutil
import sys
import tempfile
import time
from collections.abc import Callable, Iterator
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "scripts"))

TMP = Path(tempfile.gettempdir()) / "lumina-demo"  # short: paths show in the UI
shutil.rmtree(TMP, ignore_errors=True)
TMP.mkdir()
os.environ["QT_QPA_PLATFORM"] = "offscreen"
os.environ["XDG_CONFIG_HOME"] = str(TMP / "config")
os.environ["APPDATA"] = str(TMP / "appdata")
os.environ["LUMINA_SCAN_ENGINE"] = "python"
# Documentation pictures use the light theme unless LUMINA_THEME says otherwise
# (LUMINA_THEME=dark LUMINA_SHOTS_DIR=docs/screenshots/dark LUMINA_NO_GIFS=1).
os.environ.setdefault("LUMINA_THEME", "light")
_DARK = os.environ["LUMINA_THEME"] == "dark"
os.chdir(TMP)

import demo_disk  # noqa: E402
from PIL import Image, ImageDraw, ImageFilter, ImageFont  # noqa: E402
from PyQt6.QtCore import QPoint, Qt, QTimer  # noqa: E402
from PyQt6.QtGui import QFont, QImage  # noqa: E402
from PyQt6.QtTest import QTest  # noqa: E402
from PyQt6.QtWidgets import (  # noqa: E402
    QAbstractButton,
    QApplication,
    QDialog,
    QLabel,
    QMessageBox,
    QProgressDialog,
    QWidget,
)

SHOTS = Path(os.environ.get("LUMINA_SHOTS_DIR") or ROOT / "docs" / "screenshots")
if not SHOTS.is_absolute():
    SHOTS = ROOT / SHOTS
GIFS = ROOT / "docs" / "gifs"
WRITE_GIFS = not os.environ.get("LUMINA_NO_GIFS")
W, H = 1280, 800
GIF_W = 1000
FPS_MS = 90
SOURCE = TMP / "usb-disk.bin"  # what the fake USB disk serves
IMAGE = TMP / "Lumina Recovery" / "image_Maxtor_2B020H1.img"
RECOVERY = TMP / "Lumina Recovery"
# Unreadable areas on the fake disk (offset, length): free space only.
BAD = [(60 * 2**20, 1536 * 1024), (75 * 2**20 + 4096, 800 * 1024), (88 * 2**20, 400 * 1024)]
GB = 1024**3

LOGICAL = [
    {
        "device": "C:",
        "name": "Disque local (C:)",
        "size_gb": 476.9,
        "used_gb": 291.4,
        "size_bytes": int(476.9 * GB),
        "model": "NVMe NTFS",
        "interface": "SATA/NVMe",
        "kind": "logical",
    },
    {
        "device": "D:",
        "name": "Données (D:)",
        "size_gb": 931.5,
        "used_gb": 604.2,
        "size_bytes": int(931.5 * GB),
        "model": "HDD NTFS",
        "interface": "SATA",
        "kind": "logical",
    },
    {
        "device": "E:",
        "name": "Maxtor 2B020H1 (E:)",
        "size_gb": 19.1,
        "used_gb": 11.8,
        "size_bytes": int(19.1 * GB),
        "model": "FAT32",
        "interface": "USB",
        "kind": "logical",
    },
]


def physical() -> list[dict]:
    size = SOURCE.stat().st_size
    return [
        {
            "device": str(SOURCE),
            "name": "Disque de démonstration",
            "model": "Maxtor 2B020H1",
            "size_gb": round(size / GB, 2),
            "size_bytes": size,
            "interface": "USB",
            "kind": "physical",
            "letters": ["E:"],
            "is_system": False,
            "bytes_per_sector": 512,
        },
        {
            "device": r"\\.\PhysicalDrive0",
            "name": "Samsung SSD 980",
            "model": "Samsung SSD 980",
            "size_gb": 476.9,
            "size_bytes": int(476.9 * GB),
            "interface": "NVMe",
            "kind": "physical",
            "letters": ["C:"],
            "is_system": True,
            "bytes_per_sector": 512,
        },
    ]


# ── Environment ───────────────────────────────────────────────────────────────


def prepare() -> None:
    RECOVERY.mkdir(parents=True)
    demo_disk.build(SOURCE)

    from app.core.settings import default_settings, save_settings

    settings = default_settings()
    settings.update(
        first_launch_done=True, accepted_disclaimer=True, default_recovery_dir=str(RECOVERY)
    )
    save_settings(settings)

    import app.core.imaging as imaging
    import app.ui.screen_home as screen_home
    import app.ui.screen_results as screen_results
    from app.core.disk_detector import DiskDetector

    DiskDetector.list_disks = staticmethod(lambda *a, **k: [dict(d) for d in LOGICAL])
    DiskDetector.list_physical_disks = staticmethod(lambda *a, **k: physical())
    history = str(TMP / "logs" / "history.json")
    screen_home._HISTORY_PATH = history
    screen_results._HISTORY_PATH = history
    screen_results.QFileDialog.getExistingDirectory = staticmethod(
        lambda *a, **k: str(RECOVERY / "Photos récupérées")
    )

    real_read = imaging.FileSource.read_at

    def worn_disk_read(self, offset: int, length: int) -> bytes:
        if self.path != str(SOURCE):
            return real_read(self, offset, length)
        for start, size in BAD:
            if offset < start + size and start < offset + length:
                raise OSError(5, "Input/output error")
        time.sleep(length / (16 * 2**20))  # ~16 MB/s, an old IDE disk on USB 2.0
        return real_read(self, offset, length)

    imaging.FileSource.read_at = worn_disk_read

    # The Python engine holds the GIL while it carves; next to a recorder
    # that grabs the window ten times a second, the two threads convoy and
    # the UI stalls. Reading at ~28 MB/s (an old disk on USB 2.0) leaves the
    # GIL free between blocks, and makes the progress visible.
    import app.core.file_carver as file_carver

    class _PacedOs:
        def __getattr__(self, name: str):
            return getattr(os, name)

        @staticmethod
        def read(fd: int, n: int) -> bytes:
            data = os.read(fd, n)
            if n >= 64 * 1024:
                time.sleep(len(data) / (28 * 2**20))
            return data

    file_carver.os = _PacedOs()


# ── Frames ────────────────────────────────────────────────────────────────────


def to_pil(img: QImage) -> Image.Image:
    """QImage -> PIL without encoding: the recorder runs on the UI thread."""
    img = img.convertToFormat(QImage.Format.Format_RGB888)
    ptr = img.constBits()
    ptr.setsize(img.sizeInBytes())
    return Image.frombuffer(
        "RGB", (img.width(), img.height()), bytes(ptr), "raw", "RGB", img.bytesPerLine()
    )


def _font(size: int, bold: bool = False) -> ImageFont.FreeTypeFont:
    for path in (
        f"/usr/share/fonts/opentype/inter/Inter-{'SemiBold' if bold else 'Regular'}.otf",
        "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
    ):
        if os.path.exists(path):
            return ImageFont.truetype(path, size)
    return ImageFont.load_default()


TITLE_FONT = _font(12)


BAR = 32  # height of the drawn title bar
_LOGO = Image.open(ROOT / "app" / "ui" / "assets" / "lumina.png").convert("RGBA").resize(
    (16, 16), Image.LANCZOS
)


def with_title_bar(img: Image.Image, title: str) -> Image.Image:
    """Put a Windows 11 title bar (logo, title, minimise/maximise/close) on top."""
    bar_bg, fg, ink = ((32, 32, 32), (240, 240, 240), (225, 225, 225)) if _DARK else (
        (243, 243, 243), (28, 28, 28), (40, 40, 40))
    out = Image.new("RGB", (img.width, img.height + BAR), bar_bg)
    d = ImageDraw.Draw(out)
    out.paste(_LOGO, (12, 8), _LOGO)
    d.text((38, 8), title, fill=fg, font=TITLE_FONT)
    cx = img.width - 23  # close
    d.line([(cx - 5, 11), (cx + 5, 21)], fill=ink, width=1)
    d.line([(cx - 5, 21), (cx + 5, 11)], fill=ink, width=1)
    mx = cx - 46  # maximise
    d.rectangle([mx - 5, 11, mx + 5, 21], outline=ink, width=1)
    nx = mx - 46  # minimise
    d.line([(nx - 5, 16), (nx + 5, 16)], fill=ink, width=1)
    out.paste(img, (0, BAR))
    d.line([(0, BAR - 1), (out.width, BAR - 1)], fill=(20, 20, 20) if _DARK else (229, 229, 229))
    d.rectangle([0, 0, out.width - 1, out.height - 1], outline=(60, 60, 60) if _DARK else (190, 190, 190))
    return out


def framed(win: QWidget) -> Image.Image:
    """A window grab with its title bar."""
    img = to_pil(win.grab().toImage())
    if win.windowFlags() & Qt.WindowType.FramelessWindowHint:
        return img
    return with_title_bar(img, win.windowTitle())


def _arrow() -> Image.Image:
    pts = [(0, 0), (0, 17), (4, 13), (7, 20), (10, 19), (7, 12), (12, 12)]
    img = Image.new("RGBA", (16, 24), (0, 0, 0, 0))
    ImageDraw.Draw(img).polygon([(x + 1, y + 1) for x, y in pts], fill="white", outline="black")
    return img


ARROW = _arrow()


class Recorder:
    def __init__(self, main: QWidget) -> None:
        self.main = main
        self.cursor = QPoint(W // 2, H // 2)
        self.ripple: tuple[QPoint, float] | None = None
        self.frames: list[tuple[Image.Image, float, float]] = []  # image, time, speed
        self.speed = 1.0  # > 1: play this stretch faster in the GIF
        self.marks: dict[str, int] = {}
        self.recording = False
        self.timer = QTimer()
        self.timer.timeout.connect(self.capture)
        self.timer.start(FPS_MS)

    def compose(self, cursor: bool = True, skip_boxes: bool = False) -> Image.Image:
        frame = to_pil(self.main.grab().toImage())
        for win in visible_dialogs():
            if skip_boxes and isinstance(win, QMessageBox):
                continue
            pane = framed(win)
            x = (frame.width - pane.width) // 2
            y = max(0, (frame.height - pane.height) // 2 - 20)
            shadow = Image.new("RGBA", frame.size, (0, 0, 0, 0))
            ImageDraw.Draw(shadow).rectangle(
                [x + 2, y + 6, x + pane.width + 2, y + pane.height + 6], fill=(0, 0, 0, 90)
            )
            frame = Image.alpha_composite(
                frame.convert("RGBA"), shadow.filter(ImageFilter.GaussianBlur(12))
            ).convert("RGB")
            frame.paste(pane, (x, y))
            win.setProperty("_shot_origin", QPoint(x, y))
            win.setProperty("_shot_bar", 0 if pane.height == win.height() else BAR)
        if cursor:
            frame = frame.convert("RGBA")
            if self.ripple and time.monotonic() - self.ripple[1] < 0.35:
                age = (time.monotonic() - self.ripple[1]) / 0.35
                r = int(8 + 16 * age)
                p = self.ripple[0]
                over = Image.new("RGBA", frame.size, (0, 0, 0, 0))
                ImageDraw.Draw(over).ellipse(
                    [p.x() - r, p.y() - r, p.x() + r, p.y() + r],
                    fill=(28, 110, 174, int(120 * (1 - age))),
                    outline=(22, 63, 115, int(220 * (1 - age))),
                    width=2,
                )
                frame = Image.alpha_composite(frame, over)
            frame.alpha_composite(ARROW, (self.cursor.x(), self.cursor.y()))
            frame = frame.convert("RGB")
        return with_title_bar(frame, self.main.windowTitle())

    def capture(self) -> None:
        if not self.recording:
            return
        frame = self.compose().resize((GIF_W, GIF_W * H // W), Image.BILINEAR, reducing_gap=2.0)
        self.frames.append((frame, time.monotonic(), self.speed))

    def mark(self, name: str) -> None:
        self.marks[name] = len(self.frames)

    def still(self, name: str, skip_boxes: bool = False) -> None:
        self.compose(cursor=False, skip_boxes=skip_boxes).save(SHOTS / f"{name}.png", optimize=True)


def write_gif(
    frames: list[tuple[Image.Image, float, float]], path: Path, hold_last: float = 2.5
) -> None:
    if not frames:
        return
    images = [f for f, _, _ in frames]
    times = [t for _, t, _ in frames]
    speeds = [v for _, _, v in frames]
    # Waiting is boring to watch: no still moment lasts more than 0.7 s.
    durations = [
        min(700, int((b - a) * 1000 / v))
        for (a, b), v in zip(itertools.pairwise(times), speeds, strict=False)
    ]
    durations.append(int(hold_last * 1000))
    merged: list[tuple[Image.Image, int]] = []
    for img, ms in zip(images, durations, strict=True):
        if merged and img.tobytes() == merged[-1][0].tobytes():
            merged[-1] = (merged[-1][0], merged[-1][1] + ms)
        else:
            merged.append((img, max(ms, 40)))
    # One palette for the whole animation: no flicker between frames.
    step = max(1, len(merged) // 12)
    sample = [img for img, _ in merged[::step]]
    sheet = Image.new("RGB", (sample[0].width, sample[0].height * len(sample)))
    for i, img in enumerate(sample):
        sheet.paste(img, (0, i * img.height))
    palette = sheet.quantize(colors=255, method=Image.Quantize.MEDIANCUT)
    pal_frames = [img.quantize(palette=palette, dither=Image.Dither.NONE) for img, _ in merged]
    pal_frames[0].save(
        path,
        save_all=True,
        append_images=pal_frames[1:],
        duration=[ms for _, ms in merged],
        loop=0,
        optimize=True,
        disposal=1,
    )
    print(f"{path.relative_to(ROOT)}: {len(merged)} frames, {path.stat().st_size // 1024} KiB")


# ── Director ──────────────────────────────────────────────────────────────────


def find(root: QWidget | None, cls: type, pred: Callable[[QWidget], bool]) -> QWidget:
    roots = [root] if root else [w for w in QApplication.topLevelWidgets() if w.isVisible()]
    for r in roots:
        for w in [r, *r.findChildren(cls)]:
            if isinstance(w, cls) and w.isVisible() and pred(w):
                return w
    raise LookupError(f"{cls.__name__} not found")


def text_is(text: str) -> Callable[[QWidget], bool]:
    return lambda w: (w.text() if hasattr(w, "text") else "").replace("&", "").startswith(text)


def active_dialog() -> QDialog | None:
    """The dialog on top of the modal stack."""
    w = QApplication.activeModalWidget()
    return w if isinstance(w, QDialog) else None


def visible_dialogs() -> list[QDialog]:
    """Visible dialogs, bottom first (the active modal one last)."""
    top = active_dialog()
    dialogs = [
        w for w in QApplication.topLevelWidgets() if isinstance(w, QDialog) and w.isVisible()
    ]
    return sorted(dialogs, key=lambda w: (w is top, isinstance(w, (QMessageBox, QProgressDialog))))


class Director:
    """Runs a generator of steps; each step yields how long to wait (ms)."""

    def __init__(self, rec: Recorder, script: Iterator[int]) -> None:
        self.rec = rec
        self.script = script
        self.done = False

    def start(self) -> None:
        QTimer.singleShot(0, self.step)

    def step(self) -> None:
        try:
            delay = next(self.script)
        except StopIteration:
            self.done = True
            QApplication.instance().quit()
            return
        QTimer.singleShot(max(0, delay), self.step)


def screen_pos(rec: Recorder, w: QWidget) -> QPoint:
    """Centre of *w* in frame coordinates (dialogs are drawn centred)."""
    win = w.window()
    local = w.mapTo(win, QPoint(w.width() // 2, w.height() // 2))
    if win is rec.main:
        return local
    origin = win.property("_shot_origin") or QPoint(0, 0)
    bar = win.property("_shot_bar") or 0
    return QPoint(origin.x() + local.x(), origin.y() + bar + local.y())


def move_to(rec: Recorder, target: QPoint, ms: int = 600) -> Iterator[int]:
    start = QPoint(rec.cursor)
    steps = max(1, ms // 30)
    for i in range(1, steps + 1):
        t = i / steps
        t = t * t * (3 - 2 * t)
        rec.cursor = QPoint(
            int(start.x() + (target.x() - start.x()) * t),
            int(start.y() + (target.y() - start.y()) * t),
        )
        yield 30


def click(rec: Recorder, w: QWidget, ms: int = 600, after: int = 400) -> Iterator[int]:
    yield 120  # let the recorder place dialogs before aiming
    yield from move_to(rec, screen_pos(rec, w), ms)
    yield 150
    rec.ripple = (QPoint(rec.cursor), time.monotonic())
    # Scheduled, not called: a click that opens a modal dialog blocks in exec().
    if isinstance(w, QAbstractButton):
        QTimer.singleShot(0, w.click)
    else:
        QTimer.singleShot(0, lambda: QTest.mouseClick(w, Qt.MouseButton.LeftButton))
    yield after


def wait_for(cond: Callable[[], bool], timeout_s: float = 120.0, poll: int = 100) -> Iterator[int]:
    end = time.monotonic() + timeout_s
    while not cond():
        if time.monotonic() > end:
            raise TimeoutError("condition not met")
        yield poll


def script(rec: Recorder, win) -> Iterator[int]:
    yield 1500  # disks listed, cards faded in
    rec.recording = True

    # 1. Imaging a worn disk ──────────────────────────────────────────────────
    rec.mark("imaging")
    yield 800
    sidebar_tools = find(win, QLabel, text_is("Outils avancés"))
    yield from click(rec, sidebar_tools, after=900)
    rec.still("tools")
    card = find(
        win,
        QWidget,
        lambda w: (
            w.objectName() == "ToolCard"
            and any(lbl.text() == "Créer une image disque" for lbl in w.findChildren(QLabel))
        ),
    )
    yield from click(rec, find(card, QAbstractButton, text_is("Ouvrir")), after=1500)
    dlg = active_dialog()
    assert dlg is not None
    yield from wait_for(lambda: dlg._src_combo.isEnabled())
    dlg._dst_edit.setText(str(IMAGE))
    yield 900
    yield from click(rec, dlg._start_btn, after=300)
    yield from wait_for(lambda: isinstance(active_dialog(), QMessageBox), timeout_s=300)
    rec.still("imaging", skip_boxes=True)
    yield 2200
    box = active_dialog()
    yield from click(rec, find(box, QAbstractButton, lambda b: True), after=700)
    yield from click(rec, dlg._scan_btn, after=900)

    # 2. Scan the image ──────────────────────────────────────────────────────
    rec.mark("scan")
    mode = active_dialog()
    yield 900
    rec.still("scan_mode")
    deep = mode._deep_btn
    yield from click(rec, deep, after=300)
    if active_dialog() is mode:  # the card selects, a button confirms
        yield from click(rec, find(mode, QAbstractButton, text_is("Démarrer")), after=500)
    yield 1200
    rec.speed = 3.0  # the scan itself plays three times faster in the GIF
    yield from wait_for(
        lambda: int(win._scan._pct_lbl.text().rstrip("%") or 0) >= 55, timeout_s=200
    )
    rec.still("scan")
    yield from wait_for(lambda: win._stack.currentIndex() == 2, timeout_s=300)
    rec.speed = 1.0
    yield 2200

    # 3. Pick and recover ────────────────────────────────────────────────────
    rec.mark("recover")
    res = win._results
    yield from click(rec, find(res, QAbstractButton, text_is("Images")), after=1500)
    deleted = [t for t in res._thumbs if t.info.get("deleted")]
    yield from click(rec, deleted[0], after=1500)
    rec.still("results")
    for thumb in res._thumbs[:6]:
        box_w = find(thumb, QWidget, lambda w: w.metaObject().className() == "QCheckBox")
        yield from click(rec, box_w, ms=350, after=150)
    yield 600
    yield from click(rec, res._recover_btn, after=200)
    yield from wait_for(lambda: isinstance(active_dialog(), (QMessageBox, QProgressDialog)))
    box = active_dialog()
    if box.windowTitle() == "Risque de récupération":
        # Image and recovery folder on the same drive: Lumina asks first.
        yield 1800
        yield from click(rec, box.button(QMessageBox.StandardButton.Yes), after=300)
    yield from wait_for(
        lambda: (
            isinstance(active_dialog(), QMessageBox)
            and active_dialog().windowTitle() == "Récupération terminée"
        ),
        timeout_s=120,
    )
    yield 2200
    rec.still("recovered")
    yield from click(rec, find(active_dialog(), QAbstractButton, text_is("Fermer")), after=900)
    rec.mark("end")

    # 4. Home with the scan in its history ───────────────────────────────────
    rec.recording = False
    win.show_home()
    yield 2500
    rec.still("home")

    # 5. Lumi's guided tour: the greeting and the choice of scan ──────────────
    win.start_tour(resume=False, settings_path=TMP / "tour-settings.json")
    yield 1200
    framed(win).save(SHOTS / "tour.png", optimize=True)
    for _ in range(4):
        win._tour.next()
    yield 1200
    framed(win).save(SHOTS / "tour_scan.png", optimize=True)
    win._tour.finish()
    yield 800

    from app.core.settings import default_settings
    from app.ui.setup_wizard import SetupWizard

    wizard = SetupWizard(default_settings())
    wizard.show()
    yield 600
    framed(wizard).save(SHOTS / "setup.png", optimize=True)
    wizard.close()


def main() -> int:
    SHOTS.mkdir(parents=True, exist_ok=True)
    GIFS.mkdir(parents=True, exist_ok=True)
    prepare()

    app = QApplication(sys.argv)
    QFont.insertSubstitution("Segoe UI", "Inter")
    from app.ui.icons import app_icon
    from app.ui.main_window import MainWindow
    from app.ui.theme import apply_theme

    apply_theme(app)

    app.setWindowIcon(app_icon())
    win = MainWindow()
    win.resize(W, H - BAR)
    win.show()
    rec = Recorder(win)
    director = Director(rec, script(rec, win))
    director.start()
    app.exec()
    if not director.done:
        print("recording did not finish", file=sys.stderr)
        return 1

    f, m = rec.frames, rec.marks
    if not WRITE_GIFS:
        return 0
    write_gif(f[m["imaging"] : m["scan"]], GIFS / "imaging.gif")
    write_gif(f[m["scan"] : m["recover"]], GIFS / "scan.gif")
    write_gif(f[m["recover"] : m["end"]], GIFS / "recover.gif")
    shutil.rmtree(TMP, ignore_errors=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
