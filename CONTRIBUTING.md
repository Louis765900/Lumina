# Contribuer à Lumina

Merci de vouloir aider. Lumina sert à récupérer des fichiers auxquels les gens
tiennent : la règle numéro un est de ne jamais écrire sur le disque qu'on analyse,
et de ne jamais afficher un fichier qui n'a pas été vraiment lu sur le disque.

## Signaler un bug

Ouvrez une [issue](https://github.com/Louis765900/Lumina/issues/new/choose) avec :

- la version de Lumina et de Windows ;
- le type de support (disque dur, SSD, clé USB, carte SD, image disque), sa taille
  et son système de fichiers si vous le connaissez ;
- ce que vous avez fait, ce que vous attendiez, ce qui s'est passé ;
- le fichier `logs/lumina.log` (à côté de `Lumina.exe`), si possible.

N'envoyez jamais d'image disque ni de fichiers personnels dans une issue publique.

## Préparer l'environnement

```powershell
git clone https://github.com/Louis765900/Lumina.git
cd Lumina
pip install -r requirements.txt
pip install -e ".[dev]"
```

Le moteur natif est facultatif. Pour le construire, il faut Rust :

```powershell
cd native/lumina_scan
cargo build --release
```

## Avant d'ouvrir une pull request

```powershell
ruff check .
pytest
```

- Ajoutez un test pour chaque bug corrigé et chaque format ou système de fichiers
  ajouté. Les tests construisent leurs propres images disque en Python (voir
  `tests/test_fat_disk_image.py`) : pas besoin de vrai disque.
- Un nouveau format se fait par un module dans `app/plugins/carvers/`. Il doit
  vérifier la structure du fichier (pas seulement sa signature) et calculer sa
  taille exacte quand c'est possible. `tests/test_noise_filtering.py` vérifie
  qu'il ne produit pas de faux fichiers sur des données aléatoires.
- Le code n'écrit jamais sur la source. Les lectures brutes sous Windows doivent
  être alignées sur 512 octets.
- L'interface est en français. Les messages de commit sont en anglais, à
  l'impératif, avec une première ligne courte.
- Les données de démonstration ne doivent jamais apparaître dans le parcours
  normal : elles restent derrière `LUMINA_ENABLE_DEMO=1`.

## Captures d'écran et animations du README

Elles sont produites par la vraie application, sans écran :

```bash
QT_QPA_PLATFORM=offscreen python scripts/make_screenshots.py
```

Relancez ce script quand l'interface change, et committez `docs/screenshots/` et
`docs/gifs/`.
