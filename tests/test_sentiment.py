"""Le sentiment des traders (`chafor`, relevé le 29/11)."""

from maxprofit.collect.observation_flux import ObservationFlux
from maxprofit.collect.sentiment import AccumulateurSentiment


def test_les_valeurs_s_agregent_par_minute_et_seules_les_closes_partent():
    t = [600.0]
    acc = AccumulateurSentiment(horloge=lambda: t[0])
    acc.ajouter_lot([["AUDCAD_otc", 35]])
    t[0] = 605; acc.ajouter_lot([["AUDCAD_otc", 3], ["EURUSD_otc", 70]])
    t[0] = 650; acc.ajouter_lot([["AUDCAD_otc", 22]])
    assert acc.vider() == [], "la minute en cours reste en mémoire"
    t[0] = 661
    lignes = sorted(acc.vider())
    assert lignes == [("AUDCAD_otc", 600, 35.0, 22.0, 3.0, 35.0, 20.0, 3),
                      ("EURUSD_otc", 600, 70.0, 70.0, 70.0, 70.0, 70.0, 1)]
    assert acc.vider() == []


def test_une_charge_d_une_autre_forme_est_ignoree():
    acc = AccumulateurSentiment(horloge=lambda: 600.0)
    assert acc.ajouter_lot([["AUDCAD_otc", 1795971987.1, 1.0014]]) == 0
    assert acc.ajouter_lot({"x": 1}) == 0
    assert acc.ajouter_lot([["AUDCAD_otc", 140]]) == 0, "hors de 0–100"


def test_chafor_va_au_sentiment_et_n_est_jamais_compte_comme_des_ticks(monkeypatch):
    from maxprofit.collect import sentiment
    acc = AccumulateurSentiment(horloge=lambda: 600.0)
    monkeypatch.setattr(sentiment, "SENTIMENT", acc)

    class Client:
        updateStream = False
        updateClosedDeals = False
    obs, cli = ObservationFlux(), Client()      # le MÊME socket
    obs.trame(cli, '451-["chafor",{"_placeholder":true,"num":0}]')
    obs.trame(cli, b'[["AUDCAD_otc",35]]')
    assert acc.recus == 1
    assert obs._cumul_messages.get("hors_drapeau", 0) == 0
    assert obs._cumul_paires == {}
