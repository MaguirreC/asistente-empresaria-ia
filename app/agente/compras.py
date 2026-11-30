"""`preparar_compra`: el agente arma la apuesta conversando, el código valida.

Reutiliza las 7 recetas de `app/flujos/` (chance, astro, chance_millonario,
doble_play, baloto, miloto, betplay) **sin su máquina de pasos**. En el bot
actual la receta decide qué preguntar y en qué orden; aquí el agente conversa
como quiera y, cada vez que tiene datos nuevos, llama la herramienta con TODO
lo que sabe. La herramienta recorre la receta con esos datos y responde una
de tres cosas:

- **Falta un dato** → cuál, con la pregunta de la receta y sus opciones
  válidas, para que el agente lo pida a su manera.
- **Un dato no sirve** → por qué (el mismo texto de ayuda de la receta).
- **Está completa** → el formulario para el front (mismo contrato de
  CONTRATO_FRONT.md § 7.4) y el resumen con las cifras ya calculadas.

Así las reglas del negocio (loterías vigentes de la fecha, mínimo de la
colilla, rango de valores de Astro, números al azar del backend) siguen en
un solo lugar y en código, como pide la regla 1 del proyecto.

La herramienta no guarda nada entre llamadas: devuelve los datos ya
confirmados (con el número al azar ya elegido, por ejemplo) y el agente los
reenvía tal cual en la siguiente.
"""
import json
import logging
import random
import re
import unicodedata
from typing import NamedTuple

from app import flujos  # noqa: F401  (importar registra las recetas)
from app.flujos import astro, chance_millonario, doble_play
from app.flujos import super_chance  # noqa: F401  (registra la receta; solo la usa el agente)
from app.flujos.motor import _FLUJOS, FlujoNoDisponible, Paso, formatear_pesos, pide_aleatorio

logger = logging.getLogger(__name__)

PRODUCTOS = sorted(_FLUJOS)

# Recetas que tienen tope de apuestas por compra (`MAXIMO_APUESTAS`).
_RECETAS_CON_MAXIMO = {"astro": astro}

PREPARAR_COMPRA = {
    "name": "preparar_compra",
    "description": (
        "Arma la compra de un producto y la deja cargada en la pantalla para "
        "que el usuario la revise y la pague. Productos: "
        + ", ".join(PRODUCTOS) + ". "
        "Llámala apenas el usuario decida qué quiere jugar, aunque todavía no "
        "tengas todos los datos, y vuelve a llamarla cada vez que te dé uno "
        "nuevo, mandando SIEMPRE todos los datos que ya conoces. La respuesta "
        "te dice qué dato falta (con sus opciones válidas), si alguno no es "
        "válido, o que la compra quedó lista. No adivines datos que el usuario "
        "no te dio: pídeselos. No requiere sesión: la sesión solo se pide al "
        "pagar (`ir_a_pagar`).\n"
        "Súper Chance es su propio producto (\"super_chance\"), no \"chance\". "
        "NO sirve para Paga Más ni Mega Chance.\n"
        "Claves de `datos` por producto (la respuesta te confirma cuáles faltan):\n"
        "Lotería al azar: manda \"al azar\" y, si la persona la limitó a "
        "una franja, inclúyela tal cual (\"al azar de la noche\", \"al azar "
        "de la tarde\", \"al azar de día\"). Si pide \"las principales\" o "
        "\"las tradicionales\", manda loteria=\"las principales\": la respuesta "
        "te dice cuáles son hoy.\n"
        "- chance: fecha (omítela si es hoy), loteria, numero, modalidades "
        "(ej. \"Directo, Pata\"; si la persona no la dijo, omítela: queda en "
        "Directo), valor_directo / valor_combinado / valor_pata / valor_una "
        "(uno por modalidad elegida)\n"
        "- astro: sorteo, y por cada apuesta N=1…4: numero_N, signo_N (uno de "
        "los 12, o \"Todos los signos\", que la pantalla sí admite), valor_N "
        "(máximo 4 apuestas por compra; no mandes continuar_N: se deduce de "
        "cuántas apuestas mandes). Si quiere un Astro al azar (no le importa "
        "el número ni el signo), manda automatico=\"sí\" con sorteo y valor_1, "
        "sin numero_1 ni signo_1: Astro elige número y signo al vender. Es "
        "UNA apuesta y UN sorteo (Sol o Luna); para más, una compra por cada "
        "una (otra `apuesta`)\n"
        f"- chance_millonario: loteria_1, loteria_2, numero_1…numero_5 (4 cifras). "
        f"Valor fijo {formatear_pesos(chance_millonario.VALOR_APUESTA)}: no lo pidas\n"
        f"- doble_play (Regional): loteria_1, loteria_2, numero_1…numero_5 (4 "
        f"cifras). Valor fijo {formatear_pesos(doble_play.VALOR_APUESTA)}: no lo pidas\n"
        "- baloto: cantidad, y por cada apuesta N: numeros_N, superbalota_N, "
        "revancha_N (sí/no: cada apuesta la lleva o no; si no la mandas, va "
        "CON Revancha). Para todas igual, basta con `revancha` (sí/no) una vez\n"
        "- miloto: cantidad, numeros_N\n"
        "- betplay: monto\n"
        "- super_chance: fecha (omítela si es hoy), loteria, numero (3 cifras), "
        "valor (4500, 5500 o 6000: no hay otros)"
    ),
    "input_schema": {
        "type": "object",
        "properties": {
            "producto": {"type": "string", "enum": PRODUCTOS},
            "apuesta": {
                "type": "string",
                "description": (
                    "Referencia de esta compra: \"1\" para la primera, \"2\" para "
                    "la segunda, etc. Cada formulario lleva UN número y UNA "
                    "lotería, así que son compras distintas: dos loterías, o "
                    "dos números aunque sea en la misma lotería (ej. el 5689 a "
                    "4 cifras y el 689 a 3 cifras). Usa la misma referencia "
                    "solo para corregir esa misma compra."
                ),
            },
            "datos": {
                "type": "object",
                "description": (
                    "Datos por su identificador, tal como te los pidió esta "
                    "herramienta (ej. {\"fecha\": \"Hoy — ...\", \"numero\": "
                    "\"1234\"}). Valores en texto. Para elegir de una lista, "
                    "usa la etiqueta exacta de la opción. Para un número o una "
                    "lotería al azar, escribe \"al azar\"."
                ),
                "additionalProperties": {"type": "string"},
            },
        },
        "required": ["producto", "apuesta", "datos"],
    },
}
NOMBRE_PREPARAR_COMPRA = PREPARAR_COMPRA["name"]


