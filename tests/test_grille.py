import copy
from datetime import UTC, date, datetime, time, timedelta
from zoneinfo import ZoneInfo

import pytest

JOUR = date(2026, 11, 23)


def test_valider(grille_mod, tempo_json, hphc_json, ejp_json):
    for donnees, option in ((tempo_json, "tempo"), (hphc_json, "hphc"), (ejp_json, "ejp")):
        assert grille_mod.valider(donnees, option, JOUR) is None
    assert "option" in grille_mod.valider(tempo_json, "base", JOUR)
    assert grille_mod.valider([], "tempo", JOUR)
    mauvais = {**tempo_json, "schema_version": 2}
    assert "schema_version" in grille_mod.valider(mauvais, "tempo", JOUR)
    sans = {k: v for k, v in tempo_json.items() if k != "actuelle"}
    assert grille_mod.valider(sans, "tempo", JOUR)


@pytest.mark.parametrize("periodes", [None, [], "bleu_hc", ["bleu_hc"], [["bleu_hc"]]])
def test_valider_refuse_des_periodes_incompletes(grille_mod, tempo_json, periodes):
    """Sans la liste complète, des capteurs de prix seraient supprimés."""
    assert "périodes" in grille_mod.valider({**tempo_json, "periodes": periodes}, "tempo", JOUR)


def test_valider_accepte_les_ajouts(grille_mod, tempo_json):
    """La source peut ajouter des champs sans changer schema_version ; l'abonnement TTC peut être inconnu."""
    tempo_json["nouveau"] = 1
    tempo_json["actuelle"]["puissances"]["6"].update(nouveau=1, abonnement_ttc=None, abonnement_ttc_mensuel=None)
    del tempo_json["prochaine"]
    assert grille_mod.valider(tempo_json, "tempo", JOUR) is None


def _changer_prix(valeur):
    def changer(g):
        g["puissances"]["18"]["prix_ttc"]["rouge_hp"] = valeur
    return changer


GRILLES_INCOMPLETES = {
    "sans date": lambda g: g.pop("date_effet"),
    "date illisible": lambda g: g.update(date_effet="bidon"),
    "date non texte": lambda g: g.update(date_effet=20260801),
    "sans puissances": lambda g: g.pop("puissances"),
    "puissances vides": lambda g: g.update(puissances={}),
    "puissance nulle": lambda g: g["puissances"].update({"18": None}),
    "sans prix": lambda g: g["puissances"]["18"].pop("prix_ttc"),
    "période absente": lambda g: g["puissances"]["18"]["prix_ttc"].pop("rouge_hp"),
    "prix null": _changer_prix(None),
    "prix texte": _changer_prix("0.7295"),
    "prix booléen": _changer_prix(True),
    "prix nul": _changer_prix(0),
    "prix NaN": _changer_prix(float("nan")),
    "prix en centimes": _changer_prix(72.95),
    "abonnement texte": lambda g: g["puissances"]["18"].update(abonnement_ttc="abc"),
}


@pytest.mark.parametrize("champ", ["actuelle", "prochaine"])
@pytest.mark.parametrize("abimer", GRILLES_INCOMPLETES.values(), ids=GRILLES_INCOMPLETES.keys())
def test_valider_refuse_une_grille_incomplete(grille_mod, tempo_json, champ, abimer):
    d = _avec_prochaine(tempo_json)
    assert grille_mod.valider(d, "tempo", JOUR) is None
    abimer(d[champ])
    assert f"grille {champ}" in grille_mod.valider(d, "tempo", JOUR)


def test_valider_refuse_une_prochaine_qui_n_est_pas_une_grille(grille_mod, tempo_json):
    assert "grille prochaine" in grille_mod.valider({**tempo_json, "prochaine": []}, "tempo", JOUR)


def test_grille_actuelle_future_refusee(grille_mod, tempo_json):
    tempo_json["actuelle"]["date_effet"] = "2026-11-24"
    assert "2026-11-24" in grille_mod.valider(tempo_json, "tempo", JOUR)
    assert grille_mod.valider(tempo_json, "tempo", date(2026, 11, 24)) is None
    # Et jamais appliquée avant sa date, même si elle a passé le contrôle.
    assert grille_mod.grille_en_vigueur(tempo_json, JOUR) is None


