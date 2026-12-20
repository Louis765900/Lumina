# Sécurité

## Versions suivies

| Version | Corrections de sécurité |
|---|---|
| 2.x (y compris les versions de test) | ✅ |
| 1.x | ❌ |

## Signaler une faille

Ne publiez pas de détails dans une issue publique. Utilisez
[l'outil de signalement privé de GitHub](https://github.com/Louis765900/Lumina/security/advisories/new)
(onglet *Security* → *Report a vulnerability*).

Indiquez la version touchée, comment reproduire le problème et ce qu'il permet.
Vous recevrez une réponse dès que possible, et le correctif sera publié avec une
mention de votre signalement si vous le souhaitez.

## Ce qui compte comme faille

Lumina tourne avec les droits administrateur et lit des disques entiers. Sont
notamment concernés :

- une écriture, même partielle, sur le disque ou l'image analysés ;
- un fichier récupéré écrit hors du dossier choisi (chemin construit à partir
  d'un nom de fichier trouvé sur le disque) ;
- un plantage ou une exécution de code provoqués par un disque ou une image
  construits exprès ;
- l'exécutable publié qui ne correspond pas à l'empreinte SHA-256 de la version.
