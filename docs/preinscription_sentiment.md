# Pré-inscription : le sentiment des traders (`chafor`), 30/11

Figé AVANT toute lecture des données de sentiment (collectées depuis le 29/11,
table `sentiment`, une ligne par paire et par minute : premier, dernier, mini,
maxi, moyenne, n ; valeur 0–100 = part des traders à la hausse selon
l'interface).

## Les questions

| # | Signal (à la clôture de la minute t, valeurs de la minute t) | Trade testé |
|---|---|---|
| S1 | foule extrême : `dernier` ≥ 80 ou ≤ 20 | **contre** la foule, et **avec** elle |
| S2 | retournement brusque : écart `dernier(t) − dernier(t−1)` ≥ 50 points | dans le sens du retournement, et contre |
| S3 | désaccord foule/prix : foule ≥ 70 alors que le prix a baissé sur 5 min (et le miroir) | dans le sens du prix, et dans celui de la foule |
| S4 | S1 croisé avec le filtre des niveaux évidents : foule extrême SUR un niveau évident | contre la foule |
| S5 | ZoneH1 : signal du bot avec la foule dans son sens / contre lui | le signal du bot |

Échéances : **1, 3, 5, 10 et 15 minutes**. Entrée à la clôture de la minute t,
sortie à la clôture de t + T ; égalités écartées ; signaux d'une même règle
espacés d'au moins T minutes par paire.

## Le jugement

- **Recherche** : les jours du 29/11 au 04/12 inclus. **Confirmation** : du
  05/12 au 11/12 inclus.
- Correction de Benjamini-Hochberg à 10 % sur l'ensemble des tests de la
  recherche (5 questions × 2 sens × 5 échéances, plus S5).
- Une règle est **confirmée** si elle est retenue à la recherche, garde le même
  sens en confirmation avec au moins 150 trades, et y dépasse **55 %** (objectif
  de l'utilisateur), avec p < 0,05 face au point mort de 52,08 %.
- Une règle confirmée entre 52,08 % et 55 % est notée « utile, objectif non
  atteint ».
- Rien n'est modifié dans le bot avant le verdict.
