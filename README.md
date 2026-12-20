# domotic — contrôleur solaire du chauffe-eau

Remplace le pilotage Monabee du ballon d'eau chaude. Quand la production solaire
rend la chauffe moins chère qu'en heures creuses, un Raspberry Pi 3 ferme un
Shelly Pro 1 qui lance la chauffe en journée. En fin de nuit, il complète en heures
creuses pour atteindre le temps de chauffe voulu.

Toutes les minutes : mesurer (heure, Enphase, Tempo), décider, commander, journaliser.

## Documentation

| Document | Contenu |
|---|---|
| [AGENT.md](AGENT.md) | **Avancement du projet** et consignes pour l'agent |
| [PLAN.md](PLAN.md) | Contexte, architecture, règles de décision, tests de validation |
| [docs/chauffe-eau.md](docs/chauffe-eau.md) | Journée type, lecture des décisions, réglages, pas d'eau chaude le matin |
| [docs/deploiement-pi.md](docs/deploiement-pi.md) | Installer et exploiter le Pi, configurer le Shelly, renouveler le jeton Enphase |
| [docs/interface-web.md](docs/interface-web.md) | Consulter et configurer depuis un navigateur ; installation sur le Pi |
| [docs/branchement-zelec.md](docs/branchement-zelec.md) | Brancher les compteurs Zélec sur le Pi n°2 (v2) |

## Démarrage sur le portable

```bash
nix develop            # ou direnv (.envrc fourni)
uv run pytest -q
```

Essai en simulation (`dry_run = true` : décide et journalise sans rien commander) :

```bash
cp config/config.example.toml config.toml
# dans config.toml : token_file = "<chemin absolu du jeton>", journal = "./journal.sqlite",
#   [manual] file = "./manual.json"
uv run domotic --config config.toml --once     # un cycle ; sans --once : en continu
sqlite3 journal.sqlite "select ts_utc, pv_w, tempo, on_wanted, reason, error from tick order by ts_utc desc limit 10"
```

## Code (`src/domotic/`)

| Module | Rôle |
|---|---|
| `main.py` | Boucle principale |
| `water_heater.py` | Décision : temps de chauffe, heures creuses, seuils selon les prix, durées minimales, Tempo, sûretés |
| `enphase.py` | Production lue sur la passerelle Enphase |
| `tempo.py` | Couleur Tempo du jour, décompte de la saison |
| `ntp.py` | Contrôle de l'heure auprès d'un serveur NTP |
| `manual.py` | Marche ou arrêt forcé, demandé par l'interface web |
| `shelly.py` | Commande du Shelly, avec chien de garde |
| `journal.py` | Journal SQLite des mesures et décisions |
| `config.py` | Chargement de la configuration TOML |
| `web/` | Interface web (programme séparé) |
| `zelec.py` | Compteurs Zélec par impulsions, index journalier (v2) |

## Avertissement

Ce logiciel commande un contacteur de puissance en 230 V. Les travaux dans le
tableau électrique se font hors tension et relèvent d'un électricien qualifié,
dans le respect de la norme NF C 15-100. Le logiciel est fourni sans aucune
garantie : vous restez responsable de votre installation, de son
fonctionnement et de sa sûreté, y compris si le ballon ne chauffe plus.

Projet personnel, sans lien avec Monabee ni avec Kero.

## Licence

GNU AGPL version 3 ou ultérieure, voir [LICENSE](LICENSE). Copyright © 2026
Julien Zoubian.
