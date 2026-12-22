# Signature des versions

Cette page dit qui signe Lumina, comment, et ce qu'il reste à faire.

## Où on en est

| Fichier | État |
|---|---|
| Tous | Empreinte SHA-256 publiée, et attestation GitHub : la preuve publique que le fichier vient de ce dépôt. Rien à configurer. |
| `Lumina.exe` | Prêt à être signé par SignPath. **Pas encore signé** : la demande est à déposer. |
| `.dmg` (Mac) | Prêt à être signé et validé par Apple. **Pas encore signé** : il faut un compte développeur Apple, payant. |
| `.deb`, `.AppImage` | Linux ne demande pas ce type de signature. |

Tant que les clés ne sont pas là, les versions sont publiées sans signature, et les
notes de version le disent. Si une clé est là mais que la signature échoue, la
publication s'arrête.

Vérifier un fichier téléchargé, avec l'outil `gh` de GitHub :

```bash
gh attestation verify Lumina.exe -R Louis765900/Lumina
```

## Windows : SignPath (gratuit pour les logiciels libres)

1. Sur GitHub, activer la double authentification du compte (obligatoire pour SignPath).
2. Aller sur [signpath.org](https://signpath.org/), cliquer sur **Apply**, et donner
   l'adresse du dépôt, celle de la page de téléchargement et celle du README, où se
   trouve la section « Code signing policy ».
3. Une fois la demande acceptée, SignPath crée un projet. Dans ce projet, relier le
   dépôt GitHub, et choisir le fichier `Lumina.exe` comme fichier à signer.
4. Sur GitHub, dans **Settings → Secrets and variables → Actions** :
   - onglet *Secrets* : `SIGNPATH_API_TOKEN` ;
   - onglet *Variables* : `SIGNPATH_ORGANIZATION_ID`, et si les noms choisis sont
     différents, `SIGNPATH_PROJECT_SLUG` (`lumina`) et `SIGNPATH_POLICY_SLUG`
     (`release-signing`).

À chaque version, SignPath envoie une demande d'accord. La fabrication attend une heure
au plus. L'éditeur affiché par Windows sera « SignPath Foundation ». SmartScreen peut
encore prévenir au début, le temps que le fichier soit connu.

## macOS : compte développeur Apple (payant, à l'année)

1. S'inscrire sur [developer.apple.com](https://developer.apple.com/programs/).
2. Créer un certificat « Developer ID Application » et l'exporter en `.p12`.
3. Créer un mot de passe d'application sur [account.apple.com](https://account.apple.com/).
4. Ajouter ces *Secrets* sur GitHub :

| Secret | Contenu |
|---|---|
| `MACOS_CERTIFICATE` | le fichier `.p12`, converti en base64 |
| `MACOS_CERTIFICATE_PASSWORD` | le mot de passe de ce fichier |
| `MACOS_NOTARY_APPLE_ID` | l'adresse du compte Apple |
| `MACOS_NOTARY_TEAM_ID` | l'identifiant d'équipe (10 caractères) |
| `MACOS_NOTARY_PASSWORD` | le mot de passe d'application |

Sans ce compte, le programme reçoit la signature anonyme que les Mac récents exigent, et
l'utilisateur doit l'autoriser une fois dans *Réglages Système → Confidentialité et
sécurité → Ouvrir quand même*.
