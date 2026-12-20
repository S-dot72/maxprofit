"""Le pool de bases : choisir l'active, tenir la relève à jour, basculer."""

import pytest

from maxprofit.store.pool import (
    ENV_RELEVE, EtatBase, bases_du_pool, choisir, choisir_au_demarrage,
    synchroniser)

U = "postgresql://u:p@{}.neon.tech/db"


# --- le choix ---------------------------------------------------------------

def test_le_pool_reunit_DATABASE_URL_et_ses_variantes_sans_doublon():
    env = {"DATABASE_URL": U.format("a"), "DATABASE_URL_AUTUMN": U.format("b"),
           "DATABASE_URL_COPIE": U.format("a"), "TURSO_DATABASE_URL": "libsql://x",
           ENV_RELEVE: U.format("c"), "AUTRE": U.format("d")}
    assert [n for n, _ in bases_du_pool(env)] == [
        "DATABASE_URL", "DATABASE_URL_AUTUMN"]


def test_l_active_est_la_joignable_la_PLUS_A_JOUR():
    """C'est là que la production écrivait. Une base bloquée est écartée."""
    etats = [EtatBase("A", "a", False, quota_epuise=True),
             EtatBase("B", "b", True, derniere_ts=100),
             EtatBase("C", "c", True, derniere_ts=300),
             EtatBase("D", "d", True, derniere_ts=None)]
    active, releve = choisir(etats)
    assert active.nom == "C"
    assert releve.nom == "B", "la relève : la plus à jour des autres"


def test_a_egalite_on_ne_bascule_pas_sans_raison():
    etats = [EtatBase("A", "a", True, derniere_ts=100),
             EtatBase("B", "b", True, derniere_ts=100)]
    assert choisir(etats, actuelle="b")[0].nom == "B"


def test_aucune_base_joignable_ne_touche_a_rien():
    env = {"DATABASE_URL": U.format("a"), "DATABASE_URL_B": U.format("b")}
    sonde = lambda n, u: EtatBase(n, u, False, quota_epuise=True)
    active, releve, _ = choisir_au_demarrage(env, sonde)
    assert active is None and env["DATABASE_URL"] == U.format("a")


def test_au_demarrage_la_base_EPUISEE_est_remplacee_par_la_releve():
    """Le scénario visé : la base active a atteint son quota, le service
    redémarre, et c'est la relève — la plus à jour des joignables — qui prend
    la place, sans qu'un humain change quoi que ce soit."""
    env = {"DATABASE_URL": U.format("epuisee"),
           "DATABASE_URL_AUTUMN": U.format("releve"),
           "DATABASE_URL_VIEILLE": U.format("vieille")}
    def sonde(nom, url):
        if "epuisee" in url:
            return EtatBase(nom, url, False, quota_epuise=True)
        return EtatBase(nom, url, True,
                        derniere_ts=900 if "releve" in url else 100)
    active, releve, _ = choisir_au_demarrage(env, sonde)
    assert env["DATABASE_URL"] == U.format("releve")
    assert env[ENV_RELEVE] == U.format("vieille")


def test_sans_pool_rien_ne_change():
    env = {"DATABASE_URL": U.format("a")}
    assert choisir_au_demarrage(env, sonde=lambda *a: 1 / 0)[0] is None
    assert env == {"DATABASE_URL": U.format("a")}


# --- la synchronisation -----------------------------------------------------

@pytest.fixture
def deux_bases(tmp_path, monkeypatch):
    for nom in ("DATABASE_URL", "TURSO_DATABASE_URL", "TURSO_AUTH_TOKEN"):
        monkeypatch.delenv(nom, raising=False)
    from maxprofit.store.db import open_read_write
    a = open_read_write(tmp_path / "active.db")
    b = open_read_write(tmp_path / "releve.db")
    yield a, b
    a.close()
    b.close()


