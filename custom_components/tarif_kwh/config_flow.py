"""Configuration depuis l'interface : un seul contrat (option + puissance)."""

from __future__ import annotations

from datetime import time
from typing import Any

import voluptuous as vol
from homeassistant.config_entries import ConfigEntry, ConfigFlow, ConfigFlowResult, OptionsFlow
from homeassistant.core import callback
from homeassistant.helpers.selector import (
    EntitySelector,
    EntitySelectorConfig,
    SelectSelector,
    SelectSelectorConfig,
    SelectSelectorMode,
    TimeSelector,
)

from . import grille
from .const import (
    CONF_COULEUR_TEMPO,
    CONF_HEURES_CREUSES,
    CONF_HEURES_CREUSES_HIVER,
    CONF_OPTION,
    CONF_POINTE_EJP,
    CONF_PUISSANCE,
    DOMAIN,
    MINUTES_CREUSES_PAR_JOUR,
    OPTIONS,
    PUISSANCES,
    TOUTES_PUISSANCES,
    reglages,
)
from .rte_tempo import DOMAINE_RTE_TEMPO, URL_RTE_TEMPO, calendrier_rte_tempo

TITRE = "Tarif kWh"


def _selecteur_option() -> SelectSelector:
    return SelectSelector(
        SelectSelectorConfig(
            options=[{"value": k, "label": v} for k, v in OPTIONS.items()],
            mode=SelectSelectorMode.DROPDOWN,
            translation_key="option",
        )
    )


def _selecteur_puissance() -> SelectSelector:
    return SelectSelector(
        SelectSelectorConfig(
            options=list(TOUTES_PUISSANCES),
            mode=SelectSelectorMode.DROPDOWN,
            translation_key="puissance",
        )
    )


# Préfixe des champs de chaque écran d'horaires -> réglage enregistré.
HORAIRES_ANNEE = {"": CONF_HEURES_CREUSES}
HORAIRES_SAISONS = {"ete_": CONF_HEURES_CREUSES, "hiver_": CONF_HEURES_CREUSES_HIVER}


def _schema_contrat(defauts: dict[str, Any]) -> vol.Schema:
    return vol.Schema(
        {
            vol.Required(CONF_OPTION, default=defauts.get(CONF_OPTION, "tempo")): _selecteur_option(),
            vol.Required(CONF_PUISSANCE, default=defauts.get(CONF_PUISSANCE, "6")): _selecteur_puissance(),
        }
    )


def _schema_entite(champ: str, proposee: str | None, filtre: EntitySelectorConfig) -> vol.Schema:
    """Un seul champ, facultatif : l'entité à suivre."""
    return vol.Schema(
        {vol.Optional(champ, description={"suggested_value": proposee}): EntitySelector(filtre)}
    )


def _erreurs_contrat(saisie: dict[str, Any]) -> dict[str, str]:
    if saisie[CONF_PUISSANCE] not in PUISSANCES[saisie[CONF_OPTION]]:
        return {CONF_PUISSANCE: "puissance_invalide"}
    return {}


def _schema_horaires(prefixes: dict[str, str], defauts: dict[str, Any]) -> vol.Schema:
    """Pour chaque préfixe : plage 1 obligatoire, plage 2 facultative."""
    champs: dict[Any, Any] = {}
    for prefixe in prefixes:
        for n, marqueur in ((1, vol.Required), (2, vol.Optional)):
            for borne in ("debut", "fin"):
                cle = f"{prefixe}{borne}_{n}"
                champs[marqueur(cle, description={"suggested_value": defauts.get(cle)})] = TimeSelector()
    return vol.Schema(champs)


def _horaires_enregistres(prefixes: dict[str, str], cfg: dict[str, Any]) -> dict[str, str]:
    """Champs préremplis d'après les réglages ; sans horaires d'hiver, ceux de l'année sont proposés."""
    champs: dict[str, str] = {}
    for prefixe, cle in prefixes.items():
        texte = cfg.get(cle) or cfg.get(CONF_HEURES_CREUSES) or ""
        for n, (debut, fin) in enumerate(grille.parse_plages(texte), start=1):
            champs[f"{prefixe}debut_{n}"] = debut.isoformat()
            champs[f"{prefixe}fin_{n}"] = fin.isoformat()
    return champs


def _lire_horaires(prefixe: str, saisie: dict[str, Any]) -> tuple[str, dict[str, str]]:
    """Plages saisies, au format enregistré, et erreurs du formulaire."""
    plages: list[grille.Plage] = []
    for n in (1, 2):
        debut, fin = saisie.get(f"{prefixe}debut_{n}"), saisie.get(f"{prefixe}fin_{n}")
        if not debut and not fin:
            continue
        if not debut or not fin:
            return "", {f"{prefixe}{'fin' if debut else 'debut'}_{n}": "plage_incomplete"}
        # Le sélecteur renvoie HH:MM:SS : les secondes sont ignorées.
        plages.append(tuple(time.fromisoformat(t).replace(second=0) for t in (debut, fin)))
    if grille.minutes_creuses(plages) != MINUTES_CREUSES_PAR_JOUR:
        return "", {f"{prefixe}debut_1": "total_invalide"}
    return grille.formater_plages(plages), {}


def _complet(contrat: dict[str, Any], champs: dict[str, Any]) -> dict[str, Any]:
    """Toutes les clés présentes : seuls les réglages de l'option choisie sont gardés, les autres sont vidés."""
    return {
        CONF_OPTION: contrat[CONF_OPTION],
        CONF_PUISSANCE: contrat[CONF_PUISSANCE],
        CONF_COULEUR_TEMPO: None,
        CONF_POINTE_EJP: None,
        CONF_HEURES_CREUSES: None,
        CONF_HEURES_CREUSES_HIVER: None,
        **champs,
    }


