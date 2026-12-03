"""Les N meilleures paires : classées sur le temps passé au payout maximum."""

from __future__ import annotations

import time

from maxprofit.collect.classement import (
    classer, completer, est_une_paire_flottante)
from maxprofit.store.db import open_read_write

TETE = ("EURUSD_otc", "AUDUSD_otc", "GBPAUD_otc", "AUDCAD_otc")


def test_seules_les_paires_de_devises_flottantes_concourent():
    assert est_une_paire_flottante("EURJPY_otc")
    assert est_une_paire_flottante("NZDCHF_otc")
    for nom in ("BTCUSD_otc", "AEDCNY_otc", "XAUUSD_otc", "EURUSD",
                "AAPL_otc", "USDUSD_otc", "USDTRY_otc"):
        assert not est_une_paire_flottante(nom), nom


def _base(tmp_path, parts: dict[str, float], releves=100):
    conn = open_read_write(tmp_path / "m.db")
    t0 = int(time.time()) - 3600
    for pair, part in parts.items():
        au_max = int(part * releves)
        for i in range(releves):
            conn.execute("INSERT INTO payouts VALUES (?, ?, ?, 1)",
                         (t0 + i, pair, 92 if i < au_max else 70))
    conn.commit()
    return conn


def test_le_classement_suit_le_temps_passe_au_payout_maximum(tmp_path):
    conn = _base(tmp_path, {"EURJPY_otc": 0.8, "CADJPY_otc": 0.3,
                            "BTCUSD_otc": 1.0, "NZDUSD_otc": 0.5})
    classement = classer(conn, int(time.time()) - 86400)
    assert [p for p, _, _ in classement] == [
        "EURJPY_otc", "NZDUSD_otc", "CADJPY_otc"], "la crypto est écartée"
    conn.close()


def test_la_tete_reste_en_tete_et_l_on_complete_jusqu_au_total():
    classement = [("EURJPY_otc", 0.8, 100), ("EURUSD_otc", 0.7, 100),
                  ("CADJPY_otc", 0.3, 100), ("NZDUSD_otc", 0.0, 100)]
    assert completer(TETE, classement, 6) == TETE + ("EURJPY_otc",
                                                      "CADJPY_otc")
    assert completer(TETE, classement, 20)[-1] == "CADJPY_otc", (
        "une paire JAMAIS au plafond ne rapporterait rien")


def test_sans_releves_rien_n_est_propose(tmp_path):
    from maxprofit.collect.collector import Config
    from maxprofit.hosting.service import proposer_les_paires

    conn = open_read_write(tmp_path / "vide.db")
    cfg = Config(db=tmp_path / "vide.db", min_payout=80, max_paires=4)
    assert "Aucun relevé" in proposer_les_paires(cfg, "", ouvrir=lambda: conn)


def test_le_classement_PROPOSE_une_liste_fixe_sans_rien_imposer(tmp_path):
    """Appliqué à chaque démarrage, le classement faisait entrer et sortir
    des paires à chaque déploiement : des séries fragmentées. Il propose
    désormais la chaîne à coller une fois dans PAIRES_FIXES."""
    from maxprofit.collect.collector import Config
    from maxprofit.hosting.service import proposer_les_paires

    parts = {f"{a}{b}_otc": 0.1 * i for i, (a, b) in enumerate(
        [("EUR", "JPY"), ("CAD", "JPY"), ("NZD", "USD"), ("GBP", "JPY"),
         ("EUR", "CHF")], start=1)}
    conn = _base(tmp_path, parts)
    cfg = Config(db=tmp_path / "m.db", min_payout=80, max_paires=4,
                 paires_fixes=TETE + ("CADJPY_otc", "AUDNZD_otc"))
    texte = proposer_les_paires(cfg, "7", ouvrir=lambda: conn)
    assert ("<code>" + ",".join(TETE + ("EURCHF_otc", "GBPJPY_otc",
                                         "NZDUSD_otc")) + "</code>") in texte
    assert "EURCHF 50 %  🆕" in texte
    assert "Sortiraient de la liste actuelle : CADJPY (20 %), AUDNZD (0 %)" \
        in texte
    assert cfg.paires_fixes == TETE + ("CADJPY_otc", "AUDNZD_otc"), (
        "rien n'est appliqué")


def test_le_demarrage_n_applique_plus_aucun_classement():
    import inspect

    from maxprofit.hosting import service
    assert "choisir_les_paires" not in inspect.getsource(service._servir)


def _changements(tmp_path, releves, nom="c.db"):
    conn = open_read_write(tmp_path / nom)
    for ts, pair, pct, ouvert in releves:
        conn.execute("INSERT INTO payouts VALUES (?, ?, ?, ?)",
                     (ts, pair, pct, ouvert))
    conn.commit()
    return conn


