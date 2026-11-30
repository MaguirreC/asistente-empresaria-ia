# Contrato del agente Facibot (`/v2/chat`) — guía para el front

Este documento explica **todo lo que cambia para el front** con el paso del
asistente de menús y flujos a un **agente conversacional de ventas**. Es
independiente de `CONTRATO_FRONT.md`, que sigue describiendo `POST /chat`
(el asistente que hoy está en producción).

> 🚧 **Estado:** funciona en el ambiente de desarrollo del asistente, pero
> **no está en producción**. Allá `POST /v2/chat` responde `404` hasta que se
> active. **En pruebas el front llama al agente; en producción sigue
> llamando a `/chat`**, separado por ambiente con una bandera (sección 10.1).
>
> ⚠️ **Hay un cambio que afecta también a `/chat`** al próximo despliegue
> (la Revancha de Baloto, sección 9). Ese sí hay que hacerlo antes, aunque el
> agente todavía no se integre.

**Últimos cambios (30 nov 2026).**

- **Respuesta hablada (prototipo):** en `/v2/chat/voz` llega un evento
  nuevo `audio` con la respuesta en MP3 (sección 6 bis). Opcional para el
  front: si no lo maneja, se ignora.

- **Las compras se arman sin sesión.** Con `autenticado: false` ahora
  también llegan `formulario` y `carrito`; la sesión solo se pide al pagar
  (llega `navegacion` a `ingreso`). Después del ingreso, el mensaje "Ya
  inicié sesión, por favor continúa con mi compra." (con `autenticado:
  true`) hace que llegue `pago`. `pago` nunca llega sin sesión (sección 5.2).
- **"Las principales" = las loterías tradicionales del día**: el agente
  arma una compra por cada una sin preguntar cuáles.
- **PICK 3 solo con 3 cifras**, también en `/chat`: un número de 4 cifras en
  PICK 3 ya no se acepta (se pide uno de 3).
- Ningún formato cambia.

**Cambios del 27 nov 2026.** **Astro automático**: si la persona pide
un Astro al azar, el `formulario` de `astro` llega con `"automatico": true`,
una sola apuesta sin número ni signo y un solo sorteo. Se mapea al modo
Automático de la pantalla (sección 5.1 y 6.3). Solo en `/v2/chat`: `/chat` no
lo manda.

**Cambios del 26 nov 2026.** Ninguno cambia eventos ni formatos; sí
cambia lo que se ve en el chat:

- Chance sin modalidad dicha queda en **Directo**, y Baloto lleva **Revancha
  por defecto** (sección 5.3).
- Si el nombre de una lotería coincide con varias ("Chontico", "Dorado"), el
  agente pregunta cuál. Y entiende referencias como "con cada una" (5.3).
- Notas de voz: la `transcripcion` llega ya corregida con los nombres de las
  loterías (sección 6 bis).
- Resultados: si la fecha pedida no tuvo sorteo, se muestran los dos más
  cercanos, y el "¿gané?" compara con los dos. **También en `/chat`**
  (sección 9.2).

---

## En 1 minuto

- **Un solo endpoint nuevo:** `POST /v2/chat`, con streaming SSE como `/chat`.
- **El historial lo guarda el servidor.** El front manda solo el mensaje nuevo
  y un `conversacion_id`. No hay `messages`, `flujo` ni `usos_modelo`.
- **No hay menús ni flujos guiados.** No llegan `opciones`, `opciones_flujo`,
  `flujo` ni `sugerencia_accion`, y no se usa `GET /bienvenida`.
- **La persona escribe como le hablaría a un asesor** ("hazme un chance de 2
  mil al 1234 en la de Bogotá y un Chance Millonario al azar"). El agente
  entiende, pregunta lo que falte en una sola frase y arma las compras.
- **Varias compras por conversación:** llegan en un evento nuevo, `carrito`.
- **Pagar:** cuando la persona dice que quiere pagar, llega el evento nuevo
  `pago`. **Proponemos** que el front agregue esas compras al carrito real y
  abra el modal "Carrito de Compras" (sección 6).
- **El agente nunca paga.** No recibe el token, no ve saldo ni medios de
  pago. La persona elige el medio y confirma en el modal.
- **Notas de voz:** `POST /v2/chat/voz` recibe un audio, lo convierte en texto
  con Amazon Transcribe y sigue igual que un mensaje escrito (sección 6 bis).
- **Trato:** tutea a la persona con un tono profesional, sin jerga ni emojis.

---

## 1. Qué cambia respecto a `/chat`

| | `/chat` (hoy) | `/v2/chat` (agente) |
|---|---|---|
| Historial | El front lo manda completo en cada turno | **Lo guarda el servidor.** El front manda el mensaje nuevo y el `conversacion_id` |
| Bienvenida | `GET /bienvenida` con menú | **No se usa.** El widget puede mostrar un saludo propio, que no se manda |
| Menús y flujos | `opciones`, `opciones_flujo`, `flujo`, `sugerencia_accion` | **No existen** |
| Compras | Un `formulario` al final de cada flujo | `formulario` por cada compra armada o corregida, más **`carrito`** con todas las de la conversación |
| Pagar | El usuario agrega cada producto desde su pantalla | Evento **`pago`**: se propone llenar el carrito y abrir el modal (sección 6) |
| Productos que se arman | Chance, Astro, Chance Millonario, Doble Play Regional, Baloto, MiLoto, Betplay | Los mismos y **Súper Chance** |
| `usos_modelo` | Obligatorio para el límite | **No existe.** El límite lo lleva el servidor (sección 8) |
| `usage` | `costo_usd` | `costo_usd` y `modelo` |
| Trato | Tú | Tú, con tono profesional |

---

## 2. Request

```json
POST /v2/chat
Content-Type: application/json

