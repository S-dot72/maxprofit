"""
Le bot d'exploitation et le renouvellement du jeton, sans réseau.

Trois choses comptent ici, et ce sont les trois qu'un test doit protéger.

**La liste blanche.** `TELEGRAM_CHAT_ID` n'est pas une destination, c'est une
autorisation. Sans elle, quiconque découvre le bot peut lui injecter un SSID —
c'est-à-dire détourner la collecte vers un autre compte — ou lire l'état de
l'infrastructure. C'est la faille la plus grave que ce module puisse avoir.

**L'effacement du jeton.** Un SSID envoyé par Telegram reste dans l'historique
de la conversation. Le bot doit effacer le message, et l'effacer AVANT de
répondre.

**La reprise de la collecte.** Tout ceci ne sert à rien si un jeton reçu ne
relance pas effectivement le collecteur.
"""

from __future__ import annotations

import asyncio

import pytest

from maxprofit.core.errors import BotError
from pathlib import Path

from maxprofit.hosting.telegram import BotExploitation, ClientTelegram

CHAT = "12345"
INTRUS = "99999"
JETON_VALIDE = '42["auth",{"session":"abc","isDemo":1,"uid":1,"platform":2}]'


class FauxClient:
    """Enregistre ce qui aurait été envoyé, sans réseau."""

    def __init__(self):
        self.envoyes: list[tuple[str, str]] = []
        self.effaces: list[tuple[str, int]] = []

    async def envoyer(self, chat_id, texte, clavier=None):
        self.envoyes.append((str(chat_id), texte))

    async def effacer(self, chat_id, message_id):
        self.effaces.append((str(chat_id), message_id))


def _message(texte: str, chat: str = CHAT, message_id: int = 7) -> dict:
    return {"message": {"chat": {"id": chat}, "text": texte,
                        "message_id": message_id}}


def _annuaire(tmp, inscrits=((CHAT, "admin"),)):
    from maxprofit.hosting.operateurs import Annuaire, Role

    a = Annuaire(tmp / "operateurs.json")
    for chat, role in inscrits:
        a.inscrire(chat, Role(role))
    return a


def _bot(client, *, etat="état", installer=None, annuaire=None, paires=None):
    async def _etat():
        return etat

    async def _installer(jeton):
        if installer is None:
            return f"installé:{jeton[:12]}"
        return await installer(jeton)

    async def _paires():
        return paires or "paires"

    if annuaire is None:
        import tempfile
        annuaire = _annuaire(Path(tempfile.mkdtemp()))
    return BotExploitation(client, annuaire, etat=_etat,
                           installer_jeton=_installer, paires=_paires)


def _traiter(bot, message):
    asyncio.run(bot._traiter(message["message"]))


# --------------------------------------------------------------------------- #
# Liste blanche
# --------------------------------------------------------------------------- #

def test_un_chat_non_autorise_est_ignore(caplog):
    """LE test de ce fichier.

    Sans cette vérification, n'importe qui découvrant le bot pourrait lui
    envoyer un SSID et détourner la collecte vers son propre compte."""
    client = FauxClient()
    bot = _bot(client)

    with caplog.at_level("WARNING"):
        _traiter(bot, _message(f"/ssid {JETON_VALIDE}", chat=INTRUS))

    # Il reçoit la marche à suivre pour s'inscrire, et RIEN d'autre : ni état,
    # ni paires, ni indice sur ce que fait le bot.
    assert len(client.envoyes) == 1
    destinataire, texte = client.envoyes[0]
    assert destinataire == INTRUS
    # Et surtout : PAS un mot sur l'existence d'un code d'accès. Qui en a un
    # sait quoi en faire ; l'expliquer ne renseigne que ceux qui n'en ont pas,
    # en leur signalant qu'il ouvre davantage que la file d'attente.
    import re
    sans_balises = re.sub(r"<[^>]+>", "", texte).lower()   # <code> n'est pas un mot
    assert "code" not in sans_balises
    assert "/start" in texte
    assert "collecte" not in texte.lower() or "privée" in texte
    assert client.effaces == []
    assert any("n'est pas inscrit" in m for m in caplog.messages)


def test_un_intrus_ne_peut_pas_lire_l_etat():
    client = FauxClient()
    _traiter(_bot(client, etat="🟢 secret"), _message("/etat", chat=INTRUS))
    assert all("secret" not in t for _, t in client.envoyes)


