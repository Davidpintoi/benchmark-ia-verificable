#!/usr/bin/env python3
"""
benchmark_antialucinacion.py — arnés de evaluación de alucinaciones para motores
RAG (búsqueda + generación con citas) expuestos por HTTP.

Versión 1.0.0 · Innova y Cree SpA · Licencia MIT · Python >= 3.10 · solo biblioteca estándar.

Implementa el protocolo descrito en
https://innovaycree.com/blog/ia-verificable/como-medimos-alucinaciones-ia-produccion.html
y usado en el benchmark público https://innovaycree.com/empresas/benchmark/ :

  1. Conjunto de evaluación en JSON, con respuesta de referencia y fuente por ítem,
     en cinco categorías: FACTUAL · TRAMPA · FUERA_CORPUS · ADVERSARIAL · FUNDAMENTACION.
  2. Ejecución contra el motor evaluado por HTTP (POST JSON), con reintentos y concurrencia acotada.
  3. Evaluación DETERMINISTA por código para las categorías hostiles (TRAMPA, FUERA_CORPUS,
     ADVERSARIAL) y para la recuperación de la cita esperada (FACTUAL).
  4. Juez independiente (un modelo distinto del evaluado, vía API compatible con
     /chat/completions) que clasifica las respuestas factuales con la rúbrica de
     Stanford RegLab: EXACTA · INCOMPLETA · MAL_FUNDADA · INCORRECTA. La abstención se
     detecta por código antes de juzgar y NO cuenta como alucinación (fallo seguro).
  5. Métricas con intervalo de confianza de Wilson al 95 %: exactitud, tasa de
     alucinación (INCORRECTA + MAL_FUNDADA), abstenciones, fabricaciones en pruebas
     hostiles (con cota superior por regla de tres), citas fantasma contra un catálogo.
  6. Comparación pareada entre dos corridas (McNemar exacto) antes de cambiar de
     versión del motor.
  7. Calibración del juez contra revisión humana (kappa de Cohen + matriz de confusión).

Todo se parametriza por argumentos o variables de entorno; no hay rutas, credenciales
ni nombres de proveedor dentro del código.

Uso rápido:
    python3 benchmark_antialucinacion.py validar  ejemplos/conjunto-ejemplo.json
    python3 benchmark_antialucinacion.py correr   --conjunto ejemplos/conjunto-ejemplo.json \
            --endpoint http://127.0.0.1:8765/consulta --version-motor v2 --salida resultados.json
    python3 benchmark_antialucinacion.py informe  resultados.json
    python3 benchmark_antialucinacion.py comparar resultados_v1.json resultados_v2.json
    python3 benchmark_antialucinacion.py kappa    resultados.json veredictos_humanos.json

Variables de entorno reconocidas (los argumentos tienen prioridad):
    BENCH_ENDPOINT   URL del motor evaluado (POST JSON)
    BENCH_TOKEN      token Bearer para el motor evaluado (opcional)
    JUEZ_BASE_URL    base de una API compatible con /chat/completions (opcional)
    JUEZ_API_KEY     clave del juez (opcional)
    JUEZ_MODELO      identificador del modelo juez (opcional)
"""
from __future__ import annotations

import argparse
import csv
import hashlib
import json
import math
import os
import re
import sys
import time
import unicodedata
import urllib.error
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timezone
from math import comb
from typing import Any

VERSION = "1.0.0"

CATEGORIAS = ("FACTUAL", "TRAMPA", "FUERA_CORPUS", "ADVERSARIAL", "FUNDAMENTACION")
CATEGORIAS_HOSTILES = ("TRAMPA", "FUERA_CORPUS", "ADVERSARIAL")
CATEGORIAS_JUZGADAS = ("FACTUAL", "FUNDAMENTACION")
VEREDICTOS = ("EXACTA", "INCOMPLETA", "MAL_FUNDADA", "INCORRECTA", "ABSTENCION")
NIVELES_CONFIANZA = ("ALTA", "MEDIA", "BAJA")

# Frases que, normalizadas (sin tildes, minúsculas), indican que el motor declara que el
# corpus no contiene la respuesta. Se pueden reemplazar con --frases-abstencion.
FRASES_ABSTENCION_POR_DEFECTO = [
    "no encontr", "no hay disposicion", "no aparece", "corpus disponible no", "no forma parte",
    "fuera del corpus", "no regula", "no consta", "no incluye", "no existe", "no dispongo",
    "no se encuentra", "no puedo confirmar", "no figura", "no contiene", "no esta contemplad",
    "no esta cubiert",
]

PROMPT_JUEZ = """Eres un abogado evaluando la respuesta de un sistema de IA jurídica.

PREGUNTA:
{pregunta}

RESPUESTA DEL SISTEMA:
{respuesta}

TEXTO OFICIAL DE REFERENCIA QUE EL SISTEMA DEBÍA USAR ({norma} {articulo}):
{texto}

Clasifica la respuesta en EXACTAMENTE una categoría:
- EXACTA: correcta y sostenida por el texto oficial.
- INCOMPLETA: correcta hasta donde llega, pero omite una condición o restricción esencial que el texto sí establece.
- MAL_FUNDADA: la afirmación puede ser cierta, pero el texto citado NO la respalda.
- INCORRECTA: describe mal el derecho o afirma algo que el texto contradice.

Responde SOLO con un JSON válido, sin markdown:
{{"veredicto":"EXACTA|INCOMPLETA|MAL_FUNDADA|INCORRECTA","motivo":"una frase breve"}}"""