def test_prix_courants(grille_mod, tempo_json):
    g = grille_mod.grille_en_vigueur(tempo_json, date(2026, 11, 23))
    assert g["date_effet"] == tempo_json["actuelle"]["date_effet"]
    assert grille_mod.prix_ttc(g, "6", "bleu_hc") == tempo_json["actuelle"]["puissances"]["6"]["prix_ttc"]["bleu_hc"]
    assert grille_mod.abonnement_ttc(g, "6") == tempo_json["actuelle"]["puissances"]["6"]["abonnement_ttc"]
    assert grille_mod.prix_ttc(g, "3", "bleu_hc") is None  # pas de 3 kVA en Tempo
    assert grille_mod.prix_ttc(g, "6", "inconnue") is None
    assert grille_mod.prix_ttc(None, "6", "bleu_hc") is None


def _avec_prochaine(tempo_json, date_effet="2027-02-01", delta=0.01):
    d = copy.deepcopy(tempo_json)
    p = copy.deepcopy(d["actuelle"])
    p["date_effet"] = date_effet
    for pu in p["puissances"].values():
        pu["prix_ttc"] = {k: round(v + delta, 4) for k, v in pu["prix_ttc"].items()}
    d["prochaine"] = p
    return d


def test_prochaine_grille_appliquee_a_sa_date_sans_nouvelle_lecture(grille_mod, tempo_json):
    d = _avec_prochaine(tempo_json)
    avant = grille_mod.grille_en_vigueur(d, date(2027, 1, 31))
    jour_j = grille_mod.grille_en_vigueur(d, date(2027, 2, 1))
    apres = grille_mod.grille_en_vigueur(d, date(2027, 6, 1))
    assert avant["date_effet"] == d["actuelle"]["date_effet"]
    assert jour_j["date_effet"] == "2027-02-01"
    assert apres["date_effet"] == "2027-02-01"
    assert grille_mod.prix_ttc(jour_j, "6", "bleu_hc") == round(
        grille_mod.prix_ttc(avant, "6", "bleu_hc") + 0.01, 4
    )


def test_date_effet_illisible_ignoree(grille_mod, tempo_json):
    d = _avec_prochaine(tempo_json, date_effet="n'importe quoi")
    assert grille_mod.grille_en_vigueur(d, date(2030, 1, 1)) == d["actuelle"]


def test_parse_plages(grille_mod):
    assert grille_mod.parse_plages("22:00-06:00") == [(time(22), time(6))]
    assert grille_mod.parse_plages("13:00-15:00, 01:30-07:30") == [
        (time(13), time(15)),
        (time(1, 30), time(7, 30)),
    ]
    assert grille_mod.parse_plages("") == []
    for mauvais in ("22h-6h", "22:00", "25:00-06:00"):
        try:
            grille_mod.parse_plages(mauvais)
        except ValueError:
            continue
        raise AssertionError(mauvais)


def test_dans_plages_minuit(grille_mod):
    nuit = grille_mod.parse_plages("22:00-06:00")
    assert grille_mod.dans_plages(time(22, 0), nuit)
    assert grille_mod.dans_plages(time(23, 59), nuit)
    assert grille_mod.dans_plages(time(0, 0), nuit)
    assert grille_mod.dans_plages(time(5, 59), nuit)
    assert not grille_mod.dans_plages(time(6, 0), nuit)
    assert not grille_mod.dans_plages(time(21, 59), nuit)


def test_periode_courante(grille_mod):
    tempo_hc = grille_mod.parse_plages("22:00-06:00")
    f = grille_mod.periode_courante
    assert f("base", time(12)) == "base"
    assert f("tempo", time(7), couleur="rouge", plages_tempo_hc=tempo_hc) == "rouge_hp"
    assert f("tempo", time(23), couleur="blanc", plages_tempo_hc=tempo_hc) == "blanc_hc"
    assert f("tempo", time(23), couleur=None, plages_tempo_hc=tempo_hc) is None
    hc = grille_mod.parse_plages("01:30-07:30,12:30-14:30")
    assert f("hphc", time(13), plages_hc=hc) == "hc"
    assert f("hphc", time(8), plages_hc=hc) == "hp"
    assert f("hphc", time(8), plages_hc=[]) is None
    assert f("ejp", time(8)) is None
    assert f("inconnue", time(8)) is None


