# Pré-inscription : confirmer trois filtres de `/experiences` (01/12)

Le 01/12, après une autopsie qui disait « contexte DÉFAVORABLE MESURÉ » :

> « Les contextes défavorable conduit souvent à un loss »

Paramètres figés : `docs/preinscription_filtres.json`, empreinte
`c009b27d16e003346a506bad1a8d1e0e191db997f8493e371adef1e72995711c`
(`etude_micro.empreinte`). Le protocole a été figé et poussé avant le code
(commit cda40da). Le calcul refuse de tourner si les paramètres embarqués ne
donnent plus cette empreinte.

## D'où viennent les trois filtres

`/experiences` du 01/12 rejoue les entrées confirmées 8f3 du 31/10 au 30/11.
Il coupe chaque variable en tiers sur les anciens jours (jusqu'au 20/11) et
y désigne le pire tiers. Il regarde ensuite ce tiers sur les jours récents.

Le seul test honnête de ce rapport est celui des jours récents : le pire
tiers y a été désigné AVANT, sur les anciens jours. Sur les anciens jours,
l'écart est gonflé, puisque le pire des trois tiers a été choisi là.

Pour chaque variable, on compare le pire tiers au reste, sur les jours
récents :

| Variable | Récents : reste − pire tiers | p unilatérale | Anciens (gonflé) |
|---|---|---|---|
| chemin parcouru par la série (≥ 1,40) | +14,3 pts | 0,005 | +2,3 pts |
| série dans le sens du trade (≥ 2 bougies) | +14,1 pts | 0,009 | +1,0 pt |
| taille de la bougie d'entrée (1,02 à 1,36 × la médiane) | +13,4 pts | 0,010 | +6,1 pts |
| changements de couleur sur 10 bougies (≥ 5) | +9,6 pts | 0,036 | +2,7 pts |
| ATR en % du prix (≥ 0,07) | +8,5 pts | 0,075 | +3,7 pts |
| durée des vagues du ZigZag (≥ 31 min) | +8,2 pts | 0,078 | +11,7 pts |
| … 13 autres variables | de −9,0 à +5,6 pts | ≥ 0,16 | |

Sur les 19 variables :
- **Benjamini-Hochberg à 10 %** retient les trois premières.
- **Bonferroni** n'en retient aucune : la meilleure donne 0,095.

Les deux premières mesurent presque la même chose : le trade entre au bout
d'une course dans son propre sens.

L'avertissement vient du rapport lui-même. L'**élan des 30 minutes** avait
le plus fort écart sur les anciens jours : son pire tiers gagnait 40,0 %,
contre 53,8 % sans lui. Sur les jours récents, ce tiers gagnait 52,6 %, et
l'écart avait disparu. Un écart qu'on n'éprouve pas sur des jours neufs n'est
qu'une hypothèse.

## Les filtres figés

| Filtre | Écarte | D'où |
|---|---|---|
| F1 | bougie d'entrée de 1,02 à 1,36 fois la médiane des 15 précédentes | EXP-020 B, retenu par Benjamini-Hochberg |
| F2 | série dans le sens du trade qui a parcouru 1,40 amplitude ou plus | retenu par Benjamini-Hochberg |
| F3 | vagues du ZigZag de 31 minutes ou plus | p = 0,078, mais son pire tiers perdait aussi sur les anciens jours (41,7 %) |
| F4 | F1 et F2 réunis | |

Une entrée est écartée dès qu'une condition est remplie, bornes `de ≤ x < a`.
Une entrée sans la variable est gardée.

Deux variables sont écartées volontairement :
- **La série de bougies** (`serie_sens`) est marquée ✅ au rapport. Elle
  mesure presque la même chose que F2, et sans son pire tiers elle ne garde
  que 27 % des entrées.
- **L'élan des 30 minutes** : voir plus haut.

## L'épreuve

- **Population** : les entrées confirmées rejouées par `/experiences`
  (ZoneH1, confirmation jusqu'à 3 bougies, règle de l'heure comprise). L'issue
  est prise à 15 minutes, l'échéance de la course.
- **Données** : les entrées du 01/12 00:00 UTC et après. Le rapport du 01/12
  lisait jusqu'au 30/11 06:58 : personne ne les a vues.
- **Un seul regard**, aux 600 premières entrées. Au rythme de 30 à 42 par
  jour, il faut deux à trois semaines.
  - Le rejeu ne garde que 30 jours. Si les 600 ne sont pas atteintes le 30/12,
    le regard porte sur les entrées acquises, s'il y en a au moins 300.
    Sinon, l'épreuve est non concluante.
- **Avant le regard** : `/experiences` dit combien d'entrées sont acquises,
  et combien chaque filtre en écarte. Aucun taux n'est affiché, et aucun n'est
  même gardé.
- **Le test** porte sur chaque filtre :
  - p est la part des tirages où les entrées gardées ne gagnent pas plus
    souvent que les entrées écartées ;
  - l'incertitude vient d'un bootstrap de 10 000 tirages par blocs
    paire × jour (graine 7) ;
  - Benjamini-Hochberg est appliqué à 10 % sur les quatre filtres.
- **Confirmé** : le filtre est retenu ET ses entrées gardées gagnent plus de
  52,0833 % (le seuil de rentabilité à 92 %).
  - Cela veut dire que le filtre aide, sur des entrées jamais vues.
  - Cela ne prouve pas que la stratégie filtrée gagne : il faudrait des
    milliers d'entrées.
- **Sinon**, le filtre est abandonné, et ses coupes ne se rechoisissent pas.
- **Le verdict**, une fois rendu, ne bouge plus : chaque rejeu le reprend du
  précédent.

## La puissance

Pour un filtre qui écarte un tiers des entrées, 600 entrées donnent les
chances suivantes de confirmer un vrai écart entre gardées et écartées :

| Vrai écart | Chances de confirmer |
|---|---|
| 13 points (celui des jours récents du 01/12) | environ 87 à 93 % |
| 10 points | 65 à 75 % |
| 6 points | 30 à 40 % |
| 4 points ou moins | le plus souvent inaperçu |

Les entrées d'une même paire et d'un même jour se ressemblent, ce qui retire
un peu de puissance.

## Ce qui ne change pas

- Aucune écriture en base.
- La course, la collecte, la stratégie, les entrées et les échéances restent
  telles quelles. Aucun filtre n'est appliqué à la course.
- Aucun argent réel. Un filtre confirmé n'entre dans la course, en démo, que
  sur l'accord de l'utilisateur.
- Aucune coupe ne se rechoisit après le gel, et aucun filtre ne s'ajoute à
  cette épreuve.

## Le code

- `maxprofit/live/experiences.py` : `confirmation_filtres`,
  `texte_confirmation`, `ecartee`, `benjamini_hochberg` et `_p_bootstrap`.
  La section s'affiche dans `/experiences`, sous la référence.
- `maxprofit/live/apprenti.py` passe le verdict du rejeu précédent.
  `VERSION_EXPERIENCES` passe à 18, pour un rejeu au démarrage.
- Le regard coûte environ 5 s de calcul, une seule fois.

Tests : `tests/test_experiences.py`. Ils vérifient :
- le gel ;
- les bornes des coupes ;
- l'absence de tout taux avant le regard ;
- que les entrées d'avant le gel n'entrent pas ;
- que le regard porte sur les 600 premières entrées seulement ;
- le verdict d'un filtre qui aide, d'un filtre qui écarte au hasard, d'un
  filtre qui n'écarte rien, et d'un filtre qui aide sans passer le seuil ;
- la date limite ;
- le verdict qui ne bouge plus ;
- Benjamini-Hochberg et le bootstrap.

Dix-sept erreurs injectées dans le code sont toutes détectées.

## Avenant du 02/12 : F1 et F3 écartent déjà dans la course

Demandé le 02/12 :

> « Je veux des filtres qui augmentent nos pourcentages de gain qui
> éliminent des ordres »

F1 et F3 sont les deux filtres dont le pire tiers perdait sur les deux
périodes du rejeu. La course étant en démo, ils écartent ses signaux **avant
leur confirmation** (`BOUGIE_ENTREE_EXCLUE` et `VAGUES_MAX_MINUTES` dans
`maxprofit/live/plan_demo.py`) :
- **F1** écarte une bougie d'entrée de 1,02 à 1,36 fois la médiane des 15
  précédentes. Sur le rejeu, ce tiers gagnait 45,1 % puis 43,4 % ; sans lui,
  la référence gagnait 51,2 % puis 56,7 %.
- **F3** écarte les vagues du ZigZag de 31 minutes ou plus, avec la même
  fonction que le rejeu. Ce tiers gagnait 41,7 % puis 46,8 % ; sans lui,
  53,3 % puis 55,0 %.

Leur réunion n'a pas été mesurée. Chacun retire environ un tiers des
entrées ; ensemble, ils en retirent environ la moitié.

L'épreuve ci-dessus n'en dépend pas : elle juge les entrées confirmées
rejouées sur nos bougies, quoi que fasse la course. Au regard, un filtre non
confirmé est retiré de la course. Un filtre confirmé y reste.

## Avenant du 03/12 : trois pistes marquées dans la course

Demandé le 03/12 : chercher ce qui peut battre le point mort, plutôt que
constater le hasard. Les trois pistes de `/experiences` du 01/12 qui ne sont
pas encore dans la course y sont MARQUÉES : leurs signaux sont joués et
étiquetés, rien n'est écarté.

| Marque | Condition | Jours récents : reste − pire tiers | p | Anciens jours |
|---|---|---|---|---|
| Série étirée (F2) | `amplitude_serie` ≥ 1,40 | +14,3 pts | 0,005 (retenue par Benjamini-Hochberg) | +2,3 pts |
| Marché haché | `alternances_10` ≥ 5 | +9,6 pts | 0,036 | +2,7 pts |
| ATR élevé | `atr_pct` ≥ 0,07 | +8,5 pts | 0,075 | +3,7 pts |

Le pire tiers de chacune avait été désigné sur les anciens jours, puis
regardé sur les jours récents, que personne n'avait vus. Sur les anciens
jours, l'écart allait déjà dans le même sens.

- **Le jugement** est celui des autres filtres marqués (avenant du 02/12 dans
  `docs/preinscription_niveaux_evidents.md`) :
  - regard à 100 ordres marqués par la piste, ou le 31/12 ;
  - avant le regard, des comptes seulement ;
  - test unilatéral : les ordres marqués gagnent-ils moins souvent que les
    autres ?
  - si p ≤ 0,05, le filtre bloquant est proposé, et ne s'applique que sur
    l'accord de l'utilisateur ;
  - moins de 20 ordres marqués ou non marqués : trop peu pour conclure.
- **Les ordres jugés** sont ceux de la période de marquage (depuis le 02/12)
  qui ont la mesure de la piste.
  - `amplitude_serie` et `alternances_10` partent avec chaque ordre (le
    contexte du signal) : les ordres depuis le 02/12 comptent.
  - `atr_pct` (ATR(14) en % du prix, la fonction du rejeu) n'est mesuré
    qu'à partir du 03/12.
- **F2 garde son épreuve** sur les entrées rejouées (ci-dessus, 600 entrées).
  La marque dans la course est un second jugement, sur les ordres réels ;
  elle ne change rien à l'épreuve.
- **Les limites** :
  - les trois pistes sortent de 19 variables ;
  - seule F2 a passé Benjamini-Hochberg, et les deux autres sont plus
    faibles ;
  - au 31/12, chaque piste aura peut-être 30 à 70 ordres marqués : seul un
    écart d'une quinzaine de points se verra.

## Avenant du 05/12 : F1, F3 et la leçon marquent au lieu d'écarter

Demandé le 05/12 :

> « fais le nécessaire pour avoir des résultats concluants le plus vite
> possible »

**Le constat.** Sur une demi-journée, la stratégie a donné 20 signaux. La
leçon en a écarté 6, F3 6, la règle de l'heure 3 et F1 2 : il est resté 3
ordres. À ce rythme, les regards des filtres marqués (100 ordres marqués)
auraient demandé des mois.

**Le changement.**
- F1, F3 et la leçon MARQUENT (`marque_bougie_moyenne`,
  `marque_vagues_longues`, `marque_lecon`) : leurs signaux sont joués et
  étiquetés.
- Ils sont jugés par `/bilan` comme les autres filtres marqués :
  - regard à 100 ordres marqués ou le 31/12 ;
  - test unilatéral ;
  - si p ≤ 0,05, le filtre bloquant est proposé, et ne s'applique que sur
    l'accord de l'utilisateur.
- **Leurs ordres jugés** sont ceux passés depuis le 05/12 (`marquage_etendu`).
  Avant, ces filtres écartaient : un ordre d'alors ne pouvait pas porter leur
  marque.
- **Les autres marques et la combinaison** restent jugées sur tous les ordres
  de la période de marquage, comme leurs avenants l'écrivent. Les ordres
  nouveaux élargissent leurs comparaisons. La combinaison pré-inscrite le
  02/12 au soir avait été mesurée sur un rejeu de ZoneH1 sans F1 ni F3 : la
  population jouée s'en rapproche.
- **L'épreuve de F1 à F4** sur les entrées rejouées (600 entrées) ne change
  pas.

**Ce qui ne change pas** :
- la règle de l'heure en cours, règle ferme décidée par l'utilisateur le
  30/09 sur chiffres ;
- l'exclusion des paires perdantes prouvées ;
- l'exigence du payout maximum.

**Ce qu'on attend.**
- D'après les comptes du 05/12, environ 17 ordres par demi-journée au lieu de
  3. Les regards viennent alors en semaines plutôt qu'en mois.
- Tant qu'aucun filtre n'est prouvé, ces ordres gagnent au niveau du hasard.
  Le solde démo baisse donc plus vite, et il faudra peut-être le recharger.

### Suite du 05/12 : la règle de l'heure en cours marque aussi

Demandé le 05/12 au soir :

> « Passe le en marquage puis garde exclue les paires perdantes »

- **La règle de l'heure en cours** (contre le trade de plus de 3,3 amplitudes
  depuis le début de l'heure) MARQUE désormais (`marque_contre_heure`) : ses
  signaux sont joués. Elle est jugée par `/bilan` au même regard que les
  autres marques.
- **Ses ordres jugés** sont ceux passés depuis ce changement
  (`marquage_heure`). Les ordres du 05/12 qui le précèdent portent
  `marquage_etendu` mais pas ce repère : la règle les écartait encore, ils ne
  disent rien sur elle.
- **Les paires perdantes prouvées restent exclues**, sur la décision de
  l'utilisateur : leur perte est déjà établie sur nos propres ordres.
- **Dans `/etat`**, le compteur de la règle dit désormais « repéré(s) »,
  puisque ses signaux ne sont plus écartés.

### Avenant du 07/12 : regard de F1 repoussé au 24/12

Demandé par l'utilisateur le 07/12, avant tout regard sur les taux :

> « prolonge le 12/12 pour le 24/12 de même pour F1 »

- **Le regard de F1 (bougie d'entrée moyenne) est le 24/12 00:00 UTC**, quel
  que soit le nombre d'ordres marqués (`REGARD_FIXE_UTC`). Au rythme du 07/12
  (environ 7 ordres marqués par jour), les 100 ordres seraient venus vers le
  19/12.
- **Les autres filtres marqués** gardent leur regard : 100 ordres marqués ou
  le 31/12.
- **Au 07/12**, F1 comptait 20 ordres marqués sur 68 mesurés ; aucun taux
  n'avait été regardé.

### Avenant du 25/12 : le mode strict, ses paliers et son analyse

Le 20/12, l'utilisateur a décidé du **mode strict**, avant les résultats du
24/12 : après deux pertes d'affilée, la course évite les marques dont les
ordres gagnent moins souvent que les autres (au moins 30 ordres de chaque
côté). Il est en vigueur depuis le 24/12 00:00 UTC (`MODE_STRICT=0` le coupe).

Le 25/12, après avoir lu `/bilan` et `/lecons`, il l'a durci par paliers :

> « On va le faire graduellement : après deux pertes on évite les cas de perte
> liés aux études d'heures, après 3 pertes on évite les cas liés aux contacts
> également »

- **Dès 2 pertes d'affilée**, en plus de ces marques et sans minimum
  d'ordres : 02 h UTC, contre l'heure en cours, et l'élan des 30 dernières
  minutes sous −3,31 amplitudes (contre le trade).
- **Dès 3 pertes** : aussi les 2e et 3e contacts avec la zone. Seul un 1er
  contact part.
- Un gain remet le compte à zéro. Un signal écarté n'est pas rejoué plus tard.

**Les chiffres qui ont décidé, vus avant.**
- L'élan 30 min sous −3,31 : 44 % sur 209 signaux rejoués du 20 au 24/12,
  prouvé perdant à 95 %.
- Contre l'heure en cours, juste après 2 pertes : 1 gain sur 6 ordres réels.
- Les contacts : 62, 52 puis 48 % sur le rejeu ; 57, 48 puis 47 % sur les
  ordres réels.

Le choix vient APRÈS les chiffres, et l'utilisateur l'assume : « du hasard ou
pas ». Rien n'est prouvé, sauf l'élan 30 min sur ce rejeu de quatre jours.

**L'analyse, dès le lancement.** Demandée le 25/12 : « j'aimerais qu'on analyse
ce mode dès son lancement dans le bot pour voir ses faiblesses ».
- Telegram annonce le passage en mode strict, le 2e palier et la fin.
- Chaque signal écarté est noté avec ses raisons, un par paire et par quart
  d'heure, puis jugé à son échéance sur nos bougies, sans ordre.
- `/strict` montre ses passages, l'attente du premier ordre, les ordres qu'il a
  laissés partir (`palier_strict` dans leur contexte) et les signaux écartés,
  raison par raison.
- Une faiblesse n'est dite prouvée que si l'écart tient à 95 % ; sinon elle est
  « à surveiller ».

**L'effet sur les études marquées.** Les ordres à 02 h UTC et contre l'heure en
cours ne partent plus après 2 pertes : le regard du 31/12 en comptera moins.
Aucun biais n'est attendu de ce côté : le 25/12, les pertes ne s'enchaînaient
pas plus que le hasard (z = −0,1 sur 466 ordres).

### Avenant du 27/12 : les contacts comptés comme sur l'image, et `/series`

Demandé par l'utilisateur, images à l'appui :

> « Le bot dit éliminer les contacts multiples en mode strict 2 mais prend
> encore ce genre de trade. Il dit évaluer la profondeur mais regarde le
> précédent contact sur l'image. »

**Le défaut.** Le 2e palier lisait `entrees_deja_offertes`, le compteur de la
stratégie. Il ne compte pas des contacts : il ignore le creux qui a créé la
zone, les douze minutes suivantes et les mèches. Deux ordres sont ainsi partis
au 2e palier avec un contact précédent bien visible : EUR/HUF le 26/12 (pas 4)
et AUDCHF le 27/12 (pas 5, en réalité le 3e contact, six minutes après le
2e). Les taux « 62, 52 puis 48 % » de l'avenant du 25/12 ne décrivent donc pas
des contacts.

**Ce qui compte comme un contact** (`apprentissage/contacts.py`) :
- le n° 1 est le creux (ou le sommet) qui a créé la zone ;
- une bougie touche la zone quand sa mèche entre dans la bande jaune de
  l'image (0,02 % du prix), ou vient à moins d'un quart d'amplitude du niveau ;
- deux contacts sont séparés par un rebond visible, au moins 1,25 amplitude
  au-delà de ce seuil. Deux minutes de suite sur la zone n'en font qu'un.

Relu sur sept images d'ordres perdus (21, 26 et 27/12), ce compte est celui de
l'œil.

**La règle corrigée.** Dès 3 pertes d'affilée, la course évite toute zone déjà
touchée dans les 90 dernières minutes, celles que l'image montre. Le premier
palier ne change pas. Rien d'autre ne change : stratégie, entrées, échéances
et mises.

**Ce qu'elle coûte.** ZoneH1 ne joue qu'une zone déjà touchée une fois
(`touches_requises = 1`) : presque tout signal a un contact précédent. Sur 264
signaux simulés (marche au hasard), il a plus de 90 minutes dans 12 % des cas,
plus de 30 minutes dans 35 % ; l'ancien compteur en laissait passer 17 %. Après
3 pertes, il partira donc encore moins d'ordres. `/strict` donne le compte sur
les vrais ordres, et le regard du 31/12 en verra moins.

**L'image de l'ordre.** « Ne trace pas un niveau mais deux » : la zone tradée
en jaune, le niveau à atteindre en bleu, les contacts numérotés. Le niveau à
atteindre est le sommet (pour un achat) ou le creux (pour une vente) d'où est
parti le dernier mouvement vers la zone. La légende donne la hauteur entre les
deux niveaux, ce qu'il reste à parcourir, l'âge du contact précédent et la
profondeur par rapport à lui.

**`/series`.** « Dans les séries de pertes regarde ce qui nous fait perdre. »
Douze cas, fixés avec leurs seuils avant d'en lire les comptes
(`apprentissage/suspects.py`). Pour chacun : les ordres gagnés quand il est là
et quand il n'y est pas, sur les ordres réels et sur le rejeu.
- « ⚠ » : il perd des deux côtés, et l'un des deux écarts tient à 95 % même en
  comptant les douze cas essayés.
- « 👀 » : un écart passe 95 %, sans être contredit. Sur douze cas, cela arrive
  par hasard une fois sur deux.
- Les contacts des ordres passés sont relus dans les bougies d'alors, tant que
  la base les a.

Ces mesures entrent dans le contexte de chaque ordre. Aucune n'est apprise par
les leçons, et `/series` n'écarte aucun ordre.

### Avenant du 27/12 (suite) : l'image trace les deux résistances

Demandé par l'utilisateur :

> « trace les deux niveaux de résistance, d'en haut également celui d'en bas,
> c'est-à-dire le nouveau créé par les mouvements du marché »

Pour un achat, l'image porte maintenant trois niveaux (en miroir pour une
vente) :
- en jaune, le **support** tradé, la zone ;
- en bleu, la **nouvelle résistance** : le sommet d'où est parti le dernier
  mouvement vers la zone ;
- en violet, l'**ancienne résistance** : le dernier grand sommet au-delà de la
  nouvelle (`contacts.ancien_niveau`). Un grand sommet est suivi d'un repli
  d'au moins deux amplitudes. Comme c'est le dernier au-delà, le prix ne l'a
  plus dépassé depuis.

La légende donne chaque niveau, sa distance à l'entrée en amplitudes, et pour
l'ancienne résistance combien de fois le prix y est venu et quand. Un niveau
trop loin n'écrase pas les bougies : son prix s'affiche au bord de l'image.

Rien de tout cela n'est appris ni n'écarte un ordre. Le temps qu'il faut pour
atteindre la nouvelle résistance se mesure avec `/indices`.

### Avenant du 28/12 : le tri du mode strict est retiré

Demandé par l'utilisateur, chiffres à l'appui :

> « Il laisse trop peu de signaux passer »
> « il nous faut des trucs qui gagnent, pas qui bloquent presque tous les
> signaux »

**Le défaut.** En production, le mode strict a refusé 21 signaux sur 26 le
26/12 et 23 sur 25 le 27/12. L'englobante M1, exigée depuis le 28/12, s'y
ajoutait : la course serait restée des jours sans ordre.

**Rejeu de 85 jours, 20 paires, englobante et lecture du marché comprises :**

| Mode strict | Gagnés | Par jour |
|---|---|---|
| Ses deux paliers, marques non comptées | 2 signaux en tout | 0,02 |
| 1er palier, avec les marques du moment | 63,2 % (117) | 1,4 |
| Sans aucun tri | 58,9 % (472) | 5,6 |

L'écart entre 63,2 et 58,9 % n'est pas prouvé. Ce que les marques retiraient
aurait gagné 56,0 % (291). La période du 26/11 au 05/12 perd dans tous les cas
(48,7 % sur 39 sans tri).

**La règle.** Dès 2 pertes d'affilée, et jusqu'au premier gain, un ordre
n'entre que sur une englobante M1. Le mode strict n'écarte plus aucun signal :
ni marques, ni heure, ni élan, ni contacts. La lecture du marché (3 signes
contraires sur 5) s'applique comme à tout moment.

**L'effet sur les études marquées.** Les ordres pris après 2 pertes portent de
nouveau leurs marques : le regard du 31/12 en comptera davantage. `/strict`
garde le bilan des signaux écartés du 25 au 28/12.

### Avenant du 28/12 (suite) : l'englobante pour tous les ordres, au choix

Demandé par l'utilisateur : « Je ne vois pas pourquoi tu ne fais pas le
nécessaire pour augmenter nos chances de gagner ».

Au rejeu de 85 jours, avec les mêmes filtres (lecture du marché, bougies d'au
plus 0,7 fois la médiane) :

| Entrée | Gagnés | Ordres par jour (payout de la course) |
|---|---|---|
| Dès le signal, englobante après 2 pertes | 55,3 % (3 320 signaux) | 4 à 5 |
| Englobante M1 pour tous les ordres | 58,9 % (472) | 2 à 3 |

L'écart n'est pas prouvé (z ≈ 1,5).

**La règle.** `/entree_englobante` : tout ordre attend une englobante M1 dans
les 3 bougies qui suivent le signal, comme en mode strict. `/entree_normale`
revient. L'effet est immédiat, sans nouveau plan. Réglage de départ : normale,
car l'englobante divise les ordres par deux et c'est à l'utilisateur d'en
décider.

**Le jugement, fixé avant tout résultat.** `/bilan` compare les deux entrées
sur les ordres réels (« Par entrée »). L'englobante est dite gagnante, ou
perdante, quand son intervalle à 95 % est tout entier d'un côté du seuil de
rentabilité.

**Faut-il raccourcir l'échéance, puisque l'entrée attend 1 à 3 bougies ?**
Question de l'utilisateur, 28/12. Non, d'après les 48 englobantes du 20 au
26/12 dans le sens de la course :

| Échéance | Gagnés |
|---|---|
| 5 à 12 min | 52,1 % |
| 13 à 18 min | 61,1 % |
| 19 à 25 min | 51,5 % |

Chaque ligne est la moyenne de toutes les minutes de la tranche. L'écart entre
les deux premières est de 9,0 points ± 3,9. En retirant l'attente des 15 min
(12, 13 et 14 min), on gagne 53, 58 et 58 %, contre 69 % à 15 min. Le mouvement
moyen dans le sens du trade grandit jusqu'à 18 min. L'échéance reste à 15 min.

⚠ Une seule semaine, qui a servi à choisir l'englobante sur son résultat à
15 min : le 69 % est en partie de la chance, 61 % est plus juste.
