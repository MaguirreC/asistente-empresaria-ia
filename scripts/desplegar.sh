#!/usr/bin/env bash
# Despliega el asistente en producción: build -> ECR -> ECS -> verificación.
#
# Uso (desde Git Bash, en la raíz del repo o en cualquier carpeta):
#   scripts/desplegar.sh                    despliega el árbol de trabajo actual
#   scripts/desplegar.sh --si               igual, sin pedir confirmación
#   scripts/desplegar.sh --estado           solo muestra qué está corriendo (no cambia nada)
#   scripts/desplegar.sh --rollback TAG     vuelve a una imagen anterior (p. ej. previo-20261005-1013)
#   scripts/desplegar.sh --conocimiento A.md [B.md ...]
#                                           sube esos documentos de app/knowledge/ a S3
#
# Cada despliegue guarda la imagen que estaba en producción con un tag
# `previo-AAAAMMDD-HHMM` antes de reemplazarla: es lo que se le pasa a
# --rollback si la versión nueva sale mal.
#
# OJO: producción lee la base de conocimiento de S3, no de la imagen. Un
# cambio en app/knowledge/ NO llega con el despliegue: hay que subirlo con
# --conocimiento (y después desplegar o reiniciar, porque se lee al arrancar).
set -euo pipefail

# Git Bash en Windows reescribe los argumentos que empiezan con "/" como rutas
# de Windows; sin esto, comandos de la CLI de AWS fallan con errores raros.
export MSYS_NO_PATHCONV=1
export AWS_PAGER=""

CUENTA="440744233233"
REGION="us-east-1"
REPO="facilisimo/asistente-ia"
REGISTRO="$CUENTA.dkr.ecr.$REGION.amazonaws.com"
IMAGEN="$REGISTRO/$REPO"
CLUSTER="default"
SERVICIO="asistente-ia"
URL="https://as-eb4b47ff567b437e9e2508de6254bf9f.ecs.us-east-1.on.aws"
BUCKET="asistente-ia-conocimiento"
PREFIJO="knowledge/"

# --- utilidades -------------------------------------------------------------

paso()  { printf '\n\033[1;34m==> %s\033[0m\n' "$*"; }
ok()    { printf '\033[32m    ✔ %s\033[0m\n' "$*"; }
aviso() { printf '\033[33m    ⚠ %s\033[0m\n' "$*"; }
falla() { printf '\n\033[1;31m✘ %s\033[0m\n' "$*" >&2; exit 1; }

confirmar() {
    [[ "${SIN_PREGUNTAR:-0}" == 1 ]] && return 0
    local respuesta
    read -r -p "    $1 Escribe 'si' para continuar: " respuesta
    [[ "$respuesta" == "si" ]] || falla "Cancelado."
}

aws_() { aws --region "$REGION" "$@"; }

# Ruta local tal como la entiende aws.exe. Con MSYS_NO_PATHCONV=1, Git Bash ya
# no traduce "/tmp/x" a "C:\Users\...\Temp\x", y aws.exe lo toma como C:\tmp\x:
# descargaba a otra carpeta y los diffs contra S3 salían contra un archivo
# vacío. Fuera de Windows (sin cygpath) la ruta ya sirve tal cual.
ruta_aws() { if command -v cygpath >/dev/null; then cygpath -w "$1"; else printf '%s' "$1"; fi; }

digest_de_tag() {
    aws_ ecr describe-images --repository-name "$REPO" --image-ids "imageTag=$1" \
        --query "imageDetails[0].imageDigest" --output text 2>/dev/null || true
}

# Pone un tag nuevo a una imagen que ya está en ECR, sin bajarla ni subirla.
retaguear() {
    local origen_digest="$1" tag_nuevo="$2" manifiesto tipo salida
    manifiesto=$(aws_ ecr batch-get-image --repository-name "$REPO" \
        --image-ids "imageDigest=$origen_digest" --query "images[0].imageManifest" --output text)
    tipo=$(aws_ ecr batch-get-image --repository-name "$REPO" \
        --image-ids "imageDigest=$origen_digest" --query "images[0].imageManifestMediaType" --output text)
    if ! salida=$(aws_ ecr put-image --repository-name "$REPO" --image-tag "$tag_nuevo" \
            --image-manifest "$manifiesto" --image-manifest-media-type "$tipo" 2>&1); then
        # Ya tenía ese tag apuntando a la misma imagen: no es un error.
        [[ "$salida" == *ImageAlreadyExistsException* ]] || falla "No se pudo poner el tag $tag_nuevo: $salida"
    fi
}

