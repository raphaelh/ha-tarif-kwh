<picture>
  <source media="(prefers-color-scheme: dark)" srcset="custom_components/tarif_kwh/brand/dark_logo@2x.png">
  <img src="custom_components/tarif_kwh/brand/logo@2x.png" alt="Tarif kWh" height="64">
</picture>

# Tarif kWh pour Home Assistant

Intégration Home Assistant (installable par [HACS](https://hacs.xyz)) qui expose le **prix TTC du kWh du Tarif Bleu EDF**
(Base, Heures pleines/creuses, Tempo, EJP) sous forme de capteurs. Les prix viennent du projet
[raphaelh/tarif-kwh](https://github.com/raphaelh/tarif-kwh), publiés sur <https://raphaelh.github.io/tarif-kwh/>.

> **Projet non officiel**, sans lien avec EDF, la CRE ou les pouvoirs publics. Les prix sont issus de publications
> officielles, sans garantie : vérifiez sur votre facture.

> **English** — Home Assistant integration (HACS) exposing the **regulated French electricity price** (EDF *Tarif
> Bleu*: Base, Peak/Off-peak, Tempo, EJP) as sensors: price per kWh incl. tax for each period, yearly subscription, and a
> **Current price** sensor usable as the price entity of the **Energy** dashboard. Prices come from
> [raphaelh/tarif-kwh](https://github.com/raphaelh/tarif-kwh) (official sources, checked twice a day), read once a day
> and cached locally; a new tariff applies at midnight on its effective date. Setup: add this repository as a custom
> repository in HACS (category *Integration*), install, restart, then add *Tarif kWh*. Pick the option and power, then
> the one setting that option needs: Tempo colour entity, EJP peak-day entity, or your meter's off-peak hours
> (one set for the whole year, or one for summer and one for winter). The interface is translated into English and
> French. Unofficial project, no warranty.

## Installation

1. HACS → ⋮ → **Dépôts personnalisés** → `https://github.com/raphaelh/ha-tarif-kwh`, catégorie **Intégration**.
2. Installer **Tarif kWh**, redémarrer Home Assistant.
3. Paramètres → Appareils et services → **Ajouter une intégration** → *Tarif kWh*.

## Configuration

Un seul **contrat** : on choisit l'**option** (Base, HP/HC, Tempo, EJP) et la **puissance** (kVA). Les deux se changent
ensuite dans **Configurer** (changement d'option ou de puissance du contrat). Les identifiants des entités ne contiennent
ni l'option ni la puissance : le capteur *Prix actuel* garde le sien quand l'option change ; les capteurs par période de
l'ancienne option sont supprimés et ceux de la nouvelle créés. Un second écran propose ensuite le seul réglage utile
pour l'option choisie (aucun pour Base), facultatif en Tempo et EJP, obligatoire en HP/HC :

| Réglage (option) | Sert à |
|---|---|
| Entité de la couleur Tempo (Tempo) | Calculer le capteur *Prix actuel* en Tempo. De préférence le **calendrier** de RTE Tempo (voir ci-dessous). Pour une autre entité, les états `bleu`/`blanc`/`rouge` (ou `blue`/`white`/`red`) sont reconnus ; l'entité doit donner la couleur du **jour Tempo en cours** (qui change à 6 h). |
| Entité « jour de pointe EJP » (EJP) | Suivre les 22 jours de pointe en EJP. États `on`/`off` ou `pointe`/`normal`. L'entité doit indiquer si le **jour calendaire en cours** est un jour de pointe, et ne basculer qu'à minuit ou après (pas dès l'annonce de la veille). Le prix « pointe » s'applique de 7 h à 1 h : la tranche 0 h-1 h suit le jour de pointe **de la veille**. Sans entité, pas de capteur *Prix actuel*. |
| Heures creuses (HP/HC) | Calculer le capteur *Prix actuel* en HP/HC. Une ou deux plages, 8 heures par jour au total, identiques toute l'année ou différentes en été (1er avril au 31 octobre) et en hiver (1er novembre au 31 mars). Elles sont propres à votre compteur (Enedis), figurent sur votre facture et ne sont pas publiées : si Enedis les modifie, mettez-les à jour dans **Configurer**. |

### D'où viennent la couleur Tempo et les jours de pointe EJP ?

L'intégration ne les récupère pas elle-même : elle suit une entité de votre choix.

- **Tempo** : l'intégration [RTE Tempo](https://github.com/hekmon/rtetempo) (HACS, clé d'API RTE gratuite) fournit
  un *Calendrier* : c'est l'entité à choisir. Chaque couleur y est datée ; celle du lendemain, lue la veille, s'applique
  à 6 h pile. Si vous aviez choisi *Couleur actuelle* (`sensor.rte_tempo_couleur_actuelle`), elle fonctionne toujours ;
  pour passer au calendrier, changez l'entité dans **Configurer**. Toute autre entité convient si ses états sont
  `bleu`/`blanc`/`rouge` (ou `blue`/`white`/`red`, sans tenir compte des majuscules) et si elle suit le jour Tempo en
  cours.
- **EJP** : il n'y a pas d'intégration courante. Le plus simple est un *interrupteur* (`input_boolean`) allumé les jours
  de pointe, à la main ou par une automatisation, à basculer à minuit (voir le tableau ci-dessus). Sans entité, il n'y a
  pas de capteur *Prix actuel*.

## Capteurs

Un appareil *Tarif kWh* (un seul contrat) avec :

- **Prix `<période>`** : un capteur par période de l'option (`EUR/kWh`, TTC) : Base ; HP, HC ; bleu/blanc/rouge × HC/HP ;
  normal, pointe.
- **Abonnement** : TTC en `EUR/an` (attribut `abonnement_ttc_mensuel`).
- **Date d'effet de la grille** (désactivé par défaut) : avec le statut de la grille et `ttc_estime`.
- **Prix actuel** (Base ; EJP avec une entité « jour de pointe » ; Tempo avec une entité couleur ; HP/HC) : le prix du kWh à cet instant,
  utilisable comme « entité de prix » dans le tableau de bord **Énergie**.

### Dans le tableau Énergie

Paramètres → Tableaux de bord → **Énergie** → Réseau électrique → modifier la consommation du réseau → *Utiliser une
entité avec le prix actuel* → **Prix actuel**. Il faut une **consommation du réseau** (compteur Linky lu par un module
TIC ou par les données Enedis, par exemple) : Home Assistant ne calcule pas de coût pour les « appareils individuels ».

## Alertes

Dans Paramètres → **Réparations**, l'intégration signale :

- **Prix du kWh peut-être plus à jour** : la source n'a pas été vérifiée depuis plus de 7 jours (elle l'est normalement
  deux fois par jour). Les capteurs gardent les prix de la dernière lecture, faux si les tarifs ont changé entre-temps.
- **Grille des prix illisible** : le fichier de votre option est refusé (format non pris en charge, contenu invalide :
  alerte immédiate) ou injoignable depuis plus de 7 jours. Les capteurs gardent les prix de la dernière lecture réussie.
- **Publication des prix bloquée** : une nouvelle grille de votre option n'a pas passé les contrôles de la source.

Ces alertes disparaissent d'elles-mêmes quand la situation redevient normale.

## Diagnostics

Paramètres → Appareils et services → *Tarif kWh* → ⋮ → **Télécharger les diagnostics** : réglages, état de la dernière
lecture et grilles reçues (dates d'effet, statut, puissances). À joindre à une [issue](https://github.com/raphaelh/ha-tarif-kwh/issues).

## Quand « Prix actuel » est `unknown`

Jamais un prix deviné : si une information manque, le capteur est `unknown` (dans le tableau Énergie, la
consommation de l'intervalle est alors comptée au prochain prix connu).

En Tempo, avec le **calendrier** de RTE Tempo, les couleurs d'hier à après-demain sont relues toutes les heures et
conservées avec leur date, y compris après un redémarrage. Le capteur n'est `unknown` que si la couleur du jour n'a pas
été lue ; il réessaie alors chaque minute pendant 10 minutes, puis toutes les 10 minutes.

Avec une autre entité Tempo, il est `unknown` de 6 h 00 à 6 h 05 : elle peut encore donner la couleur de la veille.

Pour cette autre entité, et en EJP : la couleur Tempo ne change pas pendant un jour Tempo (6 h à 6 h), ni l'indicateur
de pointe pendant un jour calendaire. Quand l'entité devient indisponible, le capteur garde donc la **dernière valeur valide du jour**, conservée après un
redémarrage. Au démarrage, ou à 0 h-1 h en EJP, la valeur du jour (ou de la veille) est relue dans l'**historique de
l'enregistreur** de Home Assistant, parmi les états enregistrés ce jour-là (à partir de 6 h 05 en Tempo). Le
capteur n'est sinon `unknown` que si aucune de ces sources ne donne de valeur : par exemple Home Assistant éteint toute
la journée concernée, ou une entité jamais disponible ce jour-là.

## Fonctionnement

- Une **lecture par jour** de `https://raphaelh.github.io/tarif-kwh/<option>.json`, avec `If-None-Match` : tant que rien ne
  change, GitHub Pages répond 304 sans corps. Les tarifs ne changent que quelques fois par an.
- Le fichier contient la grille **actuelle** et, dès que la CRE la propose, la **prochaine** avec sa date d'effet.
  L'intégration choisit la grille **d'après la date d'effet, en local** : le changement du 1er août ou du 1er février
  s'applique à minuit pile, sans attendre une nouvelle lecture.
- La dernière version valable est conservée (stockage de Home Assistant) : en cas de panne réseau, y compris au démarrage,
  les prix restent ceux de la dernière lecture. Un nouvel essai a lieu toutes les heures jusqu'à la prochaine réussite.
- Les prix TTC marqués `ttc_estime` dans les données sont calculés par le projet source (voir son README).

## Développement

```bash
pip install -r requirements_test.txt
pytest
```

`custom_components/tarif_kwh/grille.py` contient la logique sans dépendance à Home Assistant.

Licence MIT.