def test_le_chat_autorise_est_servi():
    client = FauxClient()
    _traiter(_bot(client, etat="🟢 tout va bien"), _message("/etat"))
    assert client.envoyes == [(CHAT, "🟢 tout va bien")]


# --------------------------------------------------------------------------- #
# Le jeton ne traîne pas
# --------------------------------------------------------------------------- #

def test_le_message_portant_le_jeton_est_efface():
    """Un SSID reste sinon dans l'historique de la conversation. L'effacer ne
    l'ôte pas des serveurs de Telegram — raison de plus pour n'utiliser qu'un
    compte de démonstration — mais il ne doit pas rester affiché."""
    client = FauxClient()
    _traiter(_bot(client), _message(f"/ssid {JETON_VALIDE}", message_id=42))
    assert client.effaces == [(CHAT, 42)]


def test_le_jeton_n_est_jamais_renvoye_dans_une_reponse():
    client = FauxClient()
    _traiter(_bot(client), _message(f"/ssid {JETON_VALIDE}"))
    for _, texte in client.envoyes:
        assert "abc" not in texte, "le jeton a été renvoyé en clair"


def test_un_jeton_refuse_donne_la_raison():
    async def _refuser(jeton):
        raise BotError("Jeton sans champ « session » : il est tronqué.")

    client = FauxClient()
    _traiter(_bot(client, installer=_refuser), _message("/ssid 42[tronque"))
    assert "tronqué" in client.envoyes[-1][1]


def test_ssid_sans_argument_affiche_les_instructions():
    client = FauxClient()
    _traiter(_bot(client), _message("/ssid"))
    assert "capturer_ssid" in client.envoyes[-1][1]


# --------------------------------------------------------------------------- #
# Menu
# --------------------------------------------------------------------------- #

@pytest.mark.parametrize("commande", ["/start", "/aide", "bonjour", "❓ Aide"])
def test_le_menu_repond_toujours_quelque_chose(commande):
    client = FauxClient()
    _traiter(_bot(client), _message(commande))
    assert client.envoyes, f"aucune réponse à {commande!r}"


def test_le_bouton_etat_equivaut_a_la_commande():
    client = FauxClient()
    bot = _bot(client, etat="🟢 ok")
    _traiter(bot, _message("📊 État"))
    assert client.envoyes[-1][1] == "🟢 ok"


def test_le_bouton_renouveler_explique_la_marche_a_suivre():
    client = FauxClient()
    _traiter(_bot(client), _message("🔑 Renouveler le jeton"))
    assert "capturer_ssid" in client.envoyes[-1][1]


def test_un_message_vide_ne_fait_rien():
    client = FauxClient()
    asyncio.run(_bot(client)._traiter({"chat": {"id": CHAT}}))
    assert client.envoyes == []


# --------------------------------------------------------------------------- #
# Alertes
# --------------------------------------------------------------------------- #

def test_une_alerte_part_vers_TOUS_les_operateurs(tmp_path):
    """Une panne de collecte n'est pas confidentielle pour qui a déjà le droit
    de consulter l'état : restreindre les alertes aux administrateurs ferait
    manquer l'essentiel à ceux qui surveillent."""
    client = FauxClient()
    annuaire = _annuaire(tmp_path, [("111", "admin"), ("222", "observateur")])
    asyncio.run(_bot(client, annuaire=annuaire).alerter("panne"))
    assert {c for c, _ in client.envoyes} == {"111", "222"}


def test_un_destinataire_injoignable_n_empeche_pas_les_autres(tmp_path):
    """Un compte bloqué ou supprimé ne doit pas priver les autres de l'alerte."""
    class ClientPartiel(FauxClient):
        async def envoyer(self, chat_id, texte, clavier=None):
            if str(chat_id) == "111":
                raise RuntimeError("bot bloqué par l'utilisateur")
            await super().envoyer(chat_id, texte, clavier)

    client = ClientPartiel()
    annuaire = _annuaire(tmp_path, [("111", "admin"), ("222", "observateur")])
    asyncio.run(_bot(client, annuaire=annuaire).alerter("panne"))
    assert [c for c, _ in client.envoyes] == ["222"]


def test_une_alerte_sans_destinataire_est_signalee(tmp_path, caplog):
    """Personne d'inscrit = personne à prévenir. Le message serait perdu en
    silence, y compris celui annonçant l'expiration du jeton."""
    client = FauxClient()
    annuaire = _annuaire(tmp_path, [])
    with caplog.at_level("WARNING"):
        asyncio.run(_bot(client, annuaire=annuaire).alerter("collecte arrêtée"))
    assert client.envoyes == []
    assert any("sans destinataire" in m for m in caplog.messages)


