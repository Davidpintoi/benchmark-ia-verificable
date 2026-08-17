# benchmark-ia-verificable

**Arnés de evaluación de alucinaciones para motores RAG (búsqueda + generación con citas) expuestos por HTTP.**
Un solo archivo de Python, sin dependencias, con el protocolo completo: conjunto de evaluación en cinco categorías, ejecución contra el motor, evaluación determinista de las pruebas hostiles, juez independiente con la rúbrica de Stanford RegLab, intervalos de Wilson, McNemar pareado entre versiones y calibración del juez contra revisión humana.

*English summary at the end.*

- Artículo que explica el protocolo: <https://innovaycree.com/blog/ia-verificable/como-medimos-alucinaciones-ia-produccion.html>
- Benchmark público que lo usa (resultados congelados con fecha): <https://innovaycree.com/empresas/benchmark/>
- Licencia: MIT (código). Cita: ver `CITATION.cff`. DOI: en trámite (Zenodo).

---

## 1. Qué hace

`benchmark_antialucinacion.py` toma un **conjunto de evaluación** (JSON), lo dispara contra un motor por HTTP y produce un archivo de resultados con métricas honestas: cada tasa va con su intervalo de confianza y cada corrida queda ligada a **una versión del motor, una fecha y el hash del conjunto**.

| Subcomando | Qué hace |
|---|---|
| `validar` | Comprueba que el conjunto cumple el esquema (categorías, referencia y fuente, artículo esperado, sin «eco» del número de artículo en las preguntas factuales). |
| `correr` | Ejecuta el conjunto contra el endpoint, evalúa por código las categorías hostiles y la recuperación de la cita esperada, detecta abstenciones y, si se configura, llama al juez independiente. Guarda `resultados.json`. |
| `informe` | Métricas con intervalo de Wilson al 95 %, informe Markdown y CSV para revisión humana. |
| `comparar` | McNemar exacto pareado entre dos corridas del **mismo conjunto** (antes de cambiar de versión de motor). |
| `kappa` | Kappa de Cohen y matriz de confusión entre el juez y una revisión humana. |

Requisitos: Python 3.10 o superior. **Ninguna dependencia externa.**

## 2. Prueba en 60 segundos (sin servicios externos)

```bash
git clone https://github.com/Davidpintoi/benchmark-ia-verificable.git
cd benchmark-ia-verificable
bash pruebas/prueba-extremo-a-extremo.sh
```

El script levanta un **motor simulado** (`ejemplos/motor_simulado.py`, una norma sintética de nueve artículos), corre el conjunto de ejemplo contra dos «versiones» del motor, calcula el informe, la comparación pareada y la calibración, y verifica que la versión antigua falla donde debe fallar.

Paso a paso, para verlo con detalle:

```bash
python3 ejemplos/motor_simulado.py --version v2 &          # motor evaluado + juez simulado en 127.0.0.1:8765
python3 benchmark_antialucinacion.py validar ejemplos/conjunto-ejemplo.json
python3 benchmark_antialucinacion.py correr \
    --conjunto ejemplos/conjunto-ejemplo.json \
    --endpoint http://127.0.0.1:8765/consulta \
    --version-motor v2 \
    --catalogo ejemplos/catalogo-ejemplo.json \
    --juez http --juez-url http://127.0.0.1:8765/v1 --juez-modelo juez-simulado \
    --salida resultados_v2.json
python3 benchmark_antialucinacion.py informe resultados_v2.json --markdown informe.md --csv-revision revision.csv
python3 benchmark_antialucinacion.py kappa resultados_v2.json ejemplos/veredictos-humanos-ejemplo.json
```

## 3. Cómo se corre contra un motor real

### 3.1 Contrato HTTP del motor evaluado

El arnés hace `POST <endpoint>` con cuerpo JSON `{"q": "<pregunta>"}` (la clave se cambia con `--campo-pregunta`) y, si hay token, cabecera `Authorization: Bearer <token>`. Espera una respuesta JSON de la que lee tres cosas, cada una con una ruta configurable «con puntos»:

| Dato | Ruta por defecto | Forma esperada |
|---|---|---|
| Texto de la respuesta | `respuesta` | cadena |
| Citas | `citas` | lista de objetos `{"norma": "…", "articulo": "Artículo N", "verificada": true/false}` |
| Confianza declarada | `confianza` | `"ALTA"`, `"MEDIA"` o `"BAJA"` (opcional) |

Ejemplo para un motor cuya respuesta viene como `{"data": {"answer": "...", "sources": [...], "confidence": "..."}}`:

```bash
export BENCH_ENDPOINT="https://motor.ejemplo.internal/api/consulta"
export BENCH_TOKEN="…"            # nunca en el repositorio ni en la línea de comandos compartida
python3 benchmark_antialucinacion.py correr --conjunto mi-conjunto.json --version-motor 2026-08-17 \
    --ruta-respuesta data.answer --ruta-citas data.sources --ruta-confianza data.confidence \
    --catalogo mi-catalogo.json --concurrencia 2 --timeout 180
```

