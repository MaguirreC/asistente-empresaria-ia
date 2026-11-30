"""Resultados (números ganadores) de las loterías y sorteos, por fecha.

Fuente: el sitio público de resultados (resultados.facilisimo.co), el mismo
dominio de donde salen los acumulados. Una sola llamada trae TODOS los sorteos
de una fecha.

Toda la búsqueda se resuelve aquí, en código, y al modelo solo se le entrega el
resultado ya encontrado y formateado. Es la regla de siempre del proyecto: si
se puede calcular sin margen de error, no se le deja al modelo — y aquí hay
fechas, días de la semana y números de premio, que es justo donde ya se
equivocó antes.

## Cómo busca

Retrocede día a día desde la fecha pedida (por defecto hoy) hasta encontrar la
lotería, con un tope de `DIAS_HACIA_ATRAS`. Una sola regla cubre los dos casos:

- Las de sorteo **diario** (Chontico, Sinuano, Dorado...) aparecen hoy; si aún
  no sortearon, aparece la de ayer.
- Las **principales** (tradicionales, una vez por semana) aparecen al retroceder
  hasta su día: por eso el tope es de 8 días y no de 2.

Si tras ese recorrido no aparece, se dice que no se encontró. Nunca se inventa
un número ganador.
"""
import logging
import re
import time
import unicodedata
from datetime import datetime, timedelta
from typing import NamedTuple
from zoneinfo import ZoneInfo

import httpx

from app.config import settings

logger = logging.getLogger(__name__)

BOGOTA = ZoneInfo("America/Bogota")

# Medido: una fecha con resultados responde en ~0,4 s. En cambio una fecha
# todavía sin resultados (el día en curso, antes de que empiecen los sorteos)
# NO responde 404: deja la conexión colgada hasta que corta el timeout. Por eso
# el margen es corto — esperar más no traería nada, solo haría esperar al
# usuario.
TIMEOUT_SEGUNDOS = 8.0

# 8 días: cubre una semana completa, que es lo que necesita una lotería
# tradicional (sortea un solo día a la semana), más un día de margen.
DIAS_HACIA_ATRAS = 8

# Los resultados de un día YA CERRADO no cambian, así que se guardan sin
# vencimiento. Los de un día en curso sí cambian a medida que van sorteando.
CACHE_TTL_HOY_SEGUNDOS = 600  # 10 minutos

# Cuánto se recuerda que una fecha falló. Sin esto, mientras el día en curso no
# tenga resultados, CADA consulta volvería a esperar el timeout completo antes
# de pasar al día anterior.
CACHE_TTL_FALLO_SEGUNDOS = 300  # 5 minutos

# fecha (dd-mm-yyyy) -> (momento en que se guardó, sorteos, si es definitiva)
#
# `definitiva` significa que la foto se tomó con esa fecha YA CERRADA, así que
# no le falta ningún sorteo y puede guardarse sin vencimiento. Se guarda con la
# entrada y no se deduce después comparando contra la fecha de hoy: una foto
# tomada durante el día en curso está incompleta para siempre, aunque mañana
# esa fecha ya sea pasada. Pasó en producción — alguien consultó el 01/09 a las
# 20:09, Cruz Roja sorteaba a las 21:50, y al día siguiente esa foto sin Cruz
# Roja se servía como definitiva: el resultado existía en la fuente y el
# asistente respondía que no lo encontraba.
_cache: dict[str, tuple[float, list[dict], bool]] = {}

# fecha (dd-mm-yyyy) -> momento en que falló
_fallos: dict[str, float] = {}

_NOMBRES_DIA = ["lunes", "martes", "miércoles", "jueves", "viernes", "sábado", "domingo"]

# Palabras que el usuario escribe pero que no distinguen una lotería de otra.
# "lotería" tiene que estar aquí: si no, "la lotería del chontico" no encontraría
# "CHONTICO DIA", que no lleva esa palabra en el nombre.
_PALABRAS_VACIAS = {
    "loteria", "loterias", "sorteo", "sorteos", "resultado", "resultados",
    "del", "de", "la", "el", "los", "las", "un", "una", "y", "que",
}


class _SinDatos(Exception):
    """No se pudo consultar la fuente de resultados."""


def _normalizar(texto: str) -> str:
    """Minúsculas y sin tildes. La ñ de 'Antioqueñita' queda como n, y el
    usuario que escribe con o sin tilde encuentra lo mismo."""
    plano = unicodedata.normalize("NFD", (texto or "").lower())
    return "".join(c for c in plano if unicodedata.category(c) != "Mn")


def _palabras(texto: str) -> list[str]:
    return [
        p for p in re.findall(r"[a-z0-9]+", _normalizar(texto))
        if p not in _PALABRAS_VACIAS
    ]


