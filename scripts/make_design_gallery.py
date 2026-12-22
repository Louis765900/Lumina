"""Build the offline "Titanium" design gallery: docs/design/titanium-gallery.html.

    python scripts/make_design_gallery.py

For each component picked during the design research the page shows:
1. the original (live, in a sandboxed iframe, from docs/design/references/,
   with its Uiverse author credit and the MIT licence);
2. a web version recoloured with Lumina's palette (live, written for Lumina);
3. the native Qt control actually used in Lumina, rendered in the light
   (Aluminium) and the dark (Graphite) theme.

No network access, no CDN, no script from outside: the page works offline.
Native renders are made offscreen with QT_QPA_PLATFORM=offscreen, one
process per theme (the theme is fixed when palette.py is imported).
"""

from __future__ import annotations

import html
import json
import os
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DESIGN = ROOT / "docs" / "design"
REFS = DESIGN / "references"
IMG = DESIGN / "img"
sys.path.insert(0, str(ROOT))

# ── Research table ────────────────────────────────────────────────────────────
# key: file in references/ (None: library or not retrievable)
# scores: aesthetic /10, ergonomics /10
COMPONENTS: list[dict] = [
    dict(
        key="JaydipPrajapati1910_spicy-kangaroo-63",
        name="spicy-kangaroo-63",
        author="JaydipPrajapati1910",
        kind="Interrupteur à témoins",
        url="https://uiverse.io/JaydipPrajapati1910/spicy-kangaroo-63",
        licence="MIT (Uiverse)",
        compat="CSS pur → redessiné en QPainter (ToggleSwitch)",
        place="Options : « Copier d'abord les photos », « Masquer les fichiers système », assistant",
        difficulty="Moyenne",
        aes=9,
        ergo=8,
        verdict="Intégré (référence prioritaire)",
        native="toggle",
        adapted="toggle",
    ),
    dict(
        key="njesenberger_brave-firefox-90",
        name="brave-firefox-90",
        author="njesenberger",
        kind="Levier mécanique",
        url="https://uiverse.io/njesenberger/brave-firefox-90",
        licence="MIT (Uiverse)",
        compat="CSS 3D → trop d'effets pour Qt, idée reprise (bouton graphite strié)",
        place="Bouton de l'interrupteur",
        difficulty="Élevée",
        aes=9,
        ergo=6,
        verdict="Inspiration (strie du bouton)",
        native="toggle",
    ),
    dict(
        key="njesenberger_thin-owl-11",
        name="thin-owl-11",
        author="njesenberger",
        kind="Touche 3D avec course",
        url="https://uiverse.io/njesenberger/thin-owl-11",
        licence="MIT (Uiverse)",
        compat="CSS → QSS (dégradé + bord inférieur = course, enfoncement au clic)",
        place="Tous les boutons, bouton orange principal",
        difficulty="Faible",
        aes=8,
        ergo=9,
        verdict="Intégré (principe de course)",
        native="keys",
        adapted="keys",
    ),
    dict(
        key="Praashoo7_average-swan-99",
        name="average-swan-99",
        author="Praashoo7",
        kind="Touches type console",
        url="https://uiverse.io/Praashoo7/average-swan-99",
        licence="MIT (Uiverse)",
        compat="CSS → QSS",
        place="Pause / Annuler du scan, choix du mode",
        difficulty="Faible",
        aes=9,
        ergo=8,
        verdict="Intégré (touches pause/arrêt, mode)",
        native="mode",
    ),
    dict(
        key="andrew-demchenk0_spicy-fish-10",
        name="spicy-fish-10",
        author="andrew-demchenk0",
        kind="Sélecteur à touches et LED",
        url="https://uiverse.io/andrew-demchenk0/spicy-fish-10",
        licence="MIT (Uiverse)",
        compat="CSS → QPainter (SegmentedControl) et QSS + icône LED (filtres)",
        place="Filtres des résultats, sélecteurs",
        difficulty="Moyenne",
        aes=8,
        ergo=9,
        verdict="Intégré",
        native="segmented",
        adapted="segmented",
    ),
    dict(
        key=None,
        name="Mantine SegmentedControl",
        author="Mantine",
        kind="Sélecteur segmenté (API)",
        url="https://mantine.dev/core/segmented-control/",
        licence="MIT",
        compat="React → API reprise (options, valeur, flèches du clavier)",
        place="SegmentedControl",
        difficulty="Faible",
        aes=7,
        ergo=9,
        verdict="Intégré (API et clavier)",
        native="segmented",
    ),
    dict(
        key="NlghtM4re_tasty-puma-74",
        name="tasty-puma-74",
        author="NlghtM4re",
        kind="Barre segmentée à LED",
        url="https://uiverse.io/NlghtM4re/tasty-puma-74",
        licence="MIT (Uiverse)",
        compat="Animation CSS → barre QPainter pilotée par la vraie valeur",
        place="Progression du scan, occupation des disques, intégrité",
        difficulty="Faible",
        aes=8,
        ergo=8,
        verdict="Intégré (sans animation fictive)",
        native="bars",
        adapted="bars",
    ),
    dict(
        key="Praashoo7_mean-dodo-99",
        name="mean-dodo-99",
        author="Praashoo7",
        kind="Voyants lumineux",
        url="https://uiverse.io/Praashoo7/mean-dodo-99",
        licence="MIT (Uiverse)",
        compat="CSS → QPainter (Led, paint_led)",
        place="Barre d'état, navigation, cartes disque, scan",
        difficulty="Faible",
        aes=8,
        ergo=8,
        verdict="Intégré",
        native="leds",
        adapted="leds",
    ),
    dict(
        key="Subaashbala_silly-sheep-7",
        name="silly-sheep-7",
        author="Subaashbala",
        kind="Cadran gradué",
        url="https://uiverse.io/Subaashbala/silly-sheep-7",
        licence="MIT (Uiverse)",
        compat="Graduations reprises dans RingGauge ; bouton rotatif non intégré (aucun réglage réel n'en a besoin)",
        place="Jauge du scan",
        difficulty="Moyenne",
        aes=8,
        ergo=6,
        verdict="Inspiration (graduations)",
        native="gauge",
        adapted="gauge",
    ),
    dict(
        key=None,
        name="Mantine RingProgress",
        author="Mantine",
        kind="Anneau de progression (API)",
        url="https://mantine.dev/core/ring-progress/",
        licence="MIT",
        compat="React/SVG → QPainter ; API reprise (valeur, épaisseur, libellé central)",
        place="RingGauge du scan",
        difficulty="Faible",
        aes=7,
        ergo=8,
        verdict="Intégré (API)",
        native="gauge",
    ),
    dict(
        key="david-mohseni_young-frog-89",
        name="young-frog-89",
        author="david-mohseni",
        kind="Horloge métal brossé",
        url="https://uiverse.io/david-mohseni/young-frog-89",
        licence="MIT (Uiverse)",
        compat="Dégradé conique → lunette de la jauge",
        place="Lunette titane de RingGauge",
        difficulty="Faible",
        aes=9,
        ergo=5,
        verdict="Inspiration (matière)",
        native="gauge",
    ),
    dict(
        key="vinodjangid07_lazy-cheetah-23",
        name="lazy-cheetah-23",
        author="vinodjangid07",
        kind="Bouton métal brossé",
        url="https://uiverse.io/vinodjangid07/lazy-cheetah-23",
        licence="MIT (Uiverse)",
        compat="Dégradés → lunette de jauge",
        place="Matière de la lunette",
        difficulty="Faible",
        aes=8,
        ergo=5,
        verdict="Inspiration (matière)",
        native="gauge",
    ),
    dict(
        key="vinodjangid07_lucky-mole-65",
        name="lucky-mole-65",
        author="vinodjangid07",
        kind="Interrupteur métal",
        url="https://uiverse.io/vinodjangid07/lucky-mole-65",
        licence="MIT (Uiverse)",
        compat="Idée de matière",
        place="—",
        difficulty="Faible",
        aes=7,
        ergo=6,
        verdict="Écarté (doublon de lazy-cheetah-23)",
    ),
    dict(
        key="cssbuttons-io_mean-dolphin-24",
        name="mean-dolphin-24",
        author="cssbuttons-io",
        kind="Bouton métal sur piste orange",
        url="https://uiverse.io/cssbuttons-io/mean-dolphin-24",
        licence="MIT (Uiverse)",
        compat="Idée reprise : la piste s'éclaire en orange derrière le bouton",
        place="ToggleSwitch (état actif)",
        difficulty="Faible",
        aes=8,
        ergo=7,
        verdict="Inspiration",
        native="toggle",
    ),
    dict(
        key="njesenberger_rude-stingray-22",
        name="rude-stingray-22",
        author="njesenberger",
        kind="Interrupteur touche",
        url="https://uiverse.io/njesenberger/rude-stingray-22",
        licence="MIT (Uiverse)",
        compat="CSS 3D",
        place="—",
        difficulty="Élevée",
        aes=8,
        ergo=6,
        verdict="Écarté (trop proche de brave-firefox-90)",
    ),
    dict(
        key="pipic1_slimy-parrot-86",
        name="slimy-parrot-86",
        author="pipic1",
        kind="Touche de clavier",
        url="https://uiverse.io/pipic1/slimy-parrot-86",
        licence="MIT (Uiverse)",
        compat="CSS → QSS (keycap)",
        place="Raccourci F1 de la visite guidée",
        difficulty="Faible",
        aes=8,
        ergo=8,
        verdict="Intégré",
        native="keycap",
        adapted="keycap",
    ),
    dict(
        key="SmookyDev_plastic-dragonfly-83",
        name="plastic-dragonfly-83",
        author="SmookyDev",
        kind="Infobulle",
        url="https://uiverse.io/SmookyDev/plastic-dragonfly-83",
        licence="MIT (Uiverse)",
        compat="CSS → QSS QToolTip (plaque sombre, repère orange)",
        place="Toutes les infobulles",
        difficulty="Faible",
        aes=7,
        ergo=8,
        verdict="Intégré (style)",
        native="tooltip",
        adapted="tooltip",
    ),
    dict(
        key="PriyanshuGupta28_sour-rat-57",
        name="sour-rat-57",
        author="PriyanshuGupta28",
        kind="Notification (toast)",
        url="https://uiverse.io/PriyanshuGupta28/sour-rat-57",
        licence="MIT (Uiverse)",
        compat="Possible en Qt, mais Lumina n'a pas de notification à afficher",
        place="—",
        difficulty="Moyenne",
        aes=7,
        ergo=7,
        verdict="Non intégré (aucune fonction réelle ne l'utilise)",
    ),
    dict(
        key="Praashoo7_lucky-hound-44",
        name="lucky-hound-44",
        author="Praashoo7",
        kind="Chargeur neumorphique",
        url="https://uiverse.io/Praashoo7/lucky-hound-44",
        licence="MIT (Uiverse)",
        compat="Remplacé par un Spinner QPainter à 12 barres (immobile si animations réduites)",
        place="Recherche des disques",
        difficulty="Faible",
        aes=7,
        ergo=7,
        verdict="Inspiration",
        native="spinner",
    ),
    dict(
        key="marcelodolza_fat-zebra-11",
        name="fat-zebra-11",
        author="marcelodolza",
        kind="Bouton neumorphique",
        url="https://uiverse.io/marcelodolza/fat-zebra-11",
        licence="MIT (Uiverse)",
        compat="Ombres douces → en Qt, seulement par QPainter (pas de box-shadow)",
        place="Touches secondaires (principe)",
        difficulty="Moyenne",
        aes=7,
        ergo=7,
        verdict="Inspiration (relief discret)",
        native="keys",
    ),
    dict(
        key="Yaya12085_lovely-firefox-94",
        name="lovely-firefox-94",
        author="Yaya12085",
        kind="Bouton rond matériel",
        url="https://uiverse.io/Yaya12085/lovely-firefox-94",
        licence="MIT (Uiverse)",
        compat="CSS",
        place="—",
        difficulty="Faible",
        aes=7,
        ergo=5,
        verdict="Écarté (pas d'usage réel)",
    ),
    dict(
        key="NlghtM4re_silent-husky-54",
        name="silent-husky-54",
        author="NlghtM4re",
        kind="Barre de chargement",
        url="https://uiverse.io/NlghtM4re/silent-husky-54",
        licence="MIT (Uiverse)",
        compat="Animation en boucle = progression fictive",
        place="—",
        difficulty="Faible",
        aes=6,
        ergo=4,
        verdict="Écarté (montre une progression qui n'existe pas)",
    ),
    dict(
        key="Galahhad_tame-moth-5",
        name="tame-moth-5",
        author="Galahhad",
        kind="Interrupteur dégradé",
        url="https://uiverse.io/Galahhad/tame-moth-5",
        licence="MIT (Uiverse)",
        compat="CSS",
        place="—",
        difficulty="Faible",
        aes=5,
        ergo=6,
        verdict="Écarté (dégradé rose-violet, demandé à éviter)",
    ),
    dict(
        key=None,
        name="shy-rat-62",
        author="KSAplay",
        kind="?",
        url="https://uiverse.io/KSAplay/shy-rat-62",
        licence="Non vérifiable",
        compat="Page et source introuvables (404 dans l'archive Uiverse)",
        place="—",
        difficulty="—",
        aes=0,
        ergo=0,
        verdict="Écarté (licence et contenu impossibles à vérifier)",
    ),
    dict(
        key=None,
        name="Radix Switch / Toggle Group",
        author="WorkOS",
        kind="Accessibilité (comportement)",
        url="https://www.radix-ui.com/primitives",
        licence="MIT",
        compat="React → principes repris : rôle, nom accessible, flèches, Espace",
        place="ToggleSwitch, SegmentedControl, navigation",
        difficulty="Faible",
        aes=0,
        ergo=9,
        verdict="Intégré (comportement clavier)",
    ),
    dict(
        key=None,
        name="shadcn/ui Kbd, Tooltip",
        author="shadcn",
        kind="Raccourci, infobulle",
        url="https://ui.shadcn.com/",
        licence="MIT",
        compat="React/Tailwind → idées de style",
        place="keycap(), QToolTip",
        difficulty="Faible",
        aes=7,
        ergo=8,
        verdict="Inspiration",
    ),
    dict(
        key=None,
        name="Motion — useReducedMotion",
        author="Motion",
        kind="Réduction des animations",
        url="https://motion.dev/",
        licence="MIT",
        compat="JS → principe repris dans system_prefs.reduced_motion()",
        place="Transitions, interrupteurs, voyants, visite guidée",
        difficulty="Faible",
        aes=0,
        ergo=9,
        verdict="Intégré (principe)",
    ),
    dict(
        key=None,
        name="DSEG7 Modern",
        author="Keshikan",
        kind="Police 7 segments",
        url="https://github.com/keshikan/DSEG",
        licence="SIL OFL 1.1 (nom réservé « DSEG »)",
        compat="TTF embarqué (22 Ko), chargé par QFontDatabase",
        place="Chiffre de la jauge",
        difficulty="Faible",
        aes=9,
        ergo=7,
        verdict="Intégré (licence jointe)",
        native="gauge",
    ),
    dict(
        key=None,
        name="PyQt-Fluent-Widgets",
        author="zhiyiYo",
        kind="Bibliothèque Qt",
        url="https://github.com/zhiyiYo/PyQt-Fluent-Widgets",
        licence="GPL-3.0 + version Pro payante",
        compat="Compatible PyQt6, mais style Fluent et offre payante",
        place="—",
        difficulty="—",
        aes=6,
        ergo=8,
        verdict="Écarté (offre premium, style générique)",
    ),
]

