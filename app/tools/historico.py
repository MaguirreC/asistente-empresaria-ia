"""Histórico de números ganadores del último año, y lo que se calcula con él.

Fuente: `historicoResultados/` del sitio público de resultados. Una sola
llamada trae TODOS los sorteos del último año (~9.800, ~1,7 MB, ~4 s), de
todas las loterías y sorteos diarios. El parámetro `fecha` es obligatorio
pero la fuente lo ignora. No trae serie ni signo de Astro.

Para no hacer esa consulta en cada pregunta, el histórico vive en una tabla
de DynamoDB (`HISTORICO_TABLA`) que llena cada día a las 3 a. m. (Colombia)
`scripts/actualizar_historico.py`. Este módulo la lee una vez y la guarda en
memoria hasta la siguiente actualización. Sin tabla (en local) usa el
archivo `.historico_resultados.json`, y si no existe o es de antes de la
última actualización, consulta la fuente y lo guarda.

Dos usos, los dos con TODAS las cifras calculadas y redactadas aquí (reglas
1 y 6 del proyecto: el modelo no cuenta ni escribe números ganadores):

- `recomendar`: el número que se arma con la cifra que más ha salido en cada
  posición, las terminaciones que más han caído y los números que se
  repitieron, de una lotería o de las principales de un día. Siempre cierra
  diciendo que es azar: lo que salió antes no hace más probable un número.
- `buscar_numero`: si un número ya cayó en el último año, en cuál lotería y
  qué día.
"""
import json
import logging
import re
from collections import Counter
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path

import httpx

from app.config import settings
from app.tools.resultados import BOGOTA, _coincide, _normalizar, _parsear_fecha

logger = logging.getLogger(__name__)

ARCHIVO_LOCAL = Path(__file__).resolve().parents[2] / ".historico_resultados.json"

# Medido: ~4 s con 1,7 MB. Holgura para un día lento.
TIMEOUT_SEGUNDOS = 30.0

# La tabla se actualiza a las 3:00 a. m. Se recarga desde las 3:15, con
# margen para que la actualización haya terminado.
HORA_RECARGA = (3, 15)

# Si recargar falla, se sigue con lo que hay y se reintenta a los 10 minutos.
REINTENTO_SEGUNDOS = 600

# Con menos sorteos que esto no se recomienda nada: los extraordinarios
# (una o dos veces al año) no dan para contar.
MIN_SORTEOS_RECOMENDAR = 20

# Para decidir qué día juega una principal: las semanales tienen ~52 sorteos.
# El Quindío trae solo 38 (a la fuente le faltan semanas).
MIN_SORTEOS_PRINCIPAL = 30

MAX_FECHAS_LISTADAS = 8

# Lo que se le pide al modelo después de mostrar el bloque. Sin el "no la
# repitas", cerraba con un segundo "recuerda que es azar"; y sin lo de
# "arriba", con "ya te aparece en pantalla".
_CIERRE = (
    "Escribe solo UNA frase corta de cierre: sin repetir números, conteos ni "
    "fechas, sin repetir que es azar y sin decir 'arriba' ni 'en pantalla'."
)

_DIAS = ("lunes", "martes", "miércoles", "jueves", "viernes", "sábado", "domingo")
_LOS_DIAS = ("los lunes", "los martes", "los miércoles", "los jueves", "los viernes",
             "los sábados", "los domingos")

_AZAR = (
    "_Es un sorteo al azar: que un número haya caído antes no lo hace más "
    "probable en el próximo._"
)


@dataclass
class Historico:
    # código de lotería -> {"nombre": str, "sorteos": [[fecha ISO, número], ...]}
    # (sorteos del más reciente al más antiguo).
    loterias: dict[str, dict]
    desde: str
    hasta: str
    actualizado: str  # ISO, hora de Colombia

    def total(self) -> int:
        return sum(len(l["sorteos"]) for l in self.loterias.values())


# ---------------------------------------------------------------------------
# Carga
# ---------------------------------------------------------------------------

