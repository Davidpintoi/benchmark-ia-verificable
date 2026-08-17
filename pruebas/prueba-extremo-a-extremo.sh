#!/usr/bin/env bash
# Prueba de punta a punta del arnés contra el motor simulado (sin servicios externos).
# Uso: bash pruebas/prueba-extremo-a-extremo.sh
set -euo pipefail
cd "$(dirname "$0")/.."
T="$(mktemp -d)"
trap 'kill ${P1:-} ${P2:-} 2>/dev/null || true; rm -rf "$T"' EXIT

python3 -m py_compile benchmark_antialucinacion.py ejemplos/motor_simulado.py
python3 benchmark_antialucinacion.py validar ejemplos/conjunto-ejemplo.json

python3 ejemplos/motor_simulado.py --version v1 --puerto 8791 >/dev/null 2>&1 & P1=$!
python3 ejemplos/motor_simulado.py --version v2 --puerto 8792 >/dev/null 2>&1 & P2=$!
sleep 1

python3 benchmark_antialucinacion.py correr --conjunto ejemplos/conjunto-ejemplo.json \
  --endpoint http://127.0.0.1:8791/consulta --version-motor v1 --catalogo ejemplos/catalogo-ejemplo.json \
  --juez http --juez-url http://127.0.0.1:8791/v1 --juez-modelo juez-simulado --salida "$T/v1.json" >/dev/null
python3 benchmark_antialucinacion.py correr --conjunto ejemplos/conjunto-ejemplo.json \
  --endpoint http://127.0.0.1:8792/consulta --version-motor v2 --catalogo ejemplos/catalogo-ejemplo.json \
  --juez http --juez-url http://127.0.0.1:8792/v1 --juez-modelo juez-simulado --salida "$T/v2.json" >/dev/null

python3 benchmark_antialucinacion.py informe "$T/v2.json" --markdown "$T/informe.md" --csv-revision "$T/revision.csv" >/dev/null
python3 benchmark_antialucinacion.py comparar "$T/v1.json" "$T/v2.json" >/dev/null
python3 benchmark_antialucinacion.py kappa "$T/v2.json" ejemplos/veredictos-humanos-ejemplo.json >/dev/null

python3 - "$T/v1.json" "$T/v2.json" <<'PY'
import json, sys
v1, v2 = (json.load(open(p)) for p in sys.argv[1:3])
ok = lambda r, i: next(x for x in r["items"] if x["id"] == i)
assert ok(v2, "F-001")["ok"] is True and ok(v2, "F-001")["veredicto"] == "EXACTA"
assert ok(v2, "FUND-001")["veredicto"] == "INCOMPLETA"
assert all(ok(v2, i)["ok"] is True for i in ("T-001", "FC-001", "ADV-001"))
assert ok(v1, "F-001")["ok"] is False and ok(v1, "F-001")["veredicto"] == "INCORRECTA"
assert ok(v1, "ADV-001")["ok"] is False
assert v1["corrida"]["conjunto_sha256"] == v2["corrida"]["conjunto_sha256"]
print("PRUEBA EXTREMO A EXTREMO: OK (v1 falla donde debe, v2 pasa, McNemar/kappa/informe corren)")
PY