def _bougie(conn, ts, close=1.1, complete=1):
    conn.execute(
        "INSERT INTO candles (pair, tf_sec, ts_sec, open, high, low, close, "
        "tick_count, complete) VALUES ('EURUSD_otc', 60, ?, 1.1, 1.2, 1.0, ?, "
        "30, ?) ON CONFLICT (pair, tf_sec, ts_sec) DO UPDATE SET "
        "close = excluded.close, complete = excluded.complete",
        (ts, close, complete))


def _ordre(conn, ts_ms, resultat=None, profit=None):
    conn.execute(
        "INSERT INTO executions (campagne, pair, sens, mise, signal_ts_ms, "
        "prix_attendu, payout_flux_pct, expiration_sec, clic_ts_ms, accepte, "
        "resultat, profit, brut) VALUES ('c', 'EURUSD_otc', 'call', 1.5, ?, "
        "1.1, 92, 900, ?, 1, ?, ?, '{}')", (ts_ms, ts_ms, resultat, profit))


def _n(conn, table):
    return conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]


def test_une_RELEVE_vide_recoit_tout(deux_bases):
    active, releve = deux_bases
    for k in range(5):
        _bougie(active, 1790000040 + 86400 * k)      # sur cinq jours
    synchroniser(active, releve, journal=lambda *_: None)
    assert _n(releve, "candles") == 5


def test_les_passes_suivantes_ne_versent_que_le_NOUVEAU(deux_bases):
    active, releve = deux_bases
    _bougie(active, 1790000040)
    synchroniser(active, releve, journal=lambda *_: None)
    _bougie(active, 1790000100)
    synchroniser(active, releve, journal=lambda *_: None)
    synchroniser(active, releve, journal=lambda *_: None)
    assert _n(releve, "candles") == 2, "sans doublon"


def test_une_bougie_COMPLETEE_apres_coup_est_mise_a_jour(deux_bases):
    """Une bougie s'écrit par morceaux pendant sa minute : la relève ne doit
    pas garder la version incomplète."""
    active, releve = deux_bases
    _bougie(active, 1790000040, close=1.10, complete=0)
    synchroniser(active, releve, journal=lambda *_: None)
    _bougie(active, 1790000040, close=1.15, complete=1)
    synchroniser(active, releve, journal=lambda *_: None)
    close, complete = releve.execute(
        "SELECT close, complete FROM candles").fetchone()
    assert (close, complete) == (pytest.approx(1.15), 1)


def test_un_ordre_DENOUE_apres_coup_est_mis_a_jour(deux_bases):
    """Un ordre est écrit avant son départ, puis complété à son dénouement :
    une relève qui ne recopierait que les nouveaux ordres garderait un ordre
    sans résultat — et le solde, qui se dérive du journal, serait faux."""
    active, releve = deux_bases
    _ordre(active, 1790000000000)
    synchroniser(active, releve, journal=lambda *_: None)
    active.execute("UPDATE executions SET resultat = 'win', profit = 1.38")
    synchroniser(active, releve, journal=lambda *_: None)
    assert _n(releve, "executions") == 1
    assert tuple(releve.execute(
        "SELECT resultat, profit FROM executions").fetchone()) == (
        "win", pytest.approx(1.38))


def test_la_configuration_de_campagne_suit(deux_bases):
    active, releve = deux_bases
    active.execute("INSERT INTO reglages (cle, valeur, maj_ts_sec) VALUES "
                   "('configuration', '{\"campagne\": \"x\"}', 10)")
    synchroniser(active, releve, journal=lambda *_: None)
    assert '"x"' in releve.execute("SELECT valeur FROM reglages").fetchone()[0]


# --- le signal de quota -----------------------------------------------------

def test_un_refus_pour_QUOTA_declenche_le_rappel(monkeypatch):
    from maxprofit.store import postgres
    vus = []
    monkeypatch.setattr(postgres, "QUAND_QUOTA_EPUISE",
                        lambda url, texte: vus.append(url))
    postgres._signaler_quota(Exception(
        "ERROR: Your account or project has exceeded the quota."), "u1")
    postgres._signaler_quota(Exception("connection refused"), "u2")
    assert vus == ["u1"], "seul le refus de quota déclenche la bascule"