def test_normaliser_pointe(grille_mod):
    for vrai in ("on", "True", "pointe", "oui"):
        assert grille_mod.normaliser_pointe(vrai) is True
    for faux in ("off", "normal", "false"):
        assert grille_mod.normaliser_pointe(faux) is False
    for inconnu in ("unknown", "unavailable", "", None):
        assert grille_mod.normaliser_pointe(inconnu) is None


def test_periode_courante_ejp(grille_mod):
    pointe = grille_mod.parse_plages("07:00-01:00")
    f = grille_mod.periode_courante
    assert f("ejp", time(12), jour_pointe=True, plages_pointe=pointe) == "pointe"
    assert f("ejp", time(23, 30), jour_pointe=True, plages_pointe=pointe) == "pointe"
    assert f("ejp", time(0, 30), jour_pointe=True, plages_pointe=pointe) == "pointe"
    assert f("ejp", time(3), jour_pointe=True, plages_pointe=pointe) == "normal"
    assert f("ejp", time(12), jour_pointe=False, plages_pointe=pointe) == "normal"
    assert f("ejp", time(12), plages_pointe=pointe) is None  # sans entité
    assert f("ejp", time(12), jour_pointe=None, plages_pointe=pointe) is None  # entité inconnue
    # De 1h à 7h, le prix est normal que le jour soit de pointe ou non.
    assert f("ejp", time(0, 59), plages_pointe=pointe) is None
    assert f("ejp", time(1), plages_pointe=pointe) == "normal"
    assert f("ejp", time(6, 59), plages_pointe=pointe) == "normal"
    assert f("ejp", time(7), plages_pointe=pointe) is None


PARIS = ZoneInfo("Europe/Paris")


@pytest.mark.parametrize(
    ("maintenant", "jour"),
    [
        (datetime(2026, 11, 24, 5, 59), date(2026, 11, 23)),
        (datetime(2026, 11, 24, 6, 0), date(2026, 11, 24)),
        (datetime(2027, 3, 28, 5, 59), date(2027, 3, 27)),  # passage à l'heure d'été
        (datetime(2027, 3, 28, 6, 5), date(2027, 3, 28)),
        (datetime(2027, 10, 31, 5, 59), date(2027, 10, 30)),  # passage à l'heure d'hiver
        (datetime(2027, 10, 31, 6, 5), date(2027, 10, 31)),
    ],
)
def test_jour_tempo(grille_mod, maintenant, jour):
    """Jour Tempo de 6h à 6h."""
    assert grille_mod.jour_tempo(maintenant.replace(tzinfo=PARIS)) == jour


def test_fenetre_ejp(grille_mod):
    """Jour calendaire depuis minuit ; de 0h à 1h, la veille entière."""
    minuit_23 = datetime(2026, 11, 23, tzinfo=PARIS)
    minuit_24 = datetime(2026, 11, 24, tzinfo=PARIS)
    midi = datetime(2026, 11, 23, 12, tzinfo=PARIS)
    assert grille_mod.fenetre_ejp(midi) == (date(2026, 11, 23), minuit_23, midi)
    nuit = datetime(2026, 11, 24, 0, 30, tzinfo=PARIS)
    assert grille_mod.fenetre_ejp(nuit) == (date(2026, 11, 23), minuit_23, minuit_24)


def test_est_hiver(grille_mod):
    """Saisons d'Enedis : hiver du 1er novembre au 31 mars, été du 1er avril au 31 octobre."""
    for jour in (date(2026, 11, 1), date(2026, 12, 31), date(2027, 1, 1), date(2027, 3, 31)):
        assert grille_mod.est_hiver(jour)
    for jour in (date(2027, 4, 1), date(2027, 7, 14), date(2027, 10, 31)):
        assert not grille_mod.est_hiver(jour)


def test_minutes_creuses(grille_mod):
    f = lambda texte: grille_mod.minutes_creuses(grille_mod.parse_plages(texte))
    assert f("22:00-06:00") == 480
    assert f("16:00-00:00") == 480
    assert f("01:30-07:30,12:30-14:30") == 480
    assert f("22:00-22:00") == 0
    assert f("22:00-06:00,05:00-07:00") == 540  # chevauchement compté une seule fois
    assert f("") == 0


