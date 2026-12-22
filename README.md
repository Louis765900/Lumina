<p align="center">
  <img src="docs/assets/banner.png" alt="Lumina — Gratuit jusqu’au dernier fichier." width="100%">
</p>

<p align="center">
  <a href="https://github.com/Louis765900/Lumina/actions/workflows/build.yml"><img src="https://github.com/Louis765900/Lumina/actions/workflows/build.yml/badge.svg" alt="Fabrication et tests"></a>
  <a href="https://github.com/Louis765900/Lumina/releases"><img src="https://img.shields.io/github/v/release/Louis765900/Lumina?label=version&color=066BE2" alt="Version"></a>
  <a href="https://github.com/Louis765900/Lumina/releases"><img src="https://img.shields.io/github/downloads/Louis765900/Lumina/total?color=066BE2&label=t%C3%A9l%C3%A9chargements" alt="Téléchargements"></a>
  <a href="LICENSE"><img src="https://img.shields.io/github/license/Louis765900/Lumina?color=FF962B" alt="Licence"></a>
  <br>
  <img src="https://img.shields.io/badge/Windows-10%20%7C%2011-0078D4?logo=windows&logoColor=white" alt="Windows 10 | 11">
  <img src="https://img.shields.io/badge/Linux-.deb%20%7C%20AppImage-E95420?logo=linux&logoColor=white" alt="Linux : .deb et AppImage">
  <img src="https://img.shields.io/badge/Python-3.11%2B-3776AB?logo=python&logoColor=white" alt="Python 3.11+">
  <img src="https://img.shields.io/badge/moteur-Rust-B7410E?logo=rust&logoColor=white" alt="Moteur Rust">
  <img src="https://img.shields.io/badge/tests-650%2B-34C759" alt="Plus de 650 tests">
  <a href="https://github.com/Louis765900/Lumina/commits/main"><img src="https://img.shields.io/github/last-commit/Louis765900/Lumina?color=64748B&label=dernier%20commit" alt="Dernier commit"></a>
</p>

<p align="center">
  <b>Retrouvez les photos, vidéos et documents perdus sur un disque dur, une clé USB ou une carte SD.</b><br>
  Gratuit, sans publicité, sans abonnement, et le code est ouvert.
</p>

<p align="center">
  <a href="https://github.com/Louis765900/Lumina/releases"><b>⬇️ Télécharger pour Windows</b></a>
  &nbsp;·&nbsp;
  <a href="#-lumi-votre-guide">Lumi, le guide</a>
  &nbsp;·&nbsp;
  <a href="#-en-trois-étapes">Tutoriel</a>
  &nbsp;·&nbsp;
  <a href="#-sauver-un-vieux-disque-pas-à-pas">Sauver un vieux disque</a>
  &nbsp;·&nbsp;
  <a href="#%EF%B8%8F-ligne-de-commande">Ligne de commande</a>
  &nbsp;·&nbsp;
  <a href="CHANGELOG.md">Nouveautés</a>
</p>

---

## Pourquoi Lumina ?

Les logiciels de récupération grand public montrent souvent une longue liste de
fichiers « trouvés », puis demandent de payer pour les enregistrer. Lumina fait
le même travail gratuitement, en partant de trois règles :

- **Rien d'inventé.** Chaque fichier affiché vient d'une vraie lecture du disque.
  Lumina n'affiche pas de résultats de démonstration.
- **On ne touche pas au disque source.** Lumina ne fait que lire. Il refuse
  d'enregistrer les fichiers récupérés sur le disque qu'on analyse.
- **Un disque fragile n'est lu qu'une fois.** Lumina le copie dans une image disque,
  puis toutes les analyses portent sur cette copie.

## 🤖 Lumi, votre guide

<img src="app/ui/assets/lumi/bonjour.png" alt="Lumi, la mascotte de Lumina" width="150" align="right">

Au premier lancement, **Lumi** vous fait faire le tour de Lumina en six étapes :
choisir le bon disque, brancher une clé USB ou une carte SD, comprendre les
partitions, travailler sur une copie du disque, choisir entre scan rapide et scan
complet, puis récupérer ses fichiers sans écraser l'original. Chaque bulle montre
l'élément dont elle parle dans la vraie fenêtre.

