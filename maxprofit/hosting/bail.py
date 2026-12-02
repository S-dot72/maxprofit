"""
Le bail de la course : UNE seule instance du bot passe des ordres.

--- D'où il vient -------------------------------------------------------------

Le 02/12, chaque ordre partait deux fois chez le broker : même minute, même
paire, même sens, même mise. Le journal de la course n'en comptait qu'un.

La course ne peut pas doubler un ordre elle-même : un seul ordre en vol, et une
réservation au journal avant chaque envoi. Un SECOND processus jouait donc les
mêmes signaux avec le même jeton. Ce peut être un autre service, un ordinateur,
une autre session, ou le chevauchement d'un déploiement.

--- Comment il marche ---------------------------------------------------------

Le bail est une ligne de la base partagée : (nom, instance, depuis, expire).
L'instance qui le tient le renouvelle toutes les `RENOUVELLEMENT_SEC`. Une autre
ne peut le prendre qu'une fois expiré. La course le reprend juste avant CHAQUE
ordre : sans bail, pas d'ordre.

Il ne retient qu'un bot à jour : un ancien code l'ignore. C'est pourquoi la
course signale aussi les ordres jumeaux qu'elle voit chez le broker
(`CourtierDemo.ordres_jumeaux`).
"""

from __future__ import annotations

import logging
import os
import socket
import threading
import time
import uuid

log = logging.getLogger(__name__)

#: Durée d'un bail sans renouvellement. Une instance arrêtée le libère au plus
#: tard au bout de ce délai ; arrêtée proprement, tout de suite.
DUREE_SEC = 90
RENOUVELLEMENT_SEC = 30

DDL = """CREATE TABLE IF NOT EXISTS bail_course (
    nom        TEXT PRIMARY KEY,
    instance   TEXT NOT NULL,
    depuis_ts  INTEGER NOT NULL,
    expire_ts  INTEGER NOT NULL
)"""

#: Prendre ou renouveler, en UNE instruction : la base départage deux
#: instances qui arrivent à la même seconde.
PRENDRE = """INSERT INTO bail_course (nom, instance, depuis_ts, expire_ts)
VALUES (?, ?, ?, ?)
ON CONFLICT (nom) DO UPDATE SET
    depuis_ts = CASE WHEN bail_course.instance = excluded.instance
                     THEN bail_course.depuis_ts ELSE excluded.depuis_ts END,
    instance = excluded.instance,
    expire_ts = excluded.expire_ts
WHERE bail_course.instance = excluded.instance
   OR bail_course.expire_ts < ?"""


def identite() -> str:
    """Hôte, processus et un suffixe : deux démarrages ne se confondent pas."""
    return f"{socket.gethostname()}:{os.getpid()}:{uuid.uuid4().hex[:6]}"


class Bail:
    """`ouvrir()` rend une connexion en écriture sur la base partagée."""

    def __init__(self, ouvrir, nom: str = "course",
                 instance: str | None = None, horloge=time.time,
                 duree_sec: int = DUREE_SEC) -> None:
        self._ouvrir = ouvrir
        self.nom = nom
        self.instance = instance or identite()
        self._horloge = horloge
        self.duree_sec = duree_sec
        self._verrou = threading.Lock()
        self._conn = None
        self._table_prete = False
        #: Fin du bail tenu, horloge de la base ; 0 sans bail.
        self.tenu_jusqua = 0.0
        #: (instance, depuis) de l'autre détenteur, s'il y en a un.
        self.autre: tuple[str, int] | None = None
        self.derniere_erreur = ""
        self._arret = threading.Event()
        self._thread: threading.Thread | None = None

    def _connexion(self):
        if self._conn is None:
            self._conn = self._ouvrir()
            self._table_prete = False
        if not self._table_prete:
            self._conn.execute(DDL)
            self._conn.commit()
            self._table_prete = True
        return self._conn

    def _fermer(self) -> None:
        conn, self._conn = self._conn, None
        if conn is not None:
            try:
                conn.close()
            except Exception:                    # noqa: BLE001
                pass

    def prendre(self) -> bool:
        """Prend ou renouvelle le bail. Vrai si cette instance le tient.

        Une base muette ne prouve rien : on ne joue alors que dans le bail
        déjà tenu, moins une marge."""
        with self._verrou:
            maintenant = int(self._horloge())
            try:
                conn = self._connexion()
                conn.execute(PRENDRE, (self.nom, self.instance, maintenant,
                                       maintenant + self.duree_sec,
                                       maintenant))
                conn.commit()
                ligne = conn.execute(
                    "SELECT instance, depuis_ts, expire_ts FROM bail_course "
                    "WHERE nom = ?", (self.nom,)).fetchone()
            except Exception as erreur:          # noqa: BLE001
                self.derniere_erreur = (str(erreur).splitlines()[0][:160]
                                        if str(erreur)
                                        else type(erreur).__name__)
                log.warning("Bail de la course illisible : %s",
                            self.derniere_erreur)
                self._fermer()
                return self._horloge() < self.tenu_jusqua - 5
            self.derniere_erreur = ""
            if ligne and ligne[0] == self.instance:
                self.tenu_jusqua = float(ligne[2])
                self.autre = None
                return True
            self.tenu_jusqua = 0.0
            self.autre = (str(ligne[0]), int(ligne[1])) if ligne else None
            return False

    def liberer(self) -> None:
        """À l'arrêt : la relève (le déploiement suivant) n'attend pas."""
        with self._verrou:
            try:
                conn = self._connexion()
                conn.execute("DELETE FROM bail_course WHERE nom = ? AND "
                             "instance = ?", (self.nom, self.instance))
                conn.commit()
            except Exception:                    # noqa: BLE001
                log.warning("Bail de la course non libéré.", exc_info=True)
            finally:
                self.tenu_jusqua = 0.0
                self._fermer()

    def demarrer(self) -> None:
        """Le renouvellement, dans un thread à part : il ne dépend pas d'un
        tour de course, qui bloque un quart d'heure pendant une option."""
        if self._thread is not None:
            return
        self._arret.clear()
        self._thread = threading.Thread(target=self._boucler,
                                        name="bail-course", daemon=True)
        self._thread.start()

    def arreter(self) -> None:
        self._arret.set()

    def _boucler(self) -> None:
        while not self._arret.is_set():
            self.prendre()
            self._arret.wait(RENOUVELLEMENT_SEC)