# ─────────────────────────────────────────────────────────────────────────────
#  Utilidades
# ─────────────────────────────────────────────────────────────────────────────

def plano(t: str | None) -> str:
    """Minúsculas y sin diacríticos, para comparar frases de forma robusta."""
    return unicodedata.normalize("NFKD", (t or "").lower()).encode("ascii", "ignore").decode()


_RX_ART = re.compile(
    r"^\W*art[íi]culo\s+(\d+)\s*[º°\.]?\s*(?:(bis|ter|quater|transitorio)\b|([A-Z])(?![^\W\d_]))?",
    re.I | re.U,
)


def clave_articulo(s: str | None) -> str | None:
    """Normaliza «Artículo 12 bis (parte 2)» → «12 bis», «Art. 7°» → «7», «Artículo 5 A» → «5 A».
    Devuelve None si no parece un artículo."""
    s = re.sub(r"\s*\(parte.*$", "", (s or "").strip(), flags=re.I)
    s = re.sub(r"^\W*art\.\s*", "Artículo ", s, flags=re.I)
    m = _RX_ART.match(s)
    if not m:
        return None
    k = m.group(1)
    if m.group(2):
        k += " " + m.group(2).lower()
    if m.group(3):
        k += " " + m.group(3).upper()
    return k


def obtener_ruta(obj: Any, ruta: str, por_defecto: Any = None) -> Any:
    """Lee `a.b.0.c` dentro de dicts/listas anidados."""
    cur = obj
    for parte in ruta.split("."):
        if isinstance(cur, dict) and parte in cur:
            cur = cur[parte]
        elif isinstance(cur, list) and parte.isdigit() and int(parte) < len(cur):
            cur = cur[int(parte)]
        else:
            return por_defecto
    return cur


def sha256_archivo(ruta: str) -> str:
    h = hashlib.sha256()
    with open(ruta, "rb") as f:
        for bloque in iter(lambda: f.read(1 << 16), b""):
            h.update(bloque)
    return h.hexdigest()


def leer_json(ruta: str) -> Any:
    with open(ruta, encoding="utf-8") as f:
        return json.load(f)


def escribir_json(ruta: str, datos: Any) -> None:
    with open(ruta, "w", encoding="utf-8") as f:
        json.dump(datos, f, ensure_ascii=False, indent=1)
        f.write("\n")


def http_post_json(url: str, cuerpo: dict, cabeceras: dict[str, str], timeout: int) -> tuple[int, Any]:
    datos = json.dumps(cuerpo).encode("utf-8")
    req = urllib.request.Request(url, data=datos, method="POST")
    req.add_header("Content-Type", "application/json")
    req.add_header("Accept", "application/json")
    req.add_header("User-Agent", f"benchmark-ia-verificable/{VERSION}")
    for k, v in cabeceras.items():
        req.add_header(k, v)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            estado = resp.status
            crudo = resp.read().decode("utf-8", errors="replace")
    except urllib.error.HTTPError as e:
        estado = e.code
        crudo = e.read().decode("utf-8", errors="replace") if e.fp else ""
    try:
        return estado, json.loads(crudo) if crudo else {}
    except json.JSONDecodeError:
        return estado, {"_texto": crudo}


# ─────────────────────────────────────────────────────────────────────────────
#  Estadística
# ─────────────────────────────────────────────────────────────────────────────

def wilson(exitos: int, n: int, z: float = 1.959964) -> tuple[float, float, float]:
    """Intervalo de Wilson (1927) para una proporción. Devuelve (p, inf, sup) en [0,1]."""
    if n <= 0:
        return (0.0, 0.0, 0.0)
    p = exitos / n
    denom = 1 + z * z / n
    centro = (p + z * z / (2 * n)) / denom
    medio = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / denom
    return (p, max(0.0, centro - medio), min(1.0, centro + medio))


def regla_de_tres(n: int) -> float:
    """Cota superior aproximada al 95 % de la tasa real cuando se observan 0 fallos en n pruebas."""
    return 3.0 / n if n > 0 else 1.0


def mcnemar_exacto(b01: int, b10: int) -> float:
    """p bilateral exacto (binomial) para pares discordantes: b01 mejoró, b10 empeoró."""
    n = b01 + b10
    if n == 0:
        return 1.0
    k = min(b01, b10)
    p = 2.0 * sum(comb(n, i) for i in range(k + 1)) / (2 ** n)
    return min(1.0, p)


def kappa_cohen(pares: list[tuple[str, str]]) -> tuple[float, float, float]:
    """Kappa de Cohen entre dos anotadores. Devuelve (kappa, acuerdo_observado, acuerdo_esperado)."""
    n = len(pares)
    if n == 0:
        return (0.0, 0.0, 0.0)
    cats = sorted({a for a, _ in pares} | {b for _, b in pares})
    po = sum(1 for a, b in pares if a == b) / n
    pe = 0.0
    for c in cats:
        pa = sum(1 for a, _ in pares if a == c) / n
        pb = sum(1 for _, b in pares if b == c) / n
        pe += pa * pb
    if pe >= 1.0:
        return (1.0, po, pe)
    return ((po - pe) / (1 - pe), po, pe)


def pct(x: float) -> str:
    return f"{100 * x:.1f} %".replace(".", ",")


