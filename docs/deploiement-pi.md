# Déployer le contrôleur sur le Raspberry Pi n°1

Procédure suivie le 2026-12-20, de la carte SD vierge au service en
**simulation** (`dry_run = true`). Elle permet de refaire l'installation à
l'identique, par exemple après une panne de carte SD.

## 1. Installation de référence

| Élément | Valeur |
|---|---|
| Matériel | Raspberry Pi 3 Model B Rev 1.2, microSD 64 Go |
| Système | Raspberry Pi OS Lite 64 bits, image du 2026-12-18 (Debian 13 Trixie) |
| Python | 3.13.5, celui du système |
| uv | 0.9.30, dans `/usr/local/bin` |
| Nom d'hôte / utilisateur | `domotic-pi` / `zoubian` (SSH par clé uniquement) |
| Réseau | Ethernet, `192.168.1.250` (réservé dans la box pour la MAC du Pi) ; Wi-Fi coupé |
| Configuration | `config/config.example.toml` avec `retry_s = 3600` et `dry_run = false`, empreinte `2a9e76b182c4` (2026-12-20, 20h21) |
| Jeton Enphase | expire le 2027-12-06 |

| Emplacement sur le Pi | Contenu |
|---|---|
| `/opt/domotic` | Code et environnement `.venv` (propriétaire `zoubian`) |
| `/etc/domotic/controller/config.toml` | Configuration active. Modifiable depuis l'[interface web](interface-web.md), qui s'installe ensuite |
| `/etc/domotic/enphase.token` | Jeton Enphase, lisible par `domotic` seulement (mode 600) |
| `/etc/domotic/shelly.password` | Mot de passe du Shelly, lisible par `domotic` seulement (mode 600) (§11) |
| `/var/lib/domotic/journal.sqlite` | Mesures et décisions, créé par le service |
| `/etc/systemd/system/domotic.service` | Service, lancé sous l'utilisateur système `domotic` |

## 2. Clé SSH (portable)

```bash
ssh-keygen -t ed25519 -f ~/.ssh/id_ed25519_domotic -C domotic
cat ~/.ssh/id_ed25519_domotic.pub
```

## 3. Flasher la carte SD (portable)

Il faut **Raspberry Pi Imager 2.x** : la version 1.9.6 de nixos-25.11 ne sait
pas préconfigurer Trixie. Imager efface toute la carte et refait les
partitions, il n'y a rien à préparer.

```bash
IMAGER=$(nix build --no-link --print-out-paths github:NixOS/nixpkgs/nixos-26.05#rpi-imager)
sudo -E env QT_QUICK_BACKEND=software $IMAGER/bin/rpi-imager
```

Dans Imager :

- modèle : Raspberry Pi 3 ;
- système : *Raspberry Pi OS (other)* → *Raspberry Pi OS Lite (64-bit)* ;
- stockage : la carte SD, **en vérifiant sa taille** ;
- personnalisation : nom d'hôte `domotic-pi`, utilisateur `zoubian`, fuseau
  `Europe/Paris`, clavier `fr`, SSH par clé publique (clé du §2), pas de Wi-Fi.

Laisser la vérification se terminer.

## 4. Réseau

1. Brancher le câble Ethernet, puis l'alimentation, et attendre quelques minutes.
2. Dans la box, réserver `192.168.1.250` pour la MAC Ethernet du Pi. La box
   l'affiche dans la liste des appareils connectés ; sur le Pi :
   `cat /sys/class/net/eth0/address`. Avec un autre Pi, la MAC change.
3. Sur le portable, ajouter à `~/.ssh/config` :

   ```
   Host domotic-pi
     HostName 192.168.1.250
     User zoubian
     IdentityFile ~/.ssh/id_ed25519_domotic
     IdentitiesOnly yes
   ```

4. Si le Wi-Fi a été configuré, le couper. Le réglage survit aux redémarrages :

   ```bash
   ssh -t domotic-pi 'sudo nmcli radio wifi off && nmcli radio wifi'
   ```

## 5. Préparer le système (Pi)

```bash
sudo apt update && sudo apt full-upgrade -y
sudo apt install -y git sqlite3
curl -LsSf https://astral.sh/uv/0.9.30/install.sh | sudo env UV_INSTALL_DIR=/usr/local/bin sh
sudo useradd --system --home /opt/domotic domotic
sudo install -d -o $USER /opt/domotic
git init -b main /opt/domotic
git -C /opt/domotic config receive.denyCurrentBranch updateInstead   # un envoi met aussi les fichiers à jour
sudo install -d /etc/domotic/controller
sudo reboot
```

