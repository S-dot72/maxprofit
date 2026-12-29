"""`/exporter` : l'historique sort entier, relu à l'identique."""

from __future__ import annotations

import asyncio
import json
import random

import pytest

from maxprofit.live import export as X
from maxprofit.store.db import open_read_write

T0 = X.DEBUT + 40 * 86400


def _base(chemin, bougies=(), payouts=(), ordres=()):
    base = open_read_write(chemin)
    base.executemany(
        "INSERT INTO candles VALUES (?, 60, ?, ?, ?, ?, ?, ?, 1)", bougies)
    base.executemany("INSERT INTO payouts VALUES (?, ?, ?, 1)", payouts)
    for paire, clic, resultat, contexte in ordres:
        base.execute(
            "INSERT INTO executions (campagne, pair, sens, mise, signal_ts_ms,"
            " clic_ts_ms, prix_attendu, payout_flux_pct, expiration_sec,"
            " accepte, resultat, brut) VALUES ('p', ?, 'call', 1.5, ?, ?, 1.1,"
            " 92, 900, 1, ?, ?)", (paire, clic - 5, clic, resultat,
                                   json.dumps({"contexte": contexte,
                                               "uid": "secret"})))
    base.commit()
    return base


def _marche(paire, debut, n, decimales=5, prix=1.08, graine=1):
    """`n` bougies au hasard, avec un trou d'une heure au milieu."""
    r, sortie, f = random.Random(graine), [], 10 ** decimales
    c = round(prix * f)
    for k in range(n):
        o = c + r.randint(-3, 3)
        c = o + r.randint(-40, 40)
        h, l = max(o, c) + r.randint(0, 20), min(o, c) - r.randint(0, 20)
        ts = debut + 60 * (k + (60 if k >= n // 2 else 0))
        sortie.append((paire, ts, o / f, h / f, l / f, c / f, r.randint(0, 90)))
    return sortie


def _relu(fichiers):
    paires = {}
    for contenu, nom, _ in fichiers:
        if nom.startswith("bougies"):
            paires.update(X.lire(contenu.decode()))
    return paires


def _attendu(bougies):
    return [tuple(x) for x in zip(*[(b[1] // 60, *b[2:]) for b in bougies])]


@pytest.mark.parametrize("colonnes", [
    [[0, 1, -1, 2, -2, 300, -70_000, 2 ** 30, -(2 ** 30)]],
    [[1, 2, 3], [-1, -2, -3], [0, 0, 0]], [[5]]])
def test_le_codage_se_relit(colonnes):
    assert X.decoder(X.coder(colonnes), len(colonnes[0])) == colonnes


def test_l_historique_sort_entier_et_se_relit_a_l_identique(tmp_path,
                                                             monkeypatch):
    """Deux bases : chaque jour se lit sur celle qui en a le plus."""
    eur = _marche("EURUSD_otc", T0, 400)
    huf = _marche("EURHUF_otc", T0 + 86400, 300, decimales=3, prix=441.714)
    base = _base(tmp_path / "a.db", eur + huf[:20],
                 [(T0 - 60, "EURUSD_otc", 70), (T0 + 60, "EURUSD_otc", 92),
                  (T0 + 120, "EURUSD_otc", 92), (T0 + 180, "EURUSD_otc", 85)],
                 [("EURUSD_otc", T0 * 1000, None, {"a": 1}),
                  ("EURUSD_otc", T0 * 1000 + 9, "loose", {"b": 2.5})])
    vieille = _base(tmp_path / "b.db", huf, (),
                    [("EURUSD_otc", T0 * 1000, "win", {"a": 1})])
    rapport, fichiers = X.exporter(
        {"active": base, "vieille": vieille}, maintenant=T0 + 2 * 86400,
        illisibles={"morte": "quota épuisé"}, respirer=lambda: None)
    assert [nom for _, nom, _ in fichiers] == ["bougies_1_sur_1.csv",
                                               "ordres.csv"]
    relu = _relu(fichiers)
    assert [tuple(x) for x in relu["EURUSD_otc"]["bougies"]] == _attendu(eur)
    assert [tuple(x) for x in relu["EURHUF_otc"]["bougies"]] == _attendu(huf)
    assert relu["EURUSD_otc"]["payouts"] == [
        (T0 - 60, 70), (T0 + 60, 92), (T0 + 180, 85)], "aux changements"
    assert "<b>Export prêt</b> : 700 bougies M1 de 2 paires" in rapport
    assert "et 2 ordres" in rapport and "Les 2 fichiers" in rapport
    assert "⚠ Bases non lues : morte (quota épuisé)" in rapport
    entete, *lignes = fichiers[-1][0].decode().splitlines()
    assert entete.split(";") == list(X.COLONNES_ORDRES)
    premier, second = (dict(zip(X.COLONNES_ORDRES, x.split(";", 15)))
                       for x in lignes)
    assert premier["resultat"] == "win", "l'issue, connue de l'autre base"
    assert second["resultat"] == "loose" and second["contexte"] == '{"b":2.5}'
    assert "secret" not in fichiers[-1][0].decode()
    # Au-delà de la taille, un second fichier, chacun lisible seul.
    monkeypatch.setattr(X, "OCTETS_PAR_FICHIER", 1000)
    _, fichiers = X.exporter({"active": base, "vieille": vieille},
                             maintenant=T0 + 2 * 86400, respirer=lambda: None)
    assert [nom for _, nom, _ in fichiers] == [
        "bougies_1_sur_2.csv", "bougies_2_sur_2.csv", "ordres.csv"]
    assert {p: x["bougies"] for p, x in _relu(fichiers).items()} == {
        p: x["bougies"] for p, x in relu.items()}
    assert X.avancement() is None


def test_le_jour_en_cours_est_compris(tmp_path):
    base = _base(tmp_path / "a.db", _marche("EURUSD_otc", T0, 10))
    _, fichiers = X.exporter({"active": base}, maintenant=T0 + 700,
                             respirer=lambda: None)
    assert len(_relu(fichiers)["EURUSD_otc"]["bougies"][0]) == 10
    vide, fichiers = X.exporter({"active": _base(tmp_path / "v.db")},
                                maintenant=T0, respirer=lambda: None)
    assert "aucune bougie lisible" in vide


def test_la_commande_est_reservee_et_envoie_les_fichiers(tmp_path):
    from maxprofit.hosting.telegram import COMMANDES, RESERVE_ADMIN
    from test_telegram import (CHAT, INTRUS, FauxClient, _annuaire, _bot,
                               _message)
    assert "exporter" in [nom for nom, _ in COMMANDES]
    client, documents = FauxClient(), []

    async def envoyer_document(chat_id, contenu, nom, legende=""):
        documents.append(nom)
    client.envoyer_document = envoyer_document
    bot = _bot(client, annuaire=_annuaire(
        tmp_path, inscrits=((CHAT, "admin"), (INTRUS, "observateur"))))

    async def exporter(argument):
        await asyncio.sleep(0.1)
        return "📦 prêt", [(b"x", "bougies_1_sur_1.csv", "")]
    bot._exporter = exporter
    bot._exporter_avancement = lambda: "3/30 paires"

    async def deroule():
        await bot._traiter(_message("/exporter", chat=INTRUS)["message"])
        assert client.envoyes[-1][1] == RESERVE_ADMIN and not documents
        await bot._traiter(_message("/exporter")["message"])
        await asyncio.sleep(0.01)
        await bot._traiter(_message("/exporter")["message"])
        assert "déjà en cours : 3/30 paires" in client.envoyes[-1][1]
        await bot._exporter_en_cours
        await bot._exporter_veille
    asyncio.run(deroule())
    assert documents == ["bougies_1_sur_1.csv"]


def test_le_service_l_ouvre_sur_toutes_les_bases(tmp_path, monkeypatch):
    from maxprofit.hosting import service
    chemin = tmp_path / "a.db"
    _base(chemin, _marche("EURUSD_otc", T0, 10)).close()
    rapport, fichiers = service._exporter(chemin, environ={})
    assert "10 bougies M1 de 1 paires" in rapport
    assert [nom for _, nom, _ in fichiers] == ["bougies_1_sur_1.csv",
                                               "ordres.csv"]