def _etiqueta_de(paso: Paso, valor: object) -> str:
    """Cómo debe reenviar el agente un valor ya confirmado.

    Si el paso tenía opciones, la etiqueta exacta de la elegida: reenviar
    solo "CHONTICO" sería ambiguo entre "CHONTICO DIA" y "CHONTICO NOCHE"
    (`elegir_de` no elige si hay más de una coincidencia).
    """
    for etiqueta in paso.opciones:
        # "Elegir al azar" genera un número nuevo (en Baloto y MiLoto, con una
        # llamada al backend): nunca coincide y no vale la pena llamarlo.
        if pide_aleatorio(etiqueta):
            continue
        try:
            if paso.interpretar(etiqueta) == valor:
                return etiqueta
        except FlujoNoDisponible:
            break
    if isinstance(valor, dict):
        return str(valor.get("nombre", valor))
    if isinstance(valor, (list, tuple)):
        return ", ".join(str(v) for v in valor)
    if isinstance(valor, bool):
        return "sí" if valor else "no"
    return str(valor)


def _resolver_jornada(flujo, datos: dict, paso: Paso, entrada: dict) -> object | None:
    """La jornada es un paso intermedio para no listar 25 loterías. Si el
    agente ya trae la lotería, se deduce la jornada en vez de pedirla."""
    clave_loteria = paso.id.replace("jornada", "loteria")
    if clave_loteria not in entrada:
        return None
    # "con chontico" quedaba en Chontico Día con la nota "es la única
    # disponible", cuando Chontico Noche también jugaba ese día: en la franja
    # de la noche "chontico" coincidía con dos (Chontico Noche y Súper
    # Chontico), la receta lo daba por ambiguo ahí, y solo quedaba el del
    # mediodía. Si el nombre coincide con varias loterías en todo el listado,
    # no se deduce nada: el agente pregunta cuál (`_faltan_loterias`).
    todas = [o for o, _ in _todas_las_loterias(flujo, datos, paso)]
    if len(_coinciden(entrada[clave_loteria], todas)) > 1:
        return None
    encajan = []
    for etiqueta in paso.opciones:
        jornada = paso.interpretar(etiqueta)
        siguiente = flujo.siguiente_paso({**datos, paso.id: jornada})
        if siguiente is not None and siguiente.id == clave_loteria:
            if _interpretar_loteria(siguiente, entrada[clave_loteria]) is not None:
                encajan.append(jornada)
    return encajan[0] if len(encajan) == 1 else None


# "Las principales" son las loterías tradicionales (lo definió el negocio el
# 30 nov 2026). Misma lista que usan los resultados.
_PIDE_PRINCIPALES = re.compile(r"\b(principales|principal|tradicionales|tradicional)\b")


def _tradicionales_abiertas(flujo, datos: dict, paso: Paso, clave_loteria: str) -> list[str]:
    from app.resultados_directos import _PRINCIPALES

    if paso.id == clave_loteria:
        etiquetas = list(paso.opciones)
    else:
        etiquetas = [o for o, _ in _todas_las_loterias(flujo, datos, paso)]
    return [
        e for e in etiquetas
        if any(set(c.split()) <= _palabras(e.split(" — ")[0]) for c in _PRINCIPALES)
    ]


