"""Diagnostics téléchargeables (Paramètres > Appareils et services > Tarif kWh > ⋮ > Télécharger les diagnostics).

Rien de sensible : réglages du contrat, état de la dernière lecture et grilles reçues (sans le détail des puissances).
"""

from __future__ import annotations

from typing import Any

from homeassistant.core import HomeAssistant

from . import TarifKwhConfigEntry
from .const import reglages


def _resume_grille(g: dict[str, Any] | None) -> dict[str, Any] | None:
    if not g:
        return None
    return {
        "date_effet": g.get("date_effet"),
        "statut": g.get("statut"),
        "ttc_estime": g.get("ttc_estime"),
        "puissances": sorted(g.get("puissances", {}), key=int),
        "alertes": g.get("alertes"),
    }


async def async_get_config_entry_diagnostics(hass: HomeAssistant, entry: TarifKwhConfigEntry) -> dict[str, Any]:
    coordinator = entry.runtime_data
    data = coordinator.data or {}
    # Une lecture en échec couverte par le cache reste un succès pour Home Assistant : on montre la vraie erreur.
    # last_exception n'est pas effacée après un succès : elle ne compte que si la dernière mise à jour a échoué.
    erreur = coordinator.erreur_lecture or (
        None if coordinator.last_update_success else coordinator.last_exception
    )
    lue = coordinator.grille_lue_le
    return {
        "reglages": reglages(entry),
        "lecture": {
            "url": coordinator.url,
            "derniere_reussie": coordinator.last_update_success and erreur is None,
            "derniere_erreur": str(erreur) if erreur else None,
            "grille_lue_le": lue.isoformat() if lue else None,
            "confirmee_le": coordinator.confirmee_le.isoformat() if coordinator.confirmee_le else None,
            "etag": coordinator._etag,
        },
        "source": {
            "derniere_verification": (etat := coordinator.etat or {}).get("derniere_verification"),
            "publication": coordinator.publication,
            "revision_manquante": coordinator.revision_manquante,
            "sources_en_echec": etat.get("sources_en_echec"),
        },
        "donnees": {
            "schema_version": data.get("schema_version"),
            "option": data.get("option"),
            "mis_a_jour_le": data.get("mis_a_jour_le"),
            "actuelle": _resume_grille(data.get("actuelle")),
            "prochaine": _resume_grille(data.get("prochaine")),
        },
    }
