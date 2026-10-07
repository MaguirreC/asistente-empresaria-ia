"""Resultados de loterías respondidos en código, sin el modelo.

Un número ganador mal dicho le puede hacer creer a alguien que ganó (o que
perdió). El 06/10/2026 el modelo inventó seis seguidos para Boyacá (bug #21
en RESUMEN_SESION.md). Verificar su salida ayuda, pero no basta: aun con el
número real, el modelo puede ponerle la lotería o la fecha equivocada. Así
que, cuando el código entiende la pregunta, el modelo no participa:

1. La LOTERÍA se reconoce por palabra clave (`_LOTERIAS`) en el mensaje — o,
   en un seguimiento ("y el sábado?"), en la última respuesta de resultado.
2. La FECHA se interpreta con el mismo parser de la herramienta.
3. Se consulta la fuente y se redacta con `resultados.texto_para_usuario`.

Ante la duda (lotería que no está en la tabla, fecha ambigua como "el otro
sábado"), devuelve None y la pregunta sigue al modelo — que igual tampoco
redacta el número: ver `bedrock.stream_chat`. Mismo criterio que `router.py`.
"""
import difflib
import re
import unicodedata
from datetime import datetime

from app.tools.resultados import (
    BOGOTA,
    DIAS_DE_UNA_SEMANA,
    ENLACE_RESULTADOS,
    _HACE,
    _coincide,
    _fecha_legible,
    _parsear_fecha,
    buscar,
    buscar_ultimos_dias,
    texto_para_usuario,
    texto_varias_para_usuario,
)

# Palabra clave que escribe la gente -> cómo se le pide a la fuente. La
# búsqueda (`resultados._coincide`) exige que todas las palabras de la
# consulta estén en el nombre, así que "chontico" trae Día y Noche, y
# "chontico noche" solo la de la noche.
#
# Si la fuente agrega una lotería nueva que no está aquí, no se rompe nada:
# esa pregunta sigue yendo al modelo. Se agrega aquí para que sea directa.
_LOTERIAS: dict[str, str] = {
    "antioquenita": "antioquenita",
    "astro": "astro",
    "cafetero": "cafetero",
    "chontico": "chontico",
    "culona": "culona",
    "dorado": "dorado",
    "fantastica": "fantastica",
    "caribena": "caribena",
    "paisita": "paisita",
    "paisa": "paisa",
    "pick": "pick",
    "pijao": "pijao",
    "saman": "saman",
    "sinuano": "sinuano",
    "cruz roja": "cruz roja",
    "super chontico": "super chontico",
    "extra": "extra",
    "bogota": "bogota",
    "boyaca": "boyaca",
    "cauca": "cauca",
    "cundinamarca": "cundinamarca",
    "huila": "huila",
    "manizales": "manizales",
    "medellin": "medellin",
    "meta": "meta",
    "quindio": "quindio",
    "risaralda": "risaralda",
    "santander": "santander",
    "tolima": "tolima",
    "valle": "valle",
}

# Lo que puede ir pegado al nombre para elegir UN sorteo de esa lotería:
# "chontico noche", "astro sol", "pick 3", "dorado tarde". Solo cuenta si va
# justo después del nombre: en "chontico del día 3 de octubre" el "día" y el
# "3" son de la fecha, no del sorteo.
_VARIANTES = {"dia", "noche", "tarde", "manana", "sol", "luna", "3", "4"}

# Errores de escritura ("qindio", "medelin", "noceh"). Pasó en producción:
# "que cayo con qindio" no se reconoció y el modelo respondió con una lista de
# sorteos diarios que no venían al caso. El margen es estricto a propósito —
# solo palabras de 5 letras o más, y muy parecidas — para no confundir una
# palabra común con una lotería ("calle" no es "valle").
_SIMILITUD_MINIMA = 0.85
_LARGO_MINIMO_TOLERANTE = 5
_SIMILITUD_MINIMA_VARIANTE = 0.75  # "noceh" -> "noche"

