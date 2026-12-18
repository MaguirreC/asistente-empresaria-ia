"""Modelos de entrada/salida de la API."""
from typing import Any, Dict, Literal, List
from pydantic import BaseModel, Field


class Message(BaseModel):
    """Un turno de la conversación."""
    role: Literal["user", "assistant"]
    content: str


class Contexto(BaseModel):
    """En qué módulo/producto de la página está el usuario.

    El front lo manda en cada mensaje mientras el usuario está dentro de un
    módulo de compra (p. ej. Chance), para que el asistente sepa dónde está sin
    que el usuario tenga que decirlo ("aquí", "esta página").
    """
    modulo: str  # "chance", "baloto", "recarga"... ver CONTRATO_FRONT.md


class EstadoFlujo(BaseModel):
    """Dónde va el flujo guiado de compra.

    Lo emite el backend en cada turno y el front lo devuelve tal cual en el
    siguiente, igual que hace con `messages`. **No se guarda en el servidor**:
    así el servicio sigue sin estado y da igual qué instancia atienda cada
    turno — sin sesiones pegajosas ni Redis.

    El front no tiene que interpretarlo ni construirlo: solo reenviarlo.
    """
    producto: str  # "chance"
    datos: Dict[str, Any] = Field(default_factory=dict)


class ChatRequest(BaseModel):
    """Cuerpo de la petición al endpoint /chat.

    El front envía el historial completo de la conversación.
    """
    messages: List[Message] = Field(..., min_length=1)

    # Cuando el usuario pulsa un botón, el front manda aquí la acción. Al venir
    # de un botón la intención es exacta, así que se resuelve en código y no
    # cuesta tokens.
    action: str | None = None

    # En qué módulo de compra está el usuario, si está en alguno.
    contexto: Contexto | None = None

    # Estado del flujo guiado, tal como lo devolvió el backend en el turno
    # anterior. Se manda mientras el flujo esté en curso; cuando el backend
    # deja de devolverlo, el flujo terminó y el front no vuelve a mandarlo.
    flujo: EstadoFlujo | None = None

    # Si el usuario ya inició sesión en la página. El front lo sabe; este
    # servicio NO recibe el token ni consulta datos privados (saldo, historial):
    # solo cambia qué opciones ofrece y a dónde enruta.
    #
    # Va aquí y no dentro de `contexto` a propósito: `contexto` solo se manda
    # cuando el usuario está dentro de un módulo de compra, y el estado de
    # sesión hace falta siempre.
    #
    # Por defecto False: si el front no lo manda, se trata como anónimo, que es
    # lo seguro (se le ofrece registrarse e iniciar sesión, no datos suyos).
    autenticado: bool = False

    # Cuántas respuestas de ESTA conversación ya invocaron al modelo. El
    # backend no guarda estado entre peticiones (el historial viaja completo
    # cada vez), así que no puede mirar `messages` y saber cuáles de esos
    # turnos costaron tokens y cuáles salieron gratis del router o de un
    # flujo guiado — un texto se ve igual venga de donde venga. Por eso el
    # front lo trae de vuelta, igual que ya hace con `flujo`: suma 1 cada vez
    # que recibe el evento `usage` (que solo llega cuando de verdad se usó el
    # modelo) y manda el total acá. El límite de mensajes (`session_limit.py`)
    # se mide sobre esto, no sobre `len(messages)` — así una compra guiada de
    # varios pasos no cuenta como si fueran preguntas al modelo.
    usos_modelo: int = 0

    # Identificador anónimo de sesión/dispositivo, generado por el front (un
    # UUID guardado en localStorage, sin ningún dato personal). Sirve solo
    # para medir cuántas personas distintas usan el asistente (analítica),
    # separando anónimos de autenticados con `autenticado`. Es opcional: si
    # no llega, esa consulta simplemente no cuenta para ese conteo.
    sesion_id: str | None = None