def _coincide(consulta: str, nombre_loteria: str) -> bool:
    """Si lo que escribió el usuario identifica a esa lotería.

    Cada palabra buscada debe aparecer en el nombre. Se acepta que una sea
    prefijo de la otra (con 4 letras o más) porque la fuente trae nombres
    recortados: "EXTRA DE COLOM" tiene que encontrarse con "extra de colombia".
    """
    buscadas = _palabras(consulta)
    if not buscadas:
        return False
    del_nombre = _palabras(nombre_loteria)

    for palabra in buscadas:
        if any(
            palabra == p
            or (len(palabra) >= 4 and p.startswith(palabra))
            or (len(p) >= 4 and palabra.startswith(p))
            for p in del_nombre
        ):
            continue
        return False
    return True


def _consultar(fecha: str) -> list[dict]:
    """Todos los sorteos de esa fecha (formato dd-mm-yyyy)."""
    respuesta = httpx.get(
        settings.resultados_sorteos_url,
        params={"fecha": fecha},
        timeout=TIMEOUT_SEGUNDOS,
    )
    respuesta.raise_for_status()
    datos = respuesta.json()

    if str(datos.get("estado")).lower() != "true":
        raise ValueError(f"El sitio de resultados respondió estado={datos.get('estado')}")

    return datos.get("sorteos") or []


def _sorteos_de(fecha: str, es_hoy: bool) -> list[dict]:
    """Sorteos de esa fecha, desde el caché cuando se puede."""
    guardado = _cache.get(fecha)
    if guardado is not None:
        momento, sorteos_guardados, definitiva = guardado
        vigente = definitiva or (time.monotonic() - momento) < CACHE_TTL_HOY_SEGUNDOS
        if vigente:
            return sorteos_guardados

    # Si esta fecha acaba de fallar, no se vuelve a intentar: se ahorra el
    # timeout completo y se pasa derecho al día anterior.
    fallo = _fallos.get(fecha)
    if fallo is not None and (time.monotonic() - fallo) < CACHE_TTL_FALLO_SEGUNDOS:
        if guardado is not None:
            return guardado[1]
        raise _SinDatos(f"La fecha {fecha} falló hace poco")

    try:
        sorteos = _consultar(fecha)
    except (httpx.HTTPError, ValueError) as e:
        logger.error("Fallo consultando resultados del %s: %s", fecha, e)
        _fallos[fecha] = time.monotonic()
        if guardado is not None:
            return guardado[1]
        raise _SinDatos from e

    _fallos.pop(fecha, None)
    # Solo es definitiva si la fecha ya estaba cerrada al consultarla. Con el
    # día en curso se guarda con vencimiento: la siguiente consulta pasado el
    # TTL la vuelve a traer, ya completa, y ahí sí queda definitiva.
    _cache[fecha] = (time.monotonic(), sorteos, not es_hoy)
    return sorteos


def _premio(sorteo: dict) -> str:
    """Una línea con el resultado, ya formateada.

    El campo `serie` no significa lo mismo en todos los juegos: en Astro es el
    signo zodiacal, en los sorteos que no manejan serie llega como "*". Se
    resuelve aquí para que el modelo no tenga que interpretarlo.
    """
    nombre = sorteo.get("nombre_loteria") or "sin nombre"
    numero = sorteo.get("numero_ganador") or "no informado"
    serie = (sorteo.get("serie") or "").strip()

    if "astro" in _normalizar(nombre):
        extra = f" — signo: {serie}" if serie and serie != "*" else ""
    elif serie and serie != "*":
        extra = f" — serie: {serie}"
    else:
        extra = ""
    return f"- {nombre}: {numero}{extra}"


def _fecha_legible(fecha_dt: datetime, hoy: datetime) -> str:
    """'jueves 30/07/2026 (hoy)'. El día de la semana se calcula en código:
    el modelo ya se equivocó antes deduciéndolo de la fecha numérica."""
    dias = (hoy.date() - fecha_dt.date()).days
    if dias == 0:
        cuando = " (hoy)"
    elif dias == 1:
        cuando = " (ayer)"
    else:
        cuando = ""
    return f"{_NOMBRES_DIA[fecha_dt.weekday()]} {fecha_dt.strftime('%d/%m/%Y')}{cuando}"


_DIAS_SEMANA = {
    "lunes": 0, "martes": 1, "miercoles": 2, "jueves": 3,
    "viernes": 4, "sabado": 5, "domingo": 6,
}


_MESES = {
    "enero": 1, "febrero": 2, "marzo": 3, "abril": 4, "mayo": 5, "junio": 6,
    "julio": 7, "agosto": 8, "septiembre": 9, "setiembre": 9, "octubre": 10,
    "noviembre": 11, "diciembre": 12,
}

# "hace 3 días", "hace una semana", "la semana pasada"
_HACE = re.compile(r"\bhace\s+(\d+|un|una|dos|tres)\s+(dia|dias|semana|semanas)\b")
_CANTIDADES = {"un": 1, "una": 1, "dos": 2, "tres": 3}


