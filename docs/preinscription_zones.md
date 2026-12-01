# Pré-inscription : de nouvelles zones clés (`/zones`, 01/12)

Demandé le 01/12 :

> « Il y a la question de comment traces nos nouvelles zones clés comment
> tu comptes t'y prendre »

La proposition, Z1 et Z2 jugées dans les deux sens, a été acceptée le même
jour.

Paramètres figés : `docs/preinscription_zones.json`, empreinte
`e1ba5bfc25f82d3b99fc50ab4accd3d47f36e860997a86ae85fd0c7bfb8e309c`
(`etude_micro.empreinte`). Le protocole a été figé et poussé avant le code
(commit 3dbe0a4). La commande refuse de tourner si les paramètres embarqués
ne donnent plus cette empreinte.

## Pourquoi deux familles nouvelles

Aucun de ces essais n'a battu le point mort sur des jours jamais vus :
- ZoneH1 et ses variantes ;
- la zone inversée ;
- la prise de liquidité ;
- les chiffres ronds ;
- les douze niveaux de `/niveaux`.

Les niveaux évidents sont en cours sur les ordres réels, et les niveaux des
vidéos attendent la relance de `/imitation`. La plupart de ces zones
reposent sur une pique de bougies. Z1 et Z2 reposent sur d'autres idées.

- **Z1, la zone d'acceptation** : le prix où le marché a passé le plus de
  temps sur les 4 h ou les 24 h précédentes. La zone est là où le marché a
  accepté le prix, pas là où il a tourné une fois.
- **Z2, la zone respectée plusieurs fois** : au moins trois piques au même
  prix, à 0,02 % près, sur 24 h. C'est la règle de l'utilisateur, « deux
  touches la rendent plus ou moins fiable », en plus exigeant.

Une zone tracée à l'œil gagne toujours sur le graphique qui a servi à la
tracer. Ici, tout est écrit avant la mesure.

## Les règles

