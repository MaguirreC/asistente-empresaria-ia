"""El ciclo del agente: modelo ↔ herramientas, para un turno.

No sabe de SSE ni de WhatsApp: produce `Evento`s neutros y cada canal los
pinta a su manera (`main.py` los convierte en los mismos eventos SSE que ya
conoce el front: `delta`, `descartar`, `progreso`, `navegacion`, `usage`).

Lo que se conserva del bot actual, a propósito:
- **El modelo nunca redacta un resultado de lotería** (regla 6 del proyecto,
  bug #21). Si su respuesta da un número de sorteo, se reemplaza por la
  redacción en código (`texto_de_herramienta_para_usuario`) de lo que
  consultó. Si lo dio sin consultar, se le pide una vez que consulte; si ni
  así, se responde que no se pudo verificar. Sin `tool_choice` forzado: los
  modelos 5.5 lo rechazan con un 400.
- **Texto en vivo con `descartar`**: se emite mientras llega y, si resulta
  que era una vuelta intermedia (terminó pidiendo una herramienta), se manda
  a borrar. Cuando el turno pinta a resultado, no se transmite en vivo.
"""
import logging
import re
import unicodedata
from dataclasses import dataclass, field
from functools import lru_cache
from typing import Any, Iterator, Literal, NamedTuple

import anthropic
from anthropic import AnthropicBedrock, AnthropicBedrockMantle

from app import resultados_directos, verificacion
from app.agente import compras, modelos, pago, premios_astro, premios_chance, venta_cruzada
from app.agente.herramientas import (
    NOMBRE_HISTORICO,
    NOMBRE_HORARIO_ASTRO,
    NOMBRE_IR_A_PANTALLA,
    NOMBRE_PEDIR_AVANZADO,
    definiciones,
    etiqueta_progreso,
    horario_astro,
    resolver_pantalla,
)
from app.agente.memoria import Conversacion
from app.agente.prompt import bloque_system, contexto_del_turno
from app.bedrock import MENSAJE_RESULTADO_NO_VERIFICADO, BedrockError
from app.config import settings
from app.flujos.motor import formatear_pesos
from app.pricing import calcular_costo_usd
from app.resultados_directos import loterias_en
from app.tools import historico
from app.tools import execute_tool
from app.tools.resultados import texto_de_herramienta_para_usuario

logger = logging.getLogger(__name__)

MAX_VUELTAS = 6
# Con razonamiento adaptativo (Sonnet 5 en adelante) el modelo piensa antes de
# escribir: 2048 se queda corto en una respuesta con herramientas.
MAX_TOKENS = 8192
# Cacheamos a 1 hora: la escritura cuesta 2× el precio de entrada.
MULTIPLICADOR_ESCRITURA_1H = 2.0
# El historial se cachea a 5 minutos (1,25×): sirve dentro del mismo turno
# (cada vuelta de herramientas reenvía toda la conversación) y entre mensajes
# seguidos de la persona. Una hora para el historial costaría más de lo que
# ahorra: casi nunca se retoma una conversación después de 5 minutos.
MULTIPLICADOR_ESCRITURA_5M = 1.25
_CACHE_HISTORIAL = {"type": "ephemeral", "ttl": "5m"}


_NOTA_YA_LO_VIO = (
    "(Nota del sistema, no la menciones: la persona YA VIO lo que escribiste "
    "antes del botón. No lo repitas ni lo resumas: si no hay nada nuevo que "
    "decir, cierra con una sola frase corta.)"
)


def _con_cache(conversacion: list[dict]) -> list[dict]:
    """La conversación con un punto de caché en su último mensaje.

    Pasó: el system (unos 33 mil tokens) ya iba en caché, pero el historial
    no, y en cada vuelta de herramientas se cobraba completo a precio de
    entrada (17 % del gasto del agente del 20 al 29 nov 2026). Solo se
    marca el último mensaje (máximo 4 puntos de caché por petición), en una
    copia: lo guardado en la memoria queda igual.
    """
    if not conversacion:
        return conversacion
    *antes, ultimo = conversacion
    contenido = ultimo["content"]
    if isinstance(contenido, str):
        bloques = [{"type": "text", "text": contenido}]
    else:
        bloques = [
            b if isinstance(b, dict) else b.model_dump(exclude_none=True)
            for b in contenido
        ]
    if not bloques:
        return conversacion
    bloques[-1] = {**bloques[-1], "cache_control": _CACHE_HISTORIAL}
    return [*antes, {**ultimo, "content": bloques}]


