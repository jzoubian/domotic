# domotic — contrôleur solaire du chauffe-eau

Un Raspberry Pi décide, chaque minute, s'il faut faire chauffer le ballon d'eau
chaude. Il chauffe en journée quand les panneaux solaires produisent assez pour
que ce soit moins cher que la nuit. En fin de nuit, il complète en heures
creuses pour que l'eau soit chaude le matin.

Le projet remplace le boîtier Monabee, dont le service s'arrête fin 2026. Tout
fonctionne à la maison, sans cloud ni abonnement. Seule une sauvegarde chiffrée
des mesures est prévue à l'extérieur.

## Comment ça marche

```mermaid
flowchart LR
    pv["Panneaux solaires"] --> meters["Compteurs électriques<br>(production, maison)"]
    meters --> pi["Raspberry Pi<br>(décide)"]
    tempo["Couleur Tempo du jour<br>(Internet)"] --> pi
    ntp["Heure vérifiée<br>(serveur NTP)"] --> pi
    pi --> shelly["Shelly<br>(relais)"] --> contactor["Contacteur"] --> heater["Ballon"]
```

Toutes les minutes, le Pi **mesure** l'excédent solaire, la couleur Tempo et l'heure,
**décide**, **commande** le relais, puis **note** sa décision et sa raison dans
un journal.

- **Le jour** : chauffe si l'excédent solaire (production moins consommation de la
  maison) dépasse un seuil calculé d'après les prix d'achat et de rachat, et s'arrête
  une fois atteint le temps de chauffe visé. Jamais en heures pleines un
  jour rouge.
- **La nuit** : chauffe juste ce qui manque pour atteindre le temps visé, le plus
  tard possible. Ce temps part de 3 h et s'ajuste de 5 min par jour, selon que le
  thermostat du ballon a coupé ou non.
- **En cas de doute** (mesure absente, heure incertaine, Pi arrêté), le relais
  s'ouvre et le ballon ne chauffe pas. Une **marche forcée** dans l'interface web
  sert de secours.
- Le thermostat du ballon coupe de lui-même quand l'eau est chaude : pas besoin
  de sonde.

Une interface web, pensée pour le téléphone, montre l'état et permet quelques
réglages.

## Vocabulaire

| Terme | Sens |
|---|---|
| Heures creuses | Plage de nuit (22h–6h) où l'électricité est moins chère |
| Tempo | Offre EDF : chaque jour est bleu, blanc ou rouge. Les jours rouges, les heures pleines coûtent environ 4 fois plus cher |
| Passerelle Enphase (Envoy) | Boîtier qui remonte la production des panneaux solaires ; affichée, sans effet sur la chauffe |
| Shelly Pro 1 | Relais piloté par le réseau local, qui alimente la bobine du contacteur |
| Contacteur | Interrupteur de puissance du ballon ; son sélecteur « 1 » force la chauffe sans le Pi |
| Simulation (`dry_run`) | Le contrôleur décide et journalise sans commander le Shelly |

## Par où commencer

| Vous voulez… | Lire |
|---|---|
| Comprendre ce que fait le chauffe-eau, lire ses décisions, réagir si l'eau est froide | [docs/chauffe-eau.md](docs/chauffe-eau.md) |
| Utiliser l'interface web | [docs/interface-web.md](docs/interface-web.md) |
| Installer ou mettre à jour le Raspberry Pi, configurer le Shelly | [docs/deploiement-pi.md](docs/deploiement-pi.md) |
| Sauvegarder les données, ou les restaurer | [docs/sauvegarde.md](docs/sauvegarde.md) |
| Connaître le contexte, les choix et leurs raisons, les tests de validation | [PLAN.md](PLAN.md) |
| Savoir où en est le projet | [AGENT.md](AGENT.md), section Statut |
| Brancher les compteurs électriques Zélec et installer leur lecture | [docs/branchement-zelec.md](docs/branchement-zelec.md) |

## Essayer sur un ordinateur

Prérequis : [Nix](https://nixos.org) (fournit `uv`, Python et `sqlite3`), ou ces outils installés
autrement.

```bash
nix develop            # ou direnv (.envrc fourni)
uv run pytest -q       # tests de la logique de décision
```

Essai en simulation, avec une vraie passerelle Enphase et un jeton d'accès :

```bash
cp config/config.example.toml config.toml
# dans config.toml : token_file = "<chemin absolu du jeton>", journal = "./journal.sqlite",
#   [manual] file = "./manual.json" ; sans compteurs Zélec, l'excédent reste inconnu et le soleil ne chauffe pas
uv run domotic --config config.toml --once     # un cycle ; sans --once : en continu
sqlite3 journal.sqlite "select ts_utc, pv_w, tempo, on_wanted, reason, error from tick order by ts_utc desc limit 10"
```

## Code (`src/domotic/`)

Le contrôleur n'utilise que la bibliothèque standard de Python.

| Module | Rôle |
|---|---|
| `main.py` | Boucle principale : mesurer, décider, commander, journaliser |
| `water_heater.py` | Décision : temps de chauffe, heures creuses, seuils selon les prix, durées minimales, Tempo, sûretés |
| `surplus.py` | Excédent mesuré par les compteurs Zélec, ballon déduit |
| `enphase.py` | Production lue sur la passerelle Enphase (affichage) |
| `tempo.py` | Couleur Tempo du jour, décompte de la saison |
| `ntp.py` | Contrôle de l'heure auprès d'un serveur NTP |
| `manual.py` | Marche ou arrêt forcé, demandé par l'interface web |
| `shelly.py` | Commande du Shelly, avec chien de garde |
| `journal.py` | Journal SQLite des mesures et décisions |
| `config.py` | Chargement de la configuration TOML |
| `web/` | Interface web (programme séparé) |
| `zelec.py` | Compteurs Zélec par impulsions, un relevé par minute (programme séparé, lu par le contrôleur) |
| `estimate.py` | Puissance du ballon, temps de chauffe effectif et ajustement du temps visé d'après les compteurs, chaque jour à 6h |
| `energy.py` | Bilan d'énergie par jour, enregistré à 6h par `estimate.py`, pour l'historique |
| `target.py` | Temps de chauffe visé du jour, lu par le contrôleur ; le réglage à défaut |
| `backup.py` | Sauvegarde quotidienne des bases, envoyée chiffrée par rclone (programme séparé) |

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