Le Pi 3 n'a pas d'horloge sauvegardée : son heure est fausse après une coupure
de courant, jusqu'à la réponse d'un serveur NTP. Le contrôleur démarre sans
attendre mais vérifie l'heure à chaque cycle ; d'ici là, seule la marche forcée chauffe.

## 6. Envoyer le projet et le jeton (portable)

```bash
cd ~/Workspace/perso/domotic
git push domotic-pi:/opt/domotic main
scp -p ~/.config/enphase.token domotic-pi:enphase.token
```

L'envoi va directement du portable au Pi, sans passer par GitHub. Seuls les commits
partent. Il est refusé si un fichier du projet a été modifié sur le Pi :
`git -C /opt/domotic status` montre lequel. La version installée se lit avec
`git -C /opt/domotic log -1`.

## 7. Installer le service (Pi)

```bash
cd /opt/domotic
UV_PYTHON_DOWNLOADS=never uv sync --frozen --no-dev --extra web --extra pi
sudo install -m 600 -o domotic ~/enphase.token /etc/domotic/enphase.token && rm ~/enphase.token
sudo cp config/config.example.toml /etc/domotic/controller/config.toml
sudo cp deploy/domotic.service /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable --now domotic
```

`UV_PYTHON_DOWNLOADS=never` impose le Python du système. Un Python téléchargé
par uv irait dans un dossier personnel, que l'utilisateur `domotic` ne pourrait
pas forcément lire.

## 8. Vérifier

```bash
timedatectl                       # System clock synchronized: yes
systemctl status domotic          # active (running)
journalctl -u domotic -n 20       # « SIMULATION »
sqlite3 -readonly /var/lib/domotic/journal.sqlite \
  "select ts_utc, pv_w, tempo, on_wanted, reason, error from tick order by ts_utc desc limit 5"
```

On attend une ligne par minute, avec `error` vide. Les heures du journal SQLite
sont en UTC.

Le journal système (`journalctl`) est gardé en mémoire (`Storage=volatile`) :
il est perdu à chaque redémarrage. Le journal SQLite, lui, est conservé.

État relevé le 2026-12-20 entre 12h07 et 12h47 :

| Contrôle | Résultat |
|---|---|
| Service actif et activé au démarrage, aucun redémarrage intempestif | OK |
| Heure synchronisée, fuseau Europe/Paris | OK |
| Lecture Enphase (1336 à 1458 W) et Tempo (bleu) | OK, aucune erreur sur les 43 premiers cycles |
| Code du Pi identique à celui du portable | OK |
| Alimentation (`vcgencmd get_throttled` = `0x0`), température 38 °C | OK |
| Reprise automatique après un redémarrage du Pi (12h46) | OK : service lancé 43 s après le démarrage, dès l'heure NTP obtenue ; journal conservé |
| Réservation DHCP dans la box | OK |

Pour refaire le test de reprise : `sudo reboot`, attendre deux minutes, puis relancer les
commandes ci-dessus. De nouvelles lignes doivent apparaître sans intervention.

## 9. Exploitation

**Mettre à jour le code.** Lancer les tests, puis sauvegarder les bases sous la
version encore en service, pour pouvoir y revenir
([sauvegarde, §7](sauvegarde.md)) :

```bash
ssh -t domotic-pi sudo systemctl start domotic-backup
```

Refaire le `git push` du §6, puis :

```bash
ssh -t domotic-pi 'cd /opt/domotic && UV_PYTHON_DOWNLOADS=never uv sync --frozen --no-dev --extra web --extra pi && sudo systemctl restart domotic'
```

Si `deploy/domotic.service` a changé, le recopier et lancer
`sudo systemctl daemon-reload` avant le redémarrage du service.

**Passer à la version du 2026-12-20 (heures creuses, prix, NTP).** Fait le
2026-12-20 à 19h55 ; l'ancienne version est gardée sur le Pi dans `~/avant-maj`. Le fichier de
configuration change de format : `on_threshold_w` et `off_threshold_w`
disparaissent, de nouvelles sections apparaissent. L'installer avant de redémarrer.
Après l'envoi du code, sur le Pi :

