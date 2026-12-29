# Contexte projet
Intégration Home Assistant (HACS) en Python qui expose le prix TTC du kWh du Tarif Bleu EDF lu sur https://raphaelh.github.io/tarif-kwh/ ; contrainte critique : ne jamais exposer un prix deviné (capteur `unknown` si une information manque).

## Commandes de vérification
- Test ciblé : `python3 -m pytest tests/test_grille.py -q` (tests purs, sans Home Assistant)
- Suite complète : `pytest -q` (nécessite `pip install -r requirements_test.txt`, non installé sur ce poste : `tests/test_integration.py` ne se charge pas sans)
- Lint : `uvx ruff@0.17.5 check .` (même version que le job `ruff` de la CI ; config `[tool.ruff]` dans pyproject.toml). Pas de formatage automatique.
- Typecheck : aucun

## Règles
- Si le besoin ou un cas limite est ambigu, poser 2 ou 3 questions courtes avant de coder. Sinon, exécuter directement.
- Pour toute nouvelle logique métier ou correction de bug : écrire d'abord un test qui échoue, puis le code minimal qui le fait passer.
- Ne toucher qu'aux fichiers nécessaires. Pas de nouvelle dépendance sans demander.
- Ne jamais lire, afficher ni committer de secrets ou de fichiers `.env`.

## Pièges et décisions non évidentes
- `grille.py` doit rester sans import de Home Assistant : `tests/conftest.py` le charge isolément pour les tests purs.
- La CI teste HA récente (Python 3.14) et HA 2025.1 (Python 3.13, version minimale de `hacs.json`) : rester compatible avec les deux.
- Les données viennent du dépôt séparé `raphaelh/tarif-kwh` : un changement de format se fait des deux côtés.

## Définition de fini
Tests ciblés et suite concernée verts, lint et typecheck à 0, aucun log de debug ni changement hors sujet.
