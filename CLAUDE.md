# CLAUDE.md — Facibot

Asistente virtual de Facilísimo (juegos de suerte y azar, Colombia): FastAPI +
Claude Haiku 4.5 en Bedrock, respuestas por SSE. **Lee `RESUMEN_SESION.md`
antes de tocar código**: tiene la arquitectura, las decisiones tomadas y los
bugs ya resueltos. El contrato con el front está en `CONTRATO_FRONT.md`.

Todo el proyecto (código, comentarios, docs, mensajes al usuario) está en
**español**. Responder al usuario en español.

## Correr

```bash
.venv\Scripts\activate
pip install -r requirements.txt
python run_dev.py        # NO `uvicorn --reload-include "*.md"` desde PowerShell
```

Banco de pruebas en `http://localhost:8000` (no es el widget real). Necesita
credenciales de AWS con acceso a Bedrock (Claude + Titan Embeddings).

## Reglas del proyecto

1. **Lo que se puede calcular en código no se le deja al modelo**: horas,
   fechas, día de la semana, estado abierta/cerrada, montos y formato de
   dinero. El modelo redacta y decide la intención, pero no hace cuentas.
2. **No inventar datos del negocio.** Precios, límites, premios y reglas
   salen de `app/knowledge/` o de los endpoints reales. Si algo no está
   confirmado, se deja anotado en `app/knowledge/_PENDIENTES.md`; no se
   supone.
3. **El servicio no guarda estado.** El historial, `flujo` y `usos_modelo`
   viajan con el front en cada petición. Nada de Redis ni sesiones de
   servidor.
4. **El orden importa en `/chat`** (`app/main.py`): validación → límite →
   flujo en curso → arrancar flujo → router (gratis) → modelo. Un cambio en
   el router o en los flujos se prueba **sobre HTTP** (`TestClient` o el
   banco de pruebas), no solo la función aislada (bug #14).
5. **Ante la duda, el router deja pasar al modelo**, y `categorias.py`
   clasifica como `otro`. Nunca se responde con un texto enlatado
   arriesgado.
6. **El modelo nunca redacta un resultado de lotería** (bug #21). Lo
   escribe `resultados.texto_para_usuario` con el dato de la fuente, por la
   vía directa (`resultados_directos.py`) o reemplazando el texto del modelo
   (`bedrock.stream_chat`). No relajar esto. Lo mismo con el histórico del
   último año (`tools/historico.py`): la recomendación de números y "¿ya
   cayó el 1238?" los redacta el código y siempre dicen que es azar.
7. **El asistente nunca compra ni ve datos privados.** No recibe el token de
   sesión, solo `autenticado`. Para el saldo o el historial, lleva al usuario
   a la pantalla correspondiente.

## Al cambiar cosas

- **Nueva `ACCION_*` en `router.py`** → agregarla también a `_POR_ACCION` en
  `app/categorias.py` (si no, la analítica la cuenta como `otro`) y
  documentarla en `CONTRATO_FRONT.md`.
- **Nuevo flujo guiado** → una receta más en `app/flujos/`, copiando la más
  parecida. Documentar su `formulario` en `CONTRATO_FRONT.md` § 7.4.
- **Patrones de intención en `router.py`** → volver a probar los casos que
  ya funcionaban, no solo el nuevo (bugs #15 y #17).
- **Etiquetas de opciones** → ninguna puede ser substring de otra
  (`elegir_de` empareja por substring, bug #20).
- **Nuevo documento en `app/knowledge/`** → probar a mano las preguntas de
  los temas vecinos: compiten por `TOP_K=4` y el retrieval se degrada sin
  avisar. Los archivos que empiezan con `_` nunca llegan al modelo.
- **Tests:** no hay suite automática, por decisión del proyecto. Se verifica
  a mano o con `TestClient`.

## Producción

- ECS Express Mode (cluster `default`, servicio `asistente-ia`, `us-east-1`).
  Se despliega con `scripts/desplegar.sh` desde Git Bash; `--estado` solo
  consulta, sin cambiar nada. GitHub Actions está bloqueado por facturación.
- ⚠️ **El conocimiento en producción se lee de S3**
  (`asistente-ia-conocimiento/knowledge/`), no de la imagen. Desplegar **no**
  aplica cambios de `app/knowledge/`: se suben con
  `scripts/desplegar.sh --conocimiento archivo.md`. S3 puede tener ediciones
  del panel admin que el repo no tiene, así que hay que revisar el diff
  antes de sobrescribir.
- Desplegar, subir conocimiento o hacer rollback toca producción:
  **confirmar siempre con el usuario antes**.
- `/analitica/*` y `/admin/*` exigen `X-Admin-Key`. Las preguntas se
  enmascaran antes de guardarse en DynamoDB.
