"""Tests avec Home Assistant (pytest-homeassistant-custom-component)."""

import copy
from datetime import UTC, datetime, timedelta
from zoneinfo import ZoneInfo

import pytest
from aiohttp import ClientError
from homeassistant.config_entries import ConfigEntryState
from homeassistant.const import MAJOR_VERSION
from homeassistant.core import State, SupportsResponse
from homeassistant.data_entry_flow import InvalidData
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import entity_registry as er
from pytest_homeassistant_custom_component.common import (
    MockConfigEntry,
    async_capture_events,
    async_fire_time_changed,
    mock_restore_cache_with_extra_data,
)
from pytest_homeassistant_custom_component.components.recorder.common import async_wait_recording_done

from custom_components.tarif_kwh.const import DOMAIN
from custom_components.tarif_kwh.rte_tempo import calendrier_rte_tempo

URL = "https://raphaelh.github.io/tarif-kwh/tempo.json"
URL_ETAT = "https://raphaelh.github.io/tarif-kwh/etat.json"


@pytest.fixture(autouse=True)
def _custom(recorder_db_url, enable_custom_integrations):  # recorder_db_url avant hass
    yield


@pytest.fixture(autouse=True)
def etat_site(aioclient_mock):
    """etat.json du site, servi à chaque lecture ; par défaut vérifié à l'instant et publication « ok ».

    Un test le modifie (dict) pour simuler une source ancienne ou bloquée, ou met « exc » pour une panne.
    Il reste enregistré après aioclient_mock.clear_requests().
    """
    from homeassistant.util import dt as dt_util
    from pytest_homeassistant_custom_component.test_util.aiohttp import AiohttpClientMockResponse

    etat: dict = {"options": {o: {"publication": "ok"} for o in ("base", "hphc", "tempo", "ejp")}}

    async def repondre(method, url, data):
        if "exc" in etat:
            return AiohttpClientMockResponse(method, url, exc=etat["exc"])
        corps = {"derniere_verification": dt_util.utcnow().isoformat(), **etat}
        return AiohttpClientMockResponse(method, url, json=corps)

    def enregistrer():
        aioclient_mock.get(URL_ETAT, side_effect=repondre)

    vider = aioclient_mock.clear_requests

    def clear_requests():
        vider()
        enregistrer()

    aioclient_mock.clear_requests = clear_requests
    enregistrer()
    return etat


def _appels(aioclient_mock, url=URL):
    return [c for c in aioclient_mock.mock_calls if str(c[1]) == url]


def _entree(**extra):
    return MockConfigEntry(
        domain=DOMAIN,
        title="Tarif kWh",
        unique_id=DOMAIN,
        data={"option": "tempo", "puissance": "6", **extra},
    )


def _etat(hass, entry, cle):
    reg = er.async_get(hass)
    entity_id = reg.async_get_entity_id("sensor", DOMAIN, f"{entry.entry_id}_{cle}")
    assert entity_id, f"entité {cle} absente"
    return hass.states.get(entity_id)


async def _installer(hass, entry):
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()


async def test_capteurs_prix(hass, aioclient_mock, tempo_json):
    aioclient_mock.get(URL, json=tempo_json, headers={"ETag": '"v1"'})
    entry = _entree()
    await _installer(hass, entry)
    p6 = tempo_json["actuelle"]["puissances"]["6"]
    assert float(_etat(hass, entry, "prix_bleu_hc").state) == p6["prix_ttc"]["bleu_hc"]
    assert float(_etat(hass, entry, "prix_rouge_hp").state) == p6["prix_ttc"]["rouge_hp"]
    assert float(_etat(hass, entry, "abonnement").state) == p6["abonnement_ttc"]
    assert len(_appels(aioclient_mock)) == 1


async def test_pas_de_prix_actuel_sans_couleur(hass, aioclient_mock, tempo_json):
    aioclient_mock.get(URL, json=tempo_json)
    entry = _entree()
    await _installer(hass, entry)
    reg = er.async_get(hass)
    assert reg.async_get_entity_id("sensor", DOMAIN, f"{entry.entry_id}_prix_actuel") is None


async def test_lecture_conditionnelle_et_repli(hass, aioclient_mock, tempo_json):
    aioclient_mock.get(URL, json=tempo_json, headers={"ETag": '"v1"'})
    entry = _entree()
    await _installer(hass, entry)
    coordinator = entry.runtime_data

    aioclient_mock.clear_requests()
    aioclient_mock.get(URL, status=304)
    await coordinator.async_refresh()
    assert coordinator.last_update_success
    assert _appels(aioclient_mock)[-1][3]["If-None-Match"] == '"v1"'
    assert coordinator.data == tempo_json

    aioclient_mock.clear_requests()
    aioclient_mock.get(URL, exc=ClientError("coupé"))
    await coordinator.async_refresh()
    assert coordinator.last_update_success  # dernière version conservée
    assert coordinator.data == tempo_json

    aioclient_mock.clear_requests()
    aioclient_mock.get(URL, json={"schema_version": 99})
    await coordinator.async_refresh()
    assert coordinator.data == tempo_json


@pytest.mark.parametrize("echec", [{"exc": ClientError("coupé")}, {"json": {"schema_version": 99}}])
async def test_nouvel_essai_une_heure_apres_un_echec(hass, aioclient_mock, tempo_json, freezer, caplog, echec):
    """Échec couvert par le cache, ici au démarrage : essai chaque heure, puis retour à une lecture par jour."""
    freezer.move_to("2026-11-24 10:00:00+00:00")
    aioclient_mock.get(URL, json=tempo_json)
    entry = _entree()
    await _installer(hass, entry)
    assert await hass.config_entries.async_unload(entry.entry_id)

    async def avancer(**duree):
        freezer.tick(timedelta(**duree))
        async_fire_time_changed(hass)
        await hass.async_block_till_done(wait_background_tasks=True)
        return len(_appels(aioclient_mock))

    aioclient_mock.clear_requests()
    aioclient_mock.get(URL, **echec)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    assert len(_appels(aioclient_mock)) == 1
    assert await avancer(minutes=58) == 1
    assert await avancer(minutes=3) == 2
    assert await avancer(minutes=61) == 3
    # Un seul avertissement par série d'échecs, pas un par heure.
    avertissements = [r for r in caplog.records if r.levelname == "WARNING" and "version connue conservée" in r.message]
    assert len(avertissements) == 1

    aioclient_mock.clear_requests()
    aioclient_mock.get(URL, json=tempo_json)
    assert await avancer(minutes=61) == 1
    assert await avancer(hours=23) == 1
    assert await avancer(minutes=61) == 2


async def test_echec_sans_cache_reessaie(hass, aioclient_mock):
    aioclient_mock.get(URL, exc=ClientError("coupé"))
    entry = _entree()
    entry.add_to_hass(hass)
    assert not await hass.config_entries.async_setup(entry.entry_id)
    assert entry.state is ConfigEntryState.SETUP_RETRY


async def test_demarrage_hors_ligne_avec_cache(hass, aioclient_mock, tempo_json):
    aioclient_mock.get(URL, json=tempo_json, headers={"ETag": '"v1"'})
    entry = _entree()
    await _installer(hass, entry)
    assert await hass.config_entries.async_unload(entry.entry_id)

    aioclient_mock.clear_requests()
    aioclient_mock.get(URL, exc=ClientError("coupé"))
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    assert entry.state is ConfigEntryState.LOADED
    assert _etat(hass, entry, "prix_bleu_hc").state != "unavailable"


async def test_suppression_efface_les_caches(hass, hass_storage, aioclient_mock, tempo_json):
    """Retirer l'intégration efface le cache de l'option, et celui d'une option utilisée auparavant."""
    aioclient_mock.get(URL, json=tempo_json)
    hass_storage[f"{DOMAIN}.hphc"] = {"version": 1, "key": f"{DOMAIN}.hphc", "data": {}}
    entry = _entree()
    await _installer(hass, entry)
    assert f"{DOMAIN}.tempo" in hass_storage

    # Un simple déchargement garde le cache (redémarrage hors ligne).
    assert await hass.config_entries.async_unload(entry.entry_id)
    assert f"{DOMAIN}.tempo" in hass_storage

    await hass.config_entries.async_remove(entry.entry_id)
    await hass.async_block_till_done()
    assert not [cle for cle in hass_storage if cle.startswith(f"{DOMAIN}.")]


async def test_config_flow(hass):
    r = await hass.config_entries.flow.async_init(DOMAIN, context={"source": "user"})
    assert r["type"] == "form"

    r = await hass.config_entries.flow.async_configure(r["flow_id"], {"option": "ejp", "puissance": "6"})
    assert r["errors"] == {"puissance": "puissance_invalide"}

    # Premier écran : option et puissance seulement.
    assert set(r["data_schema"].schema) == {"option", "puissance"}
    r = await hass.config_entries.flow.async_configure(r["flow_id"], {"option": "hphc", "puissance": "9"})
    # Second écran en HP/HC : mêmes horaires toute l'année, ou été et hiver.
    assert r["type"] == "menu" and r["step_id"] == "hphc"
    assert r["menu_options"] == ["hphc_annee", "hphc_saisons"]
    r = await hass.config_entries.flow.async_configure(r["flow_id"], {"next_step_id": "hphc_annee"})
    assert r["type"] == "form" and r["step_id"] == "hphc_annee"
    assert set(r["data_schema"].schema) == {"debut_1", "fin_1", "debut_2", "fin_2"}

    r = await hass.config_entries.flow.async_configure(
        r["flow_id"], {"debut_1": "22:00:00", "fin_1": "06:00:00"}
    )
    assert r["type"] == "create_entry"
    assert r["title"] == "Tarif kWh"
    assert r["data"] == {
        "option": "hphc", "puissance": "9", "couleur_tempo": None, "pointe_ejp": None,
        "heures_creuses": "22:00-06:00", "heures_creuses_hiver": None,
    }

    # Un seul contrat : une seconde entrée est refusée.
    r = await hass.config_entries.flow.async_init(DOMAIN, context={"source": "user"})
    assert r["type"] == "abort"
    assert r["reason"] == "single_instance_allowed"


async def _ecran_horaires(hass, ecran):
    r = await hass.config_entries.flow.async_init(DOMAIN, context={"source": "user"})
    r = await hass.config_entries.flow.async_configure(r["flow_id"], {"option": "hphc", "puissance": "9"})
    return await hass.config_entries.flow.async_configure(r["flow_id"], {"next_step_id": ecran})


