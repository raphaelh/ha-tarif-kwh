"""Calendrier de l'intégration RTE Tempo, seule source des couleurs Tempo."""

from __future__ import annotations

from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er

DOMAINE_RTE_TEMPO = "rtetempo"
URL_RTE_TEMPO = "https://github.com/hekmon/rtetempo"


def calendrier_rte_tempo(hass: HomeAssistant, enregistre: str | None = None) -> str | None:
    """Calendrier actif de RTE Tempo : celui enregistré s'il convient, sinon le premier trouvé.

    La recherche passe par le registre des entités : elle marche même si le calendrier a été
    renommé, ou n'est pas encore chargé au démarrage.
    """
    calendriers = [
        e.entity_id
        for e in er.async_get(hass).entities.values()
        if e.platform == DOMAINE_RTE_TEMPO and e.domain == "calendar" and not e.disabled
    ]
    if enregistre in calendriers:
        return enregistre
    return next(iter(calendriers), None)
