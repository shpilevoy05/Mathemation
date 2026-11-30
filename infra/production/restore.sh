#!/usr/bin/env bash
# Restore a backup into a separate database and separate media directories.
# ENV_FILE is parsed as data and is never sourced as shell code.
set -Eeuo pipefail
umask 077

backup_dir="${1:?usage: restore.sh BACKUP_DIR [TARGET_DATABASE]}"
: "${ENV_FILE:=/srv/matemacia/.env.production}"
: "${BACKUP_PASSPHRASE_FILE:=}"
: "${RESTORE_PRIVATE_MEDIA_DIR:=}"
: "${RESTORE_MEDIA_DIR:=}"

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
    if [[ -n "$current" ]]; then printf '%s' "$current"; return; fi
    value="$(read_env_value "$key")"
    printf '%s' "${value:-$fallback}"
}

[[ -r "$ENV_FILE" ]] || { echo "Cannot read restore environment file: $ENV_FILE" >&2; exit 1; }
[[ -d "$backup_dir" ]] || { echo "Backup directory does not exist: $backup_dir" >&2; exit 1; }

POSTGRES_DB="$(env_default "${POSTGRES_DB:-}" POSTGRES_DB)"
POSTGRES_USER="$(env_default "${POSTGRES_USER:-}" POSTGRES_USER)"
POSTGRES_PASSWORD="$(env_default "${POSTGRES_PASSWORD:-}" POSTGRES_PASSWORD)"
POSTGRES_HOST="$(env_default "${POSTGRES_HOST:-}" POSTGRES_HOST)"
POSTGRES_PORT="$(env_default "${POSTGRES_PORT:-}" POSTGRES_PORT 5432)"
POSTGRES_SSLMODE="$(env_default "${POSTGRES_SSLMODE:-}" POSTGRES_SSLMODE require)"
POSTGRES_SSLROOTCERT="$(env_default "${POSTGRES_SSLROOTCERT:-}" POSTGRES_SSLROOTCERT)"
BACKUP_PASSPHRASE_FILE="$(env_default "$BACKUP_PASSPHRASE_FILE" BACKUP_PASSPHRASE_FILE)"
RESTORE_PRIVATE_MEDIA_DIR="$(env_default "$RESTORE_PRIVATE_MEDIA_DIR" RESTORE_PRIVATE_MEDIA_DIR /srv/restore/private-media)"
RESTORE_MEDIA_DIR="$(env_default "$RESTORE_MEDIA_DIR" RESTORE_MEDIA_DIR /srv/restore/media)"
# Клиент той же основной версии, что и сервер (см. backup.sh): pg_restore 18
# шлёт PostgreSQL 16 неизвестный ему SET transaction_timeout и падает.
PG_BINDIR="$(env_default "${PG_BINDIR:-}" PG_BINDIR)"
if [[ -n "$PG_BINDIR" ]]; then
    [[ -x "$PG_BINDIR/pg_restore" ]] || { echo "PG_BINDIR has no pg_restore: $PG_BINDIR" >&2; exit 1; }
    export PATH="$PG_BINDIR:$PATH"
fi

for required in POSTGRES_DB POSTGRES_USER POSTGRES_PASSWORD POSTGRES_HOST; do
    [[ -n "${!required}" ]] || { echo "Missing required restore setting: $required" >&2; exit 1; }
done

target_db="${2:-${POSTGRES_DB}_restore}"
[[ "$target_db" =~ ^[A-Za-z_][A-Za-z0-9_]*$ ]] || { echo "Unsafe target database name: $target_db" >&2; exit 1; }
[[ "$POSTGRES_USER" =~ ^[A-Za-z_][A-Za-z0-9_]*$ ]] || { echo "Unsafe PostgreSQL user name" >&2; exit 1; }

work_dir="$(mktemp -d)"
cleanup() { rm -rf -- "$work_dir"; }
trap cleanup EXIT

echo "[$(date -Is)] verify checksums"
( cd "$backup_dir" && sha256sum --check checksums.sha256 )

resolve_artifact() {
    local name="$1"
    if [[ -f "$backup_dir/$name.gpg" ]]; then
        [[ -n "$BACKUP_PASSPHRASE_FILE" && -r "$BACKUP_PASSPHRASE_FILE" ]] || {
            echo "Encrypted backup requires a readable BACKUP_PASSPHRASE_FILE." >&2
            return 1
        }
        gpg --batch --yes --pinentry-mode loopback \
            --passphrase-file "$BACKUP_PASSPHRASE_FILE" \
            --output "$work_dir/$name" --decrypt "$backup_dir/$name.gpg"
        printf '%s' "$work_dir/$name"
    elif [[ -f "$backup_dir/$name" ]]; then
        printf '%s' "$backup_dir/$name"
    else
        echo "Missing backup artifact: $name (or $name.gpg)" >&2
        return 1
    fi
}

db_dump="$(resolve_artifact db.dump)"
private_archive="$(resolve_artifact private-media.tar.gz)"
media_archive="$(resolve_artifact media.tar.gz)"

export PGPASSWORD="$POSTGRES_PASSWORD" PGSSLMODE="$POSTGRES_SSLMODE"
[[ -n "$POSTGRES_SSLROOTCERT" ]] && export PGSSLROOTCERT="$POSTGRES_SSLROOTCERT"

if [[ "$target_db" == "$POSTGRES_DB" ]]; then
    printf 'RESTORE OVER LIVE DATABASE %s. Type its name to confirm: ' "$POSTGRES_DB"
    read -r confirm
    [[ "$confirm" == "$POSTGRES_DB" ]] || { echo "Cancelled."; exit 1; }
fi

psql_admin() {
    psql --host "$POSTGRES_HOST" --port "$POSTGRES_PORT" \
        --username "$POSTGRES_USER" --dbname postgres --no-psqlrc \
        --set ON_ERROR_STOP=on "$@"
}

echo "[$(date -Is)] create database $target_db"
psql_admin --command "DROP DATABASE IF EXISTS \"$target_db\";"
psql_admin --command "CREATE DATABASE \"$target_db\" OWNER \"$POSTGRES_USER\";"

echo "[$(date -Is)] restore PostgreSQL dump"
pg_restore \
    --host "$POSTGRES_HOST" --port "$POSTGRES_PORT" \
    --username "$POSTGRES_USER" --dbname "$target_db" \
    --no-owner --jobs 4 "$db_dump"

echo "[$(date -Is)] restore private media"
mkdir -p "$RESTORE_PRIVATE_MEDIA_DIR"
tar --extract --gzip --file "$private_archive" --directory "$RESTORE_PRIVATE_MEDIA_DIR"

echo "[$(date -Is)] restore public media"
mkdir -p "$RESTORE_MEDIA_DIR"
tar --extract --gzip --file "$media_archive" --directory "$RESTORE_MEDIA_DIR"

cat <<EOF

[$(date -Is)] restore complete
Database:      $target_db
Private media: $RESTORE_PRIVATE_MEDIA_DIR
Public media:  $RESTORE_MEDIA_DIR

Run the control queries and Django showmigrations procedure documented in docs/deploy.md.
EOF
