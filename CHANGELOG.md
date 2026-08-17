# Historial de cambios

Formato: [Keep a Changelog](https://keepachangelog.com/es-ES/1.1.0/). Versionado semántico.

## [1.0.0] — 2026-08-18

Primera versión pública. Consolida en un solo archivo (biblioteca estándar únicamente) el protocolo
usado en el benchmark público de Innova y Cree (medición del 10 de julio de 2026):

- Conjunto de evaluación en cinco categorías con esquema JSON y validador (`validar`).
- Ejecución contra cualquier motor por HTTP con rutas configurables a respuesta, citas y confianza (`correr`).
- Evaluación determinista de TRAMPA, FUERA_CORPUS y ADVERSARIAL y de la recuperación de la cita esperada.
- Juez independiente por API compatible con `/chat/completions` (rúbrica Stanford RegLab), abstención detectada por código.
- Catálogo de artículos para recalcular por código las citas «verificadas» (citas fantasma).
- Métricas con intervalo de Wilson al 95 %, regla de tres para «cero fallos», informe de texto y Markdown, CSV para revisión humana (`informe`).
- Comparación pareada McNemar exacto entre corridas (`comparar`).
- Kappa de Cohen juez–humano con matriz de confusión (`kappa`).
- Ejemplos sintéticos, motor simulado y prueba de punta a punta.

Retirado respecto de las versiones internas previas del arnés: acceso directo a bases de datos,
banco de preguntas embebido en el código, rutas y credenciales del entorno, nombres de proveedores
de modelos. Todo se parametriza por argumentos o variables de entorno.
