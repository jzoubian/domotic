# Brancher les compteurs Zélec EM380PU sur le Raspberry Pi

Ce guide explique comment lire les deux compteurs Zélec (consommation et production) par
leur sortie impulsions, sur le Pi n°2, avec le module `domotic.zelec`.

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
| 1 | Pi n°2 complet : alimentation 5,1 V 2,5 A, microSD, réseau | Lecture |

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

L'index affiché n'est pas relevé : le programme tient son propre index, remis à
zéro chaque jour à minuit.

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

## 5. Schéma

Le montage est le même pour chaque compteur :

```mermaid
flowchart LR
    subgraph pi["Raspberry Pi 3"]
        v33["Broche 1<br>3,3 V"]
        gpio["Broche 11<br>GPIO17"]
        gnd["Broche 9<br>GND"]
    end
    subgraph board["Plaque (côté Pi)"]
        r_pull["Résistance<br>4,7 kΩ"]
        r_series["Résistance<br>1 kΩ"]
        sig(["Point SIGNAL<br>(bornier, vis +)"])
        cap["Condensateur 100 nF<br>(facultatif)"]
        mass(["Point MASSE<br>(bornier, vis −)"])
    end
    subgraph meter["Compteur Zélec (sortie S0)"]
        so_plus["SO+<br>fil rouge"]
        opto["Optocoupleur interne<br>(contact fermé à chaque impulsion)"]
        so_minus["SO−<br>fil noir"]
    end
    v33 --- r_pull --- sig
    gpio --- r_series --- sig
    sig --- cap --- mass
    gnd --- mass
    sig ---|"paire torsadée, fil 1"| so_plus
    mass ---|"paire torsadée, fil 2"| so_minus
    so_plus --- opto --- so_minus
    classDef power fill:#fde0dc,stroke:#c62828,color:#000
    classDef signal fill:#fff3cd,stroke:#e69100,color:#000
    classDef ground fill:#e0e0e0,stroke:#424242,color:#000
    class v33 power
    class gpio,sig,so_plus signal
    class gnd,mass,so_minus ground
    linkStyle 0 stroke:#c62828,stroke-width:2px
    linkStyle 1,2,3,4,7,9 stroke:#e69100,stroke-width:2px
    linkStyle 5,6,8,10 stroke:#424242,stroke-width:2px
```

Il n'y a que deux points de jonction sur la plaque, à ne jamais relier
directement entre eux :

- **SIGNAL** (orange) : les deux résistances, le condensateur s'il y en a un,
  et le fil rouge SO+ y sont soudés ou vissés ensemble. Le 3,3 V et le GPIO n'y
  arrivent qu'**à travers leur résistance**, jamais en direct. Il y a un point
  SIGNAL par compteur.
- **MASSE** (gris) : le GND du Pi, l'autre patte du condensateur et le fil noir
  SO−. Elle est commune aux deux compteurs.

Au repos, SIGNAL est à 3,3 V. À chaque impulsion, l'optocoupleur du compteur
relie SIGNAL à MASSE, et le GPIO voit la tension tomber vers 0 V.

Pour le compteur « production », c'est le même montage sur GPIO27 (broche 13),
avec deux autres résistances, son propre point SIGNAL et une deuxième paire du
câble.

Quelques règles :

- La résistance de 4,7 kΩ et celle de 1 kΩ se placent **côté Pi**. Seuls deux
  fils par compteur partent vers le tableau.
- Utilise **une paire torsadée par compteur**, par exemple orange/blanc-orange
  pour la consommation et vert/blanc-vert pour la production.
- Ne fais pas passer le câble collé aux câbles de puissance sur toute sa
  longueur. Les croisements ne posent pas de problème.

## 6. Branchement, étape par étape

1. **Essai sur table, avant d'aller au tableau.** Câble les résistances sur le
   Pi sans compteur, installe le logiciel (§7) et lance `domotic-zelec`.
   Relie brièvement le fil SO+ à la masse avec un bout de fil : une impulsion
   doit être comptée, et parfois rejetée à cause des rebonds du contact. Le
   compteur réel ne rebondit pas.
2. **Hors tension**, étiqueter les fils « consommation » et « production », puis
   les débrancher **côté Smartbee**. On garde ainsi les fils rouge et noir déjà
   en place, sans toucher aux bornes des compteurs.
