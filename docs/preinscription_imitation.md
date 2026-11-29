# Pré-inscription : imiter les traders des vidéos (`/imitation`, 29/11)

Demandé le 29/11 :

> « Analyse ce qu'il fait dans la vidéo essaie de faire comme lui … il fait
> 7/8 essaie d'en faire de même dans les codes »

puis, avec deux vidéos de plus :

> « Je te donne les vidéos de ceux qui gagnent »

Paramètres figés : `docs/preinscription_imitation.json`, empreinte
`704a7d5cfcdbb7c00e81b466286a0952417affb52d0effb55e1ec83601b21a7a`
(`etude_micro.empreinte`). Le protocole a été figé et poussé avant le code
(commit 4032bd1). La commande refuse de tourner si les paramètres embarqués
ne donnent plus cette empreinte.

## Ce que font les traders des vidéos

Les trois vidéos viennent du même compte, et la méthode est la même :
compte « QT Real » au solde masqué, payout 92 %, bougies d'une minute,
trades d'une minute.

| Vidéo | Paire | Ce qu'on voit | Trades | Décisions |
|---|---|---|---|---|
| 1 | AUD/NZD OTC | forte baisse ; lignes à 1,13299 et 1,12637 | 7 gagnés sur 8 | 4 sur 5 |
| 2 | USD/BRL OTC (non collectée) | étendue entre 4,2341 et 4,2066 | — | — |
| 3 | NZD/JPY OTC | étendue sous 87,622 | 4 gagnés sur 5 | 3 sur 4 |

Sur les deux lignes qu'il trace, le trader fait toujours la même chose.
- Il place un niveau au plus haut et au plus bas des 15 à 60 dernières
  minutes.
- Il lit la tendance sur l'ordre de ces deux extrêmes.
- Il joue une minute dans quatre situations :
  - le **repli dans la tendance** : il vend un rebond vert dans une baisse ;
  - le **rejet d'un niveau** : le prix touche la ligne et repart ;
  - la **cassure** : il joue dans le sens de la cassure ou, juste après, vers
    le niveau cassé (les deux sens sont dans les vidéos) ;
  - le **retour sur un niveau cassé** : il vend quand le prix revient sur le
    support qu'il vient de casser.

Il double souvent la mise : 8 trades, ce ne sont que 5 décisions. Avec une
pièce, 4 décisions gagnées sur 5 (ou mieux) arrivent une séance sur cinq
environ (18,75 %).

## Les règles codées (5 règles × 3 fenêtres = 15 cases)

Pour la bougie i et une fenêtre de N = 15, 30 ou 60 bougies :
- H et B sont le plus haut et le plus bas des N bougies jusqu'à i ;
- Hp et Bp sont le plus haut et le plus bas des N bougies d'avant ;
- la tendance est baissière si le plus haut est plus ancien que le plus
  bas, haussière dans le cas inverse.

