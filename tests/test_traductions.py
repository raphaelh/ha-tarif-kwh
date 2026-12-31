"""Cohérence des fichiers de traduction, sans Home Assistant."""

import json
import pathlib
import re
from datetime import date

import pytest

DOSSIER = pathlib.Path(__file__).parent.parent / "custom_components" / "tarif_kwh"


def _lire(nom):
    return json.loads((DOSSIER / nom).read_text())


def _a_plat(donnees, prefixe=""):
    for cle, valeur in donnees.items():
        if isinstance(valeur, dict):
            yield from _a_plat(valeur, f"{prefixe}{cle}.")
        else:
            yield f"{prefixe}{cle}", valeur


FR, EN = _lire("translations/fr.json"), _lire("translations/en.json")


def test_memes_cles_et_memes_variables():
    fr, en = dict(_a_plat(FR)), dict(_a_plat(EN))
    assert fr.keys() == en.keys()
    for cle, texte in fr.items():
        assert set(re.findall(r"{\w+}", texte)) == set(re.findall(r"{\w+}", en[cle])), cle


def test_strings_identique_au_francais():
    assert _lire("strings.json") == FR


def test_chaque_periode_a_un_nom_et_une_icone(grille_mod):
    icones = _lire("icons.json")["entity"]["sensor"]
    for periode in {p for periodes in grille_mod.PERIODES.values() for p in periodes}:
        for textes in (FR, EN):
            assert "{" not in textes["entity"]["sensor"][f"prix_{periode}"]["name"]
        assert f"prix_{periode}" in icones


def test_attributs_traduits(grille_mod):
    periodes = {p for periodes in grille_mod.PERIODES.values() for p in periodes}
    attendus = {
        "abonnement": {"abonnement_ttc_mensuel": None, "puissance_kva": None},
        # Statuts fixés par le schéma de la source (docs/schema.json).
        "date_effet": {"statut": {"propose", "en_vigueur", "confirme"}, "ttc_estime": None},
        "prix_actuel": {"periode": periodes},
    }
    for textes in (FR, EN):
        for capteur, attributs in attendus.items():
            traduits = textes["entity"]["sensor"][capteur]["state_attributes"]
            assert traduits.keys() == attributs.keys()
            for attribut, valeurs in attributs.items():
                assert traduits[attribut]["name"]
                assert set(traduits[attribut].get("state", {})) == (valeurs or set())


def test_motifs_de_refus_traduits(grille_mod):
    """Le texte français des journaux est celui des fichiers de traduction."""
    messages = {cle: t["message"] for cle, t in FR["exceptions"].items()}
    assert {c: m for c, m in messages.items() if not c.startswith("fichier_inexploitable_")} == grille_mod.MESSAGES_REFUS


DE_GRILLE = ("grille_absente", "date_effet", "aucune_puissance", "prix_absents", "prix_invalide", "montant_invalide")
MOTIFS = [
    ("json_invalide",),
    ("pas_un_objet",),
    ("schema_version",),
    ("option_inattendue",),
    ("periodes_incompletes",),
    ("pas_encore_en_vigueur",),
    *((grille, motif) for grille in ("grille_actuelle", "grille_prochaine") for motif in DE_GRILLE),
]


def _motif(textes, motif):
    """Texte complet d'un motif, celui de la grille contenant celui du détail."""
    messages = [textes["exceptions"][cle]["message"] for cle in motif]
    return messages[0].replace("{refus}", messages[-1])


@pytest.mark.parametrize("textes", [FR, EN], ids=["fr", "en"])
def test_une_phrase_complete_par_motif(textes):
    """Même phrase que le texte générique, motif compris : l'interface ne traduit pas un texte inséré."""
    generique = textes["issues"]["grille_illisible"]
    alertes = {
        "grille_illisible_" + "_".join(m): {
            "title": generique["title"],
            "description": generique["description"].replace("{raison}", _motif(textes, m)),
        }
        for m in MOTIFS
    }
    assert {c: t for c, t in textes["issues"].items() if c.startswith("grille_illisible_")} == alertes

    # JSON invalide : clé générique, avec le détail donné par la bibliothèque.
    modele = textes["exceptions"]["fichier_inexploitable"]["message"]
    erreurs = {
        "fichier_inexploitable_" + "_".join(m): {"message": modele.replace("{refus}", _motif(textes, m))}
        for m in MOTIFS
        if m != ("json_invalide",)
    }
    assert {c: t for c, t in textes["exceptions"].items() if c.startswith("fichier_inexploitable_")} == erreurs