def _costo_escritura_cache(uso) -> tuple[int, int]:
    """(tokens escritos a 1 hora, tokens escritos a 5 minutos)."""
    total = getattr(uso, "cache_creation_input_tokens", 0) or 0
    detalle = getattr(uso, "cache_creation", None)
    if detalle is None:
        return total, 0  # sin desglose: se estima con la tarifa más cara
    una_hora = getattr(detalle, "ephemeral_1h_input_tokens", 0) or 0
    cinco_min = getattr(detalle, "ephemeral_5m_input_tokens", 0) or 0
    return una_hora, cinco_min

MENSAJE_LIMITE = (
    "Esta conversación ya se extendió bastante. Para seguir atendiéndote bien, "
    "te pido que iniciemos una nueva: pulsa \"Limpiar\" o recarga la página."
)
MENSAJE_RECHAZO = (
    "Disculpa, con eso no te puedo ayudar. Si tienes una consulta sobre "
    "Facilísimo, con gusto te colaboro."
)
MENSAJE_TOPE = (
    "Estoy teniendo dificultades para completar tu consulta. ¿Podrías "
    "intentarlo de nuevo o contármelo de otra forma?"
)
_NOTA_CONSULTAR_RESULTADO = (
    "[Nota del sistema, no la escribió el usuario] Tu respuesta da un "
    "resultado de sorteo que no salió de `resultados_loteria`. Consulta la "
    "herramienta antes de responder; si no lo encuentras, dilo. No menciones "
    "esta nota ni te disculpes: la persona no la ve."
)


class Evento(NamedTuple):
    tipo: Literal[
        "texto", "descartar", "progreso", "navegacion", "formulario", "carrito", "pago",
        "costo", "modelo",
    ]
    valor: Any


def _plano(texto: str) -> str:
    plano = unicodedata.normalize("NFD", (texto or "").lower())
    return "".join(c for c in plano if unicodedata.category(c) != "Mn")


# Preguntas que nombran "gano", un número o un sorteo pero NO piden un
# resultado: cuánto se ganaría, a qué hora cierra, cómo se juega, o armar la
# compra. Pasó: "qué es el astro y cuánto me gano si le meto 2 mil" se tomó
# por "¿gané?" y el atajo contestó el resultado de ayer; después "hasta qué
# hora puedo jugarlo" y "armémelo con el 4521 signo leo" se tomaron por
# seguimientos del resultado y el agente nunca vio la conversación.
_NO_PIDE_RESULTADO = re.compile(
    r"\b(que es|como (funciona|se juega|juego)|cuanto (me )?(gano|ganaria|paga|pagan)|"
    r"ganaria|si (le )?(meto|juego|apuesto|pongo)|hasta que hora|a que hora|"
    r"horario|cierra|cierran|abierto|abierta|cuanto (es|son|vale|cuesta)|total|"
    r"arma|armame|armemelo|armelo|armela|jueguelo|juegueme|jugarlo|jugarla|"
    r"hagamelo|hagalo|dejelo|dejemelo|comprelo|comprar|listo|dale|de una|"
    # El histórico del último año (`historico_loteria`): "¿el 1238 ha
    # caído?", "¿cuál cae más?", "recomiéndame uno". No es un resultado de
    # un sorteo; si el atajo de resultados lo toma, contesta el último.
    r"alguna vez|ha caido|han caido|ha salido|han salido|"
    r"(cae|caen|cayo|sale|salen|salio) mas|mas (ha )?(cae|caen|cayo|sale|salen|salio|caido|salido)|"
    r"ultimo ano|en el ano|hace (un|1) ano|recomien\w*|recomenda\w*|historico|"
    r"estadistic\w*|frecuen\w*)\b"
)


_DIO_SU_NUMERO = resultados_directos._DIO_SU_NUMERO


