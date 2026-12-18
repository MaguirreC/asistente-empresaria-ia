# Resumen del proyecto — Facibot, Asistente Virtual Facilísimo

Este documento existe para arrancar una sesión nueva sin perder contexto. Léelo
completo antes de tocar código.

## Qué es esto

Microservicio de IA (FastAPI + Claude en AWS Bedrock) que responde preguntas
de soporte y guía la compra en la web de Facilísimo (juegos de suerte y azar
en Colombia, regulado por Coljuegos). Es un **proyecto separado** del backend
Spring (`apostar-backend-web`); lo consume el front vía HTTP/SSE.

**Estado: desplegado y funcionando en AWS**, con HTTPS y respondiendo en vivo
(ECS Express Mode; la URL está en `CONTRATO_FRONT.md`). La **base de
conocimiento está completa** para todos los productos que se venden hoy.

> ⚠️ **El flujo guiado de compra (sección 5b) ya cubre 7 productos** (Betplay
> fue el último) y todavía no lo consume ningún front real — solo está
> probado con `TestClient` y contra los endpoints reales del backend de
> ventas, en local. Antes de asumir qué hay en producción, mirarlo con
> `scripts/desplegar.sh --estado`.

El asistente se llama **Facibot**. La co-marca "Apostar" se eliminó de todo el
proyecto: es Facilísimo a secas.

Lo que queda es integración y operación: que el front implemente el flujo
guiado (incluidos `usos_modelo` y `sesion_id`), que el panel administrativo
consuma `/analitica/*` y `/admin/conocimiento`, y destrabar el despliegue
automático. Ver **"Lo que sigue"** más abajo.

> 🚧 **Hay un agente conversacional en desarrollo** (`/v2/chat`,
> `app/agente/`), que no está en producción. Ver **"El agente"** más
> abajo, antes de tocar las recetas de `app/flujos/`: el agente también
> las usa.

> **Para Claude Code:** las reglas cortas del proyecto están en `CLAUDE.md`.
> Este documento es el detalle: arquitectura, decisiones y bugs ya resueltos.

## Cómo correrlo

```bash
.venv\Scripts\activate
pip install -r requirements.txt
python run_dev.py                       # NO usar `uvicorn --reload-include "*.md"` directo:
                                          # PowerShell rompe el patrón "*.md" antes de
                                          # que llegue a uvicorn. run_dev.py lo evita
                                          # poniendo el patrón en código, no en el shell.
```

Abrir `http://localhost:8000` — hay una interfaz de pruebas integrada (no es
el widget real, ese lo construye el equipo de front).

**Requisitos en AWS (una sola vez):** enviar el "use case" de Anthropic en
Bedrock, habilitar **Claude Haiku 4.5** y **Titan Text Embeddings V2** en
*Model access*, y tener credenciales AWS en el entorno (`aws configure` o
variables `AWS_ACCESS_KEY_ID`/`AWS_SECRET_ACCESS_KEY` en `.env`).

## Arquitectura (de mayor a menor prioridad de lectura del costo)

**1. Router determinista (`app/router.py`)** — resuelve sin tocar el modelo:
saludos, pedidos de menú ("menú", "opciones", "volver"), las opciones del
menú numerado, "loterías de hoy", "acumulados" (genérico), y "cómo hago/juego
chance/astro" (con el guion de compra ya vetted, gratis, uno por módulo en
`_AYUDA_COMPRA`). Ante la duda, deja pasar al modelo — nunca inventa una
respuesta enlatada arriesgada.

Todos los productos con flujo guiado (`_INTENCION_AMPLIA`: chance, astro,
chance_millonario, doble_play, baloto, miloto, betplay) reconocen además
"hacer/hazme/hágame/necesito", porque así se pide en la calle ("hazme un
baloto"). Los otros cuatro (loteria, recargas, paquetes, recaudos) usan un set
más angosto porque su verbo natural no es "jugar/hacer" sino uno propio
("recargar", "pagar") — meterlos en `_INTENCION_AMPLIA` rompía "quiero
recargar mi celular" (ver bug #17). `chance` lleva además un lookahead
negativo para no robarle los mensajes a `chance_millonario`, que se evalúa
antes en el diccionario.

**1b. Menú de bienvenida (`GET /bienvenida`)** — al abrir el widget, el front
pide el saludo y las opciones numeradas (**11 para anónimo, 12 con sesión**
desde que se agregó "🏆 Jugar Betplay" — `CONTRATO_FRONT.md` § 3 todavía
dice 10/11); todas se responden gratis. El
usuario puede pulsar el botón o **escribir el número**. Un número suelto solo
cuenta como opción si el menú (o el submenú que corresponda) es lo último que
vio (si no, "1" podría ser la respuesta a otra pregunta). Para eso el menú
viaja en el historial, y `_para_el_modelo()` en `main.py` lo filtra antes de
mandarlo al modelo: no aporta nada, gastaría tokens y ensuciaría el retrieval.
El detalle de fuentes: `_RESPUESTAS_MENU` **duplica en resumen** lo que está
en `app/knowledge/*.md` — la tabla de qué documento alimenta cada opción está
en `app/knowledge/_PENDIENTES.md`. Si editas uno de esos documentos, revisa el
router.

**Submenús (`_SUBMENUS` en `router.py`)** — para no llenar el menú principal,
las opciones menos frecuentes viven en submenús aparte, cada uno con su propio
id (que es a la vez la acción que lo abre): **"📋 Otras consultas"**
(premios, problema con una compra, PQRS), **"🎰 Jugar acumulados"** (Chance
Millonario, Doble Play), **"🎱 Jugar Baloto o MiLoto"**, y **"💳 Recargas,
paquetes y recaudos"** (estos tres últimos sin flujo guiado, solo arrancan su
guion informativo directo — con `navegacion` incluido, porque a diferencia
del botón "¿Necesitas ayuda?" acá el usuario todavía no está en esa
pantalla). Mismo mecanismo en los cuatro — mismo evento `opciones`, mismo
criterio de "el número cuenta si es lo último que vio". `submenu_de(texto)`
es la función que dice a cuál submenú corresponde un texto, si a alguno;
agregar un submenú nuevo es una entrada más en `_SUBMENUS`, no lógica nueva.

**1c. Navegación (`app/router.py` → evento SSE `navegacion`)** — cuando la
consulta tiene una pantalla propia en la web, se le manda al front el atajo
para llevar al usuario. Son dos grupos: **gestión de cuenta** (`registro`,
`ingreso`, `pqrs`, `saldo`, `resultados`, `historial`, `perfil`) y **compra de
productos** (los 10 módulos del co-piloto, incluido `doble_play`).

Sale **conteste el router o conteste el modelo**. Se manda un identificador de
módulo, **no una URL**: las rutas las conoce el front.

Dos reglas que evitan sugerencias absurdas:
- **No se ofrece ir a donde el usuario ya está.** Si `contexto.modulo` es
  `chance` y pregunta por chance, no llega `navegacion`. Si estando en chance
  pregunta por baloto, sí.
- A un anónimo que pide algo suyo (saldo, historial, perfil) se lo manda a
  `ingreso`, que es el paso que realmente le falta.

Contrato completo en `CONTRATO_FRONT.md`.

**1d. Estado de sesión (`autenticado`)** — el front manda en cada petición si
el usuario ya inició sesión. Con eso el menú se adapta: a un anónimo se le
ofrece registrarse; a quien ya entró, ver su saldo y sus compras. **La
numeración cambia entre los dos menús**, por eso `autenticado` tiene que ir en
todos los `POST /chat` y no solo al abrir. Si un anónimo pide algo suyo, se lo
enruta a `ingreso` en vez de a la pantalla, que es el paso que le falta.