@pytest.mark.parametrize(
    ("saisie", "erreurs"),
    [
        ({"debut_1": "22:00:00", "fin_1": "22:00:00"}, {"debut_1": "total_invalide"}),
        ({"debut_1": "22:00:00", "fin_1": "05:00:00"}, {"debut_1": "total_invalide"}),
        ({"debut_1": "23:00:00", "fin_1": "05:00:00", "debut_2": "13:00:00"}, {"fin_2": "plage_incomplete"}),
        ({"debut_1": "23:00:00", "fin_1": "05:00:00", "fin_2": "15:00:00"}, {"debut_2": "plage_incomplete"}),
    ],
)
async def test_config_flow_horaires_refuses(hass, saisie, erreurs):
    r = await _ecran_horaires(hass, "hphc_annee")
    r = await hass.config_entries.flow.async_configure(r["flow_id"], saisie)
    assert r["type"] == "form"
    assert r["errors"] == erreurs
    # La saisie reste affichée.
    assert _proposes(r) == saisie


def _proposes(r):
    """Valeurs préremplies d'un formulaire."""
    return {
        str(cle): cle.description["suggested_value"]
        for cle in r["data_schema"].schema
        if cle.description["suggested_value"]
    }


async def test_config_flow_horaires_ete_hiver(hass):
    r = await _ecran_horaires(hass, "hphc_saisons")
    ete = {
        "ete_debut_1": "01:00:00", "ete_fin_1": "06:00:00",
        "ete_debut_2": "13:00:00", "ete_fin_2": "16:00:00",
    }
    # L'erreur désigne la saison fautive.
    r = await hass.config_entries.flow.async_configure(
        r["flow_id"], {**ete, "hiver_debut_1": "22:30:00", "hiver_fin_1": "06:00:00"}
    )
    assert r["errors"] == {"hiver_debut_1": "total_invalide"}
    r = await hass.config_entries.flow.async_configure(
        r["flow_id"], {**ete, "hiver_debut_1": "22:30:00", "hiver_fin_1": "06:30:00"}
    )
    assert r["type"] == "create_entry"
    assert r["data"]["heures_creuses"] == "01:00-06:00, 13:00-16:00"
    assert r["data"]["heures_creuses_hiver"] == "22:30-06:30"


def _hphc(**extra):
    return MockConfigEntry(
        domain=DOMAIN, title="Tarif kWh", unique_id=DOMAIN,
        data={"option": "hphc", "puissance": "9", "heures_creuses": "01:00-06:00, 13:00-16:00", **extra},
    )


async def test_options_horaires_preremplis_et_retour_a_l_annee(hass, aioclient_mock, hphc_json):
    aioclient_mock.get("https://raphaelh.github.io/tarif-kwh/hphc.json", json=hphc_json)
    entry = _hphc(heures_creuses_hiver="22:30-06:30")
    await _installer(hass, entry)
    r = await hass.config_entries.options.async_init(entry.entry_id)
    r = await hass.config_entries.options.async_configure(r["flow_id"], {"option": "hphc", "puissance": "9"})
    assert r["type"] == "menu"
    r = await hass.config_entries.options.async_configure(r["flow_id"], {"next_step_id": "hphc_saisons"})
    assert _proposes(r) == {
        "ete_debut_1": "01:00:00", "ete_fin_1": "06:00:00",
        "ete_debut_2": "13:00:00", "ete_fin_2": "16:00:00",
        "hiver_debut_1": "22:30:00", "hiver_fin_1": "06:30:00",
    }
    hass.config_entries.options.async_abort(r["flow_id"])

    # Retour aux mêmes horaires toute l'année : ceux d'hiver sont effacés.
    r = await hass.config_entries.options.async_init(entry.entry_id)
    r = await hass.config_entries.options.async_configure(r["flow_id"], {"option": "hphc", "puissance": "9"})
    r = await hass.config_entries.options.async_configure(r["flow_id"], {"next_step_id": "hphc_annee"})
    r = await hass.config_entries.options.async_configure(
        r["flow_id"], {"debut_1": "22:00:00", "fin_1": "06:00:00"}
    )
    assert r["type"] == "create_entry"
    assert r["data"]["heures_creuses"] == "22:00-06:00"
    assert r["data"]["heures_creuses_hiver"] is None
    await hass.async_block_till_done()


@pytest.mark.parametrize(
    ("hiver", "avant", "apres", "periodes"),
    [
        # 14h à Paris : creuse en été seulement.
        ("22:30-06:30", "2026-10-31 13:00:00+00:00", "2026-11-01 13:00:00+00:00", ("hc", "hp")),
        ("22:30-06:30", "2027-03-31 12:00:00+00:00", "2027-04-01 12:00:00+00:00", ("hp", "hc")),
        # Sans horaires d'hiver : les mêmes toute l'année.
        (None, "2026-10-31 13:00:00+00:00", "2026-11-01 13:00:00+00:00", ("hc", "hc")),
    ],
)
async def test_prix_actuel_hphc_change_de_saison(
    hass, aioclient_mock, hphc_json, freezer, hiver, avant, apres, periodes
):
    """Le passage été / hiver se fait à sa date, sans recharger l'intégration."""
    await hass.config.async_set_time_zone("Europe/Paris")
    aioclient_mock.get("https://raphaelh.github.io/tarif-kwh/hphc.json", json=hphc_json)
    prix = hphc_json["actuelle"]["puissances"]["9"]["prix_ttc"]
    freezer.move_to(avant)
    entry = _hphc(heures_creuses_hiver=hiver)
    await _installer(hass, entry)
    assert float(_etat(hass, entry, "prix_actuel").state) == prix[periodes[0]]
    freezer.move_to(apres)
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    assert float(_etat(hass, entry, "prix_actuel").state) == prix[periodes[1]]


async def test_config_flow_base_un_seul_ecran(hass):
    r = await hass.config_entries.flow.async_init(DOMAIN, context={"source": "user"})
    r = await hass.config_entries.flow.async_configure(r["flow_id"], {"option": "base", "puissance": "6"})
    assert r["type"] == "create_entry"
    assert r["data"] == {"option": "base", "puissance": "6", "couleur_tempo": None, "pointe_ejp": None, "heures_creuses": None, "heures_creuses_hiver": None}


@pytest.mark.parametrize(
    ("option", "puissance", "champ", "valeur"),
    [("ejp", "9", "pointe_ejp", "binary_sensor.ejp")],
)
async def test_config_flow_second_ecran(hass, option, puissance, champ, valeur):
    r = await hass.config_entries.flow.async_init(DOMAIN, context={"source": "user"})
    r = await hass.config_entries.flow.async_configure(r["flow_id"], {"option": option, "puissance": puissance})
    assert r["step_id"] == option
    assert set(r["data_schema"].schema) == {champ}
    r = await hass.config_entries.flow.async_configure(r["flow_id"], {champ: valeur})
    assert r["type"] == "create_entry"
    attendu = {"option": option, "puissance": puissance, "couleur_tempo": None, "pointe_ejp": None, "heures_creuses": None, "heures_creuses_hiver": None}
    attendu[champ] = valeur
    assert r["data"] == attendu


async def test_pas_de_prix_actuel_ejp_sans_entite(hass, aioclient_mock, ejp_json):
    """Sans entité, les jours de pointe sont inconnus : pas de prix deviné, et l'ancien capteur est retiré."""
    aioclient_mock.get("https://raphaelh.github.io/tarif-kwh/ejp.json", json=ejp_json)
    entry = MockConfigEntry(domain=DOMAIN, title="Tarif kWh", unique_id=DOMAIN, data={"option": "ejp", "puissance": "9"})
    entry.add_to_hass(hass)
    reg = er.async_get(hass)
    reg.async_get_or_create("sensor", DOMAIN, f"{entry.entry_id}_prix_actuel", config_entry=entry)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    assert reg.async_get_entity_id("sensor", DOMAIN, f"{entry.entry_id}_prix_actuel") is None
    p9 = ejp_json["actuelle"]["puissances"]["9"]["prix_ttc"]
    assert float(_etat(hass, entry, "prix_normal").state) == p9["normal"]
    assert float(_etat(hass, entry, "prix_pointe").state) == p9["pointe"]


async def test_prix_actuel_ejp_avec_entite(hass, aioclient_mock, ejp_json, freezer):
    await hass.config.async_set_time_zone("Europe/Paris")
    freezer.move_to("2026-11-23 11:00:00+00:00")  # 12h00 à Paris
    aioclient_mock.get("https://raphaelh.github.io/tarif-kwh/ejp.json", json=ejp_json)
    # Avec entité : pointe de 7h à 1h les jours de pointe.
    hass.states.async_set("binary_sensor.ejp_pointe", "on")
    avec = _ejp_avec_entite()
    await _installer(hass, avec)
    p12 = ejp_json["actuelle"]["puissances"]["12"]["prix_ttc"]
    assert float(_etat(hass, avec, "prix_actuel").state) == p12["pointe"]

    hass.states.async_set("binary_sensor.ejp_pointe", "off")
    await hass.async_block_till_done()
    assert float(_etat(hass, avec, "prix_actuel").state) == p12["normal"]

    # Entité indisponible : l'indicateur ne change pas dans la journée, on garde le dernier.
    hass.states.async_set("binary_sensor.ejp_pointe", "unavailable")
    await hass.async_block_till_done()
    assert float(_etat(hass, avec, "prix_actuel").state) == p12["normal"]


async def test_statistiques_long_terme_prix_actuel_seulement(hass, aioclient_mock, ejp_json):
    aioclient_mock.get("https://raphaelh.github.io/tarif-kwh/ejp.json", json=ejp_json)
    hass.states.async_set("binary_sensor.ejp_pointe", "off")
    entry = _ejp_avec_entite()
    await _installer(hass, entry)
    assert _etat(hass, entry, "prix_actuel").attributes.get("state_class") == "measurement"
    # Les prix par période ne changent qu'aux révisions : pas de statistiques.
    assert "state_class" not in _etat(hass, entry, "prix_normal").attributes


def _ejp_avec_entite(**extra):
    return MockConfigEntry(
        domain=DOMAIN, title="Tarif kWh", unique_id=DOMAIN,
        data={"option": "ejp", "puissance": "12", "pointe_ejp": "binary_sensor.ejp_pointe", **extra},
    )


async def test_ejp_tranche_0h_1h_suit_la_veille(hass, aioclient_mock, ejp_json, freezer):
    """0h-1h appartient au jour de pointe de la veille, même si l'entité a basculé à minuit."""
    await hass.config.async_set_time_zone("Europe/Paris")
    aioclient_mock.get("https://raphaelh.github.io/tarif-kwh/ejp.json", json=ejp_json)
    p = ejp_json["actuelle"]["puissances"]["12"]["prix_ttc"]
    freezer.move_to("2026-11-23 22:30:00+00:00")  # 23h30 à Paris
    hass.states.async_set("binary_sensor.ejp_pointe", "on")
    entry = _ejp_avec_entite()
    await _installer(hass, entry)
    assert float(_etat(hass, entry, "prix_actuel").state) == p["pointe"]

    # Minuit passé : l'entité indique le nouveau jour (normal), mais 0h30 reste en pointe.
    freezer.move_to("2026-11-23 23:30:00+00:00")  # 0h30 le 24
    hass.states.async_set("binary_sensor.ejp_pointe", "off")
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    assert float(_etat(hass, entry, "prix_actuel").state) == p["pointe"]

    freezer.move_to("2026-11-24 00:30:00+00:00")  # 1h30 : normal
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    assert float(_etat(hass, entry, "prix_actuel").state) == p["normal"]