def _fecha_con_dia_del_mes(texto: str, hoy: datetime) -> datetime | None:
    """'el 3 de octubre', 'octubre 3', 'el sábado 3', 'el 3'.

    Así lo dice la gente, y antes no se entendía: el modelo terminaba
    inventando la fecha ("el sábado 3" -> 03/08/2026). Sin mes, es el día 3
    más reciente que ya pasó; con mes y sin año, el de este año salvo que
    caiga en el futuro (igual que `_parsear_fecha` con dd-mm). Si además
    nombró el día de la semana, se ignora: el número manda, y la herramienta
    responde con el día de la semana real calculado.
    """
    plano = _normalizar(texto)
    numeros = re.findall(r"\b(\d{1,2})\b", plano)
    if len(numeros) != 1:
        return None
    dia = int(numeros[0])
    meses = [_MESES[p] for p in re.findall(r"[a-z]+", plano) if p in _MESES]
    if len(meses) > 1 or not 1 <= dia <= 31:
        return None

    if meses:
        try:
            return _anio_probable(hoy.replace(month=meses[0], day=dia), hoy)
        except ValueError:
            return None  # 31 de un mes que no lo tiene
    else:
        # Este mes, o hacia atrás hasta encontrar un mes que tenga ese día.
        candidatos = []
        anio, mes = hoy.year, hoy.month
        for _ in range(3):
            candidatos.append((anio, mes))
            anio, mes = (anio, mes - 1) if mes > 1 else (anio - 1, 12)

    for anio, mes in candidatos:
        try:
            fecha = hoy.replace(year=anio, month=mes, day=dia)
        except ValueError:
            continue  # 31 de un mes que no lo tiene
        if fecha.date() <= hoy.date():
            return fecha
    return None


def _fecha_relativa(texto: str, hoy: datetime) -> datetime | None:
    """'hoy', 'ayer', 'anteayer' o un día de la semana ('el viernes', 'el
    viernes pasado'), resueltos contra la fecha de hoy en Bogotá.

    Se calcula aquí porque el modelo no puede: no sabe qué día es hoy y tiene
    prohibido deducirlo. Antes, "y del viernes pasado" terminaba en que el
    asistente le pedía al usuario la fecha exacta, o en que el modelo
    inventaba una (pidió el miércoles 30/09 por "el viernes pasado").

    Un día de la semana es el más reciente que ya pasó: "el viernes" dicho un
    lunes es el de hace 3 días. Dicho el mismo viernes es hoy, salvo que diga
    "pasado" o "anterior", que entonces es el de hace una semana.
    """
    palabras = re.findall(r"[a-z]+", _normalizar(texto))
    if not palabras:
        return None
    if "anteayer" in palabras or "antier" in palabras or (
        "antes" in palabras and "ayer" in palabras
    ):
        return hoy - timedelta(days=2)
    if "ayer" in palabras:
        return hoy - timedelta(days=1)
    if "hoy" in palabras:
        return hoy

    plano = _normalizar(texto)
    hace = _HACE.search(plano)
    if hace:
        cantidad = hace.group(1)
        n = int(cantidad) if cantidad.isdigit() else _CANTIDADES[cantidad]
        return hoy - timedelta(days=n * (7 if hace.group(2).startswith("semana") else 1))
    if "semana" in palabras and ("pasada" in palabras or "anterior" in palabras) and not any(
        p in _DIAS_SEMANA for p in palabras
    ):
        return hoy - timedelta(days=7)

    dias = {_DIAS_SEMANA[p] for p in palabras if p in _DIAS_SEMANA}
    if len(dias) != 1:
        return None
    atras = (hoy.weekday() - dias.pop()) % 7
    if atras == 0 and ("pasado" in palabras or "anterior" in palabras):
        atras = 7
    return hoy - timedelta(days=atras)


def _parsear_fecha(texto: str | None, hoy: datetime) -> datetime | None:
    """Acepta dd-mm-yyyy, dd/mm/yyyy, yyyy-mm-dd, dd-mm (sin año), o una
    fecha relativa en palabras (ver `_fecha_relativa`). None si no se entiende.

    El caso sin año es el normal: el usuario casi nunca lo dice ("el 11 de
    agosto"), y el modelo no tiene forma confiable de saber qué año es "hoy"
    salvo que se lo digamos — dejarlo adivinar el año llevó a resultados de
    años pasados (y días de la semana equivocados) pedidos como si fueran de
    este año. Por eso se resuelve aquí: año actual, y si esa fecha cae en el
    futuro, se asume que es del año anterior (ej. pedir "25 de diciembre" en
    enero se refiere a la Navidad que ya pasó, no a una futura).
    """
    if not texto:
        return hoy
    limpio = texto.strip().replace("/", "-")
    for formato in ("%d-%m-%Y", "%Y-%m-%d"):
        try:
            return datetime.strptime(limpio, formato).replace(tzinfo=BOGOTA)
        except ValueError:
            continue
    try:
        sin_anio = datetime.strptime(limpio, "%d-%m")
    except ValueError:
        # En palabras. El día del mes va ANTES que el día de la semana: en
        # "el sábado 3" lo que identifica la fecha es el 3. Salvo "hace 3
        # días", donde el número es una cantidad y no un día del mes.
        if _HACE.search(_normalizar(texto)):
            return _fecha_relativa(texto, hoy)
        return _fecha_con_dia_del_mes(texto, hoy) or _fecha_relativa(texto, hoy)
    return _anio_probable(sin_anio.replace(year=hoy.year, tzinfo=BOGOTA), hoy)


