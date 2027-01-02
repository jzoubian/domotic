# Consignes pour l'agent

Contrôleur solaire du chauffe-eau. Commencer par le [README](README.md)
(modules, commandes), puis [PLAN.md](PLAN.md) (contexte, décisions, règles) et
[docs/](docs/) (procédures). Langue du projet : français, pour la doc, les
commentaires et les commits ; identifiants de code en anglais.

## Statut

*Mis à jour le 2027-01-02. Échéance : arrêt de Monabee vers le 31/12/2026.*

Cette section fait foi pour l'avancement ; le planning du PLAN (§5) est celui
d'origine.

- [x] Essai en simulation sur le portable
- [x] Déploiement sur le Raspberry Pi 3 (n°1), en simulation (`dry_run = true`)
- [x] Interface web : prototype testé sur le portable (panneaux Enlighten et Tempo)
- [x] Interface web : installée sur le Pi n°1, `http://192.168.1.250:8080` ([docs/interface-web.md](docs/interface-web.md))
- [x] Relevés dans le tableau : bobine, compteurs Zélec, pas de liaison C1-C2 (PLAN §2)
- [x] Heures creuses, contrôle NTP, prix, marche et arrêt forcés : testés sur le portable
- [x] Les mêmes, installés sur le Pi n°1 ([docs/deploiement-pi.md](docs/deploiement-pi.md), §9)
- [x] Shelly installé, joignable en `192.168.1.248`
- [x] Smartbee débranché, A2 relié au neutre, sélecteur du contacteur de nouveau fonctionnel (PLAN §6)
- [x] Configuration du Shelly, firmware 1.3.3
- [x] Commande réelle activée le 2026-12-20 à 19h57 ([docs/deploiement-pi.md](docs/deploiement-pi.md), §10)
- [x] Temps de chauffe par jour, complété en fin de nuit (PLAN §7) : installé sur le Pi n°1
- [x] Arrêt de la chauffe solaire au temps de chauffe atteint (PLAN §7) : testé sur le portable
- [x] Le même, installé sur le Pi n°1 le 2026-12-30 ([docs/deploiement-pi.md](docs/deploiement-pi.md), §9)
- [ ] Tests de validation (PLAN §8)
- [ ] Bascule définitive ; BeeNet et Smartbee rangés

Ensuite (v2), compteurs Zélec sur le Pi n°1 :

- [x] Lecture, estimation du chauffe-eau et panneau Suivi : testés sur le portable, impulsions simulées
- [x] Câblage et installation sur le Pi n°1 le 2026-12-30, impulsions reçues des deux compteurs ([docs/branchement-zelec.md](docs/branchement-zelec.md))
- [x] Validation du compteur « consommation » d'après les relevés (même guide, §8, test 5)
- [x] Chauffe solaire déclenchée sur l'excédent mesuré, vente du surplus comptée (PLAN §7) : testée sur le portable
- [x] Les mêmes, installées sur le Pi n°1 le 2027-01-02 ([docs/deploiement-pi.md](docs/deploiement-pi.md), §9)
- [ ] Première chauffe solaire sur l'excédent observée en réel
- [x] Temps de chauffe prévu : affiché seulement (décision du 2027-01-02, PLAN §7)
- [x] Temps de chauffe visé, ajusté de ± 5 min par jour selon la coupure du thermostat (PLAN §7) : testé sur le portable
- [x] Le même, installé sur le Pi n°1 le 2027-01-02 ([docs/deploiement-pi.md](docs/deploiement-pi.md), §9)
- [ ] Premier ajustement automatique (6h) vérifié
- [x] Coupure du thermostat repérée par les marches du ballon (PLAN §7) : testée sur le portable
- [x] La même, installée sur le Pi n°1 le 2027-01-02 ([docs/deploiement-pi.md](docs/deploiement-pi.md), §9)
- [x] Puissance du ballon : médiane de toutes les marches montantes (PLAN §7) : testée sur le portable
- [x] La même, installée sur le Pi n°1 le 2027-01-02 ([docs/deploiement-pi.md](docs/deploiement-pi.md), §9)
- [x] Couleur Tempo du lendemain demandée à partir de 11h (PLAN §10) : testée sur le portable
- [x] La même, installée sur le Pi n°1 le 2027-01-02 ([docs/deploiement-pi.md](docs/deploiement-pi.md), §9)

Historique sur plusieurs années (PLAN §9) :

- [x] Bilan d'énergie par jour et page Historique : testés sur le portable, avec une copie des bases du Pi et trois ans simulés
- [x] Les mêmes, installés sur le Pi n°1 le 2027-01-02, 13 journées reprises ([docs/deploiement-pi.md](docs/deploiement-pi.md), §9)
- [ ] Premier bilan automatique (6h) vérifié

Sauvegarde des données (PLAN §9) :

- [x] Copie, rotation, chiffrement et restauration : testés sur le portable, avec un dossier local à la place du Drive
- [x] Accès Google Drive autorisé, installation sur le Pi n°1 le 2026-12-30, première sauvegarde relue sur le portable ([docs/sauvegarde.md](docs/sauvegarde.md))
- [x] Première sauvegarde automatique (6h30) vérifiée : réussie chaque jour depuis le 2026-12-31
- [x] Une seule copie, plus une par version du logiciel (PLAN §9) : testée sur le portable
- [x] La même, installée sur le Pi n°1 le 2027-01-02, copies relues sur le portable ([docs/deploiement-pi.md](docs/deploiement-pi.md), §9)