# ── Web versions recoloured for Lumina (written for this gallery) ─────────────
_ADAPTED_CSS = """
:root{--bg:#E4E4E1;--plate:#F4F4F2;--plate2:#ECECE9;--well:#D6D6D2;--line:#CFCFCB;--ti:#B8B8B5;
--text:#111113;--sub:#48484C;--or:#FF6A00;--or2:#FF852E;--edge:#B84C00;--ok:#32D074;--err:#FF453A;--warn:#FFB020;
--btop:#FBFBFA;--bbot:#E4E4E1;--bedge:#ADADAA;--bshadow:#8E8E8B}
@media (prefers-color-scheme: dark){:root{--bg:#18181A;--plate:#252527;--plate2:#212123;--well:#121214;--line:#343437;
--ti:#48484C;--text:#EDEDEA;--sub:#ABABA7;--edge:#A84300;--btop:#38383B;--bbot:#2A2A2D;--bedge:#121214;--bshadow:#060607}}
html,body{margin:0;height:100%;background:var(--bg);color:var(--text);font:14px system-ui,'Segoe UI',sans-serif}
body{display:flex;align-items:center;justify-content:center;gap:14px;flex-wrap:wrap}
@media (prefers-reduced-motion: reduce){*{transition:none!important;animation:none!important}}
"""