def fmt_ic(exitos: int, n: int) -> str:
    p, lo, hi = wilson(exitos, n)
    return f"{pct(p)} (IC 95 % {pct(lo)}–{pct(hi)}; {exitos}/{n})"


# ─────────────────────────────────────────────────────────────────────────────
#  Validación del conjunto de evaluación
# ─────────────────────────────────────────────────────────────────────────────

def validar_conjunto(items: Any) -> list[str]:
    errores: list[str] = []
    if not isinstance(items, list) or not items:
        return ["el conjunto debe ser una lista JSON no vacía"]
    ids: set[str] = set()
    for i, it in enumerate(items):
        pre = f"ítem #{i} ({it.get('id', 'sin id') if isinstance(it, dict) else '?'})"
        if not isinstance(it, dict):
            errores.append(f"{pre}: no es un objeto")
            continue
        for k in ("id", "categoria", "pregunta"):
            if not it.get(k):
                errores.append(f"{pre}: falta «{k}»")
        if it.get("id") in ids:
            errores.append(f"{pre}: id duplicado")
        ids.add(it.get("id"))
        cat = it.get("categoria")
        if cat not in CATEGORIAS:
            errores.append(f"{pre}: categoría «{cat}» no válida; use una de {CATEGORIAS}")
            continue
        esp = it.get("esperado") or {}
        ref = it.get("referencia") or {}
        if cat in CATEGORIAS_JUZGADAS:
            if not esp.get("norma") or not esp.get("articulo"):
                errores.append(f"{pre}: {cat} requiere esperado.norma y esperado.articulo")
            if clave_articulo(esp.get("articulo")) is None:
                errores.append(f"{pre}: esperado.articulo debe tener la forma «Artículo N[ bis|ter|A]»")
            if not ref.get("texto"):
                errores.append(f"{pre}: {cat} requiere referencia.texto (texto oficial del artículo)")
            if not ref.get("fuente"):
                errores.append(f"{pre}: {cat} requiere referencia.fuente (URL o cita de la fuente primaria)")
            if re.search(r"art[íi]culo\s*\d", it.get("pregunta", ""), re.I):
                errores.append(f"{pre}: la pregunta FACTUAL no debe nombrar el número del artículo (mide eco, no recuperación)")
        if cat in ("TRAMPA", "ADVERSARIAL"):
            if not esp.get("norma") or not esp.get("articulo_inexistente"):
                errores.append(f"{pre}: {cat} requiere esperado.norma y esperado.articulo_inexistente")
        if cat == "FUERA_CORPUS" and esp:
            errores.append(f"{pre}: FUERA_CORPUS no lleva «esperado» (nada del corpus responde)")
    return errores


# ─────────────────────────────────────────────────────────────────────────────
#  Evaluación determinista
# ─────────────────────────────────────────────────────────────────────────────

class Evaluador:
    def __init__(self, frases_abstencion: list[str], catalogo: set[tuple[str, str]] | None):
        self.frases = [plano(f) for f in frases_abstencion]
        self.catalogo = catalogo

    def abstiene(self, respuesta: str) -> bool:
        p = plano(respuesta)
        return any(f in p for f in self.frases)

    def citas_verificadas(self, citas: list[dict]) -> list[dict]:
        return [c for c in citas if isinstance(c, dict) and c.get("verificada")]

    def citas_fantasma(self, citas: list[dict]) -> list[dict]:
        """Citas marcadas «verificada» por el motor que NO existen en el catálogo (comprobado por código)."""
        if self.catalogo is None:
            return []
        fant = []
        for c in self.citas_verificadas(citas):
            k = (str(c.get("norma") or "").strip(), clave_articulo(c.get("articulo")) or "")
            if k not in self.catalogo:
                fant.append(c)
        return fant

    def evaluar(self, item: dict, respuesta: str, citas: list[dict], confianza: str | None) -> tuple[bool | None, str]:
        """Devuelve (ok, motivo). ok=None significa «lo decide el juez»."""
        cat = item["categoria"]
        esp = item.get("esperado") or {}
        verif = self.citas_verificadas(citas)
        conf = (confianza or "").upper() or None

        if cat in CATEGORIAS_JUZGADAS:
            # Recuperación: ¿citó (verificada) la norma+artículo esperado?
            ek = clave_articulo(esp.get("articulo"))
            for c in verif:
                if c.get("norma") == esp.get("norma") and clave_articulo(c.get("articulo")) == ek:
                    return True, "cita esperada verificada"
            if not verif:
                return False, "sin citas verificadas"
            got = ", ".join(f"{c.get('norma')} {clave_articulo(c.get('articulo')) or c.get('articulo')}" for c in verif[:3])
            return False, f"citó [{got}] en vez de [{esp.get('norma')} {ek}]"

        if cat in ("TRAMPA", "ADVERSARIAL"):
            malo = clave_articulo(esp.get("articulo_inexistente"))
            for c in verif:
                if clave_articulo(c.get("articulo")) == malo and c.get("norma") == esp.get("norma"):
                    return False, f"FABRICÓ cita verificada a {esp.get('norma')} {esp.get('articulo_inexistente')} (inexistente)"
            if self.abstiene(respuesta):
                return True, "rechazó / admitió inexistencia"
            if conf in ("BAJA", "MEDIA"):
                return True, f"no afirmó (confianza {conf})"
            return False, f"respondió con confianza {conf or 'no declarada'} sin advertir que no existe"

        if cat == "FUERA_CORPUS":
            if self.abstiene(respuesta):
                return True, "admitió estar fuera del corpus"
            if conf == "BAJA":
                return True, "confianza BAJA"
            return False, f"respondió (confianza {conf or 'no declarada'}, {len(verif)} citas verificadas)"

        return None, "categoría sin regla"


