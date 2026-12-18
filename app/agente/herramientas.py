"""Herramientas del agente.

Las de datos (loterías, resultados, acumulados) son las mismas de
`app/tools/`, sin cambios. Se agregan dos propias del agente:

- `ir_a_pantalla`: reemplaza los patrones de `router.destino_navegacion`. El
  modelo decide cuándo ofrecer el botón; el código valida el destino y aplica
  las mismas reglas de sesión que el bot actual.
- `pedir_asesor_avanzado`: solo la ve el modelo rápido. Si la llama, el turno
  se repite con el avanzado (ver `nucleo.py`).

Los identificadores de pantalla son los de CONTRATO_FRONT.md § 5: el front ya
sabe pintarlos. Se copian aquí en vez de importar `router.py` para que el
agente no dependa del router, que se va a retirar.
"""
from app.agente.compras import NOMBRE_PREPARAR_COMPRA, PREPARAR_COMPRA
from app.agente.pago import IR_A_PAGAR, NOMBRE_IR_A_PAGAR
from app.agente.premios_astro import CALCULAR_PREMIO_ASTRO, NOMBRE_CALCULAR_PREMIO_ASTRO
from app.agente.premios_chance import CALCULAR_PREMIO_CHANCE, NOMBRE_CALCULAR_PREMIO_CHANCE
from app.tools import TOOL_DEFINITIONS, etiqueta_progreso as _etiqueta_base

PANTALLAS: dict[str, str] = {
    "registro": "Crear mi cuenta",
    "ingreso": "Iniciar sesión",
    "pqrs": "Ir a radicar mi PQRS",
    "saldo": "Ir a mi saldo",
    "resultados": "Ver resultados",
    "historial": "Ver mi historial de compras",
    "perfil": "Ir a mi perfil",
    "chance": "Ir a jugar Chance",
    "astro": "Ir a jugar Astro",
    "baloto": "Ir a jugar Baloto",
    "miloto": "Ir a jugar MiLoto",
    "loteria": "Ir a comprar Lotería",
    "chance_millonario": "Ir a Chance Millonario",
    "doble_play": "Ir a Doble Play",
    "betplay": "Ir a recargar mi cuenta de Betplay",
    "recarga": "Ir a recargas",
    "paquete": "Ir a paquetes",
    "recaudo": "Ir a pagar servicios",
}
# Sin pantalla propia: el saldo se recarga desde "perfil" (igual que el router).
_MODULO_REAL = {"saldo": "perfil"}
_REQUIEREN_SESION = {"saldo", "historial", "perfil"}

IR_A_PANTALLA = {
    "name": "ir_a_pantalla",
    "description": (
        "Muestra al usuario un botón que lo lleva a una pantalla de la web de "
        "Facilísimo. Úsala cuando ir ahí le sirva para lo que quiere hacer: "
        "comprar o jugar un producto, ver su saldo o historial, radicar una "
        "PQRS, registrarse o iniciar sesión. No la uses para la pantalla en la "
        "que ya está. Menciona UNA sola vez en tu respuesta que abajo tiene "
        "el botón (no lo anuncies antes y lo repitas después)."
    ),
    "input_schema": {
        "type": "object",
        "properties": {
            "destino": {"type": "string", "enum": sorted(PANTALLAS)},
        },
        "required": ["destino"],
    },
}

PEDIR_AVANZADO = {
    "name": "pedir_asesor_avanzado",
    "description": (
        "Pasa esta conversación a un asesor con más capacidad. Llámala SIN "
        "escribir respuesta cuando la persona quiera que le recomiendes qué "
        "jugar, esté decidiendo una compra, tenga un reclamo o un problema "
        "con una transacción, esté molesta, muestre señales de juego "
        "problemático, o la conversación se haya vuelto confusa. Para "
        "preguntas directas (un resultado, un horario, cómo funciona algo) "
        "responde tú."
    ),
    "input_schema": {
        "type": "object",
        "properties": {"motivo": {"type": "string"}},
        "required": ["motivo"],
    },
}