def test_une_alerte_qui_echoue_n_emporte_pas_le_processus():
    """Une alerte qui ne part pas ne doit pas tuer le processus qu'elle
    signale : ce serait remplacer une panne visible par une panne muette."""
    class ClientCasse(FauxClient):
        async def envoyer(self, *a, **k):
            raise RuntimeError("Telegram injoignable")

    bot = _bot(ClientCasse())
    asyncio.run(bot.alerter("panne"))     # ne doit pas lever


def test_le_client_signale_un_refus_de_telegram():
    """L'API répond 200 avec `ok: false` : sans contrôle, une erreur passerait
    pour un envoi réussi."""
    class FausseReponse:
        content_type = "application/json"

        async def json(self):
            return {"ok": False, "description": "chat not found"}

        async def __aenter__(self):
            return self

        async def __aexit__(self, *a):
            return False

    class FausseSession:
        def post(self, *a, **k):
            return FausseReponse()

    client = ClientTelegram("jeton", FausseSession())
    with pytest.raises(RuntimeError, match="chat not found"):
        asyncio.run(client.envoyer(CHAT, "coucou"))


# --------------------------------------------------------------------------- #
# Inscription et rôles
# --------------------------------------------------------------------------- #

def test_un_inconnu_s_inscrit_avec_le_bon_code(tmp_path, monkeypatch):
    from maxprofit.hosting.operateurs import ENV_CODE_ADMIN, Role

    monkeypatch.setenv(ENV_CODE_ADMIN, "sesame")
    annuaire = _annuaire(tmp_path, [])
    client = FauxClient()

    _traiter(_bot(client, annuaire=annuaire),
             _message("/start sesame", chat=INTRUS, message_id=5))

    assert annuaire.role(INTRUS) is Role.ADMIN
    assert "Inscrit" in client.envoyes[-1][1]
    # Le code est effacé comme un jeton : il finirait sinon transféré.
    assert client.effaces == [(INTRUS, 5)]


def test_un_mauvais_code_n_inscrit_personne(tmp_path, monkeypatch, caplog):
    from maxprofit.hosting.operateurs import ENV_CODE_ADMIN

    monkeypatch.setenv(ENV_CODE_ADMIN, "sesame")
    annuaire = _annuaire(tmp_path, [])
    client = FauxClient()

    with caplog.at_level("WARNING"):
        _traiter(_bot(client, annuaire=annuaire),
                 _message("/start ouvre-toi", chat=INTRUS))

    assert not annuaire.est_inscrit(INTRUS)
    assert "invalide" in client.envoyes[-1][1]
    assert any("refusé" in m for m in caplog.messages)


def test_un_observateur_ne_peut_pas_installer_de_jeton(tmp_path):
    """LE test des rôles. Installer un jeton, c'est choisir quel compte de
    courtier est collecté."""
    installes = []

    async def _installer(jeton):
        installes.append(jeton)
        return "installé"

    annuaire = _annuaire(tmp_path, [("777", "observateur")])
    client = FauxClient()

    _traiter(_bot(client, annuaire=annuaire, installer=_installer),
             _message(f"/ssid {JETON_VALIDE}", chat="777", message_id=9))

    assert installes == [], "un observateur a pu changer le compte collecté"
    assert "administrateurs" in client.envoyes[-1][1]
    # Le jeton est quand même effacé : il ne doit pas rester affiché.
    assert client.effaces == [("777", 9)]


def test_un_observateur_peut_consulter(tmp_path):
    annuaire = _annuaire(tmp_path, [("777", "observateur")])
    client = FauxClient()
    _traiter(_bot(client, annuaire=annuaire, etat="🟢 ok"),
             _message("/etat", chat="777"))
    assert client.envoyes[-1][1] == "🟢 ok"


def test_un_observateur_ne_voit_pas_la_liste_des_operateurs(tmp_path):
    annuaire = _annuaire(tmp_path, [("777", "observateur"), ("111", "admin")])
    client = FauxClient()
    _traiter(_bot(client, annuaire=annuaire), _message("/operateurs", chat="777"))
    assert "administrateurs" in client.envoyes[-1][1]
    assert "111" not in client.envoyes[-1][1]