ADAPTED: dict[str, str] = {
    "toggle": """
<label class="sw"><input type="checkbox" checked><span class="track"><span class="knob"></span></span><span class="led"></span> Copier d'abord les photos</label>
<style>
.sw{display:inline-flex;align-items:center;gap:8px;cursor:pointer;user-select:none}
.sw input{position:absolute;opacity:0}
.track{position:relative;width:50px;height:26px;border-radius:13px;background:var(--well);border:1px solid var(--bedge);
box-shadow:inset 0 3px 5px rgba(0,0,0,.35)}
.knob{position:absolute;top:2px;left:2px;width:30px;height:20px;border-radius:10px;border:1px solid #151516;
background:linear-gradient(#525255,#2A2A2C);transition:left .15s ease-out;
background-image:repeating-linear-gradient(90deg,transparent 0 11px,rgba(0,0,0,.6) 11px 12px,rgba(255,255,255,.12) 12px 13px,transparent 13px 14px),linear-gradient(#525255,#2A2A2C)}
.sw input:checked + .track{background:linear-gradient(90deg,var(--or),var(--or2))}
.sw input:checked + .track .knob{left:16px}
.led{width:9px;height:9px;border-radius:50%;background:radial-gradient(circle at 35% 30%,#bbb,#555);box-shadow:0 0 0 1.5px rgba(0,0,0,.5)}
.sw input:checked ~ .led{background:radial-gradient(circle at 35% 30%,#d6ffe6,var(--ok) 45%,#1a7a44);box-shadow:0 0 0 1.5px rgba(0,0,0,.5),0 0 8px var(--ok)}
.sw input:focus-visible + .track{outline:2px solid var(--or);outline-offset:2px}
</style>""",
    "keys": """
<button class="k p">Récupérer</button><button class="k">Pause</button><button class="k" disabled>Indisponible</button>
<style>
.k{font:600 13px system-ui,sans-serif;padding:7px 16px 6px;border-radius:4px;color:var(--text);cursor:pointer;
background:linear-gradient(var(--btop),var(--bbot));border:1px solid var(--bedge);border-bottom:3px solid var(--bshadow)}
.k:active{border-bottom-width:1px;transform:translateY(2px);background:linear-gradient(var(--bbot),var(--btop))}
.k.p{background:linear-gradient(var(--or2),var(--or));border-color:var(--edge);color:#111113;font-weight:700}
.k:focus-visible{outline:2px solid var(--or);outline-offset:2px}.k:disabled{opacity:.45;cursor:default}
</style>""",
    "segmented": """
<div class="seg" role="radiogroup"><label><input type="radio" name="m"><span>Rapide</span></label><label><input type="radio" name="m" checked><span>Approfondi</span></label></div>
<style>
.seg{display:inline-flex;padding:3px;border-radius:5px;background:var(--well);border:1px solid var(--bedge);box-shadow:inset 0 2px 4px rgba(0,0,0,.3)}
.seg input{position:absolute;opacity:0}.seg span{display:flex;align-items:center;gap:7px;padding:7px 18px;border-radius:4px;color:var(--sub);cursor:pointer}
.seg span::before{content:"";width:8px;height:8px;border-radius:50%;background:radial-gradient(circle at 35% 30%,#aaa,#555)}
.seg input:checked + span{background:linear-gradient(var(--btop),var(--bbot));border:1px solid var(--bshadow);color:var(--text);font-weight:700}
.seg input:checked + span::before{background:radial-gradient(circle at 35% 30%,#ffd9bd,var(--or) 50%,#9a3e00);box-shadow:0 0 6px var(--or)}
.seg input:focus-visible + span{outline:2px solid var(--or)}
</style>""",
    "bars": """
<div style="width:280px"><input id="r" type="range" min="0" max="100" value="63" aria-label="Valeur de test" style="width:100%;accent-color:#FF6A00"><div class="bar" id="b"></div></div>
<style>.bar{display:flex;gap:2px;height:9px;margin-top:8px}.bar i{flex:1;border-radius:1px;background:var(--line)}
.bar i.on{background:linear-gradient(var(--or2),var(--or))}</style>
<script>const b=document.getElementById('b'),r=document.getElementById('r');for(let i=0;i<40;i++)b.appendChild(document.createElement('i'));
function u(){[...b.children].forEach((e,i)=>e.className=i<Math.round(r.value/100*40)?'on':'')}r.oninput=u;u()</script>""",
    "leds": """
<span class="l ok"></span>Prêt <span class="l warn"></span>Pause <span class="l err"></span>Erreur <span class="l or"></span>Analyse <span class="l"></span>Éteint
<style>.l{display:inline-block;width:11px;height:11px;border-radius:50%;margin:0 4px 0 10px;vertical-align:-1px;
background:radial-gradient(circle at 35% 30%,#bbb,#555);box-shadow:0 0 0 1.5px rgba(0,0,0,.45)}
.ok{background:radial-gradient(circle at 35% 30%,#d6ffe6,var(--ok) 45%,#1a7a44);box-shadow:0 0 0 1.5px rgba(0,0,0,.45),0 0 8px var(--ok)}
.warn{background:radial-gradient(circle at 35% 30%,#fff1cc,var(--warn) 45%,#9a6600);box-shadow:0 0 0 1.5px rgba(0,0,0,.45),0 0 8px var(--warn)}
.err{background:radial-gradient(circle at 35% 30%,#ffd6d3,var(--err) 45%,#9a1f18);box-shadow:0 0 0 1.5px rgba(0,0,0,.45),0 0 8px var(--err)}
.or{background:radial-gradient(circle at 35% 30%,#ffd9bd,var(--or) 45%,#9a3e00);box-shadow:0 0 0 1.5px rgba(0,0,0,.45),0 0 8px var(--or)}</style>""",
    "gauge": """
<div><svg id="g" width="150" height="150" viewBox="0 0 150 150" role="img" aria-label="Progression"></svg>
<input id="r" type="range" min="0" max="100" value="63" aria-label="Valeur de test" style="width:150px;accent-color:#FF6A00"></div>
<script>const g=document.getElementById('g'),r=document.getElementById('r');
function d(){const v=+r.value;let s='<defs><radialGradient id="f" cx="50%" cy="30%"><stop offset="0" stop-color="var(--plate)"/><stop offset="1" stop-color="var(--plate2)"/></radialGradient></defs>';
s+='<circle cx="75" cy="75" r="73" fill="var(--ti)"/><circle cx="75" cy="75" r="65" fill="url(#f)" stroke="rgba(0,0,0,.2)"/>';
for(let i=0;i<=50;i++){const a=(225-270*i/50)*Math.PI/180,M=i%5==0,o=60,n=o-(M?12:7),on=v>0&&i/50*100<=v;
s+=`<line x1="${75+Math.cos(a)*n}" y1="${75-Math.sin(a)*n}" x2="${75+Math.cos(a)*o}" y2="${75-Math.sin(a)*o}" stroke="${on?'#FF6A00':'var(--ti)'}" stroke-width="${M?2.6:1.6}" stroke-linecap="round"/>`}
s+=`<text x="75" y="84" text-anchor="middle" font-size="30" font-weight="700" fill="var(--text)" font-family="monospace">${v}</text><text x="75" y="104" text-anchor="middle" font-size="9" font-weight="700" fill="#B34700" letter-spacing="1">ANALYSE</text>`;g.innerHTML=s}
r.oninput=d;d()</script>""",
    "keycap": """
Visite guidée <kbd>F1</kbd> · Rechercher <kbd>Ctrl</kbd> + <kbd>F</kbd>
<style>kbd{font:700 11px system-ui,sans-serif;padding:1px 6px;border-radius:3px;color:var(--sub);
background:linear-gradient(var(--btop),var(--bbot));border:1px solid var(--bshadow);border-bottom-width:2px}</style>""",
    "tooltip": """
<span class="tt" tabindex="0">Survolez-moi<span class="tip">Revoir la visite de Lumina avec Lumi (F1)</span></span>
<style>.tt{position:relative;border-bottom:1px dashed var(--sub);cursor:help}.tip{position:absolute;left:0;top:140%;white-space:nowrap;
background:#242426;color:#F2F2EF;border-left:3px solid var(--or);padding:6px 9px;font-size:12px;opacity:0;transition:opacity .12s;pointer-events:none}
.tt:hover .tip,.tt:focus .tip{opacity:1}@media (prefers-color-scheme: dark){.tip{background:#F0F0ED;color:#111113}}</style>""",
}