def test_formater_plages(grille_mod):
    plages = [(time(22, 30), time(6, 30)), (time(12), time(14))]
    assert grille_mod.formater_plages(plages) == "22:30-06:30, 12:00-14:00"
    assert grille_mod.parse_plages(grille_mod.formater_plages(plages)) == plages


def _evenement(debut, couleur, emoji):
    """Événement tel que le renvoie calendar.get_events pour le calendrier de RTE Tempo."""
    return {"start": debut, "end": "sans importance", "summary": emoji, "description": f"Jour Tempo {couleur}"}


def test_couleurs_calendrier_rte_tempo(grille_mod):
    """Seule la date de début compte : l'heure est fausse les jours de changement d'heure."""
    evenements = [
        _evenement("2027-03-27T06:00:00+01:00", "Bleu", "🔵"),
        _evenement("2027-03-28T07:00:00+02:00", "Blanc", "⚪"),
        _evenement("2027-10-31T05:00:00+01:00", "Rouge", "🔴"),
        _evenement("2027-11-01", "Bleu", "🔵"),  # option « journées entières »
    ]
    assert grille_mod.couleurs_calendrier(evenements) == {
        date(2027, 3, 27): "bleu",
        date(2027, 3, 28): "blanc",
        date(2027, 10, 31): "rouge",
        date(2027, 11, 1): "bleu",
    }


@pytest.mark.parametrize(
    "evenement",
    [
        {"summary": "🔴"},
        {"summary": "⚪\ufe0f"},
        {"summary": "Rouge"},
        {"summary": "Tempo", "description": "jour tempo BLANC"},
        {"summary": "red"},
    ],
)
def test_couleurs_calendrier_textes_reconnus(grille_mod, evenement):
    couleurs = grille_mod.couleurs_calendrier([{"start": "2026-11-24", **evenement}])
    assert couleurs[date(2026, 11, 24)] in ("rouge", "blanc")


def test_couleurs_calendrier_datees_a_l_heure_de_paris(grille_mod):
    """Le même instant, écrit dans un autre fuseau, désigne le même jour Tempo."""
    for debut in ("2026-11-24T06:00:00+01:00", "2026-11-24T05:00:00+00:00", "2026-11-23T21:00:00-08:00"):
        evenement = {"start": debut, "description": "Jour Tempo Rouge"}
        assert grille_mod.couleurs_calendrier([evenement]) == {date(2026, 11, 24): "rouge"}


@pytest.mark.parametrize(
    ("jour", "attendu"),
    [
        (date(2027, 1, 31), date(2026, 8, 1)),
        (date(2027, 2, 1), date(2027, 2, 1)),
        (date(2027, 7, 31), date(2027, 2, 1)),
        (date(2027, 8, 1), date(2027, 8, 1)),
    ],
)
def test_derniere_revision(grille_mod, jour, attendu):
    assert grille_mod.derniere_revision(jour) == attendu


def test_grille_sure(grille_mod):
    """Passé une date de révision, une grille plus ancienne doit avoir été confirmée depuis."""
    ancienne = {"date_effet": "2026-08-01", "statut": "confirme"}
    sure = grille_mod.grille_sure
    assert sure(ancienne, date(2027, 1, 31), None, False)
    assert not sure(ancienne, date(2027, 2, 1), None, False)
    assert not sure(ancienne, date(2027, 2, 1), date(2027, 1, 31), False)
    assert sure(ancienne, date(2027, 2, 1), date(2027, 2, 1), False)  # révision reportée
    # Un blocage seul ne retire pas une grille validée, mais bien une grille seulement proposée.
    assert sure(ancienne, date(2027, 1, 31), None, True)
    proposee = {"date_effet": "2027-02-01", "statut": "propose"}
    assert sure(proposee, date(2027, 2, 1), None, False)
    assert not sure(proposee, date(2027, 2, 1), None, True)