def test_un_admin_liste_et_revoque(tmp_path):
    annuaire = _annuaire(tmp_path, [(CHAT, "admin"), ("222", "observateur")])
    client = FauxClient()
    bot = _bot(client, annuaire=annuaire)

    _traiter(bot, _message("/operateurs"))
    assert "222" in client.envoyes[-1][1]

    _traiter(bot, _message("/revoquer 222"))
    assert not annuaire.est_inscrit("222")


def test_un_admin_ne_peut_pas_se_revoquer_lui_meme(tmp_path):
    """Se retirer soi-même pourrait laisser le bot sans aucun administrateur,
    donc sans personne pour renouveler le jeton."""
    annuaire = _annuaire(tmp_path, [(CHAT, "admin")])
    client = FauxClient()
    _traiter(_bot(client, annuaire=annuaire), _message(f"/revoquer {CHAT}"))
    assert annuaire.est_inscrit(CHAT)
    assert "propre accès" in client.envoyes[-1][1]


def test_start_sans_code_rappelle_le_role_a_un_inscrit(tmp_path):
    annuaire = _annuaire(tmp_path, [(CHAT, "admin")])
    client = FauxClient()
    _traiter(_bot(client, annuaire=annuaire), _message("/start"))
    assert "admin" in client.envoyes[-1][1]


# --------------------------------------------------------------------------- #
# Demandes d'accès et approbation
# --------------------------------------------------------------------------- #

def test_start_sans_code_depose_une_demande(tmp_path):
    from maxprofit.hosting.operateurs import Role

    annuaire = _annuaire(tmp_path, [("111", "admin")])
    client = FauxClient()
    _traiter(_bot(client, annuaire=annuaire),
             _message("/start", chat=INTRUS))

    assert annuaire.role(INTRUS) is Role.EN_ATTENTE
    # Le demandeur sait que sa demande est partie...
    assert any(c == INTRUS and "Demande envoyée" in t for c, t in client.envoyes)
    # ...et l'administrateur est prévenu, avec la commande toute prête.
    assert any(c == "111" and f"/approuver {INTRUS}" in t
               for c, t in client.envoyes)


def test_une_demande_en_attente_n_obtient_rien(tmp_path):
    """LE test de ce flux : une demande n'est pas un accès."""
    annuaire = _annuaire(tmp_path, [])
    annuaire.demander_acces(INTRUS)
    client = FauxClient()

    _traiter(_bot(client, annuaire=annuaire, etat="🟢 secret"),
             _message("/etat", chat=INTRUS))

    assert all("secret" not in t for _, t in client.envoyes)
    assert "attente" in client.envoyes[-1][1]


def test_un_admin_approuve_et_le_demandeur_est_prevenu(tmp_path):
    from maxprofit.hosting.operateurs import Role

    annuaire = _annuaire(tmp_path, [(CHAT, "admin")])
    annuaire.demander_acces("777", "alice")
    client = FauxClient()

    _traiter(_bot(client, annuaire=annuaire), _message("/approuver 777"))

    assert annuaire.role("777") is Role.OBSERVATEUR
    assert any(c == "777" and "approuvé" in t for c, t in client.envoyes)


def test_approuver_sans_argument_liste_les_demandes(tmp_path):
    annuaire = _annuaire(tmp_path, [(CHAT, "admin")])
    annuaire.demander_acces("777", "alice")
    client = FauxClient()

    _traiter(_bot(client, annuaire=annuaire), _message("/approuver"))
    assert "777" in client.envoyes[-1][1]
    assert "alice" in client.envoyes[-1][1]


def test_un_admin_refuse_une_demande(tmp_path):
    annuaire = _annuaire(tmp_path, [(CHAT, "admin")])
    annuaire.demander_acces("777")
    client = FauxClient()

    _traiter(_bot(client, annuaire=annuaire), _message("/refuser 777"))
    assert annuaire.role("777") is None


def test_un_observateur_ne_peut_pas_approuver(tmp_path):
    from maxprofit.hosting.operateurs import Role

    annuaire = _annuaire(tmp_path, [("777", "observateur")])
    annuaire.demander_acces("888")
    client = FauxClient()

    _traiter(_bot(client, annuaire=annuaire), _message("/approuver 888", chat="777"))
    assert annuaire.role("888") is Role.EN_ATTENTE
    assert "administrateurs" in client.envoyes[-1][1]