# Una fecha sin año que cae hasta este tanto en el futuro es de ESTE año (y
# todavía no se ha jugado): "el 20 de octubre" dicho el 7 de octubre no es
# el de hace un año. Más lejos, es del año pasado: "el 25 de diciembre"
# dicho en enero es la Navidad que ya pasó.
DIAS_FUTURO_MISMO_ANIO = 60


def _anio_probable(candidata: datetime, hoy: datetime) -> datetime:
    if (candidata.date() - hoy.date()).days > DIAS_FUTURO_MISMO_ANIO:
        return candidata.replace(year=hoy.year - 1)
    return candidata



class Busqueda(NamedTuple):
    """Lo que se encontró, sin redactar: lo usan las dos redacciones de abajo.

    `estado`:
      - "ok"            -> `sorteos` trae el resultado, del día `encontrada`.
      - "no_encontrado" -> se revisó la fuente y esa lotería no aparece.
      - "sin_fuente"    -> no se pudo consultar la fuente.
      - "futura"        -> pidió una fecha que todavía no llega.
    """
    estado: str
    loteria: str | None
    pedida: datetime | None   # la fecha que pidió el usuario, si dijo una
    encontrada: datetime | None
    sorteos: list[dict]
    dias_consultados: int = 0
    # Si pidió una fecha sin sorteo: el sorteo SIGUIENTE más cercano, ya
    # jugado, como (día, sorteos). `sorteos` es el anterior.
    posterior: tuple[datetime, list[dict]] | None = None


def buscar(loteria: str | None, fecha: datetime | None) -> Busqueda:
    """Busca en la fuente. `fecha` None = el sorteo más reciente.

    Con lotería, retrocede día a día desde la fecha hasta encontrarla (ver
    docstring del módulo). Sin lotería, todos los sorteos de esa fecha.
    """
    hoy = datetime.now(BOGOTA)
    inicio = fecha or hoy
    if inicio.date() > hoy.date():
        return Busqueda("futura", loteria, fecha, None, [])

    if not loteria or not _palabras(loteria):
        try:
            sorteos = _sorteos_de(inicio.strftime("%d-%m-%Y"), inicio.date() == hoy.date())
        except _SinDatos:
            return Busqueda("sin_fuente", None, fecha, None, [])
        estado = "ok" if sorteos else "no_encontrado"
        return Busqueda(estado, None, fecha, inicio, sorteos, 1)

    # Se cuentan los días que SÍ se pudieron consultar: que falle uno (el día
    # en curso suele no tener resultados todavía) no debe hacernos decir "no
    # se pudo consultar" cuando en realidad revisamos la semana entera y esa
    # lotería no aparece. Son dos respuestas muy distintas para el usuario.
    dias_consultados = 0
    for atras in range(DIAS_HACIA_ATRAS):
        dia = inicio - timedelta(days=atras)
        try:
            sorteos = _sorteos_de(dia.strftime("%d-%m-%Y"), dia.date() == hoy.date())
        except _SinDatos:
            continue
        dias_consultados += 1
        encontrados = [s for s in sorteos if _coincide(loteria, s.get("nombre_loteria", ""))]
        if encontrados:
            logger.info(
                "Resultado de %r encontrado en %s (%s días atrás)",
                loteria, dia.strftime("%d-%m-%Y"), atras,
            )
            posterior = _buscar_posterior(loteria, inicio, hoy) if fecha and atras else None
            return Busqueda(
                "ok", loteria, fecha, dia, encontrados, dias_consultados, posterior
            )

    if dias_consultados == 0:
        return Busqueda("sin_fuente", loteria, fecha, None, [])
    return Busqueda("no_encontrado", loteria, fecha, None, [], dias_consultados)


# Pasó: "el Quindío de hace 8 días" (miércoles 18/11, no juega) respondió el
# jueves 12/11, el anterior, y no el jueves 19/11, que estaba a un día y era
# además el último. Por eso, cuando la fecha pedida no tuvo sorteo, también
# se busca hacia adelante unos días (sin pasar de hoy) y se dan los dos.
DIAS_HACIA_ADELANTE = 3


def _buscar_posterior(loteria: str, pedida: datetime, hoy: datetime):
    for adelante in range(1, DIAS_HACIA_ADELANTE + 1):
        dia = pedida + timedelta(days=adelante)
        if dia.date() > hoy.date():
            return None
        try:
            sorteos = _sorteos_de(dia.strftime("%d-%m-%Y"), dia.date() == hoy.date())
        except _SinDatos:
            continue
        encontrados = [s for s in sorteos if _coincide(loteria, s.get("nombre_loteria", ""))]
        if encontrados:
            return dia, encontrados
    return None


DIAS_DE_UNA_SEMANA = 7


