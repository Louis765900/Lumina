# Mentions de tiers / Third-party notices

Lumina est distribué sous GPL-3.0 (voir `LICENSE`). Les éléments ci-dessous
viennent d'autres auteurs ou ont inspiré l'interface « Titanium ».

## Embarqués dans l'application

### DSEG7 Modern (police à 7 segments)

- Fichiers : `app/ui/assets/fonts/DSEG7Modern-Bold.ttf`, `DSEG7Modern-Regular.ttf`
- Auteur : Keshikan — https://github.com/keshikan/DSEG (paquet npm `dseg` 0.46.0)
- Licence : SIL Open Font License 1.1, texte complet dans
  `app/ui/assets/fonts/DSEG-LICENSE.txt`. Nom de police réservé : « DSEG ».
  Les fichiers sont redistribués tels quels, sans modification ni renommage.
- Utilisation : chiffre de la jauge graduée de l'écran d'analyse.

## Sources d'inspiration (aucun code embarqué dans l'application)

Les contrôles de Lumina (`app/ui/titanium.py`, `app/ui/styles.qss`) sont
redessinés en Qt d'après les principes visuels de ces composants. Les extraits
originaux sont conservés, avec leur mention d'auteur, dans
`docs/design/references/` pour la galerie de comparaison
`docs/design/titanium-gallery.html`.

### Uiverse.io (MIT)

Copyright (c) 2023 Uiverse.io et les auteurs cités. Licence MIT, texte complet
dans `docs/design/references/LICENSE-uiverse.txt`.

| Composant | Auteur | Repris dans Lumina |
|---|---|---|
| spicy-kangaroo-63 | JaydipPrajapati1910 | Interrupteur à témoins (`ToggleSwitch`) |
| brave-firefox-90 | njesenberger | Bouton strié de l'interrupteur |
| thin-owl-11 | njesenberger | Touches avec course (QSS des boutons) |
| average-swan-99 | Praashoo7 | Touches pause / arrêt, choix du mode |
| spicy-fish-10 | andrew-demchenk0 | `SegmentedControl`, filtres à témoins |
| tasty-puma-74 | NlghtM4re | `SegmentedBar` (progression, occupation) |
| mean-dodo-99 | Praashoo7 | Voyants (`Led`) |
| silly-sheep-7 | Subaashbala | Graduations de `RingGauge` |
| young-frog-89 | david-mohseni | Lunette métal de la jauge |
| lazy-cheetah-23 | vinodjangid07 | Matière de la lunette |
| mean-dolphin-24 | cssbuttons-io | Piste orange de l'interrupteur |
| slimy-parrot-86 | pipic1 | Touche de raccourci (`keycap`) |
| plastic-dragonfly-83 | SmookyDev | Infobulles |
| lucky-hound-44 | Praashoo7 | Indicateur de recherche (`Spinner`) |
| fat-zebra-11 | marcelodolza | Relief des touches secondaires |

### Bibliothèques (MIT), principes et API repris

- Mantine — RingProgress, SegmentedControl — © 2021 Vitaly Rtishchev — https://mantine.dev
- Radix Primitives — comportement clavier et accessibilité — © 2022 WorkOS — https://www.radix-ui.com
- shadcn/ui — Kbd, Tooltip — © 2023 shadcn — https://ui.shadcn.com
- Motion — réduction des animations (`useReducedMotion`) — © 2024 Motion B.V. — https://motion.dev
