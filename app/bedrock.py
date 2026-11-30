"""Cliente de Claude en Amazon Bedrock.

Usa el cliente oficial de Anthropic para Bedrock (Mantle), que expone la misma
API de mensajes que la API directa.
"""
import logging
from functools import lru_cache
from typing import Iterator, List, Literal, NamedTuple

import anthropic
from anthropic import AnthropicBedrockMantle

from app import verificacion
from app.config import settings
from app.embeddings import documentos_relevantes
from app.pricing import calcular_costo_usd
from app.prompts.system import SYSTEM_PROMPT
from app.schemas import Message
from app.resultados_directos import loterias_en
from app.tools import TOOL_DEFINITIONS, etiqueta_progreso, execute_tool
from app.tools.resultados import texto_de_herramienta_para_usuario

logger = logging.getLogger(__name__)

# Tope de vueltas del ciclo consulta -> herramienta -> respuesta. Evita que un
# modelo confundido quede pidiendo herramientas indefinidamente.
MAX_ITERACIONES_HERRAMIENTAS = 5

# Lo que se responde si, aun obligándolo a consultar la herramienta, el modelo
# sigue dando un número de resultado que no salió de ella. Mejor no dar el
# dato que dar uno falso: alguien puede creer que ganó (o que perdió).
MENSAJE_RESULTADO_NO_VERIFICADO = (
    "No pude verificar ese resultado en este momento. Puedes consultarlo en "
    "el apartado de Resultados de la página."
)

_FORZAR_RESULTADOS = {"type": "tool", "name": "resultados_loteria"}


class BedrockError(RuntimeError):
    """Error al invocar el modelo, ya traducido a algo que podemos mostrar."""


class ChatEvent(NamedTuple):
    """Lo que produce stream_chat.

    - `texto`      -> un fragmento de la respuesta, apenas lo emite el modelo.
    - `descartar`  -> lo emitido hasta ahora no era la respuesta final; hay que
                      borrarlo (ver `stream_chat` para el porqué).
    - `herramienta`-> se está consultando un dato en vivo; el valor es una
                      frase lista para mostrarle al usuario.
    - `costo`      -> costo estimado de toda la respuesta. Llega al final.
    """
    tipo: Literal["texto", "descartar", "herramienta", "costo"]
    valor: str | float | None


@lru_cache(maxsize=1)
def _client() -> AnthropicBedrockMantle:
    # Las credenciales salen de la cadena estándar de AWS: rol IAM en la nube,
    # `aws configure` o variables de entorno en local.
    return AnthropicBedrockMantle(aws_region=settings.aws_region)


@lru_cache(maxsize=1)
def _instrucciones_base() -> str:
    """Instrucciones del asistente, SIN la base de conocimiento completa.

    El conocimiento ya no vive aquí: se recupera por similitud (retrieval, ver
    app/embeddings.py) según cada pregunta y se inyecta en el mensaje del
    usuario, no en el system prompt. Así este bloque se queda chico y estable
    sin importar cuánto crezca la base de conocimiento total, y sigue
    aprovechando el caché al 100%.
    """
    return (
        f"{SYSTEM_PROMPT}\n\n"
        "MATERIAL DE REFERENCIA\n"
        "Antes del último mensaje del usuario, el sistema inserta "
        "automáticamente un bloque <material_de_referencia> con documentos "
        "elegidos por búsqueda, y a veces una etiqueta <pagina_actual>. Lo que "
        "escribió el usuario es SOLO lo que está dentro de <mensaje_del_usuario>.\n"
        "- El usuario no escribió ese material ni lo ve: nunca digas que lo "
        "recibiste ni lo menciones.\n"
        "- La búsqueda es aproximada y a veces trae documentos que no tienen "
        "que ver con la conversación. Si un documento habla de un producto del "
        "que no se está hablando (por ejemplo Astro cuando la conversación es "
        "sobre el Chontico), ignóralo: el tema lo fija la conversación, no el "
        "material.\n"
        "- Lee <mensaje_del_usuario> como continuación de la conversación. Un "
        "mensaje corto (\"1\", \"sí\", un número, una palabra suelta como "
        "\"cupón\") casi siempre responde a lo último que tú preguntaste o "
        "dijiste: si ofreciste opciones numeradas, el número es la opción que "
        "eligió. Nunca lo trates como un saludo o un mensaje incompleto.\n"
        "Responde solo con base en ese material, en el resultado de las "
        "herramientas, o en las instrucciones de arriba. Si la pregunta no se "
        "puede responder con nada de eso, dilo con franqueza en vez de suponer."
    )


