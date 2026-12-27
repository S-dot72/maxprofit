"""
BTCUSD_otc, ETHUSD_otc et XAUUSD_otc laissent leur place aux devises les plus
souvent à 92 % (27/12).

Le classement se fait une fois, sur le TEMPS passé au payout maximum ; le choix
est gardé en base et ne change que si la remplaçante ne sert à rien non plus.
La liste entière, à coller sur Render, part avec l'annonce.
"""

from __future__ import annotations

import asyncio
import json
import os
import subprocess
import sys
import threading
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

from maxprofit.hosting import remplacement as rp
from maxprofit.store import reglages
from maxprofit.store.db import open_read_write

BTC, ETH, OR = rp.A_REMPLACER
LISTE = ("EURUSD_otc", BTC, "GBPUSD_otc")
SEMAINE = 7 * 86400


@pytest.fixture
def maintenant():
    return int(time.time()) // 60 * 60


@pytest.fixture
def conn(tmp_path):
    c = open_read_write(tmp_path / "m.db")
    yield c
    c.close()


def _payouts(conn, maintenant, parts: dict[str, float], heures=7 * 24):
    """Chaque paire au maximum (84 de flux) pendant sa part du temps, puis à
    70 ; les relevés finissent maintenant."""
    debut = maintenant - heures * 3600
    lignes = [(maintenant, "EURUSD_otc", 70, 1)]
    for paire, part in parts.items():
        lignes += [(debut, paire, 84, 1),
                   (debut + int(part * heures * 3600), paire, 70, 1)]
    conn.executemany("INSERT INTO payouts VALUES (?,?,?,?)", lignes)
    conn.commit()


def _bougies(conn, maintenant, paire, amplitude_pct, n=400):
    """`n` bougies M1 d'une amplitude donnée, en % du prix."""
    a = amplitude_pct / 100
    conn.executemany(
        "INSERT INTO candles VALUES (?,60,?,?,?,?,?,?,1)",
        [(paire, maintenant - 60 * (n - k), 1.0, 1.0 + a, 1.0, 1.0, 50)
         for k in range(n)])
    conn.commit()


def test_la_devise_la_plus_longtemps_a_92_prend_la_place(conn, maintenant):
    _payouts(conn, maintenant, {
        BTC: 0.4, "OMRCNY_otc": 0.71, "USDMXN_otc": 0.6, "SARCNY_otc": 0.5,
        "ZARUSD_otc": 0.1, "USDINR_otc": 0.05,
        # Jamais une crypto, un métal, une action, une paire du marché réel,
        # une paire déjà suivie, ni une paire que la course ne joue pas.
        "ETHUSD_otc": 0.99, "XAGUSD_otc": 0.99, "#AAPL_otc": 0.99,
        "USDTRY": 0.99, "GBPUSD_otc": 0.99, "EURCHF_otc": 0.99})
    e = rp.remplacer(LISTE, conn, maintenant)
    assert e.paires == ("EURUSD_otc", "OMRCNY_otc", "GBPUSD_otc")
    assert e.remplacantes == {"OMRCNY_otc": BTC}
    [annonce] = e.annonces
    assert "<b>1 paire remplacée</b> (temps passé à 92 % sur 7 jours)\n" \
        "• BTCUSD (40 %) → <b>OMRCNY</b> (71 %)\n" in annonce
    assert "Ensuite au classement : USDMXN 60 %, SARCNY 50 %, ZARUSD 10 %.\n" \
        in annonce
    assert "5 heures de bougies" in annonce and "⚠" not in annonce
    assert annonce.endswith(
        "par ces 3 paires (touchez pour copier).\n"
        "<code>EURUSD_otc,OMRCNY_otc,GBPUSD_otc</code>")
    assert annonce.endswith(e.a_coller)
    garde = reglages.lire(conn, rp.CLE)[BTC]
    assert garde["par"] == "OMRCNY_otc" and garde["le"] == maintenant
    assert garde["part"] == pytest.approx(0.71, abs=0.01)