def buscar_ultimos_dias(loteria: str, dias: int = DIAS_DE_UNA_SEMANA) -> tuple[list[Busqueda], int]:
    """Todos los sorteos de esa lotería en los últimos `dias` días (hoy
    incluido), el más reciente primero. Devuelve también cuántos días se
    pudieron consultar, para distinguir "no jugó" de "no se pudo consultar".

    Para "el chontico de la última semana": `buscar` trae UN sorteo (el más
    reciente desde una fecha), y lo que se pide son todos los de la semana.
    """
    hoy = datetime.now(BOGOTA)
    encontrados: list[Busqueda] = []
    consultados = 0
    for atras in range(dias):
        dia = hoy - timedelta(days=atras)
        try:
            sorteos = _sorteos_de(dia.strftime("%d-%m-%Y"), dia.date() == hoy.date())
        except _SinDatos:
            continue
        consultados += 1
        del_dia = [s for s in sorteos if _coincide(loteria, s.get("nombre_loteria", ""))]
        if del_dia:
            encontrados.append(Busqueda("ok", loteria, None, dia, del_dia, consultados))
    return encontrados, consultados


def _otro_dia(b: Busqueda) -> bool:
    """Pidió una fecha concreta y lo encontrado es de un día anterior."""
    return (
        b.pedida is not None
        and b.encontrada is not None
        and b.encontrada.date() != b.pedida.date()
    )


# --- Redacción para el USUARIO ---------------------------------------------
# Esto es lo que ve el usuario cuando se le da un resultado, salga por la vía
# directa (`app/resultados_directos.py`) o por el modelo (que solo decide qué
# consultar: su texto se reemplaza por este, ver `bedrock.stream_chat`). Un
# premio es lo último que se le puede dejar redactar al modelo: la lotería, la
# fecha, el número y la serie salen tal cual de la fuente, en un solo lugar.

ENLACE_RESULTADOS = "Puedes verlo también en el apartado de Resultados de la página."


def _linea_usuario(sorteo: dict) -> str:
    nombre = sorteo.get("nombre_loteria") or "Sin nombre"
    numero = sorteo.get("numero_ganador") or "no informado"
    serie = (sorteo.get("serie") or "").strip()
    if "astro" in _normalizar(nombre):
        extra = f", signo **{serie}**" if serie and serie != "*" else ""
    elif serie and serie != "*":
        extra = f", serie **{serie}**"
    else:
        extra = ""
    return f"**{nombre}**: **{numero}**{extra}"


_SERIE_EN_TEXTO = re.compile(r", serie \*\*[^*]*\*\*")
_PIDE_SERIE = re.compile(r"\bseries?\b", re.IGNORECASE)


def sin_serie(texto: str, pregunta: str = "") -> str:
    """Quita la serie del resultado ("**4898**, serie **332**" → "**4898**")
    salvo que la persona hable de la serie. Pedido el 30 nov 2026: casi
    nadie la necesita y alarga el texto y el audio. El signo de Astro (que
    viene en el mismo campo) no se toca: va como ", signo **…**"."""
    if _PIDE_SERIE.search(pregunta or ""):
        return texto
    return _SERIE_EN_TEXTO.sub("", texto)


def texto_para_usuario(b: Busqueda) -> str:
    """El resultado redactado para el usuario. Sin modelo de por medio."""
    hoy = datetime.now(BOGOTA)
    nombre = f"'{b.loteria}'" if b.loteria else "esa fecha"

    if b.estado == "futura":
        return (
            f"El {_fecha_legible(b.pedida, hoy)} todavía no ha llegado, así que no "
            f"hay resultado."
        )
    if b.estado == "sin_fuente":
        return f"No pude consultar los resultados en este momento. {ENLACE_RESULTADOS}"
    if b.estado == "no_encontrado":
        if b.loteria is None:
            return (
                f"Todavía no hay resultados publicados para el "
                f"{_fecha_legible(b.pedida or hoy, hoy)}. {ENLACE_RESULTADOS}"
            )
        desde = f" antes del {_fecha_legible(b.pedida, hoy)}" if b.pedida else ""
        return (
            f"No encontré resultados de {nombre} en los {b.dias_consultados} días"
            f"{desde} que revisé. {ENLACE_RESULTADOS}"
        )

    cuando = _fecha_legible(b.encontrada, hoy)
    partes = []
    if _otro_dia(b) and b.posterior:
        oficial = " y ".join(dict.fromkeys(s.get("nombre_loteria", "") for s in b.sorteos))
        dia_post, sorteos_post = b.posterior
        filas = [
            f"- **{_fecha_legible(dia, hoy)}** — {_linea_usuario(s)}"
            for dia, sorteos in ((dia_post, sorteos_post), (b.encontrada, b.sorteos))
            for s in sorteos
        ]
        return (
            f"El {_fecha_legible(b.pedida, hoy)} no hubo sorteo de **{oficial}**. "
            f"Los más cercanos a esa fecha:\n" + "\n".join(filas)
        )
    if _otro_dia(b):
        oficial = " y ".join(dict.fromkeys(s.get("nombre_loteria", "") for s in b.sorteos))
        partes.append(
            f"El {_fecha_legible(b.pedida, hoy)} no hubo sorteo de **{oficial}**. "
            f"El más reciente antes de esa fecha fue el del **{cuando}**:"
        )
    elif b.loteria is None:
        partes.append(f"Resultados del **{cuando}**:")
    else:
        partes.append(f"Resultado del **{cuando}**:")

    lineas = [_linea_usuario(s) for s in b.sorteos]
    if len(lineas) == 1:
        partes.append(lineas[0])
    else:
        partes.append("\n".join(f"- {l}" for l in lineas))
    return "\n".join(partes)