```bash
diff /etc/domotic/controller/config.toml /opt/domotic/config/config.example.toml
sudo cp -p /etc/domotic/controller/config.toml ~/config-avant.toml
sudo install -m 644 -o domotic-web /opt/domotic/config/config.example.toml /etc/domotic/controller/config.toml
# Reporter les réglages faits sur le Pi (retry_s = 3600 au 2026-12-20).
sudo cp /opt/domotic/deploy/domotic.service /etc/systemd/system/ && sudo systemctl daemon-reload
sudo systemctl restart domotic && sudo systemctl restart domotic-web
```

En attendant le redémarrage, l'ancien contrôleur refuse le nouveau fichier et garde
sa configuration. Pour revenir en arrière : remettre l'ancien code et
`config-avant.toml`.

**Passer à la version « temps de chauffe ».** Fait le 2026-12-20 à 20h21 ;
l'ancienne version est gardée sur le Pi dans `~/avant-chauffe`. Deux paramètres s'ajoutent à
`[water_heater]` : `heating_target_min` et `heating_day_start`. Le nouveau code
refuse de démarrer sans eux, alors que l'ancien les ignore : compléter
`config.toml` **avant** de redémarrer les deux services.

**Passer à la version « arrêt solaire au temps de chauffe atteint ».** Fait le
2026-12-30 à 10h52 ; l'ancienne version est gardée sur le Pi dans
`~/avant-arret-solaire`. La configuration ne change pas. Redémarrer les deux
services.

**Ajouter les compteurs Zélec.** Procédure dans
[branchement-zelec.md](branchement-zelec.md), §7. Fait le 2026-12-30
à 12h58 ; l'ancienne version est gardée sur le Pi dans
`~/avant-zelec`, avec l'ancien `web.toml`. `uv sync` désinstalle les extras
qu'on ne lui cite pas : garder `--extra web --extra pi` à chaque mise à jour.

**Passer à la version « excédent mesuré ».** Fait le 2027-01-02 à 14h48 ;
l'ancienne version et sa configuration sont gardées sur le Pi dans
`~/avant-excedent`. Le nouveau code
refuse de démarrer sans `resale` (`[prices]`) ni la section `[surplus]`, que
l'ancien ignore : compléter `config.toml` **avant** de redémarrer, d'après
`config/config.example.toml`. `house_load_w` ne sert plus. Redémarrer ensuite
`domotic`, puis `domotic-web` (le premier crée la table `surplus` que lit le
second). `domotic-zelec` n'a pas à redémarrer. Dans `zelec.toml`,
`surplus_window_min` ne sert plus. Vérifier, entre 9h et 17h hors jour rouge,
que la raison affichée n'est pas `excédent inconnu (compteurs)`.

**Passer à la version « marches du ballon ».** Fait le 2027-01-02 à 16h04 ;
l'ancienne version, `zelec.toml` et `estimate.sqlite` sont gardés sur le Pi dans
`~/avant-marches`. Seule l'estimation change, `domotic` n'a pas à redémarrer. Elle
refuse de démarrer sans `max_heating_min` (`[estimate]` de
`/etc/domotic/zelec.toml`), que l'ancienne ignore : l'ajouter d'abord, d'après
`config/zelec.example.toml` ; `max_house_spread_w` et `min_night_heating_min` ne
servent plus. Lancer ensuite `sudo systemctl start domotic-estimate` pour
recalculer les 30 derniers jours, puis redémarrer `domotic-web`, qui lit le même
fichier.

**Passer à la version « médiane des marches ».** Fait le 2027-01-02 à 16h20 ;
l'ancienne version, `config.toml` et `estimate.sqlite` sont gardés sur le Pi dans
`~/avant-mediane`. Aucun paramètre nouveau. `heater_power_w` est passé de 3000 à
2400 W sur le Pi, pour centrer le tri des marches (à 30 % près) sur la puissance
réelle du ballon ; l'exemple garde 3000 W : reporter ce réglage si on le recopie.
Après l'envoi du code, lancer `sudo systemctl start domotic-estimate`, puis redémarrer
`domotic` et `domotic-web`.

**Passer à la version « temps de chauffe ajusté ».** Fait le 2027-01-02 à 16h44 ;
l'ancienne version, `config.toml`, `zelec.toml` et `estimate.sqlite` sont gardés sur
le Pi dans `~/avant-ajustement`. Le nouveau code refuse de démarrer sans `heating_step_min` ni `heating_floor_min` (`[water_heater]`), que
l'ancien ignore : compléter `config.toml` **avant** de redémarrer, d'après
`config/config.example.toml`. Lancer ensuite `sudo systemctl start domotic-estimate`,
qui enregistre la valeur de départ : le premier ajustement a lieu le lendemain à 6h.
Redémarrer `domotic`, puis `domotic-web`. Vérifier le temps visé et sa raison dans
le panneau Chauffe-eau.

