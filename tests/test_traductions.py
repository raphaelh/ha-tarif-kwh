"""Cohérence des fichiers de traduction, sans Home Assistant."""

import json
import pathlib
import re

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


def test_motifs_de_refus_traduits(grille_mod):
    """Le texte français des journaux est celui des fichiers de traduction."""
    assert {cle: t["message"] for cle, t in FR["exceptions"].items()} == grille_mod.MESSAGES_REFUS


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
