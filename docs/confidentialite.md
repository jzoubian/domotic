# Règles de confidentialité

*En vigueur depuis le 2026-12-30.*

**domotic** est un projet personnel qui pilote un chauffe-eau solaire. Son accès à
Google Drive sert uniquement à sauvegarder les mesures de l'installation, sur le
Drive de la personne qui l'a installé et autorisé.

## Accès demandé

L'application demande la seule autorisation `drive.file` : elle ne voit que les
fichiers qu'elle a créés. Elle n'a accès ni aux autres fichiers du Drive, ni aux
e-mails, ni aux contacts.

## Données enregistrées sur le Drive

- Production solaire et consommation électrique du logement.
- Décisions du contrôleur du chauffe-eau, et sa configuration.

Ces données sont chiffrées avant l'envoi. La clé reste chez la personne qui a
installé l'application ; Google ne la reçoit pas.

## Utilisation et partage

- Les données servent seulement à restaurer l'installation après une panne.
- Elles ne sont ni vendues, ni partagées, ni utilisées pour la publicité.
- L'auteur du projet ne reçoit aucune donnée des installations faites par d'autres.

## Conservation et suppression

Par défaut, l'application garde les 7 dernières sauvegardes quotidiennes et les
12 dernières mensuelles, puis supprime les plus anciennes. Tout peut être effacé
à tout moment en supprimant le dossier `domotic` du Drive.

L'autorisation, conservée sur l'appareil qui fait les sauvegardes, se retire sur
<https://myaccount.google.com/connections>.

## Contact

Ouvrir un ticket sur <https://github.com/jzoubian/domotic/issues>.