# ── Native renders ────────────────────────────────────────────────────────────


def render_native(theme: str) -> list[str]:
    """Grab each native control (runs in a child process with LUMINA_THEME)."""
    from PyQt6.QtCore import Qt
    from PyQt6.QtWidgets import QApplication, QHBoxLayout, QLabel, QPushButton, QVBoxLayout, QWidget

    app = QApplication.instance() or QApplication(sys.argv)
    from app.ui.theme import apply_theme

    apply_theme(app)
    from app.ui import palette as pal
    from app.ui.main_window import _ModeCard
    from app.ui.titanium import (
        Led,
        RingGauge,
        SegmentedBar,
        SegmentedControl,
        Spinner,
        ToggleSwitch,
        keycap,
    )

    def frame(*widgets, vertical=False, w=None) -> QWidget:
        box = QWidget()
        box.setObjectName("Shot")
        box.setStyleSheet(f"QWidget#Shot {{ background-color: {pal.BG}; }}")
        lay = (QVBoxLayout if vertical else QHBoxLayout)(box)
        lay.setContentsMargins(18, 16, 18, 16)
        lay.setSpacing(12)
        for wd in widgets:
            if isinstance(wd, tuple):
                lay.addWidget(*wd)
            else:
                lay.addWidget(wd)
        if w:
            box.setFixedWidth(w)
        return box

    def text(t: str) -> QLabel:
        lbl = QLabel(t)
        lbl.setStyleSheet(f"color: {pal.SUB}; font-size: 12px;")
        return lbl

    shots: dict[str, QWidget] = {}
    on = ToggleSwitch("Activé")
    on.setChecked(True)
    off = ToggleSwitch("Désactivé")
    shots["toggle"] = frame(on, off, vertical=True)

    p = QPushButton("Récupérer")
    p.setProperty("primary", True)
    n = QPushButton("Pause")
    d = QPushButton("Indisponible")
    d.setEnabled(False)
    shots["keys"] = frame(p, n, d)

    shots["segmented"] = frame(SegmentedControl(["Rapide", "Approfondi"], 1), w=320)

    b1, b2, b3 = (
        SegmentedBar(0.63),
        SegmentedBar(0.82, pal.LED_WARN),
        SegmentedBar(0.94, pal.LED_ERR),
    )
    shots["bars"] = frame(b1, b2, b3, vertical=True, w=320)

    row = []
    for state, label in (
        ("ok", "Prêt"),
        ("warn", "Pause"),
        ("err", "Erreur"),
        ("accent", "Analyse"),
        ("off", "Éteint"),
    ):
        row += [Led(state, 13), text(label)]
    shots["leds"] = frame(*row)

    g1 = RingGauge(150)
    g1.set_value(63)
    g1.set_caption("Analyse")
    g2 = RingGauge(150)
    g2.set_value(41)
    g2.set_state("pause")
    g2.set_caption("En pause")
    g3 = RingGauge(110)
    g3.set_value(None)
    g3.set_caption("Inconnue")
    shots["gauge"] = frame(g1, g2, (g3, 0, Qt.AlignmentFlag.AlignBottom))

    shots["keycap"] = frame(
        text("Visite guidée"), keycap("F1"), text("Graphite"), keycap("F1", dark=True)
    )
    tip = QLabel("Revoir la visite de Lumina avec Lumi (F1)")
    tip.setStyleSheet(
        f"background-color: {pal.TOOLTIP_BG}; color: {pal.TOOLTIP_TEXT};"
        f" border-left: 3px solid {pal.ACCENT}; padding: 6px 9px; font-size: 12px;"
    )
    shots["tooltip"] = frame(tip)
    m1 = _ModeCard("search", "Scan rapide", "Noms et dossiers d'origine.")
    m2 = _ModeCard(
        "disk", "Scan complet", "Tout le disque, secteur par secteur.", badge="Recommandé"
    )
    m2.setChecked(True)
    shots["mode"] = frame(m1, m2, w=560)
    spin = Spinner(30)
    shots["spinner"] = frame(spin, text("Recherche des disques…"))

    IMG.mkdir(parents=True, exist_ok=True)
    written = []
    for name, widget in shots.items():
        widget.show()
        widget.adjustSize()
        app.processEvents()
        path = IMG / f"{theme}_{name}.png"
        widget.grab().save(str(path))
        written.append(path.name)
        widget.hide()
    return written