class ChatAgenteRequest(BaseModel):
    """Cuerpo de `POST /v2/chat` (agente, en desarrollo).

    A diferencia de `/chat`, el historial NO viaja: lo guarda el servidor.
    El front manda solo el mensaje nuevo y el `conversacion_id` que recibió
    en el primer turno (evento `conversacion`).
    """
    mensaje: str = Field(..., min_length=1, max_length=2000)

    # Solo ids de la web. Sin este patrón, alguien podría mandar el id de una
    # conversación de otro canal (p. ej. `wa:<teléfono>`) y continuarla. Los
    # ids web son 128 bits al azar: adivinar uno ajeno no es factible.
    conversacion_id: str | None = Field(default=None, pattern=r"^web:[0-9a-f]{32}$")

    contexto: Contexto | None = None
    autenticado: bool = False
    sesion_id: str | None = None


class ChatVozRequest(BaseModel):
    """Cuerpo de `POST /v2/chat/voz`: una nota de voz en vez de texto.

    El audio va en base64 dentro del JSON (y no como multipart) para que la
    petición sea igual a la de `/v2/chat`. WAV PCM de 16 bits, mono, de 8 a
    48 kHz y hasta `AGENTE_VOZ_MAX_SEGUNDOS` (60 s a 48 kHz son ~7,7 MB en
    base64). Ver app/agente/voz.py.
    """
    audio_base64: str = Field(..., min_length=1, max_length=8_000_000)
    formato: Literal["wav"] = "wav"
    conversacion_id: str | None = Field(default=None, pattern=r"^web:[0-9a-f]{32}$")
    contexto: Contexto | None = None
    autenticado: bool = False
    sesion_id: str | None = None


class WhatsappMensajeRequest(BaseModel):
    """Cuerpo de `POST /v2/whatsapp/mensaje`: lo manda el conector de
    WhatsApp (BuilderBot, carpeta `whatsapp/`), nunca el navegador.

    La conversación es `wa:<telefono>`: WhatsApp no manda historial, así que
    el número es la llave. Por eso el endpoint exige `X-Conector-Key`.
    Llega texto (`mensaje`) o una nota de voz (`audio_base64`), no ambos.
    Las notas de WhatsApp son Ogg/Opus.
    """
    telefono: str = Field(..., pattern=r"^\d{8,15}$")
    mensaje: str | None = Field(default=None, min_length=1, max_length=2000)
    audio_base64: str | None = Field(default=None, min_length=1, max_length=8_000_000)
    formato: Literal["ogg", "wav"] = "ogg"


class OpcionMenu(BaseModel):
    """Una opción rápida del menú inicial.

    El front puede pintarla como botón. Si el usuario prefiere escribir, basta
    con que mande el `numero` como texto: el router lo resuelve igual.
    """
    numero: int
    etiqueta: str
    accion: str


class BienvenidaResponse(BaseModel):
    """Saludo y opciones rápidas que el widget muestra al abrirse.

    No cuesta tokens: sale del código, no del modelo.
    """
    mensaje: str
    opciones: List[OpcionMenu]

    # Aviso corto de tratamiento de datos (Ley 1581 de 2012), con el enlace a
    # la política completa. Va aparte de `mensaje` a propósito: si se pegara
    # al texto del saludo, el front lo agregaría al historial como si el
    # usuario lo hubiera visto en el chat, y el router compara ese texto
    # contra `menu_texto()` para saber si "1" significa una opción del menú
    # (ver `es_menu` en app/router.py) — un carácter de diferencia rompería
    # esa comparación. Al ir en un campo separado, el front lo puede mostrar
    # como aviso fijo (banner, pie del widget) sin tocar el historial.
    aviso_tratamiento_datos: str


class DocumentoResumen(BaseModel):
    """Un documento de la base de conocimiento, como aparece en el listado
    del panel administrativo — sin el contenido, para que listar sea liviano."""
    nombre: str
    bytes: int


class DocumentoConocimiento(BaseModel):
    """Un documento completo, para verlo o editarlo en el panel."""
    nombre: str
    contenido: str


class GuardarDocumentoRequest(BaseModel):
    """Cuerpo del PUT que crea o actualiza un documento."""
    contenido: str


class HealthResponse(BaseModel):
    status: str
    model: str