digests_en_ejecucion() {
    local tareas
    tareas=$(aws_ ecs list-tasks --cluster "$CLUSTER" --service-name "$SERVICIO" \
        --desired-status RUNNING --query "taskArns" --output text)
    [[ -z "$tareas" || "$tareas" == "None" ]] && return 0
    # shellcheck disable=SC2086  # varias tareas separadas por espacio, a propósito
    aws_ ecs describe-tasks --cluster "$CLUSTER" --tasks $tareas \
        --query "tasks[].containers[].imageDigest" --output text | tr '\t' '\n' | sort -u
}

verificar_salud() {
    local intento codigo cuerpo
    for intento in 1 2 3 4 5 6; do
        cuerpo=$(curl -s -m 10 -w '\n%{http_code}' "$URL/health" || true)
        codigo="${cuerpo##*$'\n'}"
        if [[ "$codigo" == "200" && "$cuerpo" == *'"status":"ok"'* ]]; then
            ok "/health responde: ${cuerpo%$'\n'*}"
            return 0
        fi
        aviso "/health todavía no responde bien (intento $intento, HTTP $codigo); reintento en 10 s"
        sleep 10
    done
    return 1
}

esperar_y_verificar() {
    local digest_esperado="$1"
    paso "Esperando a que ECS reemplace la tarea (suele tardar 2-5 minutos)"
    if ! aws_ ecs wait services-stable --cluster "$CLUSTER" --services "$SERVICIO"; then
        aviso "El servicio no se estabilizó. Últimos eventos de ECS:"
        aws_ ecs describe-services --cluster "$CLUSTER" --services "$SERVICIO" \
            --query "services[0].events[:6].[createdAt,message]" --output text
        return 1
    fi
    ok "Servicio estable"

    paso "Verificando que corre la imagen nueva"
    local en_ejecucion
    en_ejecucion=$(digests_en_ejecucion)
    if [[ "$en_ejecucion" == "$digest_esperado" ]]; then
        ok "La tarea corre $digest_esperado"
    else
        aviso "La tarea corre otra imagen:"
        aviso "  esperada:  $digest_esperado"
        aviso "  corriendo: ${en_ejecucion:-ninguna}"
        return 1
    fi

    paso "Verificando /health"
    verificar_salud
}