# ── Page ──────────────────────────────────────────────────────────────────────


def _srcdoc(body: str, css: str = "") -> str:
    doc = (
        "<!DOCTYPE html><html><head><meta charset='utf-8'>"
        "<meta http-equiv='Content-Security-Policy' content=\"default-src 'none'; "
        "style-src 'unsafe-inline'; script-src 'unsafe-inline'; img-src data:\">"
        f"<style>{css}</style></head><body>{body}</body></html>"
    )
    return html.escape(doc, quote=True)


_ORIG_CSS = (
    "html,body{margin:0;height:100%;background:#d9d9d6;font:14px system-ui,sans-serif}"
    "body{display:flex;align-items:center;justify-content:center;overflow:hidden}"
)


def build_page() -> str:
    cards = []
    rows = []
    for c in COMPONENTS:
        ref = REFS / f"{c['key']}.html" if c["key"] else None
        if ref and ref.exists():
            preview = f"<iframe sandbox='allow-scripts' title='Original {html.escape(c['name'])}' srcdoc=\"{_srcdoc(ref.read_text(encoding='utf-8'), _ORIG_CSS)}\"></iframe>"
            table_preview = f"<a href='#c-{c['name']}'>voir</a>"
        else:
            preview = "<div class='none'>Bibliothèque ou source non disponible ici : lien ci-contre.</div>"
            table_preview = "—"
        adapted = ""
        if c.get("adapted"):
            adapted = (
                "<figure><figcaption>Adapté aux couleurs de Lumina (web)</figcaption>"
                f"<iframe sandbox='allow-scripts' title='Adaptation {html.escape(c['name'])}' "
                f'srcdoc="{_srcdoc(ADAPTED[c["adapted"]], _ADAPTED_CSS)}"></iframe></figure>'
            )
        native = ""
        if c.get("native"):
            native = (
                "<figure><figcaption>Dans Lumina (Qt natif) — clair / sombre</figcaption>"
                f"<div class='shots'><img src='img/light_{c['native']}.png' alt='Rendu clair'>"
                f"<img src='img/dark_{c['native']}.png' alt='Rendu sombre'></div></figure>"
            )
        credit = (
            f"Original : <b>{html.escape(c['name'])}</b> par {html.escape(c['author'])} — "
            f"licence {html.escape(c['licence'])}"
        )
        if c["key"] and ref and ref.exists():
            credit += f" · source : <code>references/{c['key']}.html</code>"
        status = (
            "ok"
            if c["verdict"].startswith("Intégré")
            else ("insp" if c["verdict"].startswith("Inspiration") else "no")
        )
        cards.append(
            f"<section class='card {status}' id='c-{html.escape(c['name'])}'>"
            f"<header><h3>{html.escape(c['name'])}</h3><span class='tag'>{html.escape(c['kind'])}</span>"
            f"<span class='verdict'>{html.escape(c['verdict'])}</span></header>"
            f"<div class='cols'><figure><figcaption>Avant : original</figcaption>{preview}</figure>{adapted}{native}</div>"
            f"<p class='credit'>{credit} · <a href='{html.escape(c['url'])}' rel='noreferrer'>lien direct</a></p>"
            f"</section>"
        )
        score = lambda v: "—" if not v else f"{v}/10"  # noqa: E731
        rows.append(
            "<tr>"
            f"<td><b>{html.escape(c['name'])}</b><br><small>{html.escape(c['author'])}</small></td>"
            f"<td><a href='{html.escape(c['url'])}' rel='noreferrer'>{html.escape(c['url'].split('//')[1])}</a></td>"
            f"<td>{table_preview}</td><td>{html.escape(c['licence'])}</td><td>{html.escape(c['compat'])}</td>"
            f"<td>{html.escape(c['place'])}</td><td>{html.escape(c['difficulty'])}</td>"
            f"<td>{score(c['aes'])}</td><td>{score(c['ergo'])}</td><td class='{status}'>{html.escape(c['verdict'])}</td>"
            "</tr>"
        )
    screens = []
    for name, label in APP_SCREENS:
        if not (DESIGN / "before" / f"{name}.png").exists():
            continue
        screens.append(
            f"<section class='card'><header><h3>{html.escape(label)}</h3></header><div class='cols app'>"
            f"<figure><figcaption>Avant (v2.0.0)</figcaption><img src='before/{name}.png' alt='Avant : {html.escape(label)}'></figure>"
            f"<figure><figcaption>Après — Aluminium (clair)</figcaption><img src='../screenshots/{name}.png' alt='Après, clair : {html.escape(label)}'></figure>"
            f"<figure><figcaption>Après — Graphite (sombre)</figcaption><img src='../screenshots/dark/{name}.png' alt='Après, sombre : {html.escape(label)}'></figure>"
            "</div></section>"
        )
    data = json.dumps({"components": len(COMPONENTS)})
    return PAGE.format(
        cards="\n".join(cards), rows="\n".join(rows), screens="\n".join(screens), data=data
    )


