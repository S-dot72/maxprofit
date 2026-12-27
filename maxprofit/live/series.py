"""
`/series` : ce qui nous fait perdre.

Demandé le 27/12 : « Dans les séries de pertes regarde ce qui nous fait
perdre ». Trois lectures :

- les séries de trois pertes ou plus, et ce qu'elles ont coûté ;
- le solde de chaque pas de martingale : une série ne coûte pas pareil selon
  la mise de ses derniers pas ;
- les cas soupçonnés (`apprentissage.suspects`), un par un : combien d'ordres
  gagnés quand le cas est là, combien sans lui, sur les ordres réels et sur le
  rejeu.

Les ordres passés avant le 27/12 ne portent pas leurs contacts : ils sont
relus dans les bougies d'alors, quand la base les a encore.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable, Mapping, Sequence

from maxprofit.apprentissage.contacts import (
    _corps_proche, mesures_des_contacts)
from maxprofit.apprentissage.contexte import FENETRE
from maxprofit.apprentissage.suspects import (
    SUSPECTS, Compte, compter, ecart, hasard)

#: Une série : trois pertes d'affilée ou plus.
SERIE = 3
#: En dessous de tant d'ordres d'un côté, un écart ne prouve rien.
ASSEZ = 20
#: Un écart est net quand le hasard en fait autant moins d'une fois sur vingt.
#: Sur douze cas essayés, un cas innocent passerait ce seuil une fois sur
#: deux : « ⚠ » le divise donc par le nombre de cas (Bonferroni).
NET = 0.05


def _contexte(o) -> dict:
    return (o.brut or {}).get("contexte") or {}


def contacts_de_l_ordre(o, bougies: Sequence) -> dict[str, float]:
    """Les contacts d'un ordre passé, relus dans les bougies d'alors. Vide si
    la bougie de sa décision n'y est pas : mieux vaut ne rien dire."""
    ctx = _contexte(o)
    if "distance_niveau" not in ctx or "elan_15m" not in ctx:
        return {}
    call = o.sens == "call"
    sens = 1 if call else -1
    closes = [k for k, b in enumerate(bougies)
              if b.ts_sec + 60 <= o.clic_ts_ms // 1000]
    for k in reversed(closes[-3:]):
        vue = bougies[max(0, k + 1 - FENETRE):k + 1]
        if len(vue) < 61:
            continue
        amplitude = sum(b.high - b.low for b in vue[-60:]) / 60 or 1e-12
        # La bougie de la décision est celle qui redonne l'élan noté alors.
        elan = (vue[-1].close - vue[-16].close) * sens / amplitude
        if abs(elan - ctx["elan_15m"]) > 0.02:
            continue
        # Le niveau se déduit de la distance notée, puis se cale sur le corps
        # de la bougie qui l'a créé : la distance est arrondie.
        approche = vue[-1].close - sens * ctx["distance_niveau"] * amplitude
        niveau = min((_corps_proche(b, call) for b in vue[:-12]),
                     key=lambda p: abs(p - approche))
        if abs(niveau - approche) > 0.02 * amplitude:
            return {}
        return mesures_des_contacts(vue, call, niveau, amplitude)
    return {}


def contextes_relus(ordres: Iterable, lire: Callable, cache: dict
                    ) -> list[dict]:
    """Le contexte de chaque ordre, contacts relus s'il ne les porte pas.

    `lire(paire, debut, fin)` rend les bougies M1. `cache` (clic en ms →
    mesures) évite de les redemander : la base est distante.
    """
    ordres = list(ordres)
    sans_bougies: set[str] = set()
    for o in sorted(ordres, key=lambda o: -(o.clic_ts_ms or 0)):
        if "contact_rang" in _contexte(o) or o.clic_ts_ms in cache \
                or o.pair in sans_bougies:
            continue
        clic = o.clic_ts_ms // 1000
        bougies = lire(o.pair, clic - 60 * (FENETRE + 3), clic)
        if not bougies:
            # Du plus récent au plus ancien : la base n'a rien d'avant.
            sans_bougies.add(o.pair)
            continue
        cache[o.clic_ts_ms] = contacts_de_l_ordre(o, bougies)
    return [{**cache.get(o.clic_ts_ms, {}), **_contexte(o)} for o in ordres]


def series_de_pertes(ordres: Sequence, longueur: int = SERIE) -> list[list]:
    """Les séries d'au moins `longueur` pertes, dans l'ordre des clics."""
    sortie, courante = [], []
    for o in [*ordres, None]:
        if o is not None and o.resultat == "loose":
            courante.append(o)
            continue
        if len(courante) >= longueur:
            sortie.append(courante)
        courante = []
    return sortie


def _ligne(nom: str, c: Compte | None) -> str:
    if not c or not (c[0] or c[2]):
        return f"   {nom} : pas encore mesuré"
    avec = f"{c[1] / c[0]:.0%} ({c[1]}/{c[0]})" if c[0] else "jamais vu"
    return (f"   {nom} : {avec}, "
            + (f"sinon {c[3] / c[2]:.0%} ({c[3]}/{c[2]})" if c[2] else
               "toujours là"))


def _court(c: Compte | None) -> str:
    """« 48 % / 55 % » : gagnés avec le cas, puis sans lui."""
    def taux(g, n):
        return f"{g / n:.0%}" if n else "—"
    return f"{taux(c[1], c[0])} / {taux(c[3], c[2])}" if c else "—"


def _verdict(reel: Compte | None, rejeu: Compte | None) -> str:
    """« ⚠ » : perd sur vos ordres ET au rejeu, et l'un des deux écarts tient
    même en comptant tous les cas essayés. « 👀 » : l'un des deux passe 95 %
    sans être contredit par l'autre. « » : rien de net."""
    comptes = [c for c in (reel, rejeu) if ecart(c) is not None]
    if not comptes or min(ecart(c) for c in comptes) <= 0:
        return ""
    probables = [hasard(c) for c in comptes if min(c[0], c[2]) >= ASSEZ]
    if len(comptes) == 2 and probables \
            and min(probables) <= NET / len(SUSPECTS):
        return "⚠"
    return "👀" if probables and min(probables) <= NET else ""


def texte(ordres: Sequence, contextes: Sequence[Mapping],
          rejeu: Mapping[str, Compte] | None,
          profit: Callable[[object], float]) -> str:
    """Le message de /series. `ordres` dans l'ordre des clics, `contextes` en
    regard ; `rejeu` : les comptes des signaux rejoués."""
    n = len(ordres)
    if not n:
        return "🔎 Aucun ordre dénoué : rien à analyser."
    relus = sum("contact_rang" in c for c in contextes)
    lignes = [f"🔎 <b>Ce qui nous fait perdre</b> — {n} ordres, contacts "
              f"mesurés sur {relus}"]

    series = series_de_pertes(ordres)
    perdants = [o for s in series for o in s]
    cout, total = sum(map(profit, perdants)), sum(map(profit, ordres))
    q = sum(o.resultat == "loose" for o in ordres) / n
    attendues = (q ** SERIE + (n - SERIE) * (1 - q) * q ** SERIE
                 if n >= SERIE else 0.0)
    lignes.append(
        f"\n<b>Séries de {SERIE} pertes ou plus</b> : {len(series)} (le hasard "
        f"en donnerait {attendues:.0f})\nElles ont coûté {cout:+.2f} $ ; tous "
        f"les autres ordres : {total - cout:+.2f} $")

    pas: dict[int, list] = {}
    for o, c in zip(ordres, contextes):
        if c.get("pas"):
            pas.setdefault(int(c["pas"]), []).append(o)
    if pas:
        lignes.append("\n<b>Par pas de martingale</b> (gagnés, puis solde)")
        for k, v in sorted(pas.items()):
            g = sum(o.resultat == "win" for o in v)
            lignes.append(f"• pas {k} : {g}/{len(v)} · "
                          f"{sum(map(profit, v)):+.2f} $")

    reels = compter((c, o.resultat == "win")
                    for o, c in zip(ordres, contextes))
    rejeu = rejeu or {}
    ids = {id(o) for o in perdants}
    nets, autres = [], []
    for s in SUSPECTS:
        r, j = reels.get(s.cle), rejeu.get(s.cle)
        rang = min(hasard(r), hasard(j))
        signe = _verdict(r, j)
        if not signe:
            autres.append((rang, f"• {s.libelle} : {_court(r)} · "
                                 f"{_court(j)}"))
            continue
        bloc = [f"{signe} <b>{s.libelle}</b>", _ligne("vos ordres", r),
                _ligne("rejeu", j)]
        vus = [(s.present(c), id(o) in ids, o.resultat == "win")
               for o, c in zip(ordres, contextes)
               if s.present(c) is not None]
        en_serie = [p for p, serie, _ in vus if serie]
        gains = [p for p, _, gagne in vus if gagne]
        if en_serie and gains:
            bloc.append(f"   présent dans {sum(en_serie) / len(en_serie):.0%} "
                        f"des pertes en série, {sum(gains) / len(gains):.0%} "
                        f"des gains")
        nets.append((signe != "⚠", rang, bloc))
    lignes.append("\n<b>Cas par cas</b> : ordres gagnés quand le cas est là, "
                  "et sinon")
    for _, _, bloc in sorted(nets, key=lambda x: x[:2]):
        lignes += bloc
    if not nets:
        lignes.append("Aucun cas ne fait perdre nettement.")
    if autres:
        lignes.append("\n<b>Sans écart net</b> (avec / sans : vos ordres · "
                      "rejeu)")
        lignes += [ligne for _, ligne in sorted(autres)]
    lignes.append(
        f"\n⚠ perd sur vos ordres et au rejeu, même en comptant les "
        f"{len(SUSPECTS)} cas essayés · 👀 peut encore être du hasard. Le rejeu "
        f"contient une partie de vos ordres.")
    return "\n".join(lignes)