| Règle | Vente si… (l'achat est symétrique) |
|---|---|
| Repli | tendance baissière, bougie verte, clôture sous le milieu de H et B |
| Rejet | le haut atteint Hp, la clôture reste au plus à Hp |
| Cassure | clôture sous Bp |
| Retour | une cassure à la baisse dans les 5 bougies d'avant, et la clôture à moins d'une demi-étendue médiane du niveau cassé |
| Combinée | les quatre règles qui se déclenchent vont toutes dans le même sens |

Les règles exigent 120 bougies consécutives. Chaque case choisit son sens en
exploration : « comme eux », ou « à l'inverse » s'il gagne strictement plus
souvent.

## L'exécution

- **Décision** : à la clôture de la bougie.
- **Entrée** : dernier tick 2 s plus tard.
- **Sortie** : dernier tick 60 s après la décision, c'est-à-dire à la fin de
  la minute suivante, comme dans les vidéos.
- Les deux ticks doivent dater de 10 s au plus, et les minutes de l'entrée
  à la sortie doivent avoir leurs ticks.
- Une égalité est une perte.
- Seules les minutes jouables comptent : payout du flux ≥ 84.

## Les trois temps et les séances

- **Exploration** (du 06/10 au 02/11) : une case est retenue si son sens
  atteint 52,08 % sur au moins 300 décisions.
- **Validation** (du 03/11 à la veille) : il faut au moins 100 décisions.
  Bootstrap par blocs paire × jour (1 000 tirages), puis Benjamini-Hochberg
  à 10 %.
- **Confirmation** sur des jours futurs, sans argent réel.

Les séances sont comptées dans le sens « comme eux ». Par paire et par
période, les décisions sont coupées en blocs consécutifs de 5, puis de 8.
Le rapport compte ensuite :
- la part des blocs de 5 avec au moins 4 gains (une pièce : 18,75 %) ;
- la part des blocs de 8 avec au moins 7 gains (une pièce : 3,52 %) ;
- la plus longue série de gains, avec la paire et le jour.

Ces chiffres montrent combien de « séances comme dans les vidéos » la
méthode produit d'elle-même.

## Limites connues, écrites avant le résultat

- **Un trader choisit**, un code applique. Les règles prennent toutes les
  minutes où la situation se présente, pas seulement celles que le trader
  aurait jugées belles. C'est voulu : une méthode qui ne marche que sur les
  minutes choisies à l'œil ne se teste pas, et ne s'enseigne pas.
- **Les deux sens de la cassure** sont dans les vidéos. La case « cassure »
  laisse l'exploration choisir.
- **USD/BRL n'est pas collectée** : la vidéo 2 est imitée sur nos 20
  paires, qui comptent AUD/NZD et NZD/JPY (vidéos 1 et 3).
- **15 cases.** Le rapport dit combien en passeraient l'exploration par pur
  hasard.
- **Rien n'est ventilé par heure ni par paire × heure** : la confirmation
  EURJPY 22 h reste aveugle.
- **C'est une étude, pas un changement** : la course, la collecte, ZoneH1,
  les échéances et les configurations restent telles quelles.

## Lancer l'étude

Code : `maxprofit/live/imitation.py`. La passe traite une paire à la fois.
Les signaux se calculent au fil des bougies : des deques monotones donnent
les extrêmes et leurs rangs, et une médiane glissante donne les étendues.
L'issue aux ticks est calculée une fois par bougie qui déclenche, et seuls
des comptes sont gardés.

Banc local : une paire sur 41 jours en 3,5 s, avec un pic de 43 Mo.

Tests : `tests/test_imitation.py`. Ils vérifient :
- les extrêmes et la médiane glissants contre un calcul direct ;
- les signaux contre une relecture du protocole à la lettre, sur des
  bougies aléatoires avec des égalités et des trous ;
- qu'aucun signal ne lit le futur ;
- des signaux faits à la main ;
- les issues aux ticks contre un recalcul brut, sur des ticks irréguliers,
  des minutes sans ticks, des payouts changeants et des ticks vieux de 10 s
  tout juste ;
- les séances et les séries ;
- la période et le bloc de l'entrée ;
- les cases et les verdicts ;
- que les lectures restent dans les bornes de l'étude ;
- la lecture seule de bout en bout, l'essai sans taux, et la commande.

Trente-deux erreurs injectées volontairement dans le code sont toutes
détectées.

Commandes :
- **`/imitation essai`** : le contrôle technique sur une paire et deux
  jours, sans aucun taux.
- **`/imitation`** : l'étude complète. Un point d'avancement arrive après
  2 minutes, puis toutes les 10 minutes.
- **`/imitation active`** : tout sur la base active.

La passe rend un rapport et cinq fichiers :
- `imitation_cases.csv` : chaque case et période, avec les gains « comme
  eux » et « à l'inverse », les égalités, le sens choisi, le taux, l'IC et
  le verdict ;
- `imitation_details.csv` : les cases retenues, par paire ;
- `imitation_seances.csv` : les séances de 5 et 8, et la plus longue série
  de chaque case ;
- `imitation_statuts.csv` : les décisions jugées et écartées ;
- `imitation_donnees.csv` : les données lues.
