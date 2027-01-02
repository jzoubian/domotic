# Chauffe-eau : fonctionnement et suivi

Ce que fait le contrôleur au fil d'une journée, comment lire ses décisions, où
le régler et que faire si l'eau est froide. Les règles et leurs raisons sont
dans le [plan, §7](../PLAN.md) ; le code de la décision est dans
`src/domotic/water_heater.py`.

## 1. Une journée type

Avec les réglages de `config/config.example.toml` (heure locale), et un temps
visé de 3 h, sa valeur de départ :

| Heure | Ce qui se passe |
|---|---|
| 6h00 | Le temps de chauffe cumulé repart de zéro (`heating_day_start`), et le temps visé est ajusté de 5 min |
| 9h00 – 17h00 | Chauffe solaire possible (`window_start`, `window_end`), sauf un jour rouge : le Shelly se ferme quand l'excédent (production moins maison), moyenné sur 15 min, dépasse le seuil de marche, et se rouvre sous l'excédent minimal, ou dès que le cumul atteint le temps visé |
| 17h00 | Fin de la chauffe solaire, immédiate |
| 22h10 – 5h50 | Heures creuses, marges de 10 min retirées (`offpeak_ranges`, `offpeak_margin_min`) |
| fin de nuit | Le Shelly se ferme le temps de compléter le temps visé, et se rouvre à 5h50 |

Début du complément de nuit, selon la chauffe solaire du jour :

| Chauffe solaire | Complément de nuit |
|---|---|
| aucune | 2h50 – 5h50 |
| 1 h | 3h50 – 5h50 |
| 2 h | 4h50 – 5h50 |
| 3 h (maximum) | aucun |

Le cumul est le temps passé **Shelly fermé**, que le ballon ait chauffé ou que
son thermostat ait coupé. Il est relu dans le journal : un redémarrage du
contrôleur ne le perd pas. Le panneau Chauffe-eau de l'interface web affiche le
cumul et l'heure prévue du complément ([interface web](interface-web.md)).

Chaque jour à 17h, avant toute chauffe de nuit, le cumul est donc le temps de
chauffe solaire du jour.

Le **temps visé** part de `heating_target_min` (3 h). Chaque jour à 6h, il perd
5 min si le thermostat avait coupé à la dernière ouverture du Shelly, et en gagne 5
sinon ; dans le doute, il ne change pas (règles : [plan, §7](../PLAN.md)). Le
panneau Chauffe-eau affiche sa valeur et la raison du dernier ajustement. Après une
absence, il peut être trop court pendant plusieurs jours : voir le §3.

Le temps de chauffe **effectif**, thermostat compris, est estimé à part d'après le
compteur de consommation (méthode : [plan, §7](../PLAN.md)). Il est affiché pour
comparaison, sans effet sur les décisions. La puissance du ballon, estimée en même
temps, sert en revanche à calculer l'excédent minimal.

## 2. Lire une décision

Chaque cycle, une minute, enregistre la décision (`on_wanted`) et sa raison
(`reason`) dans la table `tick` du journal. Ce sont les mêmes textes que dans
l'interface web et dans `journalctl -u domotic`.

| Raison | Shelly | Signification |
|---|---|---|
| `chauffe forcée` | fermé | Marche forcée demandée dans l'interface ; elle passe outre tout le reste |
| `arrêt forcé` | ouvert | Arrêt forcé demandé dans l'interface. Aussi quand `manual.json` est illisible : la colonne `error` commence alors par `manuel:` |
| `heure non vérifiée (NTP)` | ouvert | Pas de réponse NTP depuis 30 min, ou horloge décalée de plus de 30 s. Ni chauffe de nuit, ni chauffe solaire : voir le §4 |
| `heures creuses` | fermé | Complément de nuit en cours |
| `hors plage solaire` | ouvert | Heures pleines hors de 9h – 17h, ou heures creuses avec le cumul atteint ou un complément pas encore commencé |
| `jour rouge` | ouvert | Heures pleines d'un jour rouge |
| `couleur Tempo inconnue en période Tempo` | ouvert | Couleur inconnue entre novembre et mars : traitée comme un jour rouge |
| `temps de chauffe atteint` | ouvert | Le cumul depuis 6h a atteint le temps visé : plus de chauffe solaire, le surplus part à la vente |
| `excédent inconnu (compteurs)` | ouvert | Compteurs Zélec muets depuis 5 min, ou relevés incomplets ; détail dans `error`, après `compteurs:`. Normal pendant 15 min après un redémarrage de `domotic-zelec`. La chauffe de nuit n'est pas touchée |
| `excédent insuffisant` | ouvert | Excédent sous le seuil de marche |
| `durée minimale d'arrêt non atteinte` | ouvert | Excédent suffisant, mais le Shelly s'est ouvert il y a moins de 15 min |
| `excédent … W au-dessus du seuil de marche` | fermé | Début de la chauffe solaire |
| `excédent suffisant` | fermé | Chauffe solaire en cours |
| `excédent bas, durée minimale de marche non atteinte` | fermé | Excédent sous le minimum, mais la chauffe a commencé il y a moins de 15 min |
| `excédent … W sous le minimum` | ouvert | Fin de la chauffe solaire |

Les seuils sont affichés dans le panneau Tarifs de l'interface, l'excédent mesuré dans
le panneau Suivi. La table `surplus` du journal garde, pour chaque cycle, les
valeurs utilisées. Une
colonne `error` non vide ne change pas toujours la décision : une erreur sur la
couleur du lendemain, par exemple, ne sert qu'à l'affichage. En revanche, une
erreur `shelly:` veut dire que la commande n'est pas arrivée ; ce cycle n'est
pas compté dans le cumul.

