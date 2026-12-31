"""Capteurs : prix de chaque période, abonnement, date d'effet, prix actuel et prochain changement."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Callable
from datetime import date, datetime, time, timedelta
from functools import partial
from typing import TYPE_CHECKING, Any

from homeassistant.components.sensor import SensorDeviceClass, SensorEntity, SensorStateClass
from homeassistant.core import Event, EventStateChangedData, HomeAssistant, callback
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.device_registry import DeviceEntryType, DeviceInfo
from homeassistant.helpers.event import async_track_state_change_event, async_track_time_change
from homeassistant.helpers.restore_state import ExtraStoredData, RestoredExtraData, RestoreEntity
from homeassistant.helpers.update_coordinator import CoordinatorEntity
from homeassistant.util import dt as dt_util

from . import TarifKwhConfigEntry, grille
from .const import (
    CONF_COULEUR_TEMPO,
    CONF_HEURES_CREUSES,
    CONF_HEURES_CREUSES_HIVER,
    CONF_OPTION,
    CONF_POINTE_EJP,
    CONF_PUISSANCE,
    DOMAIN,
    PLAGES_EJP_POINTE,
    PLAGES_TEMPO_HC,
    reglages,
)
from .coordinator import TarifKwhCoordinator
from .rte_tempo import calendrier_rte_tempo

if TYPE_CHECKING:  # annotation seule : ce nom est absent de HA 2025.1 (version minimale)
    from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

_LOGGER = logging.getLogger(__name__)

UNITE_PRIX = "EUR/kWh"
DELAI_CALENDRIER = 10  # secondes
# Couleur du jour absente du calendrier : essais chaque minute pendant ce délai, puis toutes les 10 minutes.
ESSAIS_RAPPROCHES = timedelta(minutes=10)


async def async_setup_entry(
    hass: HomeAssistant, entry: TarifKwhConfigEntry, async_add_entities: AddConfigEntryEntitiesCallback
) -> None:
    coordinator = entry.runtime_data
    cfg = reglages(entry)
    option = cfg[CONF_OPTION]
    kva = cfg[CONF_PUISSANCE]

    entites: list[TarifKwhBase] = [
        PrixPeriode(coordinator, entry, kva, periode)
        for periode in coordinator.data.get("periodes", [])
    ]
    entites += [Abonnement(coordinator, entry, kva), DateEffet(coordinator, entry, kva)]

    couleur = cfg.get(CONF_COULEUR_TEMPO)
    heures_creuses = cfg.get(CONF_HEURES_CREUSES)
    pointe = cfg.get(CONF_POINTE_EJP)
    # Sans le réglage propre à l'option, la période est inconnue : pas de « Prix actuel » plutôt qu'un prix deviné.
    if {"base": True, "ejp": pointe, "tempo": couleur, "hphc": heures_creuses}[option]:
        hiver = cfg.get(CONF_HEURES_CREUSES_HIVER)
        if option == "tempo":
            # Une autre entité (réglage d'une ancienne version) est remplacée par le calendrier de RTE Tempo.
            suivie = calendrier_rte_tempo(hass, couleur) or couleur
            actuel = PrixActuelTempo(coordinator, entry, kva, suivie, None, None)
        else:
            suivie = pointe if option == "ejp" else None
            actuel = PrixActuel(coordinator, entry, kva, suivie, heures_creuses, hiver)
        entites.append(actuel)
        if option in ("hphc", "tempo"):
            entites += [
                ProchainPrix(coordinator, entry, kva, actuel),
                HeureChangement(coordinator, entry, kva, actuel),
            ]
    _retirer_entites_obsoletes(hass, entry, {e.unique_id for e in entites})
    async_add_entities(entites)


def _retirer_entites_obsoletes(hass: HomeAssistant, entry: TarifKwhConfigEntry, gardees: set[str]) -> None:
    """Supprime les entités d'une ancienne option (changée dans « Configurer »)."""
    registre = er.async_get(hass)
    for e in er.async_entries_for_config_entry(registre, entry.entry_id):
        if e.unique_id not in gardees:
            registre.async_remove(e.entity_id)


