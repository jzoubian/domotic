# Sauvegarde des données

Chaque jour à 6h30, le Pi envoie une copie chiffrée des bases sur Google Drive.
Raisons de ces choix : [PLAN.md](../PLAN.md), §9.

## 1. Fonctionnement

```mermaid
flowchart LR
    subgraph pi["Raspberry Pi"]
        db[("journal, zelec,<br>estimate")] -- "copie par lots" --> work["Copie vérifiée,<br>compressée"]
        work --> rclone["rclone<br>(chiffre)"]
        rclone --> status["status.json"] --> web["Interface web<br>(Accueil)"]
    end
    rclone -- "HTTPS" --> drive[("Google Drive<br>dossier domotic")]
```

Le dépôt chiffré contient un dossier par version du logiciel,
`version/AAAA-MM-JJ_<commit>/` (date et numéro du commit) :

- celui de la version en service est remplacé chaque jour : c'est la dernière copie ;
- les autres ne changent plus : ils gardent le dernier état des bases sous
  chaque ancienne version, pour pouvoir y revenir (§7).

La version est le commit du dépôt git installé sur le Pi
([déploiement, §6](deploiement-pi.md)).

- **Volume** : environ 0,7 Mo de données de plus par jour, soit 250 Mo par an
  (estimation du 2026-12-30). Compressées, les bases sont environ 7 fois plus
  petites : 0,4 Mo pour 2,8 Mo ce jour-là. Rien n'est effacé dans les bases du Pi,
  ni sur le Drive : supprimer à la main les versions devenues inutiles.
- **Contrôleur** : la sauvegarde est un programme à part. La copie se fait par
  petits lots, pour laisser le contrôleur écrire. Un échec ne touche pas la chauffe.
- **Échec** : signalé sur la page d'accueil de l'interface, avec sa cause ; en
  rouge après 48 h sans succès. Une base illisible ne remplace pas la bonne copie.
- **Réglages** : `/etc/domotic/backup.toml`, d'après
  [backup.example.toml](../config/backup.example.toml).

Les sauvegardes ne contiennent ni le jeton Enphase, ni le mot de passe du
Shelly, ni le code de l'interface.
Elles contiennent les configurations du contrôleur et des compteurs (tables `config`).

## 2. Ce qu'il faut garder hors du Pi

Dans un gestionnaire de mots de passe :

1. **La phrase secrète de chiffrement.** Sans elle, les sauvegardes sont
   définitivement illisibles.
2. L'identifiant client Google et son code secret (§3). Avec l'accès restreint
   choisi ici, `rclone` ne retrouve ses fichiers qu'avec le même identifiant.
3. Le mot de passe du Shelly ([déploiement, §11](deploiement-pi.md)).

## 3. Autoriser l'accès au Drive (portable)

### Créer l'identifiant Google