def agrupar(datos: dict, actualizado: datetime) -> Historico:
    """La respuesta cruda de la fuente, agrupada por lotería. Se descartan
    los sorteos sin número (hay uno del Quindío)."""
    if str(datos.get("estado")).lower() != "true":
        raise ValueError(f"El histórico respondió estado={datos.get('estado')}")
    loterias: dict[str, dict] = {}
    for s in datos.get("sorteos") or []:
        numero = (s.get("numero_ganador") or "").strip()
        fecha = (s.get("fecha_sorteo") or "").strip()
        codigo = str(s.get("codigo_loteria") or "").strip()
        if not (numero.isdigit() and fecha and codigo):
            continue
        lot = loterias.setdefault(
            codigo, {"nombre": (s.get("nombre_loteria") or "").strip(), "sorteos": []}
        )
        lot["sorteos"].append([fecha, numero])
    for lot in loterias.values():
        lot["sorteos"].sort(key=lambda x: x[0], reverse=True)
    return Historico(
        loterias=loterias,
        desde=str(datos.get("fecha1") or ""),
        hasta=str(datos.get("fecha2") or ""),
        actualizado=actualizado.isoformat(timespec="seconds"),
    )


def descargar() -> Historico:
    """Consulta la fuente. Se manda la fecha de hoy porque la pide, aunque
    la ignore."""
    ahora = datetime.now(BOGOTA)
    respuesta = httpx.get(
        settings.resultados_historico_url,
        params={"fecha": ahora.strftime("%d-%m-%Y")},
        timeout=TIMEOUT_SEGUNDOS,
    )
    respuesta.raise_for_status()
    return agrupar(respuesta.json(), ahora)


def ultima_actualizacion(ahora: datetime) -> datetime:
    """La última vez que tocaba recargar (hoy o ayer a las 3:15)."""
    hora, minuto = HORA_RECARGA
    corte = ahora.replace(hour=hora, minute=minuto, second=0, microsecond=0)
    return corte if ahora >= corte else corte - timedelta(days=1)


def _desde_tabla(tabla: str) -> Historico | None:
    import boto3
    from botocore.config import Config

    t = boto3.resource(
        "dynamodb",
        region_name=settings.aws_region,
        config=Config(connect_timeout=2, read_timeout=5, retries={"max_attempts": 2}),
    ).Table(tabla)
    items: list[dict] = []
    kwargs: dict = {}
    while True:
        pagina = t.scan(**kwargs)
        items.extend(pagina.get("Items", []))
        if "LastEvaluatedKey" not in pagina:
            break
        kwargs["ExclusiveStartKey"] = pagina["LastEvaluatedKey"]
    meta = next((i for i in items if i["loteria"] == "_meta"), None)
    if not meta:
        return None
    return Historico(
        loterias={
            i["loteria"]: {"nombre": i["nombre"], "sorteos": json.loads(i["sorteos"])}
            for i in items if i["loteria"] != "_meta"
        },
        desde=meta.get("desde", ""),
        hasta=meta.get("hasta", ""),
        actualizado=meta.get("actualizado", ""),
    )


def _desde_archivo_o_fuente(ahora: datetime) -> Historico:
    """En local: el archivo si es de después de la última actualización; si
    no, la fuente (y se guarda el archivo)."""
    if ARCHIVO_LOCAL.exists():
        try:
            d = json.loads(ARCHIVO_LOCAL.read_text(encoding="utf-8"))
            h = Historico(**d)
            if datetime.fromisoformat(h.actualizado) >= ultima_actualizacion(ahora):
                return h
        except (ValueError, TypeError, KeyError):
            logger.warning("Archivo de histórico ilegible; se vuelve a descargar")
    h = descargar()
    try:
        ARCHIVO_LOCAL.write_text(json.dumps(h.__dict__, ensure_ascii=False), encoding="utf-8")
    except OSError:
        logger.warning("No se pudo escribir %s", ARCHIVO_LOCAL)
    return h


# (momento de la próxima recarga, histórico)
_cache: tuple[datetime, Historico] | None = None