async def test_ejp_0h_1h_apres_redemarrage(hass, aioclient_mock, ejp_json, freezer):
    """Un redémarrage à 0h30 retrouve la veille grâce à la valeur restaurée ; sans elle : inconnu."""
    await hass.config.async_set_time_zone("Europe/Paris")
    aioclient_mock.get("https://raphaelh.github.io/tarif-kwh/ejp.json", json=ejp_json)
    p = ejp_json["actuelle"]["puissances"]["12"]["prix_ttc"]
    freezer.move_to("2026-11-23 23:30:00+00:00")  # 0h30 le 24
    hass.states.async_set("binary_sensor.ejp_pointe", "off")
    entry = _ejp_avec_entite()
    entry.add_to_hass(hass)
    reg = er.async_get(hass)
    reg.async_get_or_create(
        "sensor", DOMAIN, f"{entry.entry_id}_prix_actuel", suggested_object_id="ejp_prix_actuel",
        config_entry=entry,
    )
    mock_restore_cache_with_extra_data(
        hass,
        [(State("sensor.ejp_prix_actuel", "0.1"), {"date": "2026-11-23", "pointe": True})],
    )
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    assert float(_etat(hass, entry, "prix_actuel").state) == p["pointe"]


async def test_ejp_0h_1h_sans_observation_inconnu(hass, aioclient_mock, ejp_json, freezer):
    await hass.config.async_set_time_zone("Europe/Paris")
    aioclient_mock.get("https://raphaelh.github.io/tarif-kwh/ejp.json", json=ejp_json)
    freezer.move_to("2026-11-23 23:30:00+00:00")  # 0h30 le 24, rien d'observé la veille
    hass.states.async_set("binary_sensor.ejp_pointe", "on")
    entry = _ejp_avec_entite()
    await _installer(hass, entry)
    assert _etat(hass, entry, "prix_actuel").state == "unknown"


@pytest.mark.parametrize(
    ("maintenant", "indicateur", "attendu"),
    [
        # De 1h à 7h, toujours le prix normal ; ensuite, il dépend du jour.
        ("2026-11-24T00:59:00+01:00", "unavailable", None),
        ("2026-11-24T01:00:00+01:00", "unavailable", "normal"),
        ("2026-11-24T06:59:00+01:00", "unavailable", "normal"),
        ("2026-11-24T07:00:00+01:00", "unavailable", None),
        # Aucun jour de pointe du 1er avril au 31 octobre ; celui du 31 mars court jusqu'à 1h.
        ("2027-03-31T12:00:00+02:00", "unavailable", None),
        ("2027-04-01T00:30:00+02:00", "unavailable", None),
        ("2027-04-01T12:00:00+02:00", "unavailable", "normal"),
        ("2027-10-31T12:00:00+01:00", "unavailable", "normal"),
        ("2027-11-01T00:30:00+01:00", "unavailable", "normal"),
        ("2027-11-01T07:00:00+01:00", "unavailable", None),
        # Hors saison, le calendrier officiel prime sur l'entité.
        ("2027-07-01T12:00:00+02:00", "on", "normal"),
    ],
)
async def test_ejp_prix_normal_certain(
    hass, aioclient_mock, ejp_json, freezer, maintenant, indicateur, attendu
):
    await hass.config.async_set_time_zone("Europe/Paris")
    freezer.move_to(maintenant)
    aioclient_mock.get("https://raphaelh.github.io/tarif-kwh/ejp.json", json=ejp_json)
    hass.states.async_set("binary_sensor.ejp_pointe", indicateur)
    entry = _ejp_avec_entite()
    await _installer(hass, entry)
    etat = _etat(hass, entry, "prix_actuel").state
    if attendu is None:
        assert etat == "unknown"
    else:
        assert float(etat) == ejp_json["actuelle"]["puissances"]["12"]["prix_ttc"][attendu]


async def test_ejp_pointe_du_31_mars_jusqu_a_1h(hass, aioclient_mock, ejp_json, freezer):
    """Le dernier jour de pointe possible déborde sur le 1er avril, hors saison."""
    await hass.config.async_set_time_zone("Europe/Paris")
    aioclient_mock.get("https://raphaelh.github.io/tarif-kwh/ejp.json", json=ejp_json)
    prix = ejp_json["actuelle"]["puissances"]["12"]["prix_ttc"]
    freezer.move_to("2027-03-31T23:59:00+02:00")
    hass.states.async_set("binary_sensor.ejp_pointe", "on")
    entry = _ejp_avec_entite()
    await _installer(hass, entry)
    assert float(_etat(hass, entry, "prix_actuel").state) == prix["pointe"]

    for heure, attendu in (("00:00", "pointe"), ("00:59", "pointe"), ("01:00", "normal"), ("12:00", "normal")):
        freezer.move_to(f"2027-04-01T{heure}:00+02:00")
        async_fire_time_changed(hass)
        await hass.async_block_till_done()
        assert float(_etat(hass, entry, "prix_actuel").state) == prix[attendu], heure


async def test_ejp_0h_1h_relit_la_veille_dans_l_historique(recorder_mock, hass, aioclient_mock, ejp_json, freezer):
    """Installation ou redémarrage à 0h30, sans valeur retenue : la veille vient de l'historique."""
    await hass.config.async_set_time_zone("Europe/Paris")
    aioclient_mock.get("https://raphaelh.github.io/tarif-kwh/ejp.json", json=ejp_json)
    p = ejp_json["actuelle"]["puissances"]["12"]["prix_ttc"]
    freezer.move_to("2026-11-23 10:00:00+00:00")  # 11h Paris, le 23 : jour de pointe
    hass.states.async_set("binary_sensor.ejp_pointe", "on")
    await async_wait_recording_done(hass)
    freezer.move_to("2026-11-23 22:50:00+00:00")  # 23h50 : l'entité devient indisponible
    hass.states.async_set("binary_sensor.ejp_pointe", "unavailable")
    await async_wait_recording_done(hass)
    freezer.move_to("2026-11-23 23:30:00+00:00")  # 0h30 le 24 : nouveau jour normal
    hass.states.async_set("binary_sensor.ejp_pointe", "off")
    await async_wait_recording_done(hass)

    entry = _ejp_avec_entite()
    await _installer(hass, entry)
    assert float(_etat(hass, entry, "prix_actuel").state) == p["pointe"]


async def test_ejp_ignore_l_historique_d_avant_la_veille(recorder_mock, hass, aioclient_mock, ejp_json, freezer):
    """À 0h30 le 24, un état enregistré le 22 ne dit rien du 23."""
    await hass.config.async_set_time_zone("Europe/Paris")
    aioclient_mock.get("https://raphaelh.github.io/tarif-kwh/ejp.json", json=ejp_json)
    freezer.move_to("2026-11-22 10:00:00+00:00")
    hass.states.async_set("binary_sensor.ejp_pointe", "on")
    await async_wait_recording_done(hass)
    freezer.move_to("2026-11-23 23:30:00+00:00")  # 0h30 le 24
    hass.states.async_set("binary_sensor.ejp_pointe", "off")
    await async_wait_recording_done(hass)

    entry = _ejp_avec_entite()
    await _installer(hass, entry)
    assert _etat(hass, entry, "prix_actuel").state == "unknown"


async def test_ejp_relit_une_bascule_de_minuit(recorder_mock, hass, aioclient_mock, ejp_json, freezer):
    """L'entité bascule juste après minuit et ne change plus : l'historique est lu depuis minuit."""
    await hass.config.async_set_time_zone("Europe/Paris")
    aioclient_mock.get("https://raphaelh.github.io/tarif-kwh/ejp.json", json=ejp_json)
    p = ejp_json["actuelle"]["puissances"]["12"]["prix_ttc"]
    freezer.move_to("2026-11-22 23:00:01+00:00")  # 0h00m01 le 23
    hass.states.async_set("binary_sensor.ejp_pointe", "on")
    await async_wait_recording_done(hass)
    freezer.move_to("2026-11-23 23:30:00+00:00")  # 0h30 le 24
    hass.states.async_set("binary_sensor.ejp_pointe", "off")
    await async_wait_recording_done(hass)

    entry = _ejp_avec_entite()
    await _installer(hass, entry)
    assert float(_etat(hass, entry, "prix_actuel").state) == p["pointe"]


CALENDRIER = "calendar.rte_tempo_calendrier"


def _enregistrer_calendrier(hass, integration="rtetempo", nom="rte_tempo_calendrier", **extra):
    return er.async_get(hass).async_get_or_create(
        "calendar", integration, f"{integration}_{nom}", suggested_object_id=nom, **extra
    ).entity_id


@pytest.fixture
def calendrier(hass):
    """Calendrier de RTE Tempo simulé : couleurs par date de début, modifiables par le test."""
    couleurs: dict[str, str] = {}
    emojis = {"Bleu": "🔵", "Blanc": "⚪", "Rouge": "🔴"}

    async def get_events(call):
        evenements = [
            {"start": debut, "end": debut, "summary": emojis[c], "description": f"Jour Tempo {c}"}
            for debut, c in couleurs.items()
        ]
        return {CALENDRIER: {"events": evenements}}

    hass.services.async_register("calendar", "get_events", get_events, supports_response=SupportsResponse.ONLY)
    _enregistrer_calendrier(hass)
    hass.states.async_set(CALENDRIER, "on")
    return couleurs


async def _a(hass, freezer, instant):
    freezer.move_to(instant)
    async_fire_time_changed(hass)
    await hass.async_block_till_done()


async def test_calendrier_tempo_change_de_couleur_a_6h_pile(hass, aioclient_mock, tempo_json, freezer, calendrier):
    """La couleur du lendemain, lue la veille, s'applique dès 6h, même si le calendrier est alors en panne."""
    await hass.config.async_set_time_zone("Europe/Paris")
    aioclient_mock.get(URL, json=tempo_json)
    p6 = tempo_json["actuelle"]["puissances"]["6"]["prix_ttc"]
    calendrier.update({"2026-11-23T06:00:00+01:00": "Bleu", "2026-11-24T06:00:00+01:00": "Rouge"})
    freezer.move_to("2026-11-23 11:00:00+00:00")  # 12h Paris
    entry = _entree(couleur_tempo=CALENDRIER)
    await _installer(hass, entry)
    assert float(_etat(hass, entry, "prix_actuel").state) == p6["bleu_hp"]

    hass.states.async_set(CALENDRIER, "unavailable")
    await _a(hass, freezer, "2026-11-24 04:59:00+00:00")  # 5h59
    assert float(_etat(hass, entry, "prix_actuel").state) == p6["bleu_hc"]
    await _a(hass, freezer, "2026-11-24 05:00:00+00:00")  # 6h00
    assert float(_etat(hass, entry, "prix_actuel").state) == p6["rouge_hp"]


