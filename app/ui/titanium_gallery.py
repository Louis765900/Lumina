"""Native test bench for the Titanium controls.

    python -m app.ui.titanium_gallery                 # theme from settings / OS
    LUMINA_THEME=dark python -m app.ui.titanium_gallery
    python -m app.ui.titanium_gallery --shot out.png  # screenshot and quit

The gauge and bars are driven by the slider: nothing here moves by itself,
like in Lumina, where they only show real scan and disk figures.
"""

from __future__ import annotations

import sys

from PyQt6.QtCore import Qt, QTimer
from PyQt6.QtGui import QIcon
from PyQt6.QtWidgets import (
    QApplication,
    QCheckBox,
    QComboBox,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QProgressBar,
    QPushButton,
    QSlider,
    QVBoxLayout,
    QWidget,
)


def build() -> QWidget:
    from app.ui import palette as pal
    from app.ui.glyphs import glyph
    from app.ui.titanium import (
        Led,
        RingGauge,
        SegmentedBar,
        SegmentedControl,
        Spinner,
        ToggleSwitch,
        keycap,
        led_icon,
        plate_qss,
    )

    root = QWidget()
    root.setWindowTitle(f"Lumina — Titanium ({'Graphite' if pal.IS_DARK else 'Aluminium'})")
    root.setObjectName("Bench")
    root.setStyleSheet(f"QWidget#Bench {{ background-color: {pal.BG}; }}")
    outer = QVBoxLayout(root)
    outer.setContentsMargins(24, 20, 24, 24)
    outer.setSpacing(14)

    title = QLabel(
        f"Composants Titanium · thème {'Graphite (sombre)' if pal.IS_DARK else 'Aluminium (clair)'}"
    )
    title.setStyleSheet(f"color: {pal.TEXT}; font-size: 18px; font-weight: 700;")
    outer.addWidget(title)

    grid = QGridLayout()
    grid.setSpacing(14)
    outer.addLayout(grid)

    def plate(name: str, caption: str) -> tuple[QFrame, QVBoxLayout]:
        f = QFrame()
        f.setObjectName("Plate")
        f.setStyleSheet(plate_qss("Plate"))
        lay = QVBoxLayout(f)
        lay.setContentsMargins(16, 12, 16, 14)
        lay.setSpacing(10)
        cap = QLabel(caption.upper())
        cap.setStyleSheet(
            f"color: {pal.MUTED}; font-size: 10px; font-weight: 700; letter-spacing: 1px;"
        )
        lay.addWidget(cap)
        return f, lay

    # Switches
    f, lay = plate("sw", "Interrupteurs")
    a = ToggleSwitch("Copier d'abord les photos et les vidéos")
    a.setChecked(True)
    b = ToggleSwitch("Afficher les fichiers système")
    c = ToggleSwitch("Option indisponible")
    c.setEnabled(False)
    for w in (a, b, c):
        lay.addWidget(w)
    lay.addStretch()
    grid.addWidget(f, 0, 0)

    # Keys
    f, lay = plate("keys", "Touches")
    row = QHBoxLayout()
    primary = QPushButton("  Récupérer")
    primary.setProperty("primary", True)
    primary.setIcon(QIcon(glyph("download", pal.ACCENT_ON, 16)))
    pause = QPushButton("  Pause")
    pause.setIcon(QIcon(glyph("pause", pal.TEXT, 16)))
    stop = QPushButton("Arrêter")
    stop.setProperty("danger", True)
    for w in (primary, pause, stop):
        row.addWidget(w)
    lay.addLayout(row)
    row2 = QHBoxLayout()
    flat = QPushButton("Ouvrir le dossier")
    flat.setProperty("flat", True)
    dis = QPushButton("Indisponible")
    dis.setEnabled(False)
    row2.addWidget(flat)
    row2.addWidget(dis)
    row2.addStretch()
    row2.addWidget(QLabel("Aide"))
    row2.addWidget(keycap("F1"))
    lay.addLayout(row2)
    lay.addStretch()
    grid.addWidget(f, 0, 1)

    # Gauge
    f, lay = plate("gauge", "Jauge graduée (valeur réelle)")
    gauge = RingGauge(168)
    gauge.set_caption("Analyse")
    unknown = RingGauge(110)
    unknown.set_value(None)
    unknown.set_caption("Inconnue")
    gl = QHBoxLayout()
    gl.addWidget(gauge)
    gl.addWidget(unknown, alignment=Qt.AlignmentFlag.AlignBottom)
    lay.addStretch()
    lay.addLayout(gl)
    lay.addStretch()
    grid.addWidget(f, 0, 2, 2, 1)

    # LEDs and segmented control
    f, lay = plate("leds", "Témoins et sélecteur")
    leds = QHBoxLayout()
    for state, text in (
        ("ok", "Prêt"),
        ("warn", "Pause"),
        ("err", "Erreur"),
        ("accent", "Analyse"),
        ("off", "Éteint"),
    ):
        leds.addWidget(Led(state, 14))
        lbl = QLabel(text)
        lbl.setStyleSheet(f"color: {pal.SUB}; font-size: 12px;")
        leds.addWidget(lbl)
        leds.addSpacing(6)
    leds.addStretch()
    lay.addLayout(leds)
    seg = SegmentedControl(["Rapide", "Approfondi"], 1)
    lay.addWidget(seg)
    tabs = QHBoxLayout()
    for i, t in enumerate(("Tous", "Images", "Vidéos", "Documents")):
        btn = QPushButton(t)
        btn.setCheckable(True)
        btn.setChecked(i == 1)
        btn.setIcon(led_icon())
        tabs.addWidget(btn)
    tabs.addStretch()
    lay.addLayout(tabs)
    grid.addWidget(f, 1, 0)

    # Bars, inputs
    f, lay = plate("bars", "Barres et champs")
    usage = SegmentedBar(0.42)
    full = SegmentedBar(0.94, pal.LED_ERR)
    prog = QProgressBar()
    prog.setRange(0, 100)
    lay.addWidget(usage)
    lay.addWidget(full)
    lay.addWidget(prog)
    edit = QLineEdit()
    edit.setPlaceholderText("Rechercher un fichier…")
    combo = QComboBox()
    combo.addItems(["Trier par nom", "Trier par taille", "Trier par type"])
    ir = QHBoxLayout()
    ir.addWidget(edit, 1)
    ir.addWidget(combo)
    lay.addLayout(ir)
    chk = QCheckBox("Je comprends les limites de la récupération")
    chk.setChecked(True)
    lay.addWidget(chk)
    spin_row = QHBoxLayout()
    spin_row.addWidget(Spinner(22))
    sl = QLabel("Recherche des disques…")
    sl.setStyleSheet(f"color: {pal.SUB};")
    spin_row.addWidget(sl)
    spin_row.addStretch()
    lay.addLayout(spin_row)
    grid.addWidget(f, 1, 1)

    # One slider drives every gauge: the bench never invents a value.
    drive = QHBoxLayout()
    dl = QLabel("Valeur de test")
    dl.setStyleSheet(f"color: {pal.SUB};")
    slider = QSlider(Qt.Orientation.Horizontal)
    slider.setRange(0, 100)
    pause_tg = ToggleSwitch("État pause")

    def apply(v: int) -> None:
        gauge.set_value(v)
        usage.set_fraction(v / 100)
        prog.setValue(v)

    slider.valueChanged.connect(apply)
    pause_tg.toggled.connect(lambda on: gauge.set_state("pause" if on else "run"))
    slider.setValue(63)
    drive.addWidget(dl)
    drive.addWidget(slider, 1)
    drive.addWidget(pause_tg)
    outer.addLayout(drive)
    root.resize(1180, 640)
    return root


def main(argv: list[str]) -> int:
    app = QApplication(argv)
    from app.ui.theme import apply_theme

    apply_theme(app)
    win = build()
    win.show()
    if "--shot" in argv:
        out = argv[argv.index("--shot") + 1]

        def shoot() -> None:
            win.grab().save(out)
            app.quit()

        QTimer.singleShot(300, shoot)
    return app.exec()


if __name__ == "__main__":
    sys.exit(main(sys.argv))
