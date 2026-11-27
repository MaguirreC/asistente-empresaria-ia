# Pendientes de la base de conocimiento

Este archivo **no se le entrega al modelo**. Es la lista de vacíos y dudas que
hay que resolver con el negocio.

## 🟠 Abiertas

1. **Cupón en un carrito con varios productos.** Cada cupón está atado a un
   producto específico, pero en un mismo carrito se pueden llevar productos
   distintos (chance + recaudo, por ejemplo) y todo se paga con un solo medio.
   ¿Qué pasa si se quiere pagar con cupón un carrito mixto? ¿El cupón solo
   sirve si el carrito tiene únicamente ese producto?

- **Astro: ¿se le aplica IVA y retención como al chance?** En chance el
  premio se calcula sobre la apuesta sin IVA (÷ 1,19) y se retiene el 20 %
  sobre el umbral (`/chance/premio-config`). `astro.md` solo dice "42.000
  veces lo apostado". Mientras no se sepa, el agente da el valor bruto del
  plan y avisa de la retención sin calcularla (`app/agente/premios_astro.py`).
- **Chance Combinado 3 cifras: verificar en el simulador.** Directo 4 y 3,
  Combinado 4, Pata y Uña ya se compararon con el simulador de la pantalla;
  Combinado 3 no. Con $1.000 la calculadora del agente da $69.748.

- **Astro con signo "Todos": ¿qué paga?** Confirmado en la pantalla (25 nov
  2026) que existe y que cuesta el valor elegido, no 12 veces (`astro.md`).
  Falta saber el premio: ¿el plan de premios de `astro.md` aplica igual, se
  paga distinto, o el acierto de las 4 cifras con cualquier signo paga como
  "4 cifras + signo"? Mientras no se sepa, el asistente no debe prometer un
  premio para "Todos".

### Salidas de la revisión de analítica (20–25 nov 2026)

Preguntas reales que el asistente no supo responder o respondió mal. Mientras
no se resuelvan, el asistente dice que no tiene el dato y remite a servicio al
cliente.

2. **Promociones vigentes (el tema más preguntado).** Llegan usuarios por:
   la **rifa del televisor** ("me inscribí y no recibí el número para
   participar"), un **bono de $2.000 por registrarse** (algunos citan "hasta
   $200.000 por registrarte"), un **cupón de $2.000 para chance** por haber
   jugado (incluido "por hacer un Chance Millonario") y la **promo
   "aguinaldaza" hasta el 28 de noviembre**. Para cada una: ¿cómo se
   participa o se reclama, qué condiciones tiene, hasta cuándo va, llega
   como código o como cupón? Hoy `promociones-y-bonos.md` solo explica la
   diferencia código/cupón y remite a servicio al cliente. Ojo: las
   promociones cambian seguido; si se documentan, conviene que el área
   comercial las mantenga desde el panel admin.
3. **Giros, subsidios y "adulto mayor".** Varias personas preguntan si
   tienen un giro o un subsidio del gobierno (Colombia Mayor) y cuándo pagan.
   ¿Facilísimo o los puntos físicos de Red de Servicios del Quindío pagan
   giros o subsidios? ¿Cómo se consulta? Si no, ¿a dónde se les remite?
4. **¿Hay app para descargar?** ¿O solo es la página web? Si hay, ¿en qué
   tiendas y con qué nombre?
5. **Registro que no se puede finalizar.** Varios usuarios dicen que "no sale
   el botón de finalizar registro" o que "le pide un código opcional" (campo
   referido). ¿Es obligatorio en algún caso? ¿Qué causa que el botón no
   aparezca (algún campo mal diligenciado)?
6. **Activación de la cuenta.** "El correo de activación llega pero el enlace
   no funciona" y "Usuario inactivo apenas me registré". ¿El enlace vence?
   ¿Se puede pedir el reenvío desde la página o solo por servicio al
   cliente?
7. **"Mi número de identificación no existe" al apostar** (sobre todo Baloto
   / Betplay) estando ya registrado. ¿Qué lo causa y qué debe hacer el
   usuario?
8. **Nequi.** ¿Se puede pagar o recargar con Nequi (por PSE u otra vía)?
9. **Betplay.** Monto mínimo y máximo de recarga, y si "la transacción no
   pudo ser realizada" en Betplay tiene una causa típica.
10. **Compra pendiente que no se puede pagar.** Un usuario armó el carrito,
   se devolvió, la compra quedó "pendiente" y al pulsarla lo manda al chat.
   ¿Cómo se paga o se cancela una compra pendiente? (posible bug del front).

## 🟢 Revisión periódica

