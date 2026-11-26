"""Crea o actualiza el vocabulario personalizado de Amazon Transcribe para las
notas de voz del agente (app/agente/voz.py).

Sin vocabulario, Transcribe no conoce los nombres propios del negocio: en una
prueba real "chontico" salió como "chico", "Cantico" y "Chontico Díaz".

    .venv\\Scripts\\python scripts/vocabulario_voz.py           # crea o actualiza
    .venv\\Scripts\\python scripts/vocabulario_voz.py --estado  # solo consulta

Después, poner el nombre en `AGENTE_VOZ_VOCABULARIO` (por defecto
"facibot-loterias-es-us"). Reglas de Transcribe para frases: varias palabras
van unidas con guion ("Chontico-Día") y no se permiten dígitos (por eso no
están "Pick 3" ni "Paisa 3"). Crear o actualizar tarda uno o dos minutos.
"""
import sys
import time

import boto3

NOMBRE = "facibot-loterias-es-us"
IDIOMA = "es-US"
REGION = "us-east-1"

# Nombres del listado real de loterías del chance (/chance/loterias, códigos
# 2033 y 2072) y de los productos. Si aparece una lotería nueva, agregarla.
FRASES = [
    # Loterías y sorteos diarios
    "Chontico", "Chontico-Día", "Chontico-Noche", "Súper-Chontico",
    "Dorado", "Dorado-Mañana", "Dorado-Tarde", "Dorado-Noche",
    "Sinuano", "Sinuano-Día", "Sinuano-Noche",
    "Paisita", "Paisita-Día", "Paisita-Noche",
    "Antioqueñita", "Antioqueñita-Día", "Antioqueñita-Tarde",
    "Cafetero", "Cafetero-Día", "Cafetero-Noche", "Cafeterito",
    "Culona", "Caribeña", "La-Caribeña", "Fantástica", "La-Fantástica",
    "Samán", "Samán-de-la-Suerte", "Pijao", "Pijao-de-Oro", "Cruz-Roja",
    "Extra-de-Colombia",
    # Productos
    "Astro", "Astro-Sol", "Astro-Luna", "Baloto", "MiLoto", "Superbalota",
    "Revancha", "Súper-Chance", "Chance-Millonario", "Doble-Play",
    "Betplay", "Facilísimo",
    # Modalidades del chance
    "Pata", "Uña", "Combinado", "Directo",
]


def main() -> None:
    cliente = boto3.client("transcribe", region_name=REGION)
    if "--estado" not in sys.argv:
        try:
            cliente.get_vocabulary(VocabularyName=NOMBRE)
            cliente.update_vocabulary(VocabularyName=NOMBRE, LanguageCode=IDIOMA, Phrases=FRASES)
            print(f"Actualizando {NOMBRE}…")
        except (cliente.exceptions.NotFoundException, cliente.exceptions.BadRequestException) as e:
            # Transcribe responde BadRequest ("couldn't be found") si no existe.
            if "found" not in str(e):
                raise
            cliente.create_vocabulary(VocabularyName=NOMBRE, LanguageCode=IDIOMA, Phrases=FRASES)
            print(f"Creando {NOMBRE}…")
    while True:
        v = cliente.get_vocabulary(VocabularyName=NOMBRE)
        estado = v["VocabularyState"]
        print("Estado:", estado, v.get("FailureReason", ""))
        if estado != "PENDING" or "--estado" in sys.argv:
            break
        time.sleep(10)


if __name__ == "__main__":
    main()