def _texto_principales(abiertas: list[str], confirmados: dict) -> str:
    if not abiertas:
        return (
            "\"Las principales\" son las loterías tradicionales, y a esta hora "
            "no queda ninguna abierta hoy para este juego. Díselo a la persona y "
            "ofrécele las diarias que siguen abiertas."
        )
    nombres = [e.split(" — ")[0] for e in abiertas]
    return (
        f"\"Las principales\" son las loterías tradicionales. Hoy siguen "
        f"abiertas: {', '.join(nombres)}. Arma UNA compra por cada una (otra "
        f"`apuesta` por lotería, mismos datos), sin preguntar cuáles son. Si "
        f"la persona dijo un número de loterías (\"las dos principales\") "
        f"distinto de las {len(nombres)} abiertas, pregunta solo cuáles quiere."
        f"\nDatos ya confirmados: {_confirmados(confirmados)}"
    )


def _franja_pedida(texto: str) -> str | None:
    """La franja con la que la persona limitó el azar: "una de la noche"."""
    palabras = _palabras(texto)
    if palabras & {"noche", "nocturna", "nocturnas", "noches"}:
        return "noche"
    for franja in ("mediodia", "manana", "tarde"):
        if franja in palabras:
            return franja
    if palabras & {"dia", "diurna", "diurnas"}:
        return "dia"
    return None


_FRANJAS_DE_DIA = {"Mañana", "Mediodía", "Tarde"}


def _es_de_la_franja(etiqueta: str, franja_cierre: str | None, pedida: str) -> bool:
    """`franja_cierre`: la jornada de `motor.JORNADAS` (por hora de cierre),
    o None si el paso no agrupó por jornada."""
    nombre = _palabras(etiqueta.split(" — ")[0])
    if pedida == "noche":
        # Como en la página de resultados: "Noche" son las diarias de noche
        # (CHONTICO NOCHE, DORADO NOCHE…), no las tradicionales (Medellín,
        # Risaralda) aunque cierren a las 9:50 p.m.
        return "noche" in nombre
    if pedida == "dia":
        return "noche" not in nombre and ("dia" in nombre or franja_cierre in _FRANJAS_DE_DIA)
    if "noche" in nombre:
        return False  # PAISITA NOCHE cierra 5:45 p.m., pero no es "de la tarde"
    if franja_cierre is None:
        return True  # sin jornada no se sabe la hora: no se descarta
    return _palabras(franja_cierre) == {pedida}


def _loteria_al_azar(
    flujo, datos: dict, paso: Paso, clave_loteria: str, pedido: str = "",
    numero: str = "",
) -> str | None:
    """Una lotería al azar del listado REAL de ese juego, disponible ahora.

    La pidió una persona ("escoge las loterías al azar") y el agente le dijo
    que no se podía: las recetas solo tenían número al azar. Se elige entre
    las mismas opciones que ofrecería la pantalla (abiertas, de ese juego, y
    sin repetir la primera lotería), nunca de otro listado.

    Si la persona limitó el azar a una franja ("cualquiera que juegue en la
    noche"), se elige solo entre esas. Pasó: salió CULONA DIA. Si no hay
    ninguna abierta de esa franja, devuelve None (no se elige otra).
    """
    if paso.id == clave_loteria:
        candidatas = [(o, None) for o in paso.opciones]
    else:  # paso de jornada: se juntan las loterías de todas las franjas
        candidatas = _todas_las_loterias(flujo, datos, paso)
    pedida = _franja_pedida(pedido)
    if pedida:
        candidatas = [(o, f) for o, f in candidatas if _es_de_la_franja(o, f, pedida)]
    # Al azar no se elige un Pick que no cuadre con las cifras del número
    # (pasó: 1234 en PICK 3 NOCHE). PICK 3 es solo de 3 cifras (confirmado:
    # la receta lo exige); PICK 4 con 3 cifras no está confirmado
    # (`_PENDIENTES.md`), así que tampoco lo elegimos por la persona.
    # El número al azar de chance siempre sale de 4 cifras (`chance.py`).
    cifras = 4 if pide_aleatorio(numero) else len(re.sub(r"\D", "", numero))
    distinto = {4: "3", 3: "4"}.get(cifras)
    if distinto:
        candidatas = [
            (o, f) for o, f in candidatas
            if not {"pick", distinto} <= _palabras(o.split(" — ")[0])
        ]
    return random.choice(candidatas)[0] if candidatas else None


def _todas_las_loterias(flujo, datos: dict, paso: Paso) -> list[tuple[str, str]]:
    """[(etiqueta de la lotería, franja)] de todas las jornadas del paso."""
    clave_loteria = paso.id.replace("jornada", "loteria")
    todas = []
    for etiqueta in paso.opciones:
        siguiente = flujo.siguiente_paso({**datos, paso.id: paso.interpretar(etiqueta)})
        if siguiente is not None and siguiente.id == clave_loteria:
            todas += [(o, etiqueta.split(" — ")[0]) for o in siguiente.opciones]
    return todas


