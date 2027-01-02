# Interface web

Consulter les mesures et modifier quelques paramètres depuis un navigateur,
d'abord pensé pour un téléphone. Programme séparé du contrôleur (`domotic-web`) :
son arrêt ne change rien à la chauffe.

**État : prototype installé sur le Pi n°1 le 2026-12-20**, à l'adresse
`http://192.168.1.250:8080`.

## 1. Fonctionnement

- **Affichage** : lu dans le journal SQLite, et dans les bases des compteurs
  Zélec si `zelec_config` est renseigné dans `web.toml`. L'interface n'interroge ni
  l'Envoy, ni l'API Tempo, ni le Shelly. La page s'actualise chaque minute.
- **Modification** : écrite dans le `config.toml` du contrôleur, après les mêmes
  contrôles que lui. Il l'applique au cycle suivant (une minute au plus). Il
  ouvre alors le Shelly et attend la durée minimale d'arrêt avant une chauffe solaire.
- **Code à 6 chiffres** : demandé à chaque enregistrement, jamais pour consulter.
  Après 5 codes faux de suite, les modifications sont bloquées 5 minutes
  (réglable dans `web.toml`).

| Panneau | Affiché | Modifiable |
|---|---|---|
| Accueil | Décision en cours, temps de chauffe cumulé, état du serveur NTP, résumé des autres panneaux, dernière [sauvegarde](sauvegarde.md) si `backup_status` est renseigné dans `web.toml` | — |
| Chauffe-eau | Décision, temps de chauffe cumulé depuis 6h, temps visé et raison du dernier ajustement, début prévu du complément de nuit, commande manuelle en cours, état du serveur NTP, réglages ; prévisions de l'excédent minimal et du temps de chauffe, avec leur historique | `heating_target_min`, marche forcée, arrêt forcé, retour en automatique |
| Suivi (`/suivi`, ex-Enlighten) | Production Enlighten, production et consommation des compteurs Zélec, excédent mesuré et excédent minimal appliqués par le contrôleur, courbes du jour avec la production à partir de laquelle chauffer est rentable, micro-onduleurs, échéance du jeton, dernière erreur | `max_report_age_min` |
| Tempo | Couleurs du jour et du lendemain, jours blancs et rouges passés dans la saison, jours précédents, dernière erreur | `retry_s`, `unknown_tempo_is_red_months` |
| Tarifs | Prix d'achat par couleur, prix de rachat du surplus, excédent à partir duquel la chauffe est rentable | Les six prix d'achat et le prix de rachat |

**Historique** (`/historique`, lien sur l'accueil). Quatre onglets : jours, semaines,
mois, années ; « Avant » et « Après » pour se déplacer. Chaque point est une période :

- **énergie** : total en kWh de la production (Enlighten et mesurée) et de la
  consommation mesurée ;
- **puissance du ballon** : la mesure du jour, ou la médiane de la période ;
- **temps de chauffe prévu** : la prévision du jour, ou la moyenne de la période.

Une période en cours ou mesurée en partie a un total trop bas : la part du temps
couverte par les compteurs est donnée au toucher et dans le tableau. Le total Enlighten
est calculé d'après les puissances remontées, sans combler les trous de plus de 30 min.

**Marche et arrêt forcés.** L'interface écrit un fichier (`[manual] file`) que le
contrôleur relit à chaque cycle : effet en une minute au plus. La marche forcée
dure 4 h au plus (`max_on_h`). Elle passe outre les jours rouges et
l'absence de réponse NTP : c'est le secours en cas de coupure d'Internet. L'arrêt
forcé supprime aussi la chauffe de nuit.

**Jours blancs et rouges.** Le décompte part du relevé inscrit dans `[tempo]`
(`count_date`), puis ajoute les jours du journal, aujourd'hui compris. Il repart de zéro le
1er septembre. Une journée sans couleur enregistrée (Pi éteint) est signalée :
corriger alors le relevé d'après <https://www.api-couleur-tempo.fr/api/stats>.

Les adresses, les réglages du Shelly et `dry_run` ne sont pas modifiables ici.

**Accès** : réseau de la maison, ou VPN WireGuard de la box. Ne jamais ouvrir le
port 8080 sur Internet : la page est en HTTP et le code est court.

## 2. Essai sur le portable

Avec un `config.toml` local (voir le [README](../README.md)) et le contrôleur lancé :

```bash
cp config/web.example.toml web.toml
# dans config.toml : [manual] file = "./manual.json"
# dans web.toml : controller_config = "./config.toml", pin_file = "./web.pin"
(umask 077; read -rsp "Code : " c; echo "$c" > web.pin)
uv run domotic-web --config web.toml     # http://localhost:8080
```

## 3. Installer sur le Pi

La configuration du contrôleur passe dans `/etc/domotic/controller/`, seul
dossier où l'utilisateur système `domotic-web` peut écrire. Il ne peut pas lire
le jeton Enphase.

Envoyer le projet ([déploiement, §6](deploiement-pi.md)), puis sur le Pi :

```bash
cd /opt/domotic
UV_PYTHON_DOWNLOADS=never uv sync --frozen --no-dev --extra web --extra pi
sudo useradd --system --home /opt/domotic domotic-web
sudo install -d -o domotic-web /etc/domotic/controller

# La configuration en place était l'exemple non modifié : repartir du nouvel exemple.
# Sinon, reporter d'abord ses réglages dans la copie.
sudo install -m 644 -o domotic-web config/config.example.toml /etc/domotic/controller/config.toml

sudo cp config/web.example.toml /etc/domotic/web.toml
sudo install -m 600 -o domotic-web /dev/null /etc/domotic/web.pin
read -rsp "Code : " c; echo "$c" | sudo tee /etc/domotic/web.pin > /dev/null

sudo cp deploy/domotic.service deploy/domotic-web.service /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl restart domotic
sudo systemctl enable --now domotic-web
```

Vérifier : `systemctl status domotic domotic-web`, puis
`http://192.168.1.250:8080` depuis le téléphone. Une fois l'ensemble validé,
supprimer l'ancien `/etc/domotic/config.toml`.

**Lire le code** (depuis le portable) :
`ssh domotic-pi 'sudo cat /etc/domotic/web.pin'`.

**Changer le code** : réécrire `/etc/domotic/web.pin` (6 chiffres). Le nouveau
code est pris en compte tout de suite, sans redémarrage.

## 4. Ajouter un sous-système

1. Le contrôleur enregistre ses mesures dans le journal (`journal.py`) ; un
   programme séparé écrit dans sa propre base (`zelec.py`).
2. `web/readings.py` les lit.
3. `web/settings.py` déclare les paramètres modifiables, avec leurs bornes.
4. `web/pages.py` : une fonction de rendu et une ligne dans `PANELS` ; courbes
   avec `web/chart.py`.
5. Valeur à suivre sur des années : un bilan par jour (`energy.py`), affiché par `web/history.py`.