class TarifKwhBase(CoordinatorEntity[TarifKwhCoordinator], SensorEntity):
    """Base : appareil commun et recalcul à minuit (changement de grille à sa date d'effet)."""

    _attr_has_entity_name = True
    _attr_should_poll = False

    def __init__(self, coordinator: TarifKwhCoordinator, entry: TarifKwhConfigEntry, kva: str, cle: str) -> None:
        super().__init__(coordinator)
        self._kva = kva
        cfg = reglages(entry)
        self._option = cfg[CONF_OPTION]
        self._attr_unique_id = f"{entry.entry_id}_{cle}"
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, entry.entry_id)},
            name=entry.title,
            manufacturer="raphaelh/tarif-kwh",
            model=f"Tarif Bleu {coordinator.libelle_option} - {cfg[CONF_PUISSANCE]} kVA",
            entry_type=DeviceEntryType.SERVICE,
            configuration_url="https://raphaelh.github.io/tarif-kwh/",
        )

    @property
    def _jour(self) -> date:
        return dt_util.now(grille.FUSEAU).date()

    @property
    def _grille(self) -> dict[str, Any] | None:
        """None si elle est peut-être périmée : prix inconnus plutôt que faux."""
        return self.coordinator.grille_utilisable(self._jour)

    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()
        # Chaque quart d'heure : minuit à Paris tombe sur l'un d'eux dans tous les fuseaux.
        self.async_on_remove(
            async_track_time_change(self.hass, self._minuit, minute="/15", second=1)
        )

    @callback
    def _minuit(self, _now: Any) -> None:
        self.async_write_ha_state()


class PrixPeriode(TarifKwhBase):
    _attr_native_unit_of_measurement = UNITE_PRIX
    _attr_suggested_display_precision = 4

    def __init__(self, coordinator, entry, kva: str, periode: str) -> None:
        super().__init__(coordinator, entry, kva, f"prix_{periode}")
        self._periode = periode
        if periode in grille.PERIODES[self._option]:
            self._attr_translation_key = f"prix_{periode}"
        else:  # période ajoutée par la source : son code, faute de nom traduit
            self._attr_translation_key = "prix"
            self._attr_translation_placeholders = {"periode": periode}

    @property
    def native_value(self) -> float | None:
        return grille.prix_ttc(self._grille, self._kva, self._periode)


class Abonnement(TarifKwhBase):
    _attr_translation_key = "abonnement"
    _attr_native_unit_of_measurement = "EUR/an"
    _attr_suggested_display_precision = 2

    def __init__(self, coordinator, entry, kva: str) -> None:
        super().__init__(coordinator, entry, kva, "abonnement")

    @property
    def native_value(self) -> float | None:
        return grille.abonnement_ttc(self._grille, self._kva)

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        return {
            "abonnement_ttc_mensuel": grille.abonnement_ttc_mensuel(self._grille, self._kva),
            "puissance_kva": self._kva,
        }


class DateEffet(TarifKwhBase):
    _attr_translation_key = "date_effet"
    _attr_device_class = SensorDeviceClass.DATE
    _attr_entity_registry_enabled_default = False

    def __init__(self, coordinator, entry, kva: str) -> None:
        super().__init__(coordinator, entry, kva, "date_effet")

    @property
    def native_value(self) -> date | None:
        g = self._grille
        return date.fromisoformat(g["date_effet"]) if g else None

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        g = self._grille or {}
        return {"statut": g.get("statut"), "ttc_estime": g.get("ttc_estime")}