**Passer à la version « une sauvegarde par version », déployée par git.** Fait le
2027-01-02 à 17h10 ; l'ancien `backup.toml` et l'ancien service sont gardés sur le
Pi dans `~/avant-versions`. Installer `git` et régler le dépôt (§5) avant
l'envoi. Recopier ensuite `config/backup.example.toml` et
`deploy/domotic-backup.service` : le nouveau code refuse de démarrer sans
`repository`. Aucun service à redémarrer. Les anciens dossiers `jour/` et `mois/` du
Drive ont été supprimés après relecture des nouvelles copies.

**Passer à la version « couleur du lendemain à 11h ».** Fait le 2027-01-02
à 17h25 ; l'ancien `config.toml` est gardé sur le Pi dans `~/avant-tempo-11h`. Le
nouveau code refuse de démarrer sans `tomorrow_from` (`[tempo]`), que l'ancien
ignore : compléter `config.toml` **avant** de redémarrer, d'après
`config/config.example.toml`. Redémarrer ensuite `domotic`, puis `domotic-web`.

**Passer à la version « historique ».** Fait le 2027-01-02
à 17h43. Aucun paramètre nouveau.
Après l'envoi du code, lancer `sudo systemctl start domotic-estimate`, qui
enregistre le bilan de toutes les journées passées, puis redémarrer `domotic-web`.
`domotic` n'a pas à redémarrer. Vérifier `http://192.168.1.250:8080/historique`.

**Changer la configuration.** Modifier `/etc/domotic/controller/config.toml` : le
contrôleur l'applique au cycle suivant, sans redémarrage du service. Une version
invalide est refusée et signalée dans le journal système ; la précédente reste
active. Chaque version appliquée est enregistrée dans la table `config` du journal. Un envoi du code ne touche pas à ce fichier.

**Renouveler le jeton Enphase** (avant le 2027-12-06). En obtenir un sur
`entrez.enphaseenergy.com`, le copier avec le `scp` du §6, puis refaire la ligne
`sudo install …` du §7. Le service le relit à chaque cycle, sans redémarrage. Il prévient dans
le journal système 30 jours avant l'expiration.

**Sauvegarder et restaurer les bases** : [sauvegarde.md](sauvegarde.md).

## 10. Passer en commande réelle

Seulement après le passage de l'électricien.

Shelly relevé le 2026-12-20 : `192.168.1.248` en Ethernet (DHCP), adresse
réservée dans la box pour sa MAC. Celle-ci figure dans la liste des appareils
de la box, et dans le champ `mac` de
`curl http://<ip-shelly>/rpc/Shelly.GetDeviceInfo`. Son modèle déclaré est
`SPSW-201XE15UL`, et non la référence `…16EU` du [plan, §4](../PLAN.md) ;
étiquette vérifiée avant la pose, et chauffe du ballon constatée en fermant le
Shelly depuis son interface web.

Configurer d'abord le Shelly (fait le 2026-12-20, firmware 1.3.3) :

- IP fixe (réservation DHCP sur la box) ;
- état au démarrage **éteint** (`Switch` → *Power on default* : *Off*) ;
- entrée SW détachée du relais (`in_mode = detached`) : rien n'y est branché ;
- point d'accès Wi-Fi (ouvert, sans mot de passe) et Bluetooth coupés ;
- cloud Shelly désactivé ; mise à jour du firmware faite une fois.

