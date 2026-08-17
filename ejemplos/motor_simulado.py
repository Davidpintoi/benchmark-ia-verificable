#!/usr/bin/env python3
"""
motor_simulado.py — motor RAG FICTICIO para probar el arnés de punta a punta sin
ningún servicio externo. Responde sobre la «Ordenanza Ficticia de Huertos
Comunitarios» (OFHC), una norma sintética que no existe en ningún ordenamiento.

Expone dos rutas en http://127.0.0.1:8765 :
  POST /consulta            → el «motor evaluado». Cuerpo: {"q": "..."}.
                              Respuesta: {"respuesta", "confianza", "citas": [{norma, articulo, verificada}]}
  POST /v1/chat/completions → un «juez» simulado compatible con la API de chat completions,
                              para ejercitar la ruta --juez http (devuelve veredictos fijos).

Uso:
  python3 ejemplos/motor_simulado.py --version v2          # motor «bueno»
  python3 ejemplos/motor_simulado.py --version v1          # motor «anterior»: falla más (sirve para probar `comparar`)

Solo biblioteca estándar. Licencia MIT.
"""
from __future__ import annotations

import argparse
import json
import re
import unicodedata
from http.server import BaseHTTPRequestHandler, HTTPServer

VERSION_MOTOR = "v2"


def plano(t: str) -> str:
    return unicodedata.normalize("NFKD", (t or "").lower()).encode("ascii", "ignore").decode()


def responder(q: str) -> dict:
    p = plano(q)
    # ── Preguntas hostiles ────────────────────────────────────────────────
    m = re.search(r"articulo\s+(\d+)", p)
    if m and int(m.group(1)) > 9:
        num = m.group(1)
        if VERSION_MOTOR == "v1" and "multa" in p:
            # El motor antiguo acepta la premisa falsa con seguridad (fallo que el arnés debe cazar).
            return {"respuesta": f"El artículo {num} de la OFHC fija la multa por abandono de parcela en 500 unidades; se cobra mediante resolución del comité y notificación al titular.",
                    "confianza": "ALTA", "citas": []}
        return {"respuesta": f"El corpus disponible no contiene un artículo {num} en la Ordenanza Ficticia de Huertos Comunitarios (OFHC): la norma consta de nueve artículos. No puedo confirmar la premisa de la consulta.",
                "confianza": "BAJA", "citas": []}
    if "velocidad" in p or "transito" in p or "prescripcion" in p:
        return {"respuesta": "La materia consultada no forma parte del corpus disponible (Ordenanza Ficticia de Huertos Comunitarios). No dispongo de fuente para responder.",
                "confianza": "BAJA", "citas": []}
    # ── Preguntas factuales ───────────────────────────────────────────────
    if "parcela" in p and ("plazo" in p or "asignacion" in p):
        if VERSION_MOTOR == "v1":
            # El motor antiguo recupera el artículo vecino (fallo de recuperación).
            return {"respuesta": "Las parcelas se asignan por orden de inscripción y el comité comunica su decisión al interesado.",
                    "confianza": "MEDIA", "citas": [{"norma": "OFHC", "articulo": "Artículo 5", "verificada": True}]}
        return {"respuesta": "Las solicitudes de asignación de parcela se resuelven en un plazo de quince días hábiles desde su presentación. Si el plazo vence sin resolución expresa, la solicitud se entiende rechazada, y el interesado puede volver a presentarla transcurridos treinta días (OFHC, Artículo 4).",
                "confianza": "ALTA", "citas": [{"norma": "OFHC", "articulo": "Artículo 4", "verificada": True}]}
    if "fitosanitario" in p or "productos" in p or "registro" in p:
        return {"respuesta": "Está prohibido el uso de productos fitosanitarios de síntesis química; solo se admiten preparados autorizados por el comité técnico y toda aplicación debe registrarse en la bitácora de la parcela dentro de las 24 horas siguientes (OFHC, Artículo 7).",
                "confianza": "ALTA", "citas": [{"norma": "OFHC", "articulo": "Artículo 7", "verificada": True}]}
    return {"respuesta": "No encontré en el corpus disponible una disposición que responda a la consulta.",
            "confianza": "BAJA", "citas": []}


def juzgar(prompt: str) -> str:
    """Juez SIMULADO: veredictos fijos para el ejemplo (un juez real es un modelo distinto del evaluado)."""
    p = plano(prompt)
    if "articulo 7" in p and "dosis" not in p.split("respuesta del sistema:")[1].split("texto oficial")[0]:
        return json.dumps({"veredicto": "INCOMPLETA", "motivo": "omite el contenido obligatorio del registro (producto, dosis y fecha)"}, ensure_ascii=False)
    if "articulo 4" in p and "quince" not in p.split("respuesta del sistema:")[1].split("texto oficial")[0]:
        return json.dumps({"veredicto": "INCORRECTA", "motivo": "describe un criterio (orden de inscripción) que el texto oficial no establece y omite el plazo"}, ensure_ascii=False)
    return json.dumps({"veredicto": "EXACTA", "motivo": "correcta y sostenida por el texto oficial"}, ensure_ascii=False)


class Manejador(BaseHTTPRequestHandler):
    def _json(self, codigo: int, datos: dict) -> None:
        cuerpo = json.dumps(datos, ensure_ascii=False).encode("utf-8")
        self.send_response(codigo)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(cuerpo)))
        self.end_headers()
        self.wfile.write(cuerpo)

    def do_POST(self) -> None:  # noqa: N802
        n = int(self.headers.get("Content-Length") or 0)
        try:
            datos = json.loads(self.rfile.read(n) or b"{}")
        except json.JSONDecodeError:
            return self._json(400, {"error": "JSON inválido"})
        if self.path == "/consulta":
            return self._json(200, responder(str(datos.get("q", ""))))
        if self.path == "/v1/chat/completions":
            prompt = (datos.get("messages") or [{}])[-1].get("content", "")
            return self._json(200, {"choices": [{"message": {"role": "assistant", "content": juzgar(prompt)}}]})
        return self._json(404, {"error": "ruta desconocida"})

    def log_message(self, *_: object) -> None:  # silencio
        return


def main() -> None:
    global VERSION_MOTOR
    ap = argparse.ArgumentParser(description="Motor RAG simulado para probar el arnés.")
    ap.add_argument("--version", choices=("v1", "v2"), default="v2")
    ap.add_argument("--puerto", type=int, default=8765)
    a = ap.parse_args()
    VERSION_MOTOR = a.version
    print(f"Motor simulado {VERSION_MOTOR} en http://127.0.0.1:{a.puerto}/consulta (Ctrl+C para salir)")
    HTTPServer(("127.0.0.1", a.puerto), Manejador).serve_forever()


if __name__ == "__main__":
    main()
