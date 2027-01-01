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
> repository in the Marketplace (Home Assistant 2026.11+) or HACS (category *Integration*), install, restart if asked, then
> add *Tarif kWh*. Pick the option and power, then
> the one setting that option needs: RTE Tempo calendar (detected automatically), EJP peak-day entity, or your meter's off-peak hours
> (one set for the whole year, or one for summer and one for winter). The interface is translated into English and
> French. Unofficial project, no warranty.

## Installation

Depuis Home Assistant 2026.11, HACS est intégré sous le nom de **Marketplace** : il n'y a rien à installer avant. Sur une
version plus ancienne, [HACS](https://hacs.xyz) doit déjà être installé. Le Marketplace demande de connecter un compte
GitHub (gratuit) pour ajouter ce dépôt, qui n'est pas encore dans son catalogue : rouvrez ensuite le lien.

1. Ouvrir le dépôt dans le Marketplace (ou HACS), puis installer **Tarif kWh** :

   [![Ouvrir le dépôt dans le Marketplace ou HACS](https://my.home-assistant.io/badges/hacs_repository.svg)](https://my.home-assistant.io/redirect/hacs_repository/?owner=raphaelh&repository=ha-tarif-kwh&category=integration)

2. Redémarrer Home Assistant (avec le Marketplace, seulement s'il le demande).
3. Ajouter l'intégration :

   [![Ajouter l'intégration Tarif kWh](https://my.home-assistant.io/badges/config_flow_start.svg)](https://my.home-assistant.io/redirect/config_flow_start/?domain=tarif_kwh)

Sans les boutons, ajouter le dépôt `https://github.com/raphaelh/ha-tarif-kwh`, catégorie **Intégration** :

- **Marketplace** : Paramètres → Marketplace → **Ajouter grâce à un lien** ;
- **HACS** : HACS → ⋮ → **Dépôts personnalisés**.

Une fois *Tarif kWh* installé : Paramètres → Appareils et services → **Ajouter une intégration** → *Tarif kWh*.

## Configuration

Un seul **contrat** : on choisit l'**option** (Base, HP/HC, Tempo, EJP) et la **puissance** (kVA). Les deux se changent
ensuite dans **Configurer** (changement d'option ou de puissance du contrat). Les identifiants des entités ne contiennent
ni l'option ni la puissance : le capteur *Prix actuel* garde le sien quand l'option change ; les capteurs par période de
l'ancienne option sont supprimés et ceux de la nouvelle créés. Un second écran propose ensuite le seul réglage utile
pour l'option choisie (aucun pour Base), facultatif en Tempo et EJP, obligatoire en HP/HC :

| Réglage (option) | Sert à |
|---|---|
| Calendrier de RTE Tempo (Tempo) | Calculer le capteur *Prix actuel* en Tempo. Il est détecté et présélectionné ; aucune autre entité n'est acceptée (voir ci-dessous). Sans lui, pas de capteur *Prix actuel*. |
| Entité « jour de pointe EJP » (EJP) | Suivre les 22 jours de pointe en EJP. États `on`/`off` ou `pointe`/`normal`. L'entité doit indiquer si le **jour calendaire en cours** est un jour de pointe, et ne basculer qu'à minuit (heure de Paris) ou après (pas dès l'annonce de la veille). Le prix « pointe » s'applique de 7 h à 1 h : la tranche 0 h-1 h suit le jour de pointe **de la veille**. Sans entité, pas de capteur *Prix actuel*. |
| Heures creuses (HP/HC) | Calculer le capteur *Prix actuel* en HP/HC. Une ou deux plages, 8 heures par jour au total, identiques toute l'année ou différentes en été (1er avril au 31 octobre) et en hiver (1er novembre au 31 mars). Elles sont propres à votre compteur (Enedis), figurent sur votre facture et ne sont pas publiées : si Enedis les modifie, mettez-les à jour dans **Configurer**. |

### D'où viennent la couleur Tempo et les jours de pointe EJP ?

L'intégration ne les récupère pas elle-même : elle les lit dans une autre entité de Home Assistant.

- **Tempo** : il faut l'intégration [RTE Tempo](https://github.com/hekmon/rtetempo) (HACS, clé d'API RTE gratuite), dont
  le *Calendrier* est la seule source acceptée. Chaque couleur y est datée ; celle du lendemain, lue la veille,
  s'applique à 6 h pile. Si RTE Tempo n'est pas installée, l'écran de configuration l'indique : les prix de chaque
  couleur restent disponibles, sans *Prix actuel*. Installez-la ensuite, puis ouvrez **Configurer**. Si vous aviez choisi
  une autre entité (`sensor.rte_tempo_couleur_actuelle` par exemple), le calendrier la remplace automatiquement.
- **EJP** : il n'y a pas d'intégration courante. Le plus simple est un *interrupteur* (`input_boolean`) allumé les jours
  de pointe, à la main ou par une automatisation, à basculer à minuit (voir le tableau ci-dessus). Sans entité, il n'y a
  pas de capteur *Prix actuel*.

## Capteurs

Un appareil *Tarif kWh* (un seul contrat) avec :

- **Prix `<période>`** : un capteur par période de l'option (`EUR/kWh`, TTC) : Base ; HP, HC ; bleu/blanc/rouge × HC/HP ;
  normal, pointe.
- **Abonnement** : TTC en `EUR/an` (attribut `abonnement_ttc_mensuel`).
- **Date d'effet de la grille** (désactivé par défaut) : avec le statut de la grille et `ttc_estime`.
- **Prix actuel** (Base ; EJP avec une entité « jour de pointe » ; Tempo avec le calendrier de RTE Tempo ; HP/HC) : le prix du kWh à cet instant,
  utilisable comme « entité de prix » dans le tableau de bord **Énergie**. Home Assistant en conserve les statistiques
  long terme ; la moyenne affichée est celle du prix dans le temps, pas le prix moyen payé.
- **Heure du changement** et **Prochain prix** (HP/HC et Tempo, avec *Prix actuel*) : quand le prix du kWh changera, et son
  nouveau montant. Voir [ci-dessous](#quand--prochain-prix--est-unknown) quand il n'est pas certain.

### Dans le tableau Énergie

Paramètres → Tableaux de bord → **Énergie** → Réseau électrique → modifier la consommation du réseau → *Utiliser une
entité avec le prix actuel* → **Prix actuel**. Il faut une **consommation du réseau** (compteur Linky lu par un module
TIC ou par les données Enedis, par exemple) : Home Assistant ne calcule pas de coût pour les « appareils individuels ».

## Alertes

Dans Paramètres → **Réparations**, l'intégration signale :

- **Prix du kWh peut-être plus à jour** : la source n'a pas été vérifiée depuis plus de 7 jours (elle l'est normalement
  deux fois par jour). Les capteurs gardent les prix de la dernière lecture, faux si les tarifs ont changé entre-temps.
- **Prix du kWh inconnus depuis la révision des tarifs** : un 1er février ou un 1er août est passé sans que la source ait
  confirmé la grille en vigueur (voir ci-dessous).
- **Grille des prix illisible** : le fichier de votre option est refusé (format non pris en charge, contenu invalide :
  alerte immédiate) ou injoignable depuis plus de 7 jours. Les capteurs gardent les prix de la dernière lecture réussie.
- **Publication des prix bloquée** : une nouvelle grille de votre option n'a pas passé les contrôles de la source.

Ces alertes disparaissent d'elles-mêmes quand la situation redevient normale.

## Diagnostics

Paramètres → Appareils et services → *Tarif kWh* → ⋮ → **Télécharger les diagnostics** : réglages, état de la dernière
lecture et grilles reçues (dates d'effet, statut, puissances). À joindre à une [issue](https://github.com/raphaelh/ha-tarif-kwh/issues).

## Quand « Prix actuel » est `unknown`

Les périodes et les dates d'effet suivent l'heure de Paris, même si Home Assistant est réglé sur un autre fuseau.

Jamais un prix deviné : si une information manque, le capteur est `unknown` (dans le tableau Énergie, la
consommation de l'intervalle est alors comptée au prochain prix connu).

En Tempo, les couleurs d'hier à après-demain sont relues toutes les heures dans le **calendrier** de RTE Tempo et
conservées avec leur date, y compris après un redémarrage. Le capteur n'est `unknown` que si la couleur du jour n'a pas
été lue ; il réessaie alors chaque minute pendant 10 minutes, puis toutes les 10 minutes.

En EJP, l'indicateur de pointe ne change pas pendant un jour calendaire. Quand l'entité devient indisponible, le capteur
garde donc la **dernière valeur valide du jour**, conservée après un redémarrage. Au démarrage, ou à 0 h-1 h, la valeur
du jour (ou de la veille) est relue dans l'**historique de l'enregistreur** de Home Assistant, parmi les états
enregistrés ce jour-là. Le capteur n'est sinon `unknown` que si aucune de ces sources ne donne de valeur : par exemple Home Assistant éteint toute
la journée concernée, ou une entité jamais disponible ce jour-là.

Le prix « normal » est certain, donc affiché même sans indicateur, de 1 h à 7 h, et hors de la saison des jours de pointe
(1er novembre au 31 mars). Hors saison, il s'applique même si l'entité indique un jour de pointe.

### Quand « Prochain prix » est `unknown`

- En Tempo, de 22 h à 6 h, tant que la couleur du lendemain n'est pas publiée. L'heure du changement (6 h) reste connue.
  De 6 h à 22 h, il ne l'est que si la couleur du jour n'a pas été lue, comme *Prix actuel*.
- La veille au soir d'une révision des tarifs dont la nouvelle grille n'est pas connue : l'heure du changement est alors minuit.
- En Tempo, si l'entité *Prix actuel* est désactivée : c'est elle qui lit les couleurs.

### Après une révision des tarifs

Les tarifs sont en général révisés le 1er février et le 1er août. Si la nouvelle grille a été lue avant, elle s'applique à
minuit. Sinon, **tous** les capteurs de prix et l'abonnement passent à `unknown`, jusqu'à ce que la source publie la nouvelle
grille ou confirme l'ancienne (révision reportée, comme en août 2024). Si elle signale qu'elle n'a pas trouvé la nouvelle grille
(`revision_manquante`), elle ne confirme rien. La lecture a alors lieu toutes les heures. Une
grille encore « proposée » est aussi `unknown` si la source en bloque la publication. Un changement à une autre date
(rare) n'est connu qu'une fois lu.

## Fonctionnement

- Une **lecture par jour** de `https://raphaelh.github.io/tarif-kwh/<option>.json`, avec `If-None-Match` : tant que rien ne
  change, GitHub Pages répond 304 sans corps. Les tarifs ne changent que quelques fois par an.
- Le fichier contient la grille **actuelle** et, dès que la CRE la propose, la **prochaine** avec sa date d'effet.
  L'intégration choisit la grille **d'après la date d'effet, en local** : le changement du 1er août ou du 1er février
  s'applique à minuit pile, sans attendre une nouvelle lecture.
- La dernière version valable est conservée (stockage de Home Assistant) : en cas de panne réseau, y compris au démarrage,
  les prix restent ceux de la dernière lecture, jusqu'à la prochaine révision des tarifs. Un nouvel essai a lieu toutes les heures jusqu'à la prochaine réussite.
- Les prix TTC marqués `ttc_estime` dans les données sont calculés par le projet source (voir son README).

## Développement

```bash
pip install -r requirements_test.txt
pytest
```

`custom_components/tarif_kwh/grille.py` contient la logique sans dépendance à Home Assistant.

Licence MIT.