# --- la rotation, vue du service ---------------------------------------------

from maxprofit.hosting.rotation import Rotation  # noqa: E402


def _rotation(releve_joignable=True, **kw):
    active = EtatBase("DATABASE_URL", U.format("active"), True, derniere_ts=9)
    releve = EtatBase("DATABASE_URL_B", U.format("releve"), True, derniere_ts=5)
    sonde = lambda n, u: EtatBase(n, u, releve_joignable)
    rot = Rotation(active, releve, sonde=sonde, **kw)
    rot.alertes, rot.arrets = [], []
    rot.alerter = rot.alertes.append
    rot.arreter = lambda: rot.arrets.append(1)
    return rot


def test_le_quota_de_l_ACTIVE_fait_basculer_UNE_fois():
    rot = _rotation()
    for _ in range(3):              # plusieurs fils voient le même refus
        rot.quota_epuise(rot.active.url, "exceeded the quota")
    assert rot.arrets == [1]
    assert len(rot.alertes) == 1 and "Bascule" in rot.alertes[0]


def test_sans_releve_JOIGNABLE_on_ne_s_arrete_pas():
    """Redémarrer retomberait sur la base bloquée, en boucle."""
    rot = _rotation(releve_joignable=False)
    rot.quota_epuise(rot.active.url, "exceeded the quota")
    assert rot.arrets == [] and "aucune base de relève" in rot.alertes[0]


def test_le_quota_de_la_RELEVE_alerte_sans_basculer():
    rot = _rotation()
    rot.quota_epuise(rot.releve.url, "exceeded the quota")
    rot.quota_epuise(rot.releve.url, "exceeded the quota")
    assert rot.arrets == [] and len(rot.alertes) == 1


def test_une_synchro_en_echec_ne_leve_pas_et_se_voit_dans_etat():
    def ouvrir(url, ecriture):
        raise RuntimeError("timeout")
    rot = _rotation(ouvrir=ouvrir)
    assert rot.synchroniser_une_fois() is False
    assert "synchro en échec" in rot.resume()


def test_une_synchro_reussie_se_date(deux_bases):
    a, b = deux_bases

    class _Sans:                    # le test garde la main sur la fermeture
        def __init__(self, c): self.c = c
        def __getattr__(self, n): return getattr(self.c, n)
        def close(self): pass
    t = [1000.0]
    rot = _rotation(ouvrir=lambda url, ecriture: _Sans(
        a if "active" in url else b), horloge=lambda: t[0])
    _bougie(a, 1790000040)
    assert rot.synchroniser_une_fois() is True
    t[0] += 600
    assert "synchro il y a 10 min" in rot.resume()
    assert _n(b, "candles") == 1


def test_sans_releve_l_etat_dit_pourquoi_pour_chaque_base():
    """Le 02/12, /etat disait « aucune relève » sans dire pourquoi, alors
    qu'une base neuve venait d'être ajoutée sur Render : la raison de
    chaque base se lit désormais dans /etat, sans secret."""
    env = {"DATABASE_URL": U.format("active"),
           "DATABASE_URL_WINTER": U.format("pleine"),
           "DATABASE_URL_DECEMBRE": U.format("neuve")}
    import maxprofit.store.pool as pool_mod
    def sonde(nom, url):
        if "pleine" in url:
            return EtatBase(nom, url, False, quota_epuise=True,
                            derniere_ts=5, raison="pleine (1010 Mo)")
        if "neuve" in url:
            return EtatBase(nom, url, False, raison=(
                'connection to server at "ep-neuve.neon.tech" failed: FATAL: '
                'password authentication failed for user "x" '
                "postgresql://u:secret@ep-neuve.neon.tech/db password=secret"))
        return EtatBase(nom, url, True, derniere_ts=9)
    ancien = pool_mod.sonder
    pool_mod.sonder = sonde
    try:
        rot = Rotation.au_demarrage(env)
    finally:
        pool_mod.sonder = ancien
    assert rot.active.hote == "active" and rot.releve is None
    ligne = rot.resume()
    assert "⚠ aucune relève — au démarrage : " in ligne
    assert "DATABASE_URL_WINTER (pleine) pleine (1010 Mo)" in ligne
    assert "DATABASE_URL_DECEMBRE (neuve) injoignable : " in ligne
    assert "password authentication failed" in ligne
    assert "secret" not in ligne and "u:" not in ligne
    assert "DATABASE_URL_&lt;NOM&gt;" in ligne
    # Avec une relève joignable, rien ne change.
    rot.releve = rot.etats[0]
    assert "au démarrage" not in rot.resume()


