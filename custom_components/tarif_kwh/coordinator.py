"""Lecture des tarifs publiés (une fois par jour, avec ETag)."""

from __future__ import annotations

import logging
from datetime import date, datetime, timedelta
from typing import Any

import aiohttp
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers import issue_registry as ir
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.storage import Store
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed
from homeassistant.util import dt as dt_util

from . import grille
from .const import DOMAIN, INTERVALLE_LECTURE, INTERVALLE_REESSAI, SEUIL_DONNEES_ANCIENNES, URL_BASE
from .traductions import libelle_option, traduire_refus

_LOGGER = logging.getLogger(__name__)

STORAGE_VERSION = 1


def stockage(hass: HomeAssistant, option: str) -> Store[dict[str, Any]]:
    """Cache d'une option : un fichier `tarif_kwh.<option>` dans le stockage de Home Assistant."""
    return Store(hass, STORAGE_VERSION, f"{DOMAIN}.{option}")


class TarifKwhCoordinator(DataUpdateCoordinator[dict[str, Any]]):
    """Récupère `<option>.json` ; garde la dernière version valable en cas d'échec."""

    def __init__(self, hass: HomeAssistant, entry: ConfigEntry, option: str) -> None:
        super().__init__(
            hass,
            _LOGGER,
            config_entry=entry,
            name=f"{DOMAIN}_{option}",
            update_interval=INTERVALLE_LECTURE,
        )
        self.option = option
        self.url = f"{URL_BASE}/{option}.json"
        self._store = stockage(hass, option)
        self._etag: str | None = None
        self._cache: dict[str, Any] | None = None
        # etat.json du site : derniere_verification (renouvelée à chaque collecte réussie, deux fois
        # par jour) et l'état de publication de chaque option. Gardé avec la grille dans le Store.
        self.etat: dict[str, Any] | None = None
        # Dernière lecture réussie de la grille (200 valable ou 304), et raison du refus si le dernier
        # fichier reçu était inexploitable. Gardées dans le Store ; seule une lecture réussie efface le refus.
        self.grille_lue_le: datetime | None = None
        self._refus: str | None = None  # grille.Refus, ou simple texte venu du cache d'une ancienne version
        self._echec: str | None = None
        # Vérification de la source la plus récente dont on sait qu'elle garde cette grille : fichier des
        # prix et etat.json lus ensemble, publication « ok », aucune révision manquante. Gardée dans le Store.
        self.confirmee_le: datetime | None = None
        self._en_echec = False  # série d'échecs en cours, déjà signalée dans le journal
        self.libelle_option = option

    async def _async_setup(self) -> None:
        """Recharge la dernière version enregistrée (utile si le réseau est coupé au démarrage)."""
        self.libelle_option = await libelle_option(self.hass, self.option)
        stocke = await self._store.async_load()
        if stocke and grille.valider(stocke.get("data"), self.option, dt_util.now(grille.FUSEAU).date()) is None:
            self._cache = stocke["data"]
            self._etag = stocke.get("etag")
            self.etat = stocke.get("etat")
            # Cache écrit par une version sans cette date : le délai part de maintenant.
            self.grille_lue_le = _date(stocke.get("grille_lue_le")) or dt_util.utcnow()
            self.confirmee_le = _date(stocke.get("confirmee_le"))
            self._refus = grille.Refus.depuis_json(stocke.get("refus_detail")) or stocke.get("refus")

    async def _async_update_data(self) -> dict[str, Any]:
        # etat.json d'abord : sa date ne peut alors pas être plus récente que le fichier des prix lu ensuite.
        etat_lu = await self._lire_etat()
        data = await self._lire_grille()
        lue = etat_lu and self.erreur_lecture is None
        if lue and self.publication == "ok" and not self.revision_manquante:
            self.confirmee_le = self.derniere_verification
        # Grille à confirmer aujourd'hui ou demain : lectures rapprochées, pour ne pas attendre un jour.
        demain = dt_util.now(grille.FUSEAU).date() + timedelta(days=1)
        if self.grille_utilisable(demain) is None:
            self.update_interval = INTERVALLE_REESSAI
        await self._store.async_save(
            {
                "data": self._cache,
                "etag": self._etag,
                "etat": self.etat,
                "grille_lue_le": self.grille_lue_le.isoformat() if self.grille_lue_le else None,
                "confirmee_le": self.confirmee_le.isoformat() if self.confirmee_le else None,
                "refus": str(self._refus) if self._refus else None,
                "refus_detail": self._refus.vers_json() if isinstance(self._refus, grille.Refus) else None,
            }
        )
        self._signaler()
        return data

    def grille_utilisable(self, jour: date) -> dict[str, Any] | None:
        """Grille en vigueur à `jour`, ou None si elle est peut-être périmée."""
        g = grille.grille_en_vigueur(self._cache, jour) if self._cache else None
        confirmee = self.confirmee_le.astimezone(grille.FUSEAU).date() if self.confirmee_le else None
        bloquee = self.publication not in (None, "ok")
        return g if g and grille.grille_sure(g, jour, confirmee, bloquee) else None

    async def _lire_grille(self) -> dict[str, Any]:
        session = async_get_clientsession(self.hass)
        entetes = {"If-None-Match": self._etag} if self._etag and self._cache else {}
        try:
            async with session.get(
                self.url, headers=entetes, timeout=aiohttp.ClientTimeout(total=30)
            ) as reponse:
                if reponse.status == 304 and self._cache is not None:
                    self._lecture_reussie()
                    return self._cache
                reponse.raise_for_status()
                data = await reponse.json(content_type=None)
                etag = reponse.headers.get("ETag")
        except (aiohttp.ClientError, TimeoutError) as err:
            self._echec = str(err) or type(err).__name__
            return await self._repli(grille.Refus("lecture_impossible", url=self.url, erreur=self._echec), err)
        except ValueError as err:
            self._refus = grille.Refus("json_invalide")
            return await self._repli(grille.Refus("fichier_inexploitable", url=self.url, refus=str(err)), err)

        refus = grille.valider(data, self.option, dt_util.now(grille.FUSEAU).date())
        if refus:
            self._refus = refus
            return await self._repli(grille.Refus("fichier_inexploitable", url=self.url, refus=refus))

        self._cache = data
        self._etag = etag
        self._lecture_reussie()
        return data

    def _lecture_reussie(self) -> None:
        self.grille_lue_le = dt_util.utcnow()
        self._refus = self._echec = None
        self._en_echec = False
        self.update_interval = INTERVALLE_LECTURE

    async def _lire_etat(self) -> bool:
        """Vrai si etat.json est lu. Sinon, on garde le dernier connu : il vieillit et finit par alerter."""
        url = f"{URL_BASE}/etat.json"
        try:
            async with async_get_clientsession(self.hass).get(url, timeout=aiohttp.ClientTimeout(total=30)) as reponse:
                reponse.raise_for_status()
                etat = await reponse.json(content_type=None)
        except (aiohttp.ClientError, TimeoutError, ValueError) as err:
            _LOGGER.debug("lecture de %s impossible : %s", url, err)
            return False
        if isinstance(etat, dict) and _date(etat.get("derniere_verification")):
            self.etat = etat
            return True
        return False

    @property
    def erreur_lecture(self) -> str | None:
        """Raison de l'échec de lecture de la grille en cours, même si le cache a pris le relais."""
        return self._refus or self._echec

    @property
    def derniere_verification(self):
        return _date((self.etat or {}).get("derniere_verification"))

    @property
    def _etat_option(self) -> dict[str, Any]:
        return ((self.etat or {}).get("options") or {}).get(self.option) or {}

    @property
    def publication(self) -> str | None:
        return self._etat_option.get("publication")

    @property
    def revision_manquante(self) -> str | None:
        """Échéance dont la source n'a pas trouvé la grille : elle ne peut alors pas confirmer l'ancienne."""
        return self._etat_option.get("revision_manquante")

    def _signaler(self) -> None:
        """Alertes dans Paramètres > Réparations : source plus vérifiée, grille illisible, publication bloquée."""
        verif = self.derniere_verification
        source_ancienne = bool(verif and dt_util.utcnow() - verif > SEUIL_DONNEES_ANCIENNES)
        if source_ancienne:
            ir.async_create_issue(
                self.hass, DOMAIN, "donnees_anciennes", is_fixable=False, severity=ir.IssueSeverity.WARNING,
                translation_key="donnees_anciennes",
                translation_placeholders={
                    "date": dt_util.as_local(verif).date().isoformat(),
                    "jours": str((dt_util.utcnow() - verif).days),
                    "url": f"{URL_BASE}/",
                },
            )
        else:
            ir.async_delete_issue(self.hass, DOMAIN, "donnees_anciennes")
        # Fichier refusé : tout de suite, il ne se réparera pas seul. Fichier injoignable : après le même
        # délai que la source, et sans doubler son alerte si toute la source est injoignable.
        lue = self.grille_lue_le
        injoignable = self._echec and lue and dt_util.utcnow() - lue > SEUIL_DONNEES_ANCIENNES
        if lue and (self._refus or (injoignable and not source_ancienne)):
            # Une phrase complète par motif ; sinon (réseau, ancien cache), la raison est insérée telle quelle.
            cle, params = "grille_illisible", {"raison": self.erreur_lecture}
            if isinstance(self._refus, grille.Refus):
                motif, params = self._refus.a_plat()
                cle = f"grille_illisible_{motif}"
            ir.async_create_issue(
                self.hass, DOMAIN, "grille_illisible", is_fixable=False, severity=ir.IssueSeverity.WARNING,
                translation_key=cle,
                translation_placeholders={
                    "date": dt_util.as_local(lue).date().isoformat(),
                    "url": self.url,
                    **params,
                },
            )
        else:
            ir.async_delete_issue(self.hass, DOMAIN, "grille_illisible")
        if self.publication not in (None, "ok"):
            ir.async_create_issue(
                self.hass, DOMAIN, "publication_bloquee", is_fixable=False, severity=ir.IssueSeverity.WARNING,
                translation_key=f"publication_bloquee_{self.option}",
                translation_placeholders={"url": f"{URL_BASE}/etat.json"},
            )
        else:
            ir.async_delete_issue(self.hass, DOMAIN, "publication_bloquee")

        jour = dt_util.now(grille.FUSEAU).date()
        if self._cache and self.grille_utilisable(jour) is None:
            ir.async_create_issue(
                self.hass, DOMAIN, "prix_perimes", is_fixable=False, severity=ir.IssueSeverity.WARNING,
                translation_key="prix_perimes",
                translation_placeholders={
                    "date": grille.derniere_revision(jour).isoformat(), "url": f"{URL_BASE}/",
                },
            )
        else:
            ir.async_delete_issue(self.hass, DOMAIN, "prix_perimes")

    async def _repli(self, message: grille.Refus, cause: Exception | None = None) -> dict[str, Any]:
        """Garde la dernière version valable et réessaie dans une heure ; sans elle, l'échec est remonté."""
        if self._cache is not None:
            # Un seul avertissement par série d'échecs : les essais suivants sont en debug.
            niveau = logging.DEBUG if self._en_echec else logging.WARNING
            _LOGGER.log(niveau, "%s ; dernière version connue conservée", message)
            self._en_echec = True
            self.update_interval = INTERVALLE_REESSAI
            return self._cache
        # Le texte sert à HA 2025.1, qui ne transmet pas la clé à l'interface.
        cle, params = message.a_plat()
        raise UpdateFailed(
            await traduire_refus(self.hass, message),
            translation_domain=DOMAIN,
            translation_key=cle,
            translation_placeholders=params,
        ) from cause


def _date(texte: Any):
    return dt_util.parse_datetime(texte) if isinstance(texte, str) else None