def test_une_part_vue_quelques_heures_ne_compte_pas(conn, maintenant):
    _payouts(conn, maintenant, {"USDMXN_otc": 0.3})
    _payouts(conn, maintenant - 1, {"USDBRL_otc": 1.0}, heures=10)
    assert rp.remplacer(LISTE, conn, maintenant).paires[1] == "USDMXN_otc"


def test_le_choix_ne_change_pas_au_demarrage_suivant(conn, maintenant):
    """Refait à chaque déploiement, il changerait de paire au gré des payouts
    et les bougies se fragmenteraient."""
    _payouts(conn, maintenant, {"OMRCNY_otc": 0.7, "USDMXN_otc": 0.6})
    premier = rp.remplacer(LISTE, conn, maintenant)
    _bougies(conn, maintenant, "OMRCNY_otc", 0.03)     # la stratégie la lit
    plus_tard = maintenant + SEMAINE
    _payouts(conn, plus_tard, {"OMRCNY_otc": 0.1, "USDMXN_otc": 0.9})
    second = rp.remplacer(LISTE, conn, plus_tard)
    assert second.paires == premier.paires
    assert second.remplacantes == {"OMRCNY_otc": BTC}
    assert second.annonces == (), "rien de nouveau à dire"
    assert second.a_coller == premier.a_coller != "", "/paires la redonne"


@pytest.mark.parametrize("amplitude", [0.0006, 0.0, 0.9])
def test_une_remplacante_inutile_cede_sa_place_a_son_tour(
        conn, maintenant, amplitude):
    """0,0006 % : la bougie médiane de BTCUSD_otc. À 0,9 %, c'est l'inverse :
    la tolérance ne toucherait plus rien."""
    _payouts(conn, maintenant, {"OMRCNY_otc": 0.7, "USDMXN_otc": 0.6,
                                "ZARUSD_otc": 0.5})
    assert rp.remplacer(LISTE, conn, maintenant).paires[1] == "OMRCNY_otc"
    _bougies(conn, maintenant, "OMRCNY_otc", amplitude, n=300)
    assert rp.remplacer(LISTE, conn, maintenant).paires[1] == "OMRCNY_otc", \
        "cinq heures ne suffisent pas à juger"
    _bougies(conn, maintenant - 300 * 60, "OMRCNY_otc", amplitude)
    e = rp.remplacer(LISTE, conn, maintenant)
    assert e.paires[1] == "USDMXN_otc"
    [annonce] = e.annonces
    assert "→ <b>USDMXN</b> (60 %)" in annonce
    assert "OMRCNY ne servait à rien non plus" in annonce
    assert "Ensuite au classement : ZARUSD 50 %." in annonce
    assert reglages.lire(conn, rp.CLE)[BTC]["par"] == "USDMXN_otc"
    assert rp.remplacer(LISTE, conn, maintenant).annonces == ()


def test_une_candidate_deja_connue_comme_inutile_est_sautee(conn, maintenant):
    _payouts(conn, maintenant, {"AEDCNY_otc": 0.9, "USDMXN_otc": 0.6})
    _bougies(conn, maintenant, "AEDCNY_otc", 0.0006)
    _bougies(conn, maintenant, "USDMXN_otc", 0.05)
    assert rp.remplacer(LISTE, conn, maintenant).paires[1] == "USDMXN_otc"


def test_ce_sont_les_dernieres_bougies_qui_jugent(conn, maintenant):
    """Une paire qui bougeait la semaine passée et ne bouge plus."""
    _bougies(conn, maintenant, "USDMXN_otc", 0.0006, n=rp.BOUGIES)
    _bougies(conn, maintenant - 60 * rp.BOUGIES, "USDMXN_otc", 0.05,
             n=2 * rp.BOUGIES)
    assert rp.ne_sert_a_rien(conn, "USDMXN_otc")


