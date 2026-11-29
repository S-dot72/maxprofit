"""
Accès aux tables de marché : une porte en écriture, une porte en lecture.

`MarketWriter` est réservé à la couche Collecte. `MarketReader` s'ouvre sur un
descripteur en lecture seule et sert le backtest et les outils d'inspection.
Les deux classes existent séparément pour que la frontière du §0 soit visible
dans les imports : un fichier de `maxprofit/backtest/` qui importerait
`MarketWriter` se remarque à la relecture, et `tests/test_layering.py` le refuse.
"""

from __future__ import annotations

import sqlite3
from typing import Iterable, Sequence

import logging

from maxprofit.core.errors import BotError
from maxprofit.core.types import Candle, PairInfo, Tick
from maxprofit.store.chemin_ticks import MINUTE_SEC, CheminTicks, decoder

log = logging.getLogger(__name__)


#: Nombre maximal de parametres lies par instruction. SQLite en accepte
#: bien plus depuis la 3.32, mais rester sous l'ancienne limite de 999 evite
#: d'avoir a interroger le moteur, et decouper en deux requetes au lieu d'une
#: ne coute rien face a ce qu'on economise.
MAX_PARAMS = 900


def _en_lots(rows: Sequence[tuple], par_ligne: int) -> Iterable[Sequence[tuple]]:
    taille = max(1, MAX_PARAMS // par_ligne)
    for debut in range(0, len(rows), taille):
        yield rows[debut:debut + taille]


def _inserer_en_lot(conn, avant: str, apres: str, rows: Sequence[tuple]) -> int:
    """Une seule instruction par lot, au lieu d'une par ligne.

    `executemany` de `libsql` boucle en Python : chaque ligne est un
    aller-retour reseau vers Turso. Mesure en production, le 7 septembre : 183
    payouts ecrits en 29 secondes, soit 158 ms par ligne -- exactement une
    latence reseau. Pendant ces 29 secondes le collecteur ne drainait aucun
    tick, et l'operation se repete toutes les cinq minutes.

    Sur un fichier SQLite local la difference est negligeable ; sur une base
    distante elle decide si la collecte est possible ou non.
    """
    if not rows:
        return 0
    par_ligne = len(rows[0])
    marque = "(" + ",".join("?" * par_ligne) + ")"
    total = 0
    for lot in _en_lots(rows, par_ligne):
        sql = f"{avant} VALUES {','.join([marque] * len(lot))} {apres}".strip()
        params = [valeur for ligne in lot for valeur in ligne]
        cur = conn.execute(sql, params)
        # `rowcount` vaut -1 sur certains pilotes pour une insertion multiple.
        # Le nombre de lignes soumises est alors la meilleure reponse : il sert
        # a journaliser, jamais a decider.
        total += cur.rowcount if cur.rowcount and cur.rowcount > 0 else len(lot)
    return total


class MarketWriter:
    """Écriture des tables de marché. Couche Collecte uniquement.

    Toutes les écritures sont idempotentes : une reconnexion renvoie
    systématiquement des ticks déjà reçus, et la clé primaire `(pair, ts_ms)`
    suffit à les absorber sans doublon ni perte.
    """

    def __init__(self, conn: sqlite3.Connection):
        self.conn = conn
        #: Dernier (payout, ouvert) connu par paire. Sert à n'écrire QUE les
        #: changements. Amorcé depuis la base pour qu'un redémarrage ne
        #: réenregistre pas tout l'état courant.
        self._dernier_payout: dict[str, tuple[int, int]] = {}
        self._amorcer_payouts()

    def _amorcer_payouts(self) -> None:
        """Relit le dernier relevé de chaque paire.

        Sans cela, chaque redémarrage réécrirait les 183 paires — et sur un
        hébergeur qui redémarre souvent, la déduplication ne servirait à rien.
        """
        try:
            lignes = self.conn.execute(
                """SELECT p.pair, p.payout_pct, p.is_open FROM payouts p
                   JOIN (SELECT pair, MAX(ts_sec) AS t FROM payouts
                         GROUP BY pair) d
                     ON d.pair = p.pair AND d.t = p.ts_sec"""
            ).fetchall()
        except Exception as erreur:                      # noqa: BLE001
            # Base neuve, ou table absente : on repart de rien. Le pire qui
            # puisse arriver est d'écrire une fois de trop.
            log.debug("Amorçage des payouts impossible : %s", erreur)
            return
        for pair, payout, ouvert in lignes:
            self._dernier_payout[str(pair)] = (int(payout), int(ouvert))

    # --- écritures groupées --------------------------------------------------

    def insert_tick_paths(self, chemins: Sequence[CheminTicks]) -> int:
        """Une ligne par MINUTE, pas une par tick. Voir `chemin_ticks`.

        En cas de conflit, le chemin le PLUS FOURNI gagne. C'est le même esprit
        que le `MAX` sur `complete` des bougies : une minute réécrite par un
        tick en retard ne doit pas remplacer les cent vingt-cinq déjà écrits
        par le seul retardataire. On ne fusionne pas les deux — fusionner
        demanderait de décompresser à l'écriture, et le cas est assez rare pour
        que perdre un tick isolé vaille mieux que ralentir chaque flush.
        """
        if not chemins:
            return 0
        rows = [(c.pair, c.minute_sec, c.n_ticks, c.echelle, c.octets)
                for c in chemins]
        return _inserer_en_lot(
            self.conn,
            "INSERT INTO tick_paths (pair, minute_sec, n_ticks, echelle, chemin)",
            """ON CONFLICT(pair, minute_sec) DO UPDATE SET
                   n_ticks = excluded.n_ticks,
                   echelle = excluded.echelle,
                   chemin  = excluded.chemin
               WHERE excluded.n_ticks > tick_paths.n_ticks""",
            rows,
        )

    def insert_sentiment(self, lignes: Sequence[tuple]) -> int:
        """Minutes de sentiment closes (voir `collect/sentiment.py`). Une
        minute réécrite après un redémarrage garde la version la plus fournie."""
        if not lignes:
            return 0
        return _inserer_en_lot(
            self.conn,
            "INSERT INTO sentiment (pair, minute_sec, premier, dernier, mini, "
            "maxi, moyenne, n)",
            """ON CONFLICT(pair, minute_sec) DO UPDATE SET
                   premier = excluded.premier, dernier = excluded.dernier,
                   mini = excluded.mini, maxi = excluded.maxi,
                   moyenne = excluded.moyenne, n = excluded.n
               WHERE excluded.n > sentiment.n""",
            list(lignes),
        )

    def insert_ticks(self, ticks: Sequence[Tick]) -> int:
        """Une ligne par tick — la table `ticks` de la v1.

        ⚠ **Le collecteur ne l'appelle plus.** Mesuré : 8,7 millions de lignes
        sur quatorze jours, ~1 Go pour 0,5 Go de quota. `insert_tick_paths`
        écrit la même information sans perte pour un quarantième du volume.

        La méthode reste parce que la table reste (une migration ne détruit
        rien) et qu'elle sert aux outils qui veulent des lignes plates.
        """
        if not ticks:
            return 0
        rows = [(t.pair, t.ts_ms, t.price) for t in ticks]
        # `ON CONFLICT DO NOTHING` plutôt que `INSERT OR IGNORE` : le premier
        # est du SQL standard que SQLite comprend depuis la 3.24 ET que
        # PostgreSQL accepte tel quel ; le second est une invention de SQLite
        # qu'il faudrait traduire. Une SQL portable vaut mieux qu'une règle de
        # traduction de plus.
        return _inserer_en_lot(
            self.conn, "INSERT INTO ticks (pair, ts_ms, price)",
            "ON CONFLICT DO NOTHING", rows)

    def upsert_candles(self, candles: Sequence[Candle]) -> int:
        """Une bougie en cours est réécrite à chaque flush jusqu'à sa clôture.

        `complete` ne peut que passer de 0 à 1, jamais l'inverse : une bougie
        observée entièrement puis réécrite par un tick tardif resterait
        complète. C'est pourquoi la clause DO UPDATE utilise `MAX` sur ce champ
        plutôt qu'une affectation directe.
        """
        if not candles:
            return 0
        rows = [
            (c.pair, c.tf_sec, c.ts_sec, c.open, c.high, c.low, c.close,
             c.tick_count, 1 if c.complete else 0)
            for c in candles
        ]
        return _inserer_en_lot(
            self.conn,
            """INSERT INTO candles
                   (pair, tf_sec, ts_sec, open, high, low, close, tick_count,
                    complete)""",
            """ON CONFLICT(pair, tf_sec, ts_sec) DO UPDATE SET
                   high       = MAX(candles.high, excluded.high),
                   low        = MIN(candles.low,  excluded.low),
                   close      = excluded.close,
                   tick_count = MAX(candles.tick_count, excluded.tick_count),
                   complete   = MAX(candles.complete,   excluded.complete)""",
            rows,
        )

    def insert_payouts(self, ts_sec: int, pairs: Iterable[PairInfo]) -> int:
        """Relevé horodaté des paires — SEULEMENT quand quelque chose change.

        Mesuré sur la collecte réelle : 407 907 lignes enregistrées, 20 168
        porteuses d'information. **95,1 % de redondance**, un facteur 20. À 183
        paires relevées toutes les cinq minutes, c'est 52 704 lignes par jour
        qui répètent la précédente — et c'est ce qui a épuisé le quota du
        stockage distant avant la fin de la campagne.

        Aucune règle du §2.3 ne bouge. `payout_at` prend « le relevé antérieur
        le plus proche » : une valeur inchangée est déjà représentée par le
        dernier point de changement. Et l'absence de ligne ne se confond pas
        avec l'absence de collecte — c'est `uptime` qui dit quand on écoutait.
        """
        rows = []
        for p in pairs:
            etat = (p.payout_pct, 1 if p.is_open else 0)
            if self._dernier_payout.get(p.name) == etat:
                continue
            self._dernier_payout[p.name] = etat
            rows.append((ts_sec, p.name, etat[0], etat[1]))
        if not rows:
            return 0
        return _inserer_en_lot(
            self.conn,
            "INSERT INTO payouts (ts_sec, pair, payout_pct, is_open)",
            """ON CONFLICT (ts_sec, pair) DO UPDATE SET
                   payout_pct = excluded.payout_pct,
                   is_open    = excluded.is_open""",
            rows)

    def heartbeat(self, ts_sec: int, n_pairs: int) -> None:
        self.conn.execute(
            "INSERT INTO uptime (ts_sec, n_pairs) VALUES (?,?) "
            "ON CONFLICT (ts_sec) DO UPDATE SET n_pairs = excluded.n_pairs",
            (ts_sec, n_pairs),
        )

    def counts(self) -> dict[str, int]:
        return _counts(self.conn)

    def close(self) -> None:
        self.conn.commit()
        self.conn.close()


class MarketReader:
    """Lecture des tables de marché. Le descripteur est en `mode=ro` : une
    écriture lève, elle ne corrompt pas."""

    def __init__(self, conn: sqlite3.Connection):
        self.conn = conn

    def counts(self) -> dict[str, int]:
        return _counts(self.conn)

    def tailles(self) -> dict:
        """La place occupée, en octets : {"total": …, "tables": {…}}, la plus
        grosse table d'abord. Lue dans le catalogue — rien n'est parcouru, la
        sonde peut l'appeler. `total` vaut None si le moteur ne le dit pas.

        Elle existe parce que le quota de stockage d'une base gratuite (0,5 Go
        chez Neon) se constatait au refus d'écrire, et que chaque relève reçoit
        TOUT l'historique : la base grossit d'une bascule à l'autre."""
        from maxprofit.store import postgres
        try:
            if postgres.est_postgres(self.conn):
                total = self.conn.execute(
                    "SELECT pg_database_size(current_database())").fetchone()
                tables = self.conn.execute(
                    "SELECT c.relname, pg_total_relation_size(c.oid) "
                    "FROM pg_class c JOIN pg_namespace n "
                    "ON n.oid = c.relnamespace WHERE n.nspname = 'public' "
                    "AND c.relkind = 'r'").fetchall()
                return {"total": int(total[0]) if total and total[0] else None,
                        "tables": dict(sorted(
                            ((str(t), int(v)) for t, v in tables),
                            key=lambda kv: -kv[1]))}
            pages = self.conn.execute("PRAGMA page_count").fetchone()[0]
            page = self.conn.execute("PRAGMA page_size").fetchone()[0]
            return {"total": int(pages) * int(page), "tables": {}}
        except Exception:                                # noqa: BLE001
            return {"total": None, "tables": {}}

    def couverture(self, fenetre_sec: int | None = None,
                   trou_max_sec: int = 90, maintenant: int | None = None) -> dict:
        """Part du temps réellement collectée, depuis les battements de cœur.

        C'est LE chiffre de la campagne du §2 : « quatorze jours de données
        continues ». Une base qui grossit ne prouve rien — elle grossit aussi
        en collectant deux heures par jour.

        **La fenêtre se termine MAINTENANT, pas au dernier battement.** Sans
        cela, une collecte arrêtée depuis cinq heures ne comptait pas ces cinq
        heures : la fenêtre s'arrêtait juste avant, et le silence en cours
        n'apparaissait nulle part. La panne la plus importante — celle qui dure
        encore — était la seule à ne pas être mesurée.

        `fenetre_sec` limite au passé récent. Le cumul depuis le premier
        battement répond à « comment cela s'est-il passé depuis le début » ; il
        est tiré vers le bas par des pannes anciennes et déjà réparées, et ne
        remonte plus quoi qu'on fasse. La question utile — « est-ce que ça
        marche EN CE MOMENT » — demande une fenêtre glissante.

        `trou_max_sec` doit rester supérieur à l'intervalle de battement, sinon
        chaque battement compterait pour une interruption.
        """
        import time as _t

        # ⚠ CALCULÉE PAR LE SERVEUR (29/10). La sonde relisait ici TOUTE la
        # table des battements, deux fois par appel (fenêtre de 24 h et
        # cumul), toutes les cinq minutes : 40 % du transfert sortant mesuré
        # par /transfert, et un volume qui grossissait chaque jour avec la
        # table. Les mêmes nombres viennent d'une seule ligne d'agrégats :
        # premier et dernier battement, et les écarts > `trou_max_sec` entre
        # deux battements consécutifs DE LA FENÊTRE (LAG sur les seules lignes
        # retenues, comme l'ancien calcul sur `dans`). Le résultat est
        # identique (tests/test_couverture.py le compare à l'ancien calcul).
        maintenant = int(maintenant if maintenant is not None else _t.time())
        borne = maintenant - fenetre_sec if fenetre_sec else 0
        ligne = self.conn.execute(
            "SELECT MIN(ts_sec), MAX(ts_sec), "
            "SUM(CASE WHEN e > ? THEN 1 ELSE 0 END), "
            "SUM(CASE WHEN e > ? THEN e ELSE 0 END), "
            "MAX(CASE WHEN e > ? THEN e ELSE 0 END), "
            "MAX(CASE WHEN e > ? THEN ts_sec END) "
            "FROM (SELECT ts_sec, ts_sec - LAG(ts_sec) OVER (ORDER BY ts_sec) "
            "AS e FROM uptime WHERE ts_sec >= ?) AS s",
            (trou_max_sec, trou_max_sec, trou_max_sec, trou_max_sec, borne),
        ).fetchone()
        vide = {"fenetre_sec": 0, "collecte_sec": 0, "part": 0.0,
                "interruptions": 0, "plus_long_trou_sec": 0}
        if ligne is None or ligne[0] is None:
            return vide
        premier, dernier = int(ligne[0]), int(ligne[1])
        trous = int(ligne[2] or 0)
        somme = int(ligne[3] or 0)
        plus_long = int(ligne[4] or 0)
        reprise = None if ligne[5] is None else int(ligne[5])

        debut = maintenant - fenetre_sec if fenetre_sec else premier
        fenetre = maintenant - debut
        if fenetre <= 0:
            return vide
        # Le silence AVANT le premier battement de la fenêtre et APRÈS le
        # dernier sont des interruptions comme les autres.
        for trou in (premier - debut, maintenant - dernier):
            if trou > trou_max_sec:
                trous += 1
                somme += trou
                plus_long = max(plus_long, trou)

        collecte = max(0, fenetre - somme)
        # Temps écoulé depuis la fin de la dernière interruption. C'est le seul
        # chiffre qui réagit IMMÉDIATEMENT : une moyenne sur 24 h met 24 h à
        # oublier un trou de huit heures, et affiche 66 % pendant tout ce temps
        # alors que la collecte est parfaite depuis une heure. Les deux sont
        # vraies ; celle-ci répond à « est-ce que ça marche là, maintenant ».
        continue_sec = maintenant - dernier if maintenant > dernier else 0
        if maintenant - dernier <= trou_max_sec:
            continue_sec = maintenant - (reprise if reprise is not None
                                         else premier)
        return {
            "fenetre_sec": fenetre,
            "collecte_sec": collecte,
            "part": collecte / fenetre,
            "interruptions": trous,
            "plus_long_trou_sec": plus_long if trous else 0,
            "continue_depuis_sec": continue_sec,
            "en_cours": maintenant - dernier <= trou_max_sec,
        }

    def payout_at(self, pair: str, ts_sec: int) -> PairInfo | None:
        """Payout EN VIGUEUR à `ts_sec` : le relevé antérieur le plus proche.

        C'est la règle du §2.3, et elle est ici plutôt que dans le moteur de
        backtest pour qu'il n'y ait pas deux façons de la calculer. Retourne
        `None` si aucun relevé n'est antérieur — auquel cas le trade ne doit pas
        être généré du tout, jamais estimé avec le payout d'aujourd'hui.
        """
        row = self.conn.execute(
            """SELECT pair, payout_pct, is_open FROM payouts
               WHERE pair = ? AND ts_sec <= ?
               ORDER BY ts_sec DESC LIMIT 1""",
            (pair, ts_sec),
        ).fetchone()
        if row is None:
            return None
        # Accès POSITIONNEL, et colonnes énumérées dans le SELECT. Le pilote
        # libSQL ne garantit pas l'accès par nom que donne `sqlite3.Row`, et un
        # `SELECT *` rendrait la position dépendante de l'ordre des colonnes
        # dans le schéma — donc d'une future migration.
        return PairInfo(row[0], bool(row[2]), int(row[1]))

    def candles(self, pair: str, tf_sec: int, start_sec: int, end_sec: int) -> list[Candle]:
        """Bougies de `[start_sec, end_sec)`, ordonnées. Les bougies non
        exploitables ne sont PAS filtrées : c'est au moteur d'appliquer le §2.4
        et de compter les exclusions, un filtrage ici rendrait le taux
        d'exclusion inobservable."""
        if start_sec > end_sec:
            raise BotError(f"Fenêtre inversée : {start_sec} > {end_sec}")
        rows = self.conn.execute(
            """SELECT pair, tf_sec, ts_sec, open, high, low, close,
                      tick_count, complete
               FROM candles
               WHERE pair = ? AND tf_sec = ? AND ts_sec >= ? AND ts_sec < ?
               ORDER BY ts_sec""",
            (pair, tf_sec, start_sec, end_sec),
        ).fetchall()
        return [
            Candle(
                pair=r[0], tf_sec=r[1], ts_sec=r[2],
                open=r[3], high=r[4], low=r[5], close=r[6],
                tick_count=r[7], complete=bool(r[8]),
            )
            for r in rows
        ]

    def candles_de(self, pairs: Sequence[str], tf_sec: int,
                   start_sec: int) -> dict[str, list[Candle]]:
        """Les bougies de PLUSIEURS paires depuis `start_sec`, en UNE requête.

        Avec une base distante, chaque requête coûte un aller-retour réseau :
        une par paire et par passage faisait l'essentiel du temps de la course.
        """
        sortie: dict[str, list[Candle]] = {p: [] for p in pairs}
        if not pairs:
            return sortie
        marques = ",".join("?" * len(pairs))
        rows = self.conn.execute(
            f"""SELECT pair, tf_sec, ts_sec, open, high, low, close,
                       tick_count, complete
                FROM candles
                WHERE tf_sec = ? AND ts_sec >= ? AND pair IN ({marques})
                ORDER BY pair, ts_sec""",
            (tf_sec, start_sec, *pairs),
        ).fetchall()
        for r in rows:
            sortie[r[0]].append(Candle(
                pair=r[0], tf_sec=r[1], ts_sec=r[2],
                open=r[3], high=r[4], low=r[5], close=r[6],
                tick_count=r[7], complete=bool(r[8])))
        return sortie

    def tick_paths(self, pair: str, start_sec: int,
                   end_sec: int) -> list[CheminTicks]:
        """Les chemins de `[start_sec, end_sec)`, ordonnés, non décompressés.

        Rendus compressés volontairement : un appelant qui veut seulement
        savoir COMBIEN de ticks couvrent une période lit `n_ticks` sans payer
        la décompression, et celui qui veut les ticks appelle `ticks()`.
        """
        if start_sec > end_sec:
            raise BotError(f"Fenêtre inversée : {start_sec} > {end_sec}")
        rows = self.conn.execute(
            """SELECT pair, minute_sec, n_ticks, echelle, chemin
               FROM tick_paths
               WHERE pair = ? AND minute_sec >= ? AND minute_sec < ?
               ORDER BY minute_sec""",
            (pair, start_sec, end_sec),
        ).fetchall()
        return [
            CheminTicks(pair=r[0], minute_sec=int(r[1]), n_ticks=int(r[2]),
                        echelle=int(r[3]), octets=bytes(r[4]))
            for r in rows
        ]

    def ticks(self, pair: str, start_sec: int, end_sec: int) -> list[Tick]:
        """Les ticks de `[start_sec, end_sec[`, à la SECONDE près.

        ⚠ La fenêtre est élargie aux minutes qui la couvrent avant
        l'interrogation, puis les ticks sont filtrés à la seconde.

        Sans cet élargissement, une fenêtre plus courte qu'une minute rend le
        vide : `tick_paths` filtre sur `minute_sec`, qui est un multiple de 60,
        et une fenêtre de seize secondes n'en contient aucun. Le symptôme est
        cruel — pas d'erreur, une liste vide, et l'appelant conclut « pas de
        données à cet instant » alors que la minute est en base. C'est arrivé
        au premier usage réel, en comparant un prix de règlement du broker à
        notre propre flux.

        Les minutes MANQUANTES ne sont pas comblées : une minute sans ligne est
        une minute non collectée, et la distinguer d'un marché immobile est
        tout l'intérêt de ne jamais écrire de chemin vide. L'appelant qui a
        besoin de continuité compare `tick_paths()` à la grille des minutes.
        """
        if start_sec > end_sec:
            raise BotError(f"Fenêtre inversée : {start_sec} > {end_sec}")
        premiere = (start_sec // MINUTE_SEC) * MINUTE_SEC
        derniere = -(-end_sec // MINUTE_SEC) * MINUTE_SEC
        debut_ms, fin_ms = start_sec * 1000, end_sec * 1000
        sortie: list[Tick] = []
        for chemin in self.tick_paths(pair, premiere, derniere):
            sortie.extend(t for t in decoder(chemin)
                          if debut_ms <= t.ts_ms < fin_ms)
        return sortie

    def last_candle_ts_sec(self) -> int | None:
        row = self.conn.execute("SELECT MAX(ts_sec) FROM candles").fetchone()
        return None if row is None or row[0] is None else int(row[0])

    def last_heartbeat_sec(self) -> int | None:
        row = self.conn.execute("SELECT MAX(ts_sec) FROM uptime").fetchone()
        return None if row is None or row[0] is None else int(row[0])

    def close(self) -> None:
        self.conn.close()


def _counts(conn: sqlite3.Connection) -> dict[str, int]:
    return {
        table: int(conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0])
        for table in ("ticks", "tick_paths", "candles", "payouts", "uptime")
    }
