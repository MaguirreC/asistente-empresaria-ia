"""Registro de consultas: qué preguntan los usuarios y qué no se supo responder.

Existe para una sola cosa: **saber qué le falta al asistente**. Sin esto, la
base de conocimiento solo puede crecer adivinando. Con esto, se puede ordenar
por lo que la gente pregunta de verdad.

## Privacidad

Las preguntas pueden traer datos personales sin que el usuario lo piense
("mi cédula es...", "mi correo es..."). Guardarlas es tratamiento de datos
personales y le aplica la Ley 1581, la misma que documentamos en
`knowledge/legal-y-juego-responsable.md`. Por eso:

- Se **enmascara antes de guardar**: correos, documentos y teléfonos nunca
  llegan a la base.
- Los registros **expiran solos** (`TTL_DIAS`), no se acumulan para siempre.
- **No se guarda nada que identifique al usuario.** El servicio no recibe su
  identidad y conviene que siga así.

## Nunca puede romper una respuesta

Registrar es secundario: si DynamoDB falla, se anota en el log y ya. Un fallo
de analítica jamás debe hacerle perder la respuesta a un usuario.
"""
import csv
import io
import logging
import re
import time
import unicodedata
import uuid
from datetime import date, datetime, timedelta, timezone
from functools import lru_cache

import boto3
from botocore.config import Config
from botocore.exceptions import BotoCoreError, ClientError

from app import categorias
from app.config import settings

logger = logging.getLogger(__name__)

# Timeouts cortos y sin reintentos largos: esto corre después de haberle
# respondido al usuario, y no vale la pena sostener el worker por una métrica.
_CONFIG_BOTO = Config(
    connect_timeout=3, read_timeout=3, retries={"max_attempts": 2, "mode": "standard"}
)

# --- Enmascarado -----------------------------------------------------------
# Se aplica ANTES de guardar. Es deliberadamente agresivo: perder un dato de
# análisis es barato, guardar la cédula de alguien no.
_PATRONES_SENSIBLES: tuple[tuple[re.Pattern, str], ...] = (
    (re.compile(r"[\w\.\-\+]+@[\w\.\-]+\.\w+"), "[correo]"),
    # 6 dígitos o más: cubre cédulas (6-10), teléfonos (10) y tarjetas (16).
    # Por debajo de 6 quedan los números de chance (3-5 cifras), que sí
    # interesan para el análisis y no identifican a nadie.
    (re.compile(r"\b\d{6,}\b"), "[dato]"),
    # Fechas de nacimiento o de expedición del documento: en los registros
    # reales hay usuarios que las escriben creyendo que el chat los registra.
    # Solo años viejos (19xx, 200x): una fecha reciente suele ser la de un
    # sorteo ("resultados del 20/11/2026"), que sí interesa para el análisis.
    (re.compile(r"\b\d{1,2}[/\-.]\d{1,2}[/\-.](?:19\d{2}|200\d)\b"), "[fecha]"),
    # Palabras sueltas que mezclan letras y dígitos, de 6 caracteres o más,
    # con o sin símbolos: así se ven las contraseñas ("Abcd1984*"). Pasó en
    # producción, alguien pegó la suya. Se pierde algún "chance5000" de vez
    # en cuando, que es barato.
    (re.compile(r"(?<!\S)(?=\S*[A-Za-zÁÉÍÓÚáéíóúÑñ])(?=\S*\d)\S{6,}(?!\S)"), "[dato]"),
)


def enmascarar(texto: str) -> str:
    """Quita del texto lo que pueda identificar a una persona."""
    for patron, reemplazo in _PATRONES_SENSIBLES:
        texto = patron.sub(reemplazo, texto)
    return texto


# --- Detección de "no supo responder" --------------------------------------
# HEURÍSTICA, y por lo tanto imperfecta: el modelo no siempre redacta igual.
# Sirve para ORDENAR la revisión, no como una medida exacta. Como se guardan
# todas las preguntas igual, un falso negativo no pierde información: solo
# hace que esa pregunta no aparezca marcada en el panel.
_FRASES_SIN_RESPUESTA = (
    "no tengo esa informacion",
    "no tengo informacion",
    "no cuento con esa informacion",
    "no dispongo de esa informacion",
    "no tengo ese dato",
    "no tengo el dato",
    "no encontre esa informacion",
    "no puedo ayudarte con eso",
    "no tengo detalles sobre",
    "no tengo el detalle",
    "te recomiendo comunicarte con servicio al cliente",
    "comunicate con servicio al cliente para",
)


def _sin_tildes(texto: str) -> str:
    plano = unicodedata.normalize("NFD", texto.lower())
    return "".join(c for c in plano if unicodedata.category(c) != "Mn")