def test_les_remplacantes_ajoutees_a_la_main_ne_font_pas_d_abonnement_de_plus(
        conn, maintenant):
    """« Pour les ajouter sur Render » : ajoutées au bout, sans enlever les
    anciennes, elles feraient 32 abonnements avec trois nouvelles
    remplaçantes, le nombre que le broker a bloqué."""
    trois = ["OMRCNY_otc", "USDMXN_otc", "SARCNY_otc"]
    _payouts(conn, maintenant, {**dict(zip(trois, (0.7, 0.6, 0.5))),
                                "ZARUSD_otc": 0.4, "USDINR_otc": 0.3,
                                "USDPHP_otc": 0.2})
    ancienne = ("EURUSD_otc", BTC, ETH, "GBPUSD_otc", OR)
    e = rp.remplacer(ancienne, conn, maintenant)
    assert e.paires == ("EURUSD_otc", *trois[:2], "GBPUSD_otc", trois[2])
    e = rp.remplacer((*ancienne, *trois), conn, maintenant)
    assert e.paires == ("EURUSD_otc", "GBPUSD_otc", *trois)
    assert (e.remplacantes, e.annonces, e.a_coller) == ({}, (), "")


def test_les_trois_d_un_coup_et_une_deja_choisie(conn, maintenant,
                                                 monkeypatch):
    """Le 27/12, BTCUSD_otc a déjà la sienne : elle la garde, les deux autres
    prennent les suivantes, et le message donne les trois."""
    _payouts(conn, maintenant, {
        BTC: 0.12, ETH: 0.10, OR: 0.01, "OMRCNY_otc": 0.7, "USDMXN_otc": 0.6,
        "SARCNY_otc": 0.5, "ZARUSD_otc": 0.4})
    assert rp.remplacer(LISTE, conn, maintenant).paires[1] == "OMRCNY_otc"
    lectures = []
    vraies = rp.candidates
    monkeypatch.setattr(rp, "candidates", lambda *a: (
        lectures.append(a), vraies(*a))[1])
    liste = (OR, "EURUSD_otc", ETH, "GBPUSD_otc", BTC)
    e = rp.remplacer(liste, conn, maintenant + 60)
    assert e.paires == ("USDMXN_otc", "EURUSD_otc", "SARCNY_otc", "GBPUSD_otc",
                        "OMRCNY_otc")
    assert e.remplacantes == {"OMRCNY_otc": BTC, "USDMXN_otc": OR,
                              "SARCNY_otc": ETH}
    assert len(lectures) == 1, "une semaine de payouts ne se relit pas"
    [annonce] = e.annonces
    assert "🔁 <b>3 paires remplacées</b>" in annonce
    assert "• BTCUSD (12 %) → <b>OMRCNY</b> (70 %)\n" \
        "• ETHUSD (10 %) → <b>SARCNY</b> (50 %)\n" \
        "• XAUUSD (1 %) → <b>USDMXN</b> (60 %)\n" \
        "Ensuite au classement : ZARUSD 40 %.\n" in annonce
    assert f"par ces 5 paires (touchez pour copier).\n<code>" \
        f"{','.join(e.paires)}</code>" in annonce
    choix = reglages.lire(conn, rp.CLE)
    assert {v: c["par"] for v, c in choix.items()} == {
        BTC: "OMRCNY_otc", OR: "USDMXN_otc", ETH: "SARCNY_otc"}
    assert choix[BTC]["le"] == maintenant, "le premier choix n'est pas refait"
    assert choix[ETH]["part_retiree"] == pytest.approx(0.10, abs=0.01)
    # Au démarrage d'après, la même liste, sans rien redire.
    suivant = rp.remplacer(liste, conn, maintenant + 120)
    assert suivant.paires == e.paires and suivant.annonces == ()
    # Et une fois collée sur Render, plus rien à faire.
    assert rp.remplacer(e.paires, conn, maintenant).paires == e.paires


def test_une_place_vide_ne_se_colle_pas_sur_render(conn, maintenant):
    """Collée sans la paire en attente, la liste la perdrait pour de bon."""
    _payouts(conn, maintenant, {"OMRCNY_otc": 0.7})
    e = rp.remplacer((*LISTE, ETH, OR), conn, maintenant)
    assert e.paires == ("EURUSD_otc", "OMRCNY_otc", "GBPUSD_otc")
    [annonce] = e.annonces
    assert "→ <b>OMRCNY</b>" in annonce
    assert "⚠ <b>ETHUSD, XAUUSD : plus suivies, sans remplaçante.</b>" \
        in annonce
    assert "Render" not in annonce and e.a_coller == ""
    assert set(reglages.lire(conn, rp.CLE)) == {BTC}