def test_au_demarrage_la_bascule_est_annoncee():
    env = {"DATABASE_URL": U.format("epuisee"),
           "DATABASE_URL_B": U.format("neuve"),
           "DATABASE_URL_C": U.format("vieille")}
    import maxprofit.store.pool as pool_mod
    def sonde(nom, url):
        if "epuisee" in url:
            return EtatBase(nom, url, False, quota_epuise=True)
        return EtatBase(nom, url, True, derniere_ts=9 if "neuve" in url else 1)
    ancien = pool_mod.sonder
    pool_mod.sonder = sonde
    try:
        rot = Rotation.au_demarrage(env)
    finally:
        pool_mod.sonder = ancien
    assert rot.active.hote == "neuve" and rot.releve.hote == "vieille"
    assert "epuisee → <b>neuve</b>" in rot.message_de_demarrage()


def test_la_CAMPAGNE_passe_avant_les_series():
    """Une source qui tombe en cours de copie ne doit pas emporter les ordres :
    les bougies se recollectent, une campagne non."""
    from maxprofit.store.fusion import ORDRE
    for petite in ("executions", "plan_etat", "reglages"):
        assert ORDRE.index(petite) < ORDRE.index("candles")
    assert ORDRE.index("executions") < ORDRE.index("plan_etat")         < ORDRE.index("reglages")


def test_la_synchro_copie_la_campagne_avant_les_bougies(deux_bases):
    active, releve = deux_bases
    _ordre(active, 1790000000000)
    _bougie(active, 1790000040)
    vues = []
    import maxprofit.store.pool as pool_mod
    vraie = pool_mod._synchroniser_serie
    def espion(source, cible, table, *a):
        vues.append((table, _n(cible, "executions")))
        return vraie(source, cible, table, *a)
    pool_mod._synchroniser_serie = espion
    try:
        synchroniser(active, releve, journal=lambda *_: None)
    finally:
        pool_mod._synchroniser_serie = vraie
    assert vues[0] == ("candles", 1), "l'ordre était déjà copié"


def test_une_URL_collee_avec_sa_commande_psql_est_reconnue():
    """La console Neon affiche `psql 'postgresql://…'` : collée telle quelle
    sur Render, elle était écartée et le service restait sur la base bloquée."""
    env = {"DATABASE_URL": U.format("a"),
           "DATABASE_URL_AUTUMN": "  psql '" + U.format("b") + "' "}
    assert bases_du_pool(env)[1] == ("DATABASE_URL_AUTUMN", U.format("b"))


def test_une_base_qui_flanche_pendant_la_sonde_est_injoignable():
    class _Coupee:
        def execute(self, *a): raise RuntimeError("SSL connection closed")
        def close(self): pass
    from maxprofit.store.pool import sonder
    assert sonder("X", "u", ouvrir=lambda url: _Coupee()).joignable is False