L'identifiant partagé fourni par rclone cesse de fonctionner courant 2026 : il
faut le sien. C'est gratuit. Les intitulés de Google peuvent changer ; la
[documentation de rclone](https://rclone.org/drive/#making-your-own-client-id)
suit leur évolution.

1. Sur <https://console.cloud.google.com/>, créer un projet, par exemple `domotic`.
2. *APIs & Services* → *Enable APIs and services* → activer **Google Drive API**.
3. *OAuth consent screen* → *Get started* : un nom, son adresse, public **External**.
   Si Google demande des utilisateurs de test, indiquer l'adresse du compte dont le
   Drive recevra les sauvegardes. Cette liste ne sert plus une fois l'application publiée.
4. *Data Access* → *Add or remove scopes* : ajouter seulement
   `https://www.googleapis.com/auth/drive.file`. La documentation de rclone
   propose des accès plus larges, inutiles ici.
5. *Audience* → **Publish app**. En mode *Testing*, l'autorisation expire au
   bout de 7 jours. Si le bouton est grisé, remplir d'abord *Branding* :
   - page d'accueil : `https://github.com/jzoubian/domotic` ;
   - règles de confidentialité :
     `https://github.com/jzoubian/domotic/blob/main/docs/confidentialite.md`
     ([page](confidentialite.md)) ;
   - domaine autorisé : `github.com`.
6. *Clients* → *Create client*, type **Desktop app**. Garder l'identifiant et le
   code secret (§2).

### Configurer rclone

Dans le dossier du projet, `nix develop` fournit `rclone`. Créer d'abord la
phrase secrète dans le gestionnaire de mots de passe : longue et aléatoire.

```bash
nix develop
export RCLONE_CONFIG=~/.config/rclone/domotic.conf
read -rp  "Identifiant client : " ID
read -rsp "Code secret : " SECRET; echo
read -rsp "Phrase secrète : " PHRASE; echo

# Ouvre le navigateur : choisir le compte Google et accepter.
rclone config create gdrive drive scope=drive.file client_id="$ID" client_secret="$SECRET" > /dev/null
# Dépôt chiffré, dans le dossier « domotic » du Drive.
rclone config create domotic crypt remote=gdrive:domotic password="$PHRASE" --obscure > /dev/null
unset SECRET PHRASE
```

Vérifier l'accès par un aller-retour :

```bash
echo essai | rclone rcat domotic:essai.txt && rclone cat domotic:essai.txt && rclone deletefile domotic:essai.txt
```

Sur le Drive, le dossier `domotic` ne doit montrer que des noms illisibles.

## 4. Installer sur le Pi

Fait le 2026-12-30 à 17h41 ; première sauvegarde en 20 s. L'ancienne version est
gardée sur le Pi dans `~/avant-sauvegarde`, avec l'ancien `web.toml`.

Envoyer le projet ([déploiement, §6](deploiement-pi.md)) et l'accès au Drive :

```bash
scp -p ~/.config/rclone/domotic.conf domotic-pi:rclone.conf
```

Puis sur le Pi. Le contrôleur n'est pas redémarré, seulement l'interface web :

```bash
sudo apt install -y rclone      # 1.60.1 dans Debian 13, version essayée
cd /opt/domotic
UV_PYTHON_DOWNLOADS=never uv sync --frozen --no-dev --extra web --extra pi

sudo useradd --system --home /var/lib/domotic-backup domotic-backup
sudo install -d -o domotic-backup -g domotic-backup /var/lib/domotic-backup
sudo install -m 600 -o domotic-backup -g domotic-backup ~/rclone.conf /var/lib/domotic-backup/rclone.conf && rm ~/rclone.conf
sudo cp config/backup.example.toml /etc/domotic/backup.toml

sudo cp deploy/domotic-backup.service deploy/domotic-backup.timer /etc/systemd/system/
sudo systemctl daemon-reload
```

**Après une panne de carte SD, restaurer d'abord les bases (§6)**, et n'activer
le timer qu'ensuite. Sinon, des bases presque vides remplaceraient dès le
lendemain la seule copie récente.

Première sauvegarde à la main, puis activation :

```bash
sudo systemctl start domotic-backup      # attend la fin
journalctl -u domotic-backup -n 20       # « sauvegarde réussie »
sudo systemctl enable --now domotic-backup.timer
systemctl list-timers domotic-backup.timer
```

Pour l'afficher sur la page d'accueil, ajouter à `/etc/domotic/web.toml`, section `[web]` :

```toml
backup_status = "/var/lib/domotic-backup/status.json"
```

puis `sudo systemctl restart domotic-web`.

## 5. Vérifier une sauvegarde (portable)

À faire à l'installation, puis de temps en temps : une sauvegarde jamais relue
n'est pas sûre.

```bash
nix develop
export RCLONE_CONFIG=~/.config/rclone/domotic.conf
rclone lsf -R --files-only --format tp domotic:version | sort   # la plus récente en dernier
V=AAAA-MM-JJ_commit                                             # dossier choisi
D=$(mktemp -d)
rclone copy "domotic:version/$V" "$D" && gunzip "$D"/*.gz
for f in "$D"/*.sqlite; do echo "$f : $(sqlite3 -readonly "$f" 'pragma integrity_check')"; done   # ok
sqlite3 -readonly "$D/journal.sqlite" "select count(*), max(ts_utc) from tick"
```

Si `domotic.conf` est perdu, le refaire (§3) avec le **même** identifiant client
et la **même** phrase secrète.

**Copie manuelle, sans le Drive** (en attendant l'installation, ou en secours) :

```bash
for b in journal zelec estimate; do
  ssh domotic-pi "sqlite3 -readonly /var/lib/domotic/$b.sqlite '.backup /tmp/$b.sqlite'"
  scp "domotic-pi:/tmp/$b.sqlite" "./$b-$(date +%F).sqlite"
done
```

## 6. Restaurer sur le Pi

Récupérer les fichiers comme au §5, puis les copier :
`scp "$D"/*.sqlite domotic-pi:`. Sur le Pi, l'arrêt du contrôleur ouvre le
Shelly : éviter les heures de chauffe.

```bash
sudo systemctl stop domotic-backup.timer domotic domotic-zelec
sudo install -d -o domotic -g domotic ~/bases-remplacees
sudo sh -c "mv /var/lib/domotic/*.sqlite* $HOME/bases-remplacees/"
sudo install -m 644 -o domotic -g domotic ~/journal.sqlite ~/zelec.sqlite ~/estimate.sqlite /var/lib/domotic/
sudo systemctl start domotic domotic-zelec domotic-backup.timer
```

Vérifier ensuite l'interface web, puis supprimer les copies.

## 7. Revenir à une version précédente

Le numéro du commit est dans le nom du dossier (§5). Les mesures faites depuis la
mise à jour restent dans la copie de la version quittée.

1. Lancer une sauvegarde : `ssh -t domotic-pi sudo systemctl start domotic-backup`,
   puis arrêter le timer : `ssh -t domotic-pi sudo systemctl stop domotic-backup.timer`.
2. Récupérer les bases de l'ancienne version (§5).
3. Sur le Pi, `cd /opt/domotic && git switch --detach <commit>`, puis `uv sync` et
   redémarrage des services ([déploiement, §9](deploiement-pi.md)).
4. Remettre la configuration de l'époque si son format a changé : elle est dans
   la table `config` du journal récupéré.
5. Restaurer les bases (§6), ce qui relance le timer.

Pour revenir à la dernière version : `git switch main` sur le Pi, puis comme une
mise à jour. Avant la version du 2027-01-02, la sauvegarde rangeait ses copies
autrement (par jour et par mois) : laisser alors le timer arrêté.

## 8. Dépannage

| Message | Cause probable | Remède |
|---|---|---|
| `invalid_grant`, `token expired` | Autorisation révoquée, inutilisée depuis 6 mois, ou application restée en *Testing* | `rclone config reconnect gdrive:` sur le portable (§3), puis recopier `rclone.conf` (§4) |
| `storageQuotaExceeded` | Drive plein | Faire de la place, ou supprimer d'anciennes versions : `rclone purge domotic:version/<version>` |
| `git : fatal: not a git repository` | Code copié sans son dépôt git | Refaire l'envoi ([déploiement, §6](deploiement-pi.md)) |
| `copie non terminée en 600 s` | Base devenue trop grosse pour être copiée entre deux écritures | Augmenter `copy_pages` |
| `base endommagée` | Carte SD en fin de vie, ou coupure de courant | Restaurer (§6), changer la carte |

**Pi perdu ou compromis** : retirer l'accès sur
<https://myaccount.google.com/connections>. L'accès ne donne que les fichiers créés
par la sauvegarde, pas le reste du Drive.