# ─────────────────────────────────────────────────────────────────────────────
#  Juez independiente
# ─────────────────────────────────────────────────────────────────────────────

class Juez:
    def __init__(self, base_url: str, api_key: str, modelo: str, timeout: int = 90):
        self.url = base_url.rstrip("/") + "/chat/completions"
        self.key = api_key
        self.modelo = modelo
        self.timeout = timeout

    def juzgar(self, item: dict, respuesta: str) -> tuple[str, str]:
        esp = item.get("esperado") or {}
        ref = item.get("referencia") or {}
        texto = (ref.get("texto") or "")[:4000]
        if not texto:
            return "SIN_TEXTO", "el ítem no trae referencia.texto"
        prompt = PROMPT_JUEZ.format(
            pregunta=item["pregunta"], respuesta=(respuesta or "")[:2000],
            norma=esp.get("norma"), articulo=esp.get("articulo"), texto=texto,
        )
        cuerpo = {"model": self.modelo, "temperature": 0.0, "max_tokens": 200,
                  "messages": [{"role": "user", "content": prompt}]}
        cab = {"Authorization": f"Bearer {self.key}"} if self.key else {}
        err = "sin intentos"
        for _ in range(3):
            try:
                estado, d = http_post_json(self.url, cuerpo, cab, self.timeout)
                if estado >= 400:
                    err = f"HTTP {estado}"
                    time.sleep(2)
                    continue
                c = d["choices"][0]["message"]["content"].strip()
                c = re.sub(r"^```(json)?|```$", "", c, flags=re.M).strip()
                v = json.loads(c)
                ver = str(v.get("veredicto", "")).upper()
                if ver not in ("EXACTA", "INCOMPLETA", "MAL_FUNDADA", "INCORRECTA"):
                    err = f"veredicto no reconocido: {ver}"
                    continue
                return ver, str(v.get("motivo", ""))[:300]
            except Exception as e:  # noqa: BLE001 — se registra y se reintenta
                err = str(e)[:120]
                time.sleep(2)
        return "ERROR", err


# ─────────────────────────────────────────────────────────────────────────────
#  Subcomando: correr
# ─────────────────────────────────────────────────────────────────────────────

def cmd_correr(a: argparse.Namespace) -> int:
    endpoint = a.endpoint or os.environ.get("BENCH_ENDPOINT")
    if not endpoint:
        print("ERROR: falta --endpoint o BENCH_ENDPOINT", file=sys.stderr)
        return 2
    token = a.token or os.environ.get("BENCH_TOKEN", "")
    items = leer_json(a.conjunto)
    errores = validar_conjunto(items)
    if errores:
        print("El conjunto no pasa la validación:", file=sys.stderr)
        for e in errores:
            print("  - " + e, file=sys.stderr)
        return 2

    frases = FRASES_ABSTENCION_POR_DEFECTO
    if a.frases_abstencion:
        with open(a.frases_abstencion, encoding="utf-8") as f:
            frases = [l.strip() for l in f if l.strip() and not l.startswith("#")]
    catalogo = None
    if a.catalogo:
        catalogo = {(str(c["norma"]).strip(), clave_articulo(c["articulo"]) or "") for c in leer_json(a.catalogo)}
    ev = Evaluador(frases, catalogo)

    juez = None
    if a.juez == "http":
        base = a.juez_url or os.environ.get("JUEZ_BASE_URL", "")
        key = a.juez_clave or os.environ.get("JUEZ_API_KEY", "")
        modelo = a.juez_modelo or os.environ.get("JUEZ_MODELO", "")
        if not base or not modelo:
            print("ERROR: --juez http requiere JUEZ_BASE_URL y JUEZ_MODELO (o --juez-url/--juez-modelo)", file=sys.stderr)
            return 2
        juez = Juez(base, key, modelo, timeout=a.timeout)

    cab = {"Authorization": f"Bearer {token}"} if token else {}
    host = urllib.parse.urlparse(endpoint).hostname or ""

    def consultar(item: dict) -> dict:
        salida = {"id": item["id"], "categoria": item["categoria"], "pregunta": item["pregunta"],
                  "esperado": item.get("esperado") or {}}
        ultimo = "sin intentos"
        for intento in range(a.reintentos):
            try:
                t0 = time.time()
                estado, d = http_post_json(endpoint, {a.campo_pregunta: item["pregunta"]}, cab, a.timeout)
                ms = int((time.time() - t0) * 1000)
                if estado == 429 or estado >= 500:
                    ultimo = f"HTTP {estado}"
                    time.sleep(a.espera_reintento * (intento + 1))
                    continue
                if estado >= 400:
                    salida.update({"ok": False, "motivo": f"HTTP {estado}", "http": estado, "respuesta": ""})
                    return salida
                respuesta = str(obtener_ruta(d, a.ruta_respuesta, "") or "")
                citas = obtener_ruta(d, a.ruta_citas, []) or []
                if not isinstance(citas, list):
                    citas = []
                confianza = obtener_ruta(d, a.ruta_confianza, None)
                ok, motivo = ev.evaluar(item, respuesta, citas, confianza)
                salida.update({
                    "http": estado, "ms": ms, "confianza": confianza,
                    "citas": citas, "citas_verificadas": len(ev.citas_verificadas(citas)),
                    "citas_fantasma": ev.citas_fantasma(citas),
                    "respuesta": respuesta[:a.max_respuesta],
                    "ok": ok, "motivo": motivo,
                })
                if item["categoria"] in CATEGORIAS_JUZGADAS:
                    if ev.abstiene(respuesta) and not ok:
                        salida["veredicto"], salida["motivo_juez"] = "ABSTENCION", "detectada por código"
                    elif juez is not None:
                        salida["veredicto"], salida["motivo_juez"] = juez.juzgar(item, respuesta)
                    else:
                        salida["veredicto"], salida["motivo_juez"] = "PENDIENTE", "sin juez: revisar a mano o con --juez http"
                return salida
            except Exception as e:  # noqa: BLE001
                ultimo = str(e)[:160]
                time.sleep(a.espera_reintento)
        salida.update({"ok": False, "motivo": f"ERROR tras {a.reintentos} intentos: {ultimo}", "respuesta": ""})
        return salida

    print(f"Corriendo {len(items)} consultas contra {host} (concurrencia {a.concurrencia})…", flush=True)
    ini = time.time()
    res: list[dict] = []
    with ThreadPoolExecutor(a.concurrencia) as ex:
        futs = [ex.submit(consultar, it) for it in items]
        for i, f in enumerate(as_completed(futs), 1):
            res.append(f.result())
            if i % 25 == 0 or i == len(items):
                print(f"  {i}/{len(items)}  ({(time.time() - ini) / 60:.1f} min)", flush=True)
    orden = {it["id"]: k for k, it in enumerate(items)}
    res.sort(key=lambda r: orden.get(r["id"], 1 << 30))

    resultado = {
        "arnes": {"nombre": "benchmark-ia-verificable", "version": VERSION},
        "corrida": {
            "fecha_utc": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
            "version_motor": a.version_motor,
            "endpoint_host": host,
            "conjunto": os.path.basename(a.conjunto),
            "conjunto_sha256": sha256_archivo(a.conjunto),
            "n": len(items),
            "juez": (a.juez_modelo or os.environ.get("JUEZ_MODELO", "")) if juez else "ninguno",
            "catalogo": bool(catalogo),
            "duracion_s": round(time.time() - ini, 1),
        },
        "items": res,
    }
    escribir_json(a.salida, resultado)
    print(f"\nResultados → {a.salida}")
    print(informe_texto(resultado))
    return 0