def texto_varias_para_usuario(titulo: str, busquedas: list[Busqueda]) -> str:
    """Varias loterías, cada una con SU fecha en la misma línea.

    Para "las principales de la última semana": cada una juega un día
    distinto, así que un solo encabezado de fecha (como `texto_para_usuario`)
    las mostraría todas como si fueran del mismo día.
    """
    hoy = datetime.now(BOGOTA)
    if all(b.estado == "sin_fuente" for b in busquedas):
        return f"No pude consultar los resultados en este momento. {ENLACE_RESULTADOS}"

    lineas = []
    for b in busquedas:
        if b.estado == "ok":
            cuando = _fecha_legible(b.encontrada, hoy)
            lineas.extend(f"- {_linea_usuario(s)} — {cuando}" for s in b.sorteos)
        elif b.estado == "no_encontrado":
            lineas.append(
                f"- {b.loteria.capitalize()}: sin resultado en los últimos "
                f"{b.dias_consultados} días"
            )
        else:
            lineas.append(f"- {b.loteria.capitalize()}: no se pudo consultar")
    return f"{titulo}\n" + "\n".join(lineas)


# --- ¿Gané? -----------------------------------------------------------------
# Comparar el número del usuario con el ganador es una cuenta exacta: se hace
# aquí, nunca el modelo. Las reglas son las de `knowledge/chance-tradicional.md`
# (tabla "Modalidades y premios") — si el negocio cambia una regla allá, hay
# que cambiarla aquí también. Qué modalidades aplican depende de cuántas
# cifras jugó: con 4 cifras se juega Directo 4 o Combinado 4, con 3 cifras
# Directo 3 o Combinado 3, con 2 Pata y con 1 Uña.
#
# A propósito NO dice "ganaste" ni "perdiste": solo si coincide o no en cada
# modalidad. El usuario sabe cómo jugó; el asistente no. Y un billete de
# lotería tiene premios menores según el plan de cada lotería, que no
# tenemos: ahí no se puede afirmar que no ganó.


def coincidencias_chance(jugado: str, ganador: str) -> list[tuple[str, bool]] | None:
    """[(modalidad, coincide)] para el número jugado. None si no aplica (el
    ganador no es de 4 cifras, como Pick 3, o el jugado no es de 1 a 4)."""
    if not (jugado.isdigit() and ganador.isdigit() and len(ganador) == 4):
        return None
    if len(jugado) == 4:
        return [
            ("Directo 4 (las 4 cifras en orden)", jugado == ganador),
            ("Combinado 4 (las 4 cifras en cualquier orden)", sorted(jugado) == sorted(ganador)),
        ]
    if len(jugado) == 3:
        return [
            ("Directo 3 (las 3 últimas cifras en orden)", jugado == ganador[-3:]),
            (
                "Combinado 3 (las 3 últimas cifras en cualquier orden)",
                sorted(jugado) == sorted(ganador[-3:]),
            ),
        ]
    if len(jugado) == 2:
        return [("Pata (las 2 últimas cifras en orden)", jugado == ganador[-2:])]
    if len(jugado) == 1:
        return [("Uña (la última cifra)", jugado == ganador[-1])]
    return None


SIGNOS_ASTRO = (
    "aries", "tauro", "geminis", "cancer", "leo", "virgo", "libra",
    "escorpion", "sagitario", "capricornio", "acuario", "piscis",
)


def _sin_tildes(texto: str) -> str:
    plano = unicodedata.normalize("NFD", (texto or "").lower())
    return "".join(c for c in plano if unicodedata.category(c) != "Mn").strip()


def _comparacion_astro(
    jugado: str, signo: str | None, nombre: str, cuando: str, ganador: str, signo_ganador: str
) -> tuple[str, str | None]:
    """(texto, premio) comparando con las reglas de Astro (`astro.md`).

    Antes se comparaba con las reglas del chance y se respondía "Combinado 4:
    coincide" a un Astro, que no tiene combinado y donde el signo cuenta.
    Los premios son excluyentes: solo se reporta el mayor. `premio` es
    "cifras+signo", "solo_cifras" (acertó cifras sin el signo, o no dijo el
    signo), "todos" (jugó "Todos los signos": su pago no está confirmado) o
    None.
    """
    encabezado = f"Comparé tu número **{jugado}**" + (
        f" (signo **{signo.capitalize() if signo != 'todos' else 'Todos los signos'}**)"
        if signo else ""
    ) + f" con **{nombre}** del {cuando}, que fue **{ganador}**, signo **{signo_ganador}**:"
    if not (len(jugado) == 4 and jugado.isdigit() and len(ganador) == 4):
        return (
            f"{encabezado}\n- En Astro siempre se juega un número de 4 cifras: "
            f"no puedo compararlo automáticamente.", None
        )
    niveles = (
        ("Las 4 cifras en orden", jugado == ganador),
        ("Las 3 últimas cifras en orden", jugado[-3:] == ganador[-3:]),
        ("Las 2 últimas cifras en orden", jugado[-2:] == ganador[-2:]),
    )
    acierto = next((n for n, c in niveles if c), None)
    if acierto is None:
        return f"{encabezado}\n- No coincide en las cifras que dan premio.", None
    lineas = [f"- {acierto}: ✅ **coincide**"]
    if signo is None:
        lineas.append(
            f"- Signo: para el premio también debe coincidir; el ganador fue "
            f"**{signo_ganador}**. Revisa el de tu tiquete."
        )
        return f"{encabezado}\n" + "\n".join(lineas), "solo_cifras"
    if signo == "todos":
        lineas.append("- Signo: jugaste **Todos los signos**, que incluye el ganador.")
        return f"{encabezado}\n" + "\n".join(lineas), "todos"
    mismo = signo == _sin_tildes(signo_ganador)
    lineas.append(f"- Signo: {'✅ **coincide**' if mismo else 'no coincide'}")
    return f"{encabezado}\n" + "\n".join(lineas), ("cifras+signo" if mismo else None)


