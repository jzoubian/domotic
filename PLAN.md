# Plan de reprise de l'installation solaire après l'arrêt de Monabee

*Rédigé le 2026-12-06, mis à jour le 2026-12-30. Arrêt du service Monabee prévu vers le 31/12/2026.*

## 1. Objectif

Piloter le chauffe-eau sans Monabee **avant le 31/12/2026**, avec une solution :

- **locale** : pas de cloud ni d'abonnement ;
- **sûre** : en cas de doute, pas de chauffe au prix fort ; une marche forcée et le sélecteur du contacteur servent de secours ;
- **sobre** : on réutilise le matériel existant (Raspberry Pi 3) et on écrit un contrôleur maison, plutôt que d'acheter un serveur pour Home Assistant ;
- **évolutive** : on pourra y ajouter la filtration de la piscine et la recharge de la voiture.

Le chauffage solaire est **un bonus**. Ce qui compte en premier, c'est la chauffe en heures creuses.

## 2. Constats issus de l'audit

| Élément | Constat | Décision |
|---|---|---|
| Panneaux DualSun, 8 × IQ7A | Ne dépendent pas de Monabee | Conserver |
| Enphase IQ Gateway (192.168.1.249), modèle **Envoy-S-Standard-EU**, firmware **D8.2.4264** | API locale en HTTPS avec un jeton Enlighten (obligatoire depuis le firmware 7). Version Standard : sans tores de mesure, elle ne connaît que la production, telle que la remontent les micro-onduleurs, **rafraîchie environ toutes les 15 min** (relevé du 2026-12-20) | Conserver ; affichage et contrôle de la production (source de la décision jusqu'au 2027-01-02) |
| BeeNet V2.3 (192.168.1.115) | Aucun port ouvert ; XMEGA + W5200 ; fonctionne uniquement comme client du cloud | Débrancher et ranger |
| Smartbee V1.5 | XMEGA + ADE7953 + 2 relais, sans documentation. **Il commande la bobine 230 V du contacteur** : fil noir sur A1, fil gris sur A2, tous deux reliés au Smartbee (relevé du 2026-12-20). Débranché le 2026-12-20 | Ranger (rétro-ingénierie éventuelle plus tard) |
| 2 × Zélec EM380PU | Sorties à impulsions S0 (optocoupleur interne, libre de potentiel : déjà isolées du 230 V), aujourd'hui câblées sur le Smartbee. 1000 imp/kWh, fil rouge SO+, fil noir SO− sur les deux | Conserver ; à exploiter en v2 (câblage : [docs/branchement-zelec.md](docs/branchement-zelec.md)) |
| Contacteur Multi9 CT 15378 (3P, 25 A, bobine 230 V) | Il commute déjà les 3 phases du ballon. Le sélecteur ne tenait plus sur « 1 » ; il fonctionne normalement depuis que le Smartbee est débranché (2026-12-20) | Conserver |
| Ballon Ariston Stileos 200 L triphasé (environ 3 kW) | Le thermostat intégré coupe la chauffe quand l'eau est chaude | Ne rien changer au ballon |
| Linky | Installé **à l'extérieur** ; liaison C1-C2 **introuvable** dans le tableau (2026-12-20) | Heures creuses définies dans la configuration du contrôleur, voir §3 |
| 2 × Raspberry Pi 3 (1 Go) | Trop justes pour Home Assistant OS (2 Go minimum), mais suffisants pour un contrôleur Python | Pi n°1 : contrôleur, et lecture des compteurs Zélec (décision du 2026-12-30). Pi n°2 : réserve |

Ces constats mènent à trois conclusions :

- **Côté puissance, il n'y a rien à concevoir.** Il suffit de remplacer ce qui alimente la bobine du contacteur : la phase sur A1 **et le neutre sur A2**, qui passent tous deux par le Smartbee.
- **Une sonde de température n'est pas nécessaire en v1.** Le thermostat du ballon limite déjà la chauffe : avec du courant chaque nuit, le ballon ne prend que l'énergie qui lui manque.
- **Le gain solaire est limité.** Les panneaux font 3 kWc, avec un maximum réaliste d'environ 2,6 kW. Le ballon tire 3 kW en tout ou rien. Il importera donc presque toujours une partie de son courant du réseau.

## 3. Architecture

Le Shelly commande seul la bobine du contacteur, la nuit comme le jour.

```mermaid
flowchart LR
    ntp["Serveur NTP"] -- "contrôle de l'heure" --> ctrl
    zelec["Compteurs Zélec<br>(impulsions S0)"] -- "production et consommation,<br>un relevé par minute" --> ctrl
    envoy["Enphase IQ Gateway"] -- "production, affichage<br>(HTTPS local + jeton)" --> ctrl
    tempo["Couleur Tempo<br>(API RTE ou service public)"] --> ctrl
    ctrl["Contrôleur Python<br>(Raspberry Pi 3, service systemd)"] -- "mesures, décisions,<br>paramètres" --> journal[("Journal SQLite")]
    ctrl -- "HTTP local (RPC)" --> shelly
    subgraph power["Commande de la bobine, 230 V"]
        phase["Phase 230 V"] --> shelly["Shelly Pro 1<br>(contact sec)"] --> coil["A1 · bobine CT 15378 · A2"] --> neutral["N"]
    end
```

- **Nuit** : en fin d'heures creuses (22h–6h, moins une marge), le contrôleur ferme le Shelly le temps de compléter la chauffe du jour (§7).
- **Jour** : il le ferme quand l'excédent solaire (production moins maison) est suffisant.

**Pas d'horloge modulaire (décision du 2026-12-20).** La liaison heures creuses du Linky (C1-C2) est introuvable, et on renonce à une horloge en parallèle du Shelly. En contrepartie, **l'eau chaude n'est plus garantie hors logiciel** :

| Panne | Effet | Secours |
|---|---|---|
| Internet ou serveur NTP, plus de 30 min | Plus de chauffe automatique, nuit comprise | Marche forcée dans l'interface (4 h, à renouveler) |
| Contrôleur arrêté, Pi ou réseau local en panne | Le Shelly se rouvre seul en 5 min au plus (chien de garde, §7) | Interface web locale du Shelly (avec son mot de passe), si le réseau marche |
| Shelly en panne | Aucune chauffe | Sélecteur du contacteur sur « 1 » |

**Le sélecteur est le seul secours indépendant de tout le reste.** Il fonctionne de nouveau depuis que le Smartbee est débranché (2026-12-20) ; le test n° 8 (§8) le vérifiera en charge.

## 4. Matériel à commander

| Matériel | Rôle | Prix indicatif |
|---|---|---|
| **Shelly Pro 1**, référence `SPSW-201XE16EU` (version v1, la plus récente) ou `SPSW-001XE16EU` (version d'origine) | Commande de la bobine : contact sec 16 A, rail DIN, Wi-Fi et Ethernet, API locale | ~50–60 € |
| *(conseillé)* Filtre RC (*snubber*) 0,1 µF / 100 Ω, 230 V | Aux bornes de la bobine (A1-A2) : amortit la surtension à l'ouverture et protège le contact du Shelly | ~10 € |
| *(conseillé)* Carte microSD « endurance », 32 Go | Système du Pi 3. L'écriture des journaux reste limitée | ~10–15 € |
| *(selon le diagnostic)* Acti9 iCT A9C21833 | Remplacement du contacteur si le sélecteur est défectueux : seul secours en cas de panne du Shelly | ~60 € |
| *(v2)* Shelly Pro 3EM | Mesure du surplus réel à l'arrivée | ~110 € |

**Le modèle est bien le Pro 1, pas le Pro 1PM.** La mesure de puissance du 1PM ne servirait à rien ici : elle ne verrait que le courant de la bobine.

## 5. Planning

| Période | Action | Fait |
|---|---|---|
| **06/12** | Réserver l'électricien (voir le cahier des charges au §6) | [ ] |
| **06/12** | Commander le Shelly Pro 1 | [x] |
| **06/12** | Vérifier l'accès **propriétaire** au compte Enphase Enlighten et récupérer un jeton d'accès local | [x] |
| 07/12 – 13/12 | Installer Raspberry Pi OS Lite 64 bits sur le Pi 3 : IP fixe, accès SSH par clé, synchronisation de l'heure (NTP) | [x] |
| 07/12 – 13/12 | Écrire le contrôleur : lecture Enphase et Tempo, journal SQLite. Le lancer d'abord en **mode simulation** (il décide sans commander) | [x] |
| 14/12 – 20/12 | **Passage de l'électricien** (§6) | [ ] |
| 14/12 – 20/12 | Configurer le Shelly (IP fixe, état « éteint » au démarrage, cloud désactivé) ; activer la commande réelle | [ ] |
| 21/12 – 27/12 | Tests de validation (§8) | [ ] |
| **avant le 31/12** | Bascule définitive ; ranger le BeeNet et le Smartbee | [ ] |

Le planning dépend avant tout de la disponibilité de l'électricien, avec les fêtes de fin d'année au milieu.

## 6. Cahier des charges pour l'électricien

Durée estimée : environ 1 h, **hors tension**.

1. La bobine du contacteur CT 15378 est reliée au Smartbee par deux fils : **noir sur A1, gris sur A2**. Vérifier lequel porte la phase et d'où vient le neutre : la couleur grise ne le dit pas.
2. **Débrancher ces deux fils du Smartbee.** Relier **A2 directement au neutre** : sans le Smartbee, il n'y arrive plus. Laisser le Smartbee en place ou le déposer, sans rien détruire.
3. Poser le **Shelly Pro 1** : alimentation L et N, et contact sec (bornes I et O) entre la phase de commande protégée et A1. Phase et neutre de la commande pris sous le même différentiel.
4. Réparer le **sélecteur 0 / AUTO / 1** du contacteur, qui ne tient plus sur « 1 ». Le remplacer par un iCT A9C21833 s'il est défectueux. C'est le seul secours de l'installation si le Shelly ou le Pi tombe en panne.
5. Ne pas toucher aux protections ni au thermostat du ballon.
6. Étiqueter les fils des impulsions Zélec qui vont au Smartbee (rouge SO+, noir SO− : **mêmes couleurs sur les deux compteurs**), consommation ou production, et laisser une paire torsadée en attente vers l'emplacement du Pi, pour la v2 (voir [docs/branchement-zelec.md](docs/branchement-zelec.md)).

## 7. Contrôleur maison (v1)

### Principes

- Un programme Python simple (projet `uv`, dépendances fixées), lancé comme **service systemd** sur le Pi 3.
- Une boucle toutes les 60 s : **mesurer, décider, commander, journaliser**.
- Les paramètres (seuils, plages horaires, adresses IP) sont dans un fichier de configuration versionné. Chaque ligne du journal est enregistrée avec la version des paramètres utilisés.
- **En cas de doute, le contrôleur ouvre le Shelly.** S'il ne peut pas vérifier l'heure, il ne chauffe plus du tout. S'il ne peut pas lire les compteurs Zélec ou connaître la couleur Tempo, il renonce seulement à la chauffe solaire. Seule la marche forcée passe outre.
- **Chien de garde :** chaque commande de fermeture est envoyée avec une minuterie de réouverture automatique (`Switch.Set?id=0&on=true&toggle_after=300`), renouvelée à chaque passage de la boucle. Si le contrôleur s'arrête, le Shelly se rouvre seul au bout de 5 minutes.
- **Mot de passe du Shelly (décision du 2027-01-02) :** sans lui, tout appareil du réseau local pourrait lancer la chauffe sans le code de l'interface. Le contrôleur s'authentifie (digest SHA-256) quand le Shelly l'exige. Un mot de passe faux ou absent empêche toute chauffe ; l'erreur `shelly:` est journalisée à chaque cycle. Le trafic reste en HTTP : cela n'arrête pas quelqu'un qui intercepte les échanges. Mise en place : [docs/deploiement-pi.md](docs/deploiement-pi.md), §11.

### Entrées et sortie

| Fonction | Interface |
|---|---|
| Excédent : production moins maison | Compteurs Zélec, relevés d'une minute dans `zelec.sqlite` (`[surplus]`), moyennés sur 15 min |
| Production vue par Enphase (affichage seulement) | `GET https://192.168.1.249/api/v1/production` avec l'en-tête `Authorization: Bearer <jeton>` (certificat auto-signé). La valeur n'est mise à jour qu'**environ toutes les 15 min** ; l'horodatage des remontées est disponible via `/api/v1/production/inverters` (`lastReportDate`). Le jeton propriétaire s'obtient sur `entrez.enphaseenergy.com`, avec le numéro de série de la passerelle (étiquette de la passerelle, application Enphase, ou balise `<sn>` de `https://<ip-envoy>/info`, lisible sans jeton) ; il est valable environ 1 an et doit être renouvelé |
| Couleur Tempo `tempo` | API Tempo (RTE avec un compte gratuit, ou un service public). Si la couleur est inconnue entre novembre et mars, on considère que c'est un jour **rouge** |
| Heure | Interrogation directe d'un serveur NTP (`[ntp]`) toutes les 15 min. L'heure est sûre si le serveur a répondu depuis moins de 30 min et si l'écart est inférieur à 30 s |
| Commande manuelle | Fichier `manual.json` écrit par l'interface web : marche forcée (4 h au plus) ou arrêt forcé |
| Commande | `GET http://<ip-shelly>/rpc/Switch.Set?id=0&on=true\|false[&toggle_after=300]` |

### Règles

Dans l'ordre de priorité :

| Règle | Condition | Action |
|---|---|---|
| Arrêt forcé | Demandé dans l'interface, pour une durée ou jusqu'à annulation | Shelly ouvert |
| Marche forcée | Demandée dans l'interface, pour une durée limitée (4 h au plus) | Shelly fermé, même un jour rouge ou sans réponse NTP |
| Heure non vérifiée | Serveur NTP muet depuis 30 min, ou horloge décalée : on suppose les heures pleines, et la plage solaire n'est plus vérifiable | Shelly ouvert |
| Heures creuses | Il manque du temps de chauffe, et il reste juste de quoi l'atteindre avant 5h50 (22h–6h moins une marge de 10 min de chaque côté), quelle que soit la couleur | Shelly fermé |
| Jour rouge | Heures pleines d'un jour rouge, ou de couleur inconnue entre novembre et mars | Shelly ouvert |
| Temps de chauffe atteint | Le cumul depuis 6h atteint le temps visé | Shelly ouvert, même en plein soleil |
| Marche solaire | Excédent moyen sur 15 min ≥ minimum + hystérésis, entre 9h et 17h, et `tempo ≠ rouge` | Shelly fermé |
| Arrêt solaire | Excédent moyen < minimum (après 15 min de marche au moins), ou après 17h | Shelly ouvert |
| Excédent inconnu | Compteurs muets depuis 5 min, relevés incomplets, ou consommation nulle | Shelly ouvert |
| Anti-battement | Au moins 15 min entre deux changements, en marche comme à l'arrêt (`change_interval_min`). Les arrêts de sûreté (défaut, excédent inconnu, jour rouge, 17h) et l'arrêt au temps de chauffe atteint restent immédiats | — |
| Défaut | Couleur Tempo indisponible | Shelly ouvert |

**Temps de chauffe (décision du 2026-12-20).** On vise un temps de chauffe par jour, soleil compris : 3 h au départ (`heating_target_min`, modifiable dans l'interface), ajusté chaque jour (voir plus bas). Le cumul repart de zéro à 6h. La nuit complète ce qui manque, le plus tard possible : sans soleil, de 2h50 à 5h50 ; après 2 h de soleil, de 4h50 à 5h50. Durée atteinte : plus de chauffe automatique avant 6h, ni la nuit ni au soleil.

- **Arrêt solaire à la durée atteinte (décision du 2026-12-30).** La chauffe solaire continuait au-delà des 3 h. Elle s'arrête maintenant, pour laisser le surplus à la vente et, plus tard, à d'autres usages. Seule la marche forcée va au-delà.
- Le cumul est le temps passé **Shelly fermé**, relu dans le journal à chaque cycle : il survit à un redémarrage. Il ne dit pas si le thermostat du ballon a coupé, et ignore une chauffe lancée par le sélecteur ou par l'interface du Shelly.
- En cas de doute (commande en échec, contrôleur arrêté), le temps n'est pas compté : on chauffe plutôt trop que pas assez.
- Contrepartie : une panne entre 3h et 6h ne peut plus être rattrapée avant le matin.

**Marge des heures creuses.** Elle couvre l'écart possible avec l'horloge du Linky. Elle est au moins égale au chien de garde : si le contrôleur s'arrête à 5h49, le Shelly se rouvre avant 6h.

**Seuils solaires (décision du 2027-01-02).** La maison consomme d'abord la production ; le ballon prend l'excédent, qui n'est alors plus vendu, et complète au réseau. Chauffer en journée coûte moins cher qu'attendre la nuit si :

`(ballon − excédent) × HP + excédent × rachat < ballon × HC`

d'où `excédent minimal = ballon × (HP − HC) / (HP − rachat)`. La chauffe démarre à l'excédent minimal plus l'hystérésis (400 W), et s'arrête en dessous du minimum.

| Jour | HC | HP | Excédent minimal (arrêt) | Marche |
|---|---|---|---|---|
| Bleu | 13,56 | 16,54 | 1113 W | 1513 W |
| Blanc | 15,36 | 19,21 | 1021 W | 1421 W |
| Rouge | 16,15 | 72,95 | pas de chauffe en heures pleines | |

Prix en centimes d'euro par kWh : achat TTC relevé le 2026-12-20, rachat à 10,0. Exemple pour un ballon mesuré à 2442 W. Si le rachat atteint le prix des heures creuses, chauffer au soleil n'est jamais rentable.

- **Pourquoi ce changement.** L'ancien seuil portait sur la production Enphase, avec une maison supposée à 300 W et sans compter la vente. Le 31/12/2026, la maison consommait environ 1300 W : la chauffe solaire (4,8 kWh) a coûté environ 0,77 €, contre 0,65 € la nuit.
- **Mesure.** Production et consommation viennent des compteurs Zélec, moyennées sur `window_min`. Cette moyenne remplace la confirmation par deux remontées Enphase. Shelly fermé, la puissance du ballon est retirée de la consommation, sauf si le relevé montre que le thermostat a coupé.
- **Puissance du ballon.** Celle que mesure l'estimation de 6h ; à défaut, `heater_power_w`.
- **Compteurs muets.** Plus de chauffe solaire, mais la nuit complète normalement. Pas de repli sur un seuil de production : il supposerait de nouveau la consommation de la maison.
- **Conséquence.** Peu de chauffe solaire en hiver. Rejouée sur les relevés du 30/12 au 02/01, la règle n'aurait jamais chauffé au soleil (excédent maximal : 646 W).

**Délai de 15 min entre deux changements, conservé (décision du 2027-01-02).** Il avait été choisi d'après le rythme des remontées Enphase, qui ne servent plus à la décision. Réévalué en rejouant dans le code du contrôleur les relevés du 21/12 au 02/01 (39 journées par scénario, production multipliée par 1,5 ou 1,75 : celle de décembre ne suffit jamais) :

- **Plus court (5 ou 10 min)** : au mieux + 0,04 c/jour. La moyenne sur `window_min` et l'hystérésis évitent déjà les allers-retours : une marche par jour environ, 3 au plus.
- **Plus long (30 min)** : − 0,16 à − 0,27 c/jour, sans moins de manœuvres. Le ballon continue de chauffer au réseau quand l'excédent disparaît.
- **Limite basse** : chaque manœuvre écarte un relevé, et la fenêtre de 15 min n'en tolère que deux. Sous 7 min environ, trois manœuvres rapprochées rendraient l'excédent inconnu.
- **À refaire au printemps**, après 2 ou 3 semaines de chauffes solaires réelles : la consommation ne couvre que 3 jours, et l'été est simulé.

**Estimation par les compteurs Zélec (décision du 2026-12-30).** Le contrôleur en utilise la puissance du ballon et le temps visé. Le compteur de consommation voit la maison entière ; le journal dit quand le Shelly était fermé.

| Grandeur | Méthode |
|---|---|
| Maison | Médiane de la consommation dans l'heure qui précède la fermeture |
| Début de la chauffe | Marche montante de la taille du ballon à la fermeture du Shelly. Sans elle, le ballon est déjà chaud si la consommation est trop faible pour le contenir ; sinon le début est brouillé |
| Coupure du thermostat | Seule marche descendante de la taille du ballon (à 15 % près), au plus `max_heating_min` (195 min) après la fermeture, et qui n'est pas la fin d'un appareil démarré pendant la chauffe |
| Puissance du ballon | Médiane des marches montantes des 30 derniers jours, chauffes solaires comprises ; elle sert au seuil et à reconnaître les marches. Seules comptent celles à 30 % près de `heater_power_w`. Dans le tableau par jour : moyenne des deux marches de la nuit |
| Temps de chauffe effectif | Soleil et nuit séparés, puis additionnés, de 6h à 6h |

Chaque jour à 6h, le temps de chauffe prévu est la moyenne des 5 dernières mesures valides de moins de 30 jours.

**Puissance : toutes les marches montantes (décision du 2027-01-02).** Elle était la moyenne des 5 dernières nuits dont la coupure du thermostat était identifiée : 2 points en 3 nuits. Chaque fermeture du Shelly donne une marche, même si la suite est brouillée. La médiane écarte les marches faussées par un autre appareil. Premières marches : 2456, 2122 (au soleil) et 2337 W.

**Des marches, pas un niveau (décision du 2027-01-02).** La première méthode comparait la consommation à celle de la maison avant la chauffe. Or la voiture en charge tire 2,3 kW, presque autant que le ballon (2,4 kW), et un lave-vaisselle ajoute un pic d'une vingtaine de minutes. Nuit du 31/12 : voiture branchée de 22h09 à 5h27, ballon coupé à 3h46.

- **Dans le doute, la journée n'est pas mesurée** : aucune ou plusieurs marches possibles, ou fermeture brouillée. C'est le cas de la nuit du 01/01.
- **Limite.** Une charge de voiture qui s'arrête moins de 3h15 après la fermeture du Shelly rend la coupure ambiguë.
- **La forme de la courbe ne prédit pas la durée.** La résistance tire une puissance constante, que l'eau soit froide ou presque chaude. Le pic et la décroissance observés viennent d'autres appareils : ils existent aussi Shelly ouvert.

**Temps de chauffe visé, ajusté chaque jour (décision du 2027-01-02).** À 6h, `domotic-estimate` regarde si le ballon chauffait encore à la dernière ouverture du Shelly, et change le temps visé d'un pas (`heating_step_min`, 5 min) :

| À la dernière ouverture du Shelly | Conclusion | Temps visé |
|---|---|---|
| Consommation juste avant trop faible pour contenir le ballon (< 75 % de sa puissance), ou forte mais inchangée par l'ouverture (voiture en charge) | Thermostat coupé | − 5 min |
| Baisse de la taille du ballon | Pas coupé | + 5 min |
| Autre cas, ou relevés absents | Indéterminé | inchangé |

- Inchangé aussi si la journée ne prouve rien : aucune chauffe, chauffe écourtée sans coupure (arrêt forcé, panne), ou coupure après une chauffe plus longue que prévu (marche forcée).
- **Pourquoi pas la moyenne des mesures.** Une chauffe écourtée la fausserait vers le bas. Ici, elle fait remonter le temps visé. Et l'instant de l'ouverture est connu : la réponse reste nette quand la journée n'est pas mesurable (nuit du 01/01).
- **Conséquence acceptée.** Le temps visé oscille autour du besoin : le thermostat n'est pas atteint environ un jour sur deux. L'eau reste assez chaude, et c'est plus économique. Une montée plus rapide (+30 min) a été écartée pour cette raison. Après une hausse durable du besoin, le rattrapage prend des jours : relever le réglage, ou forcer la chauffe.
- **Bornes.** `heating_floor_min` (60 min) et la durée des heures creuses, marges retirées (460 min).
- **Repli.** Sans valeur du jour (estimation en panne, base illisible), le contrôleur applique `heating_target_min`. Modifier ce réglage fait repartir l'ajustement de la nouvelle valeur.

**Le temps de chauffe prévu n'est qu'affiché (décision du 2027-01-02).** La prévision est peu sûre à ce stade : les gros appareils brouillent la mesure, et une chauffe écourtée fausserait la mesure suivante vers le bas. Une version qui l'appliquait a été écrite puis retirée le jour même, sans avoir été installée. Si le Shelly s'ouvre avant la coupure, la mesure est un minimum et la prévision est affichée « au moins ».

### Tests du logiciel

Les tests portent sur la logique de décision, en lui fournissant des séries de mesures simulées :

- l'hystérésis et les durées minimales ;
- le blocage automatique les jours rouges, et la marche forcée qui passe outre ;
- le temps de chauffe cumulé, son complément en fin de nuit, l'arrêt solaire une fois atteint, les heures creuses et leurs marges, l'heure non vérifiée, les commandes manuelles ;
- l'équilibre entre coût de jour et coût de nuit à l'excédent minimal, vente comprise ;
- l'excédent mesuré avant, pendant et après la chauffe, et le refus d'une mesure douteuse ;
- l'ajustement quotidien du temps visé : coupure reconnue à l'ouverture du Shelly, journées sans preuve, bornes, et stabilité autour du besoin d'un ballon simulé ;
- le passage en défaut quand une mesure ou la couleur Tempo manque ;
- le comportement autour de 17h et des changements d'heure.

## 8. Tests de validation (avant la bascule)

| # | Test | Résultat attendu |
|---|---|---|
| 1 | Laisser fonctionner une nuit normale | Le contacteur se ferme à l'heure annoncée dans l'interface (2h50 sans soleil) et s'ouvre à 5h50 ; il y a de l'eau chaude le matin |
| 2 | Redémarrer le Pi pendant la chauffe de nuit | La chauffe reprend seule en quelques minutes |
| 3 | Couper Internet (pas le réseau local) pendant une chauffe de nuit | Shelly ouvert en 30 min environ, état NTP affiché ; la marche forcée relance la chauffe |
| 4 | Couper le courant pendant 1 h, puis le rétablir | Le Shelly redémarre ouvert ; la chauffe de nuit reprend dès que l'heure est vérifiée |
| 5 | Débrancher le câble réseau du Pi pendant que le Shelly est fermé (un arrêt propre du service ouvre déjà le Shelly, sans passer par le chien de garde) | Le Shelly se rouvre en 5 minutes au plus (chien de garde) |
| 6 | Journée ensoleillée | Le Shelly ne se ferme que dans les conditions du §7, sans battement |
| 7 | Jour rouge (ou simulé) | Aucune chauffe automatique en heures pleines ; la marche forcée fonctionne |
| 8 | Pi et Shelly éteints, mettre le sélecteur du contacteur sur « 1 » | Le ballon chauffe, et le sélecteur tient |
| 9 | Ballon déjà chaud et contacteur fermé | Le thermostat coupe ; aucune consommation (visible au compteur Zélec) |

## 9. Évolutions (v2 et suivantes, sans contrainte de date)

1. **Shelly Pro 3EM** à l'arrivée. Il donne le surplus réel phase par phase. Il permet aussi de savoir si le ballon est plein : contacteur fermé mais pas de saut d'environ 3 kW, c'est que le thermostat a coupé.
2. **Compteurs Zélec** : lire leurs impulsions sur les GPIO du Pi n°1, **en direct** (SO+ sur un GPIO avec une résistance de tirage vers 3,3 V, SO− à la masse). La sortie S0 du compteur est déjà un optocoupleur, il n'en faut pas un second. Module `zelec.py` (comptage et puissance testés) ; câblage dans [docs/branchement-zelec.md](docs/branchement-zelec.md). Un relevé par minute, dans une base séparée du journal. Un programme à part estime chaque jour le seuil solaire et le temps de chauffe (§7), affichés dans l'interface. Le contrôleur se déclenche sur l'excédent mesuré depuis la décision du 2027-01-02 (§7) ; le temps de chauffe prévu reste affiché seulement.
3. **Interface web** : supervision et configuration, un panneau par sous-système. Prototype écrit, voir [docs/interface-web.md](docs/interface-web.md). Choix : programme séparé, qui ne communique avec le contrôleur que par le journal et le fichier de configuration ; consultation libre, code à 6 chiffres pour modifier ; réseau local ou VPN seulement. Les réglages du Shelly et `dry_run` n'y sont pas modifiables ; la marche et l'arrêt forcés passent par le contrôleur, qui garde ses sûretés.
4. **Report de la chauffe de nuit** quand la prévision solaire du lendemain est bonne. Le contrôleur commandant déjà la nuit, aucun matériel de commande à ajouter ; la sonde de température devient alors utile.
5. **Filtration de la piscine** : même schéma (Shelly + contacteur de la pompe), ajoutée comme une charge de plus au contrôleur.
6. **Recharge de la voiture** : borne pilotable en local (OCPP).
7. *(Optionnel)* Passer à Home Assistant si un serveur adapté devient abordable.
8. *(Optionnel)* Rétro-ingénierie du BeeNet et du Smartbee.
9. **Sauvegarde des données** (décision du 2026-12-30) : chaque jour, copie des trois bases sur Google Drive, voir [docs/sauvegarde.md](docs/sauvegarde.md). Choix :
   - **aucune purge sur le Pi** : environ 250 Mo par an, pour 52 Go libres ; les relevés à la minute serviront à valider les prévisions et à comparer les saisons ;
   - **Google Drive** : hors de la maison, donc à l'abri d'une panne de carte SD, d'un vol ou d'un incendie ; aucune commande n'en dépend ;
   - **chiffrement avant l'envoi** : la consommation à la minute montre quand la maison est vide ;
   - **une seule copie, plus une par version du logiciel** (décision du 2027-01-02, à la place de sept jours et douze mois) : la dernière suffit après une panne, les autres permettent de revenir en arrière. Une base abîmée est refusée avant l'envoi ; une base repartie de zéro, elle, remplacerait la copie récente, d'où la restauration avant de relancer le timer ;
   - **programme et utilisateur séparés** : ni le contrôleur ni l'interface web n'ont accès au Drive.
10. **Historique sur plusieurs années** (décision du 2027-01-02) : page à part, par jour, semaine, mois ou année. Choix :
   - **un bilan par jour, enregistré** : les relevés à la minute font environ un million de lignes par an, trop pour les additionner à chaque affichage sur un Pi 3. `domotic-estimate` ajoute à 6h les journées terminées dans `estimate.sqlite`, déjà sauvegardée ; l'interface calcule seulement les jours qui suivent ;
   - **jours civils**, de minuit à minuit, pour se comparer à Enlighten et aux factures ; les mesures du ballon gardent leur journée de chauffe (6h à 6h) ;
   - **les trous ne sont pas comblés** : un total incomplet est signalé, pas extrapolé.

## 10. Questions ouvertes

- [x] Revente du surplus : 10,0 cts/kWh, comptée dans le calcul depuis le 2027-01-02 (§7). Elle en était exclue auparavant.
- [x] Liaison heures creuses entre le Linky et le tableau : non trouvée (2026-12-20).
- [x] Horloge modulaire : non, la chauffe de nuit passe par le contrôleur (2026-12-20, §3).
- [x] Consommation de la maison sans le ballon : mesurée en continu, `house_load_w` est supprimé (2027-01-02). Entre le 30/12 et le 02/01, de 9h à 17h : 750 à 1600 W en moyenne, et non 300 W.
- [x] Le sélecteur du contacteur est-il défectueux ? Non : il fonctionne normalement depuis que le Smartbee est débranché (2026-12-20). Pas de remplacement à prévoir.
- [x] Modèle et firmware de la passerelle : Envoy-S-Standard-EU, D8.2.4264.
- [x] Accès Enlighten propriétaire et jeton local (`entrez.enphaseenergy.com`) : obtenus, jeton valable jusqu'au 2027-12-06.
- [x] Remontées Enphase toutes les 15 min environ, et non 5 (relevé du 2026-12-20) : sans effet sur la chauffe depuis que les compteurs Zélec mesurent l'excédent (2027-01-02). Les 15 min entre deux changements sont conservées, pour d'autres raisons (§7).
- [ ] Puissance exacte du ballon (plaque signalétique).
- [x] Source de la couleur Tempo : service public `api-couleur-tempo.fr`, sans compte.
- [x] Heure d'annonce de la couleur du lendemain : vers 11h selon l'application EDF, 17h selon le contrat. Elle n'est demandée qu'à partir de 11h (2027-01-02). Pas de vérification le soir : elle ne sert qu'à l'affichage, et la décision utilise la couleur du jour, redemandée après minuit.