# Palabras que no distinguen una lotería de otra ("la de Bogotá").
_VACIAS = {"la", "el", "los", "las", "de", "del", "en", "con", "loteria", "lot"}


def _coinciden(dicho: str, etiquetas: list[str]) -> list[str]:
    """Las loterías cuyo nombre contiene todas las palabras de lo que dijo la
    persona: "chontico" → CHONTICO DIA, CHONTICO NOCHE, SUPER CHONTICO…"""
    palabras = _palabras(dicho) - _VACIAS
    if not palabras:
        return []
    return [e for e in etiquetas if palabras <= _palabras(e.split(" — ")[0])]


def _revancha_por_defecto(entrada: dict, previos: dict) -> str | None:
    """Baloto: cada apuesta lleva Revancha salvo que la persona diga que no
    (pedido por el negocio el 26 nov 2026: se asume que la quiere y se le
    ofrece quitarla). Modifica `entrada`; devuelve una nota para el agente o
    None.

    En una corrección se respeta lo ya confirmado de esa apuesta (`previos`):
    si la quitó, no vuelve a aparecer. Antes el agente se detenía a preguntar
    "¿con Revancha?" y la compra no se armaba ("un Baloto aleatorio" quedaba
    a medias).
    """
    apuestas = sum(1 for k in entrada if re.fullmatch(r"numeros_\d+", k))
    cantidad = re.sub(r"\D", "", entrada.get("cantidad", ""))
    puestas = []
    for i in range(1, max(apuestas, int(cantidad) if cantidad else 0, 1) + 1):
        clave = f"revancha_{i}"
        if entrada.get(clave, "").strip():
            continue
        if previos.get(clave):
            entrada[clave] = previos[clave]
        else:
            entrada[clave] = "sí"
            puestas.append(i)
    if not puestas:
        return None
    return (
        "La Revancha quedó incluida (+$3.000 por apuesta) porque no dijo lo "
        "contrario. Díselo en tu cierre y ofrécele quitarla en una frase (\"Te "
        "la dejé con Revancha; si prefieres sin ella, me dices\"). Si la quita, "
        "vuelve a llamar con `revancha` = \"no\" (o `revancha_N` para una sola)."
    )


_NOMBRE_MODALIDAD = {"directo": "Directo", "combinado": "Combinado", "pata": "Pata", "una": "Uña"}


def _modalidad_por_defecto(entrada: dict) -> str | None:
    """Chance sin modalidad dicha: es Directo, como lo entiende cualquier
    vendedor (pedido por el negocio el 26 nov 2026). Combinado, Pata o Uña
    solo si la persona lo dice. Modifica `entrada`; devuelve una nota para el
    agente o None.

    - Si el agente mandó valores por modalidad (`valor_pata`…) sin la lista,
      las modalidades son esas: no se supone nada.
    - Si mandó un valor suelto (`valor`), va todo a Directo.
    Antes el paso de modalidades se preguntaba siempre, y el modelo a veces
    suponía Combinado por su cuenta ("el 1227 de 2000" → `valor_combinado`).
    """
    con_valor = [m for m in _NOMBRE_MODALIDAD if entrada.get(f"valor_{m}", "").strip()]
    if con_valor:
        entrada["modalidades"] = ", ".join(_NOMBRE_MODALIDAD[m] for m in con_valor)
        return None
    entrada["modalidades"] = "Directo"
    if entrada.get("valor", "").strip():
        entrada["valor_directo"] = entrada.pop("valor")
    return (
        "No dijo la modalidad, así que quedó en Directo (lo normal en chance). "
        "Menciónalo en tu respuesta (\"te lo dejé en Directo\") por si quería "
        "Combinado, Pata o Uña."
    )


def _interpretar_loteria(paso: Paso, dicho: str):
    """Como `paso.interpretar`, pero si no encaja tal cual se reintenta sin
    las palabras vacías: "la de Bogotá" no encajaba y "Bogotá" sí (la
    persona lo dice así, sobre todo por voz). Solo como segundo intento, para
    no romper nombres como "La Caribeña"."""
    valor = paso.interpretar(dicho)
    if valor is None:
        limpio = " ".join(
            p for p in str(dicho).split() if not (_palabras(p) and _palabras(p) <= _VACIAS)
        )
        if limpio and limpio != dicho:
            valor = paso.interpretar(limpio)
    return valor