def parece_sin_respuesta(respuesta: str) -> bool:
    """Si la respuesta suena a "no lo sé". Aproximado, ver nota de arriba."""
    plano = _sin_tildes(respuesta)
    return any(frase in plano for frase in _FRASES_SIN_RESPUESTA)


# --- Escritura -------------------------------------------------------------
@lru_cache(maxsize=1)
def _tabla():
    recurso = boto3.resource(
        "dynamodb", region_name=settings.aws_region, config=_CONFIG_BOTO
    )
    return recurso.Table(settings.analitica_tabla)


def registrar(
    *,
    pregunta: str,
    respuesta: str,
    origen: str,
    accion: str | None = None,
    costo_usd: float = 0.0,
    documentos: list[str] | None = None,
    modulo: str | None = None,
    autenticado: bool = False,
    sesion_id: str | None = None,
) -> None:
    """Guarda una consulta. Nunca lanza excepciones.

    `origen` es "router" (resuelto en código, sin costo) o "modelo".
    `sesion_id` es el UUID anónimo de sesión que manda el front (ver
    `ChatRequest.sesion_id`): no identifica a nadie, solo permite contar
    usuarios únicos en `resumen()` sin guardar dato personal alguno.
    """
    if not settings.analitica_activa:
        return

    ahora = datetime.now(timezone.utc)
    try:
        _tabla().put_item(
            Item={
                # Partición por día: permite consultar un rango sin escanear
                # la tabla entera.
                "fecha": ahora.strftime("%Y-%m-%d"),
                "id": f"{ahora.isoformat()}#{uuid.uuid4().hex[:8]}",
                "pregunta": enmascarar(pregunta)[:500],
                "sin_respuesta": parece_sin_respuesta(respuesta),
                "origen": origen,
                "accion": accion or "-",
                # DynamoDB no acepta float; se guarda en millonésimas de dólar
                # como entero para no perder precisión.
                "costo_micro_usd": int(round(costo_usd * 1_000_000)),
                "documentos": documentos or [],
                "modulo": modulo or "-",
                "autenticado": autenticado,
                "sesion_id": sesion_id or "-",
                "ttl": int((ahora + timedelta(days=settings.analitica_dias_retencion)).timestamp()),
            }
        )
    except (BotoCoreError, ClientError, ValueError):
        # A propósito no se relanza: el usuario ya recibió su respuesta y una
        # métrica perdida no justifica ensuciarle la experiencia.
        logger.exception("No se pudo registrar la consulta en analítica")


# --- Lectura (para el panel del admin) -------------------------------------
def _items_del_dia(fecha: str) -> list[dict]:
    """Todos los registros de una fecha, paginando hasta agotarlos.

    La partición de la tabla es la fecha, así que esto es un `query` y no un
    `scan`: no recorre la tabla entera. Lo usan `resumen()` y `exportar_csv()`,
    que solo se diferencian en qué hacen con los ítems.
    """
    items: list[dict] = []
    ultimo = None
    tabla = _tabla()
    while True:
        kwargs = {
            "KeyConditionExpression": boto3.dynamodb.conditions.Key("fecha").eq(fecha)
        }
        if ultimo:
            kwargs["ExclusiveStartKey"] = ultimo
        resp = tabla.query(**kwargs)
        items.extend(resp.get("Items", []))
        ultimo = resp.get("LastEvaluatedKey")
        if not ultimo:
            break
    return items


class PeriodoInvalido(ValueError):
    """El rango pedido no tiene sentido (p. ej. `desde` posterior a `hasta`)."""


def fechas_del_periodo(
    dias: int = 7, desde: date | None = None, hasta: date | None = None
) -> list[str]:
    """Días (YYYY-MM-DD, del más viejo al más nuevo) que cubre el reporte.

    Sin `desde`/`hasta` son los últimos `dias` días, como siempre. Con un
    rango, se usa ese rango tal cual, pero recortado a lo que existe: nada
    después de hoy ni antes de la retención (los registros expiran solos, así
    que pedir más atrás solo devolvería días vacíos que parecen "cero uso").
    Si llega solo uno de los dos extremos, el otro se completa con `dias`.
    """
    hoy = datetime.now(timezone.utc).date()
    primero_retenido = hoy - timedelta(days=settings.analitica_dias_retencion - 1)

    if desde is None and hasta is None:
        dias = max(1, min(dias, settings.analitica_dias_retencion))
        hasta, desde = hoy, hoy - timedelta(days=dias - 1)
    elif desde is None:
        desde = hasta - timedelta(days=max(1, dias) - 1)
    elif hasta is None:
        hasta = min(hoy, desde + timedelta(days=max(1, dias) - 1))

    if desde > hasta:
        raise PeriodoInvalido("La fecha inicial no puede ser posterior a la final.")

    desde, hasta = max(desde, primero_retenido), min(hasta, hoy)
    if desde > hasta:
        raise PeriodoInvalido(
            f"Solo hay datos de los últimos {settings.analitica_dias_retencion} días."
        )
    return [
        (desde + timedelta(days=i)).strftime("%Y-%m-%d")
        for i in range((hasta - desde).days + 1)
    ]


