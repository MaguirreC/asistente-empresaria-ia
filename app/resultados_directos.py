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
    SIGNOS_ASTRO,
    BOGOTA,
    DIAS_DE_UNA_SEMANA,
    ENLACE_RESULTADOS,
    _HACE,
    _coincide,
    _otro_dia,
    _fecha_legible,
    _parsear_fecha,
    buscar,
    buscar_ultimos_dias,
    sin_serie,
    texto_comparacion,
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
    r"\d+(?!\d|\s*(?:cifras?|pesos|mil|veces)\b)"
    r"|\b(hoy|ayer|anteayer|antier|hace|semana|lunes|martes|miercoles|jueves|"
    r"viernes|sabado|domingo|enero|febrero|marzo|abril|mayo|junio|julio|agosto|"
    r"septiembre|setiembre|octubre|noviembre|diciembre)\b"
)

_FECHA_NUMERICA = re.compile(r"\b\d{1,2}[/-]\d{1,2}(?:[/-]\d{4})?\b")

MAX_PALABRAS_SEGUIMIENTO = 8

# Preguntas cortas después de un resultado que NO piden otro resultado:
# "¿cuánto paga el chance con 4 cifras?", "¿y eso cómo lo cobro?". Las
# responde el modelo con la base de conocimiento.
_OTRO_TEMA = re.compile(
    r"\b(paga|pagan|pagaria|cuesta|cuestan|vale|valen|cobro|cobrar|cobra|reclamo|reclamar)\b"
)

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


# --- ¿Gané? -----------------------------------------------------------------
# Pasó en producción: "puedes revisar si cayó el 5898 en boyacá, quiero saber
# si gané" recibió el resultado sin la comparación, y "¿entonces no gané?" el
# mismo resultado otra vez. La comparación es una cuenta exacta
# (`resultados.texto_comparacion`): la hace el código, nunca el modelo.

# Incluye las formas coloquiales: pasó en producción "y con risaralda cogí
# algo", justo después de comparar su número con Boyacá.
# "[a-z]?gane": pasó "peroe ncotonce sgane ?" — una letra pegada por error.
_PREGUNTA_GANE = re.compile(
    r"\b([a-z]?gane|ganaste|gano|ganamos|perdi|acerte|pegue|le pegue|cogi|coji|saque|me salio)\b"
)

# La serie del billete: "con la serie 03", "serie: 060", "serie #12". Se
# separa ANTES de buscar la fecha: pasó en producción que "el 0978 con la
# serie 03" se tomara como "el día 3" y comparara contra el sorteo
# equivocado.
_SERIE = re.compile(r"\bserie\s*(?:n(?:umero|ro|o)?\.?|#)?\s*:?\s*(\d{1,3})\b", re.IGNORECASE)

# El número que jugó: 3 o 4 cifras sueltas siempre lo son (un día del mes
# tiene 1 o 2). Con 1 o 2 cifras solo si lo dice ("jugué el 7", "número 25",
# "pata 40"), porque si no "el sábado 3" se tomaría por un número jugado.
# Lo que va después de un número que NO es un número jugado: "con 4 cifras",
# "500 pesos", "4.500 veces", "3 de octubre". Pasó en pruebas: "¿cuánto
# paga el chance con 4 cifras?" se tomaba como si hubiera jugado el 4.
_NO_ES_JUGADO = r"(?!\s*(?:cifras?|pesos|mil|veces|de\s|dias?|semanas?)\b)"
# Con 3 o 4 cifras no hay fecha posible ("1234 de octubre" no existe), así
# que "de" no se excluye: "el 6241 de tolima" sí es un número jugado.
_NO_ES_JUGADO_LARGO = r"(?!\s*(?:cifras?|pesos|mil|veces)\b)"
_NUMERO_LARGO = re.compile(rf"(?<![\d/.,$-])\b(\d{{3,4}})\b(?![/.,-]\d){_NO_ES_JUGADO_LARGO}")
_NUMERO_CORTO = re.compile(
    rf"\b(?:numero|jugue|jugado|jugando|pata|una|con)\s+(?:el\s+|al\s+)?(\d{{1,2}})\b{_NO_ES_JUGADO}"
)
# Un año ("3 de octubre de 2026") no es un número jugado.
_ANIO = re.compile(r"\b(?:de|del)\s+(19|20)\d{2}\b")

_COMPARACION_PREVIA = re.compile(
    r"Comparé tu número \*\*(\d{1,4})\*\*(?: con serie \*\*(\d{1,3})\*\*)?"
)

PIDE_NUMERO = (
    "Si me dices el número que jugaste, lo comparo con el resultado según las "
    "modalidades del chance."
)