def _faltan_loterias(flujo, datos: dict, paso: Paso, entrada: dict, confirmados: dict) -> str:
    clave_loteria = paso.id.replace("jornada", "loteria")
    todas = _todas_las_loterias(flujo, datos, paso)
    lineas = [f"- {o}  ({franja})" for o, franja in todas]
    varias = (
        _coinciden(entrada[clave_loteria], [o for o, _ in todas])
        if clave_loteria in entrada else []
    )
    if len(varias) > 1:
        # Pasó con "Dorado": coincidía con Mañana, Tarde y Noche, y el texto
        # de abajo hacía que el agente dijera que no estaba disponible.
        nombres = ", ".join(o.split(" — ")[0] for o in varias)
        estado = (
            f"\"{entrada[clave_loteria]}\" coincide con varias loterías: {nombres}. "
            "Pregúntale en una frase cuál quiere (por ejemplo \"¿Chontico Día o "
            "Chontico Noche?\"). No digas que no está disponible."
        )
    elif clave_loteria in entrada:
        # Neutral a propósito: no se sabe si cerró o si ese producto no la
        # ofrece. Con "no está entre las abiertas" el agente respondió
        # "Chontico Día ya cerró por hoy" a las 10:56 a. m., cuando en
        # realidad el Chance Millonario no la tenía en su listado.
        estado = (
            f"\"{entrada[clave_loteria]}\" no aparece en el listado de loterías "
            f"de {flujo.producto} disponible ahora (o coincide con varias: usa la "
            "etiqueta exacta). Dile SOLO que no está disponible para este juego "
            "y ofrece las de la lista. No des ningún motivo (que cerró, que el "
            "juego no trabaja con ese tipo de lotería, etc.): no lo sabemos, y "
            "pasó que el motivo inventado era falso."
        )
    else:
        estado = f"Falta el dato `{clave_loteria}`."
    producto = flujo.producto
    return (
        f"{estado}\nPara {producto} se necesita en total: "
        f"{_DATOS_DEL_PRODUCTO.get(producto, '-')}. Pide en UNA sola frase todo "
        f"lo que aún no te haya dicho, no solo este dato.\n"
        f"Listado de loterías de {producto} que se pueden elegir ahora. Una "
        f"lotería que no esté aquí puede que este producto no la ofrezca: no "
        f"digas que cerró. (No le pegues la lista entera: sugiere las que "
        f"encajen con lo que dijo, o pregúntale a qué hora prefiere):\n"
        + "\n".join(lineas)
        + f"\nDatos ya confirmados (reenvíalos tal cual en la próxima llamada): "
        f"{_confirmados(confirmados)}"
    )


# Identificadores de paso que usan las recetas. Una clave fuera de esto es un
# nombre inventado por el modelo ("modalidad", "valor"): se le avisa para que
# no tenga que adivinar llamada tras llamada.
_CLAVE_CONOCIDA = re.compile(
    r"^(fecha|jornada(_\d+)?|loteria(_\d+)?|numero(_\d+)?|numeros_\d+|modalidades|"
    r"valor|valor_\w+|sorteo|signo_\d+|continuar_\d+|cantidad|superbalota_\d+|revancha|revancha_\d+|monto|automatico)$"
)


# Todo lo que pide cada producto, para que el agente lo pida de una vez ("¿qué
# número, con qué signo, cuánto y en qué sorteo?") en vez de ir paso a paso
# detrás de la receta. La receta solo sabe cuál es el SIGUIENTE dato: esto es
# la vista completa. Si cambia una receta, revisar aquí.
_DATOS_DEL_PRODUCTO: dict[str, str] = {
    "chance": "lotería, número (3 o 4 cifras) y valor (el día se asume hoy y "
              "la modalidad es Directo si no dice otra)",
    "astro": "sorteo (Sol, Luna o los dos) y, por cada apuesta (máximo 4 por "
             "compra), número de 4 cifras, signo (o todos los signos) y valor. "
             "Si lo quiere al azar: automatico=\"sí\", un sorteo y el valor",
    # Valor y cantidad salen de la receta para no desincronizarse. Pasó: el
    # agente pedía "el valor de la apuesta" y "números de 3 o 4 cifras" en
    # productos de precio fijo y 4 cifras.
    "chance_millonario": (
        f"las 2 loterías y {chance_millonario.CANTIDAD_NUMEROS} números de 4 "
        f"cifras. El valor es FIJO, "
        f"{formatear_pesos(chance_millonario.VALOR_APUESTA)}: no lo preguntes, "
        f"solo infórmalo"
    ),
    "doble_play": (
        f"las 2 loterías y {doble_play.CANTIDAD_NUMEROS} números de 4 cifras "
        f"(Doble Play Regional). El valor es FIJO, "
        f"{formatear_pesos(doble_play.VALOR_APUESTA)}: no lo preguntes, solo "
        f"infórmalo"
    ),
    "baloto": "cuántas apuestas y, por cada una, los 5 números y la superbalota "
              "(o al azar). La Revancha va incluida salvo que diga que no: no la "
              "preguntes",
    "miloto": "cuántas apuestas y los números de cada una",
    "betplay": "el monto",
    "super_chance": (
        "lotería, número de 3 cifras y uno de los valores fijos: "
        + ", ".join(
            f"{formatear_pesos(v)} (paga {formatear_pesos(p)})"
            for v, p in super_chance.VALORES
        )
        + " (el día se asume hoy)"
    ),
}