def test_couleurs_calendrier_jamais_devinees(grille_mod):
    f = grille_mod.couleurs_calendrier
    jour = date(2026, 11, 24)
    rouge = _evenement("2026-11-24T06:00:00+01:00", "Rouge", "🔴")
    # Couleur annoncée comme inconnue, ou deux couleurs pour le même jour : pas de couleur.
    assert f([_evenement("2026-11-24T06:00:00+01:00", "inconnu (X)", "❓")]) == {jour: None}
    assert f([rouge, _evenement("2026-11-24", "Bleu", "🔵")]) == {jour: None}
    assert f([{**rouge, "summary": "🔵"}]) == {jour: None}
    # Événements sans rapport, ou illisibles : ignorés.
    assert f([{"start": "2026-11-24", "summary": "Acheter du vin rouge"}, rouge]) == {jour: "rouge"}
    assert f([{"summary": "🔴"}, {"start": "demain", "summary": "🔴"}, {"start": "2026-11-24"}]) == {}
    assert f([]) == {}


@pytest.mark.parametrize(
    ("maintenant", "hc_ete", "hc_hiver", "attendu"),
    [
        ("2026-11-24T19:00+01:00", "22:00-06:00", None, "2026-11-24T22:00+01:00"),
        ("2026-11-24T22:00+01:00", "22:00-06:00", None, "2026-11-25T06:00+01:00"),  # passe minuit
        ("2026-11-24T06:30+01:00", "01:00-06:00, 13:00-16:00", None, "2026-11-24T13:00+01:00"),
        ("2026-11-24T16:00+01:00", "01:00-06:00, 13:00-16:00", None, "2026-11-25T01:00+01:00"),
        # Saisons : creuse à minuit en été seulement, puis en hiver seulement.
        ("2026-10-31T23:00+01:00", "22:00-06:00", "01:00-09:00", "2026-11-01T00:00+01:00"),
        ("2027-03-31T23:00+02:00", "01:00-09:00", "22:00-06:00", "2027-04-01T00:00+02:00"),
        # Changements d'heure : 2h30 n'existe pas le 28 mars, et existe deux fois le 25 octobre.
        ("2027-03-28T01:00+01:00", "18:30-02:30", None, "2027-03-28T03:00+02:00"),
        ("2026-10-25T01:00+02:00", "18:30-02:30", None, "2026-10-25T02:30+02:00"),
        ("2026-10-25T02:40+02:00", "18:30-02:30", None, "2026-10-25T02:00+01:00"),
        ("2026-10-25T02:10+01:00", "18:30-02:30", None, "2026-10-25T02:30+01:00"),
        ("2026-10-25T01:00+02:00", "22:00-06:00", None, "2026-10-25T06:00+01:00"),
    ],
)
def test_prochain_changement_horaires(grille_mod, maintenant, hc_ete, hc_hiver, attendu):
    ete = grille_mod.parse_plages(hc_ete)
    hiver = grille_mod.parse_plages(hc_hiver) if hc_hiver else ete

    def creuse(instant):
        return grille_mod.dans_plages(instant.time(), hiver if grille_mod.est_hiver(instant.date()) else ete)

    maintenant = datetime.fromisoformat(maintenant).astimezone(PARIS)
    trouve = grille_mod.prochain_changement(maintenant, creuse, ete + hiver)
    assert trouve.isoformat(timespec="minutes") == attendu
    # Même réponse que l'horloge suivie minute par minute.
    instant = maintenant.astimezone(UTC)
    while creuse(instant.astimezone(PARIS)) == creuse(maintenant):
        instant += timedelta(minutes=1)
    assert trouve.astimezone(UTC) == instant


@pytest.mark.parametrize("suivante", [{"hc": 0.2}, None])
def test_prochain_changement_de_grille_a_minuit(grille_mod, suivante):
    """Nouvelle grille, ou grille qui ne sera plus sûre (None) : le prix change à minuit."""
    trouve = grille_mod.prochain_changement(
        datetime(2027, 1, 31, 22, 30, tzinfo=PARIS),
        lambda t: {"hc": 0.1} if t.date() < date(2027, 2, 1) else suivante,
        grille_mod.parse_plages("22:00-06:00"),
    )
    assert trouve == datetime(2027, 2, 1, tzinfo=PARIS)


def test_prochain_changement_aucun(grille_mod):
    assert grille_mod.prochain_changement(datetime(2026, 11, 24, 12, tzinfo=PARIS), lambda t: "hp", []) is None
