# Design « Titanium »

Ouvrir `titanium-gallery.html` dans un navigateur : la page fonctionne hors
connexion, sans CDN ni traceur.

- **Tableau comparatif** des références étudiées : lien, licence, compatibilité
  avec Qt, place dans Lumina, difficulté, notes esthétique / ergonomie, décision.
- **L'application avant / après** : `before/` (v2.0.0) face aux captures
  actuelles, en clair et en sombre.
- **Composants** : l'original (iframe isolée), une version web aux couleurs de
  Lumina, et le contrôle Qt réellement utilisé (`img/`), en clair et en sombre.

`references/` contient les extraits originaux d'Uiverse.io, chacun avec sa ligne
d'auteur, et la licence MIT (`LICENSE-uiverse.txt`). Ils ne sont pas embarqués
dans l'application : les contrôles de Lumina sont redessinés en Qt dans
`app/ui/titanium.py`.

Regénérer la page et les rendus Qt :

```bash
python scripts/make_design_gallery.py
```

Banc d'essai natif des contrôles :

```bash
python -m app.ui.titanium_gallery
```