# "Tengo / jugué el …": la persona da su número.
# No cuenta si es plata: "tengo 2000 pesos para jugar".
_DIO_SU_NUMERO = re.compile(
    r"\b(tengo|tenia|jugue|juego|jugaba|compre|mi numero|mi billete)\b[^\d]{0,15}"
    r"\d{1,4}(?:[\s,\-]+\d{2})?\b(?!\s*(pesos|mil|lucas|k)\b)"
)

# Dos pares seguidos tras "el"/"tengo"/"jugué": "el 12 38", "tengo 12,38".
_DE_A_DOS = re.compile(
    r"\b(?:el|tengo|jugu[eé]|juego|numero|número)\s+(\d{2})[\s,\-]+(\d{2})\b", re.IGNORECASE
)


def _numero_jugado(pregunta: str) -> tuple[str | None, str | None, str]:
    """(número que jugó el usuario, su serie, la pregunta sin los dos).

    Se quitan de la pregunta para que no se confundan con una fecha: con el
    "5898" adentro, "si cayó el 5898 en boyacá" no se entendía y se iba al
    modelo; con "serie 03", el 3 se tomaba por el día.
    """
    serie = None
    con_serie = _SERIE.search(pregunta)
    if con_serie:
        serie = con_serie.group(1)
        pregunta = pregunta[: con_serie.start()] + " " + pregunta[con_serie.end():]

    sin_anios = _ANIO.sub(" ", pregunta)
    largo = _NUMERO_LARGO.search(sin_anios)
    de_a_dos = _DE_A_DOS.search(sin_anios)
    if largo:
        numero = largo.group(1)
        # "el 1238, te repito, 12,38": la repetición de a dos se quita para
        # que el 12 no se tome por un día.
        pregunta = re.sub(
            rf"\b{numero[:2]}[\s,.\-]+{numero[2:]}\b", " ", pregunta
        ) if len(numero) == 4 else pregunta
    elif de_a_dos:
        # Por voz los números se dicen de a dos y Transcribe a veces los
        # deja separados: "tengo el 12 38" es el 1238.
        numero = de_a_dos.group(1) + de_a_dos.group(2)
        pregunta = pregunta[: de_a_dos.start()] + " " + pregunta[de_a_dos.end():]
        return numero, serie, pregunta
    else:
        corto = _NUMERO_CORTO.search(_normalizar(pregunta))
        if not corto:
            return None, serie, pregunta
        numero = corto.group(1)
    return numero, serie, re.sub(rf"\b{numero}\b", " ", pregunta, count=1)


def _resultados_previos(anterior: str) -> list[tuple[str, datetime]]:
    """(lotería, fecha) de cada resultado de la respuesta anterior, para
    compararlos con el número del usuario en un seguimiento."""
    pares: list[tuple[str, datetime]] = []
    for bloque in anterior.split("\n\n"):
        fechas = re.findall(r"(\d{2})/(\d{2})/(\d{4})", bloque)
        consultas = _loterias_de_respuesta(bloque)
        if not fechas or not consultas:
            continue
        d, m, a = fechas[-1]  # la del resultado, no la pedida si no jugó ese día
        fecha = datetime(int(a), int(m), int(d), tzinfo=BOGOTA)
        for c in consultas:
            if (c, fecha) not in pares:
                pares.append((c, fecha))
    return pares


def _unir_mismo_dia(busquedas: list) -> list:
    """Junta en una sola búsqueda los resultados del mismo día (Chontico Día y
    Noche), para mostrarlos bajo un solo encabezado y no repetirlo."""
    unidas: list = []
    for b in busquedas:
        # Solo se juntan resultados normales: uno con aviso de "ese día no
        # hubo sorteo" lleva su propio encabezado.
        juntable = b.estado == "ok" and not _otro_dia(b)
        previa = next(
            (u for u in unidas
             if juntable and u.estado == "ok" and not _otro_dia(u)
             and u.encontrada.date() == b.encontrada.date()),
            None,
        )
        if previa is None:
            unidas.append(b)
        else:
            unidas[unidas.index(previa)] = previa._replace(sorteos=previa.sorteos + b.sorteos)
    return unidas


# El signo que jugó en Astro: "con cáncer", "signo leo", "con todos los
# signos". "Todos" solo cuenta con "signos" o "con todos": "los resultados de
# todos" no es un signo.
_SIGNO_JUGADO = re.compile(
    r"\b(" + "|".join(SIGNOS_ASTRO) + r")\b|\b(todos los signos|con todos)\b"
)


def _signo_jugado(plano: str) -> str | None:
    encontrado = _SIGNO_JUGADO.search(plano)
    if not encontrado:
        return None
    return encontrado.group(1) or "todos"


