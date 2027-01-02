# Brancher les compteurs Zélec EM380PU sur le Raspberry Pi

Ce guide explique comment lire les deux compteurs Zélec (consommation et production) par
leur sortie impulsions, sur le Pi n°1, avec le module `domotic.zelec`.

> **Sécurité.** Les compteurs sont dans le tableau électrique, à côté du 230 V.
> Le travail dans le tableau (repérage, débranchement du Smartbee, passage du
> câble) se fait **hors tension**, par l'électricien ou avec lui. Côté Pi, tout
> reste en très basse tension (3,3 V).

## 1. Principe

La sortie impulsions de l'EM380PU est une sortie **S0** : un optocoupleur à
collecteur ouvert, sans alimentation propre (« libre de potentiel »). Elle est
déjà isolée du réseau 230 V à l'intérieur du compteur. Le compteur ferme ce
contact pendant quelques dizaines de millisecondes à chaque quantum d'énergie,
par exemple tous les 1 Wh à 1000 imp/kWh.

On tire le GPIO à 3,3 V par une résistance, et l'optocoupleur le ramène à la
masse à chaque impulsion. Le Pi compte ces **fronts descendants** :

- énergie (kWh) = nombre d'impulsions / imp_par_kWh ;
- puissance (W) = 3 600 000 / (imp_par_kWh × Δt), où Δt est le temps en
  secondes entre deux impulsions.

Par exemple, à 1000 imp/kWh, le ballon de 3 kW donne une impulsion toutes les
1,2 s.

**Aucun optocoupleur supplémentaire n'est nécessaire.**

## 2. Matériel