@pytest.mark.parametrize("textes", [FR, EN], ids=["fr", "en"])
def test_une_phrase_complete_par_option(textes, grille_mod):
    libelles = textes["selector"]["option"]["options"]
    alertes = {c: t for c, t in textes["issues"].items() if c.startswith("publication_bloquee")}
    assert alertes.keys() == {f"publication_bloquee_{o}" for o in grille_mod.PERIODES}
    modeles = set()
    for option, libelle in libelles.items():
        texte = alertes[f"publication_bloquee_{option}"]
        assert f"({libelle})" in texte["title"]
        assert libelle in texte["description"]
        modeles.add((texte["title"].replace(libelle, "*"), texte["description"].replace(libelle, "*")))
    assert len(modeles) == 1


def _fichiers_refuses():
    """Un fichier par motif que `valider` peut renvoyer."""
    kva = {"prix_ttc": {"base": 0.2}}
    bonne = {"date_effet": "2026-08-01", "puissances": {"6": kva}}
    fichier = {"schema_version": 1, "option": "base", "periodes": ["base"], "actuelle": bonne, "prochaine": None}
    yield "pas_un_objet", []
    yield "schema_version", {**fichier, "schema_version": 2}
    yield "option_inattendue", {**fichier, "option": "ejp"}
    yield "periodes_incompletes", {**fichier, "periodes": []}
    yield "pas_encore_en_vigueur", {**fichier, "actuelle": {**bonne, "date_effet": "2027-08-01"}}
    mauvaises = {
        "grille_absente": "x",
        "date_effet": {**bonne, "date_effet": "x"},
        "aucune_puissance": {**bonne, "puissances": {}},
        "prix_absents": {**bonne, "puissances": {"6": {}}},
        "prix_invalide": {**bonne, "puissances": {"6": {"prix_ttc": {"base": 0}}}},
        "montant_invalide": {**bonne, "puissances": {"6": {**kva, "abonnement_ttc": -1}}},
    }
    for quelle in ("actuelle", "prochaine"):
        for motif, mauvaise in mauvaises.items():
            yield f"grille_{quelle}_{motif}", {**fichier, quelle: mauvaise}


@pytest.mark.parametrize(("attendue", "fichier"), _fichiers_refuses())
def test_cle_et_variables_de_chaque_refus(grille_mod, attendue, fichier):
    refus = grille_mod.valider(fichier, "base", date(2026, 12, 31))
    cle, params = refus.a_plat()
    assert cle == attendue
    alerte = {"url": "u", "date": "d"}
    assert not alerte.keys() & params.keys()
    erreur, params_erreur = grille_mod.Refus("fichier_inexploitable", url="u", refus=refus).a_plat()
    for textes in (FR, EN):
        textes["issues"][f"grille_illisible_{cle}"]["description"].format(**alerte, **params)
        textes["exceptions"][erreur]["message"].format(**params_erreur)
    # Le texte à plat est celui que donne le refus imbriqué.
    assert FR["exceptions"][erreur]["message"].format(**params_erreur) == f"u inexploitable : {refus}"


@pytest.mark.parametrize(
    "refus",
    [("json_invalide", {}), ("prix_invalide", {"periode": "hc", "kva": "6"})],
)
def test_refus_conserve_par_le_cache(grille_mod, refus):
    cle, params = refus
    interne = grille_mod.Refus(cle, **params)
    refus = grille_mod.Refus("grille_actuelle", refus=interne)
    assert refus == f"grille actuelle : {interne}"
    relu = grille_mod.Refus.depuis_json(json.loads(json.dumps(refus.vers_json())))
    assert relu == refus
    assert relu.params["refus"].cle == cle


@pytest.mark.parametrize("brut", [None, "aucune puissance", {}, {"cle": "inconnue", "params": {}}, {"cle": "prix_invalide", "params": {}}])
def test_refus_illisible_dans_le_cache(grille_mod, brut):
    assert grille_mod.Refus.depuis_json(brut) is None