Mot de passe du Shelly (PLAN §7) :

- [x] Authentification du contrôleur : testée sur le portable, avec un faux Shelly
- [x] Installée sur le Pi n°1, mot de passe activé sur le Shelly le 2027-01-02, marche forcée vérifiée ([docs/deploiement-pi.md](docs/deploiement-pi.md), §11)

Autres évolutions : PLAN §9.

**Tenue du statut**

- Quand une étape avance, mettre à jour cette section et sa date, dans le même
  commit que le travail concerné.
- Ne cocher une étape matérielle (électricien, Shelly, tests) que si
  l'utilisateur la confirme ou si un relevé la prouve.
- Quand une question ouverte du PLAN (§10) est tranchée, y noter la réponse.

## Règles de sûreté

- Toute la chauffe dépend du contrôleur et du Shelly, nuit comprise : pas
  d'horloge modulaire (décision du 2026-12-20, PLAN §3). Un changement ne doit
  donc pas pouvoir arrêter la chauffe de nuit sans que cela se voie.
- Toute incertitude (mesure, Tempo, heure) ouvre le Shelly en mode automatique.
  Seule la marche forcée passe outre, jours rouges compris ; elle a toujours une
  durée limitée.
- Toute fermeture du Shelly passe par le chien de garde `toggle_after`.
- Demander avant toute action sur l'installation réelle : passer
  `dry_run = false`, commander le Shelly, modifier ou redémarrer le Pi. La
  lecture seule (`journalctl`, `sqlite3 -readonly`) est libre.
- Ne jamais versionner ni afficher le jeton Enphase ni le mot de passe du Shelly.

## Code

- La décision (`water_heater.py`) et le comptage (`PulseMeter`) restent purs :
  ni entrée-sortie, ni lecture de l'horloge. De même `measure_day`, `predict`,
  `thermostat_cut` et `next_target` (`estimate.py`), `measure` (`surplus.py`) et `integrate_kwh` (`energy.py`). Durées calculées en UTC.
- Le contrôleur n'utilise que la bibliothèque standard. Toute dépendance
  ajoutée est justifiée et fixée à une version exacte.
- Les paramètres vont dans le TOML, pas dans le code. Un nouveau paramètre est
  ajouté à `config/config.example.toml` avec son unité.
- Les tests décrivent un comportement physique (scénario de journée, train
  d'impulsions). Une règle de décision modifiée entraîne son test et le PLAN §7.

## Documentation

Le README reste court : il présente le projet et renvoie ailleurs. Les
procédures vont dans `docs/`, les décisions et leurs raisons dans `PLAN.md`.
Chaque information n'a qu'un seul emplacement ; les autres y renvoient.

Les schémas (architecture, flux, câblage) sont écrits en Mermaid, dans un bloc
de code `mermaid`, et non en dessin ASCII. Avant de commiter, vérifier qu'ils
s'affichent, par exemple en rendant le bloc extrait dans un fichier `.mmd` :
`nix run nixpkgs#mermaid-cli -- -i schema.mmd -o schema.png` (sous NixOS,
ajouter `-p` avec un fichier JSON `{"args":["--no-sandbox"]}`).

## Commits

L'agent gère les commits et les crée sans demander, dès qu'un changement est
complet.

- Avant : `uv run pytest -q` passe, et `git diff` ne contient que le changement
  voulu. Ne pas embarquer de modifications faites par l'utilisateur sans lien
  avec la tâche : les lui signaler.
- Un commit par changement cohérent, code, tests et doc ensemble.
- Message : `type: résumé en français`, avec les types `feat`, `fix`, `docs`,
  `test`, `refactor`, `build`, `deploy`. Le corps explique le pourquoi si
  nécessaire.
- Directement sur `main` pour un changement simple ; branche, puis rebase et
  avance rapide, pour un travail en plusieurs étapes. Pas de commit de fusion.
- Demander avant de pousser vers un dépôt distant ou de réécrire des commits
  déjà présents sur `main`.

## Avant chaque push

Le dépôt GitHub est **public** : ce qui est poussé doit être considéré comme
divulgué, même supprimé ensuite. Avant chaque push vers GitHub, relire tout ce
qui part, messages de commit compris, et pas seulement l'état final des fichiers :
`git fetch origin`, puis `git log -p origin/main..main`.

- **Bloquant** : jeton, mot de passe, clé privée, code PIN réel, `rclone.conf`,
  identifiant ou code secret Google, configuration locale, base SQLite ; adresse
  postale, coordonnées GPS, téléphone, adresse MAC, numéro de série, numéro de
  compteur (PDL) ; relevés détaillés montrant quand la maison est vide.
- **Accepté, ne pas le signaler à nouveau** : le code `042137` des tests, qui est
  fictif ; le nom et l'adresse e-mail de l'auteur dans les commits ; les adresses
  IP locales, noms de machines, modèles et firmwares.
- En cas de doute ou de découverte : ne pas pousser, prévenir l'utilisateur sans
  afficher la valeur. Un secret déjà commité doit être retiré de l'historique
  non poussé, pas seulement du dernier commit. Déjà poussé, il doit être révoqué.
- Dire à l'utilisateur ce qui a été vérifié. Cette relecture ne remplace pas son
  accord pour pousser.