def test_sans_releve_la_paire_inutile_sort_quand_meme(conn, maintenant):
    e = rp.remplacer(LISTE, conn, maintenant)
    assert e.paires == ("EURUSD_otc", "GBPUSD_otc")
    assert "BTCUSD : plus suivie, sans remplaçante" in e.annonces[0]
    assert "Pas encore assez de relevés" in e.annonces[0]
    assert reglages.lire(conn, rp.CLE) is None
    _payouts(conn, maintenant, {"USDMXN_otc": 0.6})
    assert rp.remplacer(LISTE, conn, maintenant).paires[1] == "USDMXN_otc"


def test_une_base_muette_n_empeche_pas_la_collecte(tmp_path, monkeypatch):
    monkeypatch.setattr(rp, "PAUSE_SEC", 0)
    essais = []

    def en_panne():
        essais.append(1)
        raise OSError("injoignable")
    e = asyncio.run(rp.au_demarrage(LISTE, en_panne))
    assert e.paires == ("EURUSD_otc", "GBPUSD_otc")
    assert "base n'a pas répondu" in e.annonces[0] and len(essais) == 2
    assert e.a_coller == ""

    def au_second_essai():
        if len(essais) == 2:
            return en_panne()
        c = open_read_write(tmp_path / "s.db")
        _payouts(c, int(time.time()), {"USDMXN_otc": 0.6})
        return c
    e = asyncio.run(rp.au_demarrage(LISTE, au_second_essai))
    assert e.paires[1] == "USDMXN_otc" and e.remplacantes


def test_une_base_qui_pend_non_plus(monkeypatch):
    monkeypatch.setattr(rp, "DELAI_SEC", 0.05)
    monkeypatch.setattr(rp, "PAUSE_SEC", 0)
    libre = threading.Event()

    def pendue():
        libre.wait(30)
        raise OSError("trop tard")

    async def demarrer():
        try:
            return await rp.au_demarrage(LISTE, pendue)
        finally:
            libre.set()
    debut = time.monotonic()
    assert asyncio.run(demarrer()).paires == ("EURUSD_otc", "GBPUSD_otc")
    assert time.monotonic() - debut < 10


def test_une_lecture_ratee_refait_tout_annonce_comprise(
        tmp_path, monkeypatch, maintenant):
    """Un choix gardé sans être annoncé ne serait jamais dit."""
    monkeypatch.setattr(rp, "PAUSE_SEC", 0)
    chemin = tmp_path / "s.db"
    c = open_read_write(chemin)
    _payouts(c, maintenant, {"OMRCNY_otc": 0.7, "USDMXN_otc": 0.6})
    c.close()
    vraie, appels = rp.ne_sert_a_rien, []

    def rate_une_fois(conn, paire):
        appels.append(paire)
        if appels == ["OMRCNY_otc", "USDMXN_otc"]:
            raise OSError("coupée")
        return vraie(conn, paire)
    monkeypatch.setattr(rp, "ne_sert_a_rien", rate_une_fois)
    e = asyncio.run(rp.au_demarrage(LISTE, lambda: open_read_write(chemin)))
    assert "→ <b>OMRCNY</b>" in e.annonces[0]


def test_sans_paire_a_remplacer_la_base_n_est_pas_ouverte():
    def interdit():
        raise AssertionError("aucune raison d'ouvrir la base")
    for liste in ((), ("EURUSD_otc", "SP500_otc")):
        e = asyncio.run(rp.au_demarrage(liste, interdit))
        assert (e.paires, e.remplacantes, e.annonces) == (liste, {}, ())


def test_paires_dit_qui_remplace_qui():
    from maxprofit.hosting.service import _paires
    superviseur = SimpleNamespace(collecteur=SimpleNamespace(
        subscribed=["EURUSD_otc", "USDMXN_otc"], cfg=None))
    texte = asyncio.run(_paires(superviseur, None, rp.Echange(
        ("EURUSD_otc", "USDMXN_otc"), {"USDMXN_otc": BTC},
        a_coller="Pour Render : <code>EURUSD_otc,USDMXN_otc</code>")))
    assert "• USDMXN_otc (remplace BTCUSD_otc)" in texte
    assert "• EURUSD_otc\n" in texte + "\n"
    assert texte.endswith(
        "\n\nPour Render : <code>EURUSD_otc,USDMXN_otc</code>")
    for echange in (None, rp.Echange(("EURUSD_otc",))):
        assert "Render" not in asyncio.run(_paires(superviseur, None, echange))


