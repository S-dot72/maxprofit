# Pré-inscription : ce que le passé disait avant nos pertes (`/indices`, 27/12)

Demandé le 27/12 :

> « selon toi pour atteindre la nouvelle résistance quel temps d'échéance
> choisirais-tu ? pour les trades dans lesquels on perd là où le marché part
> complètement à l'opposé de ce qu'on avait prévu il faut vérifier s'il n'y a
> pas un truc dans le passé du marché qui nous donne un indice sur ça, vérifie
> tout ce qui pourrait nous donner un truc à se mettre sous la dent. Il faut
> qu'on arrive à battre le hasard de ce marché binaire »

Paramètres figés : `docs/preinscription_indices.json`, empreinte
`2190aa991a1152e6ac81ec97b1ce9e3aa11e6b3e366eced43c3393f0b51e8665`
(`etude_micro.empreinte`). La commande refuse de tourner si les paramètres
embarqués ne donnent plus cette empreinte. Mesures, seuils et épreuves datent
d'avant la moindre donnée réelle ; le second amendement, non.

**Premier amendement (27/12)**, avant d'avoir lu le moindre résultat réel.
Devant un trade perdu à 15 minutes, l'utilisateur : « le temps d'expiration
devait être plus court vu la proximité de la résistance par rapport au point
d'entrée du trade ». Le prix y faisait le trajet entre les deux niveaux en 3 à
6 minutes. L'échéance courte est donc ajoutée aux épreuves de l'échéance ; rien
d'autre ne change (première empreinte : `2d2dd6d4…`).

**Second amendement (27/12)**, APRÈS une première passe dont les taux ont été
lus : 507 contacts, du 20 au 26/12. Elle avait deux défauts.

- Elle rejouait la confirmation à la bougie suivante. Réglée sur
  `CONFIRMATION_M1=0`, la course ne l'attend pas : elle entre dès le signal.
- Elle ne lisait que l'active et la relève, deux bases neuves qui n'ont que
  leurs sept derniers jours. Le reste est sur les anciennes.