def _misma_serie(jugada: str, ganadora: str) -> bool | None:
    """Si la serie coincide ("03" y "003" son la misma). None si la ganadora
    no es una serie numérica (Astro trae el signo, otros traen "*")."""
    if not (jugada.isdigit() and ganadora.isdigit()):
        return None
    return int(jugada) == int(ganadora)


def texto_comparacion(
    jugado: str, busquedas: list[Busqueda], serie: str | None = None,
    signo: str | None = None,
) -> str | None:
    """Compara el número del usuario (y su serie, si la dio) con los
    resultados ya mostrados, y cierra con UNA sola conclusión. None si no hay
    ningún resultado.

    La serie solo cuenta para el billete de lotería: el premio mayor exige
    número Y serie (`knowledge/loteria-tradicional-billetes.md`). En el
    chance no juega.
    """
    hoy = datetime.now(BOGOTA)
    partes = []
    chance = billete_mayor = solo_numero = False
    # Si la fecha pedida no tuvo sorteo se mostraron los dos más cercanos (el
    # siguiente y el anterior): se compara con los dos. Pasó: el 5130 era el
    # ganador del jueves 19/11, se comparó solo con el del 12/11 y la
    # respuesta fue "no tuvo premio".
    sorteos = [
        (s, _fecha_legible(dia, hoy))
        for b in busquedas if b.estado == "ok"
        for dia, del_dia in ((b.posterior or (None, [])), (b.encontrada, b.sorteos))
        for s in del_dia
    ]
    if not sorteos:
        return None
    tuyo = f"**{jugado}**" + (f" con serie **{serie}**" if serie else "")
    astro_premios: list[str] = []
    # Corto a propósito (30 nov 2026: "mucho texto y audio, que no explique
    # tanto"): solo si ganó o no, en qué modalidad y dónde cobrar. Antes se
    # listaba cada modalidad con su explicación entre paréntesis y un cierre
    # largo sobre billetes; con la respuesta hablada eran 39 segundos.
    filas: list[tuple[str, str, list[str], str | None]] = []
    for s, cuando in sorteos:
        nombre = s.get("nombre_loteria") or "Sin nombre"
        ganador = (s.get("numero_ganador") or "").strip()
        serie_ganadora = (s.get("serie") or "").strip()
        if "ASTRO" in nombre.upper():
            # En Astro el campo `serie` trae el signo ganador.
            texto, premio = _comparacion_astro(
                jugado, signo, nombre, cuando, ganador, serie_ganadora
            )
            partes.append(texto)
            if premio:
                astro_premios.append(premio)
            continue
        modalidades = coincidencias_chance(jugado, ganador)
        if modalidades is None:
            partes.append(f"Con **{nombre}** no puedo compararlo automáticamente.")
            continue
        # "Directo 4 (las 4 cifras en orden)" → "Directo 4".
        ganadas = [m.split(" (")[0] for m, c in modalidades if c]
        chance = chance or bool(ganadas)
        billete = None
        misma = _misma_serie(serie, serie_ganadora) if serie else None
        if misma is not None:
            mayor = misma and jugado == ganador
            billete_mayor = billete_mayor or mayor
            solo_numero = solo_numero or (jugado == ganador and not misma)
            billete = "mayor" if mayor else ("numero" if jugado == ganador else "no")
        filas.append((nombre, cuando, ganadas, billete))

    if serie and filas:
        # Con serie es un billete: el chance no viene al caso.
        chance = False
        if not (billete_mayor or solo_numero):
            partes.append(
                f"Tu {tuyo} no ganó el premio mayor. Mira los premios menores "
                f"en Resultados."
            )
        filas = []
    if len(filas) == 1:
        _, _, ganadas, _ = filas[0]
        partes.append(
            f"✅ Tu {tuyo} **ganó** en chance: {', '.join(ganadas)}."
            if ganadas else f"Tu {tuyo} no ganó en chance."
        )
    elif filas:
        partes.append(f"Tu {tuyo}:\n" + "\n".join(
            f"- **{nombre}** ({cuando}): "
            + (f"✅ **ganó** en {', '.join(ganadas)}" if ganadas else "no ganó")
            for nombre, cuando, ganadas, _ in filas
        ))

    cierre = []
    solo_astro = all("ASTRO" in (s.get("nombre_loteria") or "").upper() for s, _ in sorteos)
    if "cifras+signo" in astro_premios:
        cierre.append(
            "En Astro, con las cifras y el signo que coinciden, **tiene premio** "
            "(se paga solo el mayor nivel que acierte). Confírmalo con tu "
            "tiquete; el premio se cobra en un punto de venta."
        )
    if "todos" in astro_premios:
        cierre.append(
            "Con **Todos los signos**, el número coincide, pero cuánto paga un "
            "premio jugado así no lo tengo confirmado: consúltalo con servicio "
            "al cliente."
        )
    if "solo_cifras" in astro_premios:
        cierre.append(
            "Las cifras coinciden; si el signo de tu tiquete es el ganador, "
            "tiene premio."
        )
    if solo_astro:
        if not astro_premios:
            cierre.append("En Astro, con esas reglas no tuvo premio.")
        return "\n\n".join(partes + cierre)
    if billete_mayor:
        partes.append(
            f"✅ Tu {tuyo} **coincide con el premio mayor**. Confírmalo con tu "
            f"billete; se cobra en un punto de venta."
        )
    elif solo_numero:
        partes.append(
            f"Tu {tuyo}: el número coincide pero la serie no. Puede tener un "
            f"premio menor (míralo en Resultados)."
        )
    if chance:
        cierre.append("Confírmalo con tu colilla; se cobra en un punto de venta.")
    # Sin el "Si es un billete, mira los premios menores…" (pedido el 30 nov
    # 2026): sobraba en casi todos los "¿gané?". Lo del billete solo sale si
    # la persona da la serie.
    # Una sola línea de cierre pegada a la conclusión, no párrafos aparte.
    return "\n\n".join(partes[:-1] + [" ".join(partes[-1:] + cierre)])