def test_le_plafond_d_admins_est_annonce_a_l_inscription(tmp_path, monkeypatch):
    from maxprofit.hosting.operateurs import ENV_CODE_ADMIN, ENV_MAX_ADMINS

    monkeypatch.setenv(ENV_CODE_ADMIN, "sesame")
    monkeypatch.setenv(ENV_MAX_ADMINS, "1")
    annuaire = _annuaire(tmp_path, [("111", "admin")])
    client = FauxClient()

    _traiter(_bot(client, annuaire=annuaire),
             _message("/start sesame", chat=INTRUS))

    assert not annuaire.est_inscrit(INTRUS)
    assert "maximum" in client.envoyes[-1][1]


def test_une_demande_sans_aucun_admin_est_signalee(tmp_path, caplog):
    """Personne pour approuver : le demandeur attendrait indéfiniment sans que
    quiconque le sache."""
    annuaire = _annuaire(tmp_path, [])
    client = FauxClient()

    with caplog.at_level("WARNING"):
        _traiter(_bot(client, annuaire=annuaire), _message("/start", chat=INTRUS))

    assert any("sans administrateur" in m for m in caplog.messages)


# --------------------------------------------------------------------------- #
# Les alertes en rafale
# --------------------------------------------------------------------------- #
#
# Le collecteur meurt, l'hebergeur le relance, il remeurt de la meme cause :
# chaque tour envoyait « Collecte demarree » puis « Collecte arretee » avec le
# MEME texte. En une nuit, des dizaines de notifications identiques -- et une
# alerte qu'on apprend a balayer ne previent plus de rien.

def test_une_alerte_identique_n_est_pas_repetee():
    client = FauxClient()
    bot = _bot(client)
    for _ in range(5):
        asyncio.run(bot.alerter("❌ Collecte arrêtée\nHorloge incompréhensible"))
    assert len(client.envoyes) == 1, (
        f"{len(client.envoyes)} envois pour une seule cause"
    )


def test_une_alerte_differente_passe_toujours():
    client = FauxClient()
    bot = _bot(client)
    asyncio.run(bot.alerter("❌ Collecte arrêtée"))
    asyncio.run(bot.alerter("🔑 Jeton expiré"))
    assert len(client.envoyes) == 2


def test_la_meme_alerte_repasse_apres_la_fenetre():
    """Une panne qui dure doit se rappeler au souvenir."""
    from maxprofit.hosting import telegram as mod

    client = FauxClient()
    bot = _bot(client)
    asyncio.run(bot.alerter("❌ Collecte arrêtée"))
    # On recule l'horodatage plutot que d'attendre une demi-heure.
    for cle in list(bot._alertes_recentes):
        bot._alertes_recentes[cle] -= mod.SILENCE_ALERTE_SEC + 1
    asyncio.run(bot.alerter("❌ Collecte arrêtée"))
    assert len(client.envoyes) == 2


def test_start_figure_dans_le_menu():
    """La seule commande qu'un inconnu puisse utiliser manquait au menu.

    Un bot dont la porte d'entree n'est pas listee oblige a la deviner.
    """
    from maxprofit.hosting.telegram import COMMANDES

    noms = [nom for nom, _ in COMMANDES]
    assert "start" in noms
    assert noms[0] == "start", "la porte d'entree doit venir en premier"


def test_le_menu_ne_propose_que_des_commandes_que_telegram_accepte():
    """Un seul nom refusé, et le menu entier n'est pas déclaré."""
    import re

    from maxprofit.hosting.telegram import COMMANDES

    noms = [nom for nom, _ in COMMANDES]
    assert "demarrer_nouveau" in noms
    assert len(set(noms)) == len(noms) <= 100
    for nom, texte in COMMANDES:
        assert re.fullmatch(r"[a-z0-9_]{1,32}", nom), nom
        assert 1 <= len(texte) <= 256, nom


# --------------------------------------------------------------------------- #
# /rapatrier
# --------------------------------------------------------------------------- #

def test_rapatrier_est_reserve_aux_administrateurs(tmp_path):
    client = FauxClient()
    bot = _bot(client, annuaire=_annuaire(
        tmp_path, inscrits=((CHAT, "admin"), (INTRUS, "observateur"))))
    appels = []

    async def rapatrier(argument):
        appels.append(argument)
        return "liste"

    bot._rapatrier = rapatrier
    _traiter(bot, _message("/rapatrier", chat=INTRUS))
    assert appels == []
    _traiter(bot, _message("/rapatrier 1 2"))
    assert appels == ["1 2"] and client.envoyes[-1] == (CHAT, "liste")


