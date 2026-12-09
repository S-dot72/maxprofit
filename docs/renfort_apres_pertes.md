# Renfort après deux pertes d'affilée (09/12)

Demandé le 09/12, après une perte prise juste à la reprise d'une pause :

> « Aucune règle ne peut garantir que l'ordre suivant va gagner mais il peut
> augmenter ses chances de gagner »

## En étude depuis le 09/12 au matin : pas appliqué

Il a été appliqué par erreur quelques heures, dans la nuit du 08 au 09/12,
alors que l'utilisateur voulait le garder en étude :

> « laisse les en études pour que les ordres continuent normalement »

- La course joue tous ses ordres (`RENFORT_APRES_PERTES = None`).
- `/bilan`, section « Pertes d'affilée », prend les ordres joués juste après
  2 pertes (`RENFORT_ETUDIE_APRES`). Il compare ceux que le renfort aurait
  gardés et ceux qu'il aurait écartés (marqués contre l'heure ou par une
  leçon), et donne ce que les écarter aurait changé au solde. Seuls comptent
  les ordres pris pendant que ces deux filtres marquaient (depuis le 05/12).
- Si les ordres qu'il aurait écartés perdent nettement plus, on pourra
  l'appliquer : `RENFORT_APRES_PERTES = 2`.

## La règle, si elle est appliquée

- Après 2 pertes réelles d'affilée, l'ordre suivant ne part que sur un signal
  qui ne porte aucune des deux marques éprouvées : « contre l'heure en cours »
  (`marque_contre_heure`) et « écarté par une leçon » (`marque_lecon`). Une
  égalité ne compte ni comme perte ni comme gain.
- Le reste du temps, ces deux filtres ne font que marquer, comme depuis le
  05/12.
- Un signal écarté n'est pas rejoué plus tard : la course attend le suivant.
- `RENFORT_APRES_PERTES = None` coupe la règle (`maxprofit/live/plan_demo.py`).

## Pourquoi ces deux filtres et pas les autres

- **L'heure en cours.** Sur 488 signaux rejoués (11/09 → 30/09), le tiers le
  plus contre l'heure en cours gagnait 51 %, les deux autres 63 % et 66 %
  (|z| ≈ 2,9).
- **Les leçons.** Elles sont étalonnées sur les 70 % de signaux les plus
  anciens : la borne haute à 99 % doit rester sous le seuil de rentabilité.
  Elles sont ensuite confirmées sur les 30 % de signaux qu'elles n'ont jamais
  vus.
- **Les autres marques** (niveau évident, prix étiré, F1, F3, 02 h…) sont en
  étude. Rien ne dit encore qu'elles perdent plus souvent.

## L'effet sur les études marquées, s'il est appliqué

- Les ordres marqués contre l'heure ou par une leçon qui tombent juste après
  deux pertes ne sont plus joués. Leurs études (regard à 100 ordres marqués ou
  le 31/12) perdent ces ordres-là. Les autres marques ne changent pas.
- Les ordres pris sous le renfort portent `renfort` dans leur contexte.
  `/bilan` donne leur taux dans la section « Pertes d'affilée ».
- `/etat` affiche « 🛡 renfort après 2 pertes d'affilée » quand la règle est
  en vigueur. La ligne d'activité compte les signaux qu'elle n'a pas joués.

## Ce qui ne change pas

Le collecteur, la stratégie, les échéances et la configuration. La pause après
deux pertes reste en étude : `/bilan` la rejoue, la course ne l'applique pas.