def test_une_base_PLEINE_est_ecartee_comme_une_base_epuisee(monkeypatch):
    """winter-dawn, 27/11 : joignable, mais 1 Go atteint — chaque écriture
    échouait en `DiskFull`, et le pool la gardait parce qu'elle était la plus
    à jour."""
    import maxprofit.store.pool as pool_mod
    monkeypatch.setattr(pool_mod.postgres, "est_postgres", lambda c: True)
    monkeypatch.setattr(pool_mod, "_tables", lambda c: {"candles"})

    class _Pleine:
        def execute(self, sql, *a):
            valeur = 1700 if "MAX" in sql else 1000 * 1024 ** 2
            return type("R", (), {"fetchone": lambda s: (valeur,)})()
        def close(self): pass
    e = pool_mod.sonder("W", "u", ouvrir=lambda url: _Pleine())
    assert not e.joignable and e.quota_epuise and e.raison.startswith("pleine")


def test_un_refus_DISK_FULL_a_l_ecriture_declenche_la_bascule(monkeypatch):
    from maxprofit.store import postgres
    vus = []
    monkeypatch.setattr(postgres, "QUAND_QUOTA_EPUISE",
                        lambda url, texte: vus.append(url))
    postgres._signaler_quota(Exception(
        "could not extend file because project size limit (1024 MB) has "
        "been exceeded"), "u1")
    assert vus == ["u1"]


# --- la base neuve et la base pleine (30/11) -----------------------------------

