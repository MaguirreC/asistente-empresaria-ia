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

- `recomendar`: tres análisis (`ENFOQUES`), a 2, 3 o 4 cifras: el número que
  se arma con la cifra que más ha salido en cada posición en el año, lo mismo
  en los últimos sorteos, y las terminaciones que más se repitieron. De una
  lotería o de las principales de un día. Un análisis ya mostrado en la
  conversación no se repite: se pasa al siguiente. Siempre cierra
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

MAX_FECHAS_LISTADAS = 4

# Lo que se le pide al modelo después de mostrar el bloque. Sin el "no la
# repitas", cerraba con un segundo "recuerda que es azar"; y sin lo de
# "arriba", con "ya te aparece en pantalla".
_CIERRE = (
    "Tu respuesta es SOLO una pregunta corta (máximo 12 palabras) para "
    "ofrecerle armar la apuesta. Nada más: sin números, fechas ni conteos, "
    "sin repetir que es azar, sin mencionar el sistema, 'arriba' ni 'en pantalla'."
)

_DIAS = ("lunes", "martes", "miércoles", "jueves", "viernes", "sábado", "domingo")
_LOS_DIAS = ("los lunes", "los martes", "los miércoles", "los jueves", "los viernes",
             "los sábados", "los domingos")

# Corta y sin formato: el banco de pruebas no pinta la cursiva con "_".
_AZAR = "Recuerda que es azar: lo que cayó antes no lo hace más probable."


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


def _veces(n: int) -> str:
    return "1 vez" if n == 1 else f"{n} veces"


def _lista(cosas: list[str]) -> str:
    if len(cosas) <= 1:
        return "".join(cosas)
    return ", ".join(cosas[:-1]) + " y " + cosas[-1]


# La fuente trae los nombres en mayúsculas y sin tildes.
_TILDES = {
    "Medellin": "Medellín", "Boyaca": "Boyacá", "Quindio": "Quindío",
    "Bogota": "Bogotá", "Dia": "Día", "Manana": "Mañana", "Fantastica": "Fantástica",
    "Saman": "Samán", "De": "de", "Del": "del",
}


def _nombre(lot: dict) -> str:
    """'Medellín', 'Chontico Noche', 'Pijao de Oro': corto, como lo dice la
    gente ('LOTERIA MEDELLIN' -> 'Medellín')."""
    palabras = lot["nombre"].title().split()
    if len(palabras) > 1 and palabras[0] in ("Loteria", "Lot"):
        palabras = palabras[1:]
        # 'LOTERIA DEL CAUCA' -> 'Cauca'
        if len(palabras) > 1 and palabras[0] in ("Del", "De"):
            palabras = palabras[1:]
    palabras = [_TILDES.get(p, p) for p in palabras]
    if palabras:
        palabras[0] = palabras[0][0].upper() + palabras[0][1:]
    return " ".join(palabras)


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


def _calcular(lot: dict, cifras: int | None = None, ultimos: int | None = None) -> tuple[str, list[str]]:
    """(número recomendado, las 3 terminaciones que más han caído).

    El número se arma con la cifra que más ha salido en cada una de las
    últimas `cifras` posiciones (todas, si no se dice). Las terminaciones
    son de 2 cifras a 4 cifras, y de 3 a 3 o menos. Con `ultimos` se cuentan
    solo los sorteos más recientes.
    """
    sorteos = lot["sorteos"][:ultimos] if ultimos else lot["sorteos"]
    largo = Counter(len(n) for _, n in sorteos).most_common(1)[0][0]
    numeros = [n for _, n in sorteos if len(n) == largo]
    cifras = min(cifras or largo, largo)
    sugerido = "".join(
        _mas_frecuentes([n[i] for n in numeros], 1)[0][0] for i in range(largo - cifras, largo)
    )
    corte = 2 if cifras == 4 else cifras
    # Solo las que se repitieron: con pocos sorteos (una semanal tiene ~37 al
    # año) casi ninguna terminación de 3 cifras sale dos veces, y el
    # desempate por fecha dejaba los 3 últimos resultados como "los que más
    # caen".
    terminaciones = [
        t for t, veces in _mas_frecuentes([n[-corte:] for n in numeros], 3) if veces >= 2
    ]
    return sugerido, terminaciones


def _repetidos(lot: dict, cifras: int) -> list[tuple[str, int, str]]:
    """Las 3 terminaciones de `cifras` cifras que más se repitieron en el
    año, con cuántas veces y la fecha de la última: [(número, veces, fecha)].
    Solo las que salieron más de una vez."""
    sorteos = lot["sorteos"]
    largo = Counter(len(n) for _, n in sorteos).most_common(1)[0][0]
    cifras = min(cifras, largo)
    finales = [(f, n[-cifras:]) for f, n in sorteos if len(n) == largo]
    salida = []
    for numero, veces in _mas_frecuentes([t for _, t in finales], 3):
        if veces < 2:
            break
        ultima = next(f for f, t in finales if t == numero)
        salida.append((numero, veces, ultima))
    return salida


