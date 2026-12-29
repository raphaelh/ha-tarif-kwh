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


# Le champ propre à l'option, sur un second écran. Base n'en a pas ; HP/HC a ses propres écrans d'horaires.
CHAMP_PAR_OPTION = {"tempo": CONF_COULEUR_TEMPO, "ejp": CONF_POINTE_EJP}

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


def _selecteur_champ(champ: str):
    if champ == CONF_COULEUR_TEMPO:
        return EntitySelector(EntitySelectorConfig(domain=["calendar", "sensor", "select", "input_select"]))
    return EntitySelector(
        EntitySelectorConfig(domain=["binary_sensor", "sensor", "input_boolean", "input_select"])
    )


def _schema_option(champ: str, defauts: dict[str, Any]) -> vol.Schema:
    return vol.Schema(
        {vol.Optional(champ, description={"suggested_value": defauts.get(champ)}): _selecteur_champ(champ)}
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

    async def _etape_option(self, option: str, user_input: dict[str, Any] | None) -> ConfigFlowResult:
        champ = CHAMP_PAR_OPTION[option]
        if user_input is not None:
            return self._terminer(_complet(self._contrat, {champ: user_input.get(champ) or None}))
        return self.async_show_form(step_id=option, data_schema=_schema_option(champ, self._defauts()))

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
        return await self._etape_option("tempo", user_input)

    async def async_step_ejp(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        return await self._etape_option("ejp", user_input)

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