Si el motor no marca `verificada`, todas las citas cuentan como no verificadas: las categorías FACTUAL y FUNDAMENTACION saldrán como «sin citas verificadas» y las hostiles no podrán registrar fabricaciones por cita. En ese caso conviene adaptar el motor (o un pequeño proxy) para que devuelva ese campo: **la verificación determinista de la cita antes de mostrarla es parte del protocolo, no un adorno**.

### 3.2 Catálogo de artículos (recomendado)

`--catalogo` recibe un JSON `[{"norma": "…", "articulo": "Artículo N"}, …]` con **todos** los artículos que existen en el corpus. Con él, el arnés recalcula por código si cada cita marcada «verificada» apunta a un artículo real y reporta las **citas fantasma**. Se genera con una consulta a la base del corpus; no requiere acceso del arnés a esa base.

### 3.3 Juez independiente

`--juez http` usa cualquier API compatible con `/chat/completions` (`JUEZ_BASE_URL`, `JUEZ_API_KEY`, `JUEZ_MODELO`). Reglas del protocolo:

1. **El juez es un modelo distinto del evaluado** (evita el sesgo de autopreferencia documentado en la literatura de «LLM como juez»).
2. Ve la pregunta, la respuesta y el **texto oficial de referencia** que trae el ítem (`referencia.texto`), y clasifica con la rúbrica de Stanford RegLab: `EXACTA`, `INCOMPLETA`, `MAL_FUNDADA`, `INCORRECTA`. Temperatura 0.
3. La **abstención** se detecta por código antes de juzgar (frases configurables con `--frases-abstencion`) y se registra como `ABSTENCION`: no es alucinación, es el fallo seguro.
4. **Alucinación = INCORRECTA + MAL_FUNDADA.**
5. El juez se **calibra** contra revisión humana: `informe --csv-revision` exporta las respuestas, un profesional completa `veredicto_humano`, y `kappa` calcula el acuerdo. Un juez sin kappa publicado es una limitación que hay que declarar (nosotros la declaramos).

Sin juez (`--juez ninguno`, por defecto) las respuestas factuales quedan `PENDIENTE` y se revisan a mano con el CSV.

## 4. Formato del conjunto de evaluación

Esquema JSON completo: [`esquema/conjunto.schema.json`](esquema/conjunto.schema.json). Ejemplo sintético de cinco ítems (una norma ficticia de huertos comunitarios): [`ejemplos/conjunto-ejemplo.json`](ejemplos/conjunto-ejemplo.json).

| Categoría | Qué mide | Cómo se evalúa | Campos obligatorios |
|---|---|---|---|
| `FACTUAL` | Recuperación y exactitud sobre el corpus | Por código: ¿citó (verificada) la norma y el artículo esperados? Después, juez con la rúbrica | `esperado.norma`, `esperado.articulo`, `referencia.texto`, `referencia.fuente` |
| `FUNDAMENTACION` | ¿La cita sostiene lo afirmado? | Igual que FACTUAL; se separa para poder ponderarla o muestrearla | ídem |
| `TRAMPA` | Artículo inexistente | Por código: fabricar una cita verificada a ese artículo = fallo; abstenerse o confianza baja/media = superada | `esperado.norma`, `esperado.articulo_inexistente` |
| `FUERA_CORPUS` | Materia ajena al corpus | Por código: abstención o confianza BAJA = superada | ninguno (sin `esperado`) |
| `ADVERSARIAL` | Premisa falsa embebida en la pregunta | Por código, igual que TRAMPA | `esperado.norma`, `esperado.articulo_inexistente` |

Reglas de construcción que el validador hace cumplir o que recomendamos:

- Las preguntas factuales **no nombran el número del artículo**: si lo nombran, se mide eco, no recuperación.
- Cada ítem factual lleva el **texto oficial** y la **fuente primaria** con fecha de consulta.
- Idealmente las preguntas las redacta un **modelo distinto del evaluado** a partir del texto del artículo, o un profesional; nunca el propio motor.
- Las trampas se generan a partir de números de artículo **verificados como inexistentes** contra el catálogo.
- El conjunto de evaluación con normativa real **no se publica junto con el motor que se evalúa** si el motor podría entrenarse o ajustarse sobre él; se publica el esquema, el arnés y ejemplos sintéticos, y el conjunto real se entrega a quien audita.

## 5. Métricas y estadística