AUTRES_FUSEAUX = pytest.mark.parametrize("fuseau", ["UTC", "America/Los_Angeles", "Asia/Kolkata"])


@AUTRES_FUSEAUX
async def test_autre_fuseau_ejp(hass, aioclient_mock, ejp_json, freezer, fuseau):
    """Les périodes suivent l'heure de Paris, quel que soit le fuseau de Home Assistant."""
    await hass.config.async_set_time_zone(fuseau)
    aioclient_mock.get("https://raphaelh.github.io/tarif-kwh/ejp.json", json=ejp_json)
    hass.states.async_set("binary_sensor.ejp_pointe", "on")
    freezer.move_to("2026-11-24T06:59:00+01:00")
    entry = _ejp_avec_entite()
    await _installer(hass, entry)
    for instant, periode in (
        ("2026-11-24T06:59:00+01:00", "normal"),
        ("2026-11-24T07:00:00+01:00", "pointe"),
        ("2026-11-25T00:59:00+01:00", "pointe"),
        ("2026-11-25T01:00:00+01:00", "normal"),
    ):
        await _a(hass, freezer, instant)
        assert _etat(hass, entry, "prix_actuel").attributes["periode"] == periode, instant


@AUTRES_FUSEAUX
async def test_autre_fuseau_hphc(hass, aioclient_mock, hphc_json, freezer, fuseau):
    await hass.config.async_set_time_zone(fuseau)
    aioclient_mock.get("https://raphaelh.github.io/tarif-kwh/hphc.json", json=hphc_json)
    freezer.move_to("2026-11-24T21:59:00+01:00")
    entry = MockConfigEntry(
        domain=DOMAIN, title="Tarif kWh", unique_id=DOMAIN,
        data={"option": "hphc", "puissance": "6", "heures_creuses": "22:00-06:00"},
    )
    await _installer(hass, entry)
    for instant, periode in (
        ("2026-11-24T21:59:00+01:00", "hp"),
        ("2026-11-24T22:00:00+01:00", "hc"),
        ("2026-11-25T05:59:00+01:00", "hc"),
        ("2026-11-25T06:00:00+01:00", "hp"),
    ):
        await _a(hass, freezer, instant)
        assert _etat(hass, entry, "prix_actuel").attributes["periode"] == periode, instant


@AUTRES_FUSEAUX
async def test_autre_fuseau_tempo(hass, aioclient_mock, tempo_json, freezer, calendrier, fuseau):
    await hass.config.async_set_time_zone(fuseau)
    aioclient_mock.get(URL, json=tempo_json)
    calendrier.update({"2026-11-23T06:00:00+01:00": "Bleu", "2026-11-24T06:00:00+01:00": "Rouge"})
    freezer.move_to("2026-11-24T05:59:00+01:00")
    entry = _entree(couleur_tempo=CALENDRIER)
    await _installer(hass, entry)
    assert _etat(hass, entry, "prix_actuel").attributes["periode"] == "bleu_hc"
    await _a(hass, freezer, "2026-11-24T06:00:00+01:00")
    assert _etat(hass, entry, "prix_actuel").attributes["periode"] == "rouge_hp"


@AUTRES_FUSEAUX
async def test_autre_fuseau_nouvelle_grille_a_minuit(hass, aioclient_mock, tempo_json, freezer, fuseau):
    """La nouvelle grille s'applique à minuit à Paris, sans attendre minuit dans Home Assistant."""
    await hass.config.async_set_time_zone(fuseau)
    prochaine = copy.deepcopy(tempo_json["actuelle"])
    prochaine["date_effet"] = "2027-02-01"
    prochaine["puissances"]["6"]["prix_ttc"]["bleu_hc"] = 0.1234
    aioclient_mock.get(URL, json={**tempo_json, "prochaine": prochaine})
    freezer.move_to("2027-01-31T23:59:00+01:00")
    entry = _entree()
    await _installer(hass, entry)
    ancien = tempo_json["actuelle"]["puissances"]["6"]["prix_ttc"]["bleu_hc"]
    assert float(_etat(hass, entry, "prix_bleu_hc").state) == ancien
    await _a(hass, freezer, "2027-02-01T00:00:01+01:00")
    assert float(_etat(hass, entry, "prix_bleu_hc").state) == 0.1234


async def test_calendrier_tempo_changement_d_heure(hass, aioclient_mock, tempo_json, freezer, calendrier):
    """RTE Tempo fait débuter le 28 mars 2027 à 7h : la bascule reste à 6h."""
    await hass.config.async_set_time_zone("Europe/Paris")
    aioclient_mock.get(URL, json=tempo_json)
    calendrier.update({"2027-03-27T06:00:00+01:00": "Rouge", "2027-03-28T07:00:00+02:00": "Bleu"})
    freezer.move_to("2027-03-28 03:59:00+00:00")  # 5h59 Paris (heure d'été)
    entry = _entree(couleur_tempo=CALENDRIER)
    await _installer(hass, entry)
    assert _etat(hass, entry, "prix_actuel").attributes["periode"] == "rouge_hc"
    await _a(hass, freezer, "2027-03-28 04:00:00+00:00")  # 6h00
    assert _etat(hass, entry, "prix_actuel").attributes["periode"] == "bleu_hp"


async def test_calendrier_tempo_couleur_manquante_puis_publiee(
    hass, aioclient_mock, tempo_json, freezer, calendrier
):
    """Couleur du jour absente : inconnu, puis relue chaque minute jusqu'à sa publication."""
    await hass.config.async_set_time_zone("Europe/Paris")
    aioclient_mock.get(URL, json=tempo_json)
    calendrier["2026-11-23T06:00:00+01:00"] = "Bleu"
    freezer.move_to("2026-11-24 05:10:00+00:00")  # 6h10 le 24
    entry = _entree(couleur_tempo=CALENDRIER)
    await _installer(hass, entry)
    assert _etat(hass, entry, "prix_actuel").state == "unknown"

    calendrier["2026-11-24T06:00:00+01:00"] = "Blanc"
    await _a(hass, freezer, "2026-11-24 05:11:00+00:00")
    assert _etat(hass, entry, "prix_actuel").attributes["periode"] == "blanc_hp"


async def test_calendrier_tempo_espace_les_essais(hass, aioclient_mock, tempo_json, freezer, calendrier):
    """Calendrier sans couleur (clé d'API expirée par exemple) : chaque minute, puis toutes les 10 minutes."""
    await hass.config.async_set_time_zone("Europe/Paris")
    aioclient_mock.get(URL, json=tempo_json)
    debut = datetime(2026, 11, 24, 11, 0, tzinfo=UTC)  # 12h Paris
    freezer.move_to(debut)
    entry = _entree(couleur_tempo=CALENDRIER)
    await _installer(hass, entry)
    lectures = async_capture_events(hass, "call_service")
    lues = []
    for minute in range(1, 61):
        lectures.clear()
        await _a(hass, freezer, debut + timedelta(minutes=minute))
        if lectures:
            lues.append(minute)
    assert lues == [*range(1, 11), 20, 30, 40, 50, 60]

    # Couleur enfin publiée : retour à une lecture par heure.
    calendrier["2026-11-24T06:00:00+01:00"] = "Rouge"
    await _a(hass, freezer, debut + timedelta(minutes=70))
    assert _etat(hass, entry, "prix_actuel").attributes["periode"] == "rouge_hp"
    lectures.clear()
    await _a(hass, freezer, debut + timedelta(minutes=80))
    assert not lectures
    await _a(hass, freezer, debut + timedelta(minutes=120))
    assert len(lectures) == 1


async def test_calendrier_tempo_couleur_corrigee(hass, aioclient_mock, tempo_json, freezer, calendrier):
    """La couleur du lendemain peut être corrigée : elle est relue toutes les heures."""
    await hass.config.async_set_time_zone("Europe/Paris")
    aioclient_mock.get(URL, json=tempo_json)
    calendrier.update({"2026-11-23T06:00:00+01:00": "Bleu", "2026-11-24T06:00:00+01:00": "Blanc"})
    freezer.move_to("2026-11-23 08:30:00+00:00")  # 9h30 Paris
    entry = _entree(couleur_tempo=CALENDRIER)
    await _installer(hass, entry)

    calendrier["2026-11-24T06:00:00+01:00"] = "Rouge"
    await _a(hass, freezer, "2026-11-23 11:00:00+00:00")  # 12h : relecture
    hass.states.async_set(CALENDRIER, "unavailable")
    await _a(hass, freezer, "2026-11-24 05:00:00+00:00")
    assert _etat(hass, entry, "prix_actuel").attributes["periode"] == "rouge_hp"


@pytest.mark.parametrize(
    ("memoire", "periode"),
    [
        ({"couleurs": {"2026-11-23": "bleu", "2026-11-24": "rouge"}}, "rouge_hp"),
        ({"couleurs": {"2026-11-24": "violet"}}, None),
        ({"couleurs": {"2026-11-22": "rouge"}}, None),
        ({"couleurs": "illisible"}, None),
        ({"date": "2026-11-24", "valeur": "rouge"}, None),  # mémoire d'une autre entité, avant le calendrier
    ],
)
async def test_calendrier_tempo_apres_redemarrage(hass, aioclient_mock, tempo_json, freezer, memoire, periode):
    """Calendrier pas encore chargé au démarrage : les couleurs datées mémorisées servent."""
    await hass.config.async_set_time_zone("Europe/Paris")
    aioclient_mock.get(URL, json=tempo_json)
    freezer.move_to("2026-11-24 11:00:00+00:00")  # 12h le 24
    entry = _entree(couleur_tempo=CALENDRIER)
    entry.add_to_hass(hass)
    er.async_get(hass).async_get_or_create(
        "sensor", DOMAIN, f"{entry.entry_id}_prix_actuel", suggested_object_id="tempo_prix_actuel",
        config_entry=entry,
    )
    mock_restore_cache_with_extra_data(hass, [(State("sensor.tempo_prix_actuel", "0.1"), memoire)])
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    assert _etat(hass, entry, "prix_actuel").attributes["periode"] == periode