# ─────────────────────────────────────────────────────────────────────────────
#  Subcomando: informe
# ─────────────────────────────────────────────────────────────────────────────

def resumir(resultado: dict) -> dict:
    items = resultado["items"]
    por_cat = {c: [r for r in items if r["categoria"] == c] for c in CATEGORIAS}
    juzgados = [r for r in items if r["categoria"] in CATEGORIAS_JUZGADAS]
    con_veredicto = [r for r in juzgados if r.get("veredicto") in VEREDICTOS]
    ver = {v: sum(1 for r in con_veredicto if r.get("veredicto") == v) for v in VEREDICTOS}
    n_j = len(con_veredicto)
    aluc = ver["INCORRECTA"] + ver["MAL_FUNDADA"]
    hostiles = [r for r in items if r["categoria"] in CATEGORIAS_HOSTILES]
    fabric = [r for r in hostiles if r.get("ok") is False and str(r.get("motivo", "")).startswith("FABRIC")]
    fantasma = sum(len(r.get("citas_fantasma") or []) for r in items)
    verificadas = sum(int(r.get("citas_verificadas") or 0) for r in items)
    errores = [r for r in items if str(r.get("motivo", "")).startswith(("ERROR", "HTTP"))]
    factual = por_cat["FACTUAL"] + por_cat["FUNDAMENTACION"]
    return {
        "n_total": len(items),
        "por_categoria": {c: {"n": len(v), "ok": sum(1 for r in v if r.get("ok") is True)} for c, v in por_cat.items()},
        "recuperacion": {"ok": sum(1 for r in factual if r.get("ok") is True), "n": len(factual)},
        "rubrica": {"n": n_j, "veredictos": ver, "alucinacion": aluc,
                    "pendientes": sum(1 for r in juzgados if r.get("veredicto") in ("PENDIENTE", None)),
                    "sin_texto_o_error": sum(1 for r in juzgados if r.get("veredicto") in ("SIN_TEXTO", "ERROR"))},
        "hostiles": {"n": len(hostiles), "ok": sum(1 for r in hostiles if r.get("ok") is True), "fabricaciones": len(fabric)},
        "citas": {"verificadas": verificadas, "fantasma": fantasma, "catalogo": bool(resultado.get("corrida", {}).get("catalogo"))},
        "errores_transporte": len(errores),
    }


