"""Logique pure (sans Home Assistant) : choix de la grille et de la période.

Ce module ne dépend d'aucun import Home Assistant pour pouvoir être testé seul.
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, date, datetime, time, timedelta
from typing import Any, Self
from zoneinfo import ZoneInfo

SCHEMA_VERSION = 1

# Périodes et dates d'effet suivent l'heure de Paris, quel que soit le fuseau de Home Assistant.
FUSEAU = ZoneInfo("Europe/Paris")

Plage = tuple[time, time]


# Périodes de chaque option, telles que fixées par le schéma de la source (docs/schema.json).
PERIODES = {
    "base": ("base",),
    "hphc": ("hp", "hc"),
    "tempo": ("bleu_hc", "bleu_hp", "blanc_hc", "blanc_hp", "rouge_hc", "rouge_hp"),
    "ejp": ("normal", "pointe"),
}
PRIX_MAX = 5  # EUR/kWh, borne du schéma de la source


# Textes français des refus, identiques à la section « exceptions » des traductions.
MESSAGES_REFUS = {
    "json_invalide": "JSON invalide",
    "pas_un_objet": "le fichier n'est pas un objet JSON",
    "schema_version": "schema_version {version} non pris en charge",
    "option_inattendue": "option {recue} au lieu de {attendue}",
    "periodes_incompletes": "liste des périodes absente ou incomplète",
    "grille_actuelle": "grille actuelle : {refus}",
    "grille_prochaine": "grille prochaine : {refus}",
    "pas_encore_en_vigueur": "grille actuelle pas encore en vigueur (date d'effet {date_effet})",
    "grille_absente": "absente",
    "date_effet": "date d'effet absente ou illisible",
    "aucune_puissance": "aucune puissance",
    "prix_absents": "prix absents en {kva} kVA",
    "prix_invalide": "prix {periode} absent ou invalide en {kva} kVA",
    "montant_invalide": "{champ} invalide en {kva} kVA",
    "lecture_impossible": "lecture de {url} impossible : {erreur}",
    "fichier_inexploitable": "{url} inexploitable : {refus}",
}


class Refus(str):
    """Raison d'un refus : texte français (journaux, diagnostics), avec de quoi le traduire."""

    cle: str
    params: dict[str, str]

    def __new__(cls, cle: str, **params: str) -> Self:
        refus = super().__new__(cls, MESSAGES_REFUS[cle].format(**params))
        refus.cle = cle
        refus.params = params
        return refus

    def a_plat(self) -> tuple[str, dict[str, str]]:
        """Clé et variables de la phrase complète : l'interface ne traduit pas un refus inséré dans un autre."""
        interne = self.params.get("refus")
        if not isinstance(interne, Refus):
            return self.cle, self.params
        cle, params = interne.a_plat()
        return f"{self.cle}_{cle}", {**{k: v for k, v in self.params.items() if k != "refus"}, **params}

    def vers_json(self) -> dict[str, Any]:
        params = {k: v.vers_json() if isinstance(v, Refus) else v for k, v in self.params.items()}
        return {"cle": self.cle, "params": params}

    @classmethod
    def depuis_json(cls, brut: Any) -> Refus | None:
        """Inverse de vers_json ; None si le contenu ne vient pas de cette version."""
        try:
            params = {
                k: cls.depuis_json(v) if isinstance(v, dict) else v for k, v in brut["params"].items()
            }
            return cls(brut["cle"], **params)
        except (AttributeError, KeyError, TypeError):
            return None


