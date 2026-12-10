"""French labels for what the user sees while the agent works (step titles), when reporting.language is "fr".

The agent's code, prompts and traces stay in English; only the titles shown in the UI timeline are translated, at the
moment they are emitted. A title with no translation is shown as is.
"""

from __future__ import annotations

import re

_FR: list[tuple[re.Pattern[str], str]] = [
    (re.compile(p), r)
    for p, r in [
        (r"^The model request failed$", "L'appel au modèle a échoué"),
        (r"^Chart: line$", "Graphique : courbe"),
        (r"^Chart: bar$", "Graphique : barres"),
        (r"^Chart: grouped_bar$", "Graphique : barres groupées"),
        (r"^Chart: stacked_bar$", "Graphique : barres empilées"),
        (r"^Chart: pie$", "Graphique : secteurs"),
        (r"^Chart: kpi$", "Graphique : indicateur"),
        (r"^Chart: table$", "Tableau"),
        (r"^Chart: (.+)$", r"Graphique : \1"),
        (r"^The model's reply was not valid JSON; asking again$", "Réponse du modèle illisible : nouvelle demande"),
        (r"^The model declined the request$", "Le modèle a refusé la demande"),
        (r"^Gave up after the correction budget$", "Abandon : nombre maximal de corrections atteint"),
        (r"^The database rejected the query$", "La base a refusé la requête"),
        (r"^The query failed$", "La requête a échoué"),
        (
            r"^The result does not match the question; asking for a fix$",
            "Le résultat ne répond pas à la question : correction",
        ),
        (r"^The model could not write the answer$", "Le modèle n'a pas pu rédiger la réponse"),
        (r"^Blocked by the validator$", "Bloqué par la validation du SQL"),
        (r"^Blocked by the cost guard$", "Bloqué par le contrôle du coût"),
        (r"^Blocked by the database$", "Bloqué par les droits de la base"),
        (r"^Blocked by the model$", "Refusé par le modèle"),
        (r"^Blocked by the (.+)$", r"Bloqué par : \1"),
        (r"^SQL written$", "SQL écrit"),
        (r"^SQL corrected \(attempt (\d+)\)$", r"SQL corrigé (essai \1)"),
        (r"^Validation passed$", "Validation réussie"),
        (r"^Validation failed$", "Validation échouée"),
        (r"^Cost check passed$", "Coût acceptable"),
        (r"^Query too expensive$", "Requête trop coûteuse"),
        (r"^1 rows in (\d+) ms$", r"1 ligne en \1 ms"),
        (r"^(\d+) rows in (\d+) ms$", r"\1 lignes en \2 ms"),
        (r"^Result$", "Résultat"),
        (r"^Replied from the conversation, no query$", "Réponse tirée de la conversation, sans requête"),
        (r"^Answer checked against the result$", "Réponse vérifiée dans le résultat"),
        (
            r"^Answer built from the result \(the model's answer cited other numbers\)$",
            "Réponse construite à partir du résultat (le modèle citait d'autres chiffres)",
        ),
        (r"^Full schema \((\d+) tables, (\d+) views\)$", r"Schéma complet (\1 tables, \2 vues)"),
        (r"^Waiting for the model: next in line$", "En attente du modèle : vous êtes le prochain"),
        (r"^Waiting for the model: 1 ahead$", "En attente du modèle : 1 question avant la vôtre"),
        (r"^Waiting for the model: (\d+) ahead$", r"En attente du modèle : \1 questions avant la vôtre"),
        (r"^1 validated examples$", "1 exemple validé"),
        (r"^(\d+) validated examples$", r"\1 exemples validés"),
        (r"^Found (.+)$", r"Trouvé : \1"),
        (
            r"^Nothing matched: (\d+) tables, (\d+) views given$",
            r"Rien de précis trouvé : \1 tables et \2 vues fournies",
        ),
    ]
]


def translate_title(title: str, language: str) -> str:
    """Translate a step title into French when the language is ``fr``.

    Args:
        title: English title.
        language: Reporting language.

    Returns:
        The title to show.
    """
    if language != "fr":
        return title
    for pattern, replacement in _FR:
        if pattern.search(title):
            return pattern.sub(replacement, title)
    return title