class PrixActuel(TarifKwhBase, RestoreEntity):
    """Prix TTC du kWh à l'instant, d'après l'heure (et la couleur Tempo ou le jour de pointe EJP)."""

    _attr_translation_key = "prix_actuel"
    _attr_state_class = SensorStateClass.MEASUREMENT  # statistiques long terme
    _attr_native_unit_of_measurement = UNITE_PRIX
    _attr_suggested_display_precision = 4

    def __init__(
        self,
        coordinator,
        entry,
        kva: str,
        entite_suivie: str | None,
        heures_creuses: str | None,
        heures_creuses_hiver: str | None,
    ) -> None:
        super().__init__(coordinator, entry, kva, "prix_actuel")
        self._entite_suivie = entite_suivie
        self._plages_hc = grille.parse_plages(heures_creuses) if heures_creuses else []
        # Sans horaires d'hiver, les mêmes s'appliquent toute l'année.
        self._plages_hc_hiver = (
            grille.parse_plages(heures_creuses_hiver) if heures_creuses_hiver else self._plages_hc
        )
        self._plages_pointe = grille.parse_plages(PLAGES_EJP_POINTE)
        self._periode: str | None = None
        # EJP : dernier indicateur de pointe valide, avec le jour calendaire auquel il s'applique.
        # Il sert quand l'entité est indisponible, et à 0h-1h (tranche qui appartient encore
        # au jour de pointe de la veille).
        self._memoire: tuple[date, bool] | None = None
        # Mises à jour des capteurs du prochain changement, qui se servent des données de celui-ci.
        self.suiveurs: list[Callable[[], None]] = []

    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()
        if self._entite_suivie:
            await self._restaurer()
            await self._completer()
        self.async_on_remove(async_track_time_change(self.hass, self._tick, second=0))
        if self._entite_suivie:
            self.async_on_remove(
                async_track_state_change_event(self.hass, [self._entite_suivie], self._entite_changee)
            )

    async def _restaurer(self) -> None:
        dernier = await self.async_get_last_extra_data()
        if not dernier:
            return
        try:
            brut = dernier.as_dict()
            valeur = brut.get("valeur", brut.get("pointe"))  # « pointe » : format de la v0.1.1
            if isinstance(valeur, bool):
                self._memoire = (date.fromisoformat(brut["date"]), valeur)
        except (KeyError, TypeError, ValueError):
            self._memoire = None

    async def _completer(self) -> None:
        """Si la valeur du jour n'est pas connue (installation, redémarrage), la relire dans
        l'historique de l'enregistreur : dernier état exploitable enregistré pendant la période.

        L'état d'avant la période est ignoré : il peut dater d'un autre jour."""
        jour, debut, fin = grille.fenetre_ejp(dt_util.now(grille.FUSEAU))
        if self._memoire and self._memoire[0] == jour:
            return
        if "recorder" not in self.hass.config.components or fin <= debut:
            return
        try:
            from homeassistant.components.recorder import get_instance, history

            etats = await get_instance(self.hass).async_add_executor_job(
                partial(
                    history.get_significant_states,
                    self.hass,
                    debut,
                    fin,
                    [self._entite_suivie],
                    include_start_time_state=False,
                    significant_changes_only=False,
                    no_attributes=True,
                )
            )
        except Exception:  # l'historique est un plus : sans lui, on reste prudent
            _LOGGER.debug("Historique de %s illisible", self._entite_suivie, exc_info=True)
            return
        for etat in reversed(etats.get(self._entite_suivie, [])):
            valeur = grille.normaliser_pointe(etat.state)
            if valeur is not None:
                self._memoire = (jour, valeur)
                return

    @callback
    def _tick(self, _now: Any) -> None:
        self.async_write_ha_state()

    @callback
    def _entite_changee(self, _event: Event[EventStateChangedData]) -> None:
        self.async_write_ha_state()

    def _calculer_periode(self) -> str | None:
        jour_pointe: bool | None = None
        if self._entite_suivie:
            etat = self.hass.states.get(self._entite_suivie)
            jour_pointe = self._jour_pointe(grille.normaliser_pointe(etat.state if etat else None))
        return grille.periode_courante(
            self._option,
            dt_util.now(grille.FUSEAU).time(),
            plages_hc=self._plages_creuses(self._jour),
            jour_pointe=jour_pointe,
            plages_pointe=self._plages_pointe,
        )

    def _plages_creuses(self, jour: date) -> list[grille.Plage]:
        return self._plages_hc_hiver if grille.est_hiver(jour) else self._plages_hc

    def _periode_a(self, instant: datetime) -> str | None:
        """Période à un instant de Paris, présent ou futur (HP/HC et Tempo)."""
        return grille.periode_courante(
            self._option, instant.time(), plages_hc=self._plages_creuses(instant.date())
        )

    def prochain_changement(self) -> tuple[datetime | None, float | None]:
        """Heure du prochain changement de prix et nouveau prix, chacun None s'il n'est pas certain."""

        def situation(instant: datetime) -> tuple[bool, Any]:
            # La couleur Tempo n'y est pas : elle ne change qu'à 6h, avec la fin des heures creuses.
            jour = instant.date()
            prix = grille.puissance(self.coordinator.grille_utilisable(jour), self._kva)
            return (
                grille.dans_plages(instant.time(), self._plages_creuses(jour)),
                prix and prix.get("prix_ttc"),
            )

        instant = grille.prochain_changement(
            dt_util.now(grille.FUSEAU), situation, self._plages_hc + self._plages_hc_hiver
        )
        periode = self._periode_a(instant) if instant else None
        if periode is None:
            return instant, None
        return instant, grille.prix_ttc(
            self.coordinator.grille_utilisable(instant.date()), self._kva, periode
        )

    def _jour_pointe(self, courant: bool | None) -> bool | None:
        """Jour de pointe qui s'applique à l'instant, ou None si on ne le connaît pas.

        De 1h à minuit, c'est la valeur actuelle de l'entité ; à défaut, la dernière valeur
        valide du même jour. De 0h à 1h, la pointe est celle de la veille, retenue ou relue
        dans l'historique. Hors saison, aucun jour n'est de pointe, quoi qu'indique l'entité.
        """
        maintenant = dt_util.now(grille.FUSEAU)
        jour, _, _ = grille.fenetre_ejp(maintenant)
        if not grille.est_hiver(jour):
            return False
        if courant is not None and maintenant.hour >= 1:
            self._memoire = (jour, courant)
            return courant
        if self._memoire and self._memoire[0] == jour:
            return self._memoire[1]
        return None

    @property
    def extra_restore_state_data(self) -> ExtraStoredData | None:
        if self._memoire is None:
            return None
        return RestoredExtraData({"date": self._memoire[0].isoformat(), "valeur": self._memoire[1]})

    @property
    def native_value(self) -> float | None:
        self._periode = self._calculer_periode()
        if self._periode is None:
            return None
        return grille.prix_ttc(self._grille, self._kva, self._periode)

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        return {"periode": self._periode}