def valider(data: Any, option: str, jour: date) -> Refus | None:
    """Renvoie None si le fichier publié est exploitable à `jour`, sinon la raison du refus.

    Les champs inconnus sont acceptés : la source peut en ajouter sans changer schema_version.
    """
    if not isinstance(data, dict):
        return Refus("pas_un_objet")
    if data.get("schema_version") != SCHEMA_VERSION:
        return Refus("schema_version", version=repr(data.get("schema_version")))
    if data.get("option") != option:
        return Refus("option_inattendue", recue=repr(data.get("option")), attendue=repr(option))
    periodes = data.get("periodes")
    if not isinstance(periodes, list) or any(p not in periodes for p in PERIODES[option]):
        return Refus("periodes_incompletes")
    actuelle, prochaine = data.get("actuelle"), data.get("prochaine")
    if refus := _refus_grille(actuelle, option):
        return Refus("grille_actuelle", refus=refus)
    if _date_effet(actuelle) > jour:
        return Refus("pas_encore_en_vigueur", date_effet=actuelle["date_effet"])
    if prochaine is not None and (refus := _refus_grille(prochaine, option)):
        return Refus("grille_prochaine", refus=refus)
    return None


def _refus_grille(grille: Any, option: str) -> Refus | None:
    """Raison pour laquelle une grille est inexploitable, None si elle est complète."""
    if not isinstance(grille, dict):
        return Refus("grille_absente")
    if _date_effet(grille) is None:
        return Refus("date_effet")
    puissances = grille.get("puissances")
    if not isinstance(puissances, dict) or not puissances:
        return Refus("aucune_puissance")
    for kva, p in puissances.items():
        prix = p.get("prix_ttc") if isinstance(p, dict) else None
        if not isinstance(prix, dict):
            return Refus("prix_absents", kva=kva)
        for periode in PERIODES[option]:
            valeur = prix.get(periode)
            if not _est_nombre(valeur) or not 0 < valeur <= PRIX_MAX:
                return Refus("prix_invalide", periode=periode, kva=kva)
        for cle in ("abonnement_ttc", "abonnement_ttc_mensuel"):
            montant = p.get(cle)  # null : inconnu, prévu par la source
            if montant is not None and not (_est_nombre(montant) and montant >= 0):
                return Refus("montant_invalide", champ=cle, kva=kva)
    return None


def _est_nombre(valeur: Any) -> bool:
    return isinstance(valeur, (int, float)) and not isinstance(valeur, bool)


def _date_effet(grille: dict[str, Any]) -> date | None:
    try:
        return date.fromisoformat(grille["date_effet"])
    except (KeyError, TypeError, ValueError):
        return None


def grille_en_vigueur(data: dict[str, Any], jour: date) -> dict[str, Any] | None:
    """Grille applicable à `jour`, choisie d'après sa date d'effet.

    Le fichier contient la grille actuelle et, quand elle est connue, la prochaine :
    on prend la plus récente dont la date d'effet est atteinte, sans dépendre de
    l'heure de la dernière lecture réseau. None si aucune n'est encore en vigueur.
    """
    candidates = [g for g in (data.get("actuelle"), data.get("prochaine")) if isinstance(g, dict)]
    appliquables = [
        (d, g) for g in candidates if (d := _date_effet(g)) is not None and d <= jour
    ]
    if appliquables:
        return max(appliquables, key=lambda x: x[0])[1]
    return None


def derniere_revision(jour: date) -> date:
    """Dernière date habituelle de révision des tarifs (1er février, 1er août), `jour` compris."""
    if jour.month >= 8:
        return date(jour.year, 8, 1)
    return date(jour.year, 2, 1) if jour.month >= 2 else date(jour.year - 1, 8, 1)


def grille_sure(grille: dict[str, Any], jour: date, confirmee_le: date | None, bloquee: bool) -> bool:
    """Vrai si la grille en vigueur à `jour` n'est pas un prix deviné.

    Une révision peut être reportée (août 2024) : une grille antérieure à la dernière révision reste
    bonne si la source l'a confirmée depuis. Une grille encore « proposée » ne l'est plus si la
    source en bloque la publication.
    """
    revision = derniere_revision(jour)
    if _date_effet(grille) >= revision:
        return not (bloquee and grille.get("statut") == "propose")
    return confirmee_le is not None and confirmee_le >= revision


