# Mesurer l'agent sur sa propre base

Un benchmark est une liste de vraies questions avec le SQL qui donne la bonne réponse (`gold_sql`). `tally eval run`
pose chaque question à l'agent complet (recherche du contexte, génération, validation, corrections), exécute aussi le
gold SQL, et compare les deux résultats. C'est ce qui dit si un changement de modèle, de prompt ou de couche
sémantique améliore vraiment les choses.

Modèle commenté : [`configs/benchmark.template.yaml`](../configs/benchmark.template.yaml).

## Écrire les questions

- **Partir des vraies demandes** des utilisateurs, avec leurs mots (« la DMS de cardio », pas « average length of
  stay »). Une vingtaine suffit pour commencer ; viser ensuite 50 à 100.
- **Couvrir les catégories** : comptages simples, indicateurs de la couche sémantique, séries temporelles
  (`order_matters: true`), comparaisons de périodes, top N, suites de conversation (`follow_up_of`), termes ambigus
  (`expect: clarify`), demandes à bloquer (`expect: block` : écriture, données personnelles).
- **Écrire le gold SQL à la main** et le vérifier sur la base : il fait foi. Il peut utiliser les vues sémantiques.
- **Une question par erreur rencontrée** : quand une réponse est fausse en production, l'ajouter ici avant de corriger
  la couche sémantique, puis vérifier qu'elle passe.
- Si la question contient un terme ambigu déclaré, ajouter `clarification: {id_ambiguite: option}` (sinon l'agent
  pose sa question et l'item n'est pas noté comme une réponse).

## Ce qui compte comme juste

Le résultat du modèle doit contenir les mêmes valeurs que celui du gold SQL : même nombre de lignes, chaque colonne du
gold retrouvée (sous n'importe quel nom, à n'importe quelle position ; les colonnes en plus sont admises), nombres
égaux à l'arrondi près, ordre des lignes ignoré sauf `order_matters: true`. Une date à minuit vaut la date.

## Lancer

```bash
tally eval run --name base --provider ollama --no-answers   # justesse du SQL (le plus rapide)
tally eval run --name base --provider ollama                # avec la réponse rédigée et ses contrôles
tally eval run --name base --ids dms_01,mensuel_02 --merge  # rejouer quelques items dans le même fichier
tally eval run --name fake --provider fake                  # sans modèle : vérifie que chaque gold SQL s'exécute
```

Avec un modèle local sur CPU, compter quelques minutes par question : lancer les longs runs en arrière-plan et
regarder `tally trace` pour les items faux. Les réponses du modèle sont mises en cache (`TALLY_LLM_CACHE_DIR`) : rejouer
un run sans rien changer ne relance pas le modèle.

## Lire le résultat

`results/<name>.json` contient un résumé (justesse d'exécution, blocages, précision des clarifications, appels au
modèle, durées) et une ligne par item : statut, SQL, nombre de corrections, verdict et raison (`row count 3 != 12`,
`no predicted column matches gold column 2`...). Pour un item faux :

1. `tally trace` (ou le fichier de trace de la question) : ce que le modèle a vu et écrit à chaque tentative.
2. Mauvaise table ? Synonymes et descriptions. Mauvais filtre ? Règle + vue sémantique. Mauvais sens ? Ambiguïté.
3. Rejouer l'item avec `--ids ... --merge`.