def _con_comparacion(
    busquedas: list, jugado: str | None, pregunta_gane: bool, serie: str | None = None,
    signo: str | None = None,
) -> str:
    """Los resultados y, si dio su número, la comparación con un solo cierre."""
    busquedas = _unir_mismo_dia(busquedas)
    partes = [texto_para_usuario(b) for b in busquedas]
    if jugado:
        comparacion = texto_comparacion(jugado, busquedas, serie, signo)
        if comparacion:
            partes.append(comparacion)
    elif pregunta_gane:
        partes.append(PIDE_NUMERO)
    return "\n\n".join(partes)


def responder(pregunta: str, recientes_del_asistente: list[str]) -> str | None:
    """El resultado pedido, redactado en código, sin la serie salvo que la
    persona hable de ella (`resultados.sin_serie`). None si no es claro."""
    texto = _responder(pregunta, recientes_del_asistente)
    return sin_serie(texto, pregunta) if texto else texto


def _responder(pregunta: str, recientes_del_asistente: list[str]) -> str | None:
    """El resultado pedido, redactado en código. None si no es claro.

    `recientes_del_asistente`: las últimas respuestas del asistente, de la
    más vieja a la más nueva.
    """
    plano = _normalizar(pregunta)
    if _AMBIGUO.search(plano):
        return None

    jugado, serie, pregunta = _numero_jugado(pregunta)
    signo = _signo_jugado(plano)
    pregunta_gane = bool(_PREGUNTA_GANE.search(plano))
    # El número (y la serie) ya se dio antes en la conversación: se sigue
    # usando. Si pregunta si ganó ("y con risaralda cogí algo"), se busca en
    # las últimas respuestas; si no, solo cuando lo ÚLTIMO fue una
    # comparación ("es con el lunes pasado" tras comparar el 0978: pasó en
    # producción que la respuesta ya no comparaba).
    if jugado is None:
        fuentes = (
            list(reversed(recientes_del_asistente))
            if pregunta_gane
            else recientes_del_asistente[-1:]
        )
        for previa in fuentes:
            encontrado = _COMPARACION_PREVIA.search(previa)
            if encontrado:
                jugado = encontrado.group(1)
                serie = serie or encontrado.group(2)
                break

    consultas, resto = loterias_en(pregunta)
    # "Jugué el 4793 en boyacá, ¿gané?" no dice "cayó" ni "resultado", pero
    # nombrar la lotería con su número o preguntar si ganó es pedirlo igual.
    pide = bool(_PIDE_RESULTADO.search(plano)) or bool(
        consultas and (jugado or pregunta_gane)
    )

    # Seguimiento de un resultado ya dado: "y el sábado?", "de octubre el 3",
    # "y medellín?". Solo si es corto y lo último que se dio fue un resultado.
    anterior = recientes_del_asistente[-1] if recientes_del_asistente else ""
    # "Yo tengo el 1238" con un resultado reciente (aunque la última
    # respuesta fuera otra cosa) es preguntar si ganó: va a la comparación.
    if not pide and not consultas and jugado and _DIO_SU_NUMERO.search(plano) and any(
        _ES_RESULTADO.search(r) for r in recientes_del_asistente
    ):
        pide = True
    seguimiento = (
        not pide
        and len(pregunta.split()) <= MAX_PALABRAS_SEGUIMIENTO
        and bool(_ES_RESULTADO.search(anterior))
        and not _OTRO_TEMA.search(plano)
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

    # "¿Entonces no gané?" o el número solo ("5898"), justo después de un
    # resultado: se compara con ESE resultado.
    # Pasó: "¿qué cayó en Boyacá?" → resultado; un mensaje que no se
    # entendió → "No logré entender…"; "yo tengo el 1238" → solo se volvió a
    # mostrar el resultado, sin decir si ganó. Con el número dado, se busca
    # el último resultado entre las respuestas recientes.
    ultimo_resultado = anterior if _ES_RESULTADO.search(anterior) else (
        next((r for r in reversed(recientes_del_asistente) if _ES_RESULTADO.search(r)), "")
        if jugado else ""
    )
    if (
        not consultas
        and (jugado or pregunta_gane)
        and ultimo_resultado
        and not _HABLA_DE_FECHA.search(resto)
    ):
        previos = _resultados_previos(ultimo_resultado)
        if previos:
            return _con_comparacion(
                [buscar(c, f) for c, f in previos], jugado, pregunta_gane, serie, signo
            )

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

    return _con_comparacion(
        [buscar(c, fecha) for c in consultas], jugado, pregunta_gane, serie, signo
    )