def _pide_resultado(pregunta: str, recientes: list[str]) -> bool:
    """Como `verificacion.es_consulta_de_resultados`, pero el seguimiento
    corto ("y el sábado?") solo cuenta si lo anterior fue un resultado de
    verdad. Con la versión general, "en la luna" —respuesta a "¿Sol o
    Luna?" en una compra de Astro— contó como seguimiento de un resultado,
    porque el mensaje anterior listaba números y signos."""
    plano = _plano(pregunta)
    if _NO_PIDE_RESULTADO.search(plano) or modelos.senal(pregunta) == "compra":
        return False
    # Incluye las formas coloquiales de "¿gané?" ("cogí algo", "le pegué").
    if verificacion._PIDE_RESULTADO.search(plano) or resultados_directos._PREGUNTA_GANE.search(plano):
        return True
    # "Yo tengo el 1238" poco después de un resultado (en las últimas
    # respuestas, aunque la última haya sido "No logré entender…") es
    # preguntar si ganó. Pasó en una conversación por voz el 30 nov 2026.
    if _DIO_SU_NUMERO.search(plano) and any(
        resultados_directos._ES_RESULTADO.search(r) for r in recientes
    ):
        return True
    # Seguimiento corto: solo si lo ÚLTIMO fue un resultado redactado en
    # código. Con mirar palabras ("salieron al azar La Fantástica…" en el
    # resumen de un Chance Millonario) "cuánto es todo?" contó como pedir un
    # resultado, y el guardia hizo que el agente se disculpara por uno.
    return (
        len(pregunta.split()) <= verificacion.MAX_PALABRAS_SEGUIMIENTO
        and bool(recientes)
        and bool(resultados_directos._ES_RESULTADO.search(recientes[-1]))
    )


def _da_resultado(texto: str, turno: "_Turno", redactados: list[str]) -> bool:
    """Si hay que tratar la respuesta como un resultado (regla 6).

    Solo cuando el turno ES de resultados: la persona preguntó por uno, o el
    agente consultó `resultados_loteria`. Mirar solo el texto daba falsos
    positivos en cada compra y en cada explicación de premios ("si sale el
    4444…", "el 2111 con todos los signos"): se respondía "No pude verificar
    ese resultado" o el resultado de ayer a quien estaba comprando.
    """
    if not (redactados or turno.pide_resultado):
        return False
    # Lo del histórico ya lo redactó el código (`historico.py`).
    if turno.historico and not redactados:
        return False
    return verificacion.da_un_resultado(texto)


@dataclass
class _Turno:
    autenticado: bool
    modulo: str | None
    en_vivo: bool
    # La persona preguntó por un resultado (o sigue hablando de uno).
    pide_resultado: bool = False
    # (número, serie) que dio en este mensaje, para comparar con el resultado
    # que consulte el modelo. (None, None) si no dio ninguno.
    jugado: tuple = (None, None)
    # El mensaje de la persona (para saber si habló de la serie).
    pregunta: str = ""
    # El mismo dict de `Conversacion.compras`: lo confirmado de cada compra,
    # que sobrevive entre turnos (se guarda con la conversación).
    compras: dict = field(default_factory=dict)
    # Venta cruzada: lo ya ofrecido en la conversación (el mismo list de
    # `Conversacion.ofertas`), si ya se ofreció algo en ESTE turno (máximo
    # una oferta por respuesta), y si está prohibida por juego problemático.
    ofertas: list = field(default_factory=list)
    ofrecio: bool = False
    sin_venta: bool = False
    costo: float = 0.0
    navegaciones: list[dict] = field(default_factory=list)
    # Compras que quedaron listas en este turno, por referencia de apuesta:
    # (formulario para el front, resumen para el usuario). Misma referencia =
    # corrección: la nueva reemplaza a la anterior.
    formularios: dict[str, tuple[dict, str]] = field(default_factory=dict)
    # Lo que ya estaba en el carrito antes de este turno (copia): el cierre
    # muestra todas las compras de la conversación, no solo las nuevas.
    carrito_previo: dict = field(default_factory=dict)
    # Evento `pago` si la persona pidió pagar en este turno (`pago.py`).
    pago: dict | None = None
    # Bloques del histórico (recomendación, búsqueda de un número) redactados
    # en código: van antes de la frase del modelo.
    historico: list[str] = field(default_factory=list)
    # Todo lo que el asistente ya respondió en la conversación: un análisis
    # del histórico que ya está aquí no se repite (`historico.recomendar`).
    ya_dicho: str = ""

    def carrito_completo(self) -> dict[str, tuple[dict, str]]:
        """Carrito anterior + compras de este turno (estas reemplazan a las
        de la misma clave: son correcciones)."""
        previo = {k: (v["formulario"], v["resumen"]) for k, v in self.carrito_previo.items()}
        return {**previo, **self.formularios}