{
  "mensaje": "hazme un súper chance de 5500 al 123 en la de Bogotá",
  "conversacion_id": "web:9a67fe7a55734510a86bea0ac358031f",
  "autenticado": true,
  "contexto": { "modulo": "chance" },
  "sesion_id": "6f1c…"
}
```

| Campo | Obligatorio | Qué es |
|---|---|---|
| `mensaje` | Sí | Solo el mensaje nuevo, de 1 a 2.000 caracteres |
| `conversacion_id` | No | `null` o ausente en el **primer** mensaje. Después, el que llegó en el evento `conversacion` |
| `autenticado` | No (`false`) | Si hay sesión iniciada. Mandarlo en **todas** las peticiones. Igual que en `/chat`, **nunca el token** |
| `contexto.modulo` | No | En qué pantalla está la persona (mismos identificadores que `/chat`) |
| `sesion_id` | No | El mismo UUID anónimo que ya manda `AiChatService` |

Un `conversacion_id` con un formato distinto de `web:` + 32 caracteres
hexadecimales responde **`422`**. Basta con reenviar tal cual el que llegó.

Igual que hoy, conviene llamarlo con `fetch()` y no con `HttpClient`, para que
los interceptors no le agreguen el token ni cifren el body.

---

## 3. El `conversacion_id`

- **Primer mensaje:** sin `conversacion_id`. El primer evento de la respuesta
  es `{"conversacion": "web:…"}`: guárdalo.
- **Siguientes mensajes:** reenvíalo siempre. Llega otra vez en cada
  respuesta, con el mismo valor.
- **Dónde guardarlo:** en `sessionStorage` (una conversación por pestaña), no
  en `localStorage`.
- **Botón "Nueva conversación" / "Limpiar":** borra el id y manda el
  siguiente mensaje sin él.
- **Si la conversación expiró** (24 horas sin mensajes), el servidor la
  arranca de cero con el mismo id. No hay que hacer nada.
- **Al cerrar sesión**, conviene borrar el id: la conversación puede tener
  compras armadas de la persona anterior.

El id no da acceso a datos privados (la conversación solo guarda los mensajes
y las compras armadas), pero no lo pongas en la URL ni en logs.

---

## 4. Eventos SSE

Mismo formato que `/chat`: una línea `data:` por evento, separados por línea
en blanco. Llegan en este orden:

| Evento | Significado |
|---|---|
| `{"conversacion": "web:…"}` | **Siempre el primero.** El id para el siguiente mensaje |
| `{"transcripcion": "texto"}` | **Solo en notas de voz:** lo que se entendió del audio. Mostrarlo como el mensaje de la persona (sección 6 bis) |
| `{"progreso": "texto"}` | Se está consultando algo ("Revisando tu apuesta…"). Mostrarlo como estado |
| `{"delta": "texto"}` | Fragmento de la respuesta. Concatenar en orden |
| `{"descartar": true}` | **Borrar lo acumulado.** Después llega el texto definitivo |
| `{"navegacion": {...}}` | Botón a otra pantalla. Puede llegar más de uno (sección 7) |
| `{"formulario": {...}}` | Una compra que se armó o se corrigió **en este mensaje**. Puede llegar más de uno |
| `{"carrito": [...]}` | **Todas** las compras listas de la conversación. Llega cuando hubo algún `formulario` |
| `{"pago": {...}}` | **Nuevo.** La persona pidió pagar (sección 6) |
| `{"usage": {"costo_usd": 0.0177, "modelo": "…"}}` | Costo estimado y qué modelo respondió. `"modelo": "codigo"` = respondido sin modelo |
| `{"error": "mensaje"}` | Hubo un problema: mostrar el mensaje |
| `{"done": true}` | Fin. Siempre llega, también después de `error` |

`navegacion`, `formulario`, `carrito` y `pago` llegan **después del texto**.

Ejemplo real, recortado (la persona ya había armado un Astro y un chance):

```
data: {"conversacion": "web:3c1f…"}
data: {"delta": "Ya tienes el carrito abierto con tus dos compras por un total de $3.000. Ahí eliges el medio de pago (saldo, pasarela o cupón) y confirmas para completar la compra."}
data: {"pago": {"total": 3000, "carrito": [{"producto": "astro", …}, {"producto": "chance", …}]}}
data: {"usage": {"costo_usd": 0.0169, "modelo": "anthropic.claude-sonnet-5"}}
data: {"done": true}
```

### Cambios en `AiChatService.normalizeEvent`

Hoy descarta lo que no conoce. Para `/v2/chat` hay que agregar:

```ts
if (typeof raw.conversacion === 'string') return { kind: 'conversacion', id: raw.conversacion };
if (typeof raw.transcripcion === 'string') return { kind: 'transcripcion', text: raw.transcripcion };
if (Array.isArray(raw.carrito)) return { kind: 'carrito', carrito: raw.carrito };
if (raw.pago) return { kind: 'pago', pago: raw.pago };
if (raw.usage) return { kind: 'usage', costoUsd: raw.usage.costo_usd, modelo: raw.usage.modelo };
```

---

## 5. Compras: `formulario` y `carrito`

### 5.1 Formatos

Cada compra es un objeto `formulario` con la misma forma que ya usa el
chatbot con `/chat` (`CONTRATO_FRONT.md` § 7.4). Se distingue por `producto`:

| `producto` | Forma | Notas de esta versión |
|---|---|---|
| `chance` | § 7.4 | Igual. Si la persona no dice la modalidad, llega en Directo: `"apuestas": {"directo": …}` (5.3) |
| `astro` | § 7.4.1 | Máximo **4 apuestas**. `signo` puede ser `"todos"` (Todos los signos). **Nuevo:** puede venir en modo automático (abajo) |
| `chance_millonario` | § 7.4.2 | Valor fijo $6.000. Los 5 números nunca se repiten |
| `doble_play_regional` | § 7.4.2 | Valor fijo **$4.500**. Los 5 números nunca se repiten |
| `baloto` | § 7.4.3 | ⚠️ **`revancha` y `valor` van en cada apuesta** (sección 9). Por defecto `revancha: true` ($9.000 la apuesta), salvo que la persona diga que no (5.3) |
| `miloto` | § 7.4.3 | Igual |
| `betplay` | — | Igual (`monto`) |
| `super_chance` | **Nuevo**, abajo | `buildFormularioAction` todavía no lo maneja |

**Súper Chance** se juega a 3 cifras, con un valor fijo a elegir entre
$4.500, $5.500 y $6.000. Usa las loterías de
`/chance/loterias?codeProducto=2072`:

```json
{
  "producto": "super_chance",
  "productId": 2072,
  "fecha": "26/11/2026",
  "loteria": { "codigo": 14, "id": 14, "nombre": "LOTERIA BOGOTA", "nombreCorto": "BGTA" },
  "numero": "123",
  "valor": 5500
}
```

Revisando `super-chance.component.ts` vimos que la pantalla lo agrega como
`productType: 'CHANCE'`, con `product: 2072`, y el valor en `valorDirecto`.
Así que `valor` → `valorDirecto` y `numero` → `numberApuesta`. Ya existe
`FILL_SUPER_CHANCE_FORM` para prellenar la pantalla.

**Astro automático.** Cuando la persona pide un Astro al azar ("hazme un
astro al azar de 2000 para la luna"), el agente usa el modo **Automático**
de la pantalla: el número y el signo los elige Astro al vender. Llega así:

```json
{
  "producto": "astro",
  "sorteo": "luna",
  "automatico": true,
  "apuestas": [{"automatico": true, "numero": null, "signo": null, "valor": 2000}]
}
```

Siempre es **una sola apuesta** y **un solo sorteo** (`"sol"` o `"luna"`,
nunca `"ambos"`), igual que lo permite la pantalla. Si la persona quiere dos,
llegan como dos compras aparte. Si la persona eligió el signo y solo el
número va al azar, no es automático: llega como hoy, con el número ya
elegido.

Las loterías siempre vienen como objeto (`codigo`, `id`, `nombre`,
`nombreCorto`), tal como las devuelve el backend: mapear por `codigo` o `id`,
nunca por `nombre`.

### 5.2 Varias compras en una conversación

La persona puede armar un Astro, después un chance y después un Chance
Millonario. Por eso hay dos eventos:

- **`formulario`**: solo lo que se armó o se corrigió en **este** mensaje.
  Si la persona corrige ("mejor en la de Medellín"), llega otra vez el
  formulario de esa compra con el dato nuevo.
- **`carrito`**: la **lista completa** de compras listas, ya con las
  correcciones aplicadas (una corrección reemplaza, no duplica).
  **Cada `carrito` reemplaza al anterior por completo.**

**`carrito` es la fuente de verdad.** El texto del agente ya muestra todas las
compras con el total ("**Tus compras listas (2):** … **Total de todo:**
$3.000"), calculado por el servidor.

> **No navegues a la pantalla del producto con cada `formulario`**, como
> hace hoy el chatbot con `/chat`: con dos compras, la segunda navegación
> pisa la primera. Con el agente, las compras se llevan juntas al carrito al
> pagar (sección 6). Se puede ofrecer un botón "Ver / editar en la pantalla"
> por compra, que use el `FILL_*` actual.

Las compras se arman **con o sin sesión** (desde el 30 nov 2026): sin sesión
también llegan `formulario` y `carrito`, para mostrarlas en el chat. La sesión
se pide solo al pagar: el agente manda `navegacion` a `ingreso` y las compras
quedan guardadas en la conversación. Cuando la persona vuelve con
`autenticado: true` ("Ya inicié sesión, por favor continúa con mi compra."),
llega `pago`. **Ojo:** si el front guarda el `carrito` sin sesión, que no lo
pierda al iniciar sesión (o que lo reemplace con el `carrito` que llega con
`pago`, que es el completo).

### 5.3 Cómo arma las compras el agente

No cambia ningún formato, pero conviene saberlo para entender lo que llega en
`formulario` y lo que se ve en el chat:

| Situación | Qué hace el agente | Ejemplo |
|---|---|---|
| Chance sin modalidad | Queda en **Directo** y lo dice ("te lo dejé en Directo"). Combinado, Pata o Uña solo si la persona lo pide | "hazme el 1227 en la de Bogotá de 2000" → `{"directo": 2000}` |
| Baloto sin decir nada de la Revancha | Va **con Revancha** en cada apuesta y ofrece quitarla. Al quitarla, conserva los mismos números | "un baloto aleatorio" → `revancha: true`, $9.000; "mejor sin la revancha" → mismos números, $6.000 |
| Lotería que coincide con varias | Pregunta cuál, en vez de suponer | "con chontico" → "¿Chontico Día o Chontico Noche?" |
| Referencia a lo que acaba de decir | La resuelve sin preguntar | Tras listar Bogotá y Quindío: "un chance de 5 mil con cada una al 1525" → **dos** `formulario` |
| Corrección | Reemplaza esa compra en el `carrito` y respeta lo que no cambió (modalidad, Revancha, números al azar) | "mejor en la de Quindío" → mismo número y modalidad |
| Varias compras en un mensaje | Las arma todas a la vez | "un Chance Millonario y un Doble Play al azar" → dos `formulario` |

Cuando arma algo por defecto (Directo, Revancha), el agente lo menciona en
su respuesta para que la persona lo cambie si quiere. El resumen con las
cifras lo escribe el servidor, no el modelo.

---

## 6. Pagar: evento `pago` — propuesta

### 6.1 Qué hace el agente

Al cerrar cada compra, el agente pregunta: *"¿Deseas pagar ahora, o
prefieres agregar algo más?"*. Solo cuando la persona dice que quiere pagar
("eso es todo", "quiero pagar", "sí" a esa pregunta), llega:

```json
{"pago": {
  "total": 3000,
  "carrito": [
    {"producto": "astro", "sorteo": "sol", "apuestas": [{"numero": "4521", "signo": "leo", "valor": 2000}]},
    {"producto": "chance", "fecha": "26/11/2026", "loteria": {"codigo": 14, "id": 14, "nombre": "LOTERIA BOGOTA", "nombreCorto": "BGTA"}, "numero": "4521", "apuestas": {"directo": 1000}}
  ]
}}
```

- `carrito` es la lista completa (la misma del último evento `carrito`). Viene
  dentro de `pago` para no depender de lo guardado antes.
- `total` lo calcula el servidor (la suma de las compras).
- El servidor ya revisa los límites del carrito de la web: **máximo 5
  productos y $5.000.000 por transacción** (los de `CartService`). Si se
  pasan, no llega `pago`: el agente le pide a la persona quitar algo o
  dividir la compra.
- No llega `pago` sin sesión ni sin compras.

### 6.2 Lo que proponemos que haga el front

Hoy el chatbot, a propósito, **no toca el carrito**: prellena la pantalla del
producto y la persona pulsa "Agregar al carrito". Proponemos cambiarlo para
el agente: **la confirmación sigue siendo de la persona, pero en el modal de
pago** y no en cada pantalla. El agente sigue sin pagar nada.

Al recibir `pago`:

1. **Validar la ubicación una vez**, como hacen las pantallas:
   `locationValidationService.validateZone()`. Si falla, no agregar nada y
   mostrar la alerta de siempre. (No hace falta si todo es Astro o Recaudo,
   igual que en `CartComponent`.)
2. **Quitar del carrito lo que el agente agregó antes** en esta conversación
   (si la persona pidió pagar, corrigió algo y volvió a pedir pagar, no debe
   duplicarse). Lo que la persona agregó a mano desde las pantallas se deja.
3. **Convertir cada compra** en el ítem que ya arma su pantalla y llamar
   `cartService.updateCart(item)`. Si alguno falla (límite, valores
   inválidos), mostrar el mensaje y no abrir el pago.
4. **`agentFormFillService.markBotFlow()`**, para que la venta cuente como
   venta del bot (`botFlow`).
5. **`cartService.openCart()`**: abre el modal "Carrito de Compras", donde la
   persona elige el medio de pago (saldo, pasarela o cupón) y confirma. Al
   pagar, `CartComponent` vuelve a validar ubicación, cupón y saldo como
   siempre.

Esquema (TypeScript, orientativo):

```ts
@Injectable({ providedIn: 'root' })
export class AgentCartService {
  async pagar(pago: { total: number; carrito: FormularioPayload[] }): Promise<string | null> {
    if (necesitaUbicacion(pago.carrito)) {
      const coords = await this.location.validateZone();   // muestra su propia alerta si falla
      if (!coords) return null;
      this.coords = coords;
    }
    this.quitarItemsDelAgente();
    for (const formulario of pago.carrito) {
      const item = await this.aItemDelCarrito(formulario);  // mismo shape que la pantalla
      const r = this.cartService.updateCart({ ...item, origen: 'agente' });
      if (!r.success) return r.message ?? 'No se pudo agregar al carrito.';
    }
    this.agentFormFillService.markBotFlow();
    this.cartService.openCart();
    return null;
  }
}
```

### 6.3 De `formulario` a ítem del carrito

Cada pantalla arma su ítem con datos que ya tiene cargados. Lo que vimos en
el código:

| `producto` | `productType` | `dataProduct` (como lo arma la pantalla) | Ojo |
|---|---|---|---|
| `chance` | `CHANCE` | `fecha`, `product` (2033), `lottery`, `valorDirecto`, `valorCombinado`, `valorPata`, `valorUna`, `value`, `numberApuesta`, `latitud`, `longitud` | `lottery` es el objeto completo de `/chance/loterias`, no solo el código. `apuestas.directo` → `valorDirecto`, etc. |
| `super_chance` | `CHANCE` | Igual que chance, con `product: 2072` y `valor` → `valorDirecto` | Loterías de `codeProducto=2072` |
| `astro` | `ASTRO` | `sorteos` (los objetos de sorteo de la pantalla), `apuestas[]` (`signo`, `numberApuesta`, `value`, `isAutomatico`, `displayNumber`, `displaySigno`), `cantidadApuestas` | `value` del ítem = valor × número de sorteos. Hay que resolver `sorteo: "sol"/"luna"` al objeto de sorteo y el `signo` (incluido `"todos"`) al valor que usa la pantalla. **Con `automatico: true`**, igual que el modo Automático de `astro.component.ts`: `numberApuesta: '0'`, `signo: null`, `isAutomatico: true`, `displayNumber: 'automatico'`, `displaySigno: { descripcion: 'automatico' }`, un solo sorteo y `cantidadApuestas: 1`. El backend reconoce la venta automática por el número `"0"` |
| `chance_millonario` | `CHANCEMILLONARIO` | `parametroId`, `modalidad`, `loterias`, `numero1`…`numero5` | `parametroId` y `modalidad` salen de los parámetros que carga la pantalla |
| `doble_play_regional` | `DOBLEPLAY` | Igual que Chance Millonario | Ídem |
| `baloto` / `miloto` | `BALOTO` / `MILOTO` | Como en `mis-apuestas` de cada uno | Baloto: Revancha por apuesta (sección 9) |
| `betplay` | `BETPLAY` | Como en `betplay.component.ts` | Requiere sesión |

**Recomendación:** que cada pantalla exponga (o mueva a su servicio) la
función que arma su ítem, para que el agente y la pantalla usen la misma. Así,
si un día cambia el `dataProduct`, no se rompe el agente sin que nadie lo
note. Si eso es mucho, la alternativa es seguir prellenando pantallas una por
una, aunque se pierde lo de pagar todo junto.

> **Por decidir con ustedes:** si prefieren que el modal se abra solo con
> `pago` (lo que proponemos: la persona ya lo pidió en el chat) o mostrar
> primero un botón "Ir a pagar" en el chat.

---

## 6 bis. Notas de voz: `POST /v2/chat/voz`

La persona puede mandar una nota de voz en vez de escribir. El servidor la
convierte en texto con **Amazon Transcribe** (español, sin guardar el audio)
y desde ahí sigue exactamente igual que `/v2/chat`: misma conversación,
mismos eventos, compras y pago.

### Request

Mismo JSON que `/v2/chat`, pero con el audio en base64 en lugar de `mensaje`:

```json
POST /v2/chat/voz
Content-Type: application/json