Les boutons **Suivant**, **Retour** et **Passer** (ou les flèches et Échap) guident
la visite. Si vous fermez Lumina en cours de route, la visite reprend là où vous
l'avez laissée. Pour la revoir, cliquez sur **Visite guidée** en bas de la barre
latérale, ou appuyez sur **F1**.

<p align="center"><img src="docs/screenshots/tour.png" alt="Lumi accueille l'utilisateur au premier lancement" width="88%"></p>

## 🎬 En trois étapes

> Les animations ci-dessous montrent la vraie application, sur un disque de
> démonstration de 96 Mo (photos de Noël et de vacances, dont certaines
> supprimées). Les secteurs illisibles y sont simulés pour montrer comment Lumina
> les contourne. Le script qui les produit est [`scripts/make_screenshots.py`](scripts/make_screenshots.py).

### 1. Copier le disque dans une image

Lumina lit d'abord tout ce qui se lit facilement. Il saute les zones abîmées et
y revient ensuite, secteur par secteur. Les secteurs illisibles apparaissent en
rouge sur la carte. Si le disque est débranché en route, la copie reprend là où
elle s'était arrêtée.

<p align="center"><img src="docs/gifs/imaging.gif" alt="Création d'une image disque avec secteurs défectueux" width="88%"></p>

### 2. Analyser l'image

Le **scan rapide** lit le système de fichiers (NTFS, FAT, exFAT, ext4, HFS+).
Il retrouve les noms, les dossiers et les fichiers supprimés récemment. Le **scan
complet** y ajoute une recherche des fichiers par leur contenu : on retrouve ainsi
les photos et vidéos même quand le système de fichiers les a oubliées.

<p align="center"><img src="docs/gifs/scan.gif" alt="Scan complet d'une image disque" width="88%"></p>

### 3. Choisir et récupérer

Miniatures réelles, filtres par type, état de chaque fichier (actif ou
supprimé) et niveau d'intégrité. Les fichiers récupérés gardent leur nom et leur
dossier d'origine quand le système de fichiers les connaît encore.

<p align="center"><img src="docs/gifs/recover.gif" alt="Sélection et récupération de photos" width="88%"></p>

## 🖼️ Captures d'écran

<table>
  <tr>
    <td width="50%"><img src="docs/screenshots/home.png" alt="Accueil"><p align="center"><sub><b>Accueil</b> : disques internes et externes, analyses récentes</sub></p></td>
    <td width="50%"><img src="docs/screenshots/scan_mode.png" alt="Choix du mode de scan"><p align="center"><sub><b>Choix du scan</b> : rapide ou complet</sub></p></td>
  </tr>
  <tr>
    <td><img src="docs/screenshots/imaging.png" alt="Image disque"><p align="center"><sub><b>Image disque</b> : carte des secteurs, reprise possible</sub></p></td>
    <td><img src="docs/screenshots/scan.png" alt="Scan en cours"><p align="center"><sub><b>Scan</b> : fichiers trouvés en direct, temps restant</sub></p></td>
  </tr>
  <tr>
    <td><img src="docs/screenshots/results.png" alt="Résultats"><p align="center"><sub><b>Résultats</b> : miniatures, badges FAT32 / supprimé, détails</sub></p></td>
    <td><img src="docs/screenshots/recovered.png" alt="Récupération terminée"><p align="center"><sub><b>Récupération</b> : noms et dossiers d'origine conservés</sub></p></td>
  </tr>
  <tr>
    <td><img src="docs/screenshots/tools.png" alt="Outils avancés"><p align="center"><sub><b>Outils</b> : image disque, S.M.A.R.T., réparation JPEG / MP4</sub></p></td>
    <td><img src="docs/screenshots/setup.png" alt="Assistant de premier lancement"><p align="center"><sub><b>Premier lancement</b> : langue, dossier de récupération, avertissement</sub></p></td>
  </tr>
  <tr>
    <td><img src="docs/screenshots/tour.png" alt="Visite guidée : accueil de Lumi"><p align="center"><sub><b>Visite guidée</b> : Lumi présente Lumina en six étapes</sub></p></td>
    <td><img src="docs/screenshots/tour_scan.png" alt="Visite guidée : choix du scan"><p align="center"><sub><b>Visite guidée</b> : l'élément expliqué est mis en évidence</sub></p></td>
  </tr>