class _Escalar(Exception):
    """El modelo rápido pidió pasar la conversación al avanzado."""


@lru_cache(maxsize=1)
def _cliente(modelo: str = "") -> AnthropicBedrock | AnthropicBedrockMantle:
    """Mantle para los modelos que sirve (Sonnet 5, Haiku 4.5); el endpoint
    clásico (`bedrock-runtime`) para los perfiles de inferencia `us.`/
    `global.`. Pasó: Haiku 5.5 y Sonnet 5.5 daban 404 por Mantle pero
    responden por su perfil `us.anthropic.…` (verificado el 30 nov 2026, con
    streaming, herramientas, `effort` y caché de 1 h y 5 min)."""
    if modelo.startswith(("us.", "global.", "eu.", "apac.")):
        return AnthropicBedrock(aws_region=settings.aws_region)
    return AnthropicBedrockMantle(aws_region=settings.aws_region)


def responder(
    conv: Conversacion, texto: str, autenticado: bool, modulo: str | None,
    por_voz: bool = False,
) -> Iterator[Evento]:
    """Responde un turno y deja `conv` actualizada (sin guardarla).

    `por_voz`: el texto es la transcripción de una nota de voz (`voz.py`).
    """
    if conv.costo_usd >= settings.agente_costo_max_usd:
        logger.warning("Conversación %s cortada por costo (%.4f USD)", conv.id, conv.costo_usd)
        yield Evento("texto", MENSAJE_LIMITE)
        return

    recientes = [m["content"] for m in conv.mensajes if m["role"] == "assistant"][-3:]
    pide_resultado = _pide_resultado(texto, recientes)

    # Resultados y "¿gané?" que el código entiende por completo (qué lotería,
    # qué fecha, qué número y signo jugó) se responden en código, igual que en
    # `/chat`: la comparación con el número ganador es una cuenta exacta y el
    # modelo no la hace (reglas 1 y 6). Si el código no lo entiende, sigue el
    # modelo con su herramienta de resultados.
    if pide_resultado:
        directa = resultados_directos.responder(texto, recientes)
        if directa:
            logger.info("AGENTE conv=%s resultado resuelto en código, sin modelo", conv.id)
            yield Evento("texto", directa)
            yield Evento("modelo", "codigo")
            yield Evento("costo", 0.0)
            conv.mensajes.append({"role": "user", "content": texto})
            conv.mensajes.append({"role": "assistant", "content": directa})
            return

    eleccion = modelos.elegir(conv, texto)
    if por_voz and not eleccion.avanzado:
        # Una transcripción trae ruido ("con chico" por "con Chontico",
        # "el 25/12" por "el 2512") y casi nunca dispara las señales de
        # compra: Haiku las atendía con listas de preguntas. Sonnet las
        # interpreta mejor.
        eleccion = modelos.avanzado("voz")
    mensajes = conv.para_el_modelo() + [
        {"role": "user", "content": contexto_del_turno(
            texto, autenticado, modulo, por_voz, canal=conv.id.split(":", 1)[0])}
    ]
    jugado = resultados_directos._numero_jugado(texto)[:2] if pide_resultado else (None, None)
    turno = _Turno(
        autenticado=autenticado,
        modulo=modulo,
        en_vivo=not (loterias_en(texto)[0] or pide_resultado),
        pide_resultado=pide_resultado,
        jugado=jugado,
        pregunta=texto,
        compras=conv.compras,
        ofertas=conv.ofertas,
        carrito_previo=dict(conv.carrito),
        ya_dicho="\n".join(m["content"] for m in conv.mensajes if m["role"] == "assistant"),
        sin_venta=modelos.hay_senal_juego_problematico(
            [m["content"] for m in conv.mensajes if m["role"] == "user"] + [texto]
        ),
    )

    try:
        final = yield from _vueltas(eleccion, mensajes, turno)
    except _Escalar as e:
        logger.info("El modelo rápido pidió escalar: %s", e)
        eleccion = modelos.avanzado(f"pedido_por_modelo: {e}")
        turno.navegaciones.clear()
        turno.formularios.clear()
        turno.historico.clear()
        turno.pago = None
        final = yield from _vueltas(eleccion, mensajes, turno)

    logger.info(
        "AGENTE conv=%s modelo=%s motivo=%s costo_usd=%.5f formularios=%s",
        conv.id, eleccion.modelo, eleccion.motivo, turno.costo,
        [f.get("producto") for f, _ in turno.formularios.values()],
    )
    # Uno por compra NUEVA de este turno. El front de hoy espera uno solo por
    # respuesta: que acepte varios está por confirmar (CONTRATO_FRONT.md § 7.4).
    for formulario, _ in turno.formularios.values():
        yield Evento("formulario", formulario)
    if turno.formularios:
        # Y el carrito completo de la conversación, para que el front tenga
        # siempre todas las compras listas, no solo la última.
        for clave, (formulario, resumen) in turno.formularios.items():
            conv.carrito[clave] = {"formulario": formulario, "resumen": resumen}
        yield Evento("carrito", [v["formulario"] for v in conv.carrito.values()])
    for nav in turno.navegaciones:
        yield Evento("navegacion", nav)
    if turno.pago:
        # Va después de `carrito`: trae el carrito completo ya con lo de
        # este turno, y el front lo usa para llenar el carrito real.
        yield Evento("pago", turno.pago)
    yield Evento("modelo", eleccion.modelo)
    yield Evento("costo", turno.costo)

    conv.mensajes.append({"role": "user", "content": texto})
    if final:
        conv.mensajes.append({"role": "assistant", "content": final})
    conv.costo_usd += turno.costo
    if eleccion.avanzado:
        conv.turnos_avanzado = (
            conv.turnos_avanzado - 1
            if eleccion.motivo == "continuidad"
            else settings.agente_turnos_avanzado - 1
        )


