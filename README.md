# Printer Monitoring

> Printer monitoring and management software

![License](https://img.shields.io/badge/license-Source--Available-orange)
![Commercial Use](https://img.shields.io/badge/commercial--use-permission--required-red)

# Moniteur d'imprimantes — Printer Monitor

Application de bureau **Python / Tkinter** pour surveiller un parc d'imprimantes : elle interroge chaque appareil en **SNMP** pour afficher ses niveaux de consommables (toners/cartouches, tambours/photoconducteurs, bouteille de récupération de toner, agrafes…), son statut et ses erreurs, met en évidence les machines à intervenir, enregistre un historique local et permet de rapprocher la CMDB interne avec l'inventaire du prestataire.

**Version : 1.5** · Auteur : Paolo DOS SANTOS PINTO ([www.pdsp.fr](https://www.pdsp.fr/)) · Windows (testé), toute plateforme Python/Tk.

## Fonctionnalités principales

- **Chargement d'un fichier CMDB** pour les imprimantes, compatible **XLSX/XLSM/XLTX/XLTM et CSV**, avec détection automatique des colonnes ; chemin **mémorisé** et **rechargement automatique** au démarrage.
- **Lecture SNMP des niveaux de consommables** : toner/cartouche (par couleur ⬛🟦🟥🟨), tambour/photoconducteur (y compris « Imaging Unit » et synonymes Lexmark), bouteille de récupération de toner (waste toner), agrafes, kits maintenance/développeur/four…
- **Seuils configurables** dans la configuration utilisateur : seuils de remplacement critiques (4 % par défaut toner/cartouche et tambour/photoconducteur), seuils d'avertissement orange (10 % toner / 15 % tambour par défaut) et seuil d'alerte bouteille de récupération (waste toner, 5 % par défaut) — plus **exceptions par modèle**.
- **Statuts et alertes visuels** : lignes colorées selon l'état, colonne « Messages » préfixée `[Critique]` le cas échéant, alertes machine (`prtAlertTable`), imprimante « DOWN » clignotante.
- **Tri** : « Défaut (alertes en premier) », « Niveau bas → haut », « Niveau haut → bas » ; **filtre par Grand site**.
- **Historique local SQLite** : instantanés après chaque rafraîchissement réussi, recherche, graphique d'évolution des consommables (lignes colorées par toner, tirets pour les tambours), comparaison de deux mesures, purge automatique (14 jours par défaut).
- **Rafraîchissement** manuel (tout / sélection), bouton **Arrêter** (arrêt coopératif) et **rafraîchissement automatique** programmable (60 min par défaut).
- **Export** (bouton « Exporter ») des lignes affichées, **Excel par défaut** : filtres actifs dès l'ouverture, en-tête figé, **une colonne par consommable** (toners et tambours noir / cyan / magenta / jaune, bouteille de récupération, agrafes, autres consommables présents : fusion, transfert…), en-têtes **et cellules aux couleurs des consommables** comme les pastilles de l'application (gris = niveau inconnu), pourcentages numériques affichés « 45 % » (tri, filtres, calculs). Format **CSV** possible dans la même boîte d'enregistrement (séparateur `;`, UTF-8 BOM) : texte seul, sans filtre ni couleur (le format ne le permet pas), repères ⬛🟦🟥🟨 dans l'en-tête ; valeur = % restant, « ? » = niveau inconnu, vide = absent.
- **Rapprochement de parc** (mode avancé) : comparaison CMDB ↔ inventaire client du prestataire, traduction vers la nomenclature interne, validation humaine avant toute écriture.
- Confort : splash screen au démarrage, thème moderne responsive, ajustement auto des colonnes, copie Ctrl+C cellule/ligne, ouverture de l'interface Web de l'imprimante par Ctrl+clic sur l'IP, **aide intégrée** dans l'application.
- **Interfaces Web des imprimantes sans alerte de certificat** : pendant chaque rafraîchissement, le certificat HTTPS de chaque imprimante est relevé en arrière-plan. Le Ctrl+clic sur l'IP ouvre l'interface dans **Chrome** (ou Edge à défaut) avec un **profil dédié à Printer Monitor** qui accepte ces certificats, même autosignés, expirés ou émis pour un autre nom que l'IP : aucune alerte, aucune confirmation, **aucun droit administrateur**, rien n'est installé dans Windows et le profil Chrome habituel n'est pas modifié. Mécanisme : option Chromium `--ignore-certificate-errors-spki-list` (empreintes des clés relevées), honorée uniquement avec un profil dédié ; Chrome affiche un bandeau « indicateur de ligne de commande non pris en charge », normal, qui se ferme d'un clic. Une imprimante jamais sondée est relevée à la volée au Ctrl+clic. Réglages : `printer_browser` (`auto`, `chrome`, `edge`, `systeme`) et `trust_policy.install_location` (`aucun` par défaut ; `utilisateur` réactive l'installation dans le magasin Windows de l'utilisateur, avec une confirmation Windows par certificat). Fenêtre « Certificats » (bouton dans les Paramètres) : état de chaque imprimante.
- **Stock des consommables** (bouton « Stock », modules `printer_monitor/stock.py` et `stock_dialog.py`) : stock actuel par référence et par site = dernier **inventaire mensuel** du site (dossier « Inventaires stock ») + **entrées** − **sorties** des fichiers journaliers postérieurs (dossier « Gestions des consommables », un fichier par jour). Une sortie = une colonne de type remplie (« Toner noir », « Bac Toner »…) pour le modèle de la ligne ; la référence est retrouvée par modèle + type dans le catalogue de l'inventaire (complété par la feuille DATA). Consommation moyenne sur 90 jours, consommables **en alerte dans Printer Monitor**, **seuil de commande** = besoin pendant le délai de livraison (au moins les consommables en alerte) + marge, et **stock cible** = seuil + consommation pendant la couverture voulue ; la marge ne s'applique qu'aux références sorties au moins 1 fois par mois. On ne propose de commander que si stock + commandes en cours ≤ seuil, et l'on recomplète alors jusqu'au stock cible. Un stock n'est jamais négatif : plus de sorties que l'inventaire et les entrées est signalé comme écart de saisie. Statuts Rupture / Urgent (épuisé avant l'arrivée d'une commande) / À commander / OK, export Excel de la **proposition de commande** (références Lyreco / ComputaCenter). Fichiers lus en **lecture seule** ; cache `printer_monitor_stock_cache.json` (chaque fichier journalier n'est lu qu'une fois). Réglages (dossiers, délai, couverture, période d'analyse, marge) dans « Paramètres… » de la fenêtre.
- **Fenêtres mémorisées par écran** : la fenêtre principale s'ouvre agrandie au premier lancement, puis sur l'écran, à la position, à la taille et dans l'état (agrandie ou non) du dernier usage ; chaque fenêtre secondaire s'ouvre sur l'écran de l'application (centrée la première fois, puis à sa dernière position) et suit l'application si celle-ci change d'écran. Les états sont stockés dans `printer_monitor_windows.json` et validés contre les écrans connectés (un écran débranché ne fait jamais disparaître une fenêtre).
- **Colonnes adaptées à la fenêtre** : les colonnes prennent la largeur de leur contenu et se partagent toute la largeur disponible (l'espace libre va aux colonnes « Messages » et « Localisation ») ; en manque de place, elles rétrécissent au prorata jusqu'à une largeur minimale lisible, et la barre horizontale n'apparaît que si même ces minima ne tiennent pas (≈ 1000 px). Une colonne redimensionnée à la main (glissement ou double-clic sur le séparateur) garde sa largeur.
- **Liste virtualisée** : le tableau n'affiche que les lignes visibles et recycle ses objets au défilement (≈ 330 objets pour 100 lignes, 486 pour 10 000) — fluide jusqu'à plusieurs milliers d'imprimantes.

## Sommaire

1. [Prérequis](#prérequis) · 2. [Installation](#installation) · 3. [Lancement](#lancement) · 4. [Utilisation](#utilisation) · 5. [Surveillance SNMP](#surveillance-des-imprimantes-et-récupération-snmp) · 6. [Consommables, seuils et alertes](#consommables-seuils-et-niveaux-dalerte) · 7. [Statuts et couleurs](#statuts-et-couleurs-des-lignes) · 8. [Tri et filtre](#tri-et-filtre-par-grand-site) · 9. [Rafraîchissement automatique](#rafraîchissement-automatique) · 10. [CMDB](#cmdb-chargement-format-et-mémorisation) · 11. [Table virtualisée](#table-des-imprimantes-rendu-virtualisé) · 12. [Historique](#historique-local) · 13. [Rapprochement de parc](#comparaison-cmdb--fichier-client-rapprochement-de-parc) · 14. [Exceptions par modèle](#exceptions-par-modèle) · 15. [Paramètres](#paramètres-disponibles) · 16. [Mode avancé](#mode-avancé-protégé-par-mot-de-passe) · 17. [Aide intégrée](#aide-intégrée) · 18. [Build](#création--build-de-exécutable) · 19. [Structure du projet](#structure-du-projet) · 20. [Notes](#notes) · 21. [📜 Licence](#-licence)

## Prérequis

- Python **3.8+** (3.10+ recommandé) avec Tkinter
- Dépendances (voir [`requirements.txt`](./requirements.txt)) :
  - `pysnmp>=7.1.27,<8.0.0`
  - `openpyxl>=3.1.0,<4.0.0`
  - `Pillow>=10.0.0,<11.0.0`

## Installation

1. Ouvrir un terminal dans le dossier du projet.
2. Installer les dépendances :

```powershell
python -m pip install -r requirements.txt
```

## Lancement

```powershell
python printer_monitor.py
```

Le fichier `printer_monitor.py` est un shim de compatibilité : le code réel est organisé dans le package [`printer_monitor/`](./printer_monitor). Une version exécutable autonome peut être produite avec PyInstaller (voir [Création / build](#création--build-de-exécutable)).

Au démarrage : splash screen, puis la **CMDB mémorisée est rechargée automatiquement** si le fichier existe toujours ; sinon l'application propose de sélectionner un nouveau fichier.

## Utilisation

1. Cliquer sur **« Charger CMDB »** et sélectionner le fichier XLSX ou CSV contenant les adresses IP.
2. Choisir un **Grand site** dans le filtre si nécessaire.
3. Cliquer sur **« Rafraîchir tout »** pour interroger les imprimantes en SNMP (« Rafraîchir sélection » pour une seule ; « Arrêter » interrompt une passe en cours sans perdre les données déjà récupérées).
4. Cliquer sur une imprimante pour afficher les **détails des consommables** (barres de niveau groupées par catégorie).
5. Cliquer sur **« Exporter CSV »** pour sauvegarder les résultats visibles dans un fichier CSV.
6. Ouvrir les **Paramètres** pour ajuster communauté/port SNMP, seuils d'alerte, exceptions par modèle, rafraîchissement automatique et historique.
7. Ouvrir l'**Aide** (bouton « Aide » de la barre d'outils) pour consulter la documentation utilisateur complète intégrée à l'application.
8. Ouvrir le **Mode avancé** (après mot de passe) pour les outils développeur/debug : Diagnostic SNMP, OID bruts, Logs détaillés, Rapprochement de parc, Fonctions de test.

## Surveillance des imprimantes et récupération SNMP

Chaque imprimante est interrogée en SNMP (v1/v2c, communauté et port configurables). La collecte est **parallélisée** (pool de threads, walks de colonnes concurrents, GETBULK quand le matériel le permet) et précédée d'un **sondage rapide de joignabilité** pour minimiser le temps de cycle sur les machines lentes ou hors ligne. Les réglages fins (timeouts, retries, `max_repetitions`, walks parallèles…) sont dans la section `"snmp"` du fichier de configuration.

La détection du **constructeur** se fait à partir de `sysDescr`, de la marque ou du modèle CSV ; le **fournisseur** adapté est ensuite sélectionné :

| Constructeur | Méthode de récupération des consommables |
|---|---|
| **Standard** (valeur par défaut) | MIB `Printer-MIB` : table `prtMarkerSupplies` (`1.3.6.1.2.1.43.11.1.1.x`) — description, type, niveau et capacité max. |
| **Lexmark** | MIB entreprise Lexmark (`1.3.6.1.4.1.641.6.4.4`) : toners, photoconducteurs, bouteille waste toner et agrafes, fusionnés avec la table standard (les kits/imaging units restent exposés par la Printer-MIB ; la capacité max standard est réutilisée si la table Lexmark n'en fournit pas). |
| **Brother** | Table standard en priorité ; si aucun pourcentage valide, repli sur les OID propriétaires Brother. |
| **Epson** | Standard WALK complet (index dynamiques) ; si partiel → FUSION vendor `...2.2.2.1.1` + Remote Mode `...44.1.1.2.1` (`st` ST2 0x0f = niveaux, `ii` = IQT metadata/UNKNOWN, `ia` = liste/UNKNOWN) + legacy : niveaux valides gardés, partiels transmis en « Niveau inconnu », jamais de valeur inventée. |
| **Générique** | Table standard uniquement. |

Le **statut** est lu via `prtGeneralStatus` (`other/unknown/idle/printing/warmup`) avec repli automatique sur `hrDeviceStatus` (`running/warning/testing/down`) pour les constructeurs qui ne l'implémentent pas (Lexmark, HP, Epson, Canon, Xerox, Ricoh, Kyocera, Samsung). Les **alertes machine** sont remontées via `prtAlertTable`.

> Si un fabricant n'expose ni les OID standard ni une MIB supportée, certains consommables peuvent ne pas être détectés.

## Consommables, seuils et niveaux d'alerte

Les consommables sont classés par catégorie (toner/cartouche, tambour/photoconducteur, bouteille de récupération, agrafes, developer, fuser, maintenance, autre) à partir de leur description SNMP. Chaque niveau est exprimé en **pourcentage** (`niveau / capacité max`) lorsque les valeurs sont plausibles.

Deux niveaux d'alerte (configurables dans les Paramètres) :

- **Seuil critique / remplacement** (rouge) : toner/cartouche **4 %**, tambour/photoconducteur **4 %** par défaut ;
- **Seuil d'avertissement** (orange) : toner/cartouche **10 %**, tambour/photoconducteur **15 %** par défaut ;
- **Bouteille de récupération de toner** : alerte à partir de **5 %** (« presque pleine »), traitée comme **critique/rouge** (à remplacer) jusqu'à pleine ;
- **Agrafes** : alerte fixe sous **10 %**, traitée comme **critique/rouge** (à remplacer).

Seuls toners/cartouches et tambours/photoconducteurs sont évalués avec ces seuils ; les autres catégories ont leur propre sémantique (`get_bottle_status` / `get_staples_status`). L'état global d'une machine est l'état le plus critique parmi tous ses consommables.

## Statuts et couleurs des lignes

Chaque ligne prend la couleur de son état le plus critique — la joignabilité prime sur les consommables :

| Couleur | État |
|---|---|
| Gris | Machine **hors ligne** (non joignable) |
| Rouge vif **clignotant** | Imprimante en erreur (**statut DOWN**, `hrDeviceStatus=5`) |
| Rouge clair | Erreur SNMP/code machine ou consommable au **seuil de remplacement** (dont bouteille de récup. **presque pleine ou pleine** et agrafes **quasi épuisées**) |
| Orange | Machine joignable mais **SNMP timeout**, ou consommable au **seuil d'avertissement** |

La colonne « Messages » détaille les causes ; les messages critiques sont préfixés `[Critique]` (hors ligne, erreur, statut DOWN, alerte machine critique, consommable critique, bouteille pleine), les avertissements n'ont pas de préfixe.

## Tri et filtre par Grand site

- Filtre **« Grand site »** : limite l'affichage aux imprimantes du site choisi (« Tous » réaffiche tout) ; le rafraîchissement et l'export ne portent que sur les lignes affichées.
- Tri **« Défaut (alertes en premier) »** : priorité hors ligne > erreur/alerte machine > consommable critique > consommable bas > normal, puis site/modèle/IP.
- Tri **« Niveau bas → haut »** / **« Niveau haut → bas »** : chaque machine est représentée par son **consommable le plus bas** (le plus critique) tous types confondus (toner, tambour, bouteille, agrafes…) ; niveaux inconnus placés en fin, départage inversé pour que les deux tris soient exactement symétriques.

## Rafraîchissement automatique

Activé par défaut toutes les **60 minutes** (réglable). Le compte à rebours :

- ne démarre qu'après le **chargement initial de la CMDB**, jamais au simple lancement du logiciel ;
- redémarre après chaque changement de Grand site / CMDB / paramètres ;
- ne provoque **jamais deux rafraîchissements simultanés** (il attend la fin d'une passe manuelle en cours) ;
- est reprogrammé à la fin de chaque passe automatique.

## CMDB : chargement, format et mémorisation

**Formats acceptés** : `.xlsx`, `.xlsm`, `.xltx`, `.xltm` (via openpyxl) et `.csv` (séparateur `,`, `;` ou tabulation détecté automatiquement, encodage UTF-8 avec BOM accepté).

- Pour un classeur Excel, la feuille nommée **`CMDB`** est lue en priorité, puis la **troisième feuille** si elle existe, sinon la première. Dans ce style « CMDB », les colonnes sont lues à **position fixe** :
  - colonne 1 : `Grand site` · colonne 4 : adresse IP · colonne 5 : tatouage · colonne 7 : modèle · colonne 13 : localisation.
- Sinon, les colonnes sont **détectées par leur en-tête** : `IP` / `Adresse` / `Address` (une URL dont l'hôte est une IPv4, ex. `http://10.0.0.15/`, est acceptée), `Tatouage` / `Tag` / `Asset`, `Marque` / `Brand` / `Manufacturer`, `Modèle` / `Model`, `Grand site` / `Site`, `Localisation` / `Location` / `Emplacement`.
- Les lignes dont l'adresse est un **état métier** — `RETIRE`, `RETRAIT`, `HORS RESEAU`, `HORS RLE`, `COLIMO`, `HORS SERVICE` — sont ignorées : ce ne sont pas des adresses. La reconnaissance passe par le registre partagé `printer_monitor/presta/conventions.py`.
- Les imprimantes sont triées par site puis IP après chargement.

Exemple CSV générique :

```csv
Grand site,IP,Tatouage
Site A,192.168.1.10,DSP-001
Site B,192.168.1.11,PI-005
```

**Mémorisation** : le chemin du dernier fichier chargé est enregistré dans `"cmdb_path"` (`printer_monitor_config.json`). Au démarrage suivant, la CMDB est **rechargée automatiquement** ; si le fichier mémorisé est introuvable ou illisible, une boîte de dialogue propose d'en sélectionner un nouveau.

## Table des imprimantes (rendu virtualisé)

La liste des imprimantes est affichée par une **table virtualisée**
([`printer_monitor/vtable.py`](./printer_monitor/vtable.py)) : un canevas unique
dessine l'en-tête (fixe), les cellules et les **chips** (pastilles de
consommables/statut) directement dans les cellules. Seules les lignes
**visibles** existent sous forme d'objets graphiques, et ces objets sont
**recyclés** au défilement.

- **Fluidité** : le nombre d'objets de rendu reste borné (≈ 330 pour 100
  imprimantes, 486 pour 10 000) ; le coût de défilement, du premier rendu et de
  la sélection est constant quelle que soit la taille de la liste.
- **Interactions inchangées** : clic, Ctrl+clic sur l'adresse IP (ouverture de
  l'interface Web), Ctrl+C (cellule ou ligne), double-clic et glissement d'un
  séparateur de colonne, molette, barres de défilement, flèches/Page/Début/Fin,
  ajustement automatique des colonnes, filtres et tri.
- **Cohérence** : la sélection, les valeurs et les tags de couleur vivent dans le
  **modèle** ; un objet graphique n'est qu'une vue temporaire d'une ligne, si
  bien qu'un défilement ne peut ni perdre une sélection ni déclencher une action
  sur la mauvaise ligne.
- **Infobulle** : une cellule tronquée (« … ») affiche sa valeur complète au
  survol.
- **Comparaison** : l'ancien composant (`ttk.Treeview` + overlays de chips) reste
  disponible pour comparaison/diagnostic en définissant la variable
  d'environnement `PRINTERMONITOR_LEGACY_TABLE=1` avant le lancement.

## Historique local

Le bouton **« Historique »** ouvre la fenêtre dédiée, alimentée par une base **SQLite** (`printer_monitor_history.db`) :

- un **instantané** (statut + niveaux par couleur C/M/Y/K des toners et tambours, bouteille de récupération) est enregistré **automatiquement après chaque rafraîchissement réussi** — aucune interrogation SNMP n'est faite depuis cette fenêtre ;
- **recherche en direct** d'une imprimante (IP, nom, modèle, site) ;
- **graphique d'évolution** des consommables (niveau en % selon la date, module [`printer_monitor/history_chart.py`](./printer_monitor/history_chart.py)) : trait plein par toner/cartouche dans sa couleur réelle (⬛🟦🟥🟨), tirets pour les tambours/photoconducteurs, pointillés pour la bouteille de récupération, zones d'alerte selon les seuils configurés ; survol pour lire les valeurs, clic sur un point pour sélectionner la mesure, clic sur la légende pour masquer/afficher une série ;
- liste des mesures disponibles ; **Ctrl+clic** pour en sélectionner deux et les **comparer** ; les mesures sélectionnées sont mises en évidence sur le graphique ;
- **« Nettoyer l'historique »** : suppression totale après confirmation (irréversible) ;
- **rétention** configurable (14 jours par défaut) avec purge automatique ; l'historique peut être désactivé dans les Paramètres.

## Comparaison CMDB ↔ fichier client (Rapprochement de parc)

Accessible depuis le **mode avancé** (bouton « Rapprochement de parc », module `printer_monitor/presta/`), le rapprochement compare la CMDB interne (feuille « CMDB ») avec l'inventaire mensuel du **prestataire** (feuille « Parc … selon contrat », table des sites du client). Chaîne de traitement :

1. **Identification** : tatouage, puis n° de série, puis adresse MAC ;
2. **Apprentissage** : les paires confirmées alimentent des dictionnaires (sites, bâtiments, étages, bureaux, modèles) ;
3. **Traduction** : chaque valeur client est traduite vers la nomenclature interne avec un niveau de confiance par champ (la CMDB reste la référence maître) ;
4. **Comparaison** champ par champ sur les champs traduits, par **convention de champ** (`presta/conventions.py`) : une différence de nommage ou de formatage (« LE BLAYAIS »/« BLAYAIS », « 19 M »/« 19M », `10.0.0.1`/`https://10.0.0.1`) n'est **pas** une modification ;
5. **Classement** : onglets **Ajouts 🟢 / Modifications 🟠 / Retraits 🔴 / Anomalies 🟣 / Sans changement ⚪**, avec filtres et « Voir la traduction » détaillée.

**États métier et conventions** (colonnes de la CMDB qui ne contiennent pas toujours des données) :

- une adresse peut être remplacée par un **état** : `RETIRE` (matériel déjà retiré), `HORS RESEAU` (présent, sans IP exploitable), `COLIMO`, `HORS SERVICE` ;
- ces lignes ne sont **jamais proposées en retrait** (les vider détruirait une information réelle) et ne sont **jamais écrasées** par une adresse : elles deviennent une anomalie nommée (`reapparition` si la CMDB dit « retiré » alors que le matériel est présent, `etat_special` sinon) ;
- les valeurs écrites respectent la **convention de la CMDB** : une IP est toujours écrite `https://IP`, y compris pour les ajouts ;
- le rapport affiche les **conventions appliquées**, groupées et chiffrées (« Site : CHOOZ AMEN → CHOOZ — 154 équipements — aucune modification ») au lieu de les compter comme anomalies.

Règles de sécurité :

- rien n'est écrit sans **validation humaine explicite** (sélection par ligne ou application en masse) ;
- avant toute écriture : création d'un fichier de sauvegarde **`.bak`**, écriture transactionnelle via fichier temporaire + remplacement atomique ;
- seules certaines colonnes peuvent être modifiées — les colonnes internes (SPECIFITE, STATUT, COMMENTAIRES, garanties manuelles…) ne sont jamais écrasées ;
- les correspondances validées sont **mémorisées** (`printer_monitor_reconcile_map.json`) pour les imports suivants ;
- chaque synchronisation appliquée est journalisée dans `printer_monitor_presta_sync.jsonl` (équipement, champ, ancienne/nouvelle valeur, date, source).

## Exceptions par modèle

La section « Exceptions par modèle » des Paramètres permet de définir des **seuils critiques différents pour certains modèles** : chaque règle associe une liste de modèles (étiquettes ajoutables/supprimables) aux seuils toner/cartouche et tambour/photoconducteur à appliquer.

- Correspondance par **mot entier**, insensible à la casse, sur le modèle SNMP ou CMDB (« X921 » correspond à « Lexmark X921 » mais pas à « X9210 ») ;
- Priorité : exception correspondant au modèle → sinon seuil global ;
- Valeurs par défaut livrées : `{X921, X922, CS923} → toner 5 % / tambour 10 %` et `{CS943} → toner 10 % / tambour 10 %`.

## Paramètres disponibles

Boîte de dialogue **« Paramètres SNMP et seuils »** (persistée dans `printer_monitor_config.json`) :

| Paramètre | Défaut |
|---|---|
| Communauté SNMP | `public` |
| Port SNMP | `161` |
| Seuil remplacement toner/cartouche (%) | 4 |
| Seuil remplacement tambour/photoconducteur (%) | 4 |
| Seuil alerte toner/cartouche (%) | 10 |
| Seuil alerte tambour/photoconducteur (%) | 15 |
| Seuil alerte bouteille récup. (%) | 5 |
| Exceptions par modèle | voir ci-dessus |
| Rafraîchissement automatique (activation + intervalle min) | activé, 60 min |
| Historique (activation + rétention jours) | activé, 14 jours |

Réglages avancés (édition manuelle du JSON, pris en compte au redémarrage) — section `"snmp"` : `get_timeout`, `get_retries`, `walk_timeout`, `walk_retries`, `probe_timeout`, `probe_retries`, `max_repetitions`, `parallel_walks`, `walk_workers`. Ces réglages accélèrent la collecte sans modifier les résultats affichés.

## Mode avancé (protégé par mot de passe)

Les options développeur/debug sont **masquées par défaut**. Pour les afficher, il faut être authentifié via le bouton **« Mode avancé »** de la barre d'outils.

Une fois authentifié, les outils suivants sont affichés :

- **Diagnostic SNMP** : écrit tous les OID (SNMP WALK non filtré sur `1.3.6.1.2.1.43.11` puis `1.3.6.1.4.1.641`) d'une imprimante sélectionnée dans un fichier texte ;
- **OID bruts** : visualise à l'écran les OID bruts (type + valeur) d'une imprimante sélectionnée ;
- **Logs détaillés** : affiche la fin du fichier `printer_monitor.log` ;
- **Rapprochement de parc** : ouvre l'interface de comparaison CMDB ↔ inventaire client du prestataire (voir section dédiée) ;
- **Alertes bouteilles / agrafes** : analyse légère de **toutes** les imprimantes de la CMDB, quel que soit le filtre (seuls les consommables sont lus, sur des copies : le tableau principal n'est pas modifié), liste des bouteilles de récupération presque pleines / pleines (seuil des Paramètres) et des agrafes à remplacer (≤ 10 %), regroupées par Grand site. **Analyse accélérée** (option « Seulement les modèles équipés », cochée par défaut) : les modèles qui n'ont ni bac de récupération ni agrafes d'après la feuille DATA du dernier fichier journalier de gestion des consommables (ex. MS823, MS521) ne sont pas interrogés, ainsi que les modèles absents du catalogue mais vus au moins 3 fois sans ces consommables (mémoire `printer_monitor_equipement_modeles.json`) ; les modèles inconnus restent analysés. 24 analyses en parallèle et mémoire SNMP conservée d'une analyse à l'autre (pas de nouvelle attente GETBULK sur les machines qui le refusent). Durée et nombre de machines exclues affichés en fin d'analyse ; **un e-mail par Grand site** au technicien dédié (adresse mémorisée par site, double-clic pour la saisir, copie possible). Envoi : Outlook en **brouillons à relire** (défaut) ou envoi direct, serveur SMTP (relais d'entreprise), ou messagerie par défaut ; repli automatique sur la messagerie par défaut si Outlook n'est pas pilotable. Confirmation avant tout envoi. **Modèle de l'e-mail modifiable** (bouton « Modèle de l'e-mail… ») : objet, corps, ligne par imprimante et textes d'alerte, avec variables à insérer (`{site}`, `{date}`, `{heure}`, `{resume}`, `{liste}`, `{nb_imprimantes}`… ; par imprimante `{tatouage}`, `{ip}`, `{modele}`, `{emplacement}`, `{alertes}` ; niveau `{pct}`), aperçu en direct et retour au modèle par défaut ;
- **Versions des firmwares** : relevé de la version du firmware de toutes les machines de la CMDB (tous les Grands sites), avec tatouage, IP, localisation, modèle CMDB et modèle renvoyé en SNMP ; choix **IMP**, **MFP** ou les deux (et des machines de type inconnu). Aucun objet SNMP standard n'existe pour le firmware : sources par constructeur (Lexmark : description système ; Brother : carte réseau ; HP / Kyocera : MIB constructeur), puis ENTITY-MIB, logiciels installés et description système ; la **source** de chaque valeur est affichée. Onglet « Synthèse par modèle » (versions présentes par modèle, pour repérer les machines non à jour), export Excel. Le **type IMP / MFP** vient de la colonne « Type » de la CMDB (colonne T, ou en-tête « Type »), sinon du catalogue « Modèles » du fichier de gestion des consommables, des autres machines du même modèle, du nom du modèle, puis du modèle renvoyé en SNMP ;
- **Stock global (tous les sites)** (modules `printer_monitor/stock_global.py` et `stock_global_dialog.py`) : même calcul que le stock d'un site, pour **tous les sites à la fois**, à partir du fichier de supervision **`SS2T_….xlsx`** (trouvé automatiquement à côté de l'application, ou choisi dans « Paramètres… ») : feuilles `Entrée` / `Sorties` (référence posée lue dans les colonnes de droite), `Dernier inventaire` (une colonne par site), `PMKIT` (kits, date en B1) et `DATA`. La feuille d'inventaire n'étant pas datée, la date retenue pour chaque site est la **fin du dernier mois pointé** dans `pointage inventaire` (« abs », « vacances »… ne comptent pas) ; elle peut être forcée dans les paramètres. Statuts : **Rupture** (stock nul alors que la référence est consommée), **Urgent** (stock épuisé avant l'arrivée d'une commande passée aujourd'hui, consommables en alerte dans Printer Monitor déduits), **À commander**, OK. Onglets « Détail par site », « Synthèse par site » (double-clic : détail du site) et « Par référence (tous sites) » ; filtre ruptures + urgences / à commander / tout ; **« Copier le résumé »** (texte prêt à coller dans un e-mail à la supervision consommables) et **export Excel** (feuilles Urgences, À commander, Par site, Par référence, Stock complet, Paramètres). Les kits dont l'inventaire (feuille PMKIT) date de plus de 3 mois avant l'inventaire principal sont « À vérifier » (stock « ? », rien à commander). Les mouvements à date impossible (ex. 2602), de site inconnu ou sans référence au catalogue sont listés à part. Première lecture ≈ 10 s, puis instantanée tant que le fichier ne change pas (cache `printer_monitor_ss2t_cache.json`).
- **Fonctions de test** : ping (appareil sélectionné **ou toute la liste affichée**, en respectant le filtre « Grand site » en vigueur), export CSV des résultats de ping, test SNMP GET (`sysName`) ;
- **Verrouiller** : re-masque les options.

Le bouton passe à **« Mode avancé (actif) »** tant que le mode est déverrouillé ; cliquer dessus (ou sur « Verrouiller ») re-masque les options.

### Mot de passe

Le mot de passe administrateur est vérifié par un **dérivé scrypt salé codé en dur** dans [`printer_monitor/auth.py`](./printer_monitor/auth.py) (scrypt N=2¹⁴, r=8, p=1, comparaison en temps constant) :

- aucun mot de passe en clair ni dans le code ni dans la configuration ;
- aucune valeur du fichier `printer_monitor_config.json` ne permet de substituer son propre mot de passe (l'ancienne clé `advanced.password_hash`, obsolète, est ignorée et supprimée à la migration) ;
- pour remplacer le mot de passe administrateur, le module `auth.py` doit être mis à jour par le développeur avec un nouveau sel et le nouveau dérivé scrypt correspondant (générés hors-ligne).

## Aide intégrée

Le bouton **« Aide »** de la barre d'outils ouvre une documentation utilisateur complète directement dans l'application (fenêtre stylée avec le thème existant, module [`printer_monitor/help.py`](./printer_monitor/help.py)) : utilisation générale, chargement/mémorisation de la CMDB, tri et filtre, rafraîchissement (manuel et automatique), signification des statuts et couleurs, seuils et alertes, exceptions par modèle, actions du tableau, historique, paramètres, mode avancé/rapprochement de parc, ainsi qu'une section **« Licence »** qui affiche le contenu intégral du fichier [`LICENSE`](./LICENSE) sans modification.

Le bouton **« Licence »** de la barre d'outils ouvre directement une fenêtre dédiée affichant le contenu intégral du fichier [`LICENSE`](./LICENSE) (résumé des conditions si le fichier est absent ou vide).

## Création / build de l'exécutable

Un fichier [PrinterMonitor.spec](./PrinterMonitor.spec) PyInstaller est fourni (application fenêtrée mono-fichier, icône `PrinterMonitor.ico`, bannières/logos et fichier `LICENSE` embarqués, dépendances pysnmp cachées incluses) :

```powershell
python -m pip install pyinstaller
pyinstaller PrinterMonitor.spec
```

Le résultat est produit dans `dist/PrinterMonitor.exe`.

## Structure du projet

```
printer_monitor.py            # Shim de compatibilité (point d'entrée)
printer_monitor/              # Package principal
├── app.py                    # Interface principale (tableau, détails, réglages…)
├── vtable.py                 # Table virtualisée (en-tête, cellules, chips)
├── chips.py                  # Chips : disposition (logique pure) + ancien overlay
├── snmp.py                   # Collecte SNMP + fournisseurs constructeurs
├── models.py                 # PrinterDevice / PrinterSupply
├── config.py                 # Configuration JSON + valeurs par défaut
├── history.py                # Historique SQLite
├── history_chart.py          # Graphique d'évolution des consommables (Canvas)
├── auth.py                   # Mot de passe du mode avancé (scrypt)
├── help.py, md_text.py       # Fenêtres d'aide et de licence (rendu Markdown)
├── theme.py                  # Thème visuel (palette, styles ttk)
├── window_state.py           # Position / taille des fenêtres (multi-écrans)
├── main_export.py, table_export.py  # Exports Excel / CSV
├── tls_certs.py, printer_browser.py # Certificats HTTPS, navigateur dédié
├── stock.py, stock_dialog.py # Stock des consommables d'un site
├── stock_global.py, stock_global_dialog.py  # Stock de tous les sites
├── consumable_alerts.py, consumable_alerts_dialog.py  # Bouteilles / agrafes
├── firmware.py, firmware_dialog.py, device_kind.py    # Firmwares, IMP / MFP
├── widgets.py, splash.py, ping.py, utils.py, main.py
└── presta/                   # Rapprochement de parc CMDB ↔ prestataire
    ├── importer.py, catalogue.py, learning.py, mapping_store.py
    ├── translation.py, normalize.py, reconcile.py, cmdb_writer.py
    └── dialog.py, sync_history.py, diagnostic.py
requirements.txt              # Dépendances (versions bornées)
PrinterMonitor.spec           # Build PyInstaller
example_printers.csv          # Exemple de fichier imprimantes
LICENSE                       # Licence (texte intégral)
```

## Notes

- Le script utilise les OID standard de la MIB `Printer-MIB` pour les consommables, complétés par les MIB entreprises Lexmark/Brother/Epson quand elles sont nécessaires.
- Si le fabricant de l'imprimante n'expose pas ces OID, les consommables peuvent ne pas être détectés.
- Les fichiers créés au fil de l'eau : `printer_monitor_windows.json` (positions des fenêtres), `printer_monitor_config.json` (configuration), `printer_monitor.log` (journal), `printer_monitor_history.db` (historique SQLite), `printer_monitor_reconcile_map.json` (correspondances du rapprochement), `printer_monitor_presta_sync.jsonl` (journal des synchronisations).
- Un mot de passe administrateur du mode avancé est requis pour les outils debug ; il est géré comme décrit dans [Mode avancé](#mode-avancé-protégé-par-mot-de-passe).

## 📜 Licence

Printer Monitoring est distribué sous la **Printer Monitoring Community License v1.0**.

Le code source est accessible et peut être utilisé, étudié et modifié pour un usage personnel ou interne en entreprise.

**La vente, la redistribution commerciale, l'intégration dans un produit commercial et les services SaaS payants ne sont pas autorisés sans l'accord préalable du détenteur des droits.**

Pour toute utilisation commerciale, une **licence commerciale distincte** doit être obtenue auprès du détenteur des droits.

Voir le fichier [`LICENSE`](./LICENSE) pour consulter l'intégralité des conditions.

**Copyright © 2026 Paolo DOS SANTOS PINTO ([www.pdsp.fr](https://www.pdsp.fr/))**

> Printer Monitoring est un projet **source-available** et non un projet Open Source au sens officiel de l'OSI.