# --- Redacción para el MODELO (herramienta) --------------------------------

def resultados_loteria(loteria: str | None = None, fecha: str | None = None) -> str:
    """Resultado de una lotería, o todos los de una fecha si no se nombra ninguna.

    Es la herramienta del modelo. `fecha` es opcional; si no viene, se busca
    desde hoy hacia atrás.
    """
    hoy = datetime.now(BOGOTA)
    inicio = _parsear_fecha(fecha, hoy) if fecha else None
    if fecha and inicio is None:
        return (
            f"No entendí la fecha '{fecha}'. Pídele al usuario que la diga como "
            f"día/mes/año."
        )

    b = buscar(loteria, inicio)
    if b.estado != "ok":
        return (
            texto_para_usuario(b)
            + " NO inventes un número: repítele esto al usuario."
        )

    aviso = (
        f"ATENCIÓN: el {_fecha_legible(b.pedida, hoy)}, que es la fecha que "
        f"pidió el usuario, NO hubo resultado de '{loteria}'. Lo que sigue "
        f"es el sorteo ANTERIOR más cercano.\n"
        if _otro_dia(b)
        else ""
    )
    if _otro_dia(b) and b.posterior:
        dia_post, sorteos_post = b.posterior
        aviso += (
            f"El SIGUIENTE más cercano, ya jugado, fue el "
            f"{_fecha_legible(dia_post, hoy)}: "
            + "; ".join(_premio(s) for s in sorteos_post) + ". Da los dos.\n"
        )
    titulo = (
        f"Resultados del {_fecha_legible(b.encontrada, hoy)} ({len(b.sorteos)} sorteos)."
        if not loteria
        else f"Último resultado de '{loteria}' — {_fecha_legible(b.encontrada, hoy)}."
    )
    return (
        aviso + titulo + "\n"
        "El número y la fecha ya están verificados: repítelos tal cual.\n"
        + "\n".join(_premio(s) for s in b.sorteos)
    )


def texto_de_herramienta_para_usuario(
    loteria: str | None = None, fecha: str | None = None,
    jugado: str | None = None, serie: str | None = None,
    pregunta: str = "",
) -> str | None:
    """Lo mismo que consultó el modelo con la herramienta, redactado para el
    usuario. None si la fecha que mandó no se entiende (ahí el modelo tiene
    que preguntarle al usuario, no hay nada que mostrar).

    `jugado`: el número que dio la persona en ese mensaje. Pasó: "yo tengo el
    1238, ¿gané?" fue al modelo, que consultó el resultado, y el texto (que
    escribe el código, regla 6) mostraba el resultado sin decir si ganó."""
    hoy = datetime.now(BOGOTA)
    inicio = _parsear_fecha(fecha, hoy) if fecha else None
    if fecha and inicio is None:
        return None
    busqueda = buscar(loteria, inicio)
    texto = texto_para_usuario(busqueda)
    if jugado:
        comparacion = texto_comparacion(jugado, [busqueda], serie)
        if comparacion:
            texto += "\n\n" + comparacion
    return sin_serie(texto, pregunta)