# Los análisis, en el orden en que se ofrecen si la persona pide otro (o si
# el anterior ya se le mostró en la conversación: no se repite un bloque).
ENFOQUES = ("frecuentes", "repetidos", "recientes")
# "Recientes": los últimos sorteos de esa lotería. 10 son ~10 días en una
# diaria y ~2,5 meses en una semanal.
SORTEOS_RECIENTES = 10

_QUE_CIFRAS = {2: "a 2 cifras (pata)", 3: "a 3 cifras", 4: "a 4 cifras"}


def _bloque_una(lot: dict, cifras: int | None, enfoque: str) -> str | None:
    """El texto de un análisis de una lotería, o None si no aplica (por
    ejemplo, nada se repitió)."""
    nombre = _nombre(lot)
    a_cifras = f", {_QUE_CIFRAS[cifras]}," if cifras in (2, 3) else ""
    if enfoque == "repetidos":
        n = cifras or 3
        repetidos = _repetidos(lot, n)
        if not repetidos:
            return None
        que = "números completos" if n == 4 else f"terminaciones de {n} cifras"
        partes = [f"**{num}** ({_veces(v)}, la última el {_fecha(f)})" for num, v, f in repetidos]
        return f"En **{nombre}**, las {que} que más se han repetido en el último año son {_lista(partes)}."
    if enfoque == "recientes":
        sorteos = lot["sorteos"][:SORTEOS_RECIENTES]
        sugerido, terminaciones = _calcular(lot, cifras, SORTEOS_RECIENTES)
        texto = (
            f"Mirando solo los últimos {len(sorteos)} sorteos de **{nombre}** "
            f"(desde el {_fecha(sorteos[-1][0])}){a_cifras} la cifra que más sale en cada "
            f"posición arma el **{sugerido}**."
        )
        if terminaciones:
            texto += f" En esos sorteos se repitieron las terminaciones {_lista(terminaciones)}."
        return texto
    sugerido, terminaciones = _calcular(lot, cifras)
    if cifras == 2:
        texto = (
            f"Para **{nombre}**{a_cifras} te recomiendo el **{sugerido}**: son las "
            "cifras que más han salido en las dos últimas posiciones en el último año."
        )
        if terminaciones:
            texto += f" Las patas que más caen son {_lista(terminaciones)}."
        return texto
    texto = (
        f"Para **{nombre}**{a_cifras} te recomiendo el **{sugerido}**: se arma con las "
        "cifras que más han salido en el último año."
    )
    if terminaciones:
        que = "terminaciones de 3 cifras" if cifras == 3 else "terminaciones"
        texto += f" Las {que} que más caen son {_lista(terminaciones)}."
    return texto