| Quantité | Élément | Rôle |
|---|---|---|
| 2 | Résistance 4,7 kΩ ¼ W | Tirage vers 3,3 V (environ 0,7 mA dans l'optocoupleur) |
| 2 | Résistance 1 kΩ ¼ W | Protection du GPIO en série, en cas d'erreur de câblage |
| 2 | Condensateur céramique 100 nF (facultatif) | Filtre les parasites sur un câble long |
| 1 | Petite plaque d'essai à souder (environ 5 × 7 cm) | Porte les résistances |
| 1 | Barrette mâle 4 broches, pas de 2,54 mm | Départ de la plaque vers le Pi |
| 2 | Bornier à vis 2 pôles, pas de 5,08 mm | Arrivée du câble : un par compteur |
| 4 | Fil Dupont **femelle-femelle**, 20 cm | Du Pi (broches 1, 9, 11, 13) à la plaque |
| 1 | Câble réseau Cat 5e/6 **monobrin**, longueur selon la distance | 1 paire torsadée par compteur |
| 4 | Connecteur à levier 2 pôles (type Wago 221) | Raccorde les fils rouge et noir des compteurs au câble |
| 1 | Boîtier isolant pour la plaque et le Pi | Aucun contact possible avec le tableau |

Outils : multimètre, fer à souder, étiquettes (les deux compteurs ont les mêmes
couleurs de fils). Pour un premier essai sans souder : une plaque d'essai à
contacts (*breadboard*) et quatre fils Dupont mâle-femelle remplacent la plaque,
la barrette et les borniers ; ne pas laisser ce montage en service.

**À ne pas acheter :** optocoupleur, convertisseur de niveau, alimentation 5, 12 ou 24 V.

## 3. Avant de toucher au câblage : relevés

Relevé du 2026-12-20 :

| | Compteur « consommation » | Compteur « production » |
|---|---|---|
| Poids d'impulsion (imp/kWh, imprimé en face avant) | 1000 | 1000 |
| Repères des bornes impulsions (SO+ / SO−, ou numéros) | fil rouge SO+, fil noir SO− | fil rouge SO+, fil noir SO− |
| Tension continue entre SO+ et SO− | 1,88 V | 1,88 V |

L'index affiché n'est pas relevé : le programme fait son propre décompte, minute par minute.

Les 1,88 V sont la tension que le Smartbee met sur la boucle ; le compteur n'en
produit pas. Cette valeur confirme que le rouge est le +. Elle ne sert pas au montage : une fois le Smartbee débranché, c'est le Pi qui
fournit 3,3 V.

## 4. Brochage côté Raspberry Pi 3

```
           Pi 3, connecteur 40 broches (vue de dessus, prise USB en bas)

   3V3  (1) ●  ○ (2)  5V          ← ne JAMAIS utiliser le 5 V ici
            ○  ○
            ○  ○
            ○  ○
   GND  (9) ●  ○ (10)
GPIO17 (11) ●  ○ (12)
GPIO27 (13) ●  ○ (14)
```

| Broche | Signal | Usage |
|---|---|---|
| 1 | 3,3 V | Alimente les deux résistances de tirage |
| 9 | GND | Masse commune, reliée aux deux SO− |
| 11 | GPIO17 | Compteur « consommation » |
| 13 | GPIO27 | Compteur « production » |

Ces numéros sont ceux de `config/zelec.example.toml`. Si tu changes de GPIO, change
aussi le fichier de configuration.

## 5. Schéma et câblage

La sortie du compteur se comporte comme un interrupteur entre SO+ et SO−. Les
deux schémas montrent le trajet du courant pour le compteur « consommation » :
trait épais, le courant passe ; trait fin, c'est relié mais aucun courant ne
passe ; pointillé, la liaison est coupée ou ne sert qu'à lire la tension.

**Au repos**, l'interrupteur est ouvert, aucun courant ne circule :

```mermaid
flowchart LR
    v33["3,3 V<br>(broche 1)"] --- r["Résistance<br>4,7 kΩ"] --- sig(["Point SIGNAL<br>3,3 V"])
    sig -.- sw["Interrupteur du compteur<br>OUVERT"] -.- mass["MASSE<br>(broche 9)"]
    sig -. "lecture, via 1 kΩ" .-> gpio["GPIO17 lit 1"]
    classDef high fill:#fde0dc,stroke:#c62828,color:#000
    classDef ground fill:#e0e0e0,stroke:#424242,color:#000
    class v33,sig,gpio high
    class mass ground
```

**Pendant une impulsion**, l'interrupteur est fermé, SIGNAL tombe vers 0 V :

```mermaid
flowchart LR
    v33["3,3 V<br>(broche 1)"] == "0,7 mA" ==> r["Résistance<br>4,7 kΩ"] ==> sig(["Point SIGNAL<br>environ 0 V"])
    sig ==> sw["Interrupteur du compteur<br>FERMÉ"] ==> mass["MASSE<br>(broche 9)"]
    sig -. "lecture, via 1 kΩ" .-> gpio["GPIO17 lit 0"]
    classDef high fill:#fde0dc,stroke:#c62828,color:#000
    classDef ground fill:#e0e0e0,stroke:#424242,color:#000
    class v33 high
    class sig,gpio,mass ground
```

Ce n'est pas un court-circuit : la résistance de 4,7 kΩ limite le courant à
3,3 V / 4700 Ω ≈ 0,7 mA. **Ne jamais relier la broche 1 directement au point
SIGNAL ou à la masse**, sans cette résistance.

### Câblage fil par fil

Chaque compteur a son bornier : la vis + est son point SIGNAL, la vis − est la
masse. Les couleurs des paires sont un exemple.

| # | De | À | Compteur « consommation » | Compteur « production » |
|---|---|---|---|---|
| 1 | Broche 1 (3,3 V) | Résistance 4,7 kΩ, première patte | broche 1 | broche 1 (la même) |
| 2 | Résistance 4,7 kΩ, seconde patte | Bornier, vis + | bornier 1 | bornier 2 |
| 3 | GPIO | Résistance 1 kΩ, première patte | broche 11 (GPIO17) | broche 13 (GPIO27) |
| 4 | Résistance 1 kΩ, seconde patte | Bornier, vis + | bornier 1 | bornier 2 |
| 5 | Broche 9 (GND) | Bornier, vis − | bornier 1 | bornier 2 (même masse) |
| 6 | Bornier, vis + | SO+ (fil rouge du compteur) | fil orange | fil vert |
| 7 | Bornier, vis − | SO− (fil noir du compteur) | fil blanc-orange | fil blanc-vert |
| 8 | Condensateur 100 nF (facultatif) | Entre vis + et vis − | bornier 1 | bornier 2 |

Chaque compteur a ses propres résistances. Les deux vis + ne sont jamais
reliées entre elles.

Quelques règles :

- La résistance de 4,7 kΩ et celle de 1 kΩ se placent **côté Pi**. Seuls deux
  fils par compteur partent vers le tableau.
- Utilise **une paire torsadée par compteur**, par exemple orange/blanc-orange
  pour la consommation et vert/blanc-vert pour la production.
- Ne fais pas passer le câble collé aux câbles de puissance sur toute sa
  longueur. Les croisements ne posent pas de problème.

## 6. Branchement, étape par étape

1. **Essai sur table, avant d'aller au tableau.** Câble les résistances sur le
   Pi sans compteur, installe le logiciel (§7) et suis `journalctl -fu domotic-zelec`.
   Relie brièvement le fil SO+ à la masse avec un bout de fil : une impulsion
   doit être comptée, et parfois rejetée à cause des rebonds du contact. Le
   compteur réel ne rebondit pas.
2. **Hors tension**, étiqueter les fils « consommation » et « production », puis
   les débrancher **côté Smartbee**. On garde ainsi les fils rouge et noir déjà
   en place, sans toucher aux bornes des compteurs.
3. Raccorder chaque paire torsadée avec les connecteurs à levier : fil rouge
   (SO+) vers l'entrée GPIO, fil noir (SO−) vers la masse.
4. Arrêter le Pi n°1 **en journée, hors chauffe** (`sudo poweroff`), puis le
   débrancher : plus aucune chauffe automatique tant qu'il est éteint. Le rallumer
   avant 22h.
5. Remettre le tableau sous tension, **Pi encore débranché**. Mesurer chaque paire au
   multimètre, en continu et en alternatif : on doit lire environ 0 V. Toute
   autre valeur signale un mauvais fil : ne pas brancher le Pi. Sinon, relier la
   plaque au Pi et l'allumer.
6. Au multimètre, mesurer entre GPIO17 et GND sans charge sur le compteur : on
   doit lire environ 3,3 V. Pendant une impulsion (LED du compteur allumée),
   la tension descend vers 0 V. C'est trop bref pour un multimètre, alors on
   vérifie plutôt avec le logiciel.

**Ne branche pas le Pi en parallèle avec le Smartbee.** Une sortie S0 ne doit
alimenter qu'un seul récepteur, et la tension du Smartbee détruirait le GPIO.
On fait la bascule quand le Smartbee est retiré.

## 7. Logiciel

Deux programmes, séparés du contrôleur, qui lit leurs bases. Si `domotic-zelec`
s'arrête, **il n'y a plus de chauffe solaire** ; celle de nuit continue. Sans
`domotic-estimate`, le contrôleur garde la dernière puissance du ballon connue et
vise le temps de chauffe maximal.

| Programme | Rôle | Lancement |
|---|---|---|
| `domotic-zelec` | Compte les impulsions, écrit un relevé par compteur et par minute dans `zelec.sqlite` | service permanent |
| `domotic-estimate` | Estime la puissance du ballon et son temps de chauffe, prévoit l'excédent minimal pour chauffer au soleil ; écrit `estimate.sqlite` (méthode : [PLAN, §7](../PLAN.md)) | chaque jour à 6h |

Copier le projet ([déploiement, §6](deploiement-pi.md)), puis sur le Pi n°1 :

```bash
cd /opt/domotic
# Les deux extras ensemble : « --extra pi » seul désinstallerait ceux de l'interface web.
UV_PYTHON_DOWNLOADS=never uv sync --frozen --no-dev --extra web --extra pi
sudo cp config/zelec.example.toml /etc/domotic/zelec.toml
sudo cp deploy/domotic-zelec.service deploy/domotic-estimate.service deploy/domotic-estimate.timer /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable --now domotic-zelec domotic-estimate.timer
```

Pour l'interface web, ajouter `zelec_config = "/etc/domotic/zelec.toml"` à la
section `[web]` de `/etc/domotic/web.toml`, puis
`sudo systemctl restart domotic-web`. Le contrôleur n'a pas besoin de redémarrer.

Vérifier :

```bash
journalctl -u domotic-zelec -n 10      # puissance, impulsions comptées et rejetées, chaque minute
systemctl list-timers domotic-estimate.timer
sqlite3 -readonly /var/lib/domotic/zelec.sqlite \
  "select datetime(start_utc,'localtime'), meter, pulses from sample order by start_utc desc limit 6"
# kWh par jour
sqlite3 -readonly /var/lib/domotic/zelec.sqlite \
  "select date(start_utc,'localtime') d, meter, round(sum(wh)/1000,2) from sample group by d, meter order by d desc limit 10"
```

`sudo systemctl start domotic-estimate` relance l'estimation à tout moment. Elle
recalcule les 30 derniers jours et la prévision du jour, sans doublon.

## 8. Validation

| # | Test | Résultat attendu |
|---|---|---|
| 1 | Ballon en chauffe (environ 3 kW), le reste de la maison calme | Compteur « consommation » entre 3000 et 3500 W environ |
| 2 | Compter les clignotements de la LED du compteur pendant 1 min | Même nombre d'impulsions que le programme |
| 3 | Après 24 h, comparer l'écart d'index affiché sur le compteur | Écart d'index = somme des kWh enregistrés sur la période |
| 4 | Panneaux en production | Compteur « production » proche de la valeur Enphase. Attention : l'Envoy est en retard de 15 min au plus |
| 5 | Milieu de journée, production supérieure à la consommation | « consommation » ne varie pas quand la production varie. Sinon ce compteur est sur l'arrivée et voit les échanges avec le réseau : l'excédent serait faux. **Validé le 2027-01-02** sur les relevés du 30/12 au 02/01 : la consommation change de −0,03 ± 0,08 W quand la production change de 1 W (−1 attendu sur l'arrivée) |
| 6 | Nuit | Compteur « production » qui tombe vers 0 W |
| 7 | 24 h de fonctionnement | `rejetées` = 0, sinon il y a des parasites : ajouter le condensateur ou éloigner le câble |

## 9. Dépannage

| Symptôme | Cause probable |
|---|---|
| Aucune impulsion | SO+ et SO− inversés (c'est sans danger, il suffit de les permuter), mauvais GPIO, ou fil masse absent |
| Le GPIO reste à 0 en permanence | Optocoupleur toujours passant (polarité inversée sur certains modèles) ou court-circuit dans le câble |
| Puissance 10× ou 100× trop forte ou trop faible | `pulses_per_kwh` faux dans `zelec.toml` |
| Impulsions rejetées en nombre | Parasites sur le câble : ajouter le 100 nF, utiliser une paire torsadée, éloigner le câble de la puissance |
| `Permission denied` sur `/dev/gpiochip0` | Lancement à la main sans le groupe `gpio` : passer par le service, qui l'ajoute |

## 10. Limites actuelles

- Les impulsions émises pendant que le Pi est arrêté sont perdues, ainsi que
  celles de la dernière minute en cas de coupure de courant.
- Après une coupure de courant, les relevés restent en mémoire jusqu'à la réponse
  d'un serveur NTP : une seconde coupure avant cette réponse les perd.
- Une sortie S0 ne donne pas le sens du courant. Chaque compteur mesure ce que
  son câblage lui fait voir : le test 5 du §8 dit si « consommation » est bien
  celle de la maison.
- Le temps de chauffe prévu est affiché, pas appliqué (PLAN §9, point 2).
