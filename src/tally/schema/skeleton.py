"""A first semantic layer written from the live schema (`tally init-semantic`), for an analyst to complete.

It holds what the database already knows (tables, columns, types, row counts, comments, foreign keys) and leaves
commented placeholders, in French, for what it cannot know: business rules, metrics, synonyms, ambiguous terms and
semantic views. Columns whose name suggests personal data are marked `pii: true` with an "À VÉRIFIER" note: wrong
guesses are cheap to remove, a missed one would let the model select it.
"""

from __future__ import annotations

import re

from tally.schema.catalog import Catalog

# Column names that usually hold personal data (English and French, health-care identifiers included).
PII_PATTERNS = re.compile(
    r"(^|_)(e?mail|courriel|phone|tel|telephone|mobile|portable|fax|address|adresse|street|rue|zip|postcode|"
    r"code_postal|cp|first_?name|last_?name|surname|prenom|nom|nom_naissance|nom_usage|full_?name|birth|naissance|"
    r"ddn|date_naiss|dob|ssn|nir|insee|nss|secu|ins|ipp|iban|bic|card|carte|password|mot_de_passe|passwd|ip_address|"
    r"ip)($|_)"
)

# In tables about people, a bare "name" / "nom" / "libelle" column is a person's name too.
PERSON_TABLES = re.compile(
    r"(customer|client|patient|user|utilisateur|employee|salarie|agent|person|personne|contact|member|adherent|"
    r"medecin|doctor|praticien|beneficiaire|assure)"
)
PERSON_NAME = re.compile(r"^(name|nom|full_?name|display_?name)$")


def likely_pii(table: str, column: str) -> bool:
    """Guess from its name whether a column holds personal data.

    Args:
        table: Table name.
        column: Column name.

    Returns:
        True when it looks personal.
    """
    name = column.lower()
    return bool(PII_PATTERNS.search(name)) or (
        bool(PERSON_TABLES.search(table.lower())) and bool(PERSON_NAME.match(name))
    )


HEADER = """\
# Couche sémantique : ce que la base ne dit pas, écrit par quelqu'un qui connaît le métier.
# Généré par `tally init-semantic` depuis le schéma {schema!r} ({dialect}) : {tables} tables.
# À compléter puis valider avec `tally validate-layer` (le chargement refuse toute clé inconnue).
# Guide : docs/couche-semantique.md ; exemple complet : configs/semantic_layer.template.yaml.

version: 1
company: ""                 # nom affiché dans l'interface
description: >-
  À COMPLÉTER : en deux phrases, ce que contient cette base et pour quelles questions.
dialect: {dialect}

reporting:
  timezone: Europe/Paris
  currency: EUR             # les réponses qui citent une autre devise sont renvoyées au modèle ; "" = pas de contrôle
  language: fr              # fr : réponses en français et nombres au format 1 234,5
  fiscal_year_start_month: 1
  # first_data_date: "2020-01-01"   # bornes des données, rappelées au modèle
  # last_data_date: "2026-11-30"

# Règles métier : une phrase par règle, vraie pour toutes les questions. C'est ce qui évite les chiffres « justes
# mais faux » : filtres implicites, conventions de calcul, pièges connus.
rules: []
#  - Un séjour compte dans le mois de sa date de sortie, pas d'entrée.
#  - Les séjours annulés (statut 'ANN') et les tests (patient_test = 'O') sont exclus de tous les indicateurs.

# Synonymes : mots des utilisateurs -> nom de concept (aide la recherche du contexte, en français et en anglais).
synonyms: {{}}
#  sejours: [hospitalisations, admissions, stays]
#  service: [unité, UF, département]

# Termes ambigus : le modèle demande (ou applique le défaut) au lieu de deviner. Les regex sont cherchées en
# minuscules, avec et sans accents.
ambiguities: []
#  - id: periode_sejour
#    description: Un séjour peut être rattaché à sa date d'entrée ou de sortie.
#    triggers: ['\\bs[ée]jours?\\b']
#    resolved_by: ['date d.entr[ée]e', 'date de sortie', '\\bentr[ée]es?\\b', '\\bsorties?\\b']
#    question: Rattacher les séjours à leur date d'entrée ou de sortie ?
#    options:
#      - {{value: sortie, label: Date de sortie, clarifies: "séjours rattachés à leur date de sortie"}}
#      - {{value: entree, label: Date d'entrée, clarifies: "séjours rattachés à leur date d'entrée"}}
#    default: sortie

# Vues sémantiques : du SQL nommé qui applique les règles une fois pour toutes. Le modèle les interroge comme des
# tables ; Tally les développe en CTE. Écrites dans le dialecte de la base.
semantic_views: {{}}
#  sejours_valides:
#    description: Séjours non annulés, hors tests, avec leur service.
#    columns: {{sejour_id: Identifiant, date_sortie: Date de sortie, service: Code du service, duree_jours: Durée}}
#    sql: |
#      SELECT s.id AS sejour_id, s.date_sortie, u.code AS service, s.date_sortie - s.date_entree AS duree_jours
#      FROM sejours s JOIN unites u ON u.id = s.unite_id
#      WHERE s.statut <> 'ANN' AND s.patient_test = 'N'

# Métriques : un nom, une définition, une expression SQL (sur une vue de préférence).
metrics: {{}}
#  nb_sejours:
#    description: Nombre de séjours valides.
#    view: sejours_valides
#    sql: COUNT(*)
#  dms:
#    description: Durée moyenne de séjour, en jours.
#    synonyms: [durée moyenne de séjour, DMS]
#    view: sejours_valides
#    sql: ROUND(AVG(duree_jours), 1)

# Fonctions SQL supplémentaires autorisées (en plus de la liste par défaut du dialecte).
functions:
  allow: []
"""