def cargar() -> Historico | None:
    """El histórico vigente, o None si no hay forma de obtenerlo."""
    global _cache
    ahora = datetime.now(BOGOTA)
    if _cache and ahora < _cache[0]:
        return _cache[1]
    try:
        h = None
        if settings.historico_tabla:
            h = _desde_tabla(settings.historico_tabla)
            if h is None:
                logger.warning("La tabla %s no tiene histórico; se consulta la fuente",
                               settings.historico_tabla)
        if h is None:
            h = _desde_archivo_o_fuente(ahora) if not settings.historico_tabla else descargar()
    except Exception:
        logger.exception("No se pudo cargar el histórico de resultados")
        if _cache:
            _cache = (ahora + timedelta(seconds=REINTENTO_SEGUNDOS), _cache[1])
            return _cache[1]
        return None
    _cache = (ultima_actualizacion(ahora) + timedelta(days=1), h)
    logger.info("Histórico cargado: %s sorteos, actualizado %s", h.total(), h.actualizado)
    return h


# ---------------------------------------------------------------------------
# Formato
# ---------------------------------------------------------------------------

def _fecha(iso: str) -> str:
    """'sábado 14/12/2025': el día de la semana sale del código."""
    d = datetime.strptime(iso, "%Y-%m-%d")
    return f"{_DIAS[d.weekday()]} {d:%d/%m/%Y}"


def _corta(iso: str) -> str:
    return datetime.strptime(iso, "%Y-%m-%d").strftime("%d/%m/%Y")


def _veces(n: int) -> str:
    return "1 vez" if n == 1 else f"{n} veces"


def _lista(cosas: list[str]) -> str:
    if len(cosas) <= 1:
        return "".join(cosas)
    return ", ".join(cosas[:-1]) + " y " + cosas[-1]


def _nombre(lot: dict) -> str:
    return lot["nombre"].title().replace("Lot ", "Lotería ").replace("Loteria ", "Lotería ")


# ---------------------------------------------------------------------------
# Elegir la lotería
# ---------------------------------------------------------------------------

def _candidatas(h: Historico, consulta: str) -> list[str]:
    """Códigos de las loterías que nombra la consulta. Si coincide con
    varias, se prefieren las de sorteo regular (no los extraordinarios) y,
    entre ellas, la que se llama exactamente así."""
    todas = [c for c, l in h.loterias.items() if _coincide(consulta, l["nombre"])]
    if len(todas) <= 1:
        return todas
    regulares = [c for c in todas if len(h.loterias[c]["sorteos"]) >= MIN_SORTEOS_RECOMENDAR]
    if "extra" not in _normalizar(consulta) and regulares:
        todas = regulares
    exacta = [
        c for c in todas
        if _normalizar(h.loterias[c]["nombre"]).replace("loteria ", "").strip()
        == _normalizar(consulta).replace("loteria ", "").replace("la ", "").strip()
    ]
    return exacta or todas


_PRINCIPALES = (
    "cundinamarca", "tolima", "cruz roja", "huila", "manizales", "meta",
    "valle", "bogota", "quindio", "medellin", "risaralda", "santander",
    "boyaca", "cauca",
)


def principales_del_dia(h: Historico, dia_semana: int) -> list[str]:
    """Las loterías tradicionales que juegan ese día de la semana, según el
    día en que más han sorteado en el último año (calculado, no del
    calendario: así sigue a la fuente si un sorteo se mueve)."""
    codigos = []
    for c, l in h.loterias.items():
        if len(l["sorteos"]) < MIN_SORTEOS_PRINCIPAL:
            continue
        if not any(_coincide(p, l["nombre"]) for p in _PRINCIPALES):
            continue
        dias = Counter(datetime.strptime(f, "%Y-%m-%d").weekday() for f, _ in l["sorteos"])
        if dias.most_common(1)[0][0] == dia_semana:
            codigos.append(c)
    return sorted(codigos, key=lambda c: h.loterias[c]["nombre"])


_MANANA = re.compile(r"\bmanana\b")
_PASADO_MANANA = re.compile(r"\bpasado\s+manana\b")
_DIA_NOMBRE = re.compile(r"\b(lunes|martes|miercoles|jueves|viernes|sabado|domingo)\b")
_DIAS_PLANOS = ("lunes", "martes", "miercoles", "jueves", "viernes", "sabado", "domingo")


def _dia_semana(dia: str | None, ahora: datetime) -> int | None:
    """El día de la semana de lo que dijo la persona ("hoy", "mañana", "el
    sábado", "24/12"). Solo importa el día de la semana."""
    plano = _normalizar(dia or "hoy")
    if "hoy" in plano:
        return ahora.weekday()
    if _PASADO_MANANA.search(plano):
        return (ahora + timedelta(days=2)).weekday()
    if _MANANA.search(plano):
        return (ahora + timedelta(days=1)).weekday()
    nombre = _DIA_NOMBRE.search(plano)
    if nombre:
        return _DIAS_PLANOS.index(nombre.group(1))
    fecha = _parsear_fecha(dia, ahora)
    return fecha.weekday() if fecha else None