# Las 15 loterías tradicionales (`knowledge/calendario-loterias-tradicionales.md`),
# en el orden de la semana en que juegan. "Las principales" es como las pide
# la gente, y no es una lotería: sin esto la pregunta caía al modelo.
_PRINCIPALES = (
    "cundinamarca", "tolima", "cruz roja", "huila", "manizales", "meta",
    "valle", "bogota", "quindio", "medellin", "risaralda", "santander",
    "boyaca", "cauca", "extra",
)
_PIDE_PRINCIPALES = re.compile(r"\b(principales|principal|tradicionales|tradicional)\b")
_HABLA_DE_SEMANA = re.compile(r"\b(semana|semanal|semanas)\b")

# Palabras que dicen "quiero un resultado".
_PIDE_RESULTADO = re.compile(
    r"\b(cayo|cayeron|salio|salieron|resultado|resultados|ganador|ganadores|gano|jugo)\b"
)

# Lo que hace que una fecha sea ambigua: mejor que pregunte el modelo.
_AMBIGUO = re.compile(r"\b(otro|otra|antepasado|antepasada)\b")

# Si queda algo de esto después de quitar la lotería, el usuario dijo una
# fecha (y hay que interpretarla); si no, quiere el más reciente.
_HABLA_DE_FECHA = re.compile(
    r"\d|\b(hoy|ayer|anteayer|antier|hace|semana|lunes|martes|miercoles|jueves|"
    r"viernes|sabado|domingo|enero|febrero|marzo|abril|mayo|junio|julio|agosto|"
    r"septiembre|setiembre|octubre|noviembre|diciembre)\b"
)

_FECHA_NUMERICA = re.compile(r"\b\d{1,2}[/-]\d{1,2}(?:[/-]\d{4})?\b")

MAX_PALABRAS_SEGUIMIENTO = 8

# Marca con la que empieza toda respuesta de resultado redactada en código
# (ver `texto_para_usuario`): así se reconoce en el historial que lo anterior
# fue un resultado, y de qué lotería.
_ES_RESULTADO = re.compile(
    r"^(Resultado|Resultados) del \*\*|no hubo sorteo de|^El más reciente|^Últimos resultados"
    r"|^Resultados de .+ de los últimos",
    re.M,
)

TITULO_PRINCIPALES = "Últimos resultados de las loterías principales:"

# Marca de una respuesta con los sorteos de los últimos 7 días (`_de_la_semana`).
_DE_LA_SEMANA = re.compile(r"^Resultados de .+ de los últimos \d+ días:", re.M)


def _normalizar(texto: str) -> str:
    plano = unicodedata.normalize("NFD", (texto or "").lower())
    plano = "".join(c for c in plano if unicodedata.category(c) != "Mn")
    return re.sub(r"[^a-z0-9\s]", " ", plano)


_NOMBRES_SIMPLES = [k for k in _LOTERIAS if " " not in k]


def _parecida(palabra: str, candidatas, minima: float, largo_minimo: int) -> str | None:
    """La candidata casi igual a `palabra` (error de escritura), si hay una."""
    if len(palabra) < largo_minimo:
        return None
    largas = [c for c in candidatas if len(c) >= 4]
    cercanas = difflib.get_close_matches(palabra, largas, n=1, cutoff=minima)
    return cercanas[0] if cercanas else None