def resumen(fechas: list[str]) -> dict:
    """Métricas agregadas de los días de `fechas` (ver `fechas_del_periodo`).

    Se consulta día por día (la partición es la fecha) y se agrega en memoria:
    con este volumen es más simple y barato que mantener contadores aparte.
    """

    por_dia: list[dict] = []
    sin_respuesta: list[dict] = []
    total = total_router = 0
    costo_micro = 0
    # `sesion_id` es el único dato que permite contar PERSONAS y no solo
    # consultas (ver `registrar`). Se separan dos sets porque autenticado y
    # anónimo son conteos distintos: alguien puede escribir varias preguntas
    # (varias filas) pero es una sola sesión, así que se cuenta una vez.
    sesiones_autenticadas: set[str] = set()
    sesiones_anonimas: set[str] = set()

    # Para qué usaron el asistente — ver `categorias.py`. Se clasifica aquí,
    # al leer, y no al guardar: así los registros viejos también quedan
    # categorizados y las reglas se pueden ajustar sin perder el histórico.
    por_intencion: dict[str, int] = {i: 0 for i in categorias.INTENCIONES}
    por_tema: dict[str, int] = {}
    # El cruce intención × tema es lo que de verdad responde la pregunta de
    # negocio: no basta con "22% son problemas", hace falta "de esos, la mitad
    # son de pagos".
    cruce: dict[str, dict[str, int]] = {i: {} for i in categorias.INTENCIONES}
    problemas: list[dict] = []

    for fecha in fechas:
        items = _items_del_dia(fecha)

        del_router = sum(1 for i in items if i.get("origen") == "router")
        costo_dia = sum(int(i.get("costo_micro_usd", 0)) for i in items)

        total += len(items)
        total_router += del_router
        costo_micro += costo_dia

        # Una sola pasada por los ítems del día: sesiones únicas, categoría y
        # las dos listas que lee el admin. Clasificar es barato, pero hacerlo
        # una vez por ítem y reusar el resultado evita repetirlo tres veces.
        intenciones_dia: dict[str, int] = {}
        for i in items:
            sid = i.get("sesion_id")
            if sid and sid != "-":
                (sesiones_autenticadas if i.get("autenticado") else sesiones_anonimas).add(sid)

            intencion, tema = categorias.clasificar(i)
            por_intencion[intencion] += 1
            intenciones_dia[intencion] = intenciones_dia.get(intencion, 0) + 1
            # Los registros sin tema identificable no entran al conteo por
            # tema: sumarlos como "-" solo produciría una barra enorme y
            # vacía que tapa las que sí dicen algo.
            if tema != categorias.SIN_TEMA:
                por_tema[tema] = por_tema.get(tema, 0) + 1
                cruce[intencion][tema] = cruce[intencion].get(tema, 0) + 1

            if intencion == categorias.PROBLEMA:
                problemas.append({
                    "fecha": fecha,
                    "pregunta": i.get("pregunta", ""),
                    "tema": tema,
                    "sin_respuesta": bool(i.get("sin_respuesta")),
                })

            if i.get("sin_respuesta"):
                sin_respuesta.append({
                    "fecha": fecha,
                    "pregunta": i.get("pregunta", ""),
                    "documentos": list(i.get("documentos") or []),
                    "modulo": i.get("modulo", "-"),
                    "intencion": intencion,
                    "tema": tema,
                })

        por_dia.append({
            "fecha": fecha,
            "consultas": len(items),
            "resueltas_por_router": del_router,
            "costo_usd": round(costo_dia / 1_000_000, 4),
            # Por día y no solo en el total: es lo que deja ver si el uso se
            # está moviendo de compra a soporte con el tiempo.
            "intenciones": intenciones_dia,
        })

    return {
        "dias": len(fechas),
        "desde": fechas[0],
        "hasta": fechas[-1],
        "total_consultas": total,
        "resueltas_por_router": total_router,
        # El dato que justifica la arquitectura: cuántas no costaron nada.
        "porcentaje_gratis": round(100 * total_router / total, 1) if total else 0.0,
        "costo_total_usd": round(costo_micro / 1_000_000, 4),
        "costo_promedio_usd": round(costo_micro / 1_000_000 / total, 5) if total else 0.0,
        # Personas distintas en el período, no consultas. Requiere que el
        # front mande `sesion_id`; las conversaciones sin ese campo no
        # aportan a este conteo (quedan reflejadas igual en `total_consultas`).
        "usuarios_unicos_autenticados": len(sesiones_autenticadas),
        "usuarios_unicos_anonimos": len(sesiones_anonimas),
        "usuarios_unicos_total": len(sesiones_autenticadas | sesiones_anonimas),
        "por_dia": por_dia,
        # --- Para qué usan el asistente ---------------------------------
        # `navegacion` (abrir el menú) va aparte de las intenciones reales, y
        # `otro` es lo que las reglas no supieron clasificar: si crece mucho,
        # es señal de que hay que ampliar `categorias.py`, no de que la gente
        # esté haciendo algo raro.
        "por_intencion": por_intencion,
        "por_tema": dict(sorted(por_tema.items(), key=lambda t: t[1], reverse=True)),
        "intencion_por_tema": {
            intencion: dict(sorted(temas.items(), key=lambda t: t[1], reverse=True))
            for intencion, temas in cruce.items()
            if temas
        },
        # Lo más útil del panel: qué preguntaron que no se supo responder.
        "preguntas_sin_respuesta": sorted(
            sin_respuesta, key=lambda p: p["fecha"], reverse=True
        )[:100],
        # El equivalente para soporte: qué se les está dañando a los usuarios.
        # Va aparte de `preguntas_sin_respuesta` porque son cosas distintas —
        # un problema bien respondido sigue siendo un problema que alguien
        # tuvo, y esa lista es la que sirve para arreglarlo en el producto.
        "preguntas_con_problema": sorted(
            problemas, key=lambda p: p["fecha"], reverse=True
        )[:100],
    }


