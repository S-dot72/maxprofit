"""
Le routage des études entre la base lue (relève ou archive) et l'active.

Le 30/11, /imitation n'a jugé AUCUNE décision d'exploration : les jours
dont le résumé différait étaient tous lus sur l'active, même quand c'était
l'archive qui avait les ticks. Un jour divergent se lit désormais sur la
base qui en a le plus de lignes (l'active à égalité), et un jour revenu
vide est relu sur l'autre base.
"""

from __future__ import annotations

import shutil
from collections import Counter

import pytest

from maxprofit.live import engulfing as en
from maxprofit.store.db import open_read_only, open_read_write
from tests.test_engulfing import DEBUT_DONNEES, FIN_DONNEES, _base


@pytest.fixture(autouse=True)
def _sans_postgres(monkeypatch):
    for nom in ("DATABASE_URL", "TURSO_DATABASE_URL", "TURSO_AUTH_TOKEN"):
        monkeypatch.delenv(nom, raising=False)


@pytest.fixture
def deux_bases(tmp_path):
    archive = tmp_path / "archive.db"
    _base(archive)
    active = tmp_path / "active.db"
    shutil.copy(archive, active)
    jour0 = DEBUT_DONNEES // 86400
    c = open_read_write(active)
    # L'active a perdu les ticks d'EURUSD du premier jour (purge, ou base
    # neuve après la bascule) ; elle a une bougie corrigée le deuxième jour.
    c.execute("DELETE FROM tick_paths WHERE pair = 'EURUSD_otc' AND "
              "minute_sec < ?", ((jour0 + 1) * 86400,))
    c.execute("UPDATE candles SET close = close + 0.0001 WHERE pair = "
              "'EURUSD_otc' AND ts_sec = ?", (DEBUT_DONNEES + 86400,))
    c.commit()
    c.close()
    a, l = open_read_only(active), open_read_only(archive)
    yield l, a, jour0
    a.close()
    l.close()


def test_un_jour_divergent_se_lit_sur_la_base_la_plus_complete(deux_bases):
    l, a, jour0 = deux_bases
    lue, active, _, _, sur_l_active, base = en._bases(
        l, a, "archive", DEBUT_DONNEES, FIN_DONNEES)
    # L'archive a les ticks que l'active a perdus : on les lit sur l'archive.
    assert base("tick_paths", "EURUSD_otc", jour0) is lue
    assert ("tick_paths", "EURUSD_otc", jour0) not in sur_l_active
    # À nombre de lignes égal, l'active fait foi.
    assert base("candles", "EURUSD_otc", jour0 + 1) is active
    assert ("candles", "EURUSD_otc", jour0 + 1) in sur_l_active
    # Un jour identique se lit sur la base lue.
    assert base("tick_paths", "GBPUSD_otc", jour0) is lue
    assert base.autre("tick_paths", "EURUSD_otc", jour0) is active
    assert base.autre("candles", "EURUSD_otc", jour0 + 1) is lue
    assert sur_l_active == {("candles", "EURUSD_otc", jour0 + 1)}


def test_sans_active_tout_se_lit_sur_la_base_lue(deux_bases):
    l, _, jour0 = deux_bases
    lue, active, _, _, sur_l_active, base = en._bases(
        l, None, "archive", DEBUT_DONNEES, FIN_DONNEES)
    assert active is None and sur_l_active == set()
    assert base("tick_paths", "EURUSD_otc", jour0) is lue
    assert base.autre("tick_paths", "EURUSD_otc", jour0) is None


class _Base:
    def __init__(self, lignes):
        self.lignes = lignes
        self.vues = []

    def execute(self, sql, args):
        self.vues.append(args)
        lignes = self.lignes
        return type("R", (), {"fetchall": lambda s: lignes})()


def test_un_jour_revenu_vide_est_relu_sur_l_autre_base():
    vide, pleine = _Base([]), _Base([(60, 3, 5, b"abc")])

    def base_de(table, nom, jour):
        return vide
    base_de.autre = lambda table, nom, jour: pleine
    compte = Counter()
    assert en.chemins_du_jour(base_de, "X", 0, 86400, compte=compte) == {
        60: (3, 5, b"abc")}
    assert vide.vues == pleine.vues == [("X", 0, 86400)]
    assert compte == Counter({("ticks", "jours lus"): 1,
                              ("ticks", "jours relus sur l'autre base"): 1})
    # Vide des deux côtés : un jour sans ticks.
    base_de.autre = lambda table, nom, jour: _Base([])
    assert en.chemins_du_jour(base_de, "X", 0, 86400, compte=compte) == {}
    assert compte[("ticks", "jours sans ticks")] == 1
    # Hors des bornes : rien n'est lu.
    vide.vues.clear()
    assert en.chemins_du_jour(base_de, "X", 1, 86400) == {}
    assert en.chemins_du_jour(base_de, "X", 0, 2 * 86400, debut=86400) == {}
    assert vide.vues == []
    # La borne de fin coupe le dernier jour.
    en.chemins_du_jour(base_de, "X", 0, 3600)
    assert vide.vues == [("X", 0, 3600)]