async def test_calendrier_tempo_pret_apres_nous(hass, aioclient_mock, tempo_json, freezer, calendrier):
    """RTE Tempo ajoute son calendrier après le démarrage : il est lu dès son apparition."""
    await hass.config.async_set_time_zone("Europe/Paris")
    aioclient_mock.get(URL, json=tempo_json)
    calendrier["2026-11-24T06:00:00+01:00"] = "Rouge"
    hass.states.async_remove(CALENDRIER)
    freezer.move_to("2026-11-24 11:00:00+00:00")
    entry = _entree(couleur_tempo=CALENDRIER)
    await _installer(hass, entry)
    assert _etat(hass, entry, "prix_actuel").state == "unknown"
    hass.states.async_set(CALENDRIER, "on")
    await hass.async_block_till_done()
    assert _etat(hass, entry, "prix_actuel").attributes["periode"] == "rouge_hp"


async def test_calendrier_tempo_lecture_en_erreur(hass, aioclient_mock, tempo_json, freezer):
    """Une erreur du calendrier n'empêche pas le démarrage : inconnu."""
    await hass.config.async_set_time_zone("Europe/Paris")
    aioclient_mock.get(URL, json=tempo_json)

    async def en_panne(call):
        raise HomeAssistantError("panne")

    hass.services.async_register("calendar", "get_events", en_panne, supports_response=SupportsResponse.ONLY)
    _enregistrer_calendrier(hass)
    hass.states.async_set(CALENDRIER, "on")
    freezer.move_to("2026-11-24 11:00:00+00:00")
    entry = _entree(couleur_tempo=CALENDRIER)
    await _installer(hass, entry)
    assert _etat(hass, entry, "prix_actuel").state == "unknown"


async def test_detection_du_calendrier_rte_tempo(hass):
    assert calendrier_rte_tempo(hass) is None
    _enregistrer_calendrier(hass, "google", "agenda")
    er.async_get(hass).async_get_or_create("sensor", "rtetempo", "couleur")
    _enregistrer_calendrier(hass, nom="inactif", disabled_by=er.RegistryEntryDisabler.USER)
    assert calendrier_rte_tempo(hass) is None
    _enregistrer_calendrier(hass)
    assert calendrier_rte_tempo(hass) == CALENDRIER
    # Le réglage enregistré prime s'il convient, sinon le premier calendrier de RTE Tempo.
    second = _enregistrer_calendrier(hass, nom="second")
    assert calendrier_rte_tempo(hass, second) == second
    for autre in ("calendar.agenda", "calendar.inactif", "calendar.disparu", "sensor.rte_tempo_couleur_actuelle"):
        assert calendrier_rte_tempo(hass, autre) == CALENDRIER
    er.async_get(hass).async_remove(second)
    er.async_get(hass).async_update_entity(CALENDRIER, new_entity_id="calendar.renomme")
    assert calendrier_rte_tempo(hass) == "calendar.renomme"


async def _ecran_tempo(hass):
    r = await hass.config_entries.flow.async_init(DOMAIN, context={"source": "user"})
    return await hass.config_entries.flow.async_configure(r["flow_id"], {"option": "tempo", "puissance": "6"})


async def test_config_flow_tempo_preselectionne_le_calendrier(hass):
    _enregistrer_calendrier(hass)
    _enregistrer_calendrier(hass, "google", "agenda")
    r = await _ecran_tempo(hass)
    assert r["step_id"] == "tempo"
    ((cle, selecteur),) = r["data_schema"].schema.items()
    assert cle == "couleur_tempo" and cle.description == {"suggested_value": CALENDRIER}
    assert selecteur.config["integration"] == "rtetempo" and selecteur.config["domain"] == ["calendar"]

    with pytest.raises(InvalidData):
        await hass.config_entries.flow.async_configure(r["flow_id"], {"couleur_tempo": "sensor.couleur"})
    r = await hass.config_entries.flow.async_configure(r["flow_id"], {"couleur_tempo": "calendar.agenda"})
    assert r["errors"] == {"couleur_tempo": "calendrier_invalide"}
    r = await hass.config_entries.flow.async_configure(r["flow_id"], {"couleur_tempo": CALENDRIER})
    assert r["type"] == "create_entry"
    assert r["data"]["couleur_tempo"] == CALENDRIER


async def test_config_flow_tempo_sans_rte_tempo(hass):
    r = await _ecran_tempo(hass)
    assert r["type"] == "form" and r["step_id"] == "tempo_absent"
    assert not r["data_schema"].schema
    assert r["description_placeholders"] == {"url": "https://github.com/hekmon/rtetempo"}
    r = await hass.config_entries.flow.async_configure(r["flow_id"], {})
    assert r["type"] == "create_entry"
    assert r["data"]["couleur_tempo"] is None


async def test_options_tempo_remplacer_puis_vider(hass, aioclient_mock, tempo_json):
    """Un ancien capteur est remplacé par le calendrier dans le formulaire ; le champ peut être vidé."""
    aioclient_mock.get(URL, json=tempo_json)
    _enregistrer_calendrier(hass)
    entry = _entree(couleur_tempo="sensor.couleur_tempo")
    await _installer(hass, entry)
    r = await hass.config_entries.options.async_init(entry.entry_id)
    r = await hass.config_entries.options.async_configure(r["flow_id"], {"option": "tempo", "puissance": "6"})
    assert next(iter(r["data_schema"].schema)).description == {"suggested_value": CALENDRIER}
    r = await hass.config_entries.options.async_configure(r["flow_id"], {})
    assert r["type"] == "create_entry"
    assert r["data"]["couleur_tempo"] is None
    await hass.async_block_till_done()
    reg = er.async_get(hass)
    assert reg.async_get_entity_id("sensor", DOMAIN, f"{entry.entry_id}_prix_actuel") is None


async def test_options_tempo_sans_rte_tempo_garde_prix_actuel(hass, aioclient_mock, tempo_json):
    """Changer la puissance pendant que RTE Tempo manque ne supprime pas « Prix actuel »."""
    aioclient_mock.get(URL, json=tempo_json)
    entry = _entree(couleur_tempo=CALENDRIER)
    await _installer(hass, entry)
    r = await hass.config_entries.options.async_init(entry.entry_id)
    r = await hass.config_entries.options.async_configure(r["flow_id"], {"option": "tempo", "puissance": "9"})
    assert r["step_id"] == "tempo_absent"
    r = await hass.config_entries.options.async_configure(r["flow_id"], {})
    assert r["data"]["couleur_tempo"] == CALENDRIER
    await hass.async_block_till_done()
    assert _etat(hass, entry, "prix_actuel").state == "unknown"


async def test_ancien_capteur_tempo_remplace_par_le_calendrier(
    hass, aioclient_mock, tempo_json, freezer, calendrier
):
    """Réglage d'avant : la couleur vient du calendrier, pas du capteur, sans rien ressaisir."""
    await hass.config.async_set_time_zone("Europe/Paris")
    aioclient_mock.get(URL, json=tempo_json)
    freezer.move_to("2026-11-24 11:00:00+00:00")
    calendrier["2026-11-24T06:00:00+01:00"] = "Rouge"
    hass.states.async_set("sensor.couleur_tempo", "Bleu")
    entry = _entree(couleur_tempo="sensor.couleur_tempo")
    await _installer(hass, entry)
    assert _etat(hass, entry, "prix_actuel").attributes["periode"] == "rouge_hp"


async def test_ancien_capteur_tempo_sans_rte_tempo_puis_installe(
    hass, aioclient_mock, tempo_json, freezer, calendrier
):
    """Sans calendrier : inconnu, mais l'entité reste ; RTE Tempo installé ensuite est trouvé sans redémarrer."""
    await hass.config.async_set_time_zone("Europe/Paris")
    aioclient_mock.get(URL, json=tempo_json)
    freezer.move_to("2026-11-24 11:00:00+00:00")
    calendrier["2026-11-24T06:00:00+01:00"] = "Rouge"
    er.async_get(hass).async_remove(CALENDRIER)
    hass.states.async_set("sensor.couleur_tempo", "Bleu")
    entry = _entree(couleur_tempo="sensor.couleur_tempo")
    await _installer(hass, entry)
    assert _etat(hass, entry, "prix_actuel").state == "unknown"

    hass.states.async_remove(CALENDRIER)
    _enregistrer_calendrier(hass)
    hass.states.async_set(CALENDRIER, "on")
    await _a(hass, freezer, "2026-11-24 11:01:00+00:00")
    assert _etat(hass, entry, "prix_actuel").attributes["periode"] == "rouge_hp"


async def test_changer_la_puissance_garde_les_identifiants(hass, aioclient_mock, tempo_json):
    """La puissance se règle dans « Configurer » ; les entités gardent leur identifiant, sans kVA."""
    aioclient_mock.get(URL, json=tempo_json)
    entry = _entree()
    await _installer(hass, entry)
    reg = er.async_get(hass)
    ids = {e.entity_id for e in er.async_entries_for_config_entry(reg, entry.entry_id)}
    assert ids and not any("kva" in i or "_6_" in i for i in ids)
    avant = _etat(hass, entry, "abonnement")
    assert avant.attributes["puissance_kva"] == "6"

    r = await hass.config_entries.options.async_init(entry.entry_id)
    r = await hass.config_entries.options.async_configure(r["flow_id"], {"option": "tempo", "puissance": "18"})
    r = await hass.config_entries.options.async_configure(r["flow_id"], {})
    assert r["type"] == "create_entry"
    await hass.async_block_till_done()

    assert {e.entity_id for e in er.async_entries_for_config_entry(reg, entry.entry_id)} == ids
    apres = _etat(hass, entry, "abonnement")
    assert apres.entity_id == avant.entity_id
    assert apres.attributes["puissance_kva"] == "18"
    assert float(apres.state) == tempo_json["actuelle"]["puissances"]["18"]["abonnement_ttc"]


async def test_options_puissance_invalide_pour_l_option(hass, aioclient_mock, ejp_json):
    aioclient_mock.get("https://raphaelh.github.io/tarif-kwh/ejp.json", json=ejp_json)
    entry = MockConfigEntry(domain=DOMAIN, title="Tarif kWh", unique_id=DOMAIN, data={"option": "ejp", "puissance": "9"})
    await _installer(hass, entry)
    r = await hass.config_entries.options.async_init(entry.entry_id)
    r = await hass.config_entries.options.async_configure(r["flow_id"], {"option": "ejp", "puissance": "6"})
    assert r["errors"] == {"puissance": "puissance_invalide"}


