"""Le bail de la course et les ordres jumeaux (02/12 : chaque ordre partait
deux fois chez le broker, un second bot jouait les mêmes signaux)."""

from __future__ import annotations

import sqlite3

from maxprofit.core.types import Direction, Signal
from maxprofit.execution.courtier import CourtierDemo
from maxprofit.execution.journal import Execution, JournalExecution
from maxprofit.hosting.bail import Bail
from maxprofit.live.plan_demo import CoursePlanDemo

from test_plan_demo import (PAIRES_TEST, T0_MS, CourtierFactice,
                            LecteurFactice, _plan)


class Horloge:
    def __init__(self, t=1_800_000_000.0):
        self.t = t

    def __call__(self):
        return self.t


def _bails(tmp_path, horloge):
    chemin = tmp_path / "bail.db"
    ouvrir = lambda: sqlite3.connect(chemin)              # noqa: E731
    return (Bail(ouvrir, instance="A", horloge=horloge),
            Bail(ouvrir, instance="B", horloge=horloge))


def test_une_seule_instance_tient_le_bail(tmp_path):
    h = Horloge()
    a, b = _bails(tmp_path, h)
    assert a.prendre() is True
    assert b.prendre() is False and b.autre == ("A", int(h.t))
    # A renouvelle avant l'expiration : il le garde, prolongé de 90 s.
    h.t += 60
    assert a.prendre() is True and b.prendre() is False
    assert b.autre == ("A", 1_800_000_000), "« depuis » ne bouge pas"
    h.t += 40
    assert b.prendre() is False, "le renouvellement a prolongé le bail"
    # A se tait 90 s depuis son renouvellement : B le prend, A ne l'a plus.
    h.t += 51
    assert b.prendre() is True and b.autre is None
    assert a.prendre() is False and a.autre[0] == "B"
    # Libéré, il se reprend tout de suite.
    b.liberer()
    assert a.prendre() is True


def test_une_base_muette_ne_donne_que_le_bail_deja_tenu(tmp_path):
    h = Horloge()
    a, _ = _bails(tmp_path, h)
    assert a.prendre() is True
    a._ouvrir = lambda: (_ for _ in ()).throw(OSError("base coupée"))
    a._fermer()
    h.t += 30
    assert a.prendre() is True, "dans le bail tenu (expire dans 60 s)"
    assert "base coupée" in a.derniere_erreur
    h.t += 56
    assert a.prendre() is False, "à moins de 5 s de l'expiration : non"
    jamais = Bail(lambda: (_ for _ in ()).throw(OSError("x")), instance="C",
                  horloge=h)
    assert jamais.prendre() is False


def _course(tmp_path, courtier=None):
    journal = JournalExecution(tmp_path / "exec.db", campagne="bail")
    c = CoursePlanDemo(LecteurFactice(), courtier or CourtierFactice(["win"]),
                       journal, _plan(sessions=10), PAIRES_TEST)
    alertes = []
    c._alerter = alertes.append
    return c, alertes


SIGNAL = Signal(pair="EURUSD_otc", direction=Direction.CALL,
                decided_at_ms=T0_MS, expiry_sec=900, reason="script")


def test_sans_le_bail_aucun_ordre_ne_part(tmp_path):
    h = Horloge()
    a, b = _bails(tmp_path, h)
    assert a.prendre()
    c, alertes = _course(tmp_path)
    c.bail = b
    c.jouer_un_pas(SIGNAL)
    c.jouer_un_pas(SIGNAL)
    assert c.courtier.places == [] and c.journal.toutes() == []
    assert len(alertes) == 1, "une alerte par heure, pas par signal"
    assert "Deux bots sur le même compte" in alertes[0]
    assert "instance A" in alertes[0]
    # Le bail revenu, l'ordre part.
    a.liberer()
    c.jouer_un_pas(SIGNAL)
    assert len(c.courtier.places) == 1


def _deal(id_, asset="EURUSD_otc", command=0, amount=1.0, ouverture=1000.0):
    return {"id": id_, "asset": asset, "command": command, "amount": amount,
            "openTimestamp": ouverture, "closeTimestamp": ouverture + 900,
            "openPrice": 1.1, "closePrice": 1.1002, "profit": 0.92,
            "percentProfit": 92}


def _execution(order_id="o1", ouverture_ms=1_000_000, **k):
    ex = Execution(pair="EURUSD_otc", sens="call", mise=1.0,
                   signal_ts_ms=1, prix_attendu=1.1, payout_flux_pct=92.0,
                   expiration_sec=900, clic_ts_ms=1)
    ex.accepte, ex.order_id, ex.ouverture_ts_ms = True, order_id, ouverture_ms
    for cle, valeur in k.items():
        setattr(ex, cle, valeur)
    return ex


def test_les_ordres_jumeaux_sont_reperes_chez_le_broker():
    courtier = object.__new__(CourtierDemo)
    deals = [_deal("o1"), _deal("jumeau", ouverture=1001.5),
             _deal("autre-paire", asset="AUDCAD_otc"),
             _deal("autre-sens", command=1),
             _deal("autre-mise", amount=2.0),
             _deal("trop-tard", ouverture=1031.0),
             _deal("jumeau")]                         # vu deux fois
    courtier._deals_connus = lambda: deals
    jumeaux = courtier.ordres_jumeaux(_execution())
    assert [d["id"] for d in jumeaux] == ["jumeau"]
    # Sans heure d'ouverture du broker, on recale l'acceptation par le
    # décalage d'horloge mesuré ; sans décalage, on ne compare rien.
    ex = _execution(ouverture_ms=None, accepte_ts_ms=1_000_500 - 7_200_000,
                    decalage_broker_ms=7_200_000)
    assert [d["id"] for d in courtier.ordres_jumeaux(ex)] == ["jumeau"]
    ex = _execution(ouverture_ms=None, accepte_ts_ms=1_000_500)
    assert courtier.ordres_jumeaux(ex) == []
    refuse = _execution()
    refuse.accepte = False
    assert courtier.ordres_jumeaux(refuse) == []


class CourtierDouble(CourtierFactice):
    def ordres_jumeaux(self, execution):
        return [{"id": "jumeau"}]


def test_un_ordre_double_est_signale(tmp_path):
    c, alertes = _course(tmp_path, CourtierDouble(["win", "win"]))
    c.jouer_un_pas(SIGNAL)
    assert len(c.courtier.places) == 1
    assert any("Ordre doublé" in m and "EURUSD CALL" in m for m in alertes)
    assert sum("Ordre doublé" in m for m in alertes) == 1
