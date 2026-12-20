# Journal de bord de Lumina

Ce journal accompagne chaque session de développement. À chaque étape, mettre à jour le travail réalisé, les vérifications, les limites et le prochain point de reprise. Conserver les entrées précédentes. Une case cochée indique une tâche réalisée, une case vide indique un travail restant.

## V2.0 RC2 — Fiabilité de l’extraction

### Contexte

La RC1 peut annoncer une réussite après avoir tronqué un média ou écrasé un fichier homonyme. La priorité est de récupérer des photos et vidéos depuis des supports anciens en préservant la source. Les essais utilisent exclusivement des données synthétiques. Aucun média personnel ni identifiant de disque ne doit figurer dans le dépôt.

### Session 1 — Diagnostic et démarrage depuis `2cc3b20`

- [x] Reproduire sur la RC1 la troncature de deux JPEG, dont un avec miniature EXIF, et d’une vidéo AVI contenant 20 images.
- [x] Reproduire l’erreur de reconstruction d’un fichier FAT32 fragmenté et la perte d’un homonyme.
- [x] Vérifier par simulation la confusion entre un chemin d’image et son volume dans la ligne de commande Windows.
- [x] Identifier le test historique qui dépend de la présence d’une partition montée dans le conteneur Linux.
- [ ] Unifier l’extraction Qt et celle en ligne de commande, avec tailles exactes et lecture par fragments.
- [ ] Sécuriser le choix des sources et destinations, les noms et la gestion des collisions.
- [ ] Corriger la détection des limites de fichiers, vérifier les médias et distinguer les copies partielles.
- [ ] Rejouer les cas de référence, les suites Python et Rust et la création du paquet.
- [ ] Vérifier la version sur un PC Windows avec des images de test.

**En cours** — développement des correctifs RC2. Reprendre par les essais de bout en bout sur les copies obtenues. La création d’images de disques endommagés et la gestion complète des partitions restent prévues pour les étapes ultérieures.
