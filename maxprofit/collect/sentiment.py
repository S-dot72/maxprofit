"""
Le sentiment des traders, tel que Pocket Option l'envoie (`chafor`).

Découvert le 29/11 dans le navigateur de l'utilisateur : après
`42["subfor","AUDCAD_otc"]`, le serveur pousse toutes les ~5 s un message
`451-["chafor",…]` suivi de la charge `[["AUDCAD_otc", 35]]` — une valeur de
0 à 100 par paire (part des traders à la hausse, selon l'interface).

Une valeur toutes les 5 s et par paire ferait ~350 000 lignes par jour : la
base gratuite n'y tiendrait pas. On l'agrège donc par MINUTE (premier,
dernier, plus bas, plus haut, moyenne, nombre), et seules les minutes CLOSES
partent en base.
"""

from __future__ import annotations

import threading
import time

MINUTE_SEC = 60


class AccumulateurSentiment:
    def __init__(self, horloge=time.time) -> None:
        self._horloge = horloge
        self._verrou = threading.Lock()
        #: (paire, minute) -> [premier, dernier, mini, maxi, somme, n]
        self._minutes: dict[tuple[str, int], list[float]] = {}
        self.recus = 0

    def ajouter_lot(self, contenu) -> int:
        """La charge d'un `chafor` : [[paire, valeur], …]. Rend le nombre de
        valeurs retenues ; une entrée d'une autre forme est ignorée."""
        minute = int(self._horloge()) // MINUTE_SEC * MINUTE_SEC
        retenues = 0
        with self._verrou:
            for entree in contenu if isinstance(contenu, list) else ():
                if not (isinstance(entree, list) and len(entree) == 2
                        and isinstance(entree[0], str)):
                    continue
                try:
                    v = float(entree[1])
                except (TypeError, ValueError):
                    continue
                if not 0.0 <= v <= 100.0:
                    continue
                cle = (entree[0], minute)
                acc = self._minutes.get(cle)
                if acc is None:
                    self._minutes[cle] = [v, v, v, v, v, 1]
                else:
                    acc[1] = v
                    acc[2] = min(acc[2], v)
                    acc[3] = max(acc[3], v)
                    acc[4] += v
                    acc[5] += 1
                retenues += 1
            self.recus += retenues
        return retenues

    def vider(self) -> list[tuple]:
        """Les minutes CLOSES : (paire, minute, premier, dernier, mini, maxi,
        moyenne, n). La minute en cours reste en mémoire."""
        en_cours = int(self._horloge()) // MINUTE_SEC * MINUTE_SEC
        with self._verrou:
            closes = [k for k in self._minutes if k[1] < en_cours]
            sortie = []
            for k in closes:
                p, d, mi, ma, s, n = self._minutes.pop(k)
                sortie.append((k[0], k[1], p, d, mi, ma, round(s / n, 3), int(n)))
        return sortie


#: Un seul accumulateur par processus, alimenté par l'observation du socket.
SENTIMENT = AccumulateurSentiment()
