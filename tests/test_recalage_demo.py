"""La règle du recalage jouée en ordres démo à côté de la course."""

import calendar
import copy

from maxprofit.execution.journal import Execution, JournalExecution
from maxprofit.live import recalage as R

LUNDI = calendar.timegm((2026, 12, 14, 0, 0, 0))
JOUR = 86400
FIXES = {"2026-12-11": {"USD": 1.10, "JPY": 165.0}}


class FauxCourtier:
    def __init__(self, accepter=True):
        self.accepter = accepter
        self.places = []
        self.issues = {}

    def placer(self, pair, sens, expiration_sec, mise=None):
        n = len(self.places)
        ex = Execution(pair=pair, sens=sens, mise=mise, signal_ts_ms=LUNDI * 1000,
                       prix_attendu=1.122, payout_flux_pct=92.0,
                       expiration_sec=expiration_sec, clic_ts_ms=LUNDI * 1000,
                       accepte=self.accepter,
                       accepte_ts_ms=LUNDI * 1000 if self.accepter else None,
                       order_id=f"r{n}" if self.accepter else None,
                       refus=None if self.accepter else "expiration refusée")
        self.places.append(ex)
        return ex

    def issue_dans_l_historique(self, ex):
        return self.issues.get(ex.order_id)


def _recalage(tmp_path, courtier, points, payout=92, prix=1.122, alertes=None):
    alertes = alertes if alertes is not None else []
    journal = JournalExecution(tmp_path / "j.db", campagne=R.CAMPAGNE)
    pay = {p: {min(s): payout} for p, s in points.items()}
    return R.RecalageDemo(
        courtier, journal, alertes.append,
        lire_points=lambda depuis: (points, pay),
        dernier_prix=lambda p, t: prix, lire_fixes=lambda t: FIXES), journal


def _en_retard(jours=12.0):
    """EURUSD_otc : dernière fermeture il y a `jours` jours, historique de 20 j."""
    debut = int(LUNDI - jours * JOUR)
    return {"EURUSD_otc": {LUNDI - 20 * JOUR: True, debut: False,
                           debut + 3 * 3600: True}}


def test_entre_sur_un_actif_en_retard_et_vers_le_cours_bce(tmp_path):
    courtier, alertes = FauxCourtier(), []
    rec, journal = _recalage(tmp_path, courtier, _en_retard(), alertes=alertes)
    rec.tour(LUNDI + 300)
    assert len(courtier.places) == 1
    ex = courtier.places[0]
    # OTC 2 % au-dessus du cours BCE (1,10) : on parie la baisse, 1 $, 4 h.
    assert (ex.pair, ex.sens, ex.mise, ex.expiration_sec) == \
        ("EURUSD_otc", "put", 1.0, 4 * 3600)
    assert journal.en_vol()[0].order_id == "r0"
    assert "Recalage démo" in alertes[-1] and "+2.00 %" in alertes[-1]
    # Même heure, même paire : pas de second ordre ; 4 h d'écart exigées.
    rec.tour(LUNDI + 600)
    rec.tour(LUNDI + 3 * 3600 + 300)
    assert len(courtier.places) == 1


def test_n_entre_pas_hors_de_la_regle(tmp_path):
    for points, payout, quand in (
            (_en_retard(9.0), 92, LUNDI + 300),          # trop récent
            (_en_retard(12.0), 80, LUNDI + 300),         # payout sous le plafond
            (_en_retard(12.0), 92, LUNDI + 2 * JOUR + 300),  # mercredi
            (_en_retard(12.0), 92, LUNDI + 25 * 60)):    # trop loin de l'heure
        courtier = FauxCourtier()
        dossier = tmp_path / f"{quand}-{payout}"
        dossier.mkdir()
        rec, _ = _recalage(dossier, courtier, points, payout=payout)
        rec.tour(quand)
        assert courtier.places == [], (payout, quand)


def test_denoue_sans_attendre_et_dit_si_l_actif_a_ferme(tmp_path):
    courtier, alertes = FauxCourtier(), []
    points = _en_retard()
    rec, journal = _recalage(tmp_path, courtier, points, alertes=alertes)
    rec.tour(LUNDI + 300)
    # Fermeture de recalage pendant l'ordre, puis issue chez le broker.
    points["EURUSD_otc"].update({LUNDI + 3600: False, LUNDI + 3600 + 3 * 3600: True})
    rec.tour(LUNDI + 3 * 3600)                      # avant l'échéance : rien
    assert journal.en_vol()
    resolu = copy.copy(courtier.places[0])
    resolu.resultat, resolu.profit = "win", 0.92
    resolu.prix_entree, resolu.prix_sortie = 1.122, 1.10
    courtier.issues["r0"] = resolu
    rec.tour(LUNDI + 4 * 3600 + 300)
    assert journal.en_vol() == []
    assert "win" in alertes[-1] and "FERMÉ pendant l'ordre" in alertes[-1]
    assert "1 ordre(s), 0 en vol, 1/1 gagné(s)" in rec.ligne()


def test_un_refus_est_journalise_et_signale(tmp_path):
    courtier, alertes = FauxCourtier(accepter=False), []
    rec, journal = _recalage(tmp_path, courtier, _en_retard(), alertes=alertes)
    rec.tour(LUNDI + 300)
    assert len(courtier.places) == 1 and journal.en_vol() == []
    assert "REFUSÉ" in alertes[-1]


def test_une_erreur_ne_remonte_jamais(tmp_path):
    class Casse(FauxCourtier):
        def placer(self, *a, **k):
            raise RuntimeError("socket fermé")
    alertes = []
    rec, _ = _recalage(tmp_path, Casse(), _en_retard(), alertes=alertes)
    rec.tour(LUNDI + 300)
    assert "socket fermé" in alertes[-1]


def test_interrupteur(monkeypatch):
    monkeypatch.delenv("RECALAGE_DEMO", raising=False)
    assert R.recalage_actif()
    monkeypatch.setenv("RECALAGE_DEMO", "0")
    assert not R.recalage_actif()


def test_les_paires_d_extension_sont_jouees_et_marquees(tmp_path):
    """CHFNOK_otc et EURHUF_otc, ancrage vérifié le 14/12 : jouées en démo,
    marquées « extension », hors de l'univers figé du jugement."""
    assert "CHFNOK_otc" in R.EXTENSION and "CHFNOK_otc" not in R.UNIVERS
    debut = int(LUNDI - 12 * JOUR)
    points = {"CHFNOK_otc": {LUNDI - 20 * JOUR: True, debut: False,
                             debut + 3 * 3600: True}}
    fixes = {"2026-12-11": {"CHF": 0.94, "NOK": 11.7}}
    courtier = FauxCourtier()
    journal = JournalExecution(tmp_path / "j.db", campagne=R.CAMPAGNE)
    vrai = 11.7 / 0.94
    rec = R.RecalageDemo(courtier, journal, lambda m: None,
                         lire_points=lambda d: (points, {"CHFNOK_otc": {LUNDI - 20 * JOUR: 92}}),
                         dernier_prix=lambda p, t: vrai * 1.30, lire_fixes=lambda t: fixes)
    rec.tour(LUNDI + 300)
    assert [(e.pair, e.sens) for e in courtier.places] == [("CHFNOK_otc", "put")]
    assert journal.en_vol()[0].brut["contexte"]["extension"] == 1.0