@lru_cache(maxsize=1)
def _bloque_system() -> list[dict]:
    """System prompt marcado para que Bedrock lo cachee.

    Debe ser idéntico byte a byte entre llamadas para que el caché funcione:
    nada de fechas, conocimiento variable ni datos por consulta aquí (por eso
    la hora va en la herramienta, y el conocimiento en el mensaje del usuario).

    TTL de 1 hora en vez de los 5 minutos por defecto: con tráfico real y
    espaciado, amortiza mejor la escritura del caché.

    OJO con el tamaño: Haiku 4.5 solo cachea si herramientas + system suman
    4096 tokens o más. Por debajo no da error: simplemente nunca cachea
    (`cache_read=0` en el log "uso"). Pasó durante semanas; hoy (oct. 2026)
    suman ~4.300, así que recortar el prompt puede volver a apagarlo.
    """
    return [
        {
            "type": "text",
            "text": _instrucciones_base(),
            "cache_control": {"type": "ephemeral", "ttl": "1h"},
        }
    ]


_RECORDATORIO = (
    "<recordatorio>Escribe en español de Colombia, tratando de \"tú\": "
    "\"eliges\", \"ganas\", \"puedes\", \"tienes\"; nunca voseo (\"elegís\", "
    "\"ganás\", \"podés\", \"tenés\"). No inventes pantallas, secciones, botones, modalidades, "
    "reglas ni premios: si no está escrito en el material, no existe para ti. "
    "Si el usuario nombra algo que el material no trae, pregúntale a qué se "
    "refiere. Si quiere armar una apuesta, no se la armes tú: dile que escriba "
    "\"quiero hacer un chance\" (o el producto que quiera) y la aplicación lo "
    "guía paso a paso. Eres una ayuda, no un vendedor: no ofrezcas ni menciones "
    "productos que el usuario no pidió, y no cierres invitándolo a jugar o a "
    "elegir uno.</recordatorio>"
)


def _to_api_messages(
    messages: List[Message], modulo: str | None, conocimiento: str
) -> list[dict]:
    """Convierte los mensajes al formato de la API, agregando en el ÚLTIMO
    mensaje del usuario el conocimiento recuperado para esta pregunta y, si
    aplica, en qué módulo de compra está.

    Va en el mensaje del usuario y no en el system prompt a propósito: el
    system prompt tiene que ser idéntico byte a byte entre llamadas para que
    el caché funcione, y tanto el conocimiento relevante como el módulo
    cambian en cada consulta.

    Cada parte va en su propia etiqueta, y lo que escribió el usuario en
    <mensaje_del_usuario>, al final. Antes iba todo pegado como texto plano, y
    el modelo no distinguía qué había escrito el usuario: le respondía al
    material ("He recibido el material de referencia sobre recaudos, Astro…"),
    tomaba el tema del primer documento aunque no viniera al caso, y a un "1"
    que elegía una opción lo trataba como un saludo o un mensaje incompleto.
    """
    api_messages = [{"role": m.role, "content": m.content} for m in messages]
    if api_messages and api_messages[-1]["role"] == "user":
        partes = []
        if conocimiento:
            partes.append(f"<material_de_referencia>\n{conocimiento}\n</material_de_referencia>")
        if modulo:
            partes.append(f"<pagina_actual>{modulo}</pagina_actual>")
        if conocimiento:
            # Repite, pegado al mensaje, lo que el modelo más incumple. En el
            # system prompt solo no alcanzó: a mitad de conversación inventaba
            # modalidades ("Inverso", "Caballo"), secciones ("Mis cupones") y
            # armaba las apuestas él mismo.
            partes.append(_RECORDATORIO)
        if partes:
            partes.append(
                f"<mensaje_del_usuario>\n{api_messages[-1]['content']}\n</mensaje_del_usuario>"
            )
            api_messages[-1] = {**api_messages[-1], "content": "\n\n".join(partes)}
    return api_messages