</table>

## ✨ Fonctionnalités

| | |
|---|---|
| 💽 **Image disque** | Copie en plusieurs passes à la manière de `ddrescue` : les zones lentes ou abîmées sont sautées, puis reprises secteur par secteur. La copie peut reprendre après un arrêt et s'interrompt proprement si le disque ne répond plus. |
| 🗂️ **Systèmes de fichiers** | NTFS (MFT), FAT12 / FAT16 / FAT32, exFAT, ext4 et HFS+, avec noms longs, dossiers et fichiers supprimés. Les partitions MBR, MBR étendues et GPT sont lues, donc on peut scanner un disque entier ou son image. APFS (Mac) est lu en entier : volumes, fichiers compressés, instantanés et fichiers supprimés ; un volume chiffré est signalé. |
| 🔎 **Recherche par contenu** | Plus de 100 signatures. Pour les formats courants, la taille exacte est retrouvée en suivant la structure du fichier : JPEG, PNG, GIF, TIFF et RAW d'appareils photo, MP4 / MOV (y compris les QuickTime d'avant 2005), AVI, MPEG, WMV, MP3, AAC, Ogg, FLAC, PDF, Office, ZIP, 7z, SQLite… |
| 🧹 **Moins de bruit** | Un fichier n'est gardé que si sa structure est cohérente. Les miniatures intégrées aux photos et les images à l'intérieur d'une vidéo ou d'un document ne sont pas comptées comme fichiers séparés. Sur 32 Mo de données aléatoires, Lumina ne trouve aucun faux fichier. |
| ⚡ **Moteur natif** | Un petit programme en Rust parcourt les disques et leurs images, aussi vite que le disque peut être lu. Le moteur Python prend le relais s'il est absent. |
| 🛡️ **Récupération sûre** | Lumina refuse d'enregistrer sur le disque analysé. Les fichiers fragmentés sont reconstitués morceau par morceau. Un fichier incomplet est signalé comme tel. |
| 🩹 **Réparation** | Diagnostic et réparation des JPEG (début ou fin manquants) et des MP4 (index placé après les données). |
| 🧾 **Rapports** | Export HTML et DFXML, empreintes SHA-256 des fichiers récupérés. |
| 🩺 **Santé du disque** | Rapport S.M.A.R.T. |
| ⌨️ **Ligne de commande** | `lumina scan`, `image`, `recover`, `list-disks`, `info`, avec sortie JSON, CSV ou DFXML. |

## 📥 Installation

### Windows