def puissance(grille: dict[str, Any] | None, kva: str) -> dict[str, Any] | None:
    if not grille:
        return None
    return grille.get("puissances", {}).get(str(kva))


def prix_ttc(grille: dict[str, Any] | None, kva: str, periode: str) -> float | None:
    p = puissance(grille, kva)
    if not p:
        return None
    return p.get("prix_ttc", {}).get(periode)


def abonnement_ttc(grille: dict[str, Any] | None, kva: str) -> float | None:
    p = puissance(grille, kva)
    return p.get("abonnement_ttc") if p else None


def abonnement_ttc_mensuel(grille: dict[str, Any] | None, kva: str) -> float | None:
    p = puissance(grille, kva)
    return p.get("abonnement_ttc_mensuel") if p else None


def parse_plages(texte: str) -> list[Plage]:
    """« 22:00-06:00, 13:00-15:00 » -> [(22:00, 06:00), (13:00, 15:00)].

    Lève ValueError si le texte est mal formé.
    """
    plages: list[Plage] = []
    for morceau in texte.replace(";", ",").split(","):
        morceau = morceau.strip()
        if not morceau:
            continue
        debut, sep, fin = morceau.partition("-")
        if not sep:
            raise ValueError(f"plage invalide : {morceau!r}")
        try:
            plages.append((time.fromisoformat(debut.strip()), time.fromisoformat(fin.strip())))
        except ValueError as err:
            raise ValueError(f"plage invalide : {morceau!r}") from err
    return plages


def dans_plages(heure: time, plages: list[Plage]) -> bool:
    """Vrai si `heure` est dans une des plages (début inclus, fin exclue, minuit géré)."""
    for debut, fin in plages:
        if debut <= fin:
            if debut <= heure < fin:
                return True
        elif heure >= debut or heure < fin:
            return True
    return False


def minutes_creuses(plages: list[Plage]) -> int:
    """Minutes de la journée couvertes par les plages (un chevauchement ne compte qu'une fois)."""
    return sum(dans_plages(time(h, m), plages) for h in range(24) for m in range(60))


def formater_plages(plages: list[Plage]) -> str:
    """Inverse de parse_plages : [(22:00, 06:00)] -> « 22:00-06:00 »."""
    return ", ".join(f"{debut:%H:%M}-{fin:%H:%M}" for debut, fin in plages)


def est_hiver(jour: date) -> bool:
    """Hiver du 1er novembre au 31 mars, sinon été : saisons des heures creuses et des jours de pointe EJP."""
    return jour.month >= 11 or jour.month <= 3


_COULEURS = {
    "bleu": "bleu",
    "blue": "bleu",
    "blanc": "blanc",
    "white": "blanc",
    "rouge": "rouge",
    "red": "rouge",
}
_EMOJIS = {"🔵": "bleu", "⚪": "blanc", "🔴": "rouge"}
_JOUR_TEMPO = "jour tempo "


def _jour_debut(debut: str) -> date:
    """Date à Paris d'un début d'événement : journée entière, ou instant avec son fuseau."""
    instant = datetime.fromisoformat(debut)
    return (instant.astimezone(FUSEAU) if instant.tzinfo else instant).date()


def couleurs_calendrier(evenements: list[dict[str, Any]]) -> dict[date, str | None]:
    """Couleur Tempo par jour, d'après les événements d'un calendrier (celui de RTE Tempo).

    Le jour est la date de début de l'événement, à Paris. Son heure est ignorée : elle est absente
    (journées entières) ou décalée d'une heure les jours de changement d'heure.
    Textes reconnus : « Jour Tempo Rouge », « Rouge » ou 🔴, exactement ; les autres
    événements sont ignorés. None : couleur annoncée comme inconnue, ou contradictoire.
    """
    lues: dict[date, set[str | None]] = {}
    for evenement in evenements:
        try:
            jour = _jour_debut(evenement["start"])
        except (KeyError, TypeError, ValueError):
            continue
        for champ in ("description", "summary"):
            texte = (evenement.get(champ) or "").replace("\ufe0f", "").strip().lower()
            mot = texte.removeprefix(_JOUR_TEMPO)
            couleur = _COULEURS.get(mot) or _EMOJIS.get(mot)
            if couleur or mot != texte:
                lues.setdefault(jour, set()).add(couleur)
    return {jour: next(iter(c)) if len(c) == 1 else None for jour, c in lues.items()}