# ---------------------------------------------------------------------------
# Recomendar
# ---------------------------------------------------------------------------

def _mas_frecuentes(valores: list[str], cuantos: int) -> list[tuple[str, int]]:
    """Los más repetidos; en un empate, el que salió más recientemente
    (`valores` va del más reciente al más antiguo)."""
    conteo = Counter(valores)
    primera_vez = {}
    for i, v in enumerate(valores):
        primera_vez.setdefault(v, i)
    orden = sorted(conteo, key=lambda v: (-conteo[v], primera_vez[v]))
    return [(v, conteo[v]) for v in orden[:cuantos]]


def _bloque_recomendacion(lot: dict) -> str:
    sorteos = lot["sorteos"]
    largo = Counter(len(n) for _, n in sorteos).most_common(1)[0][0]
    numeros = [n for _, n in sorteos if len(n) == largo]

    sugerido = "".join(_mas_frecuentes([n[i] for n in numeros], 1)[0][0] for i in range(largo))
    terminaciones = _mas_frecuentes([n[-2:] for n in numeros], 3)
    repetidos = [(n, k) for n, k in _mas_frecuentes(numeros, 3) if k >= 2]

    desde, hasta = sorteos[-1][0], sorteos[0][0]
    lineas = [
        f"**{_nombre(lot)}** ({len(numeros)} sorteos, del {_corta(desde)} al {_corta(hasta)}):",
        f"- Número recomendado: **{sugerido}**, armado con la cifra que más ha "
        f"salido en cada posición.",
    ]
    if terminaciones:
        lineas.append(
            "- Terminaciones que más han caído: "
            + _lista([f"**{t}** ({_veces(k)})" for t, k in terminaciones]) + "."
        )
    if repetidos:
        lineas.append(
            f"- Números de {largo} cifras que se repitieron: "
            + _lista([f"**{n}** ({_veces(k)})" for n, k in repetidos]) + "."
        )
    if "astro" in _normalizar(lot["nombre"]):
        lineas.append("- El histórico no trae los signos: el signo lo eliges tú.")
    return "\n".join(lineas)


def recomendar(loteria: str | None = None, dia: str | None = None) -> tuple[str | None, str]:
    """(bloque para el usuario o None, texto para el modelo)."""
    h = cargar()
    if h is None:
        return None, "No se pudo consultar el histórico de resultados en este momento."

    ahora = datetime.now(BOGOTA)
    if loteria and loteria.strip():
        codigos = _candidatas(h, loteria)
        if not codigos:
            return None, (
                f"'{loteria}' no aparece en el histórico. Pregúntale cuál lotería "
                "quiere, sin inventar ninguna."
            )
        if len(codigos) > 1:
            nombres = _lista([_nombre(h.loterias[c]) for c in codigos])
            return None, f"'{loteria}' coincide con varias: {nombres}. Pregúntale cuál."
        titulo = "Lo que más ha caído en el último año"
    else:
        dia_semana = _dia_semana(dia, ahora)
        if dia_semana is None:
            return None, f"No entendí el día '{dia}'. Pregúntale qué día o qué lotería."
        codigos = principales_del_dia(h, dia_semana)
        if not codigos:
            return None, (
                f"Ninguna lotería principal juega {_LOS_DIAS[dia_semana]}. Ofrécele "
                "analizar una diaria (Chontico, Sinuano, Dorado…) si la nombra."
            )
        titulo = f"Las principales de {_LOS_DIAS[dia_semana]}: lo que más ha caído en el último año"

    pocas = [c for c in codigos if len(h.loterias[c]["sorteos"]) < MIN_SORTEOS_RECOMENDAR]
    if pocas and len(pocas) == len(codigos):
        return None, (
            f"{_nombre(h.loterias[pocas[0]])} solo tiene {len(h.loterias[pocas[0]]['sorteos'])} "
            "sorteos en el último año: no alcanza para recomendar. Díselo y ofrécele otra."
        )
    codigos = [c for c in codigos if c not in pocas]

    bloque = f"**{titulo}**\n\n" + "\n\n".join(
        _bloque_recomendacion(h.loterias[c]) for c in codigos
    ) + f"\n\n{_AZAR}"
    return bloque, (
        "El sistema ya le muestra a la persona la recomendación con todas las "
        f"cifras y la aclaración de que es azar. {_CIERRE} Por ejemplo, "
        "ofrécele armar la apuesta con el número recomendado o con el que prefiera."
    )