**Requêtes utiles** (sur le Pi, en lecture seule ; heures converties en heure
locale) :

```bash
J=/var/lib/domotic/journal.sqlite

# Changements d'état récents
sqlite3 -readonly $J "select datetime(ts_utc,'localtime'), on_wanted, reason from
  (select *, lag(on_wanted) over (order by ts_utc) as prev from tick)
  where prev is null or prev != on_wanted order by ts_utc desc limit 20"

# Excédent vu par le contrôleur, et minimum demandé
sqlite3 -readonly $J "select datetime(ts_utc,'localtime'), round(production_w), round(house_w),
  round(production_w - house_w) as excedent, round(required_w) from surplus order by ts_utc desc limit 20"

# Temps de chauffe visé, jour par jour
sqlite3 -readonly /var/lib/domotic/estimate.sqlite "select day, target_min, reason from heating_target order by day desc limit 20"

# Raisons des dernières 24 h, en minutes
sqlite3 -readonly $J "select reason, count(*) from tick
  where ts_utc >= strftime('%Y-%m-%dT%H:%M:%S','now','-1 day') group by reason order by 2 desc"

# Erreurs des dernières 24 h
sqlite3 -readonly $J "select datetime(ts_utc,'localtime'), error from tick
  where error is not null and ts_utc >= strftime('%Y-%m-%dT%H:%M:%S','now','-1 day')
  order by ts_utc desc limit 20"
```

## 3. Régler

| Réglage | Où | Effet |
|---|---|---|
| Temps de chauffe par jour, au départ (`heating_target_min`) | Interface, panneau Chauffe-eau | Appliqué aussitôt, puis ajusté chaque jour à partir de là. À relever si l'eau manque (invités, retour d'absence). Limite la chauffe solaire, et avance ou recule le complément de nuit |
| Pas de l'ajustement (`heating_step_min`), plancher (`heating_floor_min`) | `config.toml` | Pas de 0 : temps de chauffe fixe |
| Prix d'achat et de rachat (`[prices]`) | Interface, panneau Tarifs | Déplace les seuils solaires (formule au [plan, §7](../PLAN.md)) |
| Âge maximal d'une remontée (`max_report_age_min`) | Interface, panneau Suivi | Affichage seulement : au-delà, production Enlighten marquée périmée |
| Mois où une couleur inconnue vaut rouge | Interface, panneau Tempo | — |
| Puissance du ballon avant toute mesure, hystérésis | `config.toml` | Seuils solaires |
| Mesure de l'excédent (`[surplus]`) : durée moyennée, couverture, âge maximal des relevés | `config.toml` | Réactivité de la chauffe solaire, et délai avant de déclarer l'excédent inconnu |
| Heures creuses et leur marge, plage solaire, début de la journée de chauffe, intervalle entre deux changements | `config.toml` | Horaires de chauffe |

Les unités et les valeurs par défaut sont dans `config/config.example.toml`.
Sur le Pi, le fichier est `/etc/domotic/controller/config.toml`
([déploiement, §9](deploiement-pi.md)). Toute nouvelle configuration, depuis
l'interface ou le fichier, ouvre le Shelly : une chauffe solaire en cours ne
reprend qu'après 15 min, si l'excédent suffit encore ; un complément de nuit
reprend au cycle suivant.

**Si les heures creuses changent** (contrat, Linky) : modifier
`offpeak_ranges`, par exemple `["01:00-07:00", "12:30-14:30"]`. Le complément
de nuit se place à la fin de la dernière plage de la journée de chauffe, et
remonte sur les plages précédentes si elle ne suffit pas. Garder
`heating_day_start` à la fin des heures creuses du matin, et
`offpeak_margin_min` au moins égal à `watchdog_s` (en minutes).

## 4. Pas d'eau chaude le matin

1. **Le complément a-t-il eu lieu ?** Interface, ou première requête du §2 :
   on attend `heures creuses` à partir de l'heure prévue (2h50 sans soleil, pour 3 h visées). S'il a eu
   lieu mais que le temps visé est trop court, relever le réglage (§3).
2. **Raison `heure non vérifiée (NTP)`** : Internet ou le serveur NTP sont
   en panne. Lancer une **marche forcée** depuis l'interface (4 h, à
   renouveler), puis rétablir l'accès à Internet.
3. **Erreurs `shelly:`** : la commande n'arrive pas. `mot de passe` dans le
   message : le fichier du Pi et le Shelly ne concordent pas
   ([déploiement, §11](deploiement-pi.md)). Sinon, vérifier que le Shelly répond,
   `curl http://192.168.1.248/rpc/Shelly.GetDeviceInfo` (sans mot de passe), et
   son alimentation.
4. **Raison `arrêt forcé`** sans demande : vérifier `manual.json` (colonne
   `error`), puis revenir en automatique dans l'interface.
5. **Plus rien dans le journal** : le contrôleur est arrêté ou le Pi en panne.
   `systemctl status domotic`, puis `journalctl -u domotic -n 50`.
6. **Le Shelly s'est bien fermé** : le ballon, son thermostat ou le
   contacteur sont en cause. Vérifier que le contacteur colle (voyant,
   bruit), et la consommation au compteur Zélec.

En dernier recours, et quand Pi et Shelly sont hors service : mettre le
sélecteur du contacteur sur « 1 ». Le ballon chauffe alors en permanence, heures
pleines comprises ; le remettre sur « AUTO » dès que possible. Les
pannes et leurs secours sont résumés au [plan, §3](../PLAN.md).