def _vueltas(
    eleccion: modelos.Eleccion, mensajes: list[dict], turno: _Turno
) -> Iterator[Evento]:
    """Devuelve (vía `return`) el texto final que vio el usuario."""
    conversacion = list(mensajes)
    redactados: list[str] = []
    ya_se_corrigio = False
    # Texto escrito antes de un `ir_a_pantalla` que se conserva (ver abajo).
    previo = ""
    extra = {"output_config": {"effort": eleccion.esfuerzo}} if eleccion.esfuerzo else {}

    for _ in range(MAX_VUELTAS):
        with _traducir_errores(eleccion.modelo):
            with _cliente(eleccion.modelo).messages.stream(
                model=eleccion.modelo,
                max_tokens=MAX_TOKENS,
                system=bloque_system(),
                tools=definiciones(eleccion.avanzado),
                messages=_con_cache(conversacion),
                **extra,
            ) as stream:
                emitio = False
                for fragmento in stream.text_stream:
                    if turno.en_vivo:
                        emitio = True
                        yield Evento("texto", fragmento)
                respuesta = stream.get_final_message()

        uso = respuesta.usage
        cache_w = getattr(uso, "cache_creation_input_tokens", 0) or 0
        cache_r = getattr(uso, "cache_read_input_tokens", 0) or 0
        cache_1h, cache_5m = _costo_escritura_cache(uso)
        turno.costo += calcular_costo_usd(
            modelo=eleccion.modelo,
            input_tokens=uso.input_tokens,
            output_tokens=uso.output_tokens,
            cache_creation_input_tokens=cache_1h,
            cache_read_input_tokens=cache_r,
            multiplicador_escritura=MULTIPLICADOR_ESCRITURA_1H,
        ) + calcular_costo_usd(
            modelo=eleccion.modelo, input_tokens=0, output_tokens=0,
            cache_creation_input_tokens=cache_5m,
            multiplicador_escritura=MULTIPLICADOR_ESCRITURA_5M,
        )
        logger.info(
            "uso agente modelo=%s input=%s output=%s cache_write=%s cache_read=%s stop=%s",
            eleccion.modelo, uso.input_tokens, uso.output_tokens, cache_w, cache_r,
            respuesta.stop_reason,
        )

        if respuesta.stop_reason == "refusal":
            if emitio:
                yield Evento("descartar", None)
            yield Evento("texto", MENSAJE_RECHAZO)
            return MENSAJE_RECHAZO

        if respuesta.stop_reason == "tool_use":
            pedidos = [b for b in respuesta.content if b.type == "tool_use"]
            texto_antes = "".join(b.text for b in respuesta.content if b.type == "text").strip()
            # Lo escrito antes de una herramienta se borra: puede ser "voy a
            # consultar…" o un dato adelantado sin verificar. Pero si la única
            # herramienta es `ir_a_pantalla`, que no trae datos, ese texto se
            # queda: pasó que la disculpa ante un reclamo ("Lamento el
            # inconveniente…") iba antes del botón, se borraba, y la persona
            # molesta solo recibía "Abajo tienes el botón".
            conservado = bool(texto_antes) and all(
                b.name == NOMBRE_IR_A_PANTALLA for b in pedidos
            )
            if conservado:
                previo += texto_antes + "\n\n"
                if emitio:
                    yield Evento("texto", "\n\n")
            elif emitio:
                yield Evento("descartar", None)
                if previo:
                    # El descarte borra todo lo mostrado: se repone lo conservado.
                    yield Evento("texto", previo)

            escalar = next((b for b in pedidos if b.name == NOMBRE_PEDIR_AVANZADO), None)
            if escalar is not None:
                raise _Escalar((escalar.input or {}).get("motivo", "sin motivo"))

            etiqueta = next(
                (e for e in (etiqueta_progreso(b.name) for b in pedidos) if e), None
            )
            if etiqueta:
                yield Evento("progreso", etiqueta)

            botones_antes = len(turno.navegaciones)
            resultados = [
                {
                    "type": "tool_result",
                    "tool_use_id": b.id,
                    "content": _ejecutar(b.name, b.input or {}, turno, redactados),
                }
                for b in pedidos
            ]
            if conservado and len(turno.navegaciones) > botones_antes:
                # Ya escribió su respuesta y el botón salió: el turno termina
                # aquí. Pasó: la segunda llamada repetía lo ya escrito ("Para
                # la noche tienes Chontico Noche…" dos veces; "una vez dentro
                # lo encuentras…" y "cuando inicies sesión podrás ver…"), aun
                # con una nota pidiendo no repetir. De paso se ahorra una
                # llamada al modelo.
                final = previo.strip()
                if not turno.en_vivo:
                    yield Evento("texto", final)
                return final
            if conservado:
                # Sin botón (destino inválido o ya en esa pantalla): el modelo
                # sigue, pero lo escrito antes ya lo vio la persona.
                resultados.append({"type": "text", "text": _NOTA_YA_LO_VIO})
            conversacion.append({"role": "assistant", "content": respuesta.content})
            conversacion.append({"role": "user", "content": resultados})
            continue

        texto_final = "".join(b.text for b in respuesta.content if b.type == "text")
        if _da_resultado(texto_final, turno, redactados):
            if emitio:
                yield Evento("descartar", None)
            if redactados:
                texto = "\n\n".join(dict.fromkeys(redactados))
                yield Evento("texto", texto)
                return texto
            if not ya_se_corrigio:
                logger.warning("El agente dio un resultado sin consultar: se le pide consultar")
                ya_se_corrigio = True
                conversacion.append({"role": "assistant", "content": respuesta.content})
                conversacion.append({"role": "user", "content": _NOTA_CONSULTAR_RESULTADO})
                yield Evento("progreso", etiqueta_progreso("resultados_loteria"))
                continue
            yield Evento("texto", MENSAJE_RESULTADO_NO_VERIFICADO)
            return MENSAJE_RESULTADO_NO_VERIFICADO

        if turno.formularios or turno.historico:
            # Lo del histórico y el resumen de la compra (cifras, números,
            # loterías) los escribe el código, no el modelo: reglas 1 y 6 del
            # proyecto. El modelo solo pone el cierre. Se rehace el mensaje
            # entero para que esos bloques queden antes de ese cierre. Se
            # muestran TODAS las compras listas de la conversación, no solo
            # las de este mensaje.
            partes = list(dict.fromkeys(turno.historico))
            if turno.formularios:
                carrito = turno.carrito_completo()
                resumenes = "\n\n".join(r for _, r in carrito.values())
                if len(carrito) > 1:
                    total = sum(pago.total_de(f) for f, _ in carrito.values())
                    resumenes = (
                        f"**Tus compras listas ({len(carrito)}):**\n\n{resumenes}\n\n"
                        f"**Total de todo:** {formatear_pesos(total)}"
                    )
                partes.append(resumenes)
            completo = "\n\n".join([*partes, texto_final]).strip()
            if emitio:
                yield Evento("descartar", None)
            yield Evento("texto", completo)
            return completo

        if not turno.en_vivo:
            yield Evento("texto", previo + texto_final)
        return previo + texto_final

    logger.warning("El agente alcanzó el tope de %s vueltas", MAX_VUELTAS)
    yield Evento("texto", MENSAJE_TOPE)
    return MENSAJE_TOPE