3. Raccorder chaque paire torsadée avec les connecteurs à levier : fil rouge
   (SO+) vers l'entrée GPIO, fil noir (SO−) vers la masse.
4. Remettre sous tension, **Pi encore débranché**. Mesurer chaque paire au
   multimètre, en continu et en alternatif : on doit lire environ 0 V. Toute
   autre valeur signale un mauvais fil : ne pas brancher le Pi. Sinon, relier la
   plaque au Pi et l'allumer.
5. Au multimètre, mesurer entre GPIO17 et GND sans charge sur le compteur : on
   doit lire environ 3,3 V. Pendant une impulsion (LED du compteur allumée),
   la tension descend vers 0 V. C'est trop bref pour un multimètre, alors on
   vérifie plutôt avec le logiciel.

**Ne branche pas le Pi en parallèle avec le Smartbee.** Une sortie S0 ne doit
alimenter qu'un seul récepteur, et la tension du Smartbee détruirait le GPIO.
On fait la bascule quand le Smartbee est retiré.

## 7. Logiciel

Sur le Pi n°2 (Raspberry Pi OS Lite 64 bits), avec le dépôt installé comme
indiqué dans [deploiement-pi.md](deploiement-pi.md) (§5 et §6) :

```bash
cd /opt/domotic && sudo uv sync --frozen --no-dev --extra pi   # gpiod 2.6.0, version fixée
sudo cp config/zelec.example.toml /etc/domotic/zelec.toml
sudo usermod -aG gpio domotic                                  # accès à /dev/gpiochip0
sudo install -d -o domotic /var/lib/domotic                    # index journaliers
sudo -u domotic /opt/domotic/.venv/bin/domotic-zelec --config /etc/domotic/zelec.toml
```

Toutes les `report_s` secondes, le programme affiche par compteur la puissance,
l'énergie du jour, le nombre d'impulsions et le nombre d'impulsions rejetées. Il
enregistre aussi les kWh du jour dans `zelec.sqlite`, une ligne par jour et par
compteur :

```bash
sqlite3 -readonly /var/lib/domotic/zelec.sqlite "select day, meter, kwh from daily order by day desc limit 10"
```

## 8. Validation

| # | Test | Résultat attendu |
|---|---|---|
| 1 | Ballon en chauffe (environ 3 kW), le reste de la maison calme | Compteur « consommation » entre 3000 et 3500 W environ |
| 2 | Compter les clignotements de la LED du compteur pendant 1 min | Même nombre d'impulsions que le programme |
| 3 | Après 24 h, comparer l'écart d'index affiché sur le compteur | Écart d'index = somme des kWh enregistrés sur la période |
| 4 | Panneaux en production | Compteur « production » proche de la valeur Enphase. Attention : l'Envoy est en retard de 15 min au plus |
| 5 | Nuit | Compteur « production » qui tombe vers 0 W |
| 6 | 24 h de fonctionnement | `rejetées` = 0, sinon il y a des parasites : ajouter le condensateur ou éloigner le câble |

## 9. Dépannage

| Symptôme | Cause probable |
|---|---|
| Aucune impulsion | SO+ et SO− inversés (c'est sans danger, il suffit de les permuter), mauvais GPIO, ou fil masse absent |
| Le GPIO reste à 0 en permanence | Optocoupleur toujours passant (polarité inversée sur certains modèles) ou court-circuit dans le câble |
| Puissance 10× ou 100× trop forte ou trop faible | `pulses_per_kwh` faux dans `zelec.toml` |
| Impulsions rejetées en nombre | Parasites sur le câble : ajouter le 100 nF, utiliser une paire torsadée, éloigner le câble de la puissance |
| `Permission denied` sur `/dev/gpiochip0` | L'utilisateur n'est pas dans le groupe `gpio` |

## 10. Limites actuelles

- Les impulsions émises pendant que le Pi est arrêté sont perdues, ainsi que
  celles de la dernière minute en cas de coupure de courant.
- Une sortie S0 ne donne pas le sens du courant. Chaque compteur mesure ce que
  son câblage lui fait voir (voir le relevé du §3).
- Les valeurs restent sur le Pi n°2. Leur transmission au contrôleur et à
  l'interface web (MQTT ou journal SQLite) reste à faire (PLAN §9,
  point 2).