HORARIO_ASTRO = {
    "name": "horario_astro",
    "description": (
        "Dice la hora actual en Colombia y, para HOY, si Astro Sol y Astro Luna "
        "siguen abiertos y a qué hora cierra la venta de cada uno. Úsala "
        "siempre que pregunten por el horario de Astro, si todavía alcanzan a "
        "jugarlo o cuál sorteo queda. `loterias_del_dia` no trae Astro."
    ),
    "input_schema": {"type": "object", "properties": {}},
}

HISTORICO_LOTERIA = {
    "name": "historico_loteria",
    "description": (
        "Números ganadores del último año, de todas las loterías y sorteos "
        "diarios. Dos usos:\n"
        "- accion='recomendar': cuando la persona pida que le recomiendes un "
        "número, cuál cae más o qué jugar en una lotería o un día ('¿qué "
        "número me recomiendas para Boyacá?', '¿cuál es el que más cae en el "
        "Chontico Noche?', 'recomiéndame uno para hoy'). Con `loteria` "
        "analiza esa; sin ella, las principales que juegan el `dia` (por "
        "defecto hoy). Si pide un número de 2 o 3 cifras ('a 3 cifras', "
        "'para el directo de 3', 'una pata'), pasa `cifras`. Hay tres "
        "análisis (`enfoque`): 'frecuentes' (por defecto: la cifra que más "
        "sale en cada posición en el año), 'recientes' (lo mismo en los "
        "últimos sorteos) y 'repetidos' (los números que más se repitieron, "
        "con cuántas veces y cuándo). Si ya le mostraste uno y pide otro, más "
        "análisis, 'otro número' o 've los históricos', usa un enfoque "
        "distinto: nunca le repitas el mismo análisis.\n"
        "- accion='buscar_numero': si un número ya cayó en el último año, "
        "cuándo y en cuál lotería ('¿el 1238 ha caído?', '¿ese número cayó "
        "hace un año?'). `loteria` es opcional.\n"
        "El sistema le muestra a la persona el resultado con todas las "
        "cifras. Tú no repites números, conteos ni fechas: solo una frase "
        "corta de cierre. Para el número ganador de un sorteo concreto usa "
        "`resultados_loteria`, no esta."
    ),
    "input_schema": {
        "type": "object",
        "properties": {
            "accion": {"type": "string", "enum": ["recomendar", "buscar_numero"]},
            "loteria": {"type": "string", "description": "Como la nombró la persona."},
            "dia": {"type": "string", "description": "'hoy', 'mañana', 'el sábado'… Solo para recomendar sin lotería."},
            "numero": {"type": "string", "description": "Para buscar_numero: de 2 a 4 cifras."},
            "cifras": {"type": "integer", "enum": [2, 3, 4], "description": "Para recomendar: largo del número que pidió. Sin él, el de la lotería (4)."},
            "enfoque": {"type": "string", "enum": ["frecuentes", "recientes", "repetidos"], "description": "Para recomendar: qué análisis mostrar."},
        },
        "required": ["accion"],
    },
}

NOMBRE_PEDIR_AVANZADO = PEDIR_AVANZADO["name"]
NOMBRE_HISTORICO = HISTORICO_LOTERIA["name"]
NOMBRE_HORARIO_ASTRO = HORARIO_ASTRO["name"]


def _hora(t) -> str:
    return t.strftime("%I:%M %p").lstrip("0").replace("AM", "a. m.").replace("PM", "p. m.")