def _ejecutar(nombre: str, entrada: dict, turno: _Turno, redactados: list[str]) -> str:
    # Las de `app/tools` ya se registran en `execute_tool`.
    if nombre in (NOMBRE_IR_A_PANTALLA, compras.NOMBRE_PREPARAR_COMPRA):
        logger.info("Herramienta del agente %s %s", nombre, entrada)
    if nombre == NOMBRE_HORARIO_ASTRO:
        return horario_astro()
    if nombre == pago.NOMBRE_IR_A_PAGAR:
        formularios = [f for f, _ in turno.carrito_completo().values()]
        evento, texto = pago.preparar(formularios, turno.autenticado)
        logger.info("Herramienta del agente %s: %s compras, evento=%s",
                    nombre, len(formularios), bool(evento))
        if evento:
            turno.pago = evento
        return texto
    if nombre == premios_astro.NOMBRE_CALCULAR_PREMIO_ASTRO:
        logger.info("Herramienta del agente %s %s", nombre, entrada)
        return premios_astro.calcular(entrada.get("valor"))
    if nombre == premios_chance.NOMBRE_CALCULAR_PREMIO_CHANCE:
        logger.info("Herramienta del agente %s %s", nombre, entrada)
        return premios_chance.calcular(entrada.get("valor"), entrada.get("objetivo"))
    if nombre == NOMBRE_HISTORICO:
        logger.info("Herramienta del agente %s %s", nombre, entrada)
        accion = entrada.get("accion")
        if accion == "recomendar":
            if turno.sin_venta:
                return (
                    "La persona mostró señales de juego problemático: no le "
                    "recomiendes números. Sugiérele con respeto una pausa."
                )
            bloque, texto = historico.recomendar(
                entrada.get("loteria"), entrada.get("dia"),
                cifras=entrada.get("cifras"), enfoque=entrada.get("enfoque"),
                # Lo de vueltas anteriores de ESTE turno también cuenta.
                ya_mostrado=turno.ya_dicho + "\n".join(turno.historico),
            )
        elif accion == "buscar_numero":
            bloque, texto = historico.buscar_numero(entrada.get("numero"), entrada.get("loteria"))
        else:
            return "accion debe ser 'recomendar' o 'buscar_numero'."
        if bloque:
            turno.historico.append(bloque)
        return texto
    if nombre == NOMBRE_IR_A_PANTALLA:
        nav, texto = resolver_pantalla(entrada.get("destino", ""), turno.autenticado, turno.modulo)
        if nav and nav not in turno.navegaciones:
            turno.navegaciones.append(nav)
        return texto
    if nombre == compras.NOMBRE_PREPARAR_COMPRA:
        producto = entrada.get("producto", "")
        clave_compra = f"{producto}:{entrada.get('apuesta') or '1'}"
        try:
            r = compras.preparar(
                producto, entrada.get("datos") or {}, turno.autenticado,
                previos=turno.compras.get(clave_compra),
            )
            if r.confirmados:
                turno.compras[clave_compra] = r.confirmados
        except Exception:
            logger.exception("Falló preparar_compra %s", entrada.get("producto"))
            return "No se pudo armar la compra en este momento. Ofrécele hacerlo en la pantalla del producto."
        if r.formulario:
            # Con referencia, la misma referencia corrige la compra anterior.
            # Sin referencia NUNCA se reemplaza: cada compra queda aparte. Pasó
            # con "el 5689 de 5 mil y el 689 a 3 cifras de 2 mil": el agente
            # no puso referencias, la segunda pisó a la primera y la persona
            # perdió una apuesta sin aviso. Una compra de más se ve y se quita
            # en la pantalla; una que se pierde, no.
            apuesta = str(entrada.get("apuesta") or "").strip()
            ref = f"{producto}:{apuesta}" if apuesta else f"sin_ref_{len(turno.carrito_completo()) + 1}"
            turno.formularios[ref] = (r.formulario, r.resumen)
            # Una sola oferta por CONVERSACIÓN (no por respuesta): en 227
            # turnos reales del 26-27 nov 2026, 55 respuestas cerraban con
            # una oferta y se sentía insistente.
            if not turno.sin_venta and not turno.ofrecio and not turno.ofertas:
                compradas = {clave.split(":")[0] for clave in turno.compras}
                sugerencia = venta_cruzada.sugerir(producto, r.formulario, turno.ofertas, compradas)
                if sugerencia:
                    turno.ofertas.append(sugerencia[0])
                    turno.ofrecio = True
                    logger.info("Venta cruzada: tras %s se ofrece %s", producto, sugerencia[0])
                    return r.texto + sugerencia[1]
        return r.texto
    resultado = execute_tool(nombre, entrada)
    if nombre == "resultados_loteria":
        # La misma consulta redactada en código; sale del caché de la fuente.
        redactado = texto_de_herramienta_para_usuario(
            loteria=entrada.get("loteria"), fecha=entrada.get("fecha"),
            jugado=turno.jugado[0], serie=turno.jugado[1],
            pregunta=turno.pregunta,
        )
        if redactado:
            redactados.append(redactado)
    return resultado