**2. RAG real por similitud (`app/embeddings.py`)** — NO se manda la base de
conocimiento completa en cada consulta. Se calcula un embedding por
documento (una vez, en memoria, con Titan) y por cada pregunta se eligen los
`TOP_K=4` documentos más relacionados. Es **búsqueda híbrida**: similitud
semántica + coincidencia literal de palabras clave (`PESO_LEXICO=0.6`) — la
semántica sola falla con jerga corta como "Pata" (se confunde con "pagos").
Si el embedding falla (red, credenciales), cae de vuelta a mandar TODA la
base como respaldo — nunca sacrifica exactitud por ahorrar.
**Qué texto se busca** (`_texto_para_retrieval` en `bedrock.py`): la pregunta
del usuario, y el turno anterior del asistente **solo si la pregunta es corta**
(≤6 palabras) y recortado a 200 caracteres. Ese recorte no es cosmético: el
puntaje léxico es la *fracción* de palabras de la consulta presentes en el
documento, así que pegarle una respuesta larga diluye las palabras del usuario
hasta volverlas invisibles (ver bug #8).

**3. System prompt chico y cacheado (`app/bedrock.py`)** — `_instrucciones_base()`
ya NO tiene el conocimiento (~1.000 tokens). El TTL del caché es de **1 hora**
(no el default de 5 min), para amortizar mejor con tráfico real espaciado.
**Ojo:** con este tamaño el caché de Haiku 4.5 casi nunca se activa (el
mínimo cacheable de ese modelo es 4.096 tokens) — es una consecuencia
aceptada de haber achicado el prompt, no un bug. El costo real por consulta
en logs reales: ~$0,004–0,006.

**4. Herramientas (`app/tools/`)** — datos que cambian solo, nunca van al
conocimiento estático:
- `loterias.py` — loterías/horarios vía `/chance/loterias` del backend
  (`https://pda1g4win0.execute-api.us-east-1.amazonaws.com/pro/api/v1/ventas-facilisimo`).
  El **estado de cada lotería (abierta/cerrada/minutos restantes) y el día de
  la semana se calculan en código**, nunca los infiere el modelo — hubo dos
  bugs reales por dejarle esos cálculos al modelo (ver abajo). Caché de 10 min,
  **ahora multi-fecha** (antes se limpiaba en cada consulta porque solo
  interesaba el día en curso; el flujo guiado deja elegir dentro de la semana).
  Cada ítem es un `NamedTuple` **`Loteria`** que además del nombre y la hora
  lleva `codigo`, `id_` y `nombre_corto` — los identificadores que el flujo
  guiado le devuelve al front. Tres vistas del mismo dato:
  `resumen_para_usuario()` (router, sin tokens), `loterias_del_dia()`
  (herramienta del modelo) y `loterias_para_fecha()` (flujo guiado; devuelve
  **`None` si no se pudo consultar**, que es distinto de `[]` = "ese día no
  juega ninguna").
- `acumulados.py` — Baloto/Revancha/Chance Millonario/Doble Play vía
  `resultados.facilisimo.co/acumulados/` (dominio público aparte del backend
  de ventas). Los montos se formatean en código, no los reescribe el modelo.
- `resultados.py` — números ganadores por lotería y fecha, vía
  `resultados.facilisimo.co/resultados/?fecha=dd-mm-yyyy`. **Toda la búsqueda
  es código**: retrocede día a día desde la fecha pedida hasta encontrar la
  lotería (tope 8 días). Una sola regla cubre los dos casos: las diarias
  aparecen hoy o ayer, y las tradicionales (semanales) al llegar a su día de
  sorteo. El emparejamiento de nombres tolera variantes ("bogotá" →
  "LOTERIA BOGOTA", "extra de colombia" → "EXTRA DE COLOM"). Si no aparece,
  dice que no lo encontró: **nunca se inventa un número ganador**.
  ⚠️ El endpoint **no responde 404 para una fecha sin resultados: deja la
  conexión colgada** hasta el timeout. Por eso el timeout es corto (8 s, contra
  los ~0,4 s que tarda una fecha con datos) y los fallos se cachean 5 minutos.

**5. Co-piloto informativo (`app/router.py` + `CONTRATO_FRONT.md`)** —
campo `contexto: {"modulo": "recaudo"}` que el front manda en
cada mensaje. Acción `ayuda_compra` da un saludo guiado gratis. **Siete
productos ya no pasan por aquí: tienen flujo guiado** (5b) — chance, astro,
chance_millonario, doble_play, baloto, miloto, betplay; esto aplica a los otros 4
(loteria, recargas, paquetes, recaudos). El guion **orienta sobre qué
decidir, no dónde hacer clic** — no conocemos la UI real del front, así que
no se inventan instrucciones de "toca aquí". Además, el backend también
puede **sugerirle al front** que muestre el botón de ayuda (evento SSE
`sugerencia_accion`), cuando hay `contexto.modulo` activo y la respuesta que
se acaba de dar no fue ya ese guion — para no ofrecerlo dos veces seguidas.

**5b. Flujo guiado de compra (`app/flujos/`)** — ⭐ **siete productos ya**:
Chance, Astro, Chance Millonario, Doble Play Regional, Baloto, MiLoto y
Betplay. En
vez de mandar al usuario a la pantalla y dejarlo solo, le arma la apuesta
desde el chat preguntando paso a paso, y al final le devuelve al front un
**formulario listo para rellenar** (distinto en forma para cada producto —
ver `CONTRATO_FRONT.md` § 7.4 a 7.4.3). El usuario revisa y confirma; el
backend **nunca compra nada**.

Piezas:
- `app/flujos/motor.py` — motor genérico: recorre pasos, valida, arma el
  payload. También trae los helpers que comparten varias recetas:
  `pide_aleatorio()`/`numero_aleatorio()` (detectar "dame uno al azar" y
  generarlo), y `paso_jornada()`/`paso_loteria()` (agrupar una lista larga de
  loterías por hora de cierre — nació en Chance, la reusan
  chance_millonario.py y doble_play.py).
- `app/flujos/chance.py`, `astro.py`, `chance_millonario.py`, `doble_play.py`,
  `baloto.py`, `miloto.py`, `betplay.py` — una "receta" por producto. Agregar uno nuevo es
  escribir otra receta, no código nuevo (salvo que necesite un patrón que
  ninguna otra usa todavía).
- `app/tools/loterias_acumulados.py` — loterías vigentes para Chance
  Millonario y Doble Play, vía `/chance-millonario/parametros` y
  `/doble-play/parametros` del backend de ventas. Endpoints propios,
  **sin fecha** (siempre traen las de HOY) y con `horaCierre` en formato 24h
  (a diferencia de `/chance/loterias`, que usa 12h AM/PM) — hace falta un
  parser aparte. Doble Play a veces no trae `nombre` (solo `nombreCorto`); no
  se inventa el nombre completo, se muestra el corto tal cual.
- `app/tools/numeros_aleatorios.py` — números "al azar" para Baloto y MiLoto,
  pedidos **al propio backend de ventas** (`/baloto/numeros-aleatorios`,
  `/miloto/numeros-aleatorios`), no generados por este servicio — así el
  número que arma el asistente es idéntico al que daría la pantalla real. Sin
  caché a propósito.

Decisiones que conviene no reabrir sin entender por qué:

- **El estado NO se guarda en el servidor.** Viaja al front en un evento
  `flujo` y vuelve en la siguiente petición, igual que el historial. Así el
  servicio sigue **sin estado**: nada de Redis ni sticky sessions, y da igual
  qué instancia de ECS atienda cada turno.
- **El paso pendiente no se guarda: se deduce** de los datos ya recogidos
  (`_siguiente_paso`). Si el paso viajara en el estado podría desincronizarse
  de los datos; siendo función pura, esa clase de bug no existe.
- **Cuesta cero tokens.** Solo se llama al modelo si el usuario pregunta algo
  en vez de contestar ("¿qué es un combinado?"): responde el modelo y después
  se repite la pregunta pendiente en el mismo turno. Si lo que escribió es
  simplemente inválido, se reintenta gratis.
- **El paso de jornada** (mañana/mediodía/tarde/noche) existe porque un día
  cualquiera trae **~25 loterías** y listarlas todas en un chat es un muro.
  Solo aparece si hay más de 8. Agrupa por **hora de cierre real, no por el
  nombre**: hay loterías sin jornada en el nombre (SAMAN, CRUZ ROJA) y otras
  que la contradicen (PAISITA NOCHE cierra 5:45 p.m.).
- **La lotería viaja como objeto**, no como nombre: `{codigo, id, nombre,
  nombreCorto}` tal como los da el backend. Mapear por nombre es frágil —
  llegan en mayúsculas y sin tildes normalizar. Se mandan los cuatro porque no
  sabemos cuál espera el endpoint de compra; **falta confirmarlo con el front**.
- **Exige sesión iniciada**, y se corta **antes de la primera pregunta**:
  hacerle recorrer seis pasos para toparse con un muro al final sería peor. Se
  ofrecen las dos puertas (`ingreso` y `registro`) emitiendo **`navegacion` dos
  veces** — no se inventó un evento nuevo, el front ya sabe pintar ese. El
  mensaje (`MENSAJE_REQUIERE_SESION`) es genérico ("tu compra"), no menciona
  "chance": aplica igual a los seis productos.
- Las modalidades de Chance **no son excluyentes**: la pantalla real permite
  apostar a varias a la vez, cada una con su valor. El mínimo de $600 es sobre
  la **suma** de la colilla, no sobre cada modalidad.
- **Astro respeta el horario real de cada sorteo**, calculado en código: Sol
  cierra 10 min antes de su sorteo (3:50 p.m., lunes a sábado, no juega
  domingo); Luna cierra 10 min antes del suyo (varía por día). Si ya cerraron
  los dos, el flujo se corta con `FlujoNoDisponible` en vez de dejar elegir
  algo que ya no se puede jugar. **Limitación aceptada:** no hay calendario de
  festivos colombianos en el proyecto, así que un festivo entre semana se
  trata como día normal — decidido no resolverlo por ahora.
- **Chance Millonario y Doble Play son la misma familia de juego**: 2
  loterías + 5 números de 4 cifras, valor fijo (no se pregunta). **Doble Play
  Local (3 cifras, Quindío) no se ofrece en Facilísimo actualmente** —
  decisión del negocio, no queda pendiente de construir.
- **Baloto y MiLoto dejan hasta 5 apuestas por tiquete**, cada una con sus
  propios números (y su propia superbalota en Baloto) — confirmado con el
  negocio para Baloto, que el documento de conocimiento no decía explícito
  (a diferencia de MiLoto). **Revancha no es por apuesta**: se pregunta una
  sola vez por todo el tiquete, $3.000 fijos sin importar cuántas apuestas
  haya — coincide con `/baloto/reglas`, donde el addon REVANCHA trae
  `"maxBoards": 1` a diferencia del juego principal (`"maxBoards": 5`). Lo
  que sí queda fuera del flujo (backend real lo soporta, guion informativo no
  lo promete): comprar para **varios sorteos seguidos** (`durations` en
  `/baloto/reglas`).
- **Betplay es el flujo más corto: un solo paso, el monto**, y el formulario
  es `{"producto": "betplay", "monto": N}`. Betplay es una cuenta externa,
  así que no hay números ni modalidades. **No se valida un mínimo ni un
  máximo** porque el negocio no los ha confirmado y no hay documento de
  Betplay en `knowledge/`. Si se confirma un rango, se agrega en
  `_interpretar_monto`. `CONTRATO_FRONT.md` todavía no documenta este
  formulario en § 7.4.
- Salidas de emergencia: `cancelar` corta, `atrás` deshace el último dato.

Eventos SSE nuevos: `opciones_flujo` (botones del paso), `flujo` (estado a
reenviar), `formulario` (el payload final). Campo nuevo en el request: `flujo`.
Todo documentado en **`CONTRATO_FRONT.md` § 7**.

**6. Contador de costo (`app/pricing.py` + evento SSE `usage`)** — estimado
con tarifas reales de Bedrock verificadas (Haiku 4.5: $1/$5 por millón;
Sonnet 5: $2/$10 promocional hasta 2026-08-31). Solo cuenta lo que
efectivamente tocó el modelo; el router no emite este evento (es gratis).

**7. Límite de mensajes (`app/session_limit.py`)** — **encendido**: corta a
las 30 **respuestas del modelo** por conversación (no 30 mensajes), para
frenar el uso como chat personal. Se mide sobre `request.usos_modelo`, un
contador que **el front trae de vuelta** (suma 1 por cada evento `usage`
recibido) — el backend no guarda estado, así que no puede saber por sí solo
cuáles de los mensajes pasados costaron tokens y cuáles salieron gratis del
router o de un flujo guiado (ver bug #18). Si el front no manda
`usos_modelo`, el límite **nunca se activa** (no es un error, es el
comportamiento por defecto más seguro dado que no se puede calcular solo). Se
puede apagar puntualmente con `LIMITE_MENSAJES_ACTIVO=false` en el `.env`
para depurar una conversación larga, pero en producción va encendido.

**8. Validación de `messages[-1]`** — la API ahora responde **400** si el
último mensaje del array no es `role: "user"`. Existe porque el router (y
prácticamente todo `main.py`) asume que `messages[-1].content` es lo que el
usuario acaba de pedir; si el front manda el historial sin haber agregado el
turno del usuario, ese último mensaje queda siendo el saludo o el menú del
propio asistente, y el router lo interpreta como si fuera la petición real
(ver bug #18 — así se originó una sugerencia de navegación completamente
absurda en producción).

**9. Log de cada turno (`main.py`, evento `finally` de `/chat`)** — un
`logger.info` con pregunta, respuesta, acción, módulo y destino de
navegación de cada turno, pensado para depurar en los logs del servidor
(CloudWatch en producción) sin tener que reproducir nada aparte. No depende
de que la analítica de DynamoDB (`app/analitica.py`) esté configurada. Los
health checks del ALB se filtran del log de acceso (`_SinHealthChecks`):
eran el 99,8% de las líneas. Los 4xx y 422 también se loguean, con el
detalle y, para el 422, el body crudo.

**10. Analítica (`app/analitica.py` + `app/categorias.py`)** — cada turno se
guarda en DynamoDB (tabla `asistente-ia-consultas`, partición por fecha,
TTL de 90 días) **después** del `done`, y nunca lanza excepciones: si falla,
el usuario no se entera. Antes de guardar se enmascaran correos y números de
6 cifras o más (cédulas, teléfonos, tarjetas); los de 3-5 cifras se dejan
porque son números de chance. No se guarda identidad: solo `sesion_id`, un
UUID anónimo que genera el front, para contar **usuarios únicos**
(autenticados y anónimos por separado).

`categorias.py` clasifica cada consulta en una **intención** (compra,
problema, información, cuenta, navegación, otro) y un **tema**. La
clasificación se hace **al leer** (`resumen()` y `exportar_csv()`), no al
guardar: así funciona sobre registros viejos y las reglas se pueden corregir
y volver a medir. Usa tres señales, de más a menos confiable: la `accion`
del botón, palabras clave del texto y los documentos que eligió el
retrieval. Ante la duda clasifica como `otro`, nunca adivina. **Si se agrega
una `ACCION_*` nueva en `router.py`, hay que agregarla a `_POR_ACCION`**:
si no, cae en `otro`.

Endpoints protegidos con `X-Admin-Key`: `/analitica/resumen` (agregados,
listas recortadas a 100) y `/analitica/exportar` (CSV completo, con BOM para
Excel y con las preguntas neutralizadas contra inyección de fórmulas). Las
fechas se agrupan en **UTC**: una consulta hecha después de las 7 p. m. hora
de Colombia cuenta para el día siguiente.

**11. Base de conocimiento en S3 + panel admin (`app/knowledge_loader.py`)**
— con `KNOWLEDGE_S3_BUCKET` configurado (en producción:
`asistente-ia-conocimiento`, prefijo `knowledge/`), los `.md` se leen de S3
una vez por proceso. Si S3 falla o el bucket está vacío, se usan los `.md`
de la imagen como respaldo. `/admin/conocimiento` permite listar, leer y
guardar documentos desde el panel. Guardar invalida la caché (documentos y
embeddings) **solo de la tarea que atendió el PUT**: con varias tareas, las
demás sirven la versión vieja hasta reiniciar (aceptado, ver
`DESPLIEGUE_AWS.md` § 5ter). El nombre se valida
(`[a-z0-9][a-z0-9-]{0,79}`) para que no pueda salirse del prefijo.

**Consecuencia práctica:** en producción, editar un `.md` del repo y
desplegar **no aplica el cambio**. Hay que subirlo con
`scripts/desplegar.sh --conocimiento archivo.md`, que primero muestra el
diff contra S3 (S3 puede tener ediciones del panel que el repo no tiene).

## El agente (`/v2/chat`) — en producción para todos desde el 17 dic 2026

**Por qué existe.** El negocio pidió (nov 2026) pasar de un bot de menús y
flujos a un **agente de ventas**: que entienda lo que la persona escribe como
le hablaría a un asesor, mantenga el contexto, consulte datos reales, arme las
compras y recomiende, con tono profesional, y que más adelante funcione
también en WhatsApp. Ahorrar tokens dejó de ser la prioridad; la regla de
"lo que se puede calcular va en código" sigue igual.

**Cómo convive con producción.** Mismo repo y mismo servicio, código aislado
en `app/agente/` y un endpoint aparte, `POST /v2/chat`, que responde `404`
salvo con `AGENTE_ACTIVO=true` (en local va en `.env`). `/chat`, el router y
los flujos no se tocaron, **con la excepción de las recetas compartidas**
(abajo). El contrato para el front está en **`CONTRATO_FRONT_AGENTE.md`** (el
documento que se le entrega al dev de front). En el banco de pruebas se
prueba con la casilla **"🤖 Agente (v2)"**.

### Cómo responde un turno (`app/agente/nucleo.py`)

1. **Tope de costo** por conversación (`AGENTE_COSTO_MAX_USD`, $0,50): al
   pasarlo se pide empezar una nueva.
2. **Resultados en código, sin modelo.** Si el mensaje pide un resultado o
   "¿gané?" y `resultados_directos.responder` lo entiende por completo, se
   responde de una (regla 6, `"modelo": "codigo"`, costo 0). Antes se
   descartan las preguntas que nombran "gano" o un sorteo sin pedir un
   resultado (`_NO_PIDE_RESULTADO`: cuánto se ganaría, a qué hora cierra,
   "armémelo"…), y un mensaje corto solo cuenta como seguimiento si lo
   último fue un resultado redactado en código.
3. **Elección de modelo** (`modelos.py`): Haiku 5.5 por defecto; Sonnet 5.5
   si hay señal de compra, reclamo, frustración o juego problemático, si la
   conversación es larga, o si Haiku llama `pedir_asesor_avanzado`. Una vez
   en Sonnet se queda `AGENTE_TURNOS_AVANZADO` (6) turnos (desde el 30 nov
   2026; antes Haiku 4.5 y Sonnet 5, ver "Costos reales").
4. **Bucle de herramientas** con el system prompt cacheado 1 hora
   (`prompt.py`: identidad + **toda** la base de conocimiento, sin RAG;
   unas 25-31 mil tokens) y un `contexto_del_turno` por mensaje (fecha,
   sesión, pantalla y el trato: **tú profesional**, sin jerga ni emojis;
   el negocio lo pidió el 26 nov 2026 en vez del "usted" inicial).
5. **Guardia de la regla 6:** si el turno es de resultados y el modelo da uno
   que no salió de `resultados_loteria`, se le pide consultar una vez; si
   consultó, el texto se reemplaza por el redactado en código.
6. **Cierre de compra:** el resumen (cifras, números, loterías, totales) lo
   escribe el código; el modelo solo pone la frase final.

### Herramientas del agente

| Herramienta | Qué hace |
|---|---|
| Las de `app/tools` | Loterías, acumulados, resultados (las mismas de `/chat`) |
| `horario_astro` | Estado de Astro Sol/Luna hoy, con las reglas de `flujos/astro.py` |
| `calcular_premio_chance` (`premios_chance.py`) | Premio por modalidad con `/chance/premio-config` (IVA 1,19, multiplicadores, retención 20 % sobre el umbral). Verificado contra el simulador de la pantalla. Con `objetivo`, recomienda la apuesta más probable que llega al premio pedido, sin sugerir apostar más |
| `calcular_premio_astro` (`premios_astro.py`) | Premio **bruto** del plan de `astro.md` (42.000×, 1.000×, 100×). No calcula neto: IVA/retención en Astro no están confirmados |
| `preparar_compra` (`compras.py`) | Arma la compra recorriendo **las mismas recetas de `app/flujos/`** sin hacer preguntas paso a paso: recibe todos los datos de una vez, resuelve "al azar", fecha por defecto hoy, jornadas, y dice qué falta o qué no es válido |
| (regla en `preparar_compra`) | **Chance sin modalidad dicha = Directo** (pedido por el negocio el 26 nov 2026): no se pregunta; Combinado, Pata o Uña solo si la persona lo dice. Si llegan `valor_*` sin `modalidades`, se deducen de ellos; en una corrección se respeta la modalidad ya confirmada. Solo en el agente: la receta compartida sigue preguntando |
| (regla en `preparar_compra`) | **Astro al azar = Astro automático** (27 nov 2026): "un astro al azar" (número al azar sin signo concreto, o `automatico="sí"`) arma el modo Automático de la pantalla: una apuesta, un sorteo (Sol o Luna), sin número ni signo; Astro los elige al vender (el front manda número `"0"` y el backend usa la venta automática). El `formulario` lleva `"automatico": true`. Solo en el agente (`datos["automatico"]` en `compras.py`): el prellenado actual del front de `/chat` no lo sabe mapear |
| (regla en `preparar_compra`) | **Lotería al azar por franja** (27 nov 2026): "una de la noche" llegaba como `"al azar"` y salió CULONA DIA. El agente manda `"al azar de la noche"` y `_loteria_al_azar` filtra: *noche* = diarias con NOCHE en el nombre (como la página de resultados; no Medellín/Risaralda aunque cierren 9:50 p.m.); *día/tarde/mañana* = sin NOCHE y por franja de cierre. Si no hay ninguna abierta de esa franja, no se elige otra |
| (contexto del turno) | **Hora y saludo** (27 nov 2026): "buenas noches" a media tarde se contestaba "buenas noches". `contexto_del_turno` lleva la fecha y hora de Colombia y el saludo correcto (`saludo_de_la_hora`: <12 días, <18 tardes, si no noches) |
| (30 nov 2026) | **Compra sin sesión**: `preparar_compra` ya no exige sesión; solo `ir_a_pagar` (`pago.preparar`), que manda al ingreso y al volver ("Ya inicié sesión…") abre el pago sin rearmar. **"Las principales" = tradicionales** (definido por el negocio): `compras._tradicionales_abiertas` le dice al agente cuáles están abiertas hoy (lista `_PRINCIPALES` de los resultados) y arma una por cada una. **PICK 3 solo 3 cifras** (confirmado; en la receta compartida `chance.es_pick_3`, aplica también a `/chat`). **Venta cruzada una vez por conversación**. **Botón sin repetición**: si el modelo escribe su respuesta y pide `ir_a_pantalla`, el turno termina ahí (sin segunda llamada) |
| `ir_a_pantalla` | Botón de navegación (mismos módulos que el router, más `doble_play`) |
| `ir_a_pagar` (`pago.py`) | Cuando la persona pide pagar: evento `pago` con el carrito completo y el total, para que el front llene su carrito real (`CartService`) y abra el modal de pago. Revisa los límites del carrito de la web (5 productos, $5.000.000). El agente nunca paga |
| `pedir_asesor_avanzado` | Solo en Haiku: pasa el turno a Sonnet |
| `historico_loteria` (`app/tools/historico.py`, 11 dic 2026) | Números ganadores del último año (`historicoResultados/`, ~9.800 sorteos de ~60 loterías; pide `fecha` pero la ignora; sin serie ni signo). **`recomendar`**: lo pidió el negocio. Para una lotería, o para las principales que juegan un día (el día de cada una se deduce del histórico), da el número armado con la cifra que más ha salido en cada posición (para un día, una línea por lotería; para una lotería, también las 3 terminaciones que más caen). Corto a propósito: la primera versión, con conteos, rangos de fechas y repetidos, era un muro de texto (prueba del 11 dic 2026). El modelo solo añade una pregunta corta para armar la apuesta. **`buscar_numero`**: si un número (2 a 4 cifras) cayó en el último año, dónde y cuándo, y sus 3 últimas cifras. El bloque lo redacta el código (`turno.historico`, va antes de la frase del modelo, como el resumen de compra) y siempre cierra con que es azar. La regla del prompt cambió: ya no "nunca recomiendes números", sino recomendar solo con esta herramienta, sin decir que un número es más probable. Con señales de juego problemático no recomienda. Las preguntas de histórico ("ha caído", "el que más cae", "recomiéndame") están en `_NO_PIDE_RESULTADO` para que el atajo de resultados no las tome |

**Costos reales del agente** (Cost Explorer, 20-29 nov 2026, la parte de
Sonnet 5: unos US$22). Escritura de caché de 1 h 47 %, lectura de caché 25 %,
entrada sin caché 17 %, salida 9 %. Cada llamada relee el system en caché
(unos 33 mil tokens: 66 % es la base de conocimiento), así que lo que pesa es
cuántas llamadas hay por turno y el precio de lectura de caché del modelo.
- La escritura de 1 h se dispara con tráfico esporádico (pruebas); con
  tráfico constante casi desaparece.
- Pasar turnos a Haiku 4.5 ahorra poco (su lectura de caché es la mitad de
  la de Sonnet 5) y cambiar de modelo a mitad de conversación obliga a
  escribir otro caché. Por eso no se tocó el escalamiento.
- **El historial también va en caché** (`nucleo._con_cache`, 5 minutos, solo
  el último mensaje): ahorra la entrada repetida en las vueltas de
  herramientas. Ahorro medido: pequeño (unos US$0,01 en una compra de 3
  turnos). Entre turnos no se reutiliza: la memoria guarda el texto sin el
  `contexto_del_turno` ni las herramientas.
- **La palanca grande es cambiar de modelo**: Haiku 5.5 ($0,10/$0,50) y Sonnet
  5.5 (mismo precio que Sonnet 5, lectura de caché a la mitad) están en
  Bedrock (`list_foundation_models`) pero la cuenta no ha aceptado su acuerdo
  (`agreementAvailability: NOT_AVAILABLE`, responden 404). Hay que aceptarlo
  en la consola de Bedrock y probarlos con conversaciones reales antes de
  cambiar `AGENTE_MODELO_RAPIDO` / `AGENTE_MODELO_AVANZADO`.
- **Hecho el 30 nov 2026:** el agente usa `us.anthropic.claude-haiku-5-5` y
  `us.anthropic.claude-sonnet-5-5` (perfiles `us.`, endpoint clásico de
  Bedrock, ver `nucleo._cliente`; el rol `asistente-ia-instance-role` ya los
  permite). En 16 turnos reales, comparado con Haiku 4.5 + Sonnet 5: misma
  calidad, 3,8 s vs 5,4 s por turno y unos US$0,011 vs US$0,019. Solo Haiku
  5.5 costaba US$0,0015, pero dudaba en voz alta al ofrecer otras loterías.

**Respuesta hablada** (`habla.py`, prototipo del 30 nov 2026): a quien
habla por nota de voz se le responde también en audio (evento `audio`, MP3
de Amazon Polly, motor generativo `AGENTE_VOZ_RESPUESTA_MOTOR` (el neural
sonó robótico), voz `AGENTE_VOZ_RESPUESTA_VOZ`, por defecto Lupe). Se lee solo la frase del agente, sin el resumen en viñetas, y los
números se convierten en código (regla 1): números de lotería de a dos
(1525 → "quince, veinticinco", 345 → "tres, cuarenta y cinco"), pesos, horas y fechas en palabras. Sin SSML, para que sirva con
cualquier voz. Las viñetas de la compra no se leen, pero las de resultados sí (bug: solo
leía "Resultado del domingo…"). Costo: US$30 por millón de caracteres
(~US$0,006 por respuesta). Corto a propósito: máximo ~450 caracteres, y en los
turnos de voz el agente responde en dos frases. El "¿gané?"
(`resultados.texto_comparacion`, compartido con `/chat`) quedó en una línea:
ganó o no, en qué modalidad y dónde cobrar; con serie, solo como billete. Si Polly falla, no llega `audio` y el texto sigue igual. El rol
de ECS necesita `polly:SynthesizeSpeech`.

**Números hablados** (`numeros_hablados.py`, 30 nov 2026): Transcribe a veces
entrega en palabras el número dicho de a dos ("el doce treinta y ocho") y el
"¿gané?" no comparaba. `voz.corregir` lo pasa a cifras ("el 1238"), solo
tras "el/al/tengo/número/jugué…" y nunca si sigue "pesos/mil".

**Notas de voz** (`voz.py`, `POST /v2/chat/voz`): el front manda un WAV PCM
16 bits mono (8-48 kHz, máx. 60 s) en base64; se transcribe con **Amazon
Transcribe Streaming** (`es-US`, paquete `amazon-transcribe`; sin S3, el
audio no se guarda), llega el evento `transcripcion` y sigue igual que un
mensaje escrito, con `por_voz` en el `contexto_del_turno` para que el
agente repita el número al armar. Probado con notas sintetizadas con
Polly: 6 s de audio en ~2 s, números ya en cifras ("al 4521"). Confunde
nombres propios: en una prueba real "chontico" salió "chico", "Cantico" y
"Chontico Díaz", y "el veinticinco doce" salió como fecha ("25/12"). Tres
capas: (1) vocabulario personalizado `facibot-loterias-es-us` (creado el 26
nov 2026 en us-east-1 con `scripts/vocabulario_voz.py`; si falta, se
transcribe sin él); (2) `voz.corregir` arregla deformaciones que no son
palabras (Chonico, Chontigo, Contico, Cantico, astrosol, double play) y los
guiones que pone el vocabulario; (3) las notas de voz van siempre a Sonnet,
con una nota sobre "chico" ≈ Chontico y números en pares escritos como
fecha. Ogg/Opus (WhatsApp) queda para esa fase. En ECS el rol necesita
`transcribe:StartStreamTranscription`.

**Venta cruzada** (`venta_cruzada.py`): al cerrar una compra se sugiere otro
producto, una sola vez por producto y por conversación (chance de 4 cifras →
Astro con el mismo número, o Chance Millonario; Súper Chance → Chance
Millonario; Astro → chance; Chance Millonario ↔ Doble Play; Baloto ↔ MiLoto),
con el acumulado real si lo hay. **No se ofrece nada** si en la conversación
hubo señales de juego problemático.

### Memoria y carrito (`memoria.py`)

La conversación vive en el servidor (WhatsApp no manda historial), con id
`web:<uuid>` (más adelante `wa:<teléfono>`), y expira a las 24 horas. Guarda
solo el texto de cada turno (últimos 40 al modelo), el costo, los turnos de
Sonnet que quedan, los datos confirmados de cada compra (para que una
corrección no vuelva a sortear lo que salió al azar), las ofertas ya hechas y
el **carrito** (todas las compras listas, por `producto:apuesta`; una
corrección reemplaza). Con `AGENTE_TABLA_CONVERSACIONES` vacío se usa un
archivo local, `.agente_conversaciones.json` (en `.gitignore`), para
sobrevivir a las recargas de `run_dev.py`; en ECS hace falta la tabla de
DynamoDB (**no creada todavía**).

### ⚠️ Cambios en recetas compartidas (afectan `/chat` al desplegar)

Se hicieron para el agente pero viven en código que también usa producción:

- `flujos/astro.py`: máximo 4 apuestas por compra y signo "Todos".
- `flujos/baloto.py`: la Revancha va **por apuesta** (`revancha`/`valor` en
  cada una); cambia el JSON del formulario (`CONTRATO_FRONT.md` § 7.4.3).
- `flujos/chance_millonario.py` y `doble_play.py`: no se repiten números, y
  el azar los evita. Doble Play Regional vale **$4.500**.
- `flujos/super_chance.py` (nuevo, producto 2072, valores $4.500/$5.500/
  $6.000): solo lo usa el agente.
- `tools/loterias.py`: acepta `codigo_producto` (caché por código y fecha).
- `tools/loterias_acumulados.py`: `DORN` = Dorado Noche.
- `tools/resultados.py` y `resultados_directos.py`: "¿gané?" en Astro
  compara también el signo.
- Conocimiento: `astro.md`, `otras-modalidades.md` y `chance-millonario.md`
  cambiaron; en producción se leen de S3 y hay que subirlos con
  `--conocimiento` (revisando el diff).

### Bugs del agente ya resueltos (no repetirlos)

- **Una segunda apuesta pisaba la primera** (todas con ref "1"): ahora cada
  compra tiene clave `producto:apuesta`.
- **El cierre solo mostraba la última compra** (Astro + chance → solo el
  chance): carrito de la conversación y evento `carrito`.
- **Preguntas paso a paso como la pantalla**: el prompt y `preparar_compra`
  piden todo lo que falta en una sola frase.
- **"No pude verificar ese resultado" en plena compra** (números y signos
  parecían resultados): el guardia solo actúa si el turno es de resultados.
- **El atajo de resultados contestaba cosas que no eran resultados**
  ("cuánto me gano si le meto 2 mil", "hasta qué hora", "armémelo con el
  4521"): `_NO_PIDE_RESULTADO` y seguimiento solo tras un resultado real.
- **La nota interna del guardia llegaba al usuario** ("Tiene razón, no debí
  dar ningún resultado…"): la nota pide no mencionarla.
- **Motivos inventados** ("Chontico Día ya cerró", "solo sorteos diarios")
  cuando una lotería no está en el listado de un juego: se dice solo "no está
  disponible para este juego", sin motivo.
- **Cifras inventadas**: premios de Astro multiplicados por el modelo y un
  premio de chance inventado en la venta cruzada; ahora todo sale de las
  calculadoras, y la venta cruzada prohíbe agregar cifras.
- **Revancha cobrada una vez para todo el tiquete** y **números re-sorteados
  al corregir**: Revancha por apuesta y reuso de los datos confirmados.
- **La conversación se perdía al recargar el servidor** en local: respaldo en
  archivo.
- **"Con chontico" quedaba en Chontico Día "porque es la única"**, cuando
  Chontico Noche también jugaba: en la franja de la noche "chontico"
  coincidía con dos (y Súper Chontico), la receta lo daba por ambiguo ahí y
  solo quedaba el del mediodía. Ahora `compras._coinciden` cuenta las
  coincidencias en todo el listado y, si hay varias, el agente pregunta
  "¿Chontico Día o Chontico Noche?". Con "Dorado" (Mañana/Tarde/Noche) la
  herramienta decía "no está disponible para este juego": también pregunta
  ahora. Y "la de Bogotá" se reintenta sin "la de" (solo en el agente: la
  receta compartida no se tocó).
- **"Un chance con cada una" tras listar las principales** se respondía
  "¿en qué loterías?": regla en el prompt para resolver referencias a lo
  que el agente acaba de nombrar ("cada una", "las dos primeras"). Y
  "hazme el 4521…" sin nombrar producto cuenta como señal de compra
  (Sonnet): Haiku había inventado la segunda lotería.
- **El navegador mostraba un banco de pruebas viejo**: `/` se sirve con
  `Cache-Control: no-store`.
- **La recomendación del histórico se repetía como un loop** (producción,
  17 dic 2026): "a 3 cifras", "ve los históricos" u "otro" devolvían el
  mismo bloque del 2999. `historico.recomendar` ahora recibe `cifras` (2, 3
  o 4) y `enfoque` (`frecuentes`, `repetidos`, `recientes`), y si el bloque
  ya está en lo que respondió el asistente (`_Turno.ya_dicho`) pasa al
  siguiente análisis. Solo se listan terminaciones que se repitieron: en
  una semanal (~37 sorteos) a 3 cifras casi ninguna se repite y el
  desempate dejaba los 3 últimos resultados como "los que más caen". El
  prompt pide seguir con la misma lotería y no "corregirse" por bloques que
  escribió el sistema (el agente decía que el 2999 "no salió de una
  consulta": en el historial no ve la herramienta).

### Costo medido

Entre $0,005 y $0,02 por mensaje con caché; el primer mensaje que atiende
cada modelo cuesta más por la escritura de caché (≈ $0,05 en Haiku y
≈ $0,13 en Sonnet). Se registra cada turno en el log (`TURNO_AGENTE`).

### Estado en producción (verificado el 11 dic 2026)

- **Corre `27299e2`**, desplegado el 11 dic 2026 a las 10:03 (rollback:
  `previo-20261211-1003`, que es `71cd9c8`; antes `previo-20261211-0939`
  = `ff96097`). Tarea ECS
  `default-asistente-ia:39` con `AGENTE_ACTIVO=true`,
  `AGENTE_TABLA_CONVERSACIONES=asistente-ia-agente-conversaciones`,
  `HISTORICO_TABLA=asistente-ia-historico-resultados` y
  `RESULTADOS_HISTORICO_URL` (proxy del backend). Modelos Haiku 5.5 y
  Sonnet 5.5, notas de voz (Transcribe), respuesta hablada (Polly, voz
  Lupe), números dichos de a dos (`80f2b5a`) y el histórico del último año
  (verificado en producción: "¿el 1238 ha caído?" lee la tabla).
- **Variables del servicio:** es ECS Express Mode. `desplegar.sh` no cambia
  variables; se cambian con `aws ecs update-express-gateway-service
  --cli-input-json` mandando el `primaryContainer` completo (todas las
  variables, no solo las nuevas), y eso crea otra revisión de la tarea.
- **Despliegue más rápido:** el canary de Express Mode quedó sin esperas
  (`canaryBakeTimeInMinutes` y `bakeTimeInMinutes` en 0, 11 dic 2026); antes
  sumaban ~7,5 min fijos por despliegue. ROLLING no lo permite Express Mode.
  Detalle en `DESPLIEGUE_AWS.md` § 6.
- **Login y pago:** armar compras no pide sesión; pagar sí. Sin sesión, el
  agente dice que las compras quedan listas, muestra el botón de iniciar
  sesión y vuelve a llamar `ir_a_pagar` cuando la persona regresa. No cambió
  nada desde el 30 nov.

### Lo que falta

1. **El front ya usa el agente para todos** desde el 17 dic 2026
   (`facilisimo-frontend-ventas`, commit `65cdc56`: `chatbotAgente: true` en
   `environment.prod.ts`; `?agente=0` vuelve a `/chat` en esa pestaña).
   Verificado en www.facilisimo.co. Pendiente en el front: **no maneja el
   evento `audio`** (la respuesta hablada no suena; las notas de voz de
   entrada sí funcionan). Si se agrega, el CSP de `src/index.html` ya permite
   `media-src blob:`.
2. **`CORS_ORIGINS=*` en la tarea de producción** (se abrió para las
   pruebas). Volver a `www.facilisimo.co` y `administrativo.facilisimo.co`
   cuando terminen.
3. **Histórico de resultados** (en producción desde el 11 dic 2026):
   - La API de resultados **bloquea por IP**: desde la Lambda la conexión
     directa se queda colgada. Va por el proxy del backend de ventas,
     `GET /resultados/historico` (agregado el 11 dic en
     `facilisimo-backend-ventas`, mismo patrón que `/resultados/sorteos`,
     lectura de 30 s). Desplegado el 11 dic (commit `0087b17`).
   - Creado en AWS: tabla `asistente-ia-historico-resultados` (clave
     `loteria`), Lambda `asistente-ia-actualizar-historico` (el script,
     rol `asistente-ia-historico-lambda-role`, `RESULTADOS_HISTORICO_URL` =
     el proxy) y EventBridge Scheduler `asistente-ia-actualizar-historico`
     (`cron(0 3 * * ? *)`, `America/Bogota`, rol
     `asistente-ia-historico-scheduler-role`). Primera carga el 11 dic a
     las 9:27: 63 loterías, 9.766 sorteos. A mano:
     `aws lambda invoke --function-name asistente-ia-actualizar-historico salida.json`.
   - En el servicio: `HISTORICO_TABLA`, `RESULTADOS_HISTORICO_URL` y la
     política `asistente-ia-historico` (`dynamodb:Scan` sobre la tabla) en
     `asistente-ia-instance-role`. Sin la tabla, el servicio consultaría la
     URL una vez al día por proceso (unos 4 s).
4. Activar `AGENTE_ANALITICA` si se quiere en el panel. Vocabulario
   personalizado de Transcribe, opcional.
5. **WhatsApp**: bloqueado por Meta (ver "WhatsApp: caso con Meta" abajo).
   **Conector hecho (17 dic 2026, rama `feature/whatsapp-builderbot`)**:
   `whatsapp/` (BuilderBot + proveedor de Meta, Node) llama a
   `POST /v2/whatsapp/mensaje` (JSON, conversación `wa:<teléfono>`, exige
   `X-Conector-Key` = `WHATSAPP_CONECTOR_KEY`; sin ella, 503). Notas de voz
   Ogg/Opus de entrada (Transcribe directo, `voz._revisar_ogg`) y de salida
   (Polly `ogg_opus`, solo 48 kHz). El agente sabe que está en WhatsApp
   (`contexto_del_turno(canal="wa")`): sin botones ni pago. Los botones
   (`navegacion`) salen como enlaces. Transcribe también entrega el número
   de a dos como hora ("al 12:38"): `numeros_hablados._COMO_HORA` lo pasa a
   "al 1238". Probado en local con proveedor simulado (`whatsapp/prueba.js`);
   **falta probarlo con un token real de Meta**, desplegarlo y definir cómo
   se paga (la compra armada en WhatsApp no pasa al carrito de la web).
   Detalle en `whatsapp/README.md`.
6. Pendientes de negocio en `_PENDIENTES.md`: premio de Astro con "Todos",
   si a Astro se le aplica IVA/retención, Pick 4 con 3 cifras, verificar
   Combinado 3 cifras en el simulador (debería dar $69.748 con $1.000).

### WhatsApp: caso con Meta (bloqueado desde oct 2026)

**El bloqueo.** Ninguna cuenta de WhatsApp de Facilísimo puede enviar
mensajes: la categoría del negocio es "Apuestas y juegos online" y falta el
permiso de Meta. La API devuelve el error **130497**. **No es culpa de AWS**:
se creó una WABA directa, sin socio, y tiene el mismo bloqueo. El permiso se
evalúa a nivel de **portafolio**. Según Meta, la página de Facebook
"Facilísimo" con restricción de edad 18+ frena la aprobación automática.
**No cambiar la categoría para esquivarlo**: arriesga que deshabiliten todo
el portafolio.

**Datos.**
- Portafolio comercial Facilísimo, ID `263287151563471` (verificado).
  Razón social Red de Servicios del Quindío S.A., NIT 890.002.142-6.
- WABA con AWS (End User Messaging Social): Facilísimo-web
  `1066579633093017`, número +57 322 3853931 (phone id 1370535079467214),
  calidad alta. Divisa INR y zona America/Atikokan, que no se pueden cambiar
  y según Meta no afectan. En Meta aparece como Read-Only porque la administra
  AWS.
- WABA directa (creada el 2 dic 2026 desde la app de Meta "Facibot"):
  `2227324817850382`, número +57 301 9804770. Sin método de pago, a
  propósito. La WABA de prueba de Meta (`2979994249050386`, +1 555 631 8131)
  sí envió el "Hello World", pero no tiene categoría de negocio y no prueba
  nada.
- Licencia: contrato de concesión N.° 01 de 2023 con la **Lotería del
  Quindío** (no Coljuegos), vigente hasta el 1 feb 2029. Los PDF del
  certificado y de Cámara de Comercio están en Descargas del PC de
  desarrollo1.

**Canales ya intentados (todos remiten a otro):**
- Solicitud de autorización a nivel de portafolio: 8 oct y 30 nov 2026,
  sigue en "Recibido".
- Meta Support Pro, caso `2767133237078499`: no tienen acceso a WhatsApp
  Business, lo cerraron.
- Formulario de WhatsApp, ticket `2266835360549042`, y correo
  `smb_web@support.whatsapp.com`, ticket `1040155749133971` (respuesta
  automática): remiten a Meta.
- Meta para empresas, caso `1327887489463598`: remite a WhatsApp.
- AWS Support: caso enviado hace meses, sin respuesta.
- **Direct Support, ticket `28290120177355226`** (business.facebook.com/direct-support):
  **el único abierto con revisión manual**. Un ticket nuevo sobre la WABA
  directa se cerró el 2 dic y se unificó en este. Las respuestas llegan a
  digitalfacilisimo@gmail.com (suscriptor).

**Siguiente paso:** responder solo en el ticket de Direct Support y buscar un
contacto humano en Meta (representante de publicidad vía Marketing Digital).
No abrir casos nuevos: los cierran remitiendo al viejo.

## Bugs reales encontrados y corregidos (para no repetirlos)

1. **Comparación de horas la hacía el modelo** → decía "no alcanzas" cuando sí
   alcanzaba. Arreglo: el estado (abierta/cerrada + minutos) se calcula en
   `loterias.py`, el modelo solo lo repite.
2. **Día de la semana lo calculaba el modelo** → dijo "martes" para un 29 de
   julio que era miércoles (verificado con fuentes externas). Arreglo:
   `_dia_semana()` en código con `datetime.weekday()`.
3. **Mensaje duplicado** → el modelo a veces escribe la respuesta completa
   ANTES de llamar a una herramienta, y la repite después de confirmarla.
   Primer arreglo: bufferear cada vuelta y mostrar solo la final. Funcionaba,
   pero **mató el streaming** (ver bug #12); hoy se resuelve emitiendo el texto
   en vivo y avisando con un evento `descartar` cuando la vuelta era intermedia.
4. **`"*.md"` no se expandía en `--reload-include` en PowerShell** (ni con
   `uvicorn` ni con `python -m uvicorn`) → se creó `run_dev.py`.
5. **Retrieval semántico eligió documentos equivocados** para "cuánto paga la
   pata" (confundió "paga" con "pagos"). Arreglo: búsqueda híbrida
   (semántica + léxica).
6. **El refuerzo léxico casi cayó en la misma trampa**: "qué es el chance"
   trajo `astro.md` primero, porque ese documento menciona "chance" 7 veces
   (al explicar que Astro NO se compara con el chance) — más que
   `chance-tradicional.md`, que solo lo menciona 2 veces. Arreglo: el
   refuerzo léxico ahora pesa mucho más si la palabra aparece en el
   **título** del documento que si solo aparece en el cuerpo
   (`PESO_LEXICO_TITULO=0.8` vs `PESO_LEXICO_CUERPO=0.4`).
7. **`astro.md` describía mal el mecanismo del juego**: decía que jugar solo
   3 o 2 cifras era una modalidad aparte (como Uña/Pata en el chance). El
   negocio corrigió: **siempre se juega un número de 4 cifras**; los premios
   de 3/2 cifras son por coincidencia PARCIAL de ese mismo número, no
   productos distintos. Corregido, y quedó pendiente en `_PENDIENTES.md` si
   al acertar las 4 cifras se paga solo el premio mayor o los tres se
   acumulan (resuelto después: **son excluyentes**, se paga solo el mayor).
8. **El contexto de la conversación ahogaba la pregunta en el retrieval.**
   "las principales", como seguimiento, perdía `calendario-loterias-…` y el
   asistente contestaba "no tengo esa información" — pero la misma pregunta
   completa sí funcionaba. Causa: se le pegaba la respuesta anterior ENTERA al
   texto de búsqueda, y como el puntaje léxico es la *fracción* de palabras
   encontradas, la palabra del usuario quedaba en 1 de ~40. Arreglo doble:
   (a) el turno anterior solo se arrastra si la pregunta es corta, y recortado;
   (b) el título del documento pasó a incluir "principales", que es la palabra
   que usa la gente (el título pesa 0,8 contra 0,4 del cuerpo).
9. **El modelo inventó horarios y día de la semana** aunque existía la
   herramienta: dijo "hoy es viernes… cierran a las 9:50 PM" **sin llamarla**,
   porque el calendario semanal de la base de conocimiento le parecía
   suficiente. Es el mismo fallo que #1 y #2, pero por omisión de la
   herramienta. Arreglo: sección explícita en el system prompt con los tres
   datos que NO puede dar de memoria (día/horarios, número ganador, acumulado)
   y de qué herramienta sale cada uno.
10. **El modelo se inventaba el menú.** Ante un "menú" suelto (que el router no
    reconocía) devolvía un menú propio, con opciones que **no existen** — entre
    ellas "retiros", que la plataforma no ofrece. Arreglo: el router reconoce
    los pedidos de menú, y el system prompt prohíbe inventar menús.
12. **La respuesta no se transmitía en vivo: llegaba entera al final.** El
    arreglo del bug #3 hacía `"".join(stream.text_stream)`, que consume el
    stream completo antes de emitir nada. Medido en producción: **15–20
    segundos de pantalla en blanco** y después todo de golpe. El docstring
    incluso afirmaba que las respuestas sin herramienta "conservan el
    streaming", y no era cierto. Arreglo: emitir cada fragmento apenas llega
    y, si la vuelta resulta ser de herramienta, mandar `descartar` +
    `progreso`. Verificado: pasó de 1 evento a **600 repartidos en 14,7 s**.
    Lección: al arreglar un bug, medir lo que el arreglo se lleva puesto.

13. **`bedrock-mantle` es un espacio de nombres de IAM distinto de `bedrock`.**
    El SDK `AnthropicBedrockMantle` no llama a `bedrock:InvokeModel` sino a
    `bedrock-mantle:CreateInference` sobre
    `arn:aws:bedrock-mantle:<region>:<cuenta>:project/default`. Con un rol de
    permisos mínimos da 403 aunque la política tenga `bedrock:*` completo. En
    local no se nota, porque las credenciales de usuario suelen ser amplias.
    Titan (embeddings) sí usa `bedrock:InvokeModel` normal, así que hacen falta
    **los dos** permisos.

11. **Confundió "medios de pago" con "productos".** De "los medios de pago no
    se combinan" dedujo que no se podían comprar dos productos en una misma
    transacción, y mandaba al usuario a hacer dos compras. Arreglo: se explicitó
    en `pagos-y-transacciones.md` que **varios productos sí van en un mismo
    carrito**, con una advertencia sobre esa confusión.

14. **El menú se robaba las respuestas del flujo guiado.** Estando en el paso
    "elige la fecha", el usuario contesta `1` y recibía… "ver mi saldo":
    `accion_de_menu()` interpretaba el número como opción del menú antes de que
    el flujo lo viera. Arreglo: con `request.flujo` presente **no se interpreta
    como menú** — el flujo manda. Lección: **solo apareció con la prueba
    end-to-end sobre HTTP**; probando el motor aislado el bug no existe, porque
    vive en el orden de precedencia de `/chat`, no en el motor.

15. **`chance` le robaba los mensajes a `chance_millonario`.** Al ensanchar los
    patrones de chance para aceptar "hacer/necesito/hazme", "quiero hacer un
    chance millonario" empezó a caer en el guion de chance a secas —
    `chance_millonario` se evalúa antes, pero solo reconoce los verbos de
    `_INTENCION`, que no incluye esos. Arreglo: lookahead negativo
    `(?!\s+millonario)` en los patrones de chance.

16. **Asumí que un endpoint no funcionaba sin haberlo probado.** Dije que no
    había red hacia `/chance/loterias` y mockeé las pruebas; el usuario insistió
    y el endpoint respondía perfecto. Peor: al probarlo de verdad apareció un
    problema de diseño que el mock tapaba (**25 loterías en una sola lista**),
    que motivó el paso de jornada. Lección: **probar antes de afirmar que algo
    no se puede probar** — el mock no solo era innecesario, escondía el bug.

17. **Al ampliar los verbos de intención para más productos, rompí "quiero
    recargar mi celular" y "quiero pagar una factura".** Reusé
    `_INTENCION_AMPLIA` (que exige "quiero **jugar/hacer**") también para
    `recargas` y `recaudos`, cuyo verbo natural es el propio dominio
    ("recargar", "pagar"), no "hacer". Se detectó probando explícitamente los
    casos que ya funcionaban antes del cambio. Arreglo: esos dos productos
    quedaron con su propio set de palabras sueltas (`quiero|como|necesito|
    hacer|hazme|hagame|ayuda(me)?`), no el fragmento compartido. **Lección:**
    al generalizar un helper reusado en varios sitios, probar TODOS los casos
    que ya pasaban antes, no solo el caso nuevo que motivó el cambio.

18. **El backend confiaba ciegamente en que `messages[-1]` era del usuario.**
    Un front real mandó el historial sin haber agregado el turno del usuario
    (quedó `messages` con el saludo del propio asistente como último
    elemento). El router usó ese texto como si fuera lo que pidió el usuario
    — y como el menú menciona literalmente "Cómo recargo saldo", el patrón de
    navegación a `saldo` hizo match, y "Ver acumulados" terminó sugiriendo ir
    a `saldo` sin relación con lo pedido. Arreglo: `POST /chat` ahora responde
    **400** si `messages[-1].role != "user"`, con un mensaje que apunta a
    `CONTRATO_FRONT.md` § 4. De paso se agregó un log de cada turno
    (pregunta/respuesta/acción/módulo/destino) para depurar esta clase de
    casos sin tener que reproducirlos. **Lección:** cuando un dato del
    request alimenta TODO el router sin volver a validarse, blindarlo en el
    borde de la API es más barato que perseguir cada síntoma downstream.

19. **El system prompt listaba "el acumulado" como dato obligatorio de
    herramienta, pero la frase que dispara la regla se le olvidó mencionar.**
    Decía "si vas a decir 'hoy', un día de la semana, una hora de cierre o un
    número ganador, llama primero a la herramienta" — sin nombrar el
    acumulado, aunque el ítem 3 de la lista de arriba sí lo incluía. El
    modelo, al preguntarle "¿cuánto paga Chance Millonario?", explicaba el
    mecanismo paramutual (correcto) pero no consultaba el monto vigente, y
    terminaba ofreciéndolo como algo aparte que el usuario tenía que pedir.
    Arreglo: se agregó el acumulado a la frase disparadora, y una regla
    explícita de que para juegos paramutuales (Baloto, Revancha, Chance
    Millonario, Doble Play) "¿cuánto paga/gana X?" **es** una pregunta por el
    acumulado, no una pregunta conceptual. Verificado contra el modelo real
    en los tres productos.

20. **La etiqueta "Los dos — Sol y Luna" del paso de sorteo de Astro
    contenía la palabra "luna"**, así que escribir "luna" quedaba ambiguo
    entre esa opción y "Astro Luna" — `elegir_de()` encontraba dos
    coincidencias por substring y, correctamente, se negaba a adivinar. El
    flujo quedaba trabado repitiendo la pregunta. Arreglo: renombrada a "Los
    dos sorteos", sin repetir los nombres individuales. **Lección:** al
    escribir etiquetas de opciones que se resuelven por coincidencia de
    substring (`elegir_de`), revisar que ninguna sea substring de otra ni
    comparta palabras completas con las demás.

21. **El modelo inventó seis números ganadores seguidos (producción,
    06/10/2026).** Preguntaron por Boyacá en turnos de seguimiento ("y el
    sábado?", "el sábado pasado", "de octubre el 3") y en ninguno llamó a
    `resultados_loteria` (`stop=end_turn` en el log): copió el formato de la
    respuesta anterior y puso número, serie y fecha a su antojo, incluso
    "sábado 30/09/2026", que era miércoles. Para el 03/10 dijo 5043 serie
    019; el real era **7394 serie 060**. El system prompt ya lo prohibía con
    mayúsculas: no alcanzó. Un primer arreglo (verificar que cada número de
    la respuesta apareciera en la salida de la herramienta) tampoco bastaba:
    en pruebas el modelo trajo un número real... de Tolima, cuando se
    hablaba de Boyacá. **Arreglo final: el modelo ya no redacta resultados.**
    - `app/resultados_directos.py` responde en código la mayoría de las
      preguntas: reconoce la lotería por palabra clave (`_LOTERIAS`), o la
      toma de la respuesta anterior en un seguimiento ("y el sábado?"), e
      interpreta la fecha con el parser de la herramienta. Cero tokens.
    - Si el código no está seguro (lotería fuera de la tabla, fecha ambigua
      como "el otro sábado"), va al modelo, que solo decide QUÉ consultar: si
      su respuesta da un resultado, se descarta y se entrega la redacción en
      código de su última consulta a `resultados_loteria`. Si dio un resultado
      sin consultar, se repite con `tool_choice` obligatorio; si ni así,
      "no pude verificar ese resultado".
    - La redacción es una sola, `resultados.texto_para_usuario`: lotería con
      el nombre oficial de la fuente, fecha con el día de la semana calculado,
      número y serie tal cual. Si ese día no hubo sorteo, lo dice y da el
      anterior; si la fecha no ha llegado, lo dice.
    - Los turnos de resultados no se transmiten en vivo, para que nunca se
      alcance a ver el texto del modelo antes de reemplazarlo.
    Verificado comparando cada respuesta contra la API de resultados
    consultada aparte: 0 diferencias en ~40 preguntas (directas, seguimientos,
    fechas con barra, futuras, días sin sorteo, y por el camino del modelo).
    **Lección:** para datos que pueden hacer daño (premios), ni una
    instrucción al modelo ni verificar su texto son garantía: la garantía es
    que el texto lo escriba el código. **Si la fuente agrega una lotería
    nueva**, agregarla a `_LOTERIAS` para que se responda directo (mientras
    tanto va por el modelo, igual de segura pero con costo).

22. **"Las principales de la última semana" devolvía los sorteos diarios
    de ayer (07/10/2026, horas después del arreglo #21).** El código no
    sabía qué son "las principales", así que la pregunta iba al modelo, que
    consultó bien los 7 días... pero el respaldo de #21 mostraba solo la
    ÚLTIMA consulta. Arreglo: (a) el respaldo muestra todas las consultas
    del turno; (b) `resultados_directos` entiende "principales /
    tradicionales" (las 15 del calendario): sin fecha o "de la semana", el
    último sorteo de cada una con SU fecha en la línea
    (`texto_varias_para_usuario`); con un día, las que jugaron ese día; y un
    seguimiento de esa lista ("y las de ayer?", "las de la semana, no ayer")
    sigue siendo sobre las principales. "Resultados de la semana" sin decir
    de cuáles da las principales y ofrece buscar un diario (son ~200
    sorteos). (c) Tolerancia a errores de escritura en el nombre ("qindio",
    "medelin", "noceh"), con un margen estricto. **Dato raro de la fuente:**
    Extra de Colombia aparece un miércoles (30/09), aunque el calendario de
    `knowledge/` dice sábado — revisar con el negocio.
    **Mismo día, segundo caso:** "y de chontico de la última semana" iba al
    modelo, que pidió UN día (hace 7) y el usuario recibió solo ese.
    Arreglo: "[lotería] de la (última/esta) semana" trae TODOS sus sorteos de
    los últimos 7 días, cada uno con su fecha (`buscar_ultimos_dias`); un
    seguimiento "y del dorado?" tras esa lista sigue siendo por semana.
    "Hace una semana" sigue siendo un día puntual.

23. **"¿Gané?" no se respondía (07/10/2026).** "Puedes revisar si cayó el
    5898 en Boyacá, quiero saber si gané" recibía el resultado sin
    compararlo, y "¿entonces no gané?" el mismo resultado otra vez (el
    modelo contestaba y el respaldo de #21 reemplazaba su texto). Además el
    "5898" se tomaba por parte de una fecha y la pregunta se iba al modelo.
    Arreglo, en código (`resultados.coincidencias_chance` /
    `texto_comparacion`): se separa el número jugado de la pregunta y se
    compara con el ganador según las reglas de `chance-tradicional.md`
    (4 cifras → Directo 4 y Combinado 4; 3 → Directo 3 y Combinado 3;
    2 → Pata; 1 → Uña). **Nunca dice "ganaste" ni "perdiste"**, solo si
    coincide en cada modalidad: el asistente no sabe cómo jugó, y un billete
    de lotería tiene premios menores según un plan que no tenemos — eso se
    aclara en el cierre. "¿Gané?" sin número pide el número; el número solo
    después de un resultado se compara con ese resultado. **Si el negocio
    cambia una regla del chance, cambiarla en `coincidencias_chance` también.**
    De paso: "con 4 cifras", "500 pesos" o "4.500 veces" ya no se toman por
    número jugado ni por fecha, y una pregunta de "cuánto paga / cuesta /
    cómo cobro" tras un resultado ya no se trata como seguimiento.
    **Mismo día, después:** "y con risaralda cogí algo", tras comparar el
    5898 con Boyacá, dio el resultado sin comparar. Ahora se reconocen las
    formas coloquiales de "¿gané?" (cogí, pegué, saqué, acerté, me salió) y,
    si el número ya se comparó antes en la conversación, se sigue usando ese
    para la lotería nueva. De paso, el voseo ("elegís", "ganás"), que el
    system prompt prohibía pero seguía apareciendo, se agregó al
    `_RECORDATORIO` pegado a cada mensaje: 12/12 respuestas sin voseo.
    **Y otro caso real:** "…gané con tolima el 0978 con la serie 03" tomó
    la serie "03" como "el día 3": buscó Tolima del sábado 03/10, no jugó,
    y comparó contra el sorteo del 28/09 en vez del último (05/10). Luego
    "es con el lunes pasado" dio el resultado sin comparar, y "peroe
    ncotonce sgane ?" no se reconoció. Arreglo: la serie ("serie 03",
    "serie: 060") se separa antes de buscar la fecha y se compara — para el
    premio mayor del billete deben coincidir número Y serie; si solo
    coincide el número, se dice que puede haber premio menor según el plan.
    Un seguimiento justo después de una comparación la mantiene (mismo número
    y serie), y "¿gané?" tolera una letra pegada ("sgane"). Con 3-4 cifras,
    "de" ya no impide reconocer el número ("el 6241 de tolima").

24. **"¿Cómo funciona el combinado?" y "¿qué es la uña?" no encontraban
    `chance-tradicional.md`.** Dos causas: (a) el título no nombraba las
    modalidades, y el título pesa el doble que el cuerpo en el puntaje
    léxico (mismo arreglo que #8: el título ahora es "Chance tradicional:
    modalidades Uña, Pata, Directo y Combinado"); (b) al quitar tildes,
    "uña" quedaba como "una", que es palabra vacía — `embeddings._normalizar`
    ahora conserva la ñ. Se comparó el retrieval antes/después en ~20
    preguntas de temas vecinos (Astro, Baloto, paquetes, registro…): solo
    cambiaron las que estaban mal. "que es la una" escrito sin ñ sigue sin
    encontrarlo: es indistinguible de la palabra "una".

25. **"El Quindío de hace 8 días" daba el sorteo equivocado y un "¿gané?"
    falso (26/11/2026).** Hace 8 días era miércoles 18/11 y el Quindío juega
    los jueves: `buscar` solo retrocedía y respondió el 12/11, cuando el 19/11
    estaba a un día y era el último. Peor: "jugué el 5130… ¿gané?" comparó
    solo con el 12/11 y dijo "no tuvo premio", y el 5130 era el ganador del
    19/11. Arreglo (`tools/resultados.py`, compartido con `/chat`): si la
    fecha pedida no tuvo sorteo, `_buscar_posterior` busca hasta 3 días
    hacia adelante (sin pasar de hoy); la respuesta muestra los dos más
    cercanos y `texto_comparacion` compara con los dos.

## Regla de diseño que atraviesa todo el proyecto

**Si algo se puede calcular en código sin margen de error, no se le deja al
modelo.** Horas, fechas, montos, formato de dinero — todo eso es código. El
modelo redacta y decide intención; no hace cuentas ni compara.

## Verificado contra fuentes reales (no inventado)

- Precios de Bedrock (Haiku 4.5, Sonnet 5, Titan Embeddings) — WebSearch +
  página oficial de AWS.
- Multiplicadores de caché (1,25×/0,1× a 5 min; 2×/0,1× a 1h) — doc oficial
  de Anthropic.
- Plan de premios de Super Astro — los MONTOS coinciden exacto con Coljuegos.
  El MECANISMO (siempre 4 cifras, con premios por coincidencia parcial) lo
  corrigió el negocio después; no venía bien interpretado en la primera
  versión del documento (ver bug #7).
- Calendario semanal de loterías tradicionales — cruzado con dos fuentes
  independientes + una captura del propio sitio de Facilísimo.
- Premios del chance tradicional — vienen de una fuente interna
  (`chance-rvg.txt`). La duda del premio de Combinado 5 quedó sin objeto: el
  negocio confirmó que **las modalidades de 5 cifras no existen hoy en la
  página** y se eliminaron del documento.
- Baloto y MiLoto (mecánica, precio, días de sorteo) — contrastados contra
  baloto.com oficial, y además contra `/baloto/reglas` y `/miloto/reglas`
  **reales** del propio backend de ventas (`basePrice`, rangos de números,
  `maxBoards`) al construir el flujo guiado.
- Chance Millonario — leído de chancemillonario.com (sitio oficial del
  producto). **La mecánica de compra se corrigió después**: el documento
  decía que el resultado "se cruza con la última lotería del día"
  (automático); el negocio confirmó que en realidad el usuario **elige 2
  loterías**, igual que Doble Play — corregido en `chance-millonario.md` y en
  el guion de `router.py`.
- Actualización anual de datos del perfil — es requisito **SARLAFT**
  (Ley 1908 de 2018), no una decisión de la empresa.

## Base de conocimiento — estado (`app/knowledge/*.md`)

**27 documentos, todos los productos que se venden hoy están cubiertos.**
`betplay.md` (mínimo: es recarga de una cuenta externa) y
`promociones-y-bonos.md` (código vs. cupón; no describe promociones vigentes)
salieron de la revisión de analítica del 25 nov 2026; las preguntas abiertas
de esa revisión están en `_PENDIENTES.md` (ítems 2 a 10):

- *Cuenta y plataforma:* registro y cuenta, ingreso y contraseña, saldo y
  recargas, pagos y transacciones, transacciones declinadas, premios, colillas,
  PQRS y contacto, perfil y datos personales, legal y juego responsable.
- *Juegos:* chance tradicional, otras modalidades (Mega/Súper Chance, Paga Más,
  Doble Play local y regional), calendario de loterías principales, loterías
  diarias, lotería tradicional (billetes), Baloto, MiLoto, Astro, Chance
  Millonario.
- *Otros productos:* recargas de celular, paquetes, recaudos, cupones, códigos
  promocionales.

**Fuera de alcance por decisión del negocio:** Puntos Leal, Polla mundialista,
Migración de usuarios, **y Doble Play Local** (Facilísimo no lo ofrece
actualmente — solo la variante Regional tiene flujo guiado). No se
documentaron/construyeron y **no hay que retomarlos** salvo que el negocio lo
pida.

`app/knowledge/_PENDIENTES.md` tiene lo que queda abierto y el histórico de
dudas resueltas (no se le entrega al modelo, es solo para el equipo). Hoy solo
quedan dos cosas: si un cupón sirve en un carrito con varios productos, y
revisar cada enero el umbral de retención, que está atado a la UVT.

## Cómo seguir alimentando conocimiento (el proceso que ya funciona)

1. Revisar `INVENTARIO_PREGUNTAS.md`, elegir un tema con 📄.
2. El usuario responde las preguntas ahí mismo, con el conocimiento real del
   negocio (no hace falta que venga ordenado — capturas, texto pegado, notas
   sueltas, todo sirve).
3. Se verifica contra fuente oficial cuando el tema toca dinero/premios/reglas
   regulatorias (Coljuegos u otra fuente confiable) antes de guardarlo.
4. Se escribe el `.md` en `app/knowledge/`.
5. Si el servidor está corriendo con `run_dev.py`, el archivo nuevo se
   recarga solo (vigila `*.md`). Si no, hay que reiniciar. (En local, sin
   `KNOWLEDGE_S3_BUCKET` en el `.env`, se lee del disco.)
6. Se verifica que el modelo responda bien preguntando en la interfaz.
7. Se lleva a producción con `scripts/desplegar.sh --conocimiento archivo.md`
   y después se despliega o reinicia. Revisar el diff antes de confirmar.

El área comercial también puede editar documentos directamente desde el
panel administrativo. Esos cambios quedan solo en S3: si se quieren en el
repo, hay que traerlos a mano.

## Lo que falta por fases

| Fase | Estado |
|---|---|
| 1. Scaffolding (FastAPI + Bedrock) | ✅ |
| 2. Base de conocimiento (RAG) | ✅ Todos los productos vigentes documentados |
| 3. Herramientas (datos en vivo) | ✅ Loterías, acumulados y resultados. Los datos privados (saldo/historial/puntos) **no se consultan por decisión de diseño**: se enruta al usuario a su pantalla |
| 4. Co-piloto de compra | ✅ Mecanismo completo en ambos sentidos (front→backend y backend→front) y guion de ayuda para los 10 productos vigentes |
| 5. Router de botones y menú | ✅ Menú numerado, submenús, navegación a módulos, todo gratis |
| 6. Infraestructura AWS (despliegue) | ✅ ECS Express Mode, conocimiento en S3, analítica en DynamoDB, presupuesto con bloqueo. Despliegue manual con `scripts/desplegar.sh` (el de GitHub Actions sigue bloqueado) |
| 7. Flujo guiado de compra | 🟡 Chance, Astro, Chance Millonario, Doble Play Regional, Baloto, MiLoto y Betplay completos y probados en local (incluido contra los endpoints reales del backend de ventas). Falta: que el front lo implemente (incluidos `usos_modelo` y `sesion_id`), y las recetas de Lotería/Recargas/Paquetes/Recaudos si el negocio las quiere |
| 9. Agente conversacional (`/v2/chat`) | ✅ En producción para todos en la web desde el 17 dic 2026 (Haiku 5.5 / Sonnet 5.5, voz y audio; el front aún no reproduce la respuesta hablada); WhatsApp bloqueado por el permiso de Meta (ver "El agente") |
| 8. Panel administrativo | 🟡 Backend listo: `/analitica/resumen` (con intención, tema y usuarios únicos), `/analitica/exportar` (CSV) y `/admin/conocimiento`. Lo construye el front administrativo |

## Despliegue (Fase 6) — cómo hacerlo

**HTTPS con SSE, no WebSocket.** Es lo que ya está construido y es lo correcto:
el tráfico va en una sola dirección (el usuario pregunta, el servidor
responde en streaming), SSE viaja sobre HTTPS normal sin configuración
especial, y como **el servicio es sin estado** (el front manda el historial
completo) **no hacen falta sticky sessions**: cualquier instancia atiende
cualquier petición. Un WebSocket ataría cada usuario a una instancia y
obligaría a manejar reconexiones y despliegues sin cortar conexiones vivas.

**Dónde: ECS Fargate detrás de un ALB** (hoy, en ECS Express Mode). Ojo:
`DESPLIEGUE_AWS.md` todavía arranca hablando de App Runner, que fue el plan
original; lo vigente para actualizar está en su § 6. El `Dockerfile` ya está listo y el
contenedor toma las credenciales del **rol IAM de la task** — sin llaves en el
`.env`.

**Evitar Lambda + API Gateway:** API Gateway **bufferiza la respuesta** y rompe
el streaming; el usuario vería todo de golpe al final en vez de irlo leyendo.

Ajustes concretos:

- **Idle timeout del ALB en 120 s.** Una respuesta con herramienta puede tardar
  ~15 s.
- **Misma región que Bedrock** (`us-east-1` según `config.py`).
- **Sin CloudFront delante de `/chat`**, salvo que se verifique que no
  bufferiza. El header `X-Accel-Buffering: no` ya va puesto para nginx.
- **1 worker de uvicorn por contenedor**, y escalar por contenedores. Los
  cachés (embeddings, loterías, acumulados, resultados) son **por proceso**:
  varios workers duplicarían el trabajo sin compartir nada.
- **Autoescalado suave.** Instancias que suben y bajan seguido arrancan siempre
  con el caché frío.

**Rendimiento:** el arranque precalcula los embeddings (`lifespan` en
`main.py`), así que el primer usuario no paga esos ~6 s. Si falla, el servicio
arranca igual y se reintenta en la primera pregunta. En local `run_dev.py` lo
apaga, porque con recarga automática se reiniciaría en cada archivo guardado.

> El **caché de prompt de Bedrock hoy no se activa**: el system prompt está por
> debajo del mínimo de 4.096 tokens de Haiku. Es una consecuencia aceptada de
> haberlo achicado — pero si algún día crece por encima de ese umbral, el costo
> por consulta baja bastante.

## Lo que sigue (por orden de valor)

1. **Que el front implemente el flujo guiado completo** (`CONTRATO_FRONT.md`
   § 7), que ya no es solo Chance. En concreto: guardar y reenviar `flujo`,
   pintar `opciones_flujo` como botones, con `formulario` rellenar la pantalla
   que corresponda (**cinco formas distintas** de formulario — 7.4 a 7.4.3,
   más la de Betplay, que no está documentada; no asumir que son iguales),
   manejar los submenús (2.1 a 2.4), **sumar/reenviar `usos_modelo`** (sin
   esto el límite de conversación nunca se activa) y mandar `sesion_id` (sin
   esto no se cuentan usuarios únicos). Ojo con dos detalles que rompen
   callados: `navegacion` **puede llegar dos veces** en la misma respuesta
   (hay que acumular, no sobrescribir), y el menú ahora tiene **11/12
   opciones**.
1b. **Poner al día `CONTRATO_FRONT.md`:** el § 3 todavía dice 10/11 opciones
   y falta el formulario de Betplay en § 7.4. Además falta confirmar con el
   negocio el monto mínimo y máximo de Betplay, y si hace falta un
   `betplay.md` en la base de conocimiento.
2. **Que el front agregue el mensaje del usuario a `messages` antes de
   mandarlo.** Ahora es un requisito duro: `POST /chat` responde 400 si
   `messages[-1].role` no es `"user"` (ver bug #18). Si el front actual no lo
   hace siempre, esa llamada específica les va a empezar a fallar.
3. **Confirmar con el front qué identificador de lotería usa** el endpoint de
   compra (`codigo` o `id`), para Chance/Chance Millonario/Doble Play. Hoy se
   mandan los cuatro campos por las dudas.
4. **Mantener producción al día** con `scripts/desplegar.sh` (`--estado`
   dice qué imagen corre). Recordar que el conocimiento va aparte, con
   `--conocimiento`.
5. **Verificar si la pantalla de Chance acepta las 4 modalidades con números de
   3 cifras.** Hoy el flujo las ofrece todas; si la UI restringe alguna, hay que
   filtrarlas en `_paso_modalidades`.
6. Recetas de flujo para Lotería/Recargas/Paquetes/Recaudos, si el negocio las
   quiere. `postman_collection.json` sigue desactualizado — decidido no
   priorizarlo por ahora.

### Estado del despliegue

Corriendo en **ECS Express Mode** (Fargate + ALB, HTTPS automático), en la VPC
por defecto — **la VPC de Facilísimo no se tocó**. La URL está en
`CONTRATO_FRONT.md`. La guía completa, con los errores que costaron encontrar,
en `DESPLIEGUE_AWS.md`.

**Control de gasto: ✅ configurado.** Presupuesto mensual de **$500** en AWS
Budgets, filtrado a Bedrock, con alertas al 50/80/90/100% por correo y una
**Budget Action** que al 100% adjunta una política Deny
(`asistente-ia-bedrock-deny`) al rol de la app
(`asistente-ia-instance-role`), cortando el acceso a Bedrock. Hecho por
consola, no toca este repo. Guía completa (con la trampa de
`bedrock-mantle:CreateInference` vs. `bedrock:InvokeModel`, que hay que negar
las dos) en `DESPLIEGUE_AWS.md` § 9.

Pendientes chicos:

- **Despliegue automático**: el workflow de GitHub Actions está listo y los
  roles de AWS creados, pero la cuenta de GitHub está **bloqueada por
  facturación** y el job no llega a arrancar. Al destrabarlo, basta con
  *Re-run all jobs*; no hace falta volver a hacer push. Mientras tanto se
  despliega con `scripts/desplegar.sh`. Si se reactiva, revisar que el
  workflow no pise lo que hace el script (los dos actualizan el mismo
  servicio y el tag `:latest`).
- **`CORS_ORIGINS`**: el valor por defecto en `config.py` y `.env.example`
  ya está restringido a `www.facilisimo.co` y `administrativo.facilisimo.co`.
  **La variable del servicio en ECS sí lo pisa con `*`** (verificado el 11
  dic 2026, se abrió para las pruebas del agente): restaurarla al terminar.
- **Dominio propio**: decidido no hacerlo por ahora (ver `DESPLIEGUE_AWS.md`
  § 6bis). Se usa la URL de AWS, que ya trae HTTPS.

### Decisiones de alcance ya tomadas (no reabrir sin pedirlo)

- **Sin herramientas con JWT.** El asistente **no consulta datos privados**
  (saldo, historial, puntos) y **no recibe el token de sesión**: por seguridad
  y para mantener el bot simple. En su lugar **enruta**: le dice al usuario
  dónde está el dato y el front lo lleva ahí, que es quien tiene la sesión.
  Solo necesita saber `autenticado` (sí/no).
- **Sin suite de pruebas automáticas.** Se verifica a mano en la interfaz.
  Ojo con esto al agregar documentos: los 25 actuales ya compiten por
  `TOP_K=4`, y el retrieval se degrada solo (así aparecieron los bugs #5, #6
  y #8). Al agregar un `.md`, conviene reprobar a mano las preguntas de los
  temas vecinos.
  Para el flujo guiado, probar **siempre sobre HTTP** (`TestClient` o el banco
  de pruebas), no solo el motor aislado: el bug #14 vivía en el orden de
  precedencia de `/chat` y el motor por sí solo lo pasaba limpio.
- **Fuera de la base de conocimiento:** Puntos Leal, Polla mundialista,
  Migración de usuarios, **y Doble Play Local** (no se ofrece en Facilísimo).
- **Sin documentar:** las dudas de Mega Chance y Paga Más que quedaban de la
  fuente original.
- **Festivos colombianos, sin resolver a propósito.** El flujo de Astro
  distingue domingo (`datetime.weekday()`) pero no festivos entre semana —
  decidido que no importa por ahora, no agregar un calendario de festivos sin
  que lo pidan.
- **Baloto sin varios "boards" ni compra para varios sorteos seguidos**,
  aunque el backend real lo soporta (`/baloto/reglas`). El flujo replica
  exactamente lo que promete el guion informativo (números + superbalota +
  Revancha); ofrecer más es un cambio de alcance explícito, no un ajuste.
  Desde el 25 nov 2026 la Revancha va **por apuesta** (así cobra la
  pantalla real), no una vez por tiquete.

## Archivos de referencia importantes

- `CONTRATO_FRONT.md` — **todo lo que el front necesita**, en un solo lugar:
  los tres endpoints, el menú de bienvenida, `autenticado`, los eventos SSE,
  los módulos de navegación, el **flujo guiado (§ 7)**, el co-piloto
  informativo (§ 8) y un checklist final. Es el documento que se le entrega al
  dev de front.
- `app/flujos/` — el flujo guiado. `motor.py` es genérico (incluye los
  helpers compartidos: número aleatorio, agrupado por jornada). Siete recetas:
  `chance.py`, `astro.py`, `chance_millonario.py`, `doble_play.py`,
  `baloto.py`, `miloto.py`, `betplay.py`. Para agregar un producto, copiar la
  estructura de la receta más parecida.
- `app/agente/` — el agente de `/v2/chat` (sección "El agente"):
  `nucleo.py` (el turno), `prompt.py`, `modelos.py`, `herramientas.py`,
  `compras.py`, `premios_chance.py`, `premios_astro.py`,
  `venta_cruzada.py` y `memoria.py`.
- `app/analitica.py` y `app/categorias.py` — registro de consultas y su
  clasificación para el panel (sección 10).
- `scripts/desplegar.sh` — despliegue a producción, `--estado`,
  `--rollback` y `--conocimiento`.
- `CLAUDE.md` — reglas cortas del proyecto para Claude Code.
- `app/tools/loterias_acumulados.py` y `app/tools/numeros_aleatorios.py` —
  las herramientas nuevas que consumen el backend de ventas para el flujo
  guiado (loterías de Chance Millonario/Doble Play, números al azar oficiales
  de Baloto/MiLoto).
- `app/static/index.html` — banco de pruebas. Ya entiende los eventos del flujo
  y pinta el `formulario` como tarjeta con el JSON crudo, que es justo lo que
  hay que verificar. **No es el widget real.**
- `INVENTARIO_PREGUNTAS.md` — todas las preguntas posibles del backend
  analizado, con su estado.
- `README.md` — cómo correr, contrato de la API `/chat`, estructura del
  proyecto.
- `app/knowledge/_PENDIENTES.md` — lo que queda abierto, el histórico de dudas
  resueltas, y la tabla de qué documento alimenta cada respuesta enlatada del
  menú.