def loterias_en(texto: str) -> tuple[list[str], str]:
    """(consultas para la fuente, texto sin los nombres de lotería).

    El texto sin las loterías es lo que se usa para buscar la fecha: así el
    "3" de "pick 3" no se toma como "el día 3".
    """
    palabras = _normalizar(texto).split()
    consultas: list[str] = []
    resto: list[str] = []
    i = 0
    while i < len(palabras):
        dos = " ".join(palabras[i:i + 2])
        if dos in _LOTERIAS:
            clave, largo = dos, 2
        elif palabras[i] in _LOTERIAS:
            clave, largo = palabras[i], 1
        elif parecida := _parecida(
            palabras[i], _NOMBRES_SIMPLES, _SIMILITUD_MINIMA, _LARGO_MINIMO_TOLERANTE
        ):
            clave, largo = parecida, 1
        else:
            resto.append(palabras[i])
            i += 1
            continue
        consulta = _LOTERIAS[clave]
        siguiente = palabras[i + largo] if i + largo < len(palabras) else None
        if siguiente is not None and siguiente not in _VARIANTES:
            siguiente = _parecida(siguiente, _VARIANTES, _SIMILITUD_MINIMA_VARIANTE, 4)
        if siguiente in _VARIANTES:
            consulta = f"{consulta} {siguiente}"
            largo += 1
        if consulta not in consultas:
            consultas.append(consulta)
        i += largo
    return consultas, " ".join(resto)


def _loterias_de_respuesta(texto: str) -> list[str]:
    """Las loterías de una respuesta de resultado ya dada, para un seguimiento.

    Se leen de los nombres en negrilla que pone `texto_para_usuario`
    ("**LOTERIA BOYACA**: ...").
    """
    nombres = re.findall(r"\*\*([^*]+)\*\*:", texto)
    consultas: list[str] = []
    for nombre in nombres:
        for c in loterias_en(nombre)[0]:
            if c not in consultas:
                consultas.append(c)
    return consultas


def _principales(resto: str) -> str | None:
    """Resultados de las 15 loterías principales.

    - Sin fecha, o "de la semana / de la última semana / de la semana
      pasada": el último sorteo de CADA una, con su fecha. Cada una juega una
      vez por semana, así que eso es exactamente "la última semana". Pasó en
      producción: el modelo consultó día por día y el usuario recibió solo
      los sorteos diarios de ayer.
    - Con un día concreto ("las principales de ayer", "del sábado"): las que
      jugaron ese día.
    """
    sin_semana = _HABLA_DE_SEMANA.sub(" ", resto)
    # Si habla de la semana, eso manda: "las de la última semana, no ayer"
    # trae un "ayer" que es justamente lo que NO quiere.
    if _HABLA_DE_SEMANA.search(resto) or not _HABLA_DE_FECHA.search(sin_semana):
        return texto_varias_para_usuario(
            TITULO_PRINCIPALES, [buscar(c, None) for c in _PRINCIPALES]
        )

    hoy = datetime.now(BOGOTA)
    fecha = _parsear_fecha(sin_semana, hoy)
    if fecha is None:
        return None  # no se entendió la fecha: que pregunte el modelo
    del_dia = buscar(None, fecha)
    if del_dia.estado != "ok":
        return texto_para_usuario(del_dia)
    principales = [
        s for s in del_dia.sorteos
        if any(_coincide(c, s.get("nombre_loteria", "")) for c in _PRINCIPALES)
    ]
    if not principales:
        return (
            f"El {_fecha_legible(fecha, hoy)} no jugó ninguna de las loterías "
            f"principales. Juegan de lunes a sábado; los domingos no hay sorteo."
        )
    return texto_para_usuario(del_dia._replace(sorteos=principales))


def _de_la_semana(consulta: str) -> str:
    """Todos los sorteos de una lotería en los últimos 7 días, cada uno con
    su fecha. Pasó en producción: "y de chontico de la última semana" iba al
    modelo, que consultó UN día (hace 7 días) y el usuario recibió solo ese.
    """
    encontrados, consultados = buscar_ultimos_dias(consulta)
    nombre = consulta.capitalize()
    if not consultados:
        return f"No pude consultar los resultados en este momento. {ENLACE_RESULTADOS}"
    if not encontrados:
        return (
            f"No encontré resultados de {nombre} en los últimos "
            f"{DIAS_DE_UNA_SEMANA} días. {ENLACE_RESULTADOS}"
        )
    return texto_varias_para_usuario(
        f"Resultados de {nombre} de los últimos {DIAS_DE_UNA_SEMANA} días:", encontrados
    )


