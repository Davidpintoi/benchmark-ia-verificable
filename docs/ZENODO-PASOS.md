# Emitir el DOI en Zenodo (pasos para David) — 10 minutos

Zenodo (CERN) emite un DOI gratuito y permanente por cada *release* de GitHub. No hace falta subir nada a mano:
se activa la integración una vez y cada release nueva queda archivada con su DOI.

## Pasos

1. Entrar a <https://zenodo.org/> con la cuenta de GitHub `Davidpintoi` (botón «Log in» → «Log in with GitHub»).
   Si es la primera vez, Zenodo pedirá autorizar la aplicación en GitHub: aceptar.
2. Ir a <https://zenodo.org/account/settings/github/> . Aparece la lista de repositorios públicos de la cuenta.
   Si `benchmark-ia-verificable` no aparece, pulsar «Sync now».
3. **Encender el interruptor** del repositorio `Davidpintoi/benchmark-ia-verificable` (ON).
4. Zenodo solo archiva releases creadas **después** de encender el interruptor. La release v1.0.0 ya existe,
   así que hay que crear una nueva release para disparar el archivo. Dos opciones:
   - **Opción A (recomendada, limpia):** en GitHub → Releases → «Draft a new release» → tag `v1.0.1`,
     título «v1.0.1 — DOI», nota «Sin cambios de código; release para emitir el DOI en Zenodo.» → «Publish release».
     Después actualizamos `version` en `CITATION.cff` y `.zenodo.json` a 1.0.1 (yo lo hago).
   - **Opción B:** borrar la release y el tag `v1.0.0` en GitHub y volver a publicarlos (mismo tag). Funciona,
     pero deja el historial menos limpio.
5. Esperar 1-2 minutos y volver a <https://zenodo.org/account/settings/github/> : el repositorio mostrará el
   badge con el DOI. Zenodo emite dos DOI: el **DOI de la versión** (v1.0.1) y el **DOI «concepto»** que siempre
   apunta a la última versión. Para citar el arnés en general se usa el DOI concepto; para reproducir una corrida
   concreta, el de la versión.
6. Zenodo lee automáticamente `.zenodo.json` (título, autor, afiliación «Innova y Cree SpA», licencia MIT,
   palabras clave). Revisar en la página del registro que todo salió bien; si algo hay que corregir se edita
   desde la web de Zenodo sin tocar el repositorio.

## Dónde pegar el DOI (lo hago yo cuando David me lo pase)

| Lugar | Qué se cambia |
|---|---|
| `README.md` (repo) | Línea «DOI: en trámite» → badge `[![DOI](https://zenodo.org/badge/DOI/10.5281/zenodo.XXXXXXX.svg)](https://doi.org/10.5281/zenodo.XXXXXXX)` y la cita del §8 |
| `CITATION.cff` (repo) | Añadir `doi: 10.5281/zenodo.XXXXXXX` bajo `identifiers:` y en `preferred-citation` |
| Artículo del blog «Cómo medimos las alucinaciones de una IA en producción» | Referencia al arnés (añadir el DOI), el texto «DOI en trámite» de la sección «Cómo reproducirlo» y el historial de cambios del artículo (versión 1.1) |
| `innovaycree.com/empresas/benchmark/` | Enlace «Arnés reproducible (DOI)» junto al paper técnico |

## Por qué Zenodo y no solo GitHub

Un repositorio puede borrarse o renombrarse; un DOI no. Para un comprador regulado o un comité técnico, «reproducible»
significa que la versión exacta del arnés que produjo una cifra sigue disponible dentro de cinco años, con
metadatos de autoría verificables. Es la misma razón por la que las cifras del benchmark se publican congeladas
con su fecha.
