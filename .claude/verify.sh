#!/usr/bin/env bash
set -euo pipefail
python3 -m compileall -q custom_components tests outils
for f in custom_components/tarif_kwh/*.json custom_components/tarif_kwh/translations/*.json hacs.json; do
  python3 -m json.tool "$f" > /dev/null
done
python3 -m pytest tests/test_grille.py -q -p no:cacheprovider
