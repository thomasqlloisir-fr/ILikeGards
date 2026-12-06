# Mise à jour automatique — installation sur le poste de l'hôpital

Le poste lit les exports Excel dans le dossier réseau, **chiffre les données localement**
et envoie uniquement `docs/data.enc` vers GitHub. Les fichiers Excel ne quittent jamais le réseau.

> ⚠️ Faites valider cette installation par votre DSI / RSSI : flux sortant HTTPS vers
> `api.github.com`, données chiffrées (AES-256), aucune donnée patient, jeton limité à un seul dépôt.

Comptez 20 à 30 minutes.

---

## Étape 1 — Installer Python

1. Téléchargez Python 3 depuis <https://www.python.org/downloads/windows/> (« Windows installer 64-bit »).
2. Lancez l'installeur et **cochez « Add python.exe to PATH »** en bas de la première fenêtre.
3. Si vous n'avez pas les droits administrateur : choisissez *Customize installation* et
   décochez « Install for all users » (installation pour vous seul, sans droits admin).
4. Vérification : ouvrez une invite de commandes (touche Windows, tapez `cmd`) et tapez
   `python --version` → doit afficher `Python 3.x.x`.

## Étape 2 — Copier le projet sur le poste

Décompressez le zip du projet dans un dossier **local**, par exemple `C:\FicheProduit`.
Vous devez obtenir `C:\FicheProduit\build.py`, `C:\FicheProduit\auto\...`, etc.

## Étape 3 — Installer les modules

Double-cliquez sur **`auto\1_installer.bat`**. Il installe les modules et crée `auto\config.ini`.

> Si l'installation échoue (erreur de connexion), le proxy de l'hôpital bloque `pip` :
> demandez à la DSI l'adresse du proxy, ou l'autorisation d'accéder à `pypi.org`.

## Étape 4 — Compléter `auto\config.ini`

Ouvrez-le avec le Bloc-notes (clic droit → Ouvrir avec → Bloc-notes) et modifiez :

| Ligne | Valeur |
|---|---|
| `dossier =` | le dossier où arrivent les exports, ex. `\\serveur\partage\Pharmacie\Exports` ou `P:\Exports` |
| `med_stock =` … `dotations =` | à adapter si vos exports portent une date dans leur nom (le `*` remplace n'importe quel texte) ; le plus récent est pris |
| `depot =` | `votre-compte/nom-du-depot` |

Astuce : pour copier le chemin du dossier, ouvrez-le dans l'Explorateur, cliquez dans la barre
d'adresse et copiez.

## Étape 5 — Créer le jeton GitHub

Le jeton permet au script d'écrire **uniquement** dans votre dépôt.

1. Sur github.com : votre photo (en haut à droite) → **Settings** → tout en bas à gauche
   **Developer settings** → **Personal access tokens** → **Fine-grained tokens** → **Generate new token**.
2. *Token name* : `Fiche produit - poste hopital`
3. *Expiration* : 1 an (notez la date : il faudra en recréer un).
4. *Repository access* : **Only select repositories** → choisissez votre dépôt.
5. *Permissions* → **Repository permissions** → **Contents** : **Read and write**.
   (Ne touchez à rien d'autre.)
6. **Generate token**, puis **copiez-le immédiatement** (`github_pat_...`) : il ne sera plus jamais affiché.

## Étape 6 — Enregistrer le jeton et le mot de passe

Double-cliquez sur **`auto\2_configurer.bat`** et collez le jeton (clic droit = coller ;
rien ne s'affiche, c'est normal), puis tapez le mot de passe du site deux fois.

Ils sont stockés dans le **Gestionnaire d'identifiants Windows** de votre session, jamais en clair.

## Étape 7 — Tester

Double-cliquez sur **`auto\3_tester.bat`**. La dernière ligne doit être :

```
TEST RÉUSSI : 12741 produits lus et chiffrés. Rien n'a été envoyé.
```

Sinon, le message indique le problème (dossier introuvable, jeton refusé, proxy…).

## Étape 8 — Premier envoi réel

Ouvrez une invite de commandes et tapez :

```bat
C:\FicheProduit\auto\maj_auto.bat --forcer
```

→ `ENVOYÉ : … produits`. Vérifiez sur GitHub que `docs/data.enc` vient d'être modifié,
puis rechargez le site sur votre téléphone.

## Étape 9 — Planifier (toutes les heures)

Ouvrez une invite de commandes et collez (adaptez le chemin si besoin) :

```bat
schtasks /Create /TN "Fiche produit - mise a jour" /TR "\"C:\FicheProduit\auto\maj_auto.bat\"" /SC HOURLY /MO 1 /ST 07:05 /F
```

Pour vérifier : touche Windows → « Planificateur de tâches » → Bibliothèque → *Fiche produit - mise a jour*.
Clic droit → **Exécuter** pour la lancer tout de suite.

- La tâche tourne **tant que votre session est ouverte** (écran verrouillé = OK ;
  déconnexion ou redémarrage = arrêt jusqu'à la prochaine ouverture de session).
  C'est voulu : elle utilise vos droits sur le dossier réseau et votre coffre d'identifiants.
- Une fenêtre noire apparaît une fraction de seconde à chaque passage : c'est normal.
- Pour la caler sur vos exports : si les exports arrivent à 6 h et 14 h, une exécution
  horaire suffit (rien n'est envoyé quand les fichiers n'ont pas changé).

## Suivi et dépannage

Le journal est dans **`auto\maj_auto.log`** (Bloc-notes). Messages courants :

| Message | Signification |
|---|---|
| `Fichiers inchangés … rien à faire` | normal entre deux exports |
| `Export peut-être en cours d'écriture` | un fichier a moins de 5 min : envoi au passage suivant |
| `Dossier source inaccessible` | lecteur réseau non connecté / chemin erroné dans config.ini |
| `Jeton GitHub refusé` | jeton expiré → en recréer un (étape 5) puis `2_configurer.bat` |
| `erreur réseau` / `ProxyError` | proxy : renseigner `proxy =` dans config.ini (adresse fournie par la DSI) |

**Changer le mot de passe du site** : relancez `2_configurer.bat` (Entrée pour garder le jeton),
puis `maj_auto.bat --forcer`.