def test_la_part_du_temps_suit_les_points_de_changement(tmp_path):
    """Les relevés ne s'écrivent qu'au changement : chaque état vaut jusqu'au
    suivant, celui d'avant la fenêtre vaut au début, et la fenêtre finit au
    dernier relevé de la table."""
    from maxprofit.collect.classement import parts_du_temps
    d = 1_790_000_000
    conn = _changements(tmp_path, [
        (d - 100, "CHFNOK_otc", 92, 1),          # en vigueur au début
        (d + 3600, "CHFNOK_otc", 70, 1),
        (d + 7200, "CHFNOK_otc", 92, 1),
        (d - 50, "AEDCNY_otc", 92, 1),
        (d + 1800, "AEDCNY_otc", 92, 0),         # fermée : pas au maximum
        (d + 9000, "AEDCNY_otc", 84, 1),         # flux 84 = 92 % affiché
        (d + 5400, "USDBRL_otc", 92, 1),         # connue depuis d + 1 h 30
        (d - 3 * 86400, "USDPKR_otc", 92, 1),    # trop vieux : inconnu
        (d - 10, "ZARUSD_otc", 70, 1),           # connue, jamais au maximum
        (d + 10800, "EURUSD_otc", 70, 1),        # le dernier relevé
    ])
    parts = parts_du_temps(conn, ["AEDCNY_otc", "CHFNOK_otc", "USDPKR_otc",
                                  "USDBRL_otc", "IRRUSD_otc", "ZARUSD_otc"],
                           d)
    # Les paires sans relevé viennent après celles à 0 %, qui sont connues.
    assert [p for p, *_ in parts] == ["USDBRL_otc", "CHFNOK_otc",
                                      "AEDCNY_otc", "ZARUSD_otc",
                                      "IRRUSD_otc", "USDPKR_otc"]
    assert parts[3][1:] == (0.0, 1.0, 3.0)
    par = {p: x for p, *x in parts}
    assert par["CHFNOK_otc"] == [2 / 3, 1.0, 3.0]
    assert par["AEDCNY_otc"] == [1 / 3, 1 / 3, 3.0]
    assert par["USDBRL_otc"] == [1.0, 1.0, 1.5]
    assert par["USDPKR_otc"] == [None, None, 0.0]
    assert par["IRRUSD_otc"] == [None, None, 0.0]
    assert parts_du_temps(conn, [], d) == []
    # Une fin donnée l'emporte sur le dernier relevé.
    assert dict((p, a) for p, a, *_ in parts_du_temps(
        conn, ["CHFNOK_otc"], d, d + 7200)) == {"CHFNOK_otc": 0.5}
    conn.close()


def test_classement_des_epinglees_et_d_une_liste(tmp_path):
    from maxprofit.collect.collector import Config
    from maxprofit.hosting.service import proposer_les_paires
    t0 = int(time.time()) - 5 * 3600
    releves = [(t0, "EURUSD_otc", 92, 1), (t0 + 3600, "EURUSD_otc", 70, 1),
               (t0, "CHFNOK_otc", 92, 1),
               (t0, "AEDCNY_otc", 70, 1), (t0 + 7200, "AEDCNY_otc", 92, 1),
               (t0 + 4 * 3600, "GBPUSD_otc", 70, 1)]
    cfg = Config(db=tmp_path / "c.db", min_payout=80, max_paires=4,
                 paires_fixes=("EURUSD_otc", "CHFNOK_otc", "AEDCNY_otc"))

    def ouvrir():
        return _changements(tmp_path, [], nom="c.db")

    _changements(tmp_path, releves).close()
    texte = proposer_les_paires(cfg, "épinglées", ouvrir=ouvrir)
    lignes = texte.splitlines()
    assert lignes[0].startswith("⏱ <b>Part du temps au payout maximum</b>")
    assert lignes[1] == " 1. CHFNOK ⚠ : 100 % (ouverte 100 %) (seulement 4 h connues)"
    assert lignes[2] == " 2. AEDCNY ⚠ : 50 % (ouverte 100 %) (seulement 4 h connues)"
    assert lignes[3] == " 3. EURUSD : 25 % (ouverte 100 %) (seulement 4 h connues)"
    assert "hors des huit grandes devises" in texte
    # Une liste tapée à la main, en minuscules et sans « _otc ».
    texte = proposer_les_paires(cfg, "aedcny, IRRUSD", ouvrir=ouvrir)
    assert " 1. AEDCNY ⚠ : 50 %" in texte
    assert " 2. IRRUSD : aucun relevé de payout" in texte
    # Un nombre, ou rien : le classement habituel (ici, trop peu de relevés).
    for argument in ("", "20"):
        assert "Aucun relevé de payout exploitable" in proposer_les_paires(
            cfg, argument, ouvrir=ouvrir)