_TITULOS = {
    "super_chance": "Súper Chance",
    "miloto": "MiLoto",
    "betplay": "Betplay",
}


class Resultado(NamedTuple):
    formulario: dict | None   # para el front (CONTRATO_FRONT.md § 7.4)
    resumen: str | None       # para el usuario, redactado en código
    texto: str                # para el modelo
    confirmados: dict = {}    # datos ya resueltos, para la siguiente llamada


def _resumen_para_usuario(flujo, datos: dict) -> str:
    """Las líneas del resumen de la receta, sin su saludo ni su cierre.

    El resumen de la receta habla de "tú" ("Así queda tu chance", "Te lo
    dejo cargado"); el agente pone el cierre él mismo. Lo
    que importa conservar son las cifras, y esas están en las viñetas.
    """
    lineas = [l for l in flujo.resumen(datos).splitlines() if l.lstrip().startswith("•")]
    titulo = _TITULOS.get(flujo.producto, flujo.producto.replace("_", " ").title())
    return f"**{titulo}**\n" + "\n".join(lineas)


def _aviso_claves(entrada: dict) -> str:
    raras = [k for k in entrada if not _CLAVE_CONOCIDA.match(k)]
    if not raras:
        return ""
    return (
        f"\nEstas claves no existen y se ignoraron: {', '.join(raras)}. Usa solo "
        "los identificadores que te pide esta herramienta."
    )


def _palabras(texto: str) -> set[str]:
    texto = unicodedata.normalize("NFD", (texto or "").lower())
    texto = "".join(c for c in texto if unicodedata.category(c) != "Mn")
    return set(re.sub(r"[^a-z0-9 ]", " ", texto).split())


# Palabras que distinguen dos sorteos de la misma lotería (Chontico Día y
# Chontico Noche). Si la persona no dijo ninguna, el nombre era ambiguo.
_JORNADA = {"dia", "noche", "tarde", "manana", "mediodia"}


def _nota_interpretacion(paso: Paso, dicho: str | None, elegida: str) -> str | None:
    """Si un nombre corto se resolvió a una lotería concreta, decirlo.

    Pasó: "valle y chontico" quedó como CHONTICO NOCHE (el único Chontico
    del Chance Millonario ese día) y nadie se lo dijo a la persona, que
    quería el del día. Para loterías, si lo que escribió no es el nombre
    completo de la elegida, el agente tiene que confirmarlo.
    """
    if not dicho or not paso.id.startswith("loteria"):
        return None
    nombre = elegida.split(" — ")[0]
    jornada_elegida = _palabras(nombre) & _JORNADA
    if not jornada_elegida or jornada_elegida & _palabras(dicho):
        return None
    return (
        f"\"{dicho}\" se entendió como {nombre}: es la única con ese nombre "
        f"disponible para este producto ahora. Díselo a la persona en tu "
        f"respuesta (por ejemplo: \"tomé {nombre}, que es el que está "
        f"disponible\"), por si quería otra jornada."
    )


def _texto_notas(notas: list[str]) -> str:
    return "".join(f"\nIMPORTANTE: {n}" for n in notas)


def _confirmados(confirmados: dict) -> str:
    return json.dumps(confirmados, ensure_ascii=False)


def preparar(
    producto: str, entrada: dict, autenticado: bool, previos: dict | None = None
) -> Resultado:
    """`previos`: lo que quedó confirmado en la llamada anterior de esta misma
    compra. Si el agente vuelve a mandar "al azar" para un dato que ya se
    sorteó, se usa el que salió: pasó que al corregir solo la Revancha de un
    Baloto, los números cambiaron."""
    confirmados: dict[str, str] = {}
    r = _preparar(producto, entrada, autenticado, previos, confirmados)
    return r._replace(confirmados=confirmados)


_SI = re.compile(r"^\s*(s[ií]|true|1|yes)\b", re.IGNORECASE)
_OTRA_APUESTA = re.compile(r"(numero|signo|valor)_([2-9]|\d{2,})")