# El turno anterior solo se arrastra si la pregunta es demasiado corta para
# valerse sola, y recortado. El puntaje léxico del retrieval es la FRACCIÓN de
# palabras de la consulta que aparecen en el documento: pegarle una respuesta
# larga diluye las palabras del usuario hasta volverlas insignificantes.
# Pasó de verdad — "las principales" perdió el documento del calendario de
# loterías porque quedó ahogada en la respuesta anterior del asistente.
MAX_CONTEXTO_ANTERIOR = 200   # caracteres
MAX_PALABRAS_PREGUNTA_CORTA = 6


def _texto_para_retrieval(messages: List[Message], modulo: str | None) -> str:
    """Qué se embebe para elegir los documentos relevantes.

    Siempre la última pregunta del usuario, más el módulo de compra si el
    front lo mandó. La respuesta anterior del asistente se suma **solo cuando
    la pregunta es corta** ("y esto cuánto cuesta?", "las principales"), que
    es cuando sola no dice de qué está hablando, y recortada para que dé
    contexto sin tapar lo que el usuario preguntó. Una pregunta completa se
    basta sola: arrastrarle el turno anterior solo le agrega ruido.
    """
    if not messages:
        return ""
    pregunta = messages[-1].content
    partes = []
    if modulo:
        partes.append(f"Tema: {modulo}.")
    es_corta = len(pregunta.split()) <= MAX_PALABRAS_PREGUNTA_CORTA
    if es_corta and len(messages) >= 2 and messages[-2].role == "assistant":
        partes.append(messages[-2].content[:MAX_CONTEXTO_ANTERIOR])
    partes.append(pregunta)
    return " ".join(partes)


def _ultima_pregunta(messages: List[Message]) -> str:
    for m in reversed(messages):
        if m.role == "user":
            return m.content if isinstance(m.content, str) else ""
    return ""


