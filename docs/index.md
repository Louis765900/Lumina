---
layout: default
title: Lumina
---

<p align="center"><img src="assets/logo-128.png" alt="Logo Lumina" width="112"></p>

**Lumina retrouve les photos, vidéos et documents perdus** sur un disque dur, une
clé USB ou une carte SD. Il est gratuit, sans publicité ni abonnement, et son code
est ouvert.

<p align="center">
  <a class="btn" href="https://github.com/Louis765900/Lumina/releases">Télécharger pour Windows</a>
  <a class="btn" href="https://github.com/Louis765900/Lumina">Voir le code</a>
</p>

## En trois étapes

### 1. Copier le disque dans une image

Un disque fragile n'est lu qu'une fois. Les zones abîmées sont sautées, puis
reprises secteur par secteur. La copie peut reprendre après un arrêt.

![Création d'une image disque](gifs/imaging.gif)

### 2. Analyser l'image

Le scan rapide lit le système de fichiers (NTFS, FAT, exFAT, ext4, HFS+). Le scan
complet retrouve aussi les fichiers par leur contenu.

![Scan complet](gifs/scan.gif)

### 3. Choisir et récupérer

Miniatures, filtres, état de chaque fichier. Les noms et dossiers d'origine sont
conservés quand c'est possible.

![Récupération](gifs/recover.gif)

<small>Démonstration sur un disque de 96 Mo dont les secteurs illisibles sont simulés.</small>

## Ce que Lumina sait faire

- Image disque avec reprise, à la manière de `ddrescue`
- Partitions MBR et GPT, disque entier ou image
- NTFS, FAT12/16/32, exFAT, ext4, HFS+, APFS, avec les fichiers supprimés
- Plus de 100 signatures : JPEG, PNG, RAW, MP4, MOV (même les QuickTime d'avant 2005), AVI, MPEG, MP3, PDF, Office, ZIP…
- Taille exacte des fichiers et filtrage des faux positifs
- Récupération uniquement vers un autre disque
- Réparation JPEG et MP4, rapport S.M.A.R.T., exports HTML et DFXML

## Installer

1. Téléchargez `Lumina.exe` depuis la [page des versions](https://github.com/Louis765900/Lumina/releases).
2. Lancez-le et acceptez la demande administrateur (nécessaire pour lire un disque).
3. Si Windows SmartScreen bloque l'exécutable, qui n'est pas encore signé : *Informations complémentaires* → *Exécuter quand même*.

Lumina est un logiciel libre sous licence GNU GPL v3. Le guide complet, la ligne de commande et la feuille de route sont sur la
[page GitHub du projet](https://github.com/Louis765900/Lumina#readme).