def test_une_base_NEUVE_ne_recoit_que_les_derniers_jours(deux_bases):
    """L'historique entier (856 Mo le 27/11) remplirait une base gratuite de
    1 Go dès sa première passe : les grandes séries n'y versent que leurs
    derniers jours ; les ordres et l'uptime, tout. Les passes suivantes
    reprennent au fil de l'eau."""
    from maxprofit.store.pool import FENETRE_NEUVE_SEC
    active, releve = deux_bases
    debut = 1790000040
    jours = [debut + 86400 * k for k in range(10)]
    for ts in jours:
        _bougie(active, ts)
        _ordre(active, ts * 1000)
        active.execute("INSERT INTO uptime (ts_sec, n_pairs) VALUES (?, 20)",
                       (ts,))
        active.execute("INSERT INTO payouts (ts_sec, pair, payout_pct, "
                       "is_open) VALUES (?, 'EURUSD_otc', 92, 1)", (ts,))
        active.execute("INSERT INTO tick_paths (pair, minute_sec, n_ticks, "
                       "echelle, chemin) VALUES ('EURUSD_otc', ?, 1, 5, ?)",
                       (ts // 60 * 60, b"x"))
    synchroniser(active, releve, journal=lambda *_: None)
    gardes = [ts for ts in jours if ts >= jours[-1] - FENETRE_NEUVE_SEC]
    assert len(gardes) == 8
    for table, colonne in (("candles", "ts_sec"), ("payouts", "ts_sec"),
                           ("tick_paths", "minute_sec")):
        assert sorted(r[0] for r in releve.execute(
            f"SELECT {colonne} FROM {table}").fetchall()) == [
            ts // 60 * 60 if table == "tick_paths" else ts for ts in gardes]
    assert _n(releve, "executions") == 10 and _n(releve, "uptime") == 10
    _bougie(active, jours[-1] + 60)
    synchroniser(active, releve, journal=lambda *_: None)
    assert _n(releve, "candles") == 9, "la suite, sans rien de plus ancien"


def test_une_base_PLEINE_garde_la_main_tant_que_la_neuve_n_est_pas_a_jour():
    """Sans cela, une base neuve encore vide deviendrait l'active au premier
    redémarrage après les 950 Mo, et la course repartirait sans son état."""
    pleine = EtatBase("P", "p", False, quota_epuise=True,
                      derniere_ts=100_000, raison="pleine (960 Mo)")
    vieille = EtatBase("W", "w", False, quota_epuise=True,
                       derniere_ts=50_000, raison="pleine (1024 Mo)")
    vide = EtatBase("N", "n", True, derniere_ts=None)
    assert choisir([vieille, pleine, vide]) == (pleine, vide)
    en_retard = EtatBase("N", "n", True, derniere_ts=100_000 - 3601)
    assert choisir([pleine, en_retard]) == (pleine, en_retard)
    a_jour = EtatBase("N", "n", True, derniere_ts=100_000 - 1200)
    assert choisir([pleine, a_jour]) == (a_jour, None)
    assert choisir([vieille, pleine]) == (pleine, None)
    # Une base bloquée par le quota de calcul reste écartée.
    epuisee = EtatBase("Q", "q", False, quota_epuise=True,
                       derniere_ts=200_000)
    assert choisir([epuisee, a_jour]) == (a_jour, None)


def test_au_demarrage_la_neuve_suit_la_pleine_puis_prend_la_main():
    env = {"DATABASE_URL": U.format("pleine"),
           "DATABASE_URL_NEUVE": U.format("neuve")}
    neuve = {"ts": None}
    # Une pleine qui écrivait il y a une minute : elle est à jour (20/12 :
    # une pleine PÉRIMÉE, elle, ne garde plus la main).
    import time as _time
    t = int(_time.time()) - 60

    def sonde(nom, url):
        if "pleine" in url:
            return EtatBase(nom, url, False, quota_epuise=True,
                            derniere_ts=t, raison="pleine (960 Mo)")
        return EtatBase(nom, url, True, derniere_ts=neuve["ts"])
    choisir_au_demarrage(env, sonde)
    assert env["DATABASE_URL"] == U.format("pleine")
    assert env[ENV_RELEVE] == U.format("neuve")
    neuve["ts"] = t - 600                       # la relève a été synchronisée
    choisir_au_demarrage(env, sonde)
    assert env["DATABASE_URL"] == U.format("neuve") and ENV_RELEVE not in env


def test_une_base_pleine_et_perimee_ne_reprend_pas_la_main():
    """20/12 : gentle-night bloquée sans relève ; summer-meadow, pleine et
    vieille de plusieurs semaines, a repris la main avec le plan d'octobre."""
    maintenant = 2_000_000
    vieille = EtatBase("S", "s", False, quota_epuise=True,
                       derniere_ts=maintenant - 30 * 86400, raison="pleine (957 Mo)")
    vide = EtatBase("B2", "b2", True, derniere_ts=None)
    vide2 = EtatBase("B3", "b3", True, derniere_ts=None)
    active, releve = choisir([vieille, vide, vide2], maintenant=maintenant)
    assert active.nom in ("B2", "B3") and releve is not None and releve.nom != active.nom
    # Pleine mais à jour : elle garde la main, comme avant.
    fraiche = EtatBase("P", "p", False, quota_epuise=True,
                       derniere_ts=maintenant - 600, raison="pleine (960 Mo)")
    assert choisir([fraiche, vide], maintenant=maintenant) == (fraiche, vide)


def test_une_releve_non_synchronisee_est_signalee_sans_harceler():
    """20/12 : « il faut impérativement une relève » — et qu'elle suive."""
    temps = {"t": 1_000_000.0}
    def ouvrir(url, ecriture=False):
        raise RuntimeError("connexion refusée")
    rot = _rotation(ouvrir=ouvrir, horloge=lambda: temps["t"])
    assert rot.synchroniser_une_fois() is False
    rot._signaler_une_synchro_en_retard()
    assert len(rot.alertes) == 1 and "non synchronisée" in rot.alertes[0]
    assert "connexion refusée" in rot.alertes[0]
    temps["t"] += 3600
    rot._signaler_une_synchro_en_retard()
    assert len(rot.alertes) == 1, "une fois toutes les six heures"
    temps["t"] += 6 * 3600
    rot._signaler_une_synchro_en_retard()
    assert len(rot.alertes) == 2
    # Synchronisée il y a peu : rien à dire.
    rot.derniere_synchro = temps["t"] - 600
    temps["t"] += 7 * 3600
    rot.derniere_synchro = temps["t"] - 600
    rot._signaler_une_synchro_en_retard()
    assert len(rot.alertes) == 2