Puis activer la commande (fait le 2026-12-20 à 19h57 ; les tests de l'étape 3 restent à faire) :

1. Dans `/etc/domotic/controller/config.toml`, renseigner `host` dans `[shelly]` et mettre
   `dry_run = false`.
2. Lancer `sudo systemctl restart domotic` : le journal système doit afficher
   « COMMANDE RÉELLE ».
3. Faire les tests de validation du [plan, §8](../PLAN.md), en commençant par le
   chien de garde (test n° 5) : **débrancher le câble réseau du Pi** pendant que
   le Shelly est fermé ; il doit se rouvrir en moins de `watchdog_s`. Un
   `systemctl stop` ne teste pas le chien de garde : le contrôleur ouvre
   lui-même le Shelly en s'arrêtant.

## 11. Protéger le Shelly par un mot de passe

Fait le 2027-01-02 vers 18h15. Vérifié par une marche forcée de 8 min, à 18h24 :
commande sans mot de passe refusée (401), aucune erreur `shelly:`, consommation de la
maison passée de 650 à 3100 W environ.

Sans mot de passe, tout appareil du réseau local peut lancer la chauffe sans
passer par le code de l'interface. **Installer le code et le fichier avant
d'activer le mot de passe** : sinon les commandes sont refusées et le ballon ne
chauffe plus, nuit comprise. Le faire hors d'une chauffe et avant 22h, car le
redémarrage ouvre le Shelly.

**1. Créer le mot de passe (portable)** et l'enregistrer dans le gestionnaire de
mots de passe : il sert aussi à ouvrir l'interface du Shelly quand le Pi est en panne.

```bash
python3 -c 'import secrets; print(secrets.token_hex(16))'
```

**2. Mettre à jour le code**, sans redémarrer : sauvegarde, `git push` et
`uv sync` du §9. Aucune dépendance nouvelle.

**3. Déposer le mot de passe (Pi).** `read -rs` ne l'affiche pas et ne le laisse
pas dans l'historique :

```bash
read -rs PW        # coller le mot de passe, puis Entrée
printf '%s\n' "$PW" | sudo install -m 600 -o domotic /dev/stdin /etc/domotic/shelly.password; unset PW
sudo -u domotic wc -c /etc/domotic/shelly.password    # 33
```

**4. Configurer et redémarrer (Pi).** Dans la section `[shelly]` de
`/etc/domotic/controller/config.toml`, ajouter :

```toml
password_file = "/etc/domotic/shelly.password"
```

Puis recopier les services, qui cachent ce fichier aux autres programmes :

```bash
cd /opt/domotic
sudo cp deploy/domotic-{web,zelec,estimate,backup}.service /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl restart domotic domotic-web domotic-zelec
```

Attendre deux minutes et vérifier que la colonne `error` (requête du §8) ne
contient pas `shelly:`. À ce stade, le Shelly n'a pas encore de mot de passe.

**5. Activer le mot de passe.** Dans `http://192.168.1.248`, *Settings* →
*Authentication* : activer et coller le mot de passe.

**6. Vérifier.** La première commande doit répondre 401, la seconde donner l'état
du Shelly après saisie du mot de passe :

```bash
curl -i "http://192.168.1.248/rpc/Switch.GetStatus?id=0"
curl --digest -u admin "http://192.168.1.248/rpc/Switch.GetStatus?id=0"
```

Attendre deux minutes : toujours pas d'erreur `shelly:` dans le journal. Lancer
ensuite une marche forcée depuis l'interface, constater la fermeture du Shelly
(`"output": true`), puis revenir en automatique. Contrôler le lendemain la chauffe de nuit.

**Revenir en arrière** : désactiver l'authentification au même endroit. Le
contrôleur continue sans changement, `password_file` peut rester.

**Changer le mot de passe** : refaire l'étape 3, puis aussitôt le changer dans
le Shelly. Le fichier est relu à chaque commande, sans redémarrage.

**Mot de passe perdu** : il est lisible sur le Pi,
`sudo cat /etc/domotic/shelly.password`. Sinon, réinitialiser le Shelly (voir sa
notice) et refaire sa configuration (§10).

**Firmware 2.0 ou plus** : ne pas l'installer sans revoir `shelly.py`. Il limite
le nombre de `nonce` en cours, alors que le contrôleur en demande un par commande.

## 12. Problèmes rencontrés

| Symptôme | Solution |
|---|---|
| Imager s'arrête avec `EGL not available` / `Failed to initialize graphics backend for OpenGL` | `QT_QUICK_BACKEND=software` (§3) |
| Carte SD non détectée par le lecteur intégré du portable (Realtek RTS525A) | Réinsérer la carte. Elle a été vue au second essai, après désactivation de la veille du lecteur : `echo on \| sudo tee /sys/bus/pci/devices/0000:00:1c.0/power/control /sys/bus/pci/devices/0000:73:00.0/power/control`. Cause non établie : veille ou mauvais contact |
| Deux adresses IP pour un seul Pi | Ethernet et Wi-Fi actifs en même temps : couper le Wi-Fi (§4) |