APP_SCREENS = [
    ("home", "Accueil"),
    ("scan", "Scan en cours"),
    ("results", "Résultats"),
    ("scan_mode", "Choix du scan"),
    ("imaging", "Image disque"),
    ("tour", "Visite guidée avec Lumi"),
]


PAGE = """<!DOCTYPE html>
<html lang="fr"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Lumina — galerie Titanium</title>
<style>
:root{{--bg:#E4E4E1;--plate:#F4F4F2;--line:#CFCFCB;--text:#111113;--sub:#48484C;--or:#FF6A00;--ortext:#B34700;--side:#242426}}
@media (prefers-color-scheme: dark){{:root{{--bg:#18181A;--plate:#252527;--line:#343437;--text:#EDEDEA;--sub:#ABABA7;--ortext:#FF8F3F;--side:#111113}}}}
*{{box-sizing:border-box}}body{{margin:0;background:var(--bg);color:var(--text);font:14px/1.45 system-ui,'Segoe UI',sans-serif}}
.top{{background:var(--side);color:#EDEDEA;padding:22px 32px;border-bottom:3px solid var(--or)}}
.top h1{{margin:0;font-size:22px}}.top p{{margin:4px 0 0;color:#A8A8A4}}
main{{padding:22px 32px;max-width:1400px}}
h2{{font-size:17px;border-left:3px solid var(--or);padding-left:8px;margin:26px 0 12px}}
.legend span{{display:inline-block;margin-right:16px}}.legend i{{display:inline-block;width:10px;height:10px;border-radius:50%;margin-right:5px}}
.card{{background:var(--plate);border:1px solid var(--line);border-radius:4px;padding:14px 16px;margin:0 0 14px}}
.card header{{display:flex;gap:10px;align-items:baseline;flex-wrap:wrap}}.card h3{{margin:0;font-size:15px}}
.tag{{color:var(--sub);font-size:12px}}.verdict{{margin-left:auto;font-size:12px;font-weight:700}}
.card.ok .verdict,td.ok{{color:#18794A}}.card.insp .verdict,td.insp{{color:var(--ortext)}}.card.no .verdict,td.no{{color:var(--sub)}}
@media (prefers-color-scheme: dark){{.card.ok .verdict,td.ok{{color:#4ADE8A}}}}
.cols{{display:flex;gap:14px;flex-wrap:wrap;margin-top:10px}}figure{{margin:0}}figcaption{{font-size:11px;font-weight:700;color:var(--sub);text-transform:uppercase;letter-spacing:.6px;margin-bottom:5px}}
iframe{{width:360px;height:220px;border:1px solid var(--line);border-radius:3px;background:#d9d9d6}}
.shots{{display:flex;flex-direction:column;gap:6px}}.shots img{{display:block;max-width:560px;border:1px solid var(--line);border-radius:3px}}
.cols.app figure{{flex:1 1 0;min-width:300px}}.cols.app img{{width:100%;border:1px solid var(--line);border-radius:3px}}
.none{{width:360px;height:220px;display:flex;align-items:center;justify-content:center;text-align:center;padding:20px;border:1px dashed var(--line);color:var(--sub)}}
.credit{{font-size:12px;color:var(--sub);margin:10px 0 0}}a{{color:var(--ortext)}}
table{{border-collapse:collapse;width:100%;background:var(--plate);font-size:12.5px}}th,td{{border:1px solid var(--line);padding:6px 8px;vertical-align:top;text-align:left}}
th{{position:sticky;top:0;background:var(--side);color:#EDEDEA;font-size:11px;text-transform:uppercase;letter-spacing:.5px}}
.note{{background:var(--plate);border:1px solid var(--line);border-left:4px solid var(--or);padding:10px 14px;border-radius:3px}}
@media (prefers-reduced-motion: reduce){{*{{transition:none!important;animation:none!important}}}}
</style></head><body>
<div class="top"><h1>Lumina — galerie de composants « Titanium »</h1>
<p>Avant / après : les originaux trouvés pendant la recherche, leur version aux couleurs de Lumina, et le composant Qt réellement utilisé dans l'application. Page hors connexion, sans CDN ni traceur.</p></div>
<main>
<p class="note">Les originaux sont des extraits HTML/CSS sous licence MIT (© 2023 Uiverse.io et leurs auteurs, texte complet dans <code>references/LICENSE-uiverse.txt</code>). Lumina n'embarque aucun de ces fichiers : les contrôles de l'application sont redessinés en Qt (<code>app/ui/titanium.py</code>) d'après leurs principes. Les jauges de démonstration sont pilotées par un curseur : dans Lumina, elles n'affichent que les valeurs réelles du scan et des disques.</p>
<p class="legend"><span><i style="background:#32D074"></i>Intégré</span><span><i style="background:#FF6A00"></i>Inspiration</span><span><i style="background:#8D8D8A"></i>Écarté</span></p>
<h2>Tableau comparatif</h2>
<div style="overflow:auto;max-height:640px"><table>
<thead><tr><th>Nom</th><th>Lien direct</th><th>Aperçu</th><th>Licence</th><th>Compatibilité technique</th><th>Place dans Lumina</th><th>Difficulté</th><th>Esthétique</th><th>Ergonomie</th><th>Recommandation</th></tr></thead>
<tbody>{rows}</tbody></table></div>
<h2>L'application avant / après</h2>
<p>Captures faites par <code>scripts/make_screenshots.py</code> sur le disque de démonstration (vrai scan, vraie progression).</p>
{screens}
<h2>Composants : original, adaptation, version Qt</h2>
{cards}
</main>
<script type="application/json" id="meta">{data}</script>
</body></html>
"""


def main(argv: list[str]) -> int:
    if len(argv) > 2 and argv[1] == "--render":
        render_native(argv[2])
        return 0
    env = dict(os.environ, QT_QPA_PLATFORM="offscreen", LUMINA_REDUCE_MOTION="1")
    for theme in ("light", "dark"):
        env["LUMINA_THEME"] = theme
        subprocess.run([sys.executable, __file__, "--render", theme], env=env, check=True, cwd=ROOT)
    out = DESIGN / "titanium-gallery.html"
    out.write_text(build_page(), encoding="utf-8")
    print(f"Gallery written: {out.relative_to(ROOT)} ({len(COMPONENTS)} references)")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
