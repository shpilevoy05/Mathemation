#!/usr/bin/env bash
# Daily PostgreSQL and media backup. Values are parsed from ENV_FILE as data;
# this script never sources the file as shell code.
set -Eeuo pipefail
umask 077

: "${ENV_FILE:=/srv/matemacia/.env.production}"
: "${BACKUP_DIR:=}"
: "${BACKUP_KEEP_DAYS:=}"
: "${BACKUP_REMOTE_KEEP_DAYS:=}"
: "${PRIVATE_MEDIA_DIR:=}"
: "${MEDIA_DIR:=}"
: "${BACKUP_PASSPHRASE_FILE:=}"
: "${BACKUP_REMOTE:=}"
: "${BACKUP_PING_URL:=}"

read_env_value() {
    local key="$1"
    awk -v wanted="$key" '
        /^[[:space:]]*(#|$)/ { next }
        {
            equals = index($0, "=")
            if (!equals) next
            name = substr($0, 1, equals - 1)
            gsub(/^[[:space:]]+|[[:space:]]+$/, "", name)
            if (name != wanted) next
            value = substr($0, equals + 1)
            gsub(/^[[:space:]]+|[[:space:]]+$/, "", value)
            if (length(value) >= 2) {
                first = substr(value, 1, 1)
                last = substr(value, length(value), 1)
                if ((first == "\"" && last == "\"") || (first == "\047" && last == "\047"))
                    value = substr(value, 2, length(value) - 2)
            }
            print value
            exit
        }
    ' "$ENV_FILE"
}

env_default() {
    local current="$1" key="$2" fallback="${3:-}" value
    if [[ -n "$current" ]]; then
        printf '%s' "$current"
        return
    fi
    value="$(read_env_value "$key")"
    printf '%s' "${value:-$fallback}"
}

if [[ ! -r "$ENV_FILE" ]]; then
    echo "Cannot read backup environment file: $ENV_FILE" >&2
    exit 1
fi

POSTGRES_DB="$(env_default "${POSTGRES_DB:-}" POSTGRES_DB)"
POSTGRES_USER="$(env_default "${POSTGRES_USER:-}" POSTGRES_USER)"
POSTGRES_PASSWORD="$(env_default "${POSTGRES_PASSWORD:-}" POSTGRES_PASSWORD)"
POSTGRES_HOST="$(env_default "${POSTGRES_HOST:-}" POSTGRES_HOST)"
POSTGRES_PORT="$(env_default "${POSTGRES_PORT:-}" POSTGRES_PORT 5432)"
POSTGRES_SSLMODE="$(env_default "${POSTGRES_SSLMODE:-}" POSTGRES_SSLMODE require)"
POSTGRES_SSLROOTCERT="$(env_default "${POSTGRES_SSLROOTCERT:-}" POSTGRES_SSLROOTCERT)"
BACKUP_DIR="$(env_default "$BACKUP_DIR" BACKUP_DIR /srv/backups/matemacia)"
BACKUP_KEEP_DAYS="$(env_default "$BACKUP_KEEP_DAYS" BACKUP_KEEP_DAYS 30)"
BACKUP_REMOTE_KEEP_DAYS="$(env_default "$BACKUP_REMOTE_KEEP_DAYS" BACKUP_REMOTE_KEEP_DAYS 90)"
PRIVATE_MEDIA_DIR="$(env_default "$PRIVATE_MEDIA_DIR" PRIVATE_MEDIA_DIR /var/lib/docker/volumes/production_private-media/_data)"
MEDIA_DIR="$(env_default "$MEDIA_DIR" MEDIA_DIR /var/lib/docker/volumes/production_media/_data)"
BACKUP_PASSPHRASE_FILE="$(env_default "$BACKUP_PASSPHRASE_FILE" BACKUP_PASSPHRASE_FILE)"
BACKUP_REMOTE="$(env_default "$BACKUP_REMOTE" BACKUP_REMOTE)"
BACKUP_PING_URL="$(env_default "$BACKUP_PING_URL" BACKUP_PING_URL)"
# Каталог клиентских утилит той же основной версии, что и сервер. Без него
# Ubuntu берёт новейший установленный клиент, а pg_restore 18 не может чисто
# восстановить дамп в PostgreSQL 16 (SET transaction_timeout).
PG_BINDIR="$(env_default "${PG_BINDIR:-}" PG_BINDIR)"
if [[ -n "$PG_BINDIR" ]]; then
    [[ -x "$PG_BINDIR/pg_dump" ]] || { echo "PG_BINDIR has no pg_dump: $PG_BINDIR" >&2; exit 1; }
    export PATH="$PG_BINDIR:$PATH"
fi

failure_seen=0
target=""
on_error() { failure_seen=1; }
on_exit() {
    local status=$?
    if (( status != 0 || failure_seen != 0 )); then
        if [[ -n "$target" && -d "$target" ]]; then
            rm -rf -- "$target" || true
        fi
        if [[ -n "$BACKUP_PING_URL" ]]; then
            curl -fsS -m 10 --retry 3 "${BACKUP_PING_URL%/}/fail" >/dev/null 2>&1 || true
        fi
    fi
}
trap on_error ERR
trap on_exit EXIT

for required in POSTGRES_DB POSTGRES_USER POSTGRES_PASSWORD POSTGRES_HOST; do
    [[ -n "${!required}" ]] || { echo "Missing required backup setting: $required" >&2; exit 1; }
done
[[ "$BACKUP_KEEP_DAYS" =~ ^[0-9]+$ ]] || { echo "BACKUP_KEEP_DAYS must be a non-negative integer" >&2; exit 1; }
[[ "$BACKUP_REMOTE_KEEP_DAYS" =~ ^[0-9]+$ ]] || { echo "BACKUP_REMOTE_KEEP_DAYS must be a non-negative integer" >&2; exit 1; }
[[ -d "$PRIVATE_MEDIA_DIR" ]] || { echo "Private media directory does not exist: $PRIVATE_MEDIA_DIR" >&2; exit 1; }
[[ -d "$MEDIA_DIR" ]] || { echo "Public media directory does not exist: $MEDIA_DIR" >&2; exit 1; }

if [[ -n "$BACKUP_REMOTE" && -z "$BACKUP_PASSPHRASE_FILE" ]]; then
    echo "Refusing off-site upload: BACKUP_REMOTE requires encrypted backups via BACKUP_PASSPHRASE_FILE." >&2
    exit 1
fi
if [[ -n "$BACKUP_PASSPHRASE_FILE" && ! -r "$BACKUP_PASSPHRASE_FILE" ]]; then
    echo "Cannot read BACKUP_PASSPHRASE_FILE." >&2
    exit 1
fi

export PGPASSWORD="$POSTGRES_PASSWORD" PGSSLMODE="$POSTGRES_SSLMODE"
[[ -n "$POSTGRES_SSLROOTCERT" ]] && export PGSSLROOTCERT="$POSTGRES_SSLROOTCERT"

stamp="$(date +%Y%m%d-%H%M%S)"
target="$BACKUP_DIR/$stamp"
mkdir -p "$target"

echo "[$(date -Is)] PostgreSQL dump: $POSTGRES_DB"
pg_dump \
    --host "$POSTGRES_HOST" --port "$POSTGRES_PORT" \
    --username "$POSTGRES_USER" --dbname "$POSTGRES_DB" \
    --format=custom --compress=9 \
    --file "$target/db.dump"

echo "[$(date -Is)] private media archive"
tar --create --gzip --file "$target/private-media.tar.gz" \
    --directory "$PRIVATE_MEDIA_DIR" .

echo "[$(date -Is)] public media archive"
tar --create --gzip --file "$target/media.tar.gz" \
    --directory "$MEDIA_DIR" .

echo "[$(date -Is)] verify dump catalogue"
pg_restore --list "$target/db.dump" > "$target/db.toc"
test -s "$target/db.toc"

artifacts=(db.dump db.toc private-media.tar.gz media.tar.gz)
if [[ -n "$BACKUP_PASSPHRASE_FILE" ]]; then
    echo "[$(date -Is)] encrypt backup artifacts"
    for artifact in "${artifacts[@]}"; do
        gpg --batch --yes --pinentry-mode loopback --symmetric --cipher-algo AES256 \
            --passphrase-file "$BACKUP_PASSPHRASE_FILE" \
            --output "$target/$artifact.gpg" "$target/$artifact"
        rm -- "$target/$artifact"
    done
    artifacts=(db.dump.gpg db.toc.gpg private-media.tar.gz.gpg media.tar.gz.gpg)
fi

( cd "$target" && sha256sum "${artifacts[@]}" > checksums.sha256 )

echo "[$(date -Is)] prune local copies older than $BACKUP_KEEP_DAYS days"
find "$BACKUP_DIR" -mindepth 1 -maxdepth 1 -type d -name '20????????-??????' \
    -mtime "+$BACKUP_KEEP_DAYS" -exec rm -rf -- {} +

if [[ -n "$BACKUP_REMOTE" ]]; then
    echo "[$(date -Is)] copy encrypted backup off-site"
    rclone copy "$target" "${BACKUP_REMOTE%/}/$stamp"
    rclone delete "$BACKUP_REMOTE" --min-age "${BACKUP_REMOTE_KEEP_DAYS}d" --include '20*/**'
    rclone rmdirs "$BACKUP_REMOTE" --leave-root
fi

if [[ -n "$BACKUP_PING_URL" ]]; then
    curl -fsS -m 10 --retry 3 "$BACKUP_PING_URL" >/dev/null
fi
failure_seen=0

echo "[$(date -Is)] backup complete: $target"
du -sh "$target"
