"""Textes traduits que Home Assistant ne traduit pas lui-même (valeurs insérées dans les alertes, modèle).

Ils suivent la langue du serveur Home Assistant.
"""

from __future__ import annotations

from homeassistant.core import HomeAssistant
from homeassistant.helpers.translation import async_get_translations

from .const import DOMAIN, OPTIONS
from .grille import Refus


async def libelle_option(hass: HomeAssistant, option: str) -> str:
    textes = await async_get_translations(hass, hass.config.language, "selector", {DOMAIN})
    return textes.get(f"component.{DOMAIN}.selector.option.options.{option}", OPTIONS[option])


async def traduire_refus(hass: HomeAssistant, refus: Refus) -> str:
    textes = await async_get_translations(hass, hass.config.language, "exceptions", {DOMAIN})

    def rendre(r: Refus) -> str:
        modele = textes.get(f"component.{DOMAIN}.exceptions.{r.cle}.message")
        if modele is None:
            return str(r)
        return modele.format(**{k: rendre(v) if isinstance(v, Refus) else v for k, v in r.params.items()})

    return rendre(refus)