1. Téléchargez **`Lumina.exe`** depuis la [page des versions](https://github.com/Louis765900/Lumina/releases), dans la version la plus récente.
   La 2.0.0 est la version stable : elle a été éprouvée sur un vrai sauvetage, un disque Maxtor de 2001 dont 13 865 photos et vidéos ont été récupérées.
2. Lancez-le. Windows demande l'autorisation administrateur : c'est nécessaire pour lire un disque directement.
3. L'exécutable n'est pas encore signé. Si Windows SmartScreen l'arrête, cliquez sur **Informations complémentaires**, puis **Exécuter quand même**.
   Vous pouvez vérifier le fichier avec l'empreinte SHA-256 publiée à côté.

### Linux

Les paquets Linux arrivent avec la prochaine version, sur la même
[page des versions](https://github.com/Louis765900/Lumina/releases) :

- **Ubuntu 22.04, Debian 12, Mint 21 et plus récents** : le fichier `.deb`, à ouvrir d'un double-clic.
- **Autres systèmes** : le fichier `.AppImage`. Clic droit → *Propriétés* → autorisez l'exécution, puis double-clic.

Lumina demande le mot de passe de l'ordinateur au lancement, pour pouvoir lire les disques.

### Mac

L'application Mac est en cours d'essai et arrivera sur la même page. Il y a deux fichiers :
`arm64.dmg` pour les puces Apple (M1 et suivantes), `x86_64.dmg` pour les Mac Intel. Il faut macOS 13 ou plus récent.

1. Ouvrez le fichier `.dmg`, puis glissez Lumina dans **Applications**.
2. Lancez Lumina. macOS le bloque la première fois, car il n'est pas encore validé par Apple. Cliquez sur **Terminé**, surtout pas sur **Placer dans la corbeille**.
3. Allez dans **Réglages Système** → **Confidentialité et sécurité** → **Ouvrir quand même**.

### Depuis le code source

```powershell
git clone https://github.com/Louis765900/Lumina.git
cd Lumina
python scripts/build.py      # moteur Rust + tests + programme dans dist
```

Il faut Python 3.11 ou plus. Rust est facultatif : avec `--skip-rust`, Lumina
fonctionne avec le moteur Python seul. Pour lancer sans construire l'exécutable :

```powershell
pip install -r requirements.txt
python main.py
```

## 🧓 Sauver un vieux disque, pas à pas

C'est le cas qui a lancé le projet : un **Maxtor IDE de 20 Go de 2001**, branché
avec un adaptateur USB vers SATA/IDE, qui contient les photos de famille.

1. **Branchez le disque et n'écrivez rien dessus.** Si Windows propose de le
   « réparer » ou de le formater, refusez.
2. **Créez une image.** Allez dans *Outils avancés* → *Créer une image disque*.
   Choisissez le disque (le disque USB est présélectionné) et un dossier
   de destination **sur un autre disque**, avec au moins 20 Go libres.
3. **Laissez travailler.** Si le disque fait des clics ou ralentit, Lumina saute
   la zone et y revient plus tard. Vous pouvez arrêter et reprendre : la carte
   `.map.json` garde la progression.
4. **Débranchez le vieux disque.** À partir de là, on ne travaille que sur
   l'image.
5. **Analysez l'image** avec un *scan complet*, puis récupérez les photos et vidéos
   vers un troisième emplacement (un autre dossier ou un disque externe).

> [!TIP]
> Si l'adaptateur se déconnecte en pleine copie, Lumina s'arrête proprement au
> bout de 60 secondes sans réponse. Rebranchez le disque et relancez la même
> copie : elle reprend où elle en était.

> [!WARNING]
> Sur un SSD, les fichiers supprimés sont souvent effacés pour de bon par la
> commande TRIM, en quelques minutes. Plus vite on agit, mieux c'est.

## ⌨️ Ligne de commande

<details>
<summary>Afficher les exemples</summary>

```powershell
# Lister les disques physiques
lumina list-disks --physical

# Copier un disque abîmé dans une image (reprend automatiquement)
lumina image \\.\PhysicalDrive2 D:\Sauvetage\maxtor.img

# Scanner l'image et écrire un rapport
lumina scan D:\Sauvetage\maxtor.img --mode deep --report rapport.json --no-recover

# Récupérer les fichiers du rapport, avec leurs dossiers d'origine
lumina recover D:\Sauvetage\maxtor.img --files rapport.json --output D:\Sauvetage\Fichiers

# Seulement les photos et vidéos, liste en CSV
lumina scan E: --types jpg,png,mp4,mov --format csv --no-recover
```

Sous Linux, la commande `lumina` est installée par le `.deb`, et un disque se note
`/dev/sdb` (avec `sudo`). Ailleurs, `pip install .` l'installe depuis le code source.
Sans installation, utilisez `python -m app.cli.main` à la place.

</details>

## 🧭 Plateformes

| Plateforme | État |
|---|---|
| **Windows 10 / 11 (x64)** | ✅ Plateforme principale, testée en continu sur GitHub Actions |
| **Linux** | 🧪 Paquets `.deb` et `.AppImage` avec la prochaine version. Essayés sur Ubuntu 24.04. |
| **macOS** | 🗓️ Une application `.dmg` est en cours d'essai (puces Apple et Intel). Chaque version des deux est installée, lancée et essayée automatiquement sur un vrai Mac chez GitHub, mais pas encore par un utilisateur. La [version 1.1.0](https://github.com/Louis765900/Lumina/releases/tag/v1.1.0) contient une application expérimentale, non signée et peu testée. Rien n'est prévu sur le Mac App Store pour l'instant. |

## 🔧 Comment ça marche

```mermaid
flowchart LR
    D[(Disque<br>clé USB<br>carte SD)] -->|lecture seule| I[Image disque<br>.img + carte]
    D -.->|scan direct| S
    I --> S{Scan}
    S -->|rapide| FS[Système de fichiers<br>NTFS · FAT · exFAT · ext4 · HFS+ · APFS]
    S -->|complet| C[Recherche par contenu<br>Rust ou Python]
    FS --> R[Résultats<br>noms, dossiers, état]
    C --> R
    R --> X[Récupération<br>vers un autre disque]
```

Le code est organisé ainsi :

- [`app/core/`](app/core) : lecture des disques, systèmes de fichiers, image disque, récupération.
- [`app/plugins/carvers/`](app/plugins/carvers) : un module par famille de formats (JPEG, MP4, QuickTime, RIFF, Office…).
- [`native/lumina_scan/`](native/lumina_scan) : le moteur de recherche en Rust.
- [`app/ui/`](app/ui) : l'interface PyQt6.
- [`app/cli/`](app/cli) : la ligne de commande.

## 🗺️ Avancement

- [x] Image disque avec reprise, gestion des secteurs défectueux et des disques qui ne répondent plus
- [x] Lecture des partitions (MBR, MBR étendues, GPT) sur un disque entier ou une image
- [x] NTFS, FAT12/16/32, exFAT, ext4, HFS+ avec fichiers supprimés
- [x] Tailles exactes pour les photos, vidéos, sons et documents courants
- [x] Anciennes vidéos QuickTime `.mov` sans en-tête `ftyp`
- [x] Filtrage du bruit (zéro faux fichier sur des données aléatoires)
- [x] Moteur natif Rust pour les images disque
- [x] Logo, icône et documentation illustrée
- [x] Interface claire et sobre, avec la vraie barre de titre du système
- [x] Nouvelle identité visuelle et visite guidée avec Lumi
- [x] Moteur Rust sur les disques physiques, pas seulement les images
- [x] Parcours complet d'APFS : fichiers, instantanés, fichiers supprimés
- [x] Paquets Linux (`.deb` et `.AppImage`)
- [ ] Exécutable signé : tout est prêt, il reste à obtenir le certificat ([détails](docs/SIGNING.md))
- [ ] Application macOS : à essayer sur de vrais Mac

Le détail de chaque étape est dans le [journal des modifications](CHANGELOG.md).

## 🤝 Contribuer

Les rapports de bug, les idées et les pull requests sont les bienvenus. Voir
[CONTRIBUTING.md](CONTRIBUTING.md). Pour une faille de sécurité, voir
[SECURITY.md](SECURITY.md).

Si Lumina vous a permis de retrouver des fichiers, dites-le dans une
[discussion ou une issue](https://github.com/Louis765900/Lumina/issues) : c'est la
meilleure façon de savoir ce qui marche sur de vrais disques.

## 🔏 Code signing policy

Lumina demande à être signé par la SignPath Foundation. Une fois la demande acceptée :
*Free code signing provided by [SignPath.io](https://about.signpath.io/), certificate by
[SignPath Foundation](https://signpath.org/).* D'ici là, les fichiers publiés ne sont pas signés.

- Auteur, relecteur et approbateur des versions : [Louis765900](https://github.com/Louis765900).
- Les fichiers publiés sont fabriqués par GitHub à partir de ce dépôt, jamais à la main.
- Vie privée : *This program will not transfer any information to other networked systems
  unless specifically requested by the user or the person installing or operating it.*
  Lumina ne se connecte pas à Internet et n'envoie aucune donnée.

L'état de la signature et la façon de vérifier un fichier sont dans [docs/SIGNING.md](docs/SIGNING.md).

## 📜 Licence

Lumina est un logiciel libre, distribué sous la licence
[GNU GPL version 3 ou ultérieure](LICENSE). Vous pouvez l'utiliser, l'étudier,
le modifier et le redistribuer ; une version modifiée que vous distribuez doit
rester sous la même licence, avec son code source.

## 🙏 Inspirations

[GNU ddrescue](https://www.gnu.org/software/ddrescue/) pour la copie de disques
abîmés, [PhotoRec et TestDisk](https://www.cgsecurity.org/) pour la recherche par
contenu, et le format [DFXML](https://github.com/dfxml-working-group) pour les
rapports.