def recomendar(
    loteria: str | None = None,
    dia: str | None = None,
    cifras: int | None = None,
    enfoque: str | None = None,
    ya_mostrado: str = "",
) -> tuple[str | None, str]:
    """(bloque para el usuario o None, texto para el modelo).

    `cifras`: 2, 3 o 4 si la persona pidió un número de ese largo.
    `enfoque`: uno de ENFOQUES (por defecto "frecuentes").
    `ya_mostrado`: lo que el asistente ya respondió en la conversación. Si
    el bloque pedido ya está ahí, se usa el siguiente enfoque: repetir el
    mismo texto ante "otro", "a 3 cifras" o "ve los históricos" se sentía
    como un loop (producción, 17 dic 2026).
    """
    h = cargar()
    if h is None:
        return None, "No se pudo consultar el histórico de resultados en este momento."
    try:
        cifras = int(cifras) if cifras else None
    except (TypeError, ValueError):
        cifras = None
    if cifras not in (2, 3, 4):
        cifras = None
    enfoque = enfoque if enfoque in ENFOQUES else "frecuentes"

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
        cuando = ""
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
        cuando = "hoy" if dia_semana == ahora.weekday() else _LOS_DIAS[dia_semana]

    pocas = [c for c in codigos if len(h.loterias[c]["sorteos"]) < MIN_SORTEOS_RECOMENDAR]
    if pocas and len(pocas) == len(codigos):
        return None, (
            f"{_nombre(h.loterias[pocas[0]])} solo tiene {len(h.loterias[pocas[0]]['sorteos'])} "
            "sorteos en el último año: no alcanza para recomendar. Díselo y ofrécele otra."
        )
    codigos = [c for c in codigos if c not in pocas]

    # El enfoque pedido primero; si no aplica o ya se mostró, los demás.
    orden = [enfoque] + [e for e in ENFOQUES if e != enfoque]
    bloque = usado = None
    sin_datos = set()
    for e in orden:
        if len(codigos) == 1:
            candidato = _bloque_una(h.loterias[codigos[0]], cifras, e)
            if candidato and "astro" in _normalizar(h.loterias[codigos[0]]["nombre"]):
                candidato += " El signo lo eliges tú."
        elif e == "frecuentes":
            a_cifras = f" {_QUE_CIFRAS[cifras]}" if cifras in (2, 3) else ""
            lineas = [f"Para las principales de {cuando}{a_cifras}, según lo que más ha caído en el último año:"]
            for c in codigos:
                lineas.append(f"- **{_nombre(h.loterias[c])}**: {_calcular(h.loterias[c], cifras)[0]}")
            candidato = "\n".join(lineas)
        else:
            # Para varias loterías a la vez solo va el análisis general: los
            # demás, una por una, serían un muro de texto.
            candidato = None
        if candidato is None:
            sin_datos.add(e)
        elif candidato not in ya_mostrado:
            bloque, usado = candidato, e
            break

    if bloque is None:
        return None, (
            "Ya le mostraste todos los análisis del histórico para esto; no los "
            "repitas. Dile en una frase que no hay más que mostrar de esa "
            "lotería y ofrécele otra lotería, otro largo de número (2, 3 o 4 "
            "cifras) o el número al azar."
        )
    bloque += f"\n\n{_AZAR}"
    siguientes = [e for e in ENFOQUES if e != usado]
    nota = ""
    if usado != enfoque and enfoque in sin_datos:
        nota = (
            f" Para '{enfoque}' no hay datos (p. ej. ningún número se repitió en "
            f"el año), así que se le muestra '{usado}'. Díselo en pocas palabras."
        )
    elif usado != enfoque:
        nota = (
            f" El análisis '{enfoque}' ya se lo habías mostrado, así que esta vez "
            f"se le muestra '{usado}'."
        )
    return bloque, (
        "El sistema ya le muestra a la persona la recomendación con todas las "
        f"cifras y la aclaración de que es azar.{nota} {_CIERRE} Por ejemplo: "
        "\"¿Te dejo armada la apuesta con alguno de esos números?\" Si pide "
        f"otro análisis, usa enfoque {' o '.join(repr(e) for e in siguientes)}."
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
    donde = ""
    if loteria and loteria.strip():
        codigos = _candidatas(h, loteria)
        if not codigos:
            return None, f"'{loteria}' no aparece en el histórico. Pregúntale cuál lotería."
        if len(codigos) == 1:
            donde = f"en {_nombre(h.loterias[codigos[0]])}"
        else:
            donde = f"en {_lista([_nombre(h.loterias[c]) for c in codigos])}"

    def apariciones(cond) -> list[tuple[str, str, str]]:
        """(fecha, nombre, número ganador), del más reciente al más antiguo."""
        return sorted(
            (
                (f, _nombre(h.loterias[c]), n)
                for c in codigos for f, n in h.loterias[c]["sorteos"] if cond(n)
            ),
            reverse=True,
        )

    # Con una lotería dicha, la frase ya la nombra y cada fecha va sola.
    en = f" {donde}" if donde else ""

    def cuando(f: str, nombre: str) -> str:
        return f"el {_fecha(f)}" if en else f"en {nombre} el {_fecha(f)}"

    if len(numero) >= 3:
        exactas = apariciones(lambda n: n == numero)
        if exactas:
            fechas = [cuando(f, nombre) for f, nombre, _ in exactas[:MAX_FECHAS_LISTADAS]]
            mas = len(exactas) - MAX_FECHAS_LISTADAS
            texto = (f"El **{numero}** cayó {_veces(len(exactas))}{en} en el último año: "
                     + _lista(fechas + ([f"{mas} más"] if mas > 0 else [])) + ".")
        else:
            texto = f"El **{numero}** no ha caído{en} en el último año."
            # Las 3 últimas cifras: lo que cuenta en el chance a 3 cifras.
            fin = numero[-3:]
            tres = apariciones(lambda n: len(n) == 4 and n[-3:] == fin and n != numero)
            if tres:
                f, nombre, n = tres[0]
                que = "Sus 3 últimas cifras" if len(numero) == 4 else "Como 3 últimas cifras"
                texto += (f" {que} ({fin}) sí: {_veces(len(tres))}, la última "
                          f"{cuando(f, nombre)} con el {n}.")
    else:
        dos = apariciones(lambda n: n[-2:] == numero)
        if dos:
            f, nombre, n = dos[0]
            texto = (f"Como terminación, el **{numero}** cayó {_veces(len(dos))}{en} en el "
                     f"último año; la última {cuando(f, nombre)} con el {n}.")
        else:
            texto = f"Como terminación, el **{numero}** no ha caído{en} en el último año."

    return f"{texto}\n\n{_AZAR}", (
        "El sistema ya le muestra a la persona cuándo y dónde cayó ese número, "
        f"con la aclaración de que es azar. {_CIERRE} Por ejemplo: "
        "\"¿Quieres que te arme una apuesta con ese número?\""
    )