async def test_changer_d_option_garde_prix_actuel_et_retire_l_ancien(hass, aioclient_mock, tempo_json, hphc_json):
    """Tempo -> HP/HC : « Prix actuel » garde son identifiant, les capteurs Tempo disparaissent."""
    aioclient_mock.get(URL, json=tempo_json)
    aioclient_mock.get("https://raphaelh.github.io/tarif-kwh/hphc.json", json=hphc_json)
    entry = _entree(couleur_tempo="sensor.couleur_tempo")
    hass.states.async_set("sensor.couleur_tempo", "bleu")
    await _installer(hass, entry)
    reg = er.async_get(hass)
    prix_actuel_id = _etat(hass, entry, "prix_actuel").entity_id
    assert reg.async_get_entity_id("sensor", DOMAIN, f"{entry.entry_id}_prix_bleu_hc")

    r = await hass.config_entries.options.async_init(entry.entry_id)
    r = await hass.config_entries.options.async_configure(r["flow_id"], {"option": "hphc", "puissance": "9"})
    r = await hass.config_entries.options.async_configure(r["flow_id"], {"next_step_id": "hphc_annee"})
    r = await hass.config_entries.options.async_configure(
        r["flow_id"], {"debut_1": "22:00:00", "fin_1": "06:00:00"}
    )
    assert r["type"] == "create_entry"
    # La couleur Tempo, inutile en HP/HC, est effacée.
    assert r["data"]["couleur_tempo"] is None
    await hass.async_block_till_done()

    assert reg.async_get_entity_id("sensor", DOMAIN, f"{entry.entry_id}_prix_bleu_hc") is None
    assert reg.async_get_entity_id("sensor", DOMAIN, f"{entry.entry_id}_prix_hp")
    assert reg.async_get_entity_id("sensor", DOMAIN, f"{entry.entry_id}_prix_actuel") == prix_actuel_id
    assert hass.states.get(prix_actuel_id).attributes["periode"] in ("hp", "hc")


async def test_diagnostics(hass, aioclient_mock, tempo_json):
    from custom_components.tarif_kwh.diagnostics import async_get_config_entry_diagnostics

    aioclient_mock.get(URL, json=tempo_json, headers={"ETag": '"v1"'})
    entry = _entree(couleur_tempo="sensor.couleur_tempo")
    await _installer(hass, entry)
    diag = await async_get_config_entry_diagnostics(hass, entry)
    assert diag["reglages"]["couleur_tempo"] == "sensor.couleur_tempo"
    assert diag["lecture"].pop("grille_lue_le")
    assert diag["lecture"] == {"url": URL, "derniere_reussie": True, "derniere_erreur": None, "confirmee_le": entry.runtime_data.etat["derniere_verification"],
        "etag": '"v1"'}
    assert diag["donnees"]["actuelle"]["date_effet"] == tempo_json["actuelle"]["date_effet"]
    assert "18" in diag["donnees"]["actuelle"]["puissances"]
    assert diag["donnees"]["prochaine"] is None
    assert diag["source"]["publication"] == "ok"
    assert diag["source"]["derniere_verification"]


@pytest.mark.parametrize(
    ("reponse", "erreur"),
    [({"exc": ClientError("coupé")}, "coupé"), ({"json": {"schema_version": 2}}, "schema_version 2 non pris en charge")],
)
async def test_diagnostics_lecture_en_echec_malgre_le_cache(
    hass, aioclient_mock, tempo_json, reponse, erreur, freezer
):
    """Le cache prend le relais, mais les diagnostics montrent l'échec et la date de la dernière lecture réussie."""
    from custom_components.tarif_kwh.diagnostics import async_get_config_entry_diagnostics

    freezer.move_to("2026-11-24 10:00:00+00:00")
    aioclient_mock.get(URL, json=tempo_json)
    entry = _entree()
    await _installer(hass, entry)

    aioclient_mock.clear_requests()
    aioclient_mock.get(URL, **reponse)
    freezer.move_to("2026-11-25 10:00:00+00:00")
    await entry.runtime_data.async_refresh()
    lecture = (await async_get_config_entry_diagnostics(hass, entry))["lecture"]
    assert lecture["derniere_reussie"] is False
    assert lecture["derniere_erreur"] == erreur
    assert lecture["grille_lue_le"] == "2026-11-24T10:00:00+00:00"

    aioclient_mock.clear_requests()
    aioclient_mock.get(URL, json=tempo_json)
    entry.runtime_data.last_exception = RuntimeError("ancienne")  # HA ne l'efface pas après un succès
    await entry.runtime_data.async_refresh()
    lecture = (await async_get_config_entry_diagnostics(hass, entry))["lecture"]
    assert lecture["derniere_reussie"] is True
    assert lecture["derniere_erreur"] is None
    assert lecture["grille_lue_le"] == "2026-11-25T10:00:00+00:00"


def _issues(hass):
    from homeassistant.helpers import issue_registry as ir

    return {i for (d, i) in ir.async_get(hass).issues if d == DOMAIN}


async def test_pas_d_alerte_quand_la_source_est_a_jour(hass, aioclient_mock, tempo_json):
    aioclient_mock.get(URL, json=tempo_json)
    await _installer(hass, _entree())
    assert _issues(hass) == set()


async def test_alerte_source_plus_verifiee_puis_retablie(hass, aioclient_mock, tempo_json, etat_site, freezer):
    freezer.move_to("2026-11-24 10:00:00+00:00")
    aioclient_mock.get(URL, json=tempo_json, headers={"ETag": '"v1"'})
    entry = _entree()
    await _installer(hass, entry)
    coordinator = entry.runtime_data

    # La source ne répond plus : etat.json garde sa dernière date, qui vieillit.
    etat_site["exc"] = ClientError("coupé")
    freezer.move_to("2026-11-30 10:00:00+00:00")  # 6 jours : pas encore d'alerte
    await coordinator.async_refresh()
    assert _issues(hass) == set()
    freezer.move_to("2026-12-02 10:00:00+00:00")  # 8 jours
    await coordinator.async_refresh()
    assert _issues(hass) == {"donnees_anciennes"}
    assert coordinator.data == tempo_json  # les prix restent ceux de la dernière lecture

    # Source de nouveau vérifiée : l'alerte disparaît.
    del etat_site["exc"]
    await coordinator.async_refresh()
    assert _issues(hass) == set()


async def test_alerte_source_ancienne_retrouvee_apres_redemarrage(hass, aioclient_mock, tempo_json, etat_site, freezer):
    """La date de dernière vérification est gardée dans le Store : hors ligne au démarrage, l'alerte reste juste."""
    freezer.move_to("2026-11-24 10:00:00+00:00")
    aioclient_mock.get(URL, json=tempo_json)
    entry = _entree()
    await _installer(hass, entry)
    assert await hass.config_entries.async_unload(entry.entry_id)

    aioclient_mock.clear_requests()
    aioclient_mock.get(URL, exc=ClientError("coupé"))
    etat_site["exc"] = ClientError("coupé")
    freezer.move_to("2026-12-05 10:00:00+00:00")
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    assert _issues(hass) == {"donnees_anciennes"}


def _prochaine(tempo_json, **extra):
    p = copy.deepcopy(tempo_json["actuelle"])
    p.update({"date_effet": "2027-02-01", "statut": "propose", **extra})
    p["puissances"]["6"]["prix_ttc"]["bleu_hc"] = 0.1234
    return p


async def _avant_revision(hass, aioclient_mock, freezer, donnees):
    """Installation le 31 janvier 2027 à 23h50 (Paris), source à jour."""
    freezer.move_to("2027-01-31T23:50:00+01:00")
    aioclient_mock.get(URL, json=donnees)
    entry = _entree()
    await _installer(hass, entry)
    assert float(_etat(hass, entry, "prix_bleu_hc").state) == donnees["actuelle"]["puissances"]["6"]["prix_ttc"]["bleu_hc"]
    return entry


async def test_prix_perimes_inconnus_a_la_revision(hass, aioclient_mock, tempo_json, etat_site, freezer):
    """1er février sans nouvelle grille ni source joignable : inconnu et alerte, puis retour seul."""
    entry = await _avant_revision(hass, aioclient_mock, freezer, tempo_json)
    aioclient_mock.clear_requests()
    aioclient_mock.get(URL, exc=ClientError("coupé"))
    etat_site["exc"] = ClientError("coupé")
    await _a(hass, freezer, "2027-02-01T00:00:01+01:00")
    for cle in ("prix_bleu_hc", "prix_rouge_hp", "abonnement"):
        assert _etat(hass, entry, cle).state == "unknown", cle
    await _a(hass, freezer, "2027-02-01T01:00:01+01:00")  # la veille, la lecture est déjà passée à une heure
    assert _issues(hass) == {"prix_perimes"}

    # Redémarrage hors ligne : toujours inconnu.
    assert await hass.config_entries.async_reload(entry.entry_id)
    await hass.async_block_till_done()
    assert _etat(hass, entry, "prix_bleu_hc").state == "unknown"

    aioclient_mock.clear_requests()
    del etat_site["exc"]
    aioclient_mock.get(URL, json={**tempo_json, "actuelle": _prochaine(tempo_json, statut="en_vigueur")})
    await _a(hass, freezer, "2027-02-01T03:00:00+01:00")
    assert float(_etat(hass, entry, "prix_bleu_hc").state) == 0.1234
    assert _issues(hass) == set()


async def test_revision_reportee_confirmee_par_la_source(hass, aioclient_mock, tempo_json, etat_site, freezer):
    """Site joignable mais pas revérifié depuis la révision : inconnu jusqu'à la collecte suivante."""
    entry = await _avant_revision(hass, aioclient_mock, freezer, tempo_json)
    etat_site["derniere_verification"] = "2027-01-31T17:20:00+00:00"
    await _a(hass, freezer, "2027-02-01T01:00:00+01:00")
    assert _etat(hass, entry, "prix_bleu_hc").state == "unknown"
    etat_site["derniere_verification"] = "2027-02-01T05:20:00+00:00"
    await _a(hass, freezer, "2027-02-01T07:00:00+01:00")
    ancien = tempo_json["actuelle"]["puissances"]["6"]["prix_ttc"]["bleu_hc"]
    assert float(_etat(hass, entry, "prix_bleu_hc").state) == ancien
    assert _issues(hass) == set()

    # Une panne plus tard ne remet pas en cause cette confirmation.
    aioclient_mock.clear_requests()
    aioclient_mock.get(URL, exc=ClientError("coupé"))
    await _a(hass, freezer, "2027-02-03T07:00:00+01:00")
    assert float(_etat(hass, entry, "prix_bleu_hc").state) == ancien