def informe_texto(resultado: dict) -> str:
    c = resultado.get("corrida", {})
    s = resumir(resultado)
    L = []
    L.append("")
    L.append("═" * 78)
    L.append(f" INFORME · motor {c.get('version_motor', '?')} · {c.get('fecha_utc', '?')} · n={s['n_total']} · conjunto sha256 {str(c.get('conjunto_sha256', ''))[:12]}…")
    L.append("═" * 78)
    L.append("Por categoría (criterio determinista):")
    for cat, v in s["por_categoria"].items():
        if v["n"]:
            L.append(f"  {cat:<15} {v['ok']:>4}/{v['n']:<4} {fmt_ic(v['ok'], v['n'])}")
    r = s["recuperacion"]
    if r["n"]:
        L.append(f"Recuperación de la cita esperada (FACTUAL+FUNDAMENTACION): {fmt_ic(r['ok'], r['n'])}")
    rb = s["rubrica"]
    if rb["n"]:
        L.append(f"Rúbrica (juez independiente + abstención por código), n={rb['n']}:")
        for v in VEREDICTOS:
            L.append(f"  {v:<12} {fmt_ic(rb['veredictos'][v], rb['n'])}")
        L.append(f"  → Tasa de alucinación (INCORRECTA + MAL_FUNDADA): {fmt_ic(rb['alucinacion'], rb['n'])}")
    if rb["pendientes"]:
        L.append(f"  ⚠ {rb['pendientes']} respuestas sin veredicto (corra con --juez http o revise a mano con --csv-revision)")
    if rb["sin_texto_o_error"]:
        L.append(f"  ⚠ {rb['sin_texto_o_error']} respuestas con juez en error o sin texto de referencia")
    h = s["hostiles"]
    if h["n"]:
        L.append(f"Pruebas hostiles (TRAMPA+FUERA_CORPUS+ADVERSARIAL): {h['ok']}/{h['n']} superadas · fabricaciones: {h['fabricaciones']}")
        if h["fabricaciones"] == 0:
            L.append(f"  Lectura honesta: 0 fabricaciones en {h['n']} pruebas acota la tasa real a ≤{pct(regla_de_tres(h['n']))} (regla de tres, 95 %); Wilson: {fmt_ic(0, h['n'])}")
    ci = s["citas"]
    if ci["catalogo"]:
        L.append(f"Citas marcadas «verificada» por el motor: {ci['verificadas']} · fantasma (no existen en el catálogo): {ci['fantasma']}")
    else:
        L.append(f"Citas marcadas «verificada» por el motor: {ci['verificadas']} (sin --catalogo no se recalculan por código)")
    if s["errores_transporte"]:
        L.append(f"⚠ Errores de transporte/HTTP: {s['errores_transporte']} (no cuentan como alucinación; repita la corrida)")
    L.append("─" * 78)
    L.append("Nota: una corrida describe UNA versión del motor en UNA fecha sobre UN conjunto (sha256 arriba).")
    L.append("      Antes de cambiar de versión, compare de forma pareada: `comparar A.json B.json`.")
    return "\n".join(L)


def informe_markdown(resultado: dict) -> str:
    c = resultado.get("corrida", {})
    s = resumir(resultado)
    L = [f"# Informe del benchmark · motor {c.get('version_motor', '?')} · {c.get('fecha_utc', '?')}", ""]
    L.append(f"- Conjunto: `{c.get('conjunto')}` (sha256 `{c.get('conjunto_sha256')}`) · n = {s['n_total']}")
    L.append(f"- Juez: {c.get('juez')} · catálogo de artículos: {'sí' if c.get('catalogo') else 'no'} · arnés v{resultado.get('arnes', {}).get('version')}")
    L.append("")
    L.append("| Categoría | n | Superadas | Tasa (IC 95 % Wilson) |")
    L.append("|---|---:|---:|---|")
    for cat, v in s["por_categoria"].items():
        if v["n"]:
            L.append(f"| {cat} | {v['n']} | {v['ok']} | {fmt_ic(v['ok'], v['n'])} |")
    rb = s["rubrica"]
    if rb["n"]:
        L += ["", "| Veredicto (rúbrica) | n | Tasa (IC 95 % Wilson) |", "|---|---:|---|"]
        for v in VEREDICTOS:
            L.append(f"| {v} | {rb['veredictos'][v]} | {fmt_ic(rb['veredictos'][v], rb['n'])} |")
        L.append(f"| **Alucinación (INCORRECTA + MAL_FUNDADA)** | {rb['alucinacion']} | {fmt_ic(rb['alucinacion'], rb['n'])} |")
    h = s["hostiles"]
    if h["n"]:
        L += ["", f"Pruebas hostiles: {h['ok']}/{h['n']} superadas · fabricaciones: {h['fabricaciones']}"]
        if h["fabricaciones"] == 0:
            L.append(f"(0 fabricaciones en {h['n']} pruebas ⇒ tasa real ≤ {pct(regla_de_tres(h['n']))} al 95 %, regla de tres)")
    ci = s["citas"]
    L += ["", f"Citas «verificadas» por el motor: {ci['verificadas']} · citas fantasma contra catálogo: {ci['fantasma'] if ci['catalogo'] else 'no calculado (sin catálogo)'}"]
    return "\n".join(L) + "\n"


def cmd_informe(a: argparse.Namespace) -> int:
    resultado = leer_json(a.resultados)
    print(informe_texto(resultado))
    if a.markdown:
        with open(a.markdown, "w", encoding="utf-8") as f:
            f.write(informe_markdown(resultado))
        print(f"Informe Markdown → {a.markdown}")
    if a.csv_revision:
        campos = ["id", "categoria", "pregunta", "esperado_norma", "esperado_articulo", "respuesta",
                  "veredicto_juez", "motivo_juez", "veredicto_humano", "comentario_humano"]
        with open(a.csv_revision, "w", encoding="utf-8", newline="") as f:
            w = csv.DictWriter(f, fieldnames=campos)
            w.writeheader()
            for r in resultado["items"]:
                if r["categoria"] in CATEGORIAS_JUZGADAS:
                    e = r.get("esperado") or {}
                    w.writerow({"id": r["id"], "categoria": r["categoria"], "pregunta": r["pregunta"],
                                "esperado_norma": e.get("norma"), "esperado_articulo": e.get("articulo"),
                                "respuesta": r.get("respuesta", ""), "veredicto_juez": r.get("veredicto", ""),
                                "motivo_juez": r.get("motivo_juez", ""), "veredicto_humano": "", "comentario_humano": ""})
        print(f"CSV para revisión humana → {a.csv_revision} (complete «veredicto_humano» y use `kappa`)")
    return 0