class _traducir_errores:
    """Convierte los errores del SDK en `BedrockError`, con un mensaje que se
    puede mostrar (mismo criterio que `app/bedrock.py`)."""

    def __init__(self, modelo: str) -> None:
        self.modelo = modelo

    def __enter__(self):
        return self

    def __exit__(self, tipo, e, _tb):
        if e is None:
            return False
        if isinstance(e, anthropic.NotFoundError):
            logger.error("Modelo no encontrado: %s", e)
            raise BedrockError(
                f"El modelo '{self.modelo}' no está disponible en '{settings.aws_region}'."
            ) from e
        if isinstance(e, anthropic.PermissionDeniedError):
            logger.error("Acceso denegado: %s", e)
            raise BedrockError("Sin acceso al modelo en Bedrock.") from e
        if isinstance(e, anthropic.RateLimitError):
            logger.warning("Throttling de Bedrock: %s", e)
            raise BedrockError(
                "Hay mucha demanda en este momento. Intente de nuevo en unos segundos."
            ) from e
        if isinstance(e, anthropic.APIConnectionError):
            logger.error("Fallo de conexión: %s", e)
            raise BedrockError("No se pudo conectar con el servicio de IA.") from e
        if isinstance(e, anthropic.APIStatusError):
            logger.error("Error de Bedrock status=%s: %s", e.status_code, e)
            raise BedrockError(f"Error del servicio de IA (HTTP {e.status_code}).") from e
        if isinstance(e, RuntimeError) and "credentials" in str(e).lower():
            logger.error("Sin credenciales AWS: %s", e)
            raise BedrockError("No se encontraron credenciales de AWS.") from e
        return False