| Élément | Règle |
|---|---|
| Tolérance | τ(L) = 0,02 % de L, celle de ZoneH1 ; la bande de la zone est [L − τ, L + τ] |
| Touche respectée | venant d'en haut : clôture d'avant au-dessus de la bande, bas dans la bande ou dessous, clôture pas sous la bande (venant d'en bas : symétrique) ; deux bougies qui se suivent |
| Z1, profil | chaque bougie des H minutes d'avant (H = 240 ou 1 440) ajoute 1 à chaque case de 0,02 % que touche son étendue ; il faut au moins 80 % des minutes |
| Z1, nœud | une case dont le compte est au moins celui des trois cases de chaque côté, et au moins 5 % de H |
| Z2, pique | creux ou sommet strict sur w bougies de chaque côté (w = 5 ou 10), toutes consécutives |
| Z2, naissance | une pique, et au moins deux autres à τ près dans les 24 h d'avant : zone au prix moyen, sauf doublon |
| Z2, mort | sa première décision, une traversée (une clôture de l'autre côté de la bande), ou 24 h d'âge |
| Plusieurs zones | la plus proche de la clôture d'avant décide (à égalité, la plus basse) |
| Espacement | 5 minutes entre deux décisions d'une définition sur une paire ; une bougie arrêtée par l'espacement ne consomme pas de zone |

Il y a quatre définitions : Z1 sur 4 h, Z1 sur 24 h, Z2 à 5 bougies et Z2 à
10 bougies.

## Les deux sens

- **Rebond** : la zone tient. Venant d'en haut, on achète.
- **Cassure** : la zone cède. On joue le sens opposé.

Chaque case (définition × échéance) choisit son sens en exploration, puis
le garde en validation. C'est l'idée de l'utilisateur, « convertir ces
pertes », appliquée à la zone elle-même : une zone qui perd en rebond se
joue en cassure, à condition que sa perte se répète.

## L'exécution et le jugement

- **Décision** : à la clôture de la bougie qui touche la zone.
- **Entrée** : dernier tick 2 s plus tard.
- **Sortie** : à 1, 5 ou 15 minutes. Les deux ticks doivent dater de 10 s au
  plus, et les minutes entre les deux doivent avoir leurs ticks.
- Une égalité est une perte. Seules les minutes jouables comptent : payout
  du flux ≥ 84.
- **Exploration** (06/10 → 02/11) : une case est retenue si son sens atteint
  52,08 % sur au moins 300 décisions.
- **Validation** (03/11 → veille du lancement) : il faut au moins 100
  décisions. Bootstrap par blocs paire × jour (1 000 tirages), puis
  Benjamini-Hochberg à 10 %.
- **Confirmation** sur des jours futurs, sans argent réel, avant tout essai
  en démo.

## Précisions d'exécution, écrites avant le résultat

- **Ordre des opérations sur une bougie** :
  1. les zones Z2 de 24 h meurent ;
  2. on décide ;
  3. la clôture fait mourir les zones traversées ;
  4. les piques confirmées font naître leurs zones.

  Une zone née à la clôture de i décide donc à partir de i + 1.
- **Une bougie à la fois creux et sommet** : le creux passe d'abord. La
  grappe d'une pique ne compte que les piques des bougies d'avant, jamais
  celle de sa propre bougie.
- **Le côté d'une zone à sa naissance** est celui de la clôture de sa
  bougie de naissance. Il vaut 0 si cette clôture est dans la bande.
- **La largeur des cases** de Z1 est fixée par la première clôture lue de
  la paire.

## Limites connues, écrites avant le résultat

- **12 cases.** Le rapport dit combien en passeraient l'exploration par pur
  hasard.
- **Un trader choisit, un code applique.** Toutes les touches respectées
  comptent, pas seulement les « belles ».
- **Rien n'est ventilé par heure ni par paire × heure** : la confirmation
  EURJPY 22 h reste aveugle.
- **C'est une étude, pas un changement** : la course, la collecte, ZoneH1,
  les échéances et les configurations restent telles quelles.

## Lancer l'étude

Code : `maxprofit/live/zones.py`. La passe traite une paire à la fois et
réutilise la lecture de `/imitation` (bougies, payouts, ticks à la demande).

Banc local : 55 jours de bougies M1 d'une paire en 11 s pour les quatre
définitions, sans mémoire notable, avec 1 700 à 2 400 décisions par
définition.

Tests : `tests/test_zones.py`. Ils vérifient :
- le gel ;
- la touche respectée ;
- le profil contre un calcul direct ;
- les décisions contre une relecture du protocole à la lettre, sur des
  bougies aléatoires avec des trous et des égalités ;
- qu'aucune décision ne lit le futur ;
- des zones Z1 et Z2 faites à la main : naissance, traversée, 24 h, deux
  piques seulement, profil incomplet ;
- chaque seuil à sa limite (80 % du profil, 5 % du nœud, voisins à trois
  cases, 24 h tout juste) ;
- la zone la plus proche ;
- la pique à cheval sur un trou ;
- le creux et le sommet sur la même bougie ;
- le côté de naissance ;
- l'espacement ;
- les issues aux ticks à chaque échéance contre un recalcul brut ;
- les cases et les verdicts ;
- l'isolation du module ;
- une passe en lecture seule ;
- l'essai sans taux ;
- la commande.

Trente-cinq erreurs injectées dans le code sont toutes détectées.

Commandes :
- **`/zones essai`** : le contrôle technique, sur une paire et deux jours,
  sans aucun taux.
- **`/zones`** : l'étude complète. Un point d'avancement arrive après
  2 minutes, puis toutes les 10 minutes.
- **`/zones active`** : tout sur la base active.

La passe rend un rapport et quatre fichiers :
- `zones_cases.csv` : chaque case et période, avec les gains en rebond et en
  cassure, les égalités, le sens choisi, le taux, l'IC et le verdict ;
- `zones_details.csv` : les cases retenues, par paire ;
- `zones_statuts.csv` : les décisions jugées et écartées, par motif ;
- `zones_donnees.csv` : les données lues.
