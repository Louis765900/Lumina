# Journal des modifications

Les changements notables de Lumina sont listés ici, du plus récent au plus ancien.
Le format suit [Keep a Changelog](https://keepachangelog.com/fr/1.1.0/) et les
numéros de version suivent [Semantic Versioning](https://semver.org/lang/fr/).

## [Non publié]

### Ajouté

- Lumi, la mascotte de Lumina, et une visite guidée en six étapes : choisir le
  disque, cartes SD et clés USB, partitions, copie du disque, scan rapide ou
  complet, récupération sans écraser l'original. Elle se lance seule au premier
  démarrage ; chaque bulle met en évidence l'élément dont elle parle dans la
  vraie fenêtre.
- Boutons Suivant, Retour, Passer et Terminer (et les flèches ou Échap). La
  progression est gardée : si Lumina est fermé en cours de visite, elle reprend
  au même endroit. La visite se relance avec « Visite guidée » en bas de la barre
  latérale ou la touche F1.
- La visite s'adapte à la taille de la fenêtre et à la mise à l'échelle de
  Windows (125 %, 150 %…).
- Le moteur rapide (Rust) travaille aussi directement sur les disques, plus
  seulement sur les images : 155 Mo/s au lieu de 12 sur un disque d'essai, avec
  les mêmes fichiers. Les fichiers s'affichent au fur et à mesure, les zones
  illisibles sont sautées, et ce qui est trouvé est gardé si le disque est
  débranché.
- Disques de Mac (APFS) : noms, dossiers, dates, fichiers compressés,
  instantanés et fichiers supprimés. Les volumes chiffrés et les fichiers restés
  sur iCloud sont expliqués au-dessus des résultats.
- Anciens disques de Mac (HFS+) : noms, dossiers, dates, fichiers en morceaux et
  fichiers supprimés. Avant, ces disques étaient reconnus mais aucun nom n'était
  retrouvé.
- Linux : paquets `.deb` et `.AppImage`. Lumina demande lui-même le mot de passe
  administrateur, liste aussi les volumes non montés, et les fichiers récupérés
  appartiennent à l'utilisateur.
- macOS : application `.dmg` pour les puces Apple et Intel. Les deux sont
  essayées automatiquement sur de vrais Mac chez GitHub, avec récupération de
  photos sur cinq types de disques ; elles attendent encore l'essai d'un
  utilisateur.
- Chaque fichier publié reçoit une attestation GitHub. La signature Windows
  (SignPath) et Apple est prête et démarrera avec les certificats, voir
  `docs/SIGNING.md`.

### Changé

- Nouveau logo (dossier bleu, flèche de retour, fichier orange) partout :
  fenêtre, barre des tâches, icône de l'exécutable, bannière GitHub et aperçu
  pour les réseaux sociaux.
- Le slogan « Gratuit jusqu'au dernier fichier. » apparaît dans la bannière et
  dans l'assistant de premier lancement.

### Corrigé

- Lumina pouvait se fermer brutalement au démarrage, en quittant ou en fermant la
  copie de disque pendant une recherche des disques.
- Rien n'est plus écrit sur le disque source : un dossier vide pouvait y être
  créé avant que Lumina refuse la destination, ou quand le dossier de
  récupération par défaut s'y trouvait.
- Le texte des boutons des messages n'est plus coupé, et trois disques tiennent
  côte à côte dans la fenêtre.
- Ligne de commande : l'option `--engine` était ignorée.
- Écran des résultats dans une fenêtre étroite : les onglets de filtre, la
  case « Masquer les fichiers système » et le sous-titre ne sont plus coupés.

## [2.0.0] — 2026-12-21

Première version stable de Lumina 2. Elle a été éprouvée sur un vrai
sauvetage : un disque Maxtor IDE de 2001, branché par un adaptateur USB, copié
en image puis analysé ; 13 865 photos et vidéos ont été récupérées. Par rapport
à la 2.0.0-rc2 : une interface entièrement nouvelle, la protection du disque
pendant la copie, la copie des photos et vidéos en premier, et de nombreuses
corrections trouvées pendant ce sauvetage.

### Changé

- Nouvelle interface, refaite de A à Z : thème clair et sobre, coins
  légèrement arrondis, une seule couleur d'accent. La fenêtre utilise
  désormais la vraie barre de titre du système (logo, réduire, agrandir,
  fermer, déplacement et ancrage comme n'importe quelle application), sur
  Windows, macOS et Linux.
- Barre latérale classique avec icônes : « Récupération » (Disques, Cartes SD
  et USB) et « Outils » (Partitions, Diagnostic, Outils avancés).
- Tous les écrans et toutes les fenêtres suivent le même modèle : titre et
  sous-titre, actions à droite, cartes blanches. Les icônes sont dessinées par
  Lumina et restent nettes sur les écrans haute résolution.
- Résultats : onglets de filtre, recherche avec loupe, cases à cocher sur les
  miniatures, barre du bas avec le nombre de fichiers choisis et le bouton
  « Récupérer » toujours visible ; le panneau de détails défile.
- Scan : grand pourcentage, barre fine, liste des fichiers trouvés avec icône
  par type et pastille d'état.
- Captures d'écran et animations du README refaites avec la nouvelle
  interface.

### Ajouté

- Bouton « Protéger le disque » dans « Créer une image disque » (Windows) :
  Lumina retire la lettre du vieux disque et empêche Windows de l'ouvrir tout
  seul pendant la copie, pour que l'Explorateur ne le bloque plus et ne le
  fatigue plus. Tout est rétabli à la fermeture de la fenêtre (ou au
  lancement suivant après un plantage).
- « Copier d'abord les photos et les vidéos » (coché par défaut) dans « Créer
  une image disque » : Lumina lit la liste des fichiers du disque (FAT, NTFS…),
  copie les photos et les vidéos, puis les documents, et seulement ensuite le
  reste du disque. Sur un disque qui peut lâcher, l'essentiel est sauvé en
  premier ; rien n'est lu deux fois et une copie arrêtée reprend où elle en
  était. En ligne de commande : `lumina image --photos-first`.
- Le journal de la copie note la durée de chaque erreur de lecture.

### Corrigé

- « Scan interrompu détecté » : répondre « Oui » ne double plus les
  fichiers. L'analyse repart du début ; les fichiers de l'analyse
  interrompue qu'elle retrouve ne sont plus listés deux fois.
- Accueil : les noms des analyses récentes ne disparaissent plus après le
  passage de la souris. La liste des cartes SD et USB ne clignote plus toutes
  les 5 secondes.
- Résultats : « Tout sélectionner » prend tous les fichiers du filtre ou de
  la recherche (par exemple les 9 000 photos d'un disque), pas seulement les
  500 affichés. La sélection reste quand on charge la suite ou qu'on change
  de filtre, et « Récupérer » extrait tout ce qui est coché. La liste des
  fichiers partiels en fin de récupération est raccourcie.

- « Analyser cette image » s'active dès qu'on choisit une image déjà copiée,
  sans devoir relancer une copie ni rebrancher le disque. Les cases à cocher
  montrent enfin quand elles sont cochées (carré plein).

- La fenêtre ne se fige plus (« Lumina ne répond pas ») à la fin d'une
  analyse qui trouve des milliers de fichiers : la liste en direct est mise à
  jour quelques fois par seconde au lieu de l'être pour chaque paquet.

- Lumina ne gèle plus au démarrage quand un vieux disque ne répond pas :
  l'écran « Partitions » interrogeait chaque lecteur dans la fenêtre
  principale. Les journaux (`logs/` à côté de `Lumina.exe`) étaient écrits
  dans un dossier temporaire effacé à la fermeture ; ils restent maintenant à
  côté du programme, avec les étapes du démarrage et les plantages.
- Un disque qui ne répond pas (vieux disque, système de fichiers abîmé) ne
  bloque plus la liste des disques. Chaque lecteur est interrogé avec un délai
  maximum ; un volume muet apparaît « ne répond pas » au lieu de tout figer, et
  le disque physique reste listé même quand Windows n'arrive pas à lire ses
  partitions (« Gestion des disques » bloquée sur « Connexion au service de
  disque virtuel »).

## [2.0.0-rc2] — 2026-12-20

Version de test de la 2.0.0, à essayer sur de vrais disques avant la version
finale. Elle vise un cas réel : récupérer les photos et vidéos d'un vieux
disque IDE de 2001 branché par un adaptateur USB.

### Ajouté

- **Image disque** (*Outils avancés* et `lumina image`) : copie en quatre passes
  à la manière de `ddrescue` (copie, remplissage, découpage secteur par secteur,
  nouvelles tentatives). Carte des secteurs en direct, reprise après un arrêt
  grâce au fichier `.map.json`, arrêt propre si le disque ne répond plus pendant
  60 secondes, refus d'écrire l'image sur le disque source. Bouton *Analyser cette
  image* à la fin.
- **Disques physiques** : liste des disques entiers, y compris ceux sans lettre
  (`lumina list-disks --physical`).
- **Partitions** : lecture des tables MBR, MBR étendues (EBR) et GPT. Un disque
  entier ou son image est analysé partition par partition.
- **FAT12 et FAT16**, et FAT32 réécrit : fichiers fragmentés suivis cluster par
  cluster, fichiers et dossiers supprimés, noms longs retrouvés (première lettre
  comprise grâce à la somme de contrôle), date de modification.
- **Tailles exactes** en suivant la structure des fichiers : JPEG (la miniature
  EXIF ne coupe plus la photo), PNG, GIF, TIFF et RAW, MP4, AVI, WAV, WebP, WMV,
  WMA, MPEG-1/2, VOB, BMP, MP3, AAC, Ogg, FLV, MKV, MPEG-TS, PE (`.exe`, `.dll`),
  documents Office anciens, gzip, bzip2, xz, 7z, tar, ISO, RTF…
- **Anciennes vidéos QuickTime** `.mov` sans en-tête `ftyp` (appareils photo et
  QuickTime d'avant 2005).
- **Logo** et icône de l'application (exécutable, fenêtre, barre des tâches).
- **README illustré** : captures d'écran et animations produites par
  `scripts/make_screenshots.py` sur un disque de démonstration
  (`scripts/demo_disk.py`).
- Licence **GNU GPL v3 ou ultérieure** (`LICENSE`).
- Fichiers de projet : `CONTRIBUTING.md`, `SECURITY.md`, modèles d'issues et de
  pull requests, site GitHub Pages dans `docs/`.

### Modifié

- **Moins de faux fichiers** : une signature n'est gardée que si la structure du
  fichier est cohérente. Sur 32 Mo de données aléatoires, Lumina trouvait
  3 501 fichiers ; il n'en trouve plus aucun.
- Les fichiers contenus dans un autre (images d'une vidéo MJPEG, miniatures,
  images d'un document Word, icônes d'un programme) ne sont plus comptés à part.
- Récupération : les fichiers fragmentés sont reconstitués morceau par morceau,
  les noms et dossiers d'origine sont conservés, les fichiers sont coupés à leur
  taille exacte. La limite de 500 Mo par fichier de la ligne de commande a disparu.
- Les fichiers d'un dossier supprimé sont marqués comme supprimés.
- Le scan rapide fonctionne avec tous les systèmes de fichiers reconnus, pas
  seulement NTFS.
- Moteur natif : les candidats sont vérifiés sur 64 Ko avant de lire plus loin
  (de 14 à 100 Mo/s sur une image mixte de 458 Mo).
- Les libellés d'intégrité de l'écran de scan sont les mêmes que ceux des résultats.

### Corrigé

- Plantage quand deux transitions d'écran se chevauchaient.
- Plantage à l'ouverture de la fenêtre de choix du mode de scan (barre de titre).
- La grille des résultats se réorganise à l'ouverture du panneau de détails, sans
  barre de défilement horizontale ni perte de la sélection.
- Miniatures des fichiers fragmentés.
- Ouverture du dossier de récupération hors de Windows.
- `lumina scan --mode quick` ignorait le système de fichiers.
- `lumina scan image.img` sous Windows ouvrait le disque entier au lieu du fichier.
- `lumina scan --quiet` affichait encore les journaux.
- Les deux derniers caractères de chaque entrée de nom long FAT étaient perdus.

## [2.0.0-rc1] — 2026-05-06

- Interface entièrement revue, modules optionnels (index SQLite, score
  d'intégrité, filtres, rapports, santé du disque), script de construction
  `scripts/build.py` et intégration continue Windows.

## [1.1.0] — 2026-05-04

- Builds Windows, macOS et Linux produits par GitHub Actions (macOS non signé),
  script `scripts/build.py` unique, installation Linux.
- Moteur natif Rust pour les images disque, parseurs ext4, HFS+, exFAT et APFS
  (détection), ligne de commande, réparation JPEG et MP4.

## [1.0.0]

- Première version : scan rapide NTFS, scan complet par signatures, assistant de
  premier lancement, garde-fous de récupération.

[2.0.0]: https://github.com/Louis765900/Lumina/compare/v2.0.0-rc2...v2.0.0
[2.0.0-rc2]: https://github.com/Louis765900/Lumina/compare/v1.1.0...v2.0.0-rc2
[1.1.0]: https://github.com/Louis765900/Lumina/releases/tag/v1.1.0