# --- Exportación a CSV -----------------------------------------------------
# `resumen()` recorta sus listas a 100 filas porque es para pintar un panel.
# Esto es lo contrario: TODAS las consultas del período, una por fila, para
# analizarlas en Excel. Por eso va aparte y no como un campo más del resumen.

_COLUMNAS = (
    "fecha", "pregunta", "intencion", "tema", "origen", "accion", "modulo",
    "autenticado", "sin_respuesta", "costo_usd", "documentos",
)

# Excel y Google Sheets interpretan como FÓRMULA cualquier celda que empiece
# por uno de estos caracteres. Como la columna `pregunta` la escribe el
# usuario final, alguien podría guardar `=HYPERLINK(...)` en el chat y que se
# ejecute al abrir el reporte en el computador de un administrador. Es una
# inyección real, no teórica, y la comilla simple al frente la neutraliza:
# Excel la trata como texto y no la muestra.
_PELIGROSOS = ("=", "+", "-", "@", "\t", "\r")


def _celda(valor) -> str:
    """Texto ESCRITO POR EL USUARIO, listo para que Excel no lo tome por fórmula.

    Solo se aplica a `pregunta`. Las demás columnas las genera este código
    (acciones, módulos, fechas) y pasarlas por aquí solo ensuciaría el archivo:
    un módulo vacío se exportaría como `'-` en vez de `-`.
    """
    texto = "" if valor is None else str(valor)
    return "'" + texto if texto.startswith(_PELIGROSOS) else texto


def exportar_csv(fechas: list[str]):
    """Genera el CSV del período fila por fila.

    Es un generador y no un string a propósito: 90 días de consultas no tienen
    por qué caber en memoria de golpe, y así FastAPI lo va mandando mientras se
    arma. Se consulta un día por vez, igual que `resumen()`.

    Las preguntas salen ya enmascaradas desde la tabla (ver `registrar`), así
    que el archivo no contiene correos, cédulas ni teléfonos. Aun así es un
    export de lo que escribieron los usuarios: va detrás de la clave de
    administración, como el resto de `/analitica/*`.
    """
    buffer = io.StringIO()
    escritor = csv.writer(buffer, lineterminator="\n")

    def volcar() -> str:
        texto = buffer.getvalue()
        buffer.seek(0)
        buffer.truncate(0)
        return texto

    # BOM al principio: sin esto Excel en Windows abre el archivo en ANSI y
    # las tildes salen rotas ("informacián"). No afecta a nada más que lo lea.
    escritor.writerow(_COLUMNAS)
    yield "﻿" + volcar()

    for fecha in fechas:
        for item in _items_del_dia(fecha):
            intencion, tema = categorias.clasificar(item)
            escritor.writerow([
                item.get("fecha", fecha),
                _celda(item.get("pregunta", "")),
                intencion,
                tema,
                item.get("origen", ""),
                item.get("accion", "-"),
                item.get("modulo", "-"),
                "si" if item.get("autenticado") else "no",
                "si" if item.get("sin_respuesta") else "no",
                # Se guarda en millonésimas de dólar; aquí vuelve a USD.
                f"{int(item.get('costo_micro_usd', 0)) / 1_000_000:.6f}",
                " ".join(str(d) for d in (item.get("documentos") or [])),
            ])
        # Un `yield` por día, no por fila: mandar de a una llamada genera
        # muchísimos trozos diminutos y no gana nada.
        texto = volcar()
        if texto:
            yield texto