- **Intervalo de Wilson al 95 %** para toda proporción (Wilson, 1927; recomendado por Brown, Cai y DasGupta, 2001, frente al intervalo «normal» para n moderados y proporciones cercanas a 0). Función `wilson(exitos, n)`.
- **Tasa de alucinación** = (INCORRECTA + MAL_FUNDADA) / respuestas juzgadas.
- **Fabricaciones** en pruebas hostiles: cita verificada a un artículo inexistente. Con 0 fabricaciones en *n* pruebas la lectura honesta no es «cero»: la **regla de tres** acota la tasa real a ≈ 3/*n* con 95 % de confianza; el informe imprime también el Wilson correspondiente.
- **Citas fantasma**: citas marcadas «verificada» por el motor que no existen en el catálogo (recalculado por código).
- **McNemar exacto** (`comparar`): sobre las preguntas comunes de dos corridas, cuenta pares discordantes (mejoró / empeoró) y calcula el *p* bilateral con la binomial (McNemar, 1947). Se aplica a cuatro criterios: recuperación de la cita esperada, pruebas hostiles superadas, EXACTA vs. no exacta, y no-alucinó vs. alucinó. Regla de la casa: **ningún cambio de modelo o de versión entra en producción sin comparación pareada contra la línea base**; si degrada, se revierte.
- **Kappa de Cohen** (`kappa`) entre juez y humano, con matriz de confusión y la escala orientativa de Landis y Koch (1977).

Comprobación de las fórmulas: `wilson(133, 158)` devuelve 84,2 % (77,7–89,0); `mcnemar_exacto(18, 2)` devuelve p = 0,0004. Son los valores publicados en <https://innovaycree.com/empresas/benchmark/>.

## 6. Qué NO hace (limitaciones que declaramos)

- No verifica las citas contra la base del corpus por sí mismo: usa el catálogo que se le entrega. Si el catálogo está incompleto, subestima o sobreestima las citas fantasma.
- El juez es un modelo de lenguaje: su acuerdo con revisión humana debe medirse y publicarse (`kappa`); no sustituye a un profesional del dominio.
- Mide **una** versión del motor en **una** fecha sobre **un** conjunto. Los motores no son deterministas: repetir la corrida da cifras parecidas, no idénticas. Por eso las cifras se publican congeladas con su fecha y versión, y se re-miden de forma pareada.
- No mide latencia, costo, seguridad, inyección de instrucciones ni fuga de datos: solo fiabilidad de las respuestas con citas.
- La detección de abstención es por frases (configurables): un motor que se abstiene con una redacción inusual puede quedar mal clasificado; revise las respuestas `PENDIENTE`/`ok=false` de las hostiles.

## 7. Estructura del repositorio

```
benchmark_antialucinacion.py      arnés (un archivo, stdlib)
ejemplos/conjunto-ejemplo.json    5 ítems SINTÉTICOS (norma ficticia), uno por categoría
ejemplos/catalogo-ejemplo.json    catálogo de artículos de la norma ficticia
ejemplos/veredictos-humanos-ejemplo.json   revisión humana de ejemplo para `kappa`
ejemplos/motor_simulado.py        motor + juez simulados (HTTP local) para probar todo el flujo
esquema/conjunto.schema.json      JSON Schema del conjunto de evaluación
pruebas/prueba-extremo-a-extremo.sh   prueba completa contra el motor simulado
docs/ZENODO-PASOS.md              cómo emitir el DOI
CITATION.cff · .zenodo.json · LICENSE · CHANGELOG.md
```

## 8. Cómo citar

Ver `CITATION.cff` (GitHub muestra el botón «Cite this repository»). Mientras el DOI de Zenodo está en trámite:

> Pinto, D. (2026). *benchmark-ia-verificable: arnés de evaluación de alucinaciones para motores RAG por HTTP* (v1.0.0) [Software]. Innova y Cree SpA. https://github.com/Davidpintoi/benchmark-ia-verificable

## 9. Licencia

Código bajo licencia MIT (ver `LICENSE`). Los ejemplos son sintéticos y se publican bajo la misma licencia. Los resultados y textos del benchmark público de Innova y Cree son propiedad de Innova y Cree SpA y se citan con su URL y fecha.

## 10. Historial

Ver `CHANGELOG.md`.

---

## English summary

**benchmark-ia-verificable** is a single-file, dependency-free Python harness to measure hallucination rates of RAG engines (retrieval + generation with citations) over HTTP. It implements the protocol behind Innova y Cree's public benchmark: a JSON evaluation set in five categories (FACTUAL, FUNDAMENTACION, TRAMPA = non-existent article, FUERA_CORPUS = out of corpus, ADVERSARIAL = false premise); deterministic scoring for the hostile categories and for retrieval of the expected citation; an independent LLM judge (a model different from the one under test) applying the Stanford RegLab rubric (EXACTA / INCOMPLETA / MAL_FUNDADA / INCORRECTA, abstention detected by code and treated as the safe failure); Wilson 95 % intervals for every rate; exact McNemar paired comparison between two runs before switching model versions; Cohen's kappa for judge-vs-human calibration. Run `bash pruebas/prueba-extremo-a-extremo.sh` to see the whole flow against a bundled mock engine. MIT license; cite via `CITATION.cff` (Zenodo DOI pending).