# Documentos de app/knowledge/ cuyo contenido no coincide con el de S3. Solo
# avisa: decidir cuáles subir es del usuario, porque S3 puede tener ediciones
# hechas desde el panel administrativo que el repo no tiene.
conocimiento_distinto() {
    local tmp n
    tmp=$(mktemp -d)
    aws_ s3 sync "s3://$BUCKET/$PREFIJO" "$(ruta_aws "$tmp")" --only-show-errors
    for archivo in app/knowledge/*.md; do
        n=$(basename "$archivo")
        [[ "$n" == _* ]] && continue
        if [[ ! -f "$tmp/$n" ]]; then
            echo "nuevo (no está en S3): $n"
        elif ! diff -q --strip-trailing-cr -B <(sed -e '$a\' "$tmp/$n") <(sed -e '$a\' "$archivo") >/dev/null; then
            echo "distinto de S3: $n"
        fi
    done
    rm -rf "$tmp"
}

# --- modos ------------------------------------------------------------------

modo_conocimiento() {
    cd "$(dirname "$0")/.."
    [[ $# -gt 0 ]] || falla "Uso: $0 --conocimiento archivo.md [otro.md ...]"
    local n local_ tmp
    for n in "$@"; do
        n=$(basename "$n")
        local_="app/knowledge/$n"
        [[ -f "$local_" ]] || falla "No existe $local_"
        [[ "$n" =~ ^[a-z0-9-]+\.md$ ]] || falla "Nombre inválido: $n (solo minúsculas, números y guiones)"
        tmp=$(mktemp)
        if aws_ s3 cp "s3://$BUCKET/$PREFIJO$n" "$(ruta_aws "$tmp")" --only-show-errors 2>/dev/null; then
            if diff -q --strip-trailing-cr -B <(sed -e '$a\' "$tmp") <(sed -e '$a\' "$local_") >/dev/null; then
                ok "$n ya está igual en S3"
                rm -f "$tmp"; continue
            fi
            paso "$n: lo que cambia en producción (- S3 actual, + tu versión)"
            diff --strip-trailing-cr -u "$tmp" "$local_" | tail -n +3 || true
            aviso "Si ves líneas '-' que no quitaste tú, alguien editó este documento desde el panel:"
            aviso "subirlo las borraría. En ese caso cancela y une los cambios primero."
        else
            paso "$n es nuevo (no existe en S3)"
        fi
        rm -f "$tmp"
        confirmar "¿Subir $n a S3 (producción)?"
        aws_ s3 cp "$(ruta_aws "$local_")" "s3://$BUCKET/$PREFIJO$n" --only-show-errors
        ok "$n subido"
    done
    aviso "La base se lee al arrancar: para que se aplique, despliega o reinicia el servicio."
}

modo_estado() {
    paso "Estado actual de producción"
    local latest corriendo
    latest=$(digest_de_tag latest)
    corriendo=$(digests_en_ejecucion)
    echo "    :latest en ECR   $latest"
    echo "    corriendo en ECS ${corriendo:-ninguna tarea}"
    [[ "$latest" == "$corriendo" ]] && ok "Coinciden" || aviso "No coinciden: hay una imagen subida que no se desplegó (o se desplegó otra)"
    echo
    echo "    Imágenes guardadas para rollback (las 5 más recientes):"
    aws_ ecr describe-images --repository-name "$REPO" \
        --query "reverse(sort_by(imageDetails[?imageTags && contains(join(',', imageTags), 'previo-')], &imagePushedAt))[:5].[imageTags[0],imagePushedAt]" \
        --output text | sed 's/^/      /' || true
    echo
    verificar_salud || aviso "/health no responde bien"
}

modo_rollback() {
    local tag="$1" digest
    digest=$(digest_de_tag "$tag")
    [[ -n "$digest" && "$digest" != "None" ]] || falla "No existe la imagen con tag '$tag' en $REPO."
    paso "Rollback a $tag ($digest)"
    confirmar "Esto reemplaza producción por la imagen '$tag'."
    retaguear "$digest" latest
    ok ":latest ahora apunta a $tag"
    aws_ ecs update-service --cluster "$CLUSTER" --service "$SERVICIO" \
        --force-new-deployment --query "service.serviceName" --output text >/dev/null
    ok "Despliegue forzado"
    esperar_y_verificar "$digest" || falla "El rollback no quedó verificado. Revisa los eventos de arriba."
    paso "Rollback completo"
}

modo_desplegar() {
    cd "$(dirname "$0")/.."

    paso "Verificando herramientas y credenciales"
    for comando in aws docker git curl; do
        command -v "$comando" >/dev/null || falla "Falta '$comando' en el PATH."
    done
    docker info >/dev/null 2>&1 || falla "Docker no está corriendo. Abre Docker Desktop y vuelve a intentar."
    local cuenta_actual
    cuenta_actual=$(aws sts get-caller-identity --query Account --output text 2>/dev/null) \
        || falla "Las credenciales de AWS no funcionan (aws sts get-caller-identity falló)."
    [[ "$cuenta_actual" == "$CUENTA" ]] || falla "Estás en la cuenta $cuenta_actual, no en $CUENTA."
    ok "AWS cuenta $CUENTA, Docker corriendo"

    paso "Revisando qué se va a desplegar"
    local commit sufijo=""
    commit=$(git rev-parse --short HEAD)
    echo "    Rama: $(git branch --show-current)   Commit: $commit — $(git log -1 --format=%s)"
    if [[ -n "$(git status --porcelain)" ]]; then
        sufijo="-sucio"
        aviso "Hay cambios sin commit. La imagen se construye con el árbol de trabajo TAL COMO ESTÁ,"
        aviso "así que estos cambios van a producción aunque no estén en git:"
        git status --short | sed 's/^/        /'
    else
        ok "Árbol de trabajo limpio"
    fi
    local distintos
    distintos=$(conocimiento_distinto)
    if [[ -n "$distintos" ]]; then
        aviso "Producción lee la base de conocimiento de S3, NO de la imagen. Estos documentos"
        aviso "locales no coinciden con S3 y este despliegue NO los aplica:"
        echo "$distintos" | sed 's/^/        /'
        aviso "Si deben ir a producción, súbelos antes con: $0 --conocimiento <archivo.md>"
    fi

    local tag
    tag="$(date +%Y%m%d-%H%M)-$commit$sufijo"
    confirmar "Se va a desplegar a PRODUCCIÓN la imagen $tag."

    paso "Login en ECR"
    aws_ ecr get-login-password | docker login --username AWS --password-stdin "$REGISTRO" >/dev/null
    ok "Sesión iniciada en $REGISTRO"

    paso "Construyendo la imagen"
    # --provenance=false: una sola imagen en vez de un índice con atestaciones,
    # para que el digest subido sea el mismo que reporta la tarea de ECS y la
    # verificación del final compare peras con peras.
    docker build --platform linux/amd64 --provenance=false -t "asistente-ia:$tag" .
    ok "Imagen asistente-ia:$tag"

    paso "Guardando la versión actual de producción para poder volver"
    local previo previo_tag=""
    previo=$(digest_de_tag latest)
    if [[ -n "$previo" && "$previo" != "None" ]]; then
        previo_tag="previo-$(date +%Y%m%d-%H%M)"
        retaguear "$previo" "$previo_tag"
        ok "La imagen actual quedó como $previo_tag"
    else
        aviso "No había imagen :latest; no hay a qué volver"
    fi

    paso "Subiendo a ECR"
    docker tag "asistente-ia:$tag" "$IMAGEN:$tag"
    docker tag "asistente-ia:$tag" "$IMAGEN:latest"
    docker push "$IMAGEN:$tag"
    docker push "$IMAGEN:latest"
    local nuevo
    nuevo=$(digest_de_tag "$tag")
    ok "Subida: $tag ($nuevo)"

    paso "Desplegando en ECS ($CLUSTER/$SERVICIO)"
    aws_ ecs update-service --cluster "$CLUSTER" --service "$SERVICIO" \
        --force-new-deployment --query "service.serviceName" --output text >/dev/null
    ok "Despliegue forzado"

    if ! esperar_y_verificar "$nuevo"; then
        printf '\n\033[1;31m✘ El despliegue no quedó verificado.\033[0m\n' >&2
        [[ -n "$previo_tag" ]] && echo "  Para volver a la versión anterior:  scripts/desplegar.sh --rollback $previo_tag" >&2
        exit 1
    fi

    paso "Despliegue completo"
    echo "    Imagen:  $IMAGEN:$tag"
    [[ -n "$previo_tag" ]] && echo "    Si algo sale mal:  scripts/desplegar.sh --rollback $previo_tag"
}

# --- entrada ----------------------------------------------------------------

case "${1:-}" in
    --estado)   modo_estado ;;
    --rollback) [[ -n "${2:-}" ]] || falla "Uso: $0 --rollback TAG   (los tags disponibles salen con --estado)"
                modo_rollback "$2" ;;
    --conocimiento) shift; modo_conocimiento "$@" ;;
    --si)       SIN_PREGUNTAR=1 modo_desplegar ;;
    "")         modo_desplegar ;;
    -h|--help)  sed -n '2,18p' "$0" | sed 's/^# \{0,1\}//' ;;
    *)          falla "Opción desconocida: $1   (usa --help)" ;;
esac