def test_rapatrier_liste_puis_importe(tmp_path):
    """Les deux pas de 3,31 $ partis sans trace : listés, puis importés sur
    choix ; le solde du plan en tient compte."""
    import sqlite3
    import threading
    from types import SimpleNamespace

    from maxprofit.execution.journal import JournalExecution
    from maxprofit.live.plan_demo import rapatrier

    base = tmp_path / "e.db"
    JournalExecution(base, campagne="plan").close()

    def deal(i, ouverture):
        return {"id": i, "asset": "EURUSD_otc", "amount": 3.31, "command": 1,
                "openTimestamp": ouverture, "closeTimestamp": ouverture + 900,
                "openPrice": 1.1, "closePrice": 1.2, "profit": 0}

    course = SimpleNamespace(
        journal=SimpleNamespace(campagne="plan"),
        etat=SimpleNamespace(demarre_ts=1_790_000_000),
        courtier=SimpleNamespace(ordres_clotures=lambda: [
            deal("po-1", 1_790_000_100), deal("po-2", 1_790_000_160)]),
        )

    def ouvrir():
        return sqlite3.connect(str(base))

    liste = rapatrier(course, "", ouvrir)
    assert "1." in liste and "2." in liste and "EURUSD_otc PUT 3.31" in liste
    assert "importé" in rapatrier(course, "tout", ouvrir)
    relu = JournalExecution(base, campagne="plan")
    assert sorted(e.order_id for e in relu.toutes()) == ["po-1", "po-2"]
    assert relu.profits_du_plan() == -6.62
    relu.close()
    assert "Aucun ordre" in rapatrier(course, "", ouvrir)


def test_diag_refuse_un_observateur_SANS_faire_tomber_le_bot(tmp_path):
    """`REFUS_ADMIN` n'existait pas : un observateur qui tapait /diag faisait
    lever une NameError au bot."""
    client = FauxClient()
    bot = _bot(client, annuaire=_annuaire(
        tmp_path, inscrits=((CHAT, "admin"), (INTRUS, "observateur"))))
    _traiter(bot, _message("/diag", chat=INTRUS))
    assert client.envoyes and client.envoyes[-1][0] == INTRUS


def test_reprendre_est_reserve_aux_administrateurs(tmp_path):
    client = FauxClient()
    bot = _bot(client, annuaire=_annuaire(
        tmp_path, inscrits=((CHAT, "admin"), (INTRUS, "observateur"))))
    appels = []

    async def reprendre(argument):
        appels.append(argument)
        return "ok"

    bot._reprendre = reprendre
    _traiter(bot, _message("/reprendre 2", chat=INTRUS))
    _traiter(bot, _message("/reprendre 2"))
    assert appels == ["2"]


def test_un_HTML_refuse_est_renvoye_en_texte_brut_et_un_long_texte_decoupe():
    """`/lecons` ne répondait plus : un « < » nu faisait rejeter tout le
    message par Telegram, sans rien afficher."""
    import asyncio

    from maxprofit.hosting.telegram import ClientTelegram, LONGUEUR_MAX

    envois = []

    class Client(ClientTelegram):
        def __init__(self):
            pass

        async def _appeler(self, methode, **params):
            envois.append(params)
            if params.get("parse_mode") and "(< " in params["text"]:
                raise RuntimeError("Telegram a refusé sendMessage : Bad "
                                   "Request: can't parse entities")
            return {}

    asyncio.run(Client().envoyer("1", "<b>titre</b> (< -1.2) &amp; x"))
    assert envois[-1].get("parse_mode") is None
    assert envois[-1]["text"] == "titre (< -1.2) & x"
    envois.clear()
    long = "\n".join(f"ligne {i} " + "x" * 90 for i in range(200))
    asyncio.run(Client().envoyer("1", long))
    assert len(envois) > 1 and all(len(e["text"]) <= LONGUEUR_MAX
                                   for e in envois)
    assert "\n".join(e["text"] for e in envois) == long


def test_un_bloc_pre_n_est_jamais_coupe_entre_deux_messages():
    """Un tableau `<pre>` coupé laisserait une balise ouverte, que Telegram
    refuse : il part entier dans l'un des morceaux."""
    from maxprofit.hosting.telegram import _decouper
    tableau = "<pre>" + "\n".join(f"ligne {i:02d} " + "x" * 20
                                  for i in range(10)) + "</pre>"
    texte = "\n".join(["avant " + "y" * 40] * 6 + [tableau, "après"])
    morceaux = _decouper(texte, 400)
    assert all(m.count("<pre>") == m.count("</pre>") for m in morceaux)
    assert any(tableau in m for m in morceaux)
    assert "\n".join(morceaux).replace("\n", "") == texte.replace("\n", "")