def _quote(text: str) -> str:
    cleaned = " ".join(text.split())
    return '"' + cleaned.replace("\\", "\\\\").replace('"', '\\"') + '"'


def skeleton_yaml(catalog: Catalog, *, schema: str, dialect: str) -> str:
    """Write the starting semantic layer of a schema, with comments to fill in.

    Args:
        catalog: The introspected schema.
        schema: Schema name.
        dialect: SQL dialect.

    Returns:
        The YAML text.
    """
    lines = [HEADER.format(schema=schema, dialect=dialect, tables=len(catalog.tables))]
    lines.append("# Tables : décrire chacune en une phrase, et chaque colonne dont le nom ne suffit pas.")
    lines.append("# allowed: false retire une table du contexte ; pii: true interdit une colonne ; sample: false")
    lines.append("# empêche de montrer ses valeurs au modèle.")
    lines.append("tables:")
    for name in sorted(catalog.tables):
        table = catalog.tables[name]
        lines.append(f"  {name}:  # ~{table.row_count:,} lignes".replace(",", " "))
        description = table.description or "À COMPLÉTER"
        lines.append(f"    description: {_quote(description)}")
        lines.append("    # synonyms: []")
        lines.append("    columns:")
        for column in table.columns:
            notes = [column.type or "?"]
            if column.primary_key:
                notes.append("clé primaire")
            if column.references:
                notes.append(f"-> {column.references}")
            pii = likely_pii(name, column.name) and not column.primary_key
            if column.samples and not pii:  # never copy personal data into the file
                shown = ", ".join(column.samples[:6]) + (" ..." if len(column.samples) > 6 else "")
                notes.append(f"valeurs : {shown}")
            comment = "  # " + " ; ".join(notes)
            if pii:
                lines.append(
                    f"      {column.name}: {{description: {_quote(column.description)}, pii: true}}"
                    f"  # À VÉRIFIER : donnée personnelle probable ; {comment.strip('# ')}"
                )
            else:
                lines.append(f"      {column.name}: {_quote(column.description)}{comment}")
    lines.append("")
    lines.append("# Jointures connues hors clés étrangères (les clés étrangères sont lues dans la base).")
    lines.append("joins: []")
    fks = [f"#  - [{left}, {right}]" for left, right in catalog.joins]
    if fks:
        lines.append("# Déjà connues par les clés étrangères (pour mémoire) :")
        lines.extend(fks)
    return "\n".join(lines) + "\n"
