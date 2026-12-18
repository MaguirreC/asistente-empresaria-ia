"""Configuración del servicio, leída desde variables de entorno (.env)."""
from dotenv import load_dotenv
from pydantic_settings import BaseSettings, SettingsConfigDict

# Vuelca el .env al entorno del proceso. Además de nuestra configuración, esto
# permite que el SDK de AWS encuentre ahí las credenciales durante el desarrollo.
load_dotenv()


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    # AWS / Bedrock
    aws_region: str = "us-east-1"
    bedrock_model_id: str = "anthropic.claude-haiku-4-5"

    # Backend de ventas que consultan las herramientas
    backend_base_url: str = (
        "https://pda1g4win0.execute-api.us-east-1.amazonaws.com/pro/api/v1/ventas-facilisimo"
    )
    # Código de producto del chance tradicional, requerido por /chance/loterias
    chance_code_producto: str = "2033"

    # Sitio público de resultados. Domino aparte del backend de ventas: trae los
    # acumulados de Baloto/Revancha y de las modalidades de chance (millonario,
    # doble play local y regional) en una sola llamada, sin autenticación.
    resultados_acumulados_url: str = "https://resultados.facilisimo.co/acumulados/"

    # Mismo sitio: los números ganadores de todos los sorteos de una fecha.
    # Se consulta como ?fecha=dd-mm-yyyy
    resultados_sorteos_url: str = "https://resultados.facilisimo.co/resultados/"
    # Números ganadores del último año, de todas las loterías (app/tools/
    # historico.py). Pide `fecha` aunque la ignora: siempre trae el último año.
    # Como las otras dos, solo acepta IPs permitidas: en producción va por el
    # proxy del backend de ventas (`.../ventas-facilisimo/resultados/historico`).
    resultados_historico_url: str = "https://resultados.facilisimo.co/historicoResultados/"
    # Tabla DynamoDB con ese histórico (clave `loteria`), que llena cada día a
    # las 3 a. m. `scripts/actualizar_historico.py`. Vacía = archivo local
    # `.historico_resultados.json` o, si no existe, el endpoint directo.
    historico_tabla: str = ""

    # Servicio
    cors_origins: str = "https://www.facilisimo.co,https://administrativo.facilisimo.co"  # separados por coma
    max_tokens: int = 2048

    # Calcular los embeddings al arrancar, antes de atender tráfico, para que
    # el primer usuario no pague esa espera (~6 s con 24 documentos). En
    # producción va encendido. `run_dev.py` lo apaga: con recarga automática se
    # reinicia en cada archivo guardado y esperar en cada una es insufrible.
    precalentar_embeddings: bool = True

    # --- Base de conocimiento ---------------------------------------------
    # Bucket de S3 con los .md de app/knowledge/, para que el área comercial
    # pueda editarlos desde el panel administrativo sin reconstruir ni
    # redesplegar la imagen (el panel es una fase futura; esto solo prepara
    # la lectura). Vacío por defecto: sin bucket configurado, se sigue
    # leyendo del disco local — el comportamiento de siempre, y también el
    # respaldo si S3 falla (ver app/knowledge_loader.py).
    knowledge_s3_bucket: str = ""
    knowledge_s3_prefix: str = "knowledge/"

    # --- Analítica -------------------------------------------------------
    # Registro de qué preguntan los usuarios, para saber qué le falta a la
    # base de conocimiento. Las preguntas se enmascaran antes de guardarse
    # (ver app/analitica.py) y los registros expiran solos.
    analitica_activa: bool = True
    analitica_tabla: str = "asistente-ia-consultas"
    analitica_dias_retencion: int = 90

    # Clave que exige `/analitica/resumen`, que expone las preguntas de los
    # usuarios y por eso NO puede quedar abierto. Sin valor configurado, el
    # endpoint responde 503: es preferible que el panel no funcione a que los
    # datos queden públicos por un descuido de configuración.
    admin_api_key: str = ""

    # Clave del conector de WhatsApp (BuilderBot, carpeta `whatsapp/`), en la
    # cabecera `X-Conector-Key` de `POST /v2/whatsapp/mensaje`. Ese endpoint
    # recibe el teléfono y continúa su conversación (`wa:<teléfono>`): sin
    # clave, cualquiera podría leer la de otro número. Vacía = endpoint
    # deshabilitado (503), igual que el panel con `admin_api_key`.
    whatsapp_conector_key: str = ""

    # Tope de mensajes por conversación, para frenar el uso como chat personal.
    # Se puede apagar puntualmente con LIMITE_MENSAJES_ACTIVO=false en el .env
    # para depurar una conversación larga, pero en producción va encendido.
    #
    # El tope cuenta respuestas del MODELO (`request.usos_modelo`), no mensajes
    # del historial: el menú, el router y el flujo guiado de compra no tocan
    # este tope porque no cuestan tokens. Ver `session_limit.py`.
    limite_mensajes_activo: bool = True
    limite_mensajes_max: int = 30

    # --- Agente conversacional (/v2/chat, en desarrollo) -----------------
    # Apagado por defecto: en producción `/v2/chat` responde 404 y `/chat`
    # sigue igual. Se enciende solo en local y en el servicio de pruebas
    # (`asistente-ia-agente`). Ver app/agente/__init__.py.
    agente_activo: bool = False
    # Dos modelos: el rápido atiende por defecto y el avanzado entra cuando
    # la conversación lo pide (venta, reclamo, frustración...). Ver
    # app/agente/modelos.py.
    #
    # Haiku 5.5 y Sonnet 5.5 (desde el 30 nov 2026). Van por su perfil de
    # inferencia `us.` y el endpoint clásico de Bedrock: por Mantle dan 404
    # (`nucleo._cliente`). Comparados con Haiku 4.5 + Sonnet 5 en 16 turnos
    # reales: misma calidad, más rápido (3,8 s vs 5,4 s) y ~40 % más barato.
    # Esfuerzo vacío = no se manda el parámetro (el modelo usa el suyo).
    agente_modelo_rapido: str = "us.anthropic.claude-haiku-5-5"
    agente_modelo_avanzado: str = "us.anthropic.claude-sonnet-5-5"
    agente_esfuerzo_rapido: str = ""
    agente_esfuerzo_avanzado: str = "medium"
    # Una vez que la conversación pasa al avanzado, se queda ahí estos
    # turnos: saltar de modelo en cada mensaje cambia el tono y pierde caché.
    agente_turnos_avanzado: int = 6
    # Tabla DynamoDB de conversaciones (clave `id`, TTL en `ttl`). Vacía =
    # memoria del proceso, que solo sirve en local con una instancia.
    agente_tabla_conversaciones: str = ""
    agente_horas_retencion: int = 24
    # Tope de gasto por conversación, en USD. Reemplaza a `usos_modelo`: ya
    # no lo cuenta el front, lo lleva el servidor.
    agente_costo_max_usd: float = 0.50
    # La analítica del agente va apagada por defecto para no mezclar sus
    # consultas con las de producción. En el servicio de pruebas se enciende
    # apuntando ANALITICA_TABLA a una tabla propia.
    agente_analitica: bool = False
    # Notas de voz del agente (`POST /v2/chat/voz`, app/agente/voz.py), con
    # Amazon Transcribe Streaming. No hay español de Colombia: es-US es el
    # más cercano. El vocabulario personalizado (nombres de loterías y
    # juegos) lo crea `scripts/vocabulario_voz.py`; sin él "chontico" sale
    # "chico" o "Cantico". Si no existe en la cuenta o región, se
    # transcribe sin él (voz.py). Vacío = no usarlo.
    agente_voz_idioma: str = "es-US"
    agente_voz_vocabulario: str = "facibot-loterias-es-us"
    agente_voz_max_segundos: int = 60
    # Respuesta en audio (Amazon Polly, motor neural) a quien habló por nota
    # de voz: evento `audio` en `/v2/chat/voz` (`app/agente/habla.py`).
    # Voces neurales en español: Mia y Andres (es-MX), Lupe y Pedro (es-US).
    agente_voz_respuesta: bool = True
    agente_voz_respuesta_voz: str = "Lupe"  # elegida el 30 nov 2026
    # "generative" suena natural (US$30 por millón de caracteres); "neural"
    # es más barato (US$16) pero sonó robótico en la prueba del 30 nov 2026.
    agente_voz_respuesta_motor: str = "generative"

    @property
    def cors_origins_list(self) -> list[str]:
        return [o.strip() for o in self.cors_origins.split(",") if o.strip()]


settings = Settings()