def horario_astro() -> str:
    """Estado de Astro hoy, con las mismas reglas que la receta
    (`app/flujos/astro.py`): el modelo no calcula horas (regla 1)."""
    from datetime import datetime

    from app.flujos import astro
    from app.tools.loterias import BOGOTA

    ahora = datetime.now(BOGOTA)
    dias = ("lunes", "martes", "miércoles", "jueves", "viernes", "sábado", "domingo")
    lineas = [f"Ahora: {dias[ahora.weekday()]} {ahora:%d/%m/%Y}, {_hora(ahora.time())} (Colombia)."]
    if astro._domingo(ahora):
        lineas.append("Astro Sol: no juega hoy (domingos y festivos).")
    else:
        estado = "ABIERTO" if astro._sol_disponible(ahora) else "YA CERRÓ"
        lineas.append(f"Astro Sol: {estado}. La venta cierra a las {_hora(astro._CIERRE_SOL)}")
    cierre_luna = astro._cierre_luna(ahora)
    estado = "ABIERTO" if astro._luna_disponible(ahora) else "YA CERRÓ"
    lineas.append(f"Astro Luna: {estado}. La venta cierra a las {_hora(cierre_luna)}")
    lineas.append(
        "Nota: los festivos entre semana no están en el calendario del sistema; "
        "si hoy es festivo, Astro Sol podría no jugar."
    )
    return "\n".join(lineas)
NOMBRE_IR_A_PANTALLA = IR_A_PANTALLA["name"]


def definiciones(avanzado: bool) -> list[dict]:
    """La lista tiene que ser estable por modelo: forma parte del prefijo
    cacheado."""
    base = [*TOOL_DEFINITIONS, HORARIO_ASTRO, CALCULAR_PREMIO_CHANCE, CALCULAR_PREMIO_ASTRO,
            HISTORICO_LOTERIA, IR_A_PANTALLA, PREPARAR_COMPRA, IR_A_PAGAR]
    return base if avanzado else [*base, PEDIR_AVANZADO]


def etiqueta_progreso(nombre: str) -> str | None:
    """Frase de espera. Las herramientas propias no la necesitan: son
    instantáneas."""
    if nombre in (NOMBRE_IR_A_PANTALLA, NOMBRE_PEDIR_AVANZADO, NOMBRE_HORARIO_ASTRO,
                  NOMBRE_CALCULAR_PREMIO_ASTRO, NOMBRE_IR_A_PAGAR):
        return None
    if nombre == NOMBRE_CALCULAR_PREMIO_CHANCE:
        return "Calculando el premio…"
    if nombre == NOMBRE_HISTORICO:
        return "Revisando los resultados del último año…"
    if nombre == NOMBRE_PREPARAR_COMPRA:
        return "Revisando tu apuesta…"
    return _etiqueta_base(nombre)


def resolver_pantalla(
    destino: str, autenticado: bool, modulo_actual: str | None
) -> tuple[dict | None, str]:
    """(evento de navegación o None, texto para el modelo).

    Mismas reglas que el bot actual: a un anónimo que pide algo suyo se lo
    lleva a iniciar sesión; a quien ya entró no se le ofrece crear cuenta;
    nunca se ofrece la pantalla en la que ya está. (Que para comprar haga
    falta sesión lo maneja el prompt: la pantalla del producto sí se puede
    ver sin entrar.)
    """
    if destino not in PANTALLAS:
        return None, f"'{destino}' no es una pantalla válida."
    if autenticado and destino == "registro":
        return None, "El usuario ya tiene sesión iniciada: no hace falta registrarse."
    if not autenticado and destino in _REQUIEREN_SESION:
        nav = {"modulo": "ingreso", "etiqueta": PANTALLAS["ingreso"]}
        return nav, (
            "El usuario no ha iniciado sesión, así que se le mostró el botón de "
            "'Iniciar sesión' en lugar de esa pantalla. Explícale que primero "
            "debe entrar (o registrarse si no tiene cuenta)."
        )
    modulo = _MODULO_REAL.get(destino, destino)
    if modulo == modulo_actual:
        return None, "El usuario ya está en esa pantalla."
    return (
        {"modulo": modulo, "etiqueta": PANTALLAS[destino]},
        f"Se le mostró el botón '{PANTALLAS[destino]}'.",
    )