async def test_revision_manquante_signalee_par_la_source(hass, aioclient_mock, tempo_json, etat_site, freezer):
    """La source tourne mais n'a pas trouvé la nouvelle grille : elle ne confirme pas l'ancienne."""
    etat_site["options"]["tempo"]["revision_manquante"] = "2027-02-01"
    entry = await _avant_revision(hass, aioclient_mock, freezer, tempo_json)
    await _a(hass, freezer, "2027-02-01T08:00:00+01:00")
    assert _etat(hass, entry, "prix_bleu_hc").state == "unknown"
    assert _issues(hass) == {"prix_perimes"}

    # Révision déclarée reportée côté source : l'ancienne grille est confirmée.
    etat_site["options"]["tempo"]["revision_manquante"] = None
    await _a(hass, freezer, "2027-02-01T10:00:00+01:00")
    ancien = tempo_json["actuelle"]["puissances"]["6"]["prix_ttc"]["bleu_hc"]
    assert float(_etat(hass, entry, "prix_bleu_hc").state) == ancien
    assert _issues(hass) == set()


async def test_etat_recent_ne_confirme_pas_une_grille_non_relue(hass, aioclient_mock, tempo_json, freezer):
    """La source tourne, mais le fichier des prix est injoignable : rien ne dit qu'il n'a pas changé."""
    entry = await _avant_revision(hass, aioclient_mock, freezer, tempo_json)
    aioclient_mock.clear_requests()
    aioclient_mock.get(URL, exc=ClientError("coupé"))
    await _a(hass, freezer, "2027-02-01T08:00:00+01:00")
    assert _etat(hass, entry, "prix_bleu_hc").state == "unknown"


async def test_revision_bloquee_par_la_source(hass, aioclient_mock, tempo_json, etat_site, freezer):
    """Nouvelle grille bloquée : l'ancienne vaut jusqu'au 31 janvier, puis le prix est inconnu."""
    etat_site["options"]["tempo"]["publication"] = "bloquee"
    entry = await _avant_revision(hass, aioclient_mock, freezer, tempo_json)
    assert _issues(hass) == {"publication_bloquee"}
    await _a(hass, freezer, "2027-02-01T08:00:00+01:00")
    assert _etat(hass, entry, "prix_bleu_hc").state == "unknown"
    assert _issues(hass) == {"publication_bloquee", "prix_perimes"}


@pytest.mark.parametrize(("publication", "attendu"), [("ok", "0.1234"), ("bloquee", "unknown")])
async def test_grille_proposee_appliquee_sauf_si_contestee(
    hass, aioclient_mock, tempo_json, etat_site, freezer, publication, attendu
):
    """La prochaine grille s'applique hors ligne à minuit, sauf si la source l'a bloquée entre-temps."""
    etat_site["options"]["tempo"]["publication"] = publication
    entry = await _avant_revision(hass, aioclient_mock, freezer, {**tempo_json, "prochaine": _prochaine(tempo_json)})
    aioclient_mock.clear_requests()
    aioclient_mock.get(URL, exc=ClientError("coupé"))
    etat_site["exc"] = ClientError("coupé")
    await _a(hass, freezer, "2027-02-01T00:00:01+01:00")
    assert _etat(hass, entry, "prix_bleu_hc").state == attendu


async def test_suppression_efface_les_alertes(hass, aioclient_mock, tempo_json, etat_site, freezer):
    """Retirer l'intégration retire ses alertes de Réparations, pas celles des autres intégrations."""
    from homeassistant.helpers import issue_registry as ir

    ir.async_create_issue(
        hass, "autre", "alerte", is_fixable=False, severity=ir.IssueSeverity.WARNING, translation_key="alerte"
    )
    freezer.move_to("2027-02-15T12:00:00+01:00")
    etat_site["derniere_verification"] = "2027-01-15T05:17:00+00:00"
    etat_site["options"]["tempo"]["publication"] = "bloquee"
    aioclient_mock.get(URL, json=tempo_json)
    entry = _entree()
    await _installer(hass, entry)
    assert _issues(hass) == {"donnees_anciennes", "publication_bloquee", "prix_perimes"}

    await hass.config_entries.async_remove(entry.entry_id)
    await hass.async_block_till_done()
    assert _issues(hass) == set()
    assert ir.async_get(hass).async_get_issue("autre", "alerte")


async def test_alerte_publication_bloquee(hass, aioclient_mock, tempo_json, etat_site):
    etat_site["options"] = {"tempo": {"publication": "bloquee"}, "base": {"publication": "ok"}}
    aioclient_mock.get(URL, json=tempo_json)
    entry = _entree()
    await _installer(hass, entry)
    assert _issues(hass) == {"publication_bloquee"}

    etat_site["options"]["tempo"]["publication"] = "ok"
    await entry.runtime_data.async_refresh()
    assert _issues(hass) == set()


def _raison(hass):
    return _alerte_illisible(hass).translation_placeholders


def _alerte_illisible(hass):
    from homeassistant.helpers import issue_registry as ir

    return ir.async_get(hass).async_get_issue(DOMAIN, "grille_illisible")


@pytest.mark.parametrize("reponse", [{"json": {"schema_version": 2}}, {"text": "<html>"}])
async def test_alerte_grille_refusee_immediate_puis_retablie(hass, aioclient_mock, tempo_json, reponse, freezer):
    """Fichier reçu mais inexploitable : alerte tout de suite, prix conservés."""
    freezer.move_to("2026-11-24 10:00:00+00:00")
    aioclient_mock.get(URL, json=tempo_json)
    entry = _entree()
    await _installer(hass, entry)

    aioclient_mock.clear_requests()
    aioclient_mock.get(URL, **reponse)
    await entry.runtime_data.async_refresh()
    assert _issues(hass) == {"grille_illisible"}
    assert _raison(hass)["date"] == "2026-11-24"
    assert _alerte_illisible(hass).translation_key.startswith("grille_illisible_")
    assert entry.runtime_data.data == tempo_json

    # Une panne réseau ensuite, même après un redémarrage, n'efface pas le refus.
    assert await hass.config_entries.async_unload(entry.entry_id)
    aioclient_mock.clear_requests()
    aioclient_mock.get(URL, exc=ClientError("coupé"))
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    assert _issues(hass) == {"grille_illisible"}

    aioclient_mock.clear_requests()
    aioclient_mock.get(URL, json=tempo_json)
    await entry.runtime_data.async_refresh()
    assert _issues(hass) == set()


async def test_grille_incomplete_garde_prix_et_capteurs(hass, aioclient_mock, tempo_json):
    """Fichier sans « periodes » : alerte, et après un redémarrage les capteurs de prix sont toujours là."""
    aioclient_mock.get(URL, json=tempo_json)
    entry = _entree()
    await _installer(hass, entry)
    avant = _etat(hass, entry, "prix_bleu_hc").state

    aioclient_mock.clear_requests()
    aioclient_mock.get(URL, json={k: v for k, v in tempo_json.items() if k != "periodes"})
    assert await hass.config_entries.async_reload(entry.entry_id)
    await hass.async_block_till_done()
    assert _issues(hass) == {"grille_illisible"}
    assert _etat(hass, entry, "prix_bleu_hc").state == avant


async def test_grille_future_sans_cache_reessaie(hass, aioclient_mock, tempo_json, freezer):
    """Première lecture avec une grille pas encore en vigueur : aucun prix, nouvel essai."""
    freezer.move_to("2026-11-24 10:00:00+00:00")
    tempo_json["actuelle"]["date_effet"] = "2027-02-01"
    aioclient_mock.get(URL, json=tempo_json)
    entry = _entree()
    entry.add_to_hass(hass)
    assert not await hass.config_entries.async_setup(entry.entry_id)
    assert entry.state is ConfigEntryState.SETUP_RETRY


async def test_alerte_grille_injoignable_apres_7_jours(hass, aioclient_mock, tempo_json, freezer):
    """404 alors que etat.json répond : alerte après 7 jours sans lecture, redémarrage compris ; 304 la lève."""
    freezer.move_to("2026-11-24 10:00:00+00:00")
    aioclient_mock.get(URL, json=tempo_json, headers={"ETag": '"v1"'})
    entry = _entree()
    await _installer(hass, entry)

    aioclient_mock.clear_requests()
    aioclient_mock.get(URL, status=404)
    freezer.move_to("2026-11-30 10:00:00+00:00")  # 6 jours
    await entry.runtime_data.async_refresh()
    assert _issues(hass) == set()

    assert await hass.config_entries.async_unload(entry.entry_id)
    freezer.move_to("2026-12-02 10:00:00+00:00")  # 8 jours
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    assert _issues(hass) == {"grille_illisible"}
    assert _raison(hass)["date"] == "2026-11-24"
    assert _alerte_illisible(hass).translation_key == "grille_illisible"  # raison donnée par la bibliothèque
    assert entry.runtime_data.data == tempo_json

    aioclient_mock.clear_requests()
    aioclient_mock.get(URL, status=304)
    await entry.runtime_data.async_refresh()
    assert _issues(hass) == set()


async def test_alerte_grille_cache_d_une_ancienne_version(hass, hass_storage, aioclient_mock, tempo_json, freezer):
    """Cache écrit avant l'ajout de la date de lecture : les 7 jours partent du premier démarrage."""
    freezer.move_to("2026-11-24 10:00:00+00:00")
    hass_storage[f"{DOMAIN}.tempo"] = {
        "version": 1, "minor_version": 1, "key": f"{DOMAIN}.tempo",
        "data": {"data": tempo_json, "etag": None, "etat": None},
    }
    aioclient_mock.get(URL, status=404)
    entry = _entree()
    await _installer(hass, entry)
    assert _issues(hass) == set()
    freezer.move_to("2026-12-02 10:00:00+00:00")
    await entry.runtime_data.async_refresh()
    assert _issues(hass) == {"grille_illisible"}


async def test_textes_en_anglais(hass, aioclient_mock, hphc_json, etat_site):
    """Serveur en anglais : ni les capteurs, ni l'appareil, ni les alertes ne gardent de texte français."""
    from homeassistant.helpers import device_registry as dr
    from homeassistant.helpers import issue_registry as ir

    url = "https://raphaelh.github.io/tarif-kwh/hphc.json"
    hass.config.language = "en"
    etat_site["options"] = {"hphc": {"publication": "bloquee"}}
    hphc_json["periodes"].append("nouvelle")
    aioclient_mock.get(url, json=hphc_json)
    entry = MockConfigEntry(
        domain=DOMAIN, title="Tarif kWh", unique_id=DOMAIN, data={"option": "hphc", "puissance": "6"}
    )
    await _installer(hass, entry)
    assert _etat(hass, entry, "prix_hp").name == "Tarif kWh Peak price"
    assert _etat(hass, entry, "prix_hc").name == "Tarif kWh Off-peak price"
    assert _etat(hass, entry, "prix_nouvelle").name == "Tarif kWh Price nouvelle"
    (appareil,) = dr.async_entries_for_config_entry(dr.async_get(hass), entry.entry_id)
    assert appareil.model == "Tarif Bleu Peak / off-peak - 6 kVA"
    bloquee = ir.async_get(hass).async_get_issue(DOMAIN, "publication_bloquee")
    assert bloquee.translation_key == "publication_bloquee_hphc"

    hphc_json["actuelle"]["puissances"] = {}
    aioclient_mock.clear_requests()
    aioclient_mock.get(url, json=hphc_json)
    await entry.runtime_data.async_refresh()
    assert _alerte_illisible(hass).translation_key == "grille_illisible_grille_actuelle_aucune_puissance"

    # Après un redémarrage hors ligne, le motif gardé dans le cache est toujours traduit.
    aioclient_mock.clear_requests()
    aioclient_mock.get(url, exc=ClientError("coupé"))
    assert await hass.config_entries.async_reload(entry.entry_id)
    await hass.async_block_till_done()
    assert _alerte_illisible(hass).translation_key == "grille_illisible_grille_actuelle_aucune_puissance"