L'entrée rejouée suit maintenant le réglage de la course, et chaque jour se lit
sur la base qui l'a. Aucune mesure, aucun seuil, aucune épreuve n'a changé
(empreinte d'avant : `6501a1b4…`). Ces 507 contacts-là ne sont donc plus des
jours jamais vus.

## Les trois questions

1. **Les pertes parties à l'opposé.** Une perte où, en 15 minutes, le prix
   n'est jamais allé d'une amplitude pour nous et est allé d'au moins trois
   contre. Le passé le disait-il ?
2. **L'entrée du mode strict.** Décidée le 27/12 : attendre une englobante M1
   dans les trois bougies qui suivent le signal, s'il n'est pas une cassure M1.
   Annoncée à 58-59 % au rejeu. Bat-elle le hasard sur toutes les paires, et sur
   les contacts que la course ne joue pas ? Le protocole figé la dit sans effet
   quand la course entre dès le signal : c'était vrai le 27/12. Depuis le 28/12
   (« Active l'entrée englobante en mode strict »), la course la joue en mode
   strict à tous ses réglages. La mesure, elle, n'a pas changé.
3. **L'échéance.** Combien de temps faut-il pour atteindre la nouvelle
   résistance ? Gagne-t-on plus en l'attendant quand elle est loin, et en
   sortant plus tôt quand elle est proche ?

## Les entrées rejouées

Chaque contact de zone que ZoneH1 retient depuis le 06/10, sur toutes les
paires : fenêtre entière, zone vivante déjà touchée une fois, trois entrées au
plus, garde de calibration. Puis l'entrée de la course, selon son réglage
`CONFIRMATION_M1` (à « 0 », dès le signal) et, à part, celle du mode strict. Les
signaux de la course sont les contacts dans le sens de la tendance H1 ; les
autres comptent aussi, pour avoir deux fois plus de cas.

`apprentissage/rejeu_rapide.py` les retrouve en suivant chaque zone une seule
fois. Les tests le comparent à `ZoneH1.evaluer` bougie par bougie, et les
entrées à `plan_demo._confirmer_en_m1`, à chacun de ses réglages.

## Les bases lues

Toutes celles qui sont déclarées sur Render et qui répondent, en lecture seule :
la relève, l'active, puis les anciennes, même pleines. Chaque jour de chaque
paire se lit sur la base qui en a le plus de lignes. Le pied du rapport dit
combien de jours viennent de chacune, et lesquelles n'ont pas répondu.
`/indices active` ne lit que l'active.

## Les 91 mesures

Leur liste est dans le protocole, leur sens dans `apprentissage/passe.py` et
`live/indices.py`.

- **L'arrivée sur la zone** : élan, plus grosse bougie contre, vitesse de la
  descente, sauts, bandes et oscillateurs, bougie d'entrée.
- **La zone** : son âge, la force de sa naissance, ses contacts, les percées,
  les fois où ce prix a été traversé en trois jours.
- **Devant et derrière** : les deux résistances, le prix rond, le support
  suivant, le plus bas de 24 heures.
- **La tendance** : de l'heure à trois jours, et la place du prix dedans.
- **Le régime** : le marché suit-il ses mouvements ou revient-il sur ses pas ?
- **Le reste** : le flux du broker, le payout, les résultats récents de la
  paire et de toutes, la force des deux devises sur les autres paires.

Chacune se lit à la clôture de la bougie d'entrée. Un résultat passé n'y entre
que 15 minutes après son entrée, quand il est connu. Aucune mesure de l'heure
du jour, aucune ventilation par paire : la confirmation EURJPY 22 h reste
aveugle.

## Le juge

- La première moitié des jours cherche, la seconde vérifie.
- **Un indice à la fois** : la pire tranche de chaque mesure est choisie dans
  la première moitié, puis comparée aux autres contacts dans la seconde.
  L'erreur compte les blocs paire × jour et les jours entiers.
- **Tous ensemble** : une note apprise sur la première moitié, et les 50
  graphiques passés qui ressemblent le plus. Dans la seconde, le meilleur tiers
  joué et le pire tiers joué à l'envers, contre 52,08 %.
- **L'échéance**, jugée dans la seconde moitié : la plus courte quand la
  nouvelle résistance est proche (5 min jusqu'à 1,7 amplitude, 10 jusqu'à 2,5),
  avec les mêmes contacts à 15 min pour comparer ; la plus longue quand elle est
  loin (15 min jusqu'à 1,7 amplitude, 30 jusqu'à 2,5, 60 au-delà) ; et celle qui
  gagnait le plus dans la première moitié.
- ✅ : retenu par Benjamini-Hochberg à 10 % dans sa famille d'épreuves. Les
  chances se lisent dans la loi de Student, à un degré de liberté par jour. La
  loi normale, prévue d'abord, donnait trop de faux indices sur des marchés au
  hasard : elle a été remplacée avant toute lecture de données réelles.

## Ce que l'étude vaut, essayée sur de faux marchés

- **Vingt-quatre marchés au hasard** (4 paires, 82 jours chacun) : 5 indices
  retenus à tort sur environ 2 100 essayés, dans 4 marchés. L'entrée du mode
  strict est retenue à tort une fois, à 61 % sur une centaine d'entrées. Un ✅
  isolé peut donc encore être un hasard : il se revérifie sur les jours
  d'après.
- **Un effet caché** (après un fort élan, le marché continue) : trouvé quand la
  tranche gagne 38 à 43 %, pas toujours à 45 %.
- **Trente paires sur 82 jours au hasard** : 6 587 contacts, aucun indice
  retenu, 46 et 50 % pour l'entrée du mode strict.

Refait avec l'entrée dès le signal (second amendement), trois fois plus de
contacts :

- **Douze autres marchés au hasard** : 1 indice retenu à tort sur environ
  1 060, et 1 épreuve sur les 108 autres.
- **Trente paires sur 82 jours au hasard** : 22 103 contacts, rien de retenu.

## Les fichiers

| Fichier | Contenu |
|---|---|
| `indices_signaux.csv` | une ligne par entrée : mesures, résultat à chaque échéance et, pour les signaux de la course, chemin du prix 90 minutes avant et 60 après (en dixièmes d'amplitude) |
| `indices_mesures.csv` | chaque mesure, sa pire tranche, ses comptes dans les deux moitiés |
| `indices_echeances.csv` | par distance et par échéance : résistance touchée, trades gagnés |

## Interdits

- Lecture seule : aucune écriture en base, aucun ordre.
- Rien ne change dans la course, la collecte, ZoneH1, les échéances ni le mode
  strict.
- Un indice confirmé n'écarte aucun ordre sans la décision de l'utilisateur. Il
  se revérifie d'abord sur des jours postérieurs au lancement.