#: Le service, avec un faux Telegram : /paires est demandé en boucle, et
#: chaque message envoyé s'écrit sur une ligne de la sortie.
SERVICE = """
import asyncio, json, sys
from maxprofit.hosting import service, telegram

async def faux(self, methode, **params):
    if methode == "getUpdates":
        await asyncio.sleep(0.2)
        return [{"update_id": params["offset"] + 1,
                 "message": {"chat": {"id": 7}, "text": "/paires"}}]
    if methode == "sendMessage":
        print("ENVOI " + json.dumps(params["text"]), flush=True)

telegram.ClientTelegram._appeler = faux
sys.exit(service.main())
"""


def test_le_service_demarre_avec_la_remplacante(tmp_path):
    """De bout en bout, sur la source simulée : la liste de Render contient
    les trois paires, celle que le service suit ne les contient plus, et les
    noms à coller arrivent sur Telegram."""
    base = tmp_path / "m.db"
    c = open_read_write(base)
    _payouts(c, int(time.time()), {"USDMXN_otc": 0.6, "SARCNY_otc": 0.5,
                                   "OMRCNY_otc": 0.4, BTC: 0.2})
    c.close()
    propre = {k: v for k, v in os.environ.items()
              if not k.startswith(("DATABASE_URL", "TELEGRAM", "TURSO",
                                   "PAIRES", "PLAN"))}
    # Hors du dépôt : le service relit le `.env` du répertoire courant, qui
    # sur le PC rendrait les vraies DATABASE_URL écartées ci-dessus.
    fini = subprocess.run(
        [sys.executable, "-c", SERVICE, "--source", "sim",
         "--db", str(base), "--min-payout", "80", "--duration", "2"],
        cwd=tmp_path, timeout=60, capture_output=True, text=True,
        env={**propre, "PORT": "0", "PAIRES_EN_PLUS": "", "PLAN_DEMO": "0",
             "TELEGRAM_BOT_TOKEN": "faux", "TELEGRAM_CHAT_ID": "7",
             # L'annuaire des opérateurs s'écrit à côté de ce fichier : sans
             # lui, à la racine du projet, un faux admin dans le vrai annuaire.
             "POCKET_OPTION_SESSION_FILE": str(tmp_path / "session.json"),
             "PYTHONPATH": str(Path(__file__).resolve().parents[1]),
             "PAIRES_FIXES": "SIM0_otc,BTCUSD_otc,SIM1_otc,ETHUSD_otc,"
                             "XAUUSD_otc"})
    assert fini.returncode == 0, fini.stdout[-3000:] + fini.stderr[-3000:]
    assert "(séries continues) : SIM0_otc, USDMXN_otc, SIM1_otc, " \
        "SARCNY_otc, OMRCNY_otc\n" in fini.stdout, fini.stdout[-3000:]
    envois = [json.loads(l.removeprefix("ENVOI "))
              for l in fini.stdout.splitlines() if l.startswith("ENVOI ")]
    coller = ("<code>SIM0_otc,USDMXN_otc,SIM1_otc,SARCNY_otc,OMRCNY_otc"
              "</code>")
    annonce, = [e for e in envois if e.startswith("🔁 <b>3 paires")]
    paires = [e for e in envois if "paire(s) suivie(s)" in e][-1]
    for nom in ("USDMXN", "SARCNY", "OMRCNY"):
        assert f"→ <b>{nom}</b>" in annonce
    assert annonce.endswith(coller) and paires.endswith(coller)
    assert (tmp_path / "operateurs.json").exists()
    c = open_read_write(base)
    assert reglages.lire(c, rp.CLE)[BTC]["par"] == "USDMXN_otc"
    c.close()