def test_reference8_repond_avec_le_rapport():
    client = FauxClient()
    bot = _bot(client)
    _traiter(bot, _message("/reference8"))
    assert client.envoyes[-1] == (CHAT, "Course indisponible.")

    async def rapport():
        return "🧭 rapport"
    bot._reference8 = rapport
    _traiter(bot, _message("/reference8"))
    assert client.envoyes[-1] == (CHAT, "🧭 rapport")


# --------------------------------------------------------------------------- #
# /micro_essai
# --------------------------------------------------------------------------- #

def test_micro_essai_est_reserve_aux_administrateurs_et_envoie_ses_fiches(
        tmp_path):
    """Les contrôles de l'étape 3 lisent la base (transfert réseau) : un
    observateur ne peut pas les lancer."""
    client = FauxClient()
    documents = []

    async def envoyer_document(chat_id, contenu, nom, legende=""):
        documents.append(nom)

    client.envoyer_document = envoyer_document
    bot = _bot(client, annuaire=_annuaire(
        tmp_path, inscrits=((CHAT, "admin"), (INTRUS, "observateur"))))
    appels = []

    async def micro_essai(argument):
        appels.append(argument)
        return "rapport", [(b"a;b\n", "micro_essai.csv", "fiche")]

    bot._micro_essai = micro_essai
    _traiter(bot, _message("/micro_essai", chat=INTRUS))
    assert appels == [] and documents == []
    _traiter(bot, _message("/micro_essai EURUSD_otc 2026-10-19"))
    assert appels == ["EURUSD_otc 2026-10-19"]
    assert documents == ["micro_essai.csv"]
    assert client.envoyes[-1] == (CHAT, "rapport")


def test_micro_selection_tourne_en_tache_de_fond_et_envoie_ses_fichiers(
        tmp_path):
    """La passe de sélection dure une demi-heure : la commande répond tout
    de suite, la passe tourne à part, et un second lancement est refusé
    tant que la première n'a pas fini."""
    client = FauxClient()
    documents = []

    async def envoyer_document(chat_id, contenu, nom, legende=""):
        documents.append(nom)

    client.envoyer_document = envoyer_document
    bot = _bot(client, annuaire=_annuaire(
        tmp_path, inscrits=((CHAT, "admin"), (INTRUS, "observateur"))))
    appels = []
    feu = asyncio.Event()

    async def micro_selection(argument):
        appels.append(argument)
        await feu.wait()
        return "passe", [(b"{}", "parametres_gel2.json", "gel")]

    bot._micro_selection = micro_selection

    async def scenario():
        await bot._traiter(_message("/micro_selection", chat=INTRUS)["message"])
        assert appels == [] and bot._selection_en_cours is None
        await bot._traiter(_message("/micro_selection")["message"])
        assert "lancée" in client.envoyes[-1][1]
        await asyncio.sleep(0)
        await bot._traiter(_message("/micro_selection")["message"])
        assert "déjà en cours" in client.envoyes[-1][1]
        feu.set()
        await bot._selection_en_cours

    asyncio.run(scenario())
    assert appels == [""]
    assert client.envoyes[-1] == (CHAT, "passe")
    assert documents == ["parametres_gel2.json"]


def test_micro_selection_dit_ou_elle_en_est_et_se_relance_si_bloquee(
        tmp_path):
    client = FauxClient()
    bot = _bot(client, annuaire=_annuaire(tmp_path,
                                          inscrits=((CHAT, "admin"),)))
    appels, etat = [], {"bloquee": False}
    feu = asyncio.Event()

    async def micro_selection(argument):
        appels.append(argument)
        await feu.wait()
        return "passe", []

    bot._micro_selection = micro_selection
    bot._avancement_selection = lambda: (
        "Étape « lecture des paires-jours » : 120/340", etat["bloquee"])

    async def scenario():
        await bot._traiter(_message("/micro_selection")["message"])
        await asyncio.sleep(0)
        await bot._traiter(_message("/micro_selection")["message"])
        assert "déjà en cours" in client.envoyes[-1][1]
        assert "120/340" in client.envoyes[-1][1]
        etat["bloquee"] = True
        await bot._traiter(_message("/micro_selection")["message"])
        assert any("ne progresse plus" in t for _, t in client.envoyes)
        await asyncio.sleep(0)
        assert len(appels) == 2, "une nouvelle passe est lancée"
        feu.set()
        await bot._selection_en_cours

    asyncio.run(scenario())