class _Etapes:
    """Écran 1 : option et puissance ; écran 2 : le seul réglage utile pour l'option choisie."""

    _contrat: dict[str, Any]

    def _defauts(self) -> dict[str, Any]:
        return {}

    def _terminer(self, donnees: dict[str, Any]) -> ConfigFlowResult:
        raise NotImplementedError

    async def _etape_contrat(self, step_id: str, user_input: dict[str, Any] | None) -> ConfigFlowResult:
        erreurs: dict[str, str] = {}
        if user_input is not None:
            erreurs = _erreurs_contrat(user_input)
            if not erreurs:
                self._contrat = user_input
                if user_input[CONF_OPTION] == "base":
                    return self._terminer(_complet(user_input, {}))
                return await getattr(self, f"async_step_{user_input[CONF_OPTION]}")()
        defauts = {**self._defauts(), **(user_input or {})}
        return self.async_show_form(step_id=step_id, data_schema=_schema_contrat(defauts), errors=erreurs)

    async def _etape_horaires(
        self, step_id: str, prefixes: dict[str, str], user_input: dict[str, Any] | None
    ) -> ConfigFlowResult:
        erreurs: dict[str, str] = {}
        if user_input is None:
            defauts = _horaires_enregistres(prefixes, self._defauts())
        else:
            defauts = user_input
            champs: dict[str, str] = {}
            for prefixe, cle in prefixes.items():
                champs[cle], trouvees = _lire_horaires(prefixe, user_input)
                erreurs.update(trouvees)
            if not erreurs:
                return self._terminer(_complet(self._contrat, champs))
        return self.async_show_form(
            step_id=step_id, data_schema=_schema_horaires(prefixes, defauts), errors=erreurs
        )

    async def async_step_tempo(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        """Calendrier de RTE Tempo, présélectionné ; aucune autre entité n'est acceptée."""
        propose = calendrier_rte_tempo(self.hass, self._defauts().get(CONF_COULEUR_TEMPO))
        if propose is None:
            return await self.async_step_tempo_absent()
        erreurs: dict[str, str] = {}
        if user_input is not None:
            choisi = user_input.get(CONF_COULEUR_TEMPO) or None
            if choisi is None or calendrier_rte_tempo(self.hass, choisi) == choisi:
                return self._terminer(_complet(self._contrat, {CONF_COULEUR_TEMPO: choisi}))
            erreurs[CONF_COULEUR_TEMPO] = "calendrier_invalide"
        filtre = EntitySelectorConfig(integration=DOMAINE_RTE_TEMPO, domain=["calendar"])
        return self.async_show_form(
            step_id="tempo",
            data_schema=_schema_entite(CONF_COULEUR_TEMPO, propose, filtre),
            errors=erreurs,
        )

    async def async_step_tempo_absent(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        """RTE Tempo n'est pas installé : le dire, avec le lien, et continuer sans couleur du jour."""
        if user_input is not None:
            # Un réglage déjà enregistré est gardé : « Prix actuel » reste, inconnu, jusqu'au retour de RTE Tempo.
            enregistre = self._defauts().get(CONF_COULEUR_TEMPO)
            return self._terminer(_complet(self._contrat, {CONF_COULEUR_TEMPO: enregistre}))
        return self.async_show_form(
            step_id="tempo_absent",
            data_schema=vol.Schema({}),
            description_placeholders={"url": URL_RTE_TEMPO},
        )

    async def async_step_ejp(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        if user_input is not None:
            pointe = user_input.get(CONF_POINTE_EJP) or None
            return self._terminer(_complet(self._contrat, {CONF_POINTE_EJP: pointe}))
        filtre = EntitySelectorConfig(domain=["binary_sensor", "sensor", "input_boolean", "input_select"])
        return self.async_show_form(
            step_id="ejp",
            data_schema=_schema_entite(CONF_POINTE_EJP, self._defauts().get(CONF_POINTE_EJP), filtre),
        )

    async def async_step_hphc(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        return self.async_show_menu(step_id="hphc", menu_options=["hphc_annee", "hphc_saisons"])

    async def async_step_hphc_annee(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        return await self._etape_horaires("hphc_annee", HORAIRES_ANNEE, user_input)

    async def async_step_hphc_saisons(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        return await self._etape_horaires("hphc_saisons", HORAIRES_SAISONS, user_input)


class TarifKwhConfigFlow(_Etapes, ConfigFlow, domain=DOMAIN):
    VERSION = 1

    async def async_step_user(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        # Un seul contrat : le manifeste interdit une seconde entrée (single_config_entry).
        if user_input is not None:
            await self.async_set_unique_id(DOMAIN)
            self._abort_if_unique_id_configured()
        return await self._etape_contrat("user", user_input)

    def _terminer(self, donnees: dict[str, Any]) -> ConfigFlowResult:
        return self.async_create_entry(title=TITRE, data=donnees)

    @staticmethod
    @callback
    def async_get_options_flow(config_entry: ConfigEntry) -> OptionsFlow:
        return TarifKwhOptionsFlow()


class TarifKwhOptionsFlow(_Etapes, OptionsFlow):
    def _defauts(self) -> dict[str, Any]:
        return reglages(self.config_entry)

    def _terminer(self, donnees: dict[str, Any]) -> ConfigFlowResult:
        return self.async_create_entry(data=donnees)

    async def async_step_init(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        return await self._etape_contrat("init", user_input)