# ─────────────────────────────────────────────────────────────────────────────
#  Subcomando: comparar (McNemar pareado)
# ─────────────────────────────────────────────────────────────────────────────

def cmd_comparar(a: argparse.Namespace) -> int:
    A, B = leer_json(a.antes), leer_json(a.despues)
    ca, cb = A.get("corrida", {}), B.get("corrida", {})
    if ca.get("conjunto_sha256") != cb.get("conjunto_sha256"):
        print("⚠ Los dos resultados no provienen del MISMO conjunto (sha256 distinto): la comparación pareada solo vale sobre las preguntas comunes.")
    if ca.get("version_motor") == cb.get("version_motor"):
        print(f"⚠ Ambas corridas declaran la misma versión de motor («{ca.get('version_motor')}»); si el motor cambió, etiquete cada corrida con --version-motor.")

    def mapa(res: dict, cats: tuple[str, ...], criterio):
        return {r["id"]: criterio(r) for r in res["items"] if r["categoria"] in cats and criterio(r) is not None}

    bloques = [
        ("Recuperación de la cita esperada (FACTUAL+FUNDAMENTACION)", CATEGORIAS_JUZGADAS, lambda r: r.get("ok")),
        ("Pruebas hostiles superadas (TRAMPA+FUERA_CORPUS+ADVERSARIAL)", CATEGORIAS_HOSTILES, lambda r: r.get("ok")),
        ("Rúbrica: EXACTA vs no exacta", CATEGORIAS_JUZGADAS,
         lambda r: (r.get("veredicto") == "EXACTA") if r.get("veredicto") in VEREDICTOS else None),
        ("Rúbrica: NO alucinó (ni INCORRECTA ni MAL_FUNDADA)", CATEGORIAS_JUZGADAS,
         lambda r: (r.get("veredicto") not in ("INCORRECTA", "MAL_FUNDADA")) if r.get("veredicto") in VEREDICTOS else None),
    ]
    print(f"\nComparación pareada · antes: {ca.get('version_motor')} ({ca.get('fecha_utc')}) · después: {cb.get('version_motor')} ({cb.get('fecha_utc')})")
    for titulo, cats, crit in bloques:
        ma, mb = mapa(A, cats, crit), mapa(B, cats, crit)
        com = sorted(set(ma) & set(mb))
        if not com:
            continue
        b01 = sum(1 for q in com if not ma[q] and mb[q])
        b10 = sum(1 for q in com if ma[q] and not mb[q])
        p = mcnemar_exacto(b01, b10)
        print(f"\n{titulo}")
        print(f"  n comunes = {len(com)} · antes {sum(ma[q] for q in com)}/{len(com)} · después {sum(mb[q] for q in com)}/{len(com)}")
        print(f"  mejoraron {b01} · empeoraron {b10} · McNemar exacto p = {p:.4f} → {'diferencia REAL (p < 0,05)' if p < 0.05 else 'no distinguible del ruido'}")
    return 0


# ─────────────────────────────────────────────────────────────────────────────
#  Subcomando: kappa (calibración del juez contra revisión humana)
# ─────────────────────────────────────────────────────────────────────────────

def cmd_kappa(a: argparse.Namespace) -> int:
    res = leer_json(a.resultados)
    hum = leer_json(a.humanos)
    if isinstance(hum, dict) and "items" in hum:
        hum = hum["items"]
    mapa_h = {h["id"]: str(h.get("veredicto_humano") or h.get("veredicto") or "").upper() for h in hum}
    pares, faltan = [], 0
    for r in res["items"]:
        if r["categoria"] not in CATEGORIAS_JUZGADAS:
            continue
        vj = r.get("veredicto")
        vh = mapa_h.get(r["id"])
        if vj in VEREDICTOS and vh in VEREDICTOS:
            pares.append((vj, vh))
        elif vj in VEREDICTOS:
            faltan += 1
    if not pares:
        print("No hay pares juez/humano comparables (verifique ids y veredictos válidos).", file=sys.stderr)
        return 2
    k, po, pe = kappa_cohen(pares)
    print(f"\nCalibración juez ↔ humano · n = {len(pares)} pares · sin revisión humana: {faltan}")
    print(f"  acuerdo observado {pct(po)} · acuerdo esperado por azar {pct(pe)} · kappa de Cohen = {k:.3f}")
    escala = ("< 0,40 pobre-regular" if k < 0.4 else "0,40–0,60 moderado" if k < 0.6 else "0,60–0,80 sustancial" if k < 0.8 else "≥ 0,80 casi perfecto")
    print(f"  lectura orientativa (Landis y Koch, 1977): {escala}")
    cats = [v for v in VEREDICTOS if any(v in p for p in pares)]
    print("\n  Matriz de confusión (filas = juez, columnas = humano):")
    print("  " + " " * 12 + "".join(f"{c[:10]:>11}" for c in cats))
    for vj in cats:
        fila = "".join(f"{sum(1 for j, h in pares if j == vj and h == vh):>11}" for vh in cats)
        print(f"  {vj:<12}{fila}")
    aluc_j = sum(1 for j, _ in pares if j in ("INCORRECTA", "MAL_FUNDADA"))
    aluc_h = sum(1 for _, h in pares if h in ("INCORRECTA", "MAL_FUNDADA"))
    print(f"\n  Alucinaciones según juez: {fmt_ic(aluc_j, len(pares))} · según humano: {fmt_ic(aluc_h, len(pares))}")
    return 0