def responder(pregunta: str, recientes_del_asistente: list[str]) -> str | None:
    """El resultado pedido, redactado en código. None si no es claro.

    `recientes_del_asistente`: las últimas respuestas del asistente, de la
    más vieja a la más nueva.
    """
    plano = _normalizar(pregunta)
    if _AMBIGUO.search(plano):
        return None

    consultas, resto = loterias_en(pregunta)
    pide = bool(_PIDE_RESULTADO.search(plano))

    # Seguimiento de un resultado ya dado: "y el sábado?", "de octubre el 3",
    # "y medellín?". Solo si es corto y lo último que se dio fue un resultado.
    anterior = recientes_del_asistente[-1] if recientes_del_asistente else ""
    seguimiento = (
        not pide
        and len(pregunta.split()) <= MAX_PALABRAS_SEGUIMIENTO
        and bool(_ES_RESULTADO.search(anterior))
    )
    # Seguimiento de la lista de las principales con otra fecha o insistiendo
    # en "la semana": sigue siendo sobre las principales, no sobre cada una
    # por separado ("y las de ayer?" debe dar las que jugaron ayer, no 15
    # avisos de "ese día no jugó"). Va antes del corte de abajo porque pasó
    # con un mensaje más largo que un seguimiento normal: "si sabes que
    # quiero las de la última semana no ayer?".
    if (
        not consultas
        and TITULO_PRINCIPALES in anterior
        and (_HABLA_DE_SEMANA.search(plano) or _HABLA_DE_FECHA.search(resto))
    ):
        return _principales(resto)

    if not pide and not seguimiento:
        return None

    if not consultas and _PIDE_PRINCIPALES.search(plano):
        return _principales(resto)

    # "Resultados de la semana" sin decir de cuáles: son ~200 sorteos (unos
    # 28 diarios por 7 días), ilegibles en un chat. Se dan las principales,
    # que es lo que tiene sentido ver por semana, y se ofrece lo demás.
    if not consultas and pide and _HABLA_DE_SEMANA.search(plano):
        principales = _principales(resto)
        if principales is None:
            return None
        return (
            principales
            + "\n\nSi buscas un sorteo diario (Chontico, Dorado, Astro…), dime "
            "cuál y de qué día."
        )

    # "[lotería] de la (última) semana": todos sus sorteos de los 7 días, no
    # uno. "Hace una semana" es otra cosa: un día puntual, y sigue abajo.
    # También "y del dorado?" justo después de dar la semana de otra lotería:
    # sigue hablando de la semana.
    venia_de_semana = (
        seguimiento
        and _DE_LA_SEMANA.search(anterior)
        and not _HABLA_DE_FECHA.search(resto)
    )
    if consultas and (
        (_HABLA_DE_SEMANA.search(resto) and not _HACE.search(resto)) or venia_de_semana
    ):
        return "\n\n".join(_de_la_semana(c) for c in consultas)

    habla_de_fecha = bool(_HABLA_DE_FECHA.search(resto))
    if not consultas and seguimiento:
        if not habla_de_fecha:
            return None  # "y eso cómo se cobra?" — no es otro resultado
        consultas = _loterias_de_respuesta(anterior)

    hoy = datetime.now(BOGOTA)
    fecha = None
    if habla_de_fecha:
        # Una fecha con barras o guiones ("20-10", "15/08/2026") se lee del
        # texto original: al normalizar, los signos se vuelven espacios.
        numerica = _FECHA_NUMERICA.search(pregunta)
        fecha = _parsear_fecha(numerica.group(0) if numerica else resto, hoy)
        if fecha is None:
            return None  # no se entendió la fecha: que pregunte el modelo

    if not consultas:
        # Pidió resultados sin decir de qué lotería: solo si dijo la fecha
        # ("qué cayó ayer"). "¿Cómo sé si gané?" no es una consulta de esto.
        if fecha is None:
            return None
        return texto_para_usuario(buscar(None, fecha))

    return "\n\n".join(texto_para_usuario(buscar(c, fecha)) for c in consultas)