class PrixActuelTempo(PrixActuel):
    """Prix actuel en Tempo, d'après le calendrier de RTE Tempo.

    Chaque couleur y est datée : celle du lendemain, lue la veille, s'applique à 6h pile.
    """

    def __init__(self, *args: Any) -> None:
        super().__init__(*args)
        self._plages_hc = self._plages_hc_hiver = grille.parse_plages(PLAGES_TEMPO_HC)
        self._couleurs: dict[date, str] = {}
        self._lecture_en_cours = False
        self._manque_depuis: datetime | None = None

    @property
    def _jour_tempo(self) -> date:
        return grille.jour_tempo(dt_util.now(grille.FUSEAU))

    async def _restaurer(self) -> None:
        dernier = await self.async_get_last_extra_data()
        couleurs = dernier.as_dict().get("couleurs") if dernier else None
        if not isinstance(couleurs, dict):
            return
        try:
            self._couleurs = {
                date.fromisoformat(jour): couleur
                for jour, couleur in couleurs.items()
                if couleur in ("bleu", "blanc", "rouge")
            }
        except (TypeError, ValueError):
            self._couleurs = {}

    async def _completer(self) -> None:
        """Le calendrier donne les couleurs datées : l'historique de ses états ne sert pas."""
        await self._lire_calendrier()

    async def _lire_calendrier(self) -> None:
        """Lit les couleurs d'hier à après-demain ; la dernière lecture remplace les précédentes.

        Le calendrier est recherché à chaque lecture : RTE Tempo peut être installé après nous.
        """
        calendrier = calendrier_rte_tempo(self.hass, self._entite_suivie)
        etat = self.hass.states.get(calendrier) if calendrier else None
        if self._lecture_en_cours or etat is None or etat.state == "unavailable":
            return
        self._lecture_en_cours = True
        try:
            hier = self._jour_tempo - timedelta(days=1)
            debut = datetime.combine(hier, time(0), tzinfo=grille.FUSEAU)
            async with asyncio.timeout(DELAI_CALENDRIER):
                reponse = await self.hass.services.async_call(
                    "calendar",
                    "get_events",
                    {
                        "entity_id": calendrier,
                        "start_date_time": debut.isoformat(),
                        "end_date_time": (debut + timedelta(days=4)).isoformat(),
                    },
                    blocking=True,
                    return_response=True,
                )
            lues = grille.couleurs_calendrier(reponse[calendrier]["events"])
        except Exception:  # calendrier en panne ou réponse inattendue : on garde les couleurs connues
            _LOGGER.debug("Calendrier %s illisible", calendrier, exc_info=True)
            return
        finally:
            self._lecture_en_cours = False
        self._couleurs = {j: c for j, c in {**self._couleurs, **lues}.items() if c and j >= hier}

    async def _relire(self) -> None:
        await self._lire_calendrier()
        self.async_write_ha_state()
        for actualiser in self.suiveurs:
            actualiser()

    @callback
    def _tick(self, now: Any) -> None:
        """Relecture toutes les heures, plus souvent tant que la couleur du jour manque.

        Les essais s'espacent : chaque appel est enregistré dans l'historique.
        """
        super()._tick(now)
        maintenant = dt_util.now(grille.FUSEAU)
        if self._jour_tempo in self._couleurs:
            self._manque_depuis = None
            relire = maintenant.minute == 0
        else:
            self._manque_depuis = self._manque_depuis or maintenant
            relire = maintenant - self._manque_depuis < ESSAIS_RAPPROCHES or maintenant.minute % 10 == 0
        if relire:
            self._lancer_relecture()

    @callback
    def _entite_changee(self, _event: Event[EventStateChangedData]) -> None:
        self._lancer_relecture()

    @callback
    def _lancer_relecture(self) -> None:
        self.coordinator.config_entry.async_create_task(self.hass, self._relire())

    def _calculer_periode(self) -> str | None:
        return self._periode_a(dt_util.now(grille.FUSEAU))

    def _periode_a(self, instant: datetime) -> str | None:
        return grille.periode_courante(
            self._option,
            instant.time(),
            couleur=self._couleurs.get(grille.jour_tempo(instant)),
            plages_tempo_hc=self._plages_hc,
        )

    @property
    def extra_restore_state_data(self) -> ExtraStoredData | None:
        return RestoredExtraData({"couleurs": {j.isoformat(): c for j, c in self._couleurs.items()}})