def _astro_automatico(entrada: dict) -> bool:
    """¿Es un Astro automático? Saca de `entrada` las claves que lo piden.

    Lo es si el agente lo pidió (`automatico` = sí) o si mandó el número al
    azar sin un signo concreto: "un astro al azar" no es un número inventado
    por nosotros con un signo que la persona no eligió, es el modo Automático
    de la pantalla (Astro elige los dos al vender). Con un signo concreto
    ("al azar con Leo") sigue siendo manual: el número se elige aquí.
    Solo una apuesta: si trae una segunda, no aplica.
    """
    pedido = entrada.pop("automatico", "")
    if any(_OTRA_APUESTA.fullmatch(k) for k in entrada):
        return False
    numero, signo = entrada.get("numero_1", ""), entrada.get("signo_1", "")
    if signo.strip() and not pide_aleatorio(signo):
        return False  # eligió el signo: es manual
    al_azar = pide_aleatorio(numero) and (not signo.strip() or pide_aleatorio(signo))
    if not (_SI.match(pedido) or al_azar):
        return False
    entrada.pop("numero_1", None)
    entrada.pop("signo_1", None)
    return True


def _preparar(
    producto: str, entrada: dict, autenticado: bool, previos: dict | None, confirmados: dict
) -> Resultado:
    flujo = _FLUJOS.get(producto)
    if flujo is None:
        return Resultado(None, None, f"'{producto}' no se puede armar desde el chat. Productos: {', '.join(PRODUCTOS)}.")
    # Sin sesión también se arma: la sesión se pide solo al pagar
    # (`pago.preparar`). Pasó: 30 de 227 respuestas pedían entrar a mitad de
    # la compra y 19 veces la persona tuvo que escribir "Ya inicié sesión,
    # continúa" para retomar (26-27 nov 2026).

    entrada = {k: str(v) for k, v in (entrada or {}).items()}
    for clave, valor in (previos or {}).items():
        if clave in entrada and pide_aleatorio(entrada[clave]):
            # Lo que ya salió al azar se mantiene, salvo que ahora la persona
            # lo limite a una franja que no cumple ("mejor una de la noche").
            pedida = _franja_pedida(entrada[clave]) if clave.startswith("loteria") else None
            if pedida and not _es_de_la_franja(valor, None, pedida):
                continue
            entrada[clave] = valor
    if producto == "baloto" and "revancha" in entrada:
        # "Todas con Revancha": la receta la pregunta por apuesta
        # (`revancha_N`). La que ya venga individual manda sobre la general.
        # Solo hasta el número de apuestas: una `revancha_N` de más quedaría
        # como dato sobrante y la compra no se armaría.
        general = entrada.pop("revancha")
        apuestas = sum(1 for k in entrada if re.fullmatch(r"numeros_\d+", k))
        cantidad = re.sub(r"\D", "", entrada.get("cantidad", ""))
        for i in range(1, max(apuestas, int(cantidad) if cantidad else 0, 1) + 1):
            entrada.setdefault(f"revancha_{i}", general)
    datos: dict = {}
    notas: list[str] = []
    if producto == "astro" and _astro_automatico(entrada):
        datos[astro.AUTOMATICO] = True
        confirmados[astro.AUTOMATICO] = "sí"
    if producto == "baloto":
        nota = _revancha_por_defecto(entrada, previos or {})
        if nota:
            notas.append(nota)
    if producto == "chance" and not entrada.get("modalidades", "").strip():
        # En una corrección ("mejor en la de Medellín") manda lo ya
        # confirmado de esa compra, no el Directo por defecto.
        if (previos or {}).get("modalidades"):
            entrada["modalidades"] = previos["modalidades"]
        nota = None if entrada.get("modalidades") else _modalidad_por_defecto(entrada)
        if nota:
            notas.append(nota)
    try:
        for _ in range(60):  # tope de pasos: Astro y Baloto repiten por apuesta
            paso = flujo.siguiente_paso(datos)
            if paso is None:
                # Datos que el agente mandó y la receta nunca pidió: apuestas
                # de más (Astro admite 4 por compra) o valores de modalidades
                # que no eligió. Armar la compra sin ellos perdería parte de lo
                # que pidió la persona, así que no se arma: se avisa.
                sobrantes = [
                    k for k in entrada
                    if _CLAVE_CONOCIDA.match(k) and k not in datos
                    and not k.startswith(("continuar_", "jornada"))
                ]
                if sobrantes:
                    limite = getattr(_RECETAS_CON_MAXIMO.get(producto), "MAXIMO_APUESTAS", None)
                    return Resultado(None, None, (
                        f"No se armó: sobran datos que esta compra no admite "
                        f"({', '.join(sobrantes)})."
                        + (f" {producto} permite máximo {limite} apuestas por "
                           f"compra: arma una compra con las primeras {limite} y "
                           f"otra (con otra `apuesta`) para las demás, y "
                           f"cuéntaselo a la persona." if limite else
                           " Revisa con la persona qué quiso decir.")
                        + f"\nDatos ya confirmados: {_confirmados(confirmados)}"
                    ))
                logger.info("Compra de %s preparada por el agente", producto)
                resumen = _resumen_para_usuario(flujo, datos)
                return Resultado(flujo.formulario(datos), resumen, (
                    "COMPRA LISTA (todavía no está en el carrito ni pagada). "
                    "El sistema le muestra este resumen automáticamente, justo "
                    "antes de tu respuesta, así que NO lo repitas ni reescribas "
                    "cifras: cierra con una o dos frases que le pregunten si "
                    "desea pagar ahora (`ir_a_pagar`) o agregar algo más.\n\n"
                    + resumen + _texto_notas(notas)
                ))

            if paso.id.startswith(("jornada", "loteria")):
                clave_lot = paso.id.replace("jornada", "loteria")
                if _PIDE_PRINCIPALES.search(" ".join(_palabras(entrada.get(clave_lot, "")))):
                    return Resultado(None, None, _texto_principales(
                        _tradicionales_abiertas(flujo, datos, paso, clave_lot), confirmados))
                if pide_aleatorio(entrada.get(clave_lot, "")):
                    elegida = _loteria_al_azar(
                        flujo, datos, paso, clave_lot, entrada.get(clave_lot, ""),
                        datos.get("numero") or entrada.get("numero", ""))
                    if elegida:
                        # Se reemplaza por la etiqueta exacta: así se resuelve
                        # igual que si la hubiera elegido la persona, y vuelve
                        # en "confirmados" para que no cambie en otra llamada.
                        entrada[clave_lot] = elegida
                        notas.append(
                            f"La lotería `{clave_lot}` se eligió al azar: "
                            f"{elegida.split(' — ')[0]}. Díselo a la persona."
                        )
                    elif _franja_pedida(entrada.get(clave_lot, "")):
                        notas.append(
                            "No hay ninguna lotería abierta de la franja que pidió "
                            "la persona: díselo y ofrécele las que siguen abiertas. "
                            "No elijas una de otra franja."
                        )

            if paso.id.startswith("continuar_") and paso.opciones:
                # Astro pregunta "¿otra apuesta?" después de cada una. Se
                # deduce SIEMPRE, ignorando lo que mande el agente: si trae
                # datos de la siguiente apuesta es sí, si no, es no. El agente
                # mandaba "No, ya terminé" antes de la segunda y la perdía.
                siguiente = int(paso.id.split("_")[1]) + 1
                hay_otra = any(k.endswith(f"_{siguiente}") for k in entrada)
                valor = paso.interpretar(paso.opciones[0 if hay_otra else 1])
            elif paso.id in entrada and paso.id.startswith("loteria"):
                valor = _interpretar_loteria(paso, entrada[paso.id])
            elif paso.id in entrada:
                valor = paso.interpretar(entrada[paso.id])
            elif paso.id == "fecha" and paso.opciones:
                # Sin día dicho, es para hoy (la primera opción): es lo que
                # entiende cualquier vendedor y lo que muestra la pantalla.
                valor = paso.interpretar(paso.opciones[0])
            elif paso.id.startswith("jornada"):
                valor = _resolver_jornada(flujo, datos, paso, entrada)
            else:
                valor = None

            if valor is None and paso.id.startswith("jornada"):
                # La jornada existe para no pintar 27 botones en la pantalla.
                # Al agente le sirve más ver las loterías directamente: así
                # empareja "la de Bogotá" o "el Chontico" sin preguntar la
                # franja, que se deduce sola (`_resolver_jornada`).
                return Resultado(None, None, _faltan_loterias(
                    flujo, datos, paso, entrada, confirmados) + _aviso_claves(entrada)
                    + _texto_notas(notas))

            if valor is None:
                opciones = "".join(f"\n- {o}" for o in paso.opciones)
                if paso.id in entrada:
                    estado = (
                        f"El dato `{paso.id}` = \"{entrada[paso.id]}\" no es válido. "
                        f"{paso.ayuda}"
                    )
                else:
                    estado = f"Falta el dato `{paso.id}`."
                return Resultado(None, None, (
                    f"{estado}\n"
                    f"Para {producto} se necesita en total: "
                    f"{_DATOS_DEL_PRODUCTO.get(producto, '-')}. Pide en UNA sola "
                    f"frase todo lo que aún no te haya dicho, no solo este dato.\n"
                    f"Lo que pregunta la pantalla en este punto (referencia): "
                    f"{paso.pregunta}"
                    + (f"\nOpciones válidas:{opciones}" if opciones else "")
                    + f"\nDatos ya confirmados (reenvíalos tal cual en la próxima "
                    f"llamada): {_confirmados(confirmados)}"
                    + _aviso_claves(entrada)
                    + _texto_notas(notas)
                ))

            datos[paso.id] = valor
            confirmados[paso.id] = _etiqueta_de(paso, valor)
            nota = _nota_interpretacion(paso, entrada.get(paso.id), confirmados[paso.id])
            if nota:
                notas.append(nota)
    except FlujoNoDisponible as e:
        return Resultado(None, None, f"No se puede armar en este momento: {e}")

    logger.error("preparar_compra(%s) superó el tope de pasos", producto)
    return Resultado(None, None, "La compra tiene demasiadas apuestas para armarla desde el chat.")