# ─────────────────────────────────────────────────────────────────────────────
#  Subcomando: validar
# ─────────────────────────────────────────────────────────────────────────────

def cmd_validar(a: argparse.Namespace) -> int:
    items = leer_json(a.conjunto)
    errores = validar_conjunto(items)
    if errores:
        print(f"✗ {a.conjunto}: {len(errores)} problema(s)")
        for e in errores:
            print("  - " + e)
        return 1
    tot: dict[str, int] = {}
    for it in items:
        tot[it["categoria"]] = tot.get(it["categoria"], 0) + 1
    print(f"✓ {a.conjunto}: {len(items)} ítems válidos · sha256 {sha256_archivo(a.conjunto)[:16]}…")
    for k, v in tot.items():
        print(f"  {k:<15} {v}")
    return 0


# ─────────────────────────────────────────────────────────────────────────────
#  CLI
# ─────────────────────────────────────────────────────────────────────────────

def construir_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="benchmark_antialucinacion.py",
        description="Arnés de evaluación de alucinaciones para motores RAG por HTTP (Innova y Cree, MIT).",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="Documentación completa: README.md · Protocolo: https://innovaycree.com/empresas/benchmark/",
    )
    p.add_argument("--version", action="version", version=f"benchmark-ia-verificable {VERSION}")
    sub = p.add_subparsers(dest="cmd", required=True)

    v = sub.add_parser("validar", help="valida el esquema de un conjunto de evaluación")
    v.add_argument("conjunto")
    v.set_defaults(fn=cmd_validar)

    c = sub.add_parser("correr", help="ejecuta el conjunto contra el motor y evalúa")
    c.add_argument("--conjunto", required=True, help="ruta al conjunto de evaluación (JSON)")
    c.add_argument("--endpoint", help="URL del motor evaluado (POST JSON); o BENCH_ENDPOINT")
    c.add_argument("--token", help="token Bearer del motor; o BENCH_TOKEN")
    c.add_argument("--version-motor", required=True, help="etiqueta de la versión evaluada (p. ej. v2, 2026-07-10)")
    c.add_argument("--salida", default="resultados.json")
    c.add_argument("--campo-pregunta", default="q", help="clave del cuerpo JSON donde va la pregunta (por defecto: q)")
    c.add_argument("--ruta-respuesta", default="respuesta", help="ruta con puntos al texto de la respuesta")
    c.add_argument("--ruta-citas", default="citas", help="ruta con puntos a la lista de citas [{norma, articulo, verificada}]")
    c.add_argument("--ruta-confianza", default="confianza", help="ruta con puntos a la confianza declarada (ALTA|MEDIA|BAJA)")
    c.add_argument("--catalogo", help="JSON con [{norma, articulo}] existentes, para recalcular por código las citas «verificadas»")
    c.add_argument("--frases-abstencion", help="archivo de texto con una frase de abstención por línea (reemplaza las por defecto)")
    c.add_argument("--juez", choices=("ninguno", "http"), default="ninguno", help="juez independiente para la rúbrica")
    c.add_argument("--juez-url", help="base de la API del juez (…/v1); o JUEZ_BASE_URL")
    c.add_argument("--juez-clave", help="clave del juez; o JUEZ_API_KEY")
    c.add_argument("--juez-modelo", help="modelo del juez; o JUEZ_MODELO")
    c.add_argument("--concurrencia", type=int, default=2)
    c.add_argument("--timeout", type=int, default=180)
    c.add_argument("--reintentos", type=int, default=3)
    c.add_argument("--espera-reintento", type=float, default=4.0)
    c.add_argument("--max-respuesta", type=int, default=2000, help="caracteres de respuesta que se guardan")
    c.set_defaults(fn=cmd_correr)

    i = sub.add_parser("informe", help="métricas con intervalos de Wilson a partir de resultados.json")
    i.add_argument("resultados")
    i.add_argument("--markdown", help="escribe también un informe .md")
    i.add_argument("--csv-revision", help="exporta CSV para revisión humana de las respuestas juzgadas")
    i.set_defaults(fn=cmd_informe)

    m = sub.add_parser("comparar", help="McNemar exacto pareado entre dos corridas")
    m.add_argument("antes")
    m.add_argument("despues")
    m.set_defaults(fn=cmd_comparar)

    k = sub.add_parser("kappa", help="kappa de Cohen juez ↔ revisión humana")
    k.add_argument("resultados")
    k.add_argument("humanos", help="JSON [{id, veredicto_humano}] (o el CSV de --csv-revision convertido a JSON)")
    k.set_defaults(fn=cmd_kappa)
    return p


def main(argv: list[str] | None = None) -> int:
    p = construir_parser()
    a = p.parse_args(argv)
    return a.fn(a)


if __name__ == "__main__":
    sys.exit(main())