class ProchainChangement(TarifKwhBase):
    """Base des capteurs du prochain changement de prix, calculé par « Prix actuel »."""

    def __init__(self, coordinator, entry, kva: str, cle: str, actuel: PrixActuel) -> None:
        super().__init__(coordinator, entry, kva, cle)
        self._attr_translation_key = cle
        self._actuel = actuel

    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()
        self.async_on_remove(async_track_time_change(self.hass, self._minuit, second=0))
        self._actuel.suiveurs.append(self.async_write_ha_state)
        self.async_on_remove(lambda: self._actuel.suiveurs.remove(self.async_write_ha_state))


class ProchainPrix(ProchainChangement):
    _attr_native_unit_of_measurement = UNITE_PRIX
    _attr_suggested_display_precision = 4

    def __init__(self, coordinator, entry, kva: str, actuel: PrixActuel) -> None:
        super().__init__(coordinator, entry, kva, "prochain_prix", actuel)

    @property
    def native_value(self) -> float | None:
        return self._actuel.prochain_changement()[1]


class HeureChangement(ProchainChangement):
    _attr_device_class = SensorDeviceClass.TIMESTAMP

    def __init__(self, coordinator, entry, kva: str, actuel: PrixActuel) -> None:
        super().__init__(coordinator, entry, kva, "heure_changement", actuel)

    @property
    def native_value(self) -> datetime | None:
        return self._actuel.prochain_changement()[0]