async def test_noms_francais_inchanges(hass, aioclient_mock, tempo_json):
    hass.config.language = "fr"
    aioclient_mock.get(URL, json=tempo_json)
    entry = _entree()
    await _installer(hass, entry)
    assert _etat(hass, entry, "prix_bleu_hc").name == "Tarif kWh Prix Bleu HC"


async def test_refus_du_cache_d_une_ancienne_version(hass, hass_storage, aioclient_mock, tempo_json):
    """Motif enregistré en texte seul par une ancienne version : affiché tel quel."""
    hass_storage[f"{DOMAIN}.tempo"] = {
        "version": 1, "minor_version": 1, "key": f"{DOMAIN}.tempo",
        "data": {"data": tempo_json, "etag": None, "etat": None, "refus": "aucune puissance"},
    }
    aioclient_mock.get(URL, status=404)
    await _installer(hass, _entree())
    assert _raison(hass)["raison"] == "aucune puissance"
    assert _alerte_illisible(hass).translation_key == "grille_illisible"


@pytest.mark.parametrize("panne", [True, False])
async def test_erreur_de_demarrage_en_anglais(hass, aioclient_mock, tempo_json, panne):
    """Première lecture en échec, sans cache : la raison affichée est traduite."""
    hass.config.language = "en"
    if panne:
        aioclient_mock.get(URL, exc=ClientError("offline"))
        raison = f"could not read {URL}: offline"
        cle, params = "lecture_impossible", {"url": URL, "erreur": "offline"}
    else:
        tempo_json["actuelle"]["puissances"] = {}
        aioclient_mock.get(URL, json=tempo_json)
        raison = f"{URL} is unusable: current tariff: no power rating"
        cle, params = "fichier_inexploitable_grille_actuelle_aucune_puissance", {"url": URL}
    entry = _entree()
    entry.add_to_hass(hass)
    assert not await hass.config_entries.async_setup(entry.entry_id)
    assert entry.state is ConfigEntryState.SETUP_RETRY
    assert entry.reason == raison
    if MAJOR_VERSION > 2025:  # HA 2025.1 ne transmet pas la clé : seul le texte y est affiché
        assert entry.error_reason_translation_domain == DOMAIN
        assert entry.error_reason_translation_key == cle
        assert entry.error_reason_translation_placeholders == params


async def test_json_invalide_au_demarrage(hass, aioclient_mock):
    """Clé générique : le détail vient de la bibliothèque."""
    hass.config.language = "en"
    aioclient_mock.get(URL, text="{")
    entry = _entree()
    entry.add_to_hass(hass)
    assert not await hass.config_entries.async_setup(entry.entry_id)
    assert entry.reason.startswith(f"{URL} is unusable: ")
    if MAJOR_VERSION > 2025:
        assert entry.error_reason_translation_key == "fichier_inexploitable"


async def test_attributs_bruts_en_anglais(hass, aioclient_mock, hphc_json):
    """Seul l'affichage est traduit : clés et valeurs restent celles des automatisations."""
    hass.config.language = "en"
    aioclient_mock.get("https://raphaelh.github.io/tarif-kwh/hphc.json", json=hphc_json)
    entry = MockConfigEntry(
        domain=DOMAIN,
        title="Tarif kWh",
        unique_id=DOMAIN,
        data={"option": "hphc", "puissance": "6", "heures_creuses": "22:00-06:00"},
    )
    await _installer(hass, entry)
    assert _etat(hass, entry, "prix_actuel").attributes["periode"] in ("hp", "hc")
    assert _etat(hass, entry, "abonnement").attributes["puissance_kva"] == "6"


def _changement(hass, entry):
    """Heure du changement (à Paris) et prochain prix, None si inconnus."""
    heure, prix = _etat(hass, entry, "heure_changement").state, _etat(hass, entry, "prochain_prix").state
    return (
        None if heure == "unknown" else datetime.fromisoformat(heure).astimezone(ZoneInfo("Europe/Paris")).isoformat(),
        None if prix == "unknown" else float(prix),
    )


@AUTRES_FUSEAUX
async def test_prochain_changement_hphc(hass, aioclient_mock, hphc_json, freezer, fuseau):
    await hass.config.async_set_time_zone(fuseau)
    aioclient_mock.get("https://raphaelh.github.io/tarif-kwh/hphc.json", json=hphc_json)
    prix = hphc_json["actuelle"]["puissances"]["9"]["prix_ttc"]
    freezer.move_to("2026-11-24T12:00:00+01:00")
    entry = _hphc()  # creuses de 1h à 6h et de 13h à 16h
    await _installer(hass, entry)
    assert _etat(hass, entry, "heure_changement").attributes["device_class"] == "timestamp"
    assert _changement(hass, entry) == ("2026-11-24T13:00:00+01:00", prix["hc"])
    await _a(hass, freezer, "2026-11-24T13:00:00+01:00")
    assert _changement(hass, entry) == ("2026-11-24T16:00:00+01:00", prix["hp"])
    await _a(hass, freezer, "2026-11-24T16:00:00+01:00")
    assert _changement(hass, entry) == ("2026-11-25T01:00:00+01:00", prix["hc"])


async def test_prochain_changement_tempo(hass, aioclient_mock, tempo_json, freezer, calendrier):
    """Le prix de 6h attend la couleur du lendemain, puis suit la relecture du calendrier."""
    await hass.config.async_set_time_zone("Europe/Paris")
    aioclient_mock.get(URL, json=tempo_json)
    p6 = tempo_json["actuelle"]["puissances"]["6"]["prix_ttc"]
    calendrier["2026-11-23T06:00:00+01:00"] = "Bleu"
    freezer.move_to("2026-11-23T12:00:00+01:00")
    entry = _entree(couleur_tempo=CALENDRIER)
    await _installer(hass, entry)
    assert _changement(hass, entry) == ("2026-11-23T22:00:00+01:00", p6["bleu_hc"])
    await _a(hass, freezer, "2026-11-23T22:00:00+01:00")
    assert _changement(hass, entry) == ("2026-11-24T06:00:00+01:00", None)

    calendrier["2026-11-24T06:00:00+01:00"] = "Rouge"
    await _a(hass, freezer, "2026-11-23T23:00:00+01:00")
    assert _changement(hass, entry) == ("2026-11-24T06:00:00+01:00", p6["rouge_hp"])
    await _a(hass, freezer, "2026-11-24T00:30:00+01:00")
    assert _changement(hass, entry) == ("2026-11-24T06:00:00+01:00", p6["rouge_hp"])


async def test_prochain_changement_tempo_couleur_lue_au_demarrage(
    hass, aioclient_mock, tempo_json, freezer, calendrier
):
    await hass.config.async_set_time_zone("Europe/Paris")
    aioclient_mock.get(URL, json=tempo_json)
    calendrier["2026-11-24T06:00:00+01:00"] = "Blanc"  # celle du 23 manque
    freezer.move_to("2026-11-23T23:10:00+01:00")
    entry = _entree(couleur_tempo=CALENDRIER)
    await _installer(hass, entry)
    assert _etat(hass, entry, "prix_actuel").state == "unknown"
    blanc = tempo_json["actuelle"]["puissances"]["6"]["prix_ttc"]["blanc_hp"]
    assert _changement(hass, entry) == ("2026-11-24T06:00:00+01:00", blanc)


@pytest.mark.parametrize("connue", [True, False])
async def test_prochain_changement_a_la_revision(hass, aioclient_mock, tempo_json, freezer, calendrier, connue):
    """À minuit, le nouveau prix s'il est connu ; sinon inconnu, jamais l'ancien."""
    await hass.config.async_set_time_zone("Europe/Paris")
    aioclient_mock.get(URL, json={**tempo_json, "prochaine": _prochaine(tempo_json) if connue else None})
    calendrier["2027-01-31T06:00:00+01:00"] = "Bleu"
    freezer.move_to("2027-01-31T23:00:00+01:00")
    entry = _entree(couleur_tempo=CALENDRIER)
    await _installer(hass, entry)
    assert _changement(hass, entry) == ("2027-02-01T00:00:00+01:00", 0.1234 if connue else None)


async def test_pas_de_prochain_changement_en_ejp(hass, aioclient_mock, hphc_json, ejp_json):
    """Passage de HP/HC à EJP : les deux capteurs sont retirés."""
    aioclient_mock.get("https://raphaelh.github.io/tarif-kwh/hphc.json", json=hphc_json)
    aioclient_mock.get("https://raphaelh.github.io/tarif-kwh/ejp.json", json=ejp_json)
    entry = _hphc()
    await _installer(hass, entry)
    assert _etat(hass, entry, "prochain_prix")
    hass.config_entries.async_update_entry(
        entry, options={"option": "ejp", "puissance": "12", "pointe_ejp": "binary_sensor.ejp_pointe"}
    )
    await hass.async_block_till_done()
    reg = er.async_get(hass)
    assert reg.async_get_entity_id("sensor", DOMAIN, f"{entry.entry_id}_prix_actuel")
    for cle in ("prochain_prix", "heure_changement"):
        assert reg.async_get_entity_id("sensor", DOMAIN, f"{entry.entry_id}_{cle}") is None


async def test_pas_de_prochain_changement_en_base(hass, aioclient_mock, hphc_json):
    donnees = copy.deepcopy(hphc_json)
    donnees.update(option="base", periodes=["base"])
    for p in donnees["actuelle"]["puissances"].values():
        p["prix_ttc"] = {"base": 0.2}
    aioclient_mock.get("https://raphaelh.github.io/tarif-kwh/base.json", json=donnees)
    entry = MockConfigEntry(
        domain=DOMAIN, title="Tarif kWh", unique_id=DOMAIN, data={"option": "base", "puissance": "6"}
    )
    await _installer(hass, entry)
    assert _etat(hass, entry, "prix_actuel")
    reg = er.async_get(hass)
    for cle in ("prochain_prix", "heure_changement"):
        assert reg.async_get_entity_id("sensor", DOMAIN, f"{entry.entry_id}_{cle}") is None