{
  "audio_base64": "UklGRiQAAABXQVZFZm10IBAAAAABAAEA…",
  "formato": "wav",
  "conversacion_id": "web:9a67fe7a55734510a86bea0ac358031f",
  "autenticado": true,
  "contexto": { "modulo": "chance" },
  "sesion_id": "6f1c…"
}
```

| Campo | Qué es |
|---|---|
| `audio_base64` | El audio, en base64. Máximo 8.000.000 caracteres |
| `formato` | Por ahora solo `"wav"` (el valor por defecto) |
| El resto | Igual que en `/v2/chat` (sección 2). `conversacion_id` es el mismo: texto y voz se mezclan en una sola conversación |

**El audio tiene que ser WAV PCM de 16 bits, mono**, entre 8 y 48 kHz
(recomendado: **16 kHz**), de hasta **60 segundos**. `MediaRecorder` **no
sirve tal cual**: Chrome graba WebM y Safari MP4. Hay que grabar con Web
Audio (`getUserMedia` + `AudioContext`), bajar a 16 kHz y armar el WAV. El
banco de pruebas del asistente (`app/static/index.html`, al final: botón
`microfono`, `terminarGrabacion` y `wavBase64`) tiene una implementación
completa y corta que se puede copiar.

### Respuesta

Los mismos eventos SSE de la sección 4, más dos al principio:

```
data: {"conversacion": "web:…"}
data: {"progreso": "Escuchando tu nota de voz…"}
data: {"transcripcion": "Hola, hazme un chance de 2000 pesos al 4521, directo, en la de Bogotá."}
data: {"progreso": "Revisando tu apuesta…"}
data: {"delta": "**Chance**\n• **Fecha:** 26/11/2026\n…"}
data: {"formulario": {…}}
data: {"carrito": [{…}]}
data: {"usage": {"costo_usd": 0.0195, "modelo": "anthropic.claude-sonnet-5"}}
data: {"audio": {"formato": "mp3", "base64": "SUQzBAAAAA…", "texto": "Dejé lista una compra: el chance al uno, cinco, dos, cinco…"}}
data: {"done": true}
```

- **`audio`** (nuevo, en prototipo): la respuesta **hablada**, solo en
  `/v2/chat/voz` (a quien escribe se le responde solo en texto). Llega al
  final, después del texto. `base64` es un MP3 (voz generativa de Amazon Polly,
  24 kHz, unos 100 KB por respuesta); `texto` es exactamente lo que se lee.
  No se lee el resumen de la compra en viñetas, solo la frase del agente, y
  los números se dicen como los dice la gente (el 1525 de a dos, "quince, veinticinco"; $1.000
  como "mil pesos"). El texto completo, con todas las cifras, sigue llegando
  en `delta`: el audio lo acompaña, no lo reemplaza. Si el audio falla, no
  llega `audio` y no pasa nada más.
  - En el widget: un reproductor en la burbuja del bot (como el de la nota de
    voz de la persona). Intentar `play()` al llegar: la persona acaba de
    tocar el micrófono, así que el navegador suele dejarlo; si lo bloquea,
    queda el botón de play.
  - Para reproducirlo: `new Audio('data:audio/mpeg;base64,' + audio.base64)`.
- **`transcripcion`**: lo que se entendió. Mostrarlo en la burbuja de la
  persona (por ejemplo "🎤 Hola, hazme un chance…") en lugar de un reproductor
  de audio: así puede ver si se entendió bien, sobre todo los números.
- Si el audio no se pudo procesar (no es WAV mono de 16 bits, dura más de 60
  segundos, no tenía voz, o falló Transcribe), **no llega `transcripcion`**:
  llega un `delta` con el motivo para la persona ("No logré entender la nota
  de voz. ¿Puedes repetirla…?") y `done`. Ese intento no queda en la
  conversación.
- Un `audio_base64` que no es base64 responde `422`.

### En el widget

- Un botón de micrófono junto a "Enviar": pulsar para grabar y otra vez para
  enviar. Mientras graba, que se note (color, contador de segundos), y que
  corte solo a los 60 segundos.
- Pedir permiso del micrófono solo al pulsar el botón, nunca al abrir el chat.
- Si el navegador no da permiso, avisar y dejar escribir.

### Qué tan bien entiende

Probado con notas sintetizadas: *"hazme un chance de dos mil pesos al cuatro
cinco dos uno, directo, en la de Bogotá"* llega como *"…de 2000 pesos al 4521,
directo, en la de Bogotá"*: los números ya en cifras. Una nota de unos 6
segundos tarda cerca de 2 segundos en transcribirse.

Sin ayuda, Transcribe no conoce los nombres del negocio: en una prueba real
"chontico" salió como "chico", "Cantico" y "Chontico Díaz", y "el veinticinco
doce" como una fecha ("25/12"). Por eso el servidor:

1. usa un **vocabulario personalizado** con los nombres de las loterías y los
   productos;
2. **corrige** las deformaciones conocidas antes de mandar `transcripcion`
   ("Chonico", "Contico", "Cantico" → Chontico; "astrosol" → Astro Sol;
   "balo to" → Baloto). **El texto de `transcripcion` ya viene corregido**: es
   el que hay que mostrar;
3. atiende las notas de voz con el modelo más capaz, que interpreta lo que
   quede (por ejemplo, entiende "el 25/12" como el número 2512) y pregunta si
   algo no tiene sentido.

Aun así puede equivocarse con algún número o nombre. Por eso el agente sabe
que el mensaje vino por voz y repite el número al armar una compra. El
resumen de la compra y la confirmación en el modal de pago son dos controles
más.

---

## 7. `navegacion`

Igual que en `/chat` (`CONTRATO_FRONT.md` § 5): mismos `modulo`, un botón por
evento, sin navegar automáticamente, y no se ofrece la pantalla en la que ya
está. Diferencias:

- Puede llegar **en cualquier momento**, también en medio de una compra.
- Puede llegar `doble_play` (etiqueta "Ir a Doble Play"). Ya está en
  `navegacion-map.service.ts`.

---

## 8. Límite y texto

- **Límite:** el servidor suma el costo de cada conversación. Al pasar el
  tope, responde *"Esta conversación ya se extendió bastante… pulsa
  \"Limpiar\" o recarga la página."*. El widget necesita un botón para
  empezar de nuevo (sección 3).
- **Texto:** Markdown con negritas (`**…**`), viñetas con `•` o `- ` y saltos
  de línea. Mismo tratamiento que hoy: convertir negritas y saltos, escapando
  el resto del HTML.
- **Trato:** tú, con tono profesional (sin jerga ni emojis). Si el widget
  tiene textos propios (saludo, placeholders), conviene el mismo tono.

---

## 9. ⚠️ Cambios que afectan también a `/chat`

Se hicieron en código compartido, así que llegan a `/chat` con el próximo
despliegue del asistente.

### 9.1 Baloto: la Revancha va por apuesta — **rompe el chatbot actual**

La pantalla real cobra la Revancha por apuesta (confirmado con el negocio),
así que el formulario cambió:

```json
{
  "producto": "baloto",
  "apuestas": [
    { "numeros": ["06", "09", "17", "18", "20"], "superbalota": "05", "revancha": true,  "valor": 9000 },
    { "numeros": ["06", "07", "09", "17", "28"], "superbalota": "09", "revancha": false, "valor": 6000 }
  ],
  "valor": 15000
}
```

Ya **no** llega `revancha` en la raíz. Hoy `convertBalotoFormulario`
(`chatbot.component.ts`) lee `formulario.revancha`, que quedaría `undefined`,
**y la Revancha se perdería sin avisar**. Hay que actualizar:

- `BalotoFormularioPayload` (`chatbot-ai.types.ts`): `revancha` y `valor` en
  cada apuesta.
- `FillBalotoPayload` y `convertBalotoFormulario`: pasar la Revancha de cada
  apuesta.
- Lo que aplica la Revancha en la pantalla de Baloto, si hoy asume una sola.

### 9.2 Otros

| Cambio | Impacto en el front |
|---|---|
| Astro: máximo 4 apuestas por compra y signo `"todos"` | Que el prellenado de Astro acepte `"todos"` |
| Doble Play Regional vale $4.500 (antes el contrato decía $4.000) | Solo documentación |
| Chance Millonario y Doble Play: los 5 números nunca se repiten | Ninguno |
| Lotería `DORN` = Dorado Noche | Ninguno, si se mapea por `codigo`/`id` |
| Resultados: si la fecha pedida no tuvo sorteo, el texto muestra **los dos más cercanos** (el siguiente y el anterior), y el "¿gané?" compara con los dos | Ninguno: es texto en `delta`. Antes se mostraba solo el anterior, y un "¿gané?" llegó a decir "no tuvo premio" a un número que había ganado en el siguiente |

Ejemplo del texto nuevo de resultados (llega igual en `/chat`):

```
El miércoles 18/11/2026 no hubo sorteo de **LOTERIA QUINDIO**. Los más cercanos a esa fecha:
- **jueves 19/11/2026** — **LOTERIA QUINDIO**: **5130**, serie **046**
- **jueves 12/11/2026** — **LOTERIA QUINDIO**: **8395**, serie **194**
```

---

## 10. Cambios concretos en el chatbot del front

| Archivo | Cambio |
|---|---|
| `environments/*.ts` | `chatbotAgente` y `chatbotAgenteUrl` por ambiente (sección 10.1) |
| `constants/.../chatbot.api.constant.ts` | `URL_CHAT_V2 = ${chatbotAgenteUrl}/v2/chat` |
| `services/ai-chat.service.ts` | Método `chatStreamV2(mensaje, conversacionId, autenticado, modulo)` y otro para voz contra `/v2/chat/voz`; nuevos eventos en `normalizeEvent` (sección 4) |
| **Nuevo** grabador de voz | Web Audio → WAV 16 kHz mono → base64 (sección 6 bis) |
| `services/chatbot-ai.types.ts` | Eventos `conversacion`, `carrito`, `pago`; `SuperChanceFormularioPayload`; Baloto con Revancha por apuesta |
| `chatbot.component.ts` | Sin `getBienvenida` ni `aiHistory`/`usosModelo` en modo agente; guardar `conversacion_id` en `sessionStorage`; botón "Nueva conversación"; manejar `carrito` y `pago`; agregar `super_chance` a `buildFormularioAction` |
| **Nuevo** `services/agent-cart.service.ts` | Convierte el carrito del agente en ítems de `CartService` y abre el modal (sección 6) |
| Pantallas de producto | Exponer la función que arma su ítem del carrito (sección 6.3) |

### 10.1 Pruebas con el agente, producción con `/chat`

**Mientras se prueba, solo los ambientes de pruebas llaman al agente.
Producción sigue llamando a `POST /chat`, como hoy**, hasta que se decida
pasar.

Hoy los tres archivos de ambiente (`environment.ts`, `environment.dev.ts` y
`environment.prod.ts`) apuntan `chatbotApiUrl` al **mismo** asistente de
producción. Por eso hacen falta dos valores nuevos, uno de cada uno por
ambiente:

```ts
// environment.ts y environment.dev.ts (pruebas)
chatbotAgente: true,
chatbotAgenteUrl: '<URL del asistente de pruebas, la pasamos nosotros>',

// environment.prod.ts (producción): sigue igual que hoy
chatbotAgente: false,
chatbotAgenteUrl: '',
```

- Con `chatbotAgente: true`, el chatbot usa `POST ${chatbotAgenteUrl}/v2/chat`
  y todo lo de este documento.
- Con `chatbotAgente: false`, el chatbot sigue **exactamente como hoy**:
  `GET /bienvenida` y `POST ${chatbotApiUrl}/chat`, con menús y flujos.
- `chatbotApiUrl` **no se toca**: producción sigue apuntando a la misma URL.
- Si alguien llama `/v2/chat` contra el asistente de producción, recibe
  `404`: allá el agente está apagado.

La URL de pruebas (`chatbotAgenteUrl`) se la pasamos cuando el agente esté
desplegado en un ambiente de pruebas. Mientras tanto, se puede probar contra
el asistente corriendo en local (`http://localhost:8000`, sección 13).

Cuando se pase el agente a producción, basta con poner `chatbotAgente: true`
en `environment.prod.ts` con la URL que corresponda. El código de `/chat`
puede quedarse un tiempo como respaldo.

---

## 11. Por confirmar con el equipo de front

1. ¿Están de acuerdo con que el agente llene el carrito y abra el modal
   (sección 6), en vez de prellenar pantallas una por una?
2. ¿Modal automático con `pago` o botón "Ir a pagar" primero?
3. ¿Cómo distinguir en el carrito los ítems que agregó el agente (para
   reemplazarlos sin tocar los que la persona agregó a mano)?
4. ¿Es viable exponer la función que arma el ítem de cada pantalla?

---

## 12. Checklist

- [ ] **Antes del próximo despliegue del asistente:** Revancha de Baloto por
      apuesta (sección 9.1).
- [ ] Bandera `chatbotAgente` por ambiente: `true` en pruebas
      (`chatbotAgenteUrl` → `/v2/chat`), `false` en producción (sigue con
      `/chat`) (sección 10.1).
- [ ] Llamar `POST /v2/chat` con `fetch()`, sin token.
- [ ] Guardar el `conversacion_id` en `sessionStorage` y reenviarlo; botón
      "Nueva conversación"; borrarlo al cerrar sesión.
- [ ] No llamar `GET /bienvenida` ni mandar historial ni `usos_modelo`.
- [ ] Manejar `conversacion`, `delta`, `descartar`, `progreso`,
      `navegacion`, `formulario`, `carrito`, `pago`, `usage`, `error`, `done`.
- [ ] `carrito` como fuente de verdad; cada uno reemplaza al anterior.
- [ ] No navegar con cada `formulario`.
- [ ] Con `pago`: validar ubicación, reemplazar los ítems del agente,
      `updateCart` por compra, `markBotFlow()`, `openCart()`.
- [ ] Soportar `super_chance` (valor → `valorDirecto`, `product` 2072).
- [ ] Astro con `automatico: true` → ítem en modo Automático (número `'0'`,
      signo `null`, `isAutomatico: true`) (secciones 5.1 y 6.3).
- [ ] Mapear loterías por `codigo` o `id`.
- [ ] Mandar `autenticado` y `contexto.modulo` en cada petición.
- [ ] Notas de voz: botón de micrófono, grabar WAV 16 kHz mono (no
      `MediaRecorder`), `POST /v2/chat/voz`, mostrar `transcripcion` como
      mensaje de la persona, máximo 60 segundos.

---

## 13. Probarlo

El servicio trae un banco de pruebas en `http://localhost:8000` (con
`AGENTE_ACTIVO=true`). Con la casilla **"🤖 Agente (v2)"** usa `/v2/chat` y
pinta el `carrito` y el `pago` como tarjetas con su JSON crudo, que es lo que
recibiría el front. En ese modo también aparece el botón 🎤 para mandar notas
de voz.

```bash
curl -N -X POST http://localhost:8000/v2/chat \
  -H "Content-Type: application/json" \
  -d '{"mensaje": "hazme un astro sol de 2000 al 4521 con leo", "autenticado": true}'
```

Una conversación de prueba completa:

1. "hazme un astro sol de 2000 al 4521 con leo" → `formulario` + `carrito` (1)
2. "sí, también un chance directo de mil al 4521 en la de bogotá" → `formulario` + `carrito` (2)
3. "eso es todo, quiero pagar" → `pago` con las 2 compras y total $3.000