def test_historique_ticks_tourne_en_tache_de_fond(tmp_path):
    client = FauxClient()
    documents = []

    async def envoyer_document(chat_id, contenu, nom, legende=""):
        documents.append(nom)

    client.envoyer_document = envoyer_document
    bot = _bot(client, annuaire=_annuaire(
        tmp_path, inscrits=((CHAT, "admin"), (INTRUS, "observateur"))))
    appels = []

    async def historique(argument):
        appels.append(argument)
        return "historique", [(b"a;b\n", "historique_ticks_heures.csv", "")]

    bot._historique_ticks = historique

    async def scenario():
        await bot._traiter(
            _message("/historique_ticks", chat=INTRUS)["message"])
        assert appels == []
        await bot._traiter(_message("/historique_ticks 7")["message"])
        assert "lancé" in client.envoyes[-1][1]
        await bot._historique_en_cours

    asyncio.run(scenario())
    assert appels == ["7"]
    assert client.envoyes[-1] == (CHAT, "historique")
    assert documents == ["historique_ticks_heures.csv"]


def test_transfert_est_reserve_aux_administrateurs(tmp_path):
    client = FauxClient()
    documents = []

    async def envoyer_document(chat_id, contenu, nom, legende=""):
        documents.append(nom)

    client.envoyer_document = envoyer_document
    bot = _bot(client, annuaire=_annuaire(
        tmp_path, inscrits=((CHAT, "admin"), (INTRUS, "observateur"))))
    appels = []

    async def transfert():
        appels.append(1)
        return "mesure", [(b"base\n", "transfert.csv", "fiche")]

    bot._transfert = transfert
    _traiter(bot, _message("/transfert", chat=INTRUS))
    assert appels == [] and documents == []
    _traiter(bot, _message("/transfert"))
    assert appels == [1] and documents == ["transfert.csv"]
    assert client.envoyes[-1] == (CHAT, "mesure")


# --------------------------------------------------------------------------- #
# /capital touché dans le menu part sans montant
# --------------------------------------------------------------------------- #

def _bot_de_pilotage(client, annuaire=None):
    recus = []
    bot = _bot(client, annuaire=annuaire)

    async def piloter(commande, argument):
        recus.append((commande, argument))
        return "fait"
    bot._piloter = piloter
    return bot, recus


@pytest.mark.parametrize("reglage, valeur", [
    ("capital", "250"), ("capital", "$ 250"), ("risque", "1/7"),
    ("mode", "plan")])
def test_la_valeur_peut_suivre_dans_un_autre_message(reglage, valeur):
    """« 250 » envoyé seul après « /capital » ne donnait que l'aide."""
    client = FauxClient()
    bot, recus = _bot_de_pilotage(client)
    _traiter(bot, _message(f"/{reglage}"))
    _traiter(bot, _message(valeur))
    assert recus == [(reglage, ""), (reglage, valeur)]
    _traiter(bot, _message(valeur))
    assert len(recus) == 2, "une seule fois"


@pytest.mark.parametrize("avant, valeur", [
    (["/capital", "📊 État"], "250"), (["/capital", "/etat"], "250"),
    (["/capital 300"], "250"), (["/demarrer"], "250"), (["/capital"], "📊 État"),
    ([], "250")])
def test_un_autre_message_n_est_pas_pris_pour_une_valeur(avant, valeur):
    client = FauxClient()
    bot, recus = _bot_de_pilotage(client)
    for texte in avant:
        _traiter(bot, _message(texte))
    n = len(recus)
    _traiter(bot, _message(valeur))
    assert len(recus) == n


def test_la_valeur_n_est_plus_attendue_apres_dix_minutes(monkeypatch):
    import maxprofit.hosting.telegram as T
    client = FauxClient()
    bot, recus = _bot_de_pilotage(client)
    _traiter(bot, _message("/capital"))
    depart = T.time.monotonic()
    monkeypatch.setattr(T.time, "monotonic", lambda: depart + 601)
    _traiter(bot, _message("250"))
    assert recus == [("capital", "")]


def test_un_observateur_ne_regle_rien_en_deux_messages(tmp_path):
    client = FauxClient()
    bot, recus = _bot_de_pilotage(
        client, _annuaire(tmp_path, ((CHAT, "observateur"),)))
    _traiter(bot, _message("/capital"))
    _traiter(bot, _message("250"))
    assert recus == []