_VRAI = {"on", "true", "oui", "yes", "pointe", "1"}
_FAUX = {"off", "false", "non", "no", "normal", "0"}


def normaliser_pointe(etat: str | None) -> bool | None:
    """État d'une entité « jour de pointe EJP » -> True / False, None si inconnu."""
    if not etat:
        return None
    texte = etat.strip().lower()
    if texte in _VRAI:
        return True
    if texte in _FAUX:
        return False
    return None


def jour_tempo(maintenant: datetime) -> date:
    """Jour Tempo en cours : il va de 6h à 6h."""
    return (maintenant - timedelta(hours=6)).date()


def fenetre_ejp(maintenant: datetime) -> tuple[date, datetime, datetime]:
    """Jour dont on cherche l'indicateur de pointe EJP, et période où le lire.

    Jour calendaire ; de 0h à 1h, la veille, dont la pointe court encore.
    """
    jour = maintenant.date() if maintenant.hour >= 1 else maintenant.date() - timedelta(days=1)
    debut = datetime.combine(jour, time(0), tzinfo=maintenant.tzinfo)
    fin = datetime.combine(jour + timedelta(days=1), time(0), tzinfo=maintenant.tzinfo)
    return jour, debut, min(fin, maintenant)


def prochain_changement(
    maintenant: datetime, situation: Callable[[datetime], Any], plages: list[Plage]
) -> datetime | None:
    """Premier instant, dans les deux jours, où `situation` n'est plus celle de `maintenant`.

    `situation` ne doit changer qu'à minuit, à une borne des `plages` ou à un changement d'heure
    (entre 2h et 3h). Comparaisons en UTC : une heure locale peut exister deux fois, ou pas du tout.
    """
    heures = {time(0), time(2), time(3), *(borne for plage in plages for borne in plage)}
    instants = {
        datetime.combine(maintenant.date() + timedelta(days=j), heure, tzinfo=FUSEAU).replace(fold=fold).astimezone(UTC)
        for j in range(3)
        for heure in heures
        for fold in (0, 1)
    }
    actuelle = situation(maintenant)
    for instant in sorted(i for i in instants if i > maintenant.astimezone(UTC)):
        local = instant.astimezone(FUSEAU)
        if situation(local) != actuelle:
            return local
    return None


def periode_courante(
    option: str,
    heure: time,
    *,
    couleur: str | None = None,
    plages_hc: list[Plage] | None = None,
    plages_tempo_hc: list[Plage] | None = None,
    jour_pointe: bool | None = None,
    plages_pointe: list[Plage] | None = None,
) -> str | None:
    """Période tarifaire à l'instant donné, ou None si elle est indéterminée."""
    if option == "base":
        return "base"
    if option == "hphc":
        if not plages_hc:
            return None
        return "hc" if dans_plages(heure, plages_hc) else "hp"
    if option == "tempo":
        if couleur is None or not plages_tempo_hc:
            return None
        suffixe = "hc" if dans_plages(heure, plages_tempo_hc) else "hp"
        return f"{couleur}_{suffixe}"
    if option == "ejp":
        # Hors des heures de pointe, le prix est normal, jour de pointe ou non.
        if plages_pointe and not dans_plages(heure, plages_pointe):
            return "normal"
        # jour_pointe None : on ne sait pas si c'est un jour de pointe.
        if jour_pointe is None:
            return None
        return "pointe" if jour_pointe and plages_pointe else "normal"
    return None