def stream_chat(messages: List[Message], modulo: str | None = None) -> Iterator[ChatEvent]:
    """Responde al usuario, consultando herramientas si el modelo las pide.

    El texto se emite **apenas lo produce el modelo**, para que el usuario vea
    la respuesta escribiéndose en vez de esperar en blanco. Medido: una
    respuesta larga tarda ~17 s en completarse; entregarla entera al final
    hacía parecer que el servicio estaba colgado.

    El problema que eso reabre: el modelo a veces escribe una respuesta y
    RECIÉN DESPUÉS llama a una herramienta para confirmar el dato, y luego la
    repite ya confirmada (el "mensaje duplicado"). Como no se puede saber de
    antemano si una vuelta va a terminar en herramienta, se emite el texto y,
    si resulta que era una vuelta intermedia, se avisa con un evento
    `descartar` para que el front borre lo que mostró. Enseguida va un evento
    `herramienta` con qué se está consultando, así el usuario ve progreso en
    lugar de un parpadeo.

    Al final entrega un evento "costo" con lo que costó TODA la respuesta,
    sumando las llamadas al modelo que hicieron falta (una consulta con
    herramienta implica dos: la que pide el dato y la que ya responde con él)
    y el retrieval del conocimiento relevante.

    **El modelo no redacta resultados de sorteo** (bug #21). Solo decide qué
    consultar. Si su respuesta final da un resultado (`verificacion`), se
    descarta y en su lugar se entrega la redacción hecha en código
    (`resultados.texto_para_usuario`) de la última consulta que hizo a
    `resultados_loteria` en este turno. Si dio un resultado SIN consultar,
    se repite la llamada obligándolo a consultar; y si ni así, se responde
    que no se pudo verificar. Cuando el turno pinta a resultado, además, no
    se transmite en vivo: el usuario nunca alcanza a ver el texto del modelo.
    """
    conocimiento = documentos_relevantes(_texto_para_retrieval(messages, modulo))
    conversacion = _to_api_messages(messages, modulo, conocimiento)
    costo_acumulado = 0.0

    pregunta = messages[-1].content
    recientes = [m.content for m in messages[:-1] if m.role == "assistant"][-3:]
    habla_de_loteria = bool(loterias_en(pregunta)[0])
    en_vivo = not (
        habla_de_loteria or verificacion.es_consulta_de_resultados(pregunta, recientes)
    )
    # Cada consulta a `resultados_loteria` de este turno, ya redactada para el
    # usuario: si el modelo termina dando un resultado, se entrega esto.
    resultados_redactados: list[str] = []
    forzar_resultados = False
    ya_se_forzo = False

    try:
        for _ in range(MAX_ITERACIONES_HERRAMIENTAS):
            extra = {"tool_choice": _FORZAR_RESULTADOS} if forzar_resultados else {}
            forzar_resultados = False
            # Sin `temperature` a propósito: los modelos nuevos rechazan los
            # parámetros de muestreo. El tono se controla desde el system prompt.
            with _client().messages.stream(
                model=settings.bedrock_model_id,
                max_tokens=settings.max_tokens,
                system=_bloque_system(),
                tools=TOOL_DEFINITIONS,
                messages=conversacion,
                **extra,
            ) as stream:
                # En vivo se emite sobre la marcha, no se acumula: es lo que
                # hace que el usuario vea la respuesta escribiéndose.
                emitio_texto = False
                for fragmento in stream.text_stream:
                    if en_vivo:
                        emitio_texto = True
                        yield ChatEvent("texto", fragmento)
                respuesta = stream.get_final_message()

            uso = respuesta.usage
            cache_write = getattr(uso, "cache_creation_input_tokens", 0)
            cache_read = getattr(uso, "cache_read_input_tokens", 0)
            costo_acumulado += calcular_costo_usd(
                modelo=settings.bedrock_model_id,
                input_tokens=uso.input_tokens,
                output_tokens=uso.output_tokens,
                cache_creation_input_tokens=cache_write,
                cache_read_input_tokens=cache_read,
            )

            # cache_read alto = el prefijo se está reutilizando y sale ~10x más
            # barato. Si sale siempre en 0, algo lo está invalidando.
            logger.info(
                "uso input=%s output=%s cache_write=%s cache_read=%s costo_usd=%.5f stop=%s",
                uso.input_tokens, uso.output_tokens, cache_write, cache_read,
                costo_acumulado, respuesta.stop_reason,
            )

            if respuesta.stop_reason != "tool_use":
                texto_final = "".join(
                    b.text for b in respuesta.content if b.type == "text"
                )
                # ¿Está dando un resultado? Se mira solo si viene al caso
                # (consultó resultados, el turno es de resultados o nombra una
                # lotería): una explicación de premios con un número de
                # ejemplo no debe disparar esto.
                da_resultado = verificacion.da_un_resultado(texto_final) and (
                    bool(resultados_redactados)
                    or not en_vivo
                    or bool(loterias_en(texto_final)[0])
                )
                if da_resultado:
                    if emitio_texto:
                        yield ChatEvent("descartar", None)
                    if resultados_redactados:
                        # El modelo eligió qué consultar; el texto es del
                        # código. TODAS las consultas, no solo la última: si
                        # pidió la semana día por día, mostrar solo el último
                        # día fue exactamente el error que vio un usuario.
                        logger.info(
                            "Resultado redactado en código (no por el modelo): %s consultas",
                            len(resultados_redactados),
                        )
                        unicos = list(dict.fromkeys(resultados_redactados))
                        yield ChatEvent("texto", "\n\n".join(unicos))
                        yield ChatEvent("costo", costo_acumulado)
                        return
                    logger.warning(
                        "El modelo dio un resultado SIN consultar la herramienta: %s",
                        "se responde que no se pudo verificar" if ya_se_forzo
                        else "se repite obligando a consultar resultados_loteria",
                    )
                    if not ya_se_forzo:
                        ya_se_forzo = forzar_resultados = True
                        yield ChatEvent("herramienta", etiqueta_progreso("resultados_loteria"))
                        continue
                    yield ChatEvent("texto", MENSAJE_RESULTADO_NO_VERIFICADO)
                    yield ChatEvent("costo", costo_acumulado)
                    return

                # Respuesta final sin resultados. En vivo ya se emitió
                # mientras llegaba; si no, se entrega ahora, entera.
                if not en_vivo:
                    yield ChatEvent("texto", texto_final)
                yield ChatEvent("costo", costo_acumulado)
                return

            # Vuelta intermedia. Si el modelo alcanzó a escribir algo, ese texto
            # NO es la respuesta buena (todavía no tiene el dato real), así que
            # se le pide al front que lo borre antes de seguir.
            if emitio_texto:
                yield ChatEvent("descartar", None)

            conversacion.append({"role": "assistant", "content": respuesta.content})
            pedidos = [b for b in respuesta.content if b.type == "tool_use"]

            # Se avisa qué se está consultando: es la espera más larga de todas
            # (implica una segunda llamada al modelo) y conviene que el usuario
            # vea que algo está pasando.
            if pedidos:
                yield ChatEvent("herramienta", etiqueta_progreso(pedidos[0].name))

            resultados = [
                {
                    "type": "tool_result",
                    "tool_use_id": bloque.id,
                    "content": execute_tool(bloque.name, bloque.input or {}),
                }
                for bloque in pedidos
            ]
            for bloque in pedidos:
                if bloque.name == "resultados_loteria":
                    # Misma consulta, redactada para el usuario. No vuelve a
                    # pedirle nada a la fuente: queda en el caché de arriba.
                    entrada = bloque.input or {}
                    redactado = texto_de_herramienta_para_usuario(
                        loteria=entrada.get("loteria"), fecha=entrada.get("fecha"),
                        pregunta=_ultima_pregunta(messages),
                    )
                    if redactado:
                        resultados_redactados.append(redactado)
            conversacion.append({"role": "user", "content": resultados})

        logger.warning("Se alcanzó el tope de %s iteraciones de herramientas",
                       MAX_ITERACIONES_HERRAMIENTAS)
        yield ChatEvent(
            "texto",
            "Estoy teniendo problemas para completar esta consulta. "
            "¿Puedes intentar de nuevo o preguntarlo de otra forma?",
        )
        yield ChatEvent("costo", costo_acumulado)

    except anthropic.NotFoundError as e:
        logger.error("Modelo no encontrado: %s", e)
        raise BedrockError(
            f"El modelo '{settings.bedrock_model_id}' no existe en la región "
            f"'{settings.aws_region}'. Revisa el ID exacto en la consola de Bedrock."
        ) from e
    except anthropic.PermissionDeniedError as e:
        logger.error("Acceso denegado: %s", e)
        raise BedrockError(
            "Sin acceso al modelo. Verifica que lo habilitaste en 'Model access', "
            "que enviaste los detalles del caso de uso que exige Anthropic, y que "
            "el rol IAM tiene permisos sobre Bedrock."
        ) from e
    except anthropic.RateLimitError as e:
        logger.warning("Throttling de Bedrock: %s", e)
        raise BedrockError("Hay mucha demanda en este momento. Intenta de nuevo en unos segundos.") from e
    except anthropic.APIConnectionError as e:
        logger.error("Fallo de conexión: %s", e)
        raise BedrockError(
            "No se pudo conectar con Bedrock. Revisa las credenciales de AWS y la región."
        ) from e
    except anthropic.APIStatusError as e:
        logger.error("Error de Bedrock status=%s: %s", e.status_code, e)
        raise BedrockError(f"Error del servicio de IA (HTTP {e.status_code}).") from e
    except RuntimeError as e:
        # El SDK lanza un RuntimeError plano cuando no encuentra credenciales AWS.
        if "credentials" in str(e).lower():
            logger.error("Sin credenciales AWS: %s", e)
            raise BedrockError(
                "No se encontraron credenciales de AWS. Configúralas con `aws configure` "
                "en local, o asigna un rol IAM al servicio en AWS."
            ) from e
        raise