14. **Umbral de retención ($2.513.952).** Está atado a UVT y **cambia cada año**.
    Hay que revisarlo cada enero o el asistente dará una cifra desactualizada.

## ⚠️ Mantenimiento: contenido duplicado en el router

Las **opciones del menú rápido** (`_RESPUESTAS_MENU` en `app/router.py`) son
respuestas escritas a mano que **resumen** estos documentos, para poder
contestarlas sin gastar en el modelo. El modelo lee el `.md`; esas respuestas
no pasan por él.

**Si editas uno de estos documentos, revisa también el router:**

| Documento | Opción del menú |
|---|---|
| `registro-y-cuenta.md` | 1 · Cómo me registro |
| `premios.md` | 4 · Cómo reclamo un premio |
| `saldo-y-recargas.md` | 5 · Cómo recargo saldo |
| `pagos-y-transacciones.md` + `transacciones-declinadas.md` | 6 · Problema con una compra |
| `pqrs-y-contacto.md` | 7 · Contacto y PQRS |

Las opciones 2 y 3 (loterías y acumulados) no tienen este problema: salen de
herramientas en vivo, no de texto escrito.

## Regla mientras estos vacíos existan

El asistente **no debe inventar** ninguno de estos datos. Si le preguntan algo
que no está en la base de conocimiento, debe decir que no lo tiene y remitir al
canal de servicio al cliente.

---

## Resueltas (histórico)

- **Código de inicio de sesión.** `UserController.login()` no valida
  `codeLogin`; esa verificación solo existe en `/user/validate-login`, que el
  flujo actual no usa. El código es únicamente para restablecer la
  contraseña.
- **Directo 5 y Combinado 5** no existen actualmente en la página (aunque la
  ley los contempla). Eliminados de `chance-tradicional.md`.
- **Anulación de apuestas (chance y Baloto).** No se puede anular una
  apuesta ya hecha, en ninguno de los dos productos. Documentado en
  `chance-tradicional.md` y `baloto.md`.
- **Astro — premios excluyentes.** Al acertar las 4 cifras + signo, se paga
  SOLO el premio mayor (42.000×), no se acumula con los de 3 y 2 cifras.
  Documentado en `astro.md`.
- **Tiempo y forma de pago del premio.** Inmediato una vez se verifica la
  apuesta (en horario de oficina). Efectivo hasta $500.000 en cualquier
  punto; entre $500.000 y $9.000.000 en la oficina principal del municipio;
  más de $9.000.000 en la oficina principal de Armenia, por transferencia.
  Documentos: colilla + cédula (premios menores), + RUT y certificado
  bancario actualizados del último mes (premios de millones). Documentado en
  `premios.md`.
- **Caducidad del premio.** Un año desde la fecha del sorteo. Documentado en
  `premios.md`.
- **Puntos de venta.** Actualmente no hay forma de mostrarle al usuario el
  punto de venta más cercano (no existe listado ni buscador); posible mejora
  a futuro. Documentado en `premios.md`.
- **Estados de transacción.** Solo tres están en uso real: `PENDING`,
  `APPROVED` y `DECLINED` (documentados en `pagos-y-transacciones.md`).
  `REJECTED`, `FAILED` y `ERROR` ya no se usan.
- **Horario de atención.** Lunes a viernes 7:30 a.m.–12:30 m.d. y 1:30
  p.m.–5:00 p.m.; sábados 8:00 a.m.–12:00 m.d. Documentado en
  `pqrs-y-contacto.md`.
- **Súper Chance — "hasta dos veces por cada valor".** Hasta 2 apuestas por
  cada uno de los tres valores fijos ($4.500, $5.500, $6.000). Tabla de
  pagos en `otras-modalidades.md`.
- **Diferencia Doble Play Local vs. Regional.** Local: 3 cifras, solo
  Quindío, $4.000, acumulado desde $8.000.000. Regional: 4 cifras, eje
  cafetero (Armenia, Pereira, Manizales), $4.500, acumulado desde
  $487.394.958. Documentado en `otras-modalidades.md`.
- **Transparencia del sorteo.** Se envía un delegado como testigo/jurado,
  vigilado por Supersalud, con aval de Coljuegos. Documentado en
  `legal-y-juego-responsable.md`.
- **Montos de recarga de celular.** Mínimo $1.000, máximo $50.000.
  Documentado en `recargas-celular.md`.

- **Pick 3 / Pick 4 en chance (27 nov 2026):** la pantalla de chance deja jugar un número de 4 cifras en PICK 3 (y de 3 en PICK 4). ¿Es válido y cómo paga? Mientras no se confirme, el agente no los elige **al azar** cuando las cifras no cuadran (`compras._loteria_al_azar`); si la persona los pide por nombre, se respetan.
