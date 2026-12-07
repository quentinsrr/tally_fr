# Écrire la couche sémantique

La couche sémantique (`configs/semantic_layer.yaml`) dit au modèle ce que la base ne dit pas : ce que signifient
les tables, quels filtres sont toujours implicites, comment se calcule un indicateur, quels mots sont ambigus. C'est
le levier principal de la justesse des réponses : un modèle local moyen avec une bonne couche fait mieux qu'un gros
modèle sans.

Exemple complet et commenté : [`configs/semantic_layer.template.yaml`](../configs/semantic_layer.template.yaml).

## Démarrer

```bash
tally init-semantic                  # écrit configs/semantic_layer.yaml depuis le schéma (rien n'est envoyé au modèle)
# ... compléter le fichier ...
tally validate-layer                 # charge le YAML, puis vérifie tables, colonnes, jointures et vues sur la base
tally validate-layer --offline       # seulement le YAML
```

`init-semantic` reprend les commentaires Oracle (`COMMENT ON`) comme descriptions, les clés étrangères comme jointures,
et marque `pii: true  # À VÉRIFIER` les colonnes dont le nom évoque une donnée personnelle (nom, prénom, IPP, NIR,
date de naissance, adresse, téléphone, e-mail...). Il n'écrit jamais les valeurs de ces colonnes dans le fichier.

## Dans quel ordre compléter

1. **Données personnelles.** Relire chaque `À VÉRIFIER` : garder `pii: true` sur tout ce qui identifie une personne,
   l'ajouter sur ce que la détection a raté. Une colonne `pii` n'est jamais montrée au modèle et toute requête qui la
   lit (y compris par `SELECT *` ou une CTE) est bloquée. Plus sûr encore : ne pas accorder le SELECT sur la table au
   compte lecteur et passer par une vue Oracle qui omet ces colonnes.
2. **Tables hors sujet.** `allowed: false` sur les tables techniques, d'historique ou de paramétrage : moins de bruit
   dans le contexte, moins de mauvaises jointures.
3. **Descriptions.** Une phrase par table (« une ligne = ... »), et une description pour chaque colonne dont le nom
   ne suffit pas, surtout les codes : `statut: "VAL = validé, ANN = annulé"`. Les petites listes de valeurs sont lues
   dans la base et montrées au modèle ; `sample: false` l'empêche pour le texte libre ou les codes sensibles.
4. **Règles.** Voir ci-dessous.
5. **Vues sémantiques et métriques**, pour les indicateurs qui comptent.
6. **Synonymes et ambiguïtés**, en relisant les questions que posent réellement les utilisateurs.
   Si les noms de tables et de colonnes sont en anglais ou en codes (`ORD_AMT`) et les questions en français, les
   synonymes français sont indispensables : sans eux la recherche ne trouve rien, et l'agent se rabat sur tout le
   schéma (s'il a au plus 15 tables) ou sur les seules vues sémantiques (`retrieval` affiche alors `mode: fallback`).

## Écrire une bonne règle

Une règle est une phrase vraie pour **toutes** les questions, que l'on reprocherait à un nouvel analyste d'ignorer.

| À écrire | À éviter |
|---|---|
| « Un séjour est compté dans le mois de sa date de sortie. » | « Attention aux dates. » |
| « Les séjours annulés (statut = 'ANN') sont exclus de tout indicateur. » | « Exclure les mauvaises lignes. » |
| « Les montants sont en euros TTC. » | Une règle propre à une seule question |

Quand une règle se traduit en filtre ou en calcul, l'écrire **aussi** dans une vue sémantique : la règle informe le
modèle, la vue l'applique sans qu'il puisse l'oublier.

## Vues sémantiques

Une vue sémantique est un `SELECT` nommé, dans le dialecte de la base (Oracle ici), que le modèle interroge comme une
table. Tally la développe en CTE avant la validation, donc les contrôles s'appliquent au SQL complet.

- Y mettre les filtres permanents (annulés, tests, doublons) et les colonnes calculées (durée, montant net).
- Donner des alias clairs en snake_case et documenter chaque colonne dans `columns`.
- `tally validate-layer` exécute chaque vue (zéro ligne) : une vue cassée échoue là, pas devant un utilisateur.

## Métriques

Une métrique = une définition et une expression SQL, de préférence sur une vue (`view:`). C'est l'endroit où vit **la**
bonne définition d'un indicateur (DMS hors ambulatoire, taux entre 0 et 1...). Ajouter en `synonyms` les noms que les
utilisateurs emploient (« DMS », « durée moyenne de séjour »).

## Termes ambigus

Un terme est ambigu quand ses sens possibles donnent des **chiffres différents** : « séjours de mars » (entrés ou
sortis en mars ?), « activité » (séjours ou actes ?), « trimestre » (civil ou budgétaire ?).

```yaml
- id: rattachement_sejour
  description: Un séjour peut être rattaché au mois de son entrée ou de sa sortie.
  triggers: ['\bs[ée]jours?\b']                       # quand se poser la question
  resolved_by: ['\bentr[ée]es?\b', '\bsorties?\b']    # quand la question y répond déjà
  question: Faut-il compter les séjours à leur date d'entrée ou de sortie ?
  options:
    - {value: sortie, label: Date de sortie, clarifies: "séjours rattachés à leur date de sortie"}
    - {value: entree, label: Date d'entrée, clarifies: "séjours rattachés à leur date d'entrée"}
  default: sortie
```

- Les regex sont cherchées dans la question **en minuscules, avec et sans accents** : `sejour` et `s[ée]jour` marchent.
  Entourer de `\b` pour éviter les faux positifs ; entre apostrophes simples en YAML, un seul antislash suffit.
- `resolved_by` évite de reposer une question déjà tranchée (« les entrées de mars »).
- `clarifies` est ajouté à la question une fois l'option choisie : l'écrire comme un complément de phrase.
- `TALLY_CLARIFY_POLICY=ask` pose la question ; `assume` applique `default` et le signale dans la réponse.

## Langue et devise

```yaml
reporting:
  language: fr     # réponses en français ; contrôle des nombres au format 1 234,5 / 12,5 % / 1,2 M€
  currency: EUR    # une réponse qui cite une autre devise est renvoyée au modèle
  timezone: Europe/Paris
```

## Quand une réponse est fausse

1. `tally trace` : la dernière question, avec le SQL de chaque tentative, ce qu'ont dit le validateur, le garde-fou de
   coût, la base et les contrôles de cohérence. `tally trace <fichier> --prompts` montre le contexte exact envoyé.
2. Le modèle n'a pas vu la bonne table ? La ligne `retrieval` le dit : ajouter des synonymes ou une description.
3. Il a vu la table mais mal filtré ? Écrire la règle, et la mettre dans une vue.
4. Il a choisi un sens au lieu de demander ? Déclarer l'ambiguïté.
5. Ajouter la question à ton benchmark pour que l'erreur ne revienne pas.
