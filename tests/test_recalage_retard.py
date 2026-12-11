"""La règle pré-inscrite « actif en retard de recalage » (outils/recalage_retard.py)."""

import calendar

from outils import recalage_retard as R

LUNDI = calendar.timegm((2026, 12, 7, 0, 0, 0))
JOUR = 86400
FIXES = {"2026-12-04": {"USD": 1.10, "JPY": 165.0}}     # vendredi


def test_univers_limite_aux_ancrages_verifies():
    assert len(R.UNIVERS) == 20
    assert R.est_dans_l_univers("EURUSD_otc") and R.est_dans_l_univers("USDJPY_otc")
    assert not R.est_dans_l_univers("CHFNOK_otc")        # ancrage non vérifié
    assert not R.est_dans_l_univers("BTCUSD_otc") and not R.est_dans_l_univers("EURUSD")
    assert all(p[:3] in R.DEVISES_BCE and p[3:6] in R.DEVISES_BCE for p in R.UNIVERS)


def test_fermetures_depuis_les_points_de_changement():
    pts = {10: True, 20: False, 25: False, 30: True, 40: False}
    assert R.fermetures(pts) == [(20, 30), (40, None)]
    assert R.etat_a(R.fermetures(pts), 26) == (20, True)
    assert R.etat_a(R.fermetures(pts), 35) == (20, False)
    assert R.etat_a(R.fermetures(pts), 45) == (40, True)
    assert R.etat_a(R.fermetures(pts), 5) == (None, False)


def test_cours_bce_croise_par_l_euro_et_connu_a_t_moins_14_h():
    assert abs(R.cours_bce(FIXES, "USDJPY_otc", LUNDI) - 150.0) < 1e-9
    assert abs(R.cours_bce(FIXES, "EURUSD_otc", LUNDI) - 1.10) < 1e-9
    # le fix de lundi n'est pas encore connu lundi midi : on garde vendredi
    fixes = dict(FIXES, **{"2026-12-07": {"USD": 2.0, "JPY": 165.0}})
    assert abs(R.cours_bce(fixes, "EURUSD_otc", LUNDI + 12 * 3600) - 1.10) < 1e-9
    assert R.cours_bce(fixes, "EURUSD_otc", LUNDI + 15 * 3600) == 2.0


def test_eligibilite():
    assert R.eligible(LUNDI, 12.0, False, 2.0, 84)
    assert R.eligible(LUNDI + JOUR, 10.0, False, -1.0, 92)           # mardi
    assert not R.eligible(LUNDI + 2 * JOUR, 12.0, False, 2.0, 92)    # mercredi
    assert not R.eligible(LUNDI, 9.9, False, 2.0, 92)
    assert not R.eligible(LUNDI, 14.0, False, 2.0, 92)
    assert not R.eligible(LUNDI, 12.0, True, 2.0, 92)                # fermée
    assert not R.eligible(LUNDI, 12.0, False, 0.5, 92)
    assert not R.eligible(LUNDI, None, False, 2.0, 92)               # âge inconnu
    assert not R.eligible(LUNDI, 12.0, False, 2.0, 83)               # payout sous le plafond
    assert not R.eligible(LUNDI, 12.0, False, 2.0, None)
    assert R.sens(2.0) == "PUT" and R.sens(-2.0) == "CALL"


def test_payout_en_vigueur():
    serie = {100: 70, 200: 88}
    assert R.payout_a(serie, 99) is None
    assert R.payout_a(serie, 150) == 70 and R.payout_a(serie, 200) == 88


def test_age_inconnu_sans_historique_suffisant():
    assert R.age_jours(None, LUNDI - 5 * JOUR, LUNDI) is None
    assert R.age_jours(None, LUNDI - 20 * JOUR, LUNDI) == float("inf")
    assert R.age_jours(LUNDI - 12 * JOUR, None, LUNDI) == 12.0


def test_paris_sens_issue_et_espacement_de_4_h():
    debut = LUNDI - 12 * JOUR
    points = {"EURUSD_otc": {debut - 20 * JOUR: True, debut: False,
                             debut + 3 * 3600: True}}
    # OTC à 1,122 = 2 % au-dessus du cours BCE (1,10) ; il redescend à 1,10
    # pendant une fermeture qui commence lundi 02:00.
    prix = {"EURUSD_otc": {t: 1.122 for t in range(LUNDI, LUNDI + 2 * 3600, 60)}}
    prix["EURUSD_otc"].update(
        {t: 1.10 for t in range(LUNDI + 2 * 3600, LUNDI + 10 * 3600, 60)})
    points["EURUSD_otc"].update({LUNDI + 2 * 3600: False, LUNDI + 5 * 3600: True})
    payouts = {"EURUSD_otc": {debut - 20 * JOUR: 90}}
    L = R.paris(LUNDI, LUNDI + 10 * 3600, points, prix, FIXES, payouts)
    assert [x["t"] for x in L] == [LUNDI]          # fermée à 02:00 puis plus en retard
    x = L[0]
    assert x["sens"] == "PUT" and x["fermeture"] and x["gagne"] is True
    assert abs(x["ecart"] - 2.0) < 1e-6 and x["payout"] == 90
    # le même cas sous le plafond de payout : aucun pari
    payouts["EURUSD_otc"] = {debut - 20 * JOUR: 70}
    assert R.paris(LUNDI, LUNDI + 10 * 3600, points, prix, FIXES, payouts) == []
