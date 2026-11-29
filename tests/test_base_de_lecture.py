"""
La base que lisent les études : la relève désignée au démarrage ; sans
relève, la plus à jour des autres bases du pool, même PLEINE (une base de
1 Go refuse d'écrire, pas de se lire : depuis le 28/11, le pool l'écarte de
la bascule, et les études restaient sans base à lire).
"""

from __future__ import annotations

import pytest

from maxprofit.hosting import service
from maxprofit.live import echelles as ec
from maxprofit.store import pool
from maxprofit.store.db import open_read_only, open_read_write

A, W, X, Y = (f"postgresql://{h}.neon.tech/neondb" for h in "awxy")


@pytest.fixture(autouse=True)
def _sans_postgres(monkeypatch):
    for nom in ("DATABASE_URL", "TURSO_DATABASE_URL", "TURSO_AUTH_TOKEN"):
        monkeypatch.delenv(nom, raising=False)


def _sonde(vus):
    etats = {
        W: pool.EtatBase("W", W, False, quota_epuise=True, derniere_ts=900,
                         raison="pleine (1000 Mo)"),
        X: pool.EtatBase("X", X, False, raison="injoignable"),
        Y: pool.EtatBase("Y", Y, True, derniere_ts=500),
    }

    def sonder(nom, url):
        vus.append(url)
        return etats[url]
    return sonder


def test_la_releve_designee_d_abord():
    vus = []
    env = {pool.ENV_RELEVE: Y, "DATABASE_URL": A, "DATABASE_URL_W": W}
    assert service._base_de_lecture(env, _sonde(vus)) == (Y, "relève")
    assert vus == []                                  # aucune sonde


def test_sans_releve_la_plus_a_jour_des_autres_meme_pleine():
    vus = []
    env = {"DATABASE_URL": A, "DATABASE_URL_W": W, "DATABASE_URL_X": X,
           "DATABASE_URL_Y": Y, "DATABASE_URL_SUMMER": A}
    assert service._base_de_lecture(env, _sonde(vus)) == (W, "archive")
    assert sorted(vus) == [W, X, Y], "l'active n'est jamais sondée"


def test_une_base_injoignable_ne_se_lit_pas():
    vus = []
    env = {"DATABASE_URL": A, "DATABASE_URL_X": X}
    assert service._base_de_lecture(env, _sonde(vus)) == ("", "")
    assert service._base_de_lecture({"DATABASE_URL": A}, _sonde(vus)) == (
        "", "")


def test_l_etude_lit_l_archive(monkeypatch, tmp_path):
    vus, lus = [], []
    monkeypatch.setattr(pool, "sonder", _sonde(vus))

    def faux(lue, active, course=None, *, nom_lecture, essai=False,
             version=None):
        lus.append((nom_lecture, essai, active is not None))
        return "⏱ Échelles", []

    monkeypatch.setattr(ec, "etude", faux)
    chemin = tmp_path / "active.db"
    open_read_write(chemin).close()
    ouvertes = []

    def ouvrir_url(url):
        ouvertes.append(url)
        return open_read_only(chemin)

    env = {"DATABASE_URL": A, "DATABASE_URL_W": W}
    texte, _ = service._echelles(chemin, None, "essai", environ=env,
                                 ouvrir_url=ouvrir_url)
    assert texte == "⏱ Échelles" and ouvertes == [W]
    assert lus == [("archive", True, True)]
    texte, _ = service._echelles(chemin, None, "", environ={"DATABASE_URL": A,
                                                           "DATABASE_URL_X": X},
                                 ouvrir_url=ouvrir_url)
    assert "Aucune relève" in texte and "ni d'autre base lisible" in texte
