# Pré-inscription : l'engulfing joué tout de suite, une minute (`/engulfing1`, 02/12)

Demandé le 02/12 :

> « Essaie une étude à une tout suite après l'engulfing bougie englobante
> haussière trade à la hausse une minute de même pour baissière »

Paramètres figés : `docs/preinscription_engulfing1.json`, empreinte
`b8061b092bc328e9e48efba3cb1569bf9987da5b19b4568f27fe40efd9b47345`
(`etude_micro.empreinte`). Le protocole a été figé et poussé avant le code
(commit 6379657). La commande refuse de tourner si les paramètres embarqués
ne donnent plus cette empreinte.

## Ce qui change par rapport à `/engulfing`

- **`/engulfing`** (gel précédent) attendait que le prix revienne au niveau
  d'ouverture de la bougie englobée. Il jouait alors le sens opposé à
  l'englobante : une englobante haussière donnait un PUT.
- **`/engulfing1`** n'attend rien. Il joue dès la clôture de l'englobante,
  dans son sens, pour une minute. Le sens inverse est jugé lui aussi.

## Le motif

C'est exactement celui de `/engulfing` (`engulfing.motif`). c1 est la bougie
englobée, c2 la bougie englobante. Elles se suivent, et seuls les corps
comptent : les mèches n'entrent pas dans l'englobement.

| Motif | c1 | c2 | Englobement | Taille |
|---|---|---|---|---|
| Haussier | rouge | verte | ouverture de c2 ≤ clôture de c1, clôture de c2 ≥ ouverture de c1 | corps de c2 strictement plus grand |
| Baissier | verte | rouge | ouverture de c2 ≥ clôture de c1, clôture de c2 ≤ ouverture de c1 | corps de c2 strictement plus grand |

## Le trade

- **Décision** : à la clôture de c2.
- **Entrée** : dernier tick 2 s plus tard, daté de 10 s au plus.
- **Sortie** : dernier tick 60 s après l'entrée, soit 62 s après la
  décision, daté de 10 s au plus. Les minutes entre les deux doivent avoir
  leurs ticks.
- **Comme indiqué** : l'englobante haussière achète, la baissière vend.
- **À l'inverse** : le sens opposé.
- Une égalité est une perte. Seules les minutes jouables comptent : payout du
  flux ≥ 84 à l'entrée.

## Les six cases

| Case | Engulfings comptés |
|---|---|
| tous | tous |
| haussiers | les englobantes haussières |
| baissiers | les englobantes baissières |
| c2_petit | corps de c2 < 1,5 fois le corps médian |
| c2_moyen | corps de c2 de 1,5 fois (compris) à 3 fois (exclu) le corps médian |
| c2_grand | corps de c2 ≥ 3 fois le corps médian |

Le corps médian est la médiane des corps des 50 bougies qui précèdent c1.
Elles doivent se suivre et être suivies de c1. Sans elles, le motif ne compte
que dans tous, haussiers et baissiers.

Chaque case choisit son sens en exploration : « à l'inverse » s'il gagne
strictement plus souvent, sinon « comme indiqué ». Elle garde ce choix en
validation.

## Le jugement

- **Exploration** (06/10 → 02/11) : une case est retenue si son sens atteint
  52,0833 % sur au moins 300 décisions.
- **Validation** (03/11 → veille du lancement) : il faut au moins 100
  décisions. Bootstrap par blocs paire × jour (1 000 tirages, graine 7),
  puis Benjamini-Hochberg à 10 % sur les cases jugées.
- **Validée** : Benjamini-Hochberg la retient et son taux dépasse
  52,0833 %. Sinon, elle est non reproduite.
- **Confirmation** sur des jours postérieurs au lancement, sans argent réel,
  avant tout essai en démo. Une case validée n'est pas une stratégie.

## Précisions d'exécution, écrites avant le résultat

- **La période et le bloc** sont ceux du jour UTC de l'entrée. Un engulfing
  dont c2 est la bougie de 23 h 59 décide à minuit : il compte pour le jour
  suivant.
- **Deux engulfings qui se suivent** (c3 englobe c2, qui englobait c1)
  comptent tous les deux. Le premier trade sort à l'instant où le second
  entre : ils ne se chevauchent pas.
- **Rien d'autre n'est exigé** : ni espacement entre décisions, ni série de
  bougies continues, sauf les 50 bougies de la taille.
- **Un corps médian nul** (50 bougies sans corps) range l'englobante en
  grande : son corps est forcément positif.
- **Un même engulfing compte dans deux ou trois cases.**

## Limites connues, écrites avant le résultat

- **Six cases, liées entre elles** : tous réunit haussiers et baissiers, et
  les trois tailles se partagent les engulfings qui ont leurs 50 bougies. Le
  rapport dit combien de cases passeraient l'exploration par pur hasard.
- **Le point mort de 52,08 % suppose un payout de 92 %.** Une minute jouable
  à 84 % en demanderait 54,35 %.
- **Rien n'est ventilé par heure ni par paire × heure** : la confirmation
  EURJPY 22 h reste aveugle.
- **C'est une étude, pas un changement** : la course, la collecte, ZoneH1,
  les échéances et les configurations restent telles quelles.

## Lancer l'étude

Code : `maxprofit/live/engulfing1.py`. La passe traite une paire à la fois.
Elle reprend le motif de `/engulfing` et la lecture de `/imitation`
(bougies, payouts, ticks à la demande).

Banc local : sur 55 jours de bougies M1 d'une paire (79 120 bougies),
7 920 engulfings sont repérés en 0,08 s. La lecture des ticks fait l'essentiel
de la durée.

Tests : `tests/test_engulfing1.py`. Ils vérifient :
- le gel, et le refus de tourner sans lui ;
- le motif contre celui de `/engulfing` ;
- les signaux et leurs cases contre une relecture du protocole à la lettre,
  sur des bougies aléatoires avec des trous et des égalités ;
- qu'aucune décision ne lit le futur ;
- la taille de l'englobante à ses bornes (1,5 et 3 tout juste) ;
- le corps médian sur les 50 bougies d'avant c1, ni 49, ni 51, ni c1 ;
- des engulfings faits à la main, et des presque-engulfings ;
- la sortie 60 s après l'entrée, et non 60 s après la décision ;
- les issues aux ticks contre un recalcul brut ;
- la période et le bloc du jour de l'entrée (c2 à 23 h 59) ;
- un payout de 84 tout juste ;
- les deux sens et les égalités ;
- les cases, les verdicts, les seuils de 300 et de 100 décisions, le point
  mort exact, un taux au-dessus du seuil mais trop bruité, le hasard attendu
  et le détail par paire ;
- l'isolation du module ;
- une passe en lecture seule ;
- l'essai sans taux ;
- la commande, que `/engulfing` n'avale pas.

Quarante-sept erreurs injectées dans le code sont toutes détectées.

Commandes :
- **`/engulfing1 essai`** : le contrôle technique, sur une paire et deux
  jours, sans aucun taux.
- **`/engulfing1`** : l'étude complète. Un point d'avancement arrive après
  2 minutes, puis toutes les 10 minutes.
- **`/engulfing1 active`** : tout sur la base active.

La passe rend un rapport et quatre fichiers :
- `engulfing1_cases.csv` : chaque case et période, avec les gains comme
  indiqué et à l'inverse, les égalités, le sens choisi, le taux, l'IC et le
  verdict ;
- `engulfing1_details.csv` : les cases retenues, par paire ;
- `engulfing1_statuts.csv` : les engulfings jugés et écartés, par motif ;
- `engulfing1_donnees.csv` : les données lues.