# ---------------------------------------------------------------------------
# Buscar un número
# ---------------------------------------------------------------------------

def buscar_numero(numero: str | None, loteria: str | None = None) -> tuple[str | None, str]:
    """(bloque para el usuario o None, texto para el modelo)."""
    numero = re.sub(r"\D", "", numero or "")
    if not 2 <= len(numero) <= 4:
        return None, "Falta el número (de 2 a 4 cifras). Pregúntaselo."
    h = cargar()
    if h is None:
        return None, "No se pudo consultar el histórico de resultados en este momento."

    codigos = list(h.loterias)
    donde = "en ninguna lotería"
    if loteria and loteria.strip():
        codigos = _candidatas(h, loteria)
        if not codigos:
            return None, f"'{loteria}' no aparece en el histórico. Pregúntale cuál lotería."
        if len(codigos) == 1:
            donde = f"en {_nombre(h.loterias[codigos[0]])}"
        else:
            donde = f"en {_lista([_nombre(h.loterias[c]) for c in codigos])}"

    revisados = sum(len(h.loterias[c]["sorteos"]) for c in codigos)

    def apariciones(cond) -> list[tuple[str, str, str]]:
        """(fecha, nombre, número ganador), del más reciente al más antiguo."""
        return sorted(
            (
                (f, _nombre(h.loterias[c]), n)
                for c in codigos for f, n in h.loterias[c]["sorteos"] if cond(n)
            ),
            reverse=True,
        )

    lineas = [f"**El {numero} en el último año** ({revisados:,} sorteos revisados)".replace(",", ".")]

    if len(numero) >= 3:
        exactas = apariciones(lambda n: n == numero)
        if exactas:
            fechas = [f"{nombre}, el {_fecha(f)}" for f, nombre, _ in exactas[:MAX_FECHAS_LISTADAS]]
            mas = len(exactas) - MAX_FECHAS_LISTADAS
            lineas.append(f"- Cayó **{_veces(len(exactas))}**: " + "; ".join(fechas)
                          + (f"; y {mas} más." if mas > 0 else "."))
        else:
            lineas.append(f"- No ha caído {donde} como número ganador.")

    if len(numero) == 4:
        # Las 3 últimas cifras: lo que cuenta en el chance a 3 cifras.
        tres = apariciones(lambda n: len(n) == 4 and n[-3:] == numero[-3:] and n != numero)
        if tres:
            f, nombre, n = tres[0]
            lineas.append(
                f"- Sus 3 últimas cifras ({numero[-3:]}) cayeron en otro número "
                f"{_veces(len(tres))}; la más reciente, {nombre} con el {n}, el {_fecha(f)}."
            )
    if len(numero) == 3:
        # En las loterías de 4 cifras, como terminación.
        tres = apariciones(lambda n: len(n) == 4 and n[-3:] == numero)
        if tres:
            f, nombre, n = tres[0]
            lineas.append(
                f"- Como 3 últimas cifras de un número de 4 cayó {_veces(len(tres))}; "
                f"la más reciente, {nombre} con el {n}, el {_fecha(f)}."
            )
    if len(numero) == 2:
        dos = apariciones(lambda n: n[-2:] == numero)
        if dos:
            f, nombre, n = dos[0]
            lineas.append(
                f"- Como terminación (2 últimas cifras) cayó {_veces(len(dos))}; "
                f"la más reciente, {nombre} con el {n}, el {_fecha(f)}."
            )
        else:
            lineas.append(f"- No ha caído como terminación {donde}.")

    return "\n".join(lineas) + f"\n\n{_AZAR}", (
        "El sistema ya le muestra a la persona cuándo y dónde cayó ese número, "
        f"con la aclaración de que es azar. {_CIERRE} Por ejemplo, ofrécele jugarlo."
    )
