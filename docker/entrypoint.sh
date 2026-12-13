#!/bin/sh
set -e

ensure_postgres_password() {
  if [ -n "${POSTGRES_PASSWORD}" ] && [ -z "${JAAQL_VAULT_PASSWORD}" ]; then
    return
  fi

  if [ -z "${JAAQL_VAULT_PASSWORD}" ]; then
    echo "POSTGRES_PASSWORD is not set and JAAQL_VAULT_PASSWORD is unavailable to generate one" >&2
    exit 1
  fi

  POSTGRES_PASSWORD="$($PY_PATH - <<'PY'
import os
import sys

install_path = os.environ.get("INSTALL_PATH", "/JAAQL-middleware-python")
sys.path.insert(0, install_path)

from jaaql.constants import VAULT_KEY__postgres_bootstrap_password
from jaaql.utilities.bootstrap_secrets import get_or_seed_vault_secret
from jaaql.utilities.vault import Vault

vault = Vault(os.environ["JAAQL_VAULT_PASSWORD"], os.path.join(install_path, "vault"))
value = get_or_seed_vault_secret(vault, VAULT_KEY__postgres_bootstrap_password, "POSTGRES_PASSWORD", generate_if_missing=True)
print(value or "")
PY
)"

  if [ -z "${POSTGRES_PASSWORD}" ]; then
    echo "Failed to resolve postgres bootstrap password" >&2
    exit 1
  fi

  export POSTGRES_PASSWORD
}

write_pg_hba() {
  echo "local   all             all                                     trust" > $1/pg_hba.conf
  echo "host    all             all             127.0.0.1/32            trust" >> $1/pg_hba.conf
  echo "host    all             all             ::1/128                 trust" >> $1/pg_hba.conf
  echo "local   replication     all                                     trust" >> $1/pg_hba.conf
  echo "host    replication     all             127.0.0.1/32            trust" >> $1/pg_hba.conf
  echo "host    replication     all             ::1/128                 trust" >> $1/pg_hba.conf
  echo "host all all all scram-sha-256" >> $1/pg_hba.conf
}

# Every database records the version of the C library collation its text indexes were sorted by. A volume
# created under another glibc (bookworm's 2.36 booted on trixie's 2.41, or the other way round) keeps the old
# version: postgres warns on every connection, CREATE DATABASE refuses such a database as its template, and an
# index whose order the new library changes can miss rows. Rebuild the indexes of each such database, then
# record the version it now matches. The ALTER runs only after the REINDEX succeeded, so a database leaves the
# list only once it is consistent, and a failed or interrupted run is repeated on the next boot. template0
# allows no connections and records no version, so it is never listed.
refresh_collation_versions() {
  until psql -U postgres -d postgres -c "select 1" > /dev/null 2>&1; do
    echo "Waiting for postgres server"
    sleep 1
  done

  if ! STALE_COLLATION_DBS="$(psql -U postgres -d postgres -X -A -t -F '|' -c "SELECT coalesce(datcollversion, ''), coalesce(pg_database_collation_actual_version(oid), ''), datname FROM pg_database WHERE datallowconn AND datcollversion IS DISTINCT FROM pg_database_collation_actual_version(oid) AND NOT pg_is_in_recovery() ORDER BY datname")"; then
    echo "Could not compare the collation versions of the databases with the operating system's; not refreshing them" >&2
    return 0
  fi

  printf '%s\n' "$STALE_COLLATION_DBS" | while IFS='|' read -r recorded_version actual_version db; do
    if [ -z "$db" ]; then
      continue
    fi
    echo "Database \"$db\" records collation version ${recorded_version:-(none)} but the operating system provides ${actual_version:-(none)}; rebuilding its indexes"
    refresh_started=$(date +%s)
    if printf '%s\n' 'SET statement_timeout = 0;' 'REINDEX DATABASE :"db";' 'ALTER DATABASE :"db" REFRESH COLLATION VERSION;' | PGDATABASE="$db" psql -U postgres -X -q -v ON_ERROR_STOP=1 -v db="$db"; then
      echo "Rebuilt the indexes of database \"$db\" and recorded collation version ${actual_version:-(none)} in $(($(date +%s) - refresh_started)) s"
    else
      echo "Rebuilding the indexes of database \"$db\" failed; its collation version is left unchanged so the next boot tries again" >&2
    fi
  done
}

# pg_upgrade keeps each database's catalog entry for plpgsql_check at the version it had (2.5 on the postgres 16
# volumes) while the server loads this image's newer library, which then refuses plpgsql_check_function, with which
# every generated procedure is checked as it is installed, and plpgsql CREATE FUNCTION ("extension "plpgsql_check" is
# not updated in system catalog"). Bring each database whose plpgsql_check is older than the image's default version
# up to it, with ALTER EXTENSION ... UPDATE where the image has an update path. PGDG ships only the full script of the
# current version, so otherwise it is dropped and created again in its own schema, in one transaction, and only if no
# object outside it depends on it (DROP EXTENSION without CASCADE refuses a normal dependency, and an automatic one
# would be dropped with it, so both are refused before), it belongs to postgres, has no configuration tables and its
# functions all carry the same privileges, which its new functions are then given, so that default privileges in
# force now (the jaaql database revokes EXECUTE from PUBLIC on functions postgres creates) change no one's access. A
# failure is logged, leaves the database as it was and the next boot tries again; the boot carries on either way.
PLPGSQL_CHECK__stale_sql="SELECT e.extversion, a.default_version, EXISTS (SELECT FROM pg_extension_update_paths('plpgsql_check') p WHERE p.source = e.extversion AND p.target = a.default_version AND p.path IS NOT NULL) FROM pg_extension e JOIN pg_available_extensions a ON a.name = e.extname WHERE e.extname = 'plpgsql_check' AND e.extversion ~ '^[0-9]+(\\.[0-9]+)*\$' AND a.default_version ~ '^[0-9]+(\\.[0-9]+)*\$' AND string_to_array(e.extversion, '.')::int[] < string_to_array(a.default_version, '.')::int[]"
PLPGSQL_CHECK__recreate_sql=$(cat <<'SQL'
DO $recreate$
DECLARE
    ext record;
    new_version text;
    dependents text;
    privilege_sets bigint;
    ext_privileges text[];
    fn record;
    item record;
BEGIN
    SELECT e.oid, e.extowner, e.extconfig, n.nspname INTO ext
    FROM pg_extension e JOIN pg_namespace n ON n.oid = e.extnamespace WHERE e.extname = 'plpgsql_check';
    SELECT a.default_version INTO new_version FROM pg_available_extensions a WHERE a.name = 'plpgsql_check';

    IF ext.extowner <> (SELECT r.oid FROM pg_roles r WHERE r.rolname = current_user) THEN
        RAISE EXCEPTION 'plpgsql_check is not recreated: it belongs to %, not %', ext.extowner::regrole, current_user;
    END IF;
    IF ext.extconfig IS NOT NULL THEN
        RAISE EXCEPTION 'plpgsql_check is not recreated: it has configuration tables';
    END IF;
    IF EXISTS (SELECT FROM pg_depend m WHERE m.refclassid = 'pg_extension'::regclass AND m.refobjid = ext.oid AND m.deptype = 'e'
               AND m.classid <> 'pg_proc'::regclass) THEN
        RAISE EXCEPTION 'plpgsql_check is not recreated: it has members other than functions';
    END IF;

    WITH members AS (
        SELECT m.classid, m.objid FROM pg_depend m
        WHERE m.refclassid = 'pg_extension'::regclass AND m.refobjid = ext.oid AND m.deptype = 'e'
    )
    SELECT string_agg(DISTINCT pg_describe_object(d.classid, d.objid, d.objsubid), ', ') INTO dependents
    FROM pg_depend d
    WHERE d.deptype <> 'e'
      AND ((d.refclassid = 'pg_extension'::regclass AND d.refobjid = ext.oid) OR (d.refclassid, d.refobjid) IN (SELECT * FROM members))
      AND (d.classid, d.objid) NOT IN (SELECT * FROM members);
    IF dependents IS NOT NULL THEN
        RAISE EXCEPTION 'plpgsql_check is not recreated: other objects depend on it (%)', dependents;
    END IF;

    SELECT count(DISTINCT f.privileges), coalesce(min(f.privileges), '{}') INTO privilege_sets, ext_privileges
    FROM (SELECT array(SELECT a.grantee::text || ':' || a.is_grantable::text
                       FROM aclexplode(coalesce(p.proacl, acldefault('f', p.proowner))) a
                       WHERE a.grantee <> p.proowner ORDER BY 1) AS privileges
          FROM pg_depend m JOIN pg_proc p ON p.oid = m.objid
          WHERE m.classid = 'pg_proc'::regclass AND m.refclassid = 'pg_extension'::regclass AND m.refobjid = ext.oid
            AND m.deptype = 'e') f;
    IF privilege_sets > 1 THEN
        RAISE EXCEPTION 'plpgsql_check is not recreated: its functions do not all carry the same privileges';
    END IF;

    DROP EXTENSION plpgsql_check;
    EXECUTE format('CREATE EXTENSION plpgsql_check WITH SCHEMA %I VERSION %L', ext.nspname, new_version);

    FOR fn IN SELECT p.oid::regprocedure AS signature, p.proowner, coalesce(p.proacl, acldefault('f', p.proowner)) AS acl
              FROM pg_extension e
              JOIN pg_depend m ON m.refclassid = 'pg_extension'::regclass AND m.refobjid = e.oid AND m.deptype = 'e'
                              AND m.classid = 'pg_proc'::regclass
              JOIN pg_proc p ON p.oid = m.objid
              WHERE e.extname = 'plpgsql_check' LOOP
        FOR item IN SELECT a.grantee FROM aclexplode(fn.acl) a
                    WHERE a.grantee <> fn.proowner AND NOT (a.grantee::text || ':' || a.is_grantable::text) = ANY (ext_privileges) LOOP
            EXECUTE format('REVOKE ALL ON FUNCTION %s FROM %s', fn.signature,
                           CASE WHEN item.grantee = 0 THEN 'PUBLIC' ELSE item.grantee::regrole::text END);
        END LOOP;
        FOR item IN SELECT split_part(g, ':', 1)::oid AS grantee, split_part(g, ':', 2)::boolean AS is_grantable
                    FROM unnest(ext_privileges) g
                    WHERE NOT g = ANY (array(SELECT a.grantee::text || ':' || a.is_grantable::text FROM aclexplode(fn.acl) a)) LOOP
            EXECUTE format('GRANT EXECUTE ON FUNCTION %s TO %s%s', fn.signature,
                           CASE WHEN item.grantee = 0 THEN 'PUBLIC' ELSE item.grantee::regrole::text END,
                           CASE WHEN item.is_grantable THEN ' WITH GRANT OPTION' ELSE '' END);
        END LOOP;
    END LOOP;
END
$recreate$;
SQL
)

update_plpgsql_check() {
  if ! PLPGSQL_CHECK_DBS="$(psql -U postgres -d postgres -X -A -t -c "SELECT datname FROM pg_database WHERE datallowconn AND NOT pg_is_in_recovery() ORDER BY datname")"; then
    echo "Could not list the databases to compare their plpgsql_check with the server's; not updating it" >&2
    return 0
  fi

  printf '%s\n' "$PLPGSQL_CHECK_DBS" | while IFS= read -r db; do
    if [ -z "$db" ]; then
      continue
    fi
    if ! stale="$(PGDATABASE="$db" psql -U postgres -X -A -t -F '|' -c "$PLPGSQL_CHECK__stale_sql")"; then
      echo "Could not read the plpgsql_check version of database \"$db\"; not updating it" >&2
      continue
    fi
    if [ -z "$stale" ]; then
      continue
    fi
    old_version=$(printf '%s' "$stale" | cut -d'|' -f1)
    new_version=$(printf '%s' "$stale" | cut -d'|' -f2)
    if [ "$(printf '%s' "$stale" | cut -d'|' -f3)" = "t" ]; then
      echo "Database \"$db\" has plpgsql_check $old_version in its catalog under the server's $new_version; updating it"
      update_sql="ALTER EXTENSION plpgsql_check UPDATE TO '$new_version';"
    else
      echo "Database \"$db\" has plpgsql_check $old_version in its catalog under the server's $new_version, with no update script; recreating it"
      update_sql="$PLPGSQL_CHECK__recreate_sql"
    fi
    if printf '%s\n' "$update_sql" | PGDATABASE="$db" psql -U postgres -X -q -1 -v ON_ERROR_STOP=1 -v VERBOSITY=terse; then
      echo "plpgsql_check of database \"$db\" is now $new_version"
    else
      echo "Updating plpgsql_check of database \"$db\" failed; it stays at $old_version and the next boot tries again" >&2
    fi
  done
}

# Every application database carries the audit trail of record changes (jaaql/scripts/audit_trail.sql, schema audit). A new
# database gets it from configure_database_for_use_with_jaaql; this brings every existing one up to date at boot, before any
# service connects: it installs the schema where it is missing, replaces its functions with this image's and attaches the
# triggers to any table that lacks them. Each database is done in one transaction; a failure is logged and the next boot
# tries again. The jaaql database and postgres are not application databases
AUDIT_TRAIL__sql="$INSTALL_PATH/jaaql/scripts/audit_trail.sql"

install_audit_trail() {
  until psql -U postgres -d postgres -c "select 1" > /dev/null 2>&1; do
    echo "Waiting for postgres server"
    sleep 1
  done

  if ! AUDIT_TRAIL_DBS="$(psql -U postgres -d postgres -X -A -t -c "SELECT datname FROM pg_database WHERE datallowconn AND NOT datistemplate AND datname NOT IN ('postgres', 'jaaql') AND NOT pg_is_in_recovery() ORDER BY datname")"; then
    echo "Could not list the databases to install the audit trail into; not installing it" >&2
    return 0
  fi

  printf '%s\n' "$AUDIT_TRAIL_DBS" | while IFS= read -r db; do
    if [ -z "$db" ]; then
      continue
    fi
    if coverage="$(PGDATABASE="$db" PGOPTIONS='-c client_min_messages=warning' psql -U postgres -X -q -A -t -1 -v ON_ERROR_STOP=1 -f "$AUDIT_TRAIL__sql" -c "SELECT count(*) FILTER (WHERE status = 'audited') || ' of ' || count(*) || ' tables audited, ' || count(*) FILTER (WHERE status = 'excluded') || ' excluded' FROM audit.coverage")"; then
      echo "Audit trail of database \"$db\" is up to date: $coverage"
    else
      echo "Installing the audit trail into database \"$db\" failed; the next boot tries again" >&2
    fi
  done
}

if [ -f /pki/ca.cert.pem ]; then
	echo "Installing on-prem root CA from /pki/ca.cert.pem"
	mkdir -p /usr/local/share/ca-certificates
	cp /pki/ca.cert.pem /usr/local/share/ca-certificates/onprem-root-ca.crt
	update-ca-certificates
fi

# The email service's Chrome runs headless and needs no display; the image no longer installs Xvfb, but an
# image built on it may
if command -v Xvfb > /dev/null 2>&1; then
  Xvfb -ac :99 -screen 0 1920x1080x16 &
  export DISPLAY=:99
fi

# ── EasyAuth ephemeral mode ──────────────────────────────────────────
# Azure App Service preserves the container's writable layer across
# restarts, so Postgres data / vault files can survive when they
# shouldn't.  Wipe on every entrypoint start so the container always
# initialises from scratch.  This is safe because the gunicorn
# "reboot" (to share state across workers) happens inside the while
# loop at the bottom of this script — the entrypoint does not re-run.
if [ "${USE_EASYAUTH}" = "TRUE" ]; then
  echo "EasyAuth: wiping ephemeral data for clean start"
  rm -rf /var/lib/postgresql/data/*
  rm -rf /var/lib/postgresql/archives/*
  rm -rf "${INSTALL_PATH:-/JAAQL-middleware-python}/vault"/* 2>/dev/null || true
fi

ARCHIVE_DIR=/var/lib/postgresql/archives
mkdir -p $ARCHIVE_DIR
WAS_EMPTY="false"
ensure_postgres_password

# ── Automatic postgres major upgrade ─────────────────────────────────────────
# Volumes initialised by older JAAQL images hold a postgres $JAAQL_OLD_PG_MAJOR cluster;
# upgrade it in place (pg_upgrade --link) before the server starts. set -e means any
# pg_upgrade failure aborts the boot loudly while the old cluster is still untouched.
JAAQL_OLD_PG_MAJOR=16
PG_DATA_DIR=/var/lib/postgresql/data
if [ -d "$PG_DATA_DIR/retired_pg_${JAAQL_OLD_PG_MAJOR}_cluster" ] && [ ! -s "$PG_DATA_DIR/PG_VERSION" ]; then
  echo "A previous postgres major-version upgrade was interrupted mid-swap. The old cluster files" >&2
  echo "are in $PG_DATA_DIR/retired_pg_${JAAQL_OLD_PG_MAJOR}_cluster - move them back into" >&2
  echo "$PG_DATA_DIR and restart the container to retry the upgrade" >&2
  exit 1
fi
if [ -s "$PG_DATA_DIR/PG_VERSION" ]; then
  DATA_PG_VERSION="$(cat "$PG_DATA_DIR/PG_VERSION")"
  if [ "$DATA_PG_VERSION" != "$PG_MAJOR" ]; then
    if [ "$DATA_PG_VERSION" != "$JAAQL_OLD_PG_MAJOR" ]; then
      echo "Data directory holds postgres $DATA_PG_VERSION; only $JAAQL_OLD_PG_MAJOR -> $PG_MAJOR upgrades are supported" >&2
      exit 1
    fi
    echo "Upgrading postgres data directory from $DATA_PG_VERSION to $PG_MAJOR"
    UPGRADE_NEW=$PG_DATA_DIR/pg_upgrade_new
    rm -rf $UPGRADE_NEW
    mkdir -p $UPGRADE_NEW
    chown postgres:postgres $UPGRADE_NEW
    chmod 700 $UPGRADE_NEW
    # --no-data-checksums: postgres 18 initdb enables checksums by default but pg_upgrade
    # requires the new cluster to match the old (16 default: off). Trust auth is temporary
    # for the upgrade; the strict pg_hba.conf is written after the swap
    su postgres -c "TZ=\"$TZ\" /usr/lib/postgresql/$PG_MAJOR/bin/initdb -A trust --no-data-checksums $POSTGRES_INITDB_ARGS $UPGRADE_NEW"
    su postgres -c "cd /var/lib/postgresql && /usr/lib/postgresql/$PG_MAJOR/bin/pg_upgrade --old-bindir=/usr/lib/postgresql/$JAAQL_OLD_PG_MAJOR/bin --new-bindir=/usr/lib/postgresql/$PG_MAJOR/bin --old-datadir=$PG_DATA_DIR --new-datadir=$UPGRADE_NEW --link"
    # settings applied via ALTER SYSTEM live in postgresql.auto.conf; carry them over
    if [ -f "$PG_DATA_DIR/postgresql.auto.conf" ]; then
      cp -f $PG_DATA_DIR/postgresql.auto.conf $UPGRADE_NEW/postgresql.auto.conf
      chown postgres:postgres $UPGRADE_NEW/postgresql.auto.conf
    fi
    # swap: retire the old cluster files, promote the new cluster into the volume path.
    # --link means the retired files are hardlinks; removing them frees no table data
    OLD_RETIRED=$PG_DATA_DIR/retired_pg_${JAAQL_OLD_PG_MAJOR}_cluster
    mkdir -p $OLD_RETIRED
    for cluster_entry in "$PG_DATA_DIR"/* "$PG_DATA_DIR"/.[!.]*; do
      cluster_base=$(basename "$cluster_entry")
      if [ -e "$cluster_entry" ] && [ "$cluster_base" != "pg_upgrade_new" ] && [ "$cluster_base" != "retired_pg_${JAAQL_OLD_PG_MAJOR}_cluster" ]; then
        mv "$cluster_entry" $OLD_RETIRED/
      fi
    done
    mv $UPGRADE_NEW/* $PG_DATA_DIR/
    rmdir $UPGRADE_NEW
    rm -rf $OLD_RETIRED
    write_pg_hba $PG_DATA_DIR
    rm -rf $ARCHIVE_DIR/basebackup
    cp -r $PG_DATA_DIR $ARCHIVE_DIR/basebackup
    # pg_upgrade does not transfer all planner statistics; analyze once the server is up
    touch $PG_DATA_DIR/.jaaql_needs_post_upgrade_analyze
    chown postgres:postgres $PG_DATA_DIR/.jaaql_needs_post_upgrade_analyze
    echo "Postgres upgrade to $PG_MAJOR complete"
  fi
fi

if [ -z "$(ls -A /var/lib/postgresql/data)" ] && [ -z "$IS_RESTORING" ]; then
    WAS_EMPTY="true"
    su postgres -c "echo \"$POSTGRES_PASSWORD\" | TZ=\"$TZ\" /usr/lib/postgresql/$PG_MAJOR/bin/initdb -A scram-sha-256 --pwfile=/dev/stdin $POSTGRES_INITDB_ARGS /var/lib/postgresql/data"
    rm -f $ARCHIVE_DIR/basebackup
    cp -r /var/lib/postgresql/data $ARCHIVE_DIR/basebackup
    write_pg_hba /var/lib/postgresql/data
fi

# Postgres bootstrap password is persisted in the JAAQL vault for local install fallback.
# Avoid keeping it in the long-running process environment.
unset POSTGRES_PASSWORD

if [ -z "${TZ}" ]; then
  echo "Using default timezone"
else
  echo "Using timezone $TZ"
  ln -snf /usr/share/zoneinfo/$TZ /etc/localtime && echo $TZ > /etc/timezone
fi

service cron start

CRON_FILE=/etc/cron.d/jaaql_cron
echo "* * * * * root curl -fsS --retry 3 --max-time 20 http://127.0.0.1/api/cron >/dev/null 2>&1" > "$CRON_FILE"
# Nightly: records of the audit trail older than 24 months and the rows of its retention rules (docker/audit_purge.sh)
echo "17 3 * * * root sh $INSTALL_PATH/docker/audit_purge.sh >> $INSTALL_PATH/log/audit_purge.log 2>&1" >> "$CRON_FILE"
chmod 0644 "$CRON_FILE"
service cron reload

# We expect a backup here
if [ -z "${IS_RESTORING}" ]; then
  echo "Creating JAAQL from scratch"
else
  echo "Waiting for restore"
  while [ ! -f $INSTALL_PATH/vault/vault ]
  do
    sleep 10
  done
  echo "Detected restore"
fi


CSP_CONNECT_SRC=""
if [ -z "${SENTINEL_URL}" ] || [ "$SENTINEL_URL" = "_" ] ; then
  echo "Setting up CSP to not allow remote sentinel calls from webapp"
else
  CSP_CONNECT_SRC=" connect-src 'self' $SENTINEL_URL;"
fi

SCRIPT_SRC_ATTR=""
if [ "$ALLOW_UNSAFE_INLINE_SCRIPTS" = "TRUE" ] ; then
  SCRIPT_SRC_ATTR=" script-src-attr 'unsafe-inline';"
fi

UPGRADE_INSECURE_REQUESTS=""
if [ "$IS_HTTPS" = "TRUE" ]; then
  UPGRADE_INSECURE_REQUESTS=" upgrade-insecure-requests;"
fi

CSP_HEADER="default-src 'self'; child-src 'none';$SCRIPT_SRC_ATTR$CSP_CONNECT_SRC frame-src 'self'; object-src 'self'; worker-src 'none'; form-action 'self'; frame-ancestors 'self'; style-src-attr 'unsafe-inline';$UPGRADE_INSECURE_REQUESTS"

SECURITY_HEADERS="    charset UTF-8;\n"
if [ "$NO_CACHING" = "TRUE" ]; then
  SECURITY_HEADERS=$SECURITY_HEADERS'    expires 0;\n'
  SECURITY_HEADERS=$SECURITY_HEADERS'    add_header Cache-Control "no-cache, no-store, must-revalidate";\n'
  SECURITY_HEADERS=$SECURITY_HEADERS'    add_header Pragma no-cache;\n'
fi
SECURITY_HEADERS=$SECURITY_HEADERS'    add_header "X-Frame-Options" "DENY";\n'
SECURITY_HEADERS=$SECURITY_HEADERS'    add_header "X-Content-Type-Options" "nosniff";\n'
SECURITY_HEADERS=$SECURITY_HEADERS'    add_header "Referrer-Policy" "strict-origin-when-cross-origin";\n'
SECURITY_HEADERS=$SECURITY_HEADERS'    add_header "Cross-Origin-Opener-Policy" "same-origin";\n'
SECURITY_HEADERS=$SECURITY_HEADERS'    add_header "Cross-Origin-Embedder-Policy" "require-corp";\n'
SECURITY_HEADERS=$SECURITY_HEADERS'    add_header "Cross-Origin-Resource-Policy" "same-site";\n'
SECURITY_HEADERS=$SECURITY_HEADERS'    add_header "Permissions-Policy" "camera=(), display-capture=(), fullscreen=(), geolocation=(), interest-cohort=(), microphone=(), web-share=()";\n'
SECURITY_HEADERS=$SECURITY_HEADERS'    add_header "Content-Security-Policy" "'$CSP_HEADER'";\n'
HSTS_HEADER=""
if [ "$HSTS_PRELOAD" = "TRUE" ] && [ "$IS_HTTPS" = "TRUE" ]; then
  HSTS_HEADER='    add_header "Strict-Transport-Security" "max-age=63072000; includeSubDomains; preload";\n'
fi

if [ -z "${SERVER_ADDRESS}" ]; then
  SERVER_ADDRESS="127.0.0.1"
fi
if [ -z "${MFA_LABEL}" ]; then
  MFA_LABEL="JAAQL"
fi

mkdir -p $INSTALL_PATH/log/nginx
mkdir -p $INSTALL_PATH/www

cp -r /JAAQL-middleware-python/jaaql/apps $INSTALL_PATH/www

# ── Serverless mode: generate BATON.config.js and cache-bust assets ────
# APPLICATION_BASE_URL is only set for serverless/cloud deployments where
# reset_app.sh does not run.  Traditional deployments handle config
# generation and cache busting via reset_app.sh instead.
if [ -n "${APPLICATION_BASE_URL:-}" ]; then
  BATON_CONFIG_DIR="$INSTALL_PATH/www/__misc__"
  if [ -d "$BATON_CONFIG_DIR" ]; then
    BATON_DEPLOYED_AT=$(date +%s)
    echo "var BATON_CONFIG = { sentinelUrl: \"${SENTINEL_URL:-}\", jaaqlUrl: \"${APPLICATION_BASE_URL}\", appVersion: \"${APP_VERSION:-1.0.0}\", debug: false, deployedAt: ${BATON_DEPLOYED_AT}, deployed: true, acceptanceTesting: false };" > "$BATON_CONFIG_DIR/BATON.config.js"
    echo "Generated BATON.config.js: jaaqlUrl=${APPLICATION_BASE_URL}"
  fi

  CACHE_BUST_MARKER="$INSTALL_PATH/www/.cache_busted"
  if [ ! -f "$CACHE_BUST_MARKER" ]; then
    CACHE_BUST_ORIG_DIR=$(pwd)
    cd "$INSTALL_PATH/www"
    if ls *.html 1>/dev/null 2>&1; then
      $PY_PATH "$INSTALL_PATH/docker/cache_bust.py"
      touch "$CACHE_BUST_MARKER"
      echo "Cache busting complete"
    fi
    cd "$CACHE_BUST_ORIG_DIR"
  fi
fi

LOG_FILE=$INSTALL_PATH/log/gunicorn.log
LOG_FILE_EMAILS=$INSTALL_PATH/log/mail_service.log
LOG_FILE_MIGRATIONS=$INSTALL_PATH/log/migration_service.log
LOG_FILE_SHARED_VAR_SERVICE=$INSTALL_PATH/log/shared_var_service.log
ACCESS_LOG_FILE=$INSTALL_PATH/log/gunicorn_access.log

if [ "$LOG_TO_OUTPUT" = "TRUE" ] ; then
  LOG_FILE='-'
  LOG_FILE_EMAILS=/dev/stdout
  LOG_FILE_MIGRATIONS=/dev/stdout
  LOG_FILE_SHARED_VAR_SERVICE=/dev/stdout
  ln -sf /dev/stdout /var/log/nginx/access.log && ln -sf /dev/stderr /var/log/nginx/error.log
fi

DO_OVERWRITE=TRUE
SITE_FILE=/etc/nginx/conf.d/jaaql.conf

if [ -f "$SITE_FILE" ] ; then
  WAS_HTTPS=FALSE
  if grep -lq "listen 443 ssl" "$SITE_FILE"; then
    WAS_HTTPS=TRUE
  fi
  if [ "$WAS_HTTPS" = "$IS_HTTPS" ] ; then
    DO_OVERWRITE=FALSE
  else
    rm -rf $SITE_FILE
  fi
fi

# JAAQL's password log-in (/api/oauth/token and /api/oauth/cookie) answers only the box's own tools, which call http://localhost from
# inside the container's network namespace (a box runs it with --net=host), or from Docker's bridge gateway in development. The peer is
# $realip_remote_addr, the address of the TCP or QUIC connection itself, so no X-Real-IP or X-Forwarded-For a client sends, nor any
# set_real_ip_from added later, makes a request local. From anywhere else /api/oauth/token is refused and /api/oauth/cookie logs in as
# the anonymous account whatever its body says, which is the log-in BATON's public frames send (PUBLIC_CREDENTIALS in BATON.jaaql.ts,
# PASSWORD__anonymous in jaaql/constants.py), so no password sent from the internet is ever checked: no api_key and no
# JAAQL_ACCEPTANCE_PASSWORD. The rule sits before each server's charset, as set_web_config replaces a server from its charset on with
# the application's nginx.config, and matches the normalised $uri, so no encoding, dot segment or doubled slash gets past it
write_password_login_rule() {
  echo "    if (\$jaaql_password_login = refuse) { return 403; }" >> $SITE_FILE
  echo "    if (\$jaaql_password_login = anonymous) { rewrite ^ /__jaaql_anonymous_login__? last; }" >> $SITE_FILE
  echo "    location = /__jaaql_anonymous_login__ {" >> $SITE_FILE
  echo "        internal;" >> $SITE_FILE
  if [ "$ALLOW_UNLIMITED_REQUESTS" != "TRUE" ]; then
    echo "        limit_req zone=jaaqllimit burst=40 delay=30;" >> $SITE_FILE
    echo "        limit_req_status 429;" >> $SITE_FILE
  fi
  echo "        proxy_pass http://unix:$INSTALL_PATH/jaaql.sock:/oauth/cookie;" >> $SITE_FILE
  echo "        proxy_set_body '{\"username\": \"anonymous\", \"password\": \"jaaql_public_password\", \"remember_me\": true}';" >> $SITE_FILE
  echo "        proxy_set_header Content-Type      application/json;" >> $SITE_FILE
  echo "        proxy_set_header X-Real-IP         \$remote_addr;" >> $SITE_FILE
  echo "        proxy_set_header X-Forwarded-For   \$proxy_add_x_forwarded_for;" >> $SITE_FILE
  echo "        proxy_set_header X-Forwarded-Proto \$scheme;" >> $SITE_FILE
  echo "        proxy_set_header Host              \$http_host;" >> $SITE_FILE
  echo "    }" >> $SITE_FILE
}

if [ "$DO_OVERWRITE" = "TRUE" ] ; then
  echo "Writing nginx config file"
  echo "geo \$realip_remote_addr \$jaaql_peer_is_local {" >> $SITE_FILE
  echo "    default    0;" >> $SITE_FILE
  echo "    127.0.0.1  1;" >> $SITE_FILE
  echo "    ::1        1;" >> $SITE_FILE
  echo "    172.17.0.1 1;" >> $SITE_FILE
  echo "}" >> $SITE_FILE
  echo "map \"\$jaaql_peer_is_local \$uri\" \$jaaql_password_login {" >> $SITE_FILE
  echo "    volatile;" >> $SITE_FILE
  echo "    default                \"\";" >> $SITE_FILE
  echo "    \"0 /api/oauth/token\"  refuse;" >> $SITE_FILE
  echo "    \"0 /api/oauth/cookie\" anonymous;" >> $SITE_FILE
  echo "}" >> $SITE_FILE
  if [ "$ALLOW_UNLIMITED_REQUESTS" = "TRUE" ]; then
    echo "Allowing unlimited requests"
  else
    echo "limit_req_zone \$binary_remote_addr zone=jaaqllimit:10m rate=3r/s;" >> $SITE_FILE
    echo "limit_req_zone \$binary_remote_addr zone=httplimit:10m rate=5r/s;" >> $SITE_FILE
  fi
  echo "server {" >> $SITE_FILE
  if [ "$IS_HTTPS_WILDCARD" != "TRUE" ]; then
    echo "    listen 80;" >> $SITE_FILE
    echo "    listen [::]:80;" >> $SITE_FILE
  fi
  if [ "$IS_HTTPS_WILDCARD" = "TRUE" ]; then
    echo "    server_name $SERVER_ADDRESS *.$SERVER_ADDRESS;" >> $SITE_FILE
  else
    echo "    server_name $SERVER_ADDRESS www.$SERVER_ADDRESS;" >> $SITE_FILE
  fi
  if [ "$IS_HTTPS" = "TRUE" ] ; then
    echo "    if (\$host = www.$SERVER_ADDRESS) { return 301 https://$SERVER_ADDRESS\$request_uri; }"
  fi
  write_password_login_rule
  echo "$SECURITY_HEADERS$HSTS_HEADER" >> $SITE_FILE
  echo "    root $INSTALL_PATH/www;" >> $SITE_FILE
  echo "    index index.html;" >> $SITE_FILE
  echo "    location / {" >> $SITE_FILE
  if [ "$ALLOW_UNLIMITED_REQUESTS" = "TRUE" ]; then
    echo "Skipping httplimit as unlimited requests allowed"
  else
    echo "        limit_req zone=httplimit burst=24 delay=16;" >> $SITE_FILE
    echo "        limit_req_status 429;" >> $SITE_FILE
  fi
  if [ "$IS_FROZEN" = "TRUE" ] ; then
    echo "        return 503;"
  fi
  echo "    }" >> $SITE_FILE
  echo "    location /api/ {" >> $SITE_FILE
  if [ "$ALLOW_UNLIMITED_REQUESTS" = "TRUE" ]; then
    echo "Skipping jaaqllimit as unlimited requests allowed"
  else
    echo "        limit_req zone=jaaqllimit burst=10 delay=7;" >> $SITE_FILE
    echo "        limit_req_status 429;" >> $SITE_FILE
  fi
  echo "        proxy_pass http://unix:$INSTALL_PATH/jaaql.sock:/;" >> $SITE_FILE
  echo "        proxy_set_header X-Real-IP         \$remote_addr;" >> $SITE_FILE
  echo "        proxy_set_header X-Forwarded-For   \$proxy_add_x_forwarded_for;" >> $SITE_FILE
  echo "        proxy_set_header X-Forwarded-Proto \$scheme;" >> $SITE_FILE
  echo "        proxy_set_header Host              \$http_host;" >> $SITE_FILE
  if [ "$IS_FROZEN" = "TRUE" ] ; then
    echo "        return 503;"
  fi
  echo "    }" >> $SITE_FILE
  if [ "$IS_HTTPS_WILDCARD" = "TRUE" ] || [ "$SELF_CERTIFICATES" = "TRUE" ]; then
    echo "    # listen 443 ssl http2;" >> $SITE_FILE
  fi
  echo "}" >> $SITE_FILE
  echo "" >> $SITE_FILE
  # The following is needed to allow https-less access via 127.0.0.1 address
  echo "server {" >> $SITE_FILE
  echo "    listen 80;" >> $SITE_FILE
  echo "    listen [::]:80;" >> $SITE_FILE
  echo "    server_name 127.0.0.1 localhost;" >> $SITE_FILE
  write_password_login_rule
  echo "$SECURITY_HEADERS" >> $SITE_FILE
  echo "    root $INSTALL_PATH/www;" >> $SITE_FILE
  echo "    location /api/ {" >> $SITE_FILE
  echo "        proxy_pass http://unix:$INSTALL_PATH/jaaql.sock:/;" >> $SITE_FILE
  echo "        proxy_set_header X-Real-IP         \$remote_addr;" >> $SITE_FILE
  echo "        proxy_set_header X-Forwarded-For   \$proxy_add_x_forwarded_for;" >> $SITE_FILE
  echo "        proxy_set_header X-Forwarded-Proto \$scheme;" >> $SITE_FILE
  echo "        proxy_set_header Host              \$http_host;" >> $SITE_FILE
  echo "    }" >> $SITE_FILE
  echo "    index index.html;" >> $SITE_FILE
  echo "    location / {" >> $SITE_FILE
  echo "    }" >> $SITE_FILE
  echo "}" >> $SITE_FILE

  if [ "$IS_HTTPS_WILDCARD" = "TRUE" ]; then
    echo "server {" >> $SITE_FILE
    echo "    listen 80;" >> $SITE_FILE
    echo "    listen [::]:80;" >> $SITE_FILE
    echo "    server_name $SERVER_ADDRESS *.$SERVER_ADDRESS;" >> $SITE_FILE
    echo "    return 301 https://\$host\$request_uri;" >> $SITE_FILE
    echo "}" >> $SITE_FILE
  fi
fi

SERVER_PROTOCOL="http:\/\/"
if [ "$IS_HTTPS" = "TRUE" ] ; then
  SERVER_PROTOCOL="https:\/\/"
fi

replace_config() {
  sed -i 's/{{SERVER_ADDRESS}}/'$SERVER_PROTOCOL$SERVER_ADDRESS'/g' /JAAQL-middleware-python/jaaql/config/config.ini
  sed -i 's/{{MFA_LABEL}}/$MFA_LABEL/g' /JAAQL-middleware-python/jaaql/config/config.ini

  if [ "$FORCE_MFA" = "TRUE" ] ; then
    sed -i 's/{{FORCE_MFA}}/true/g' /JAAQL-middleware-python/jaaql/config/config.ini
  else
    sed -i 's/{{FORCE_MFA}}/false/g' /JAAQL-middleware-python/jaaql/config/config.ini
  fi

  if [ "$OUTPUT_QUERY_EXCEPTIONS" = "TRUE" ] ; then
    sed -i 's/{{OUTPUT_QUERY_EXCEPTIONS}}/true/g' /JAAQL-middleware-python/jaaql/config/config.ini
  else
    sed -i 's/{{OUTPUT_QUERY_EXCEPTIONS}}/false/g' /JAAQL-middleware-python/jaaql/config/config.ini
  fi

  if [ "$DO_AUDIT" = "FALSE" ] ; then
    sed -i 's/{{DO_AUDIT}}/false/g' /JAAQL-middleware-python/jaaql/config/config.ini
  else
    sed -i 's/{{DO_AUDIT}}/true/g' /JAAQL-middleware-python/jaaql/config/config.ini
  fi

  if [ -z "${MFA_ISSUER}" ] ; then
    sed -i 's/{{MFA_ISSUER}}/None/g' /JAAQL-middleware-python/jaaql/config/config.ini
  else
    sed -i 's/{{MFA_ISSUER}}/'$MFA_ISSUER'/g' /JAAQL-middleware-python/jaaql/config/config.ini
  fi
}

replace_config

rm -rf /etc/nginx/conf.d/default.conf
sed 's/\\n/\
/g' -i $SITE_FILE
grep -q '^[[:space:]]*server_tokens' /etc/nginx/nginx.conf || sed -i 's/http {/http {\n        server_tokens off;\n        server_names_hash_bucket_size 128;\n/g' /etc/nginx/nginx.conf
# At most 100 header lines per request over HTTP/1.1, /2 and /3 (nginx allows 1000): browsers send about 30, and
# every line a client sends is held in worker memory, which HTTP/3's QPACK makes cheap to multiply per stream
grep -q '^[[:space:]]*max_headers' /etc/nginx/nginx.conf || sed -i 's/http {/http {\n        max_headers 100;/' /etc/nginx/nginx.conf
# Text answers are sent gzipped to a client that accepts it, the static files and the API's JSON alike: nginx.org's nginx.conf ships
# `#gzip on;` commented out, so BATON's scripts (about 2 MB) went out uncompressed. text/html is always compressed once gzip is on;
# woff2, images and archives are compressed already and are left out. Vary: Accept-Encoding keeps caches from mixing the two forms
grep -q '^[[:space:]]*gzip[[:space:]]' /etc/nginx/nginx.conf || sed -i 's/http {/http {\n        gzip on;\n        gzip_vary on;\n        gzip_proxied any;\n        gzip_comp_level 5;\n        gzip_min_length 1024;\n        gzip_types text\/css text\/plain text\/xml text\/javascript application\/javascript application\/json application\/xml application\/manifest+json image\/svg+xml;/' /etc/nginx/nginx.conf
# The access log writes the requests whose address carries a key, a token or an e-mail address (Keycloak's e-mail action links and the
# rest of its sign-in pages, its end-session request with the person's ID token, /api/oidc/logout, Keycloak's admin API) without their
# query string, in the request line and in the Referer field, the path kept, and every other line as before (docker/nginx_access_log.sh)
sh $INSTALL_PATH/docker/nginx_access_log.sh /etc/nginx/nginx.conf /etc/nginx/conf.d/jaaql-access-log.conf
sed 's/\\n/\
/g' -i /etc/nginx/nginx.conf
service nginx restart || { echo "Failed to restart nginx. Reason: $(nginx -t 2>&1)"; exit 1; }

CERT_DIR=/etc/letsencrypt/live/$SERVER_ADDRESS
if [ "$IS_HTTPS" = "TRUE" ] && [ ! -d "$CERT_DIR" ] ; then
  echo "Initialising certbot"
  APPLY_URL="-d $SERVER_ADDRESS"
  if [ "$IS_HTTPS_WILDCARD" = "TRUE" ]; then
    APPLY_URL="$APPLY_URL -d *.$SERVER_ADDRESS"
  fi

  if [ "$IS_HTTPS_WILDCARD" = "TRUE" ]; then
    APPLY_URL="$APPLY_URL -d www.*.$SERVER_ADDRESS"
  else
    APPLY_URL="$APPLY_URL -d www.$SERVER_ADDRESS"
  fi

  if [ "$IS_HTTPS_WILDCARD" = "TRUE" ]; then
    $CERTBOT_PATH certonly --manual --manual-auth-hook /certbot-dns-auth-hook.sh --manual-cleanup-hook /certbot-dns-cleanup-hook.sh --preferred-challenges dns $APPLY_URL --noninteractive --no-eff-email --email $HTTPS_EMAIL --agree-tos
    sed -i '/^[ \t]*# listen 443 ssl http2;/c\
    listen 443 ssl http2;\
    listen [::]:443 ssl http2;\
    ssl_certificate /etc/letsencrypt/live/'"$SERVER_ADDRESS"'/fullchain.pem;\
    ssl_certificate_key /etc/letsencrypt/live/'"$SERVER_ADDRESS"'/privkey.pem;\
    include /etc/letsencrypt/options-ssl-nginx.conf;\
    ssl_dhparam /etc/letsencrypt/ssl-dhparams.pem;' $SITE_FILE
  else
    $CERTBOT_PATH --nginx $APPLY_URL --redirect --noninteractive --no-eff-email --email $HTTPS_EMAIL --agree-tos -w $INSTALL_PATH/www
  fi
  service nginx restart || { echo "Failed to restart nginx. Reason: $(nginx -t 2>&1)"; exit 1; }
elif [ "$IS_HTTPS" = "TRUE" ] && [ -d "$CERT_DIR" ] ; then
  echo "Found existing certificates. Installing"
  if [ "$IS_HTTPS_WILDCARD" = "TRUE" ] || [ "$SELF_CERTIFICATES" = "TRUE" ]; then
    sed -i '/^[ \t]*# listen 443 ssl http2;/c\
    listen 443 ssl http2;\
    listen [::]:443 ssl http2;\
    ssl_certificate /etc/letsencrypt/live/'"$SERVER_ADDRESS"'/fullchain.pem;\
    ssl_certificate_key /etc/letsencrypt/live/'"$SERVER_ADDRESS"'/privkey.pem;\
    include /etc/letsencrypt/options-ssl-nginx.conf;' $SITE_FILE
  else
    printf "1,2\n1\n" | $CERTBOT_PATH --nginx
  fi
  service nginx restart || { echo "Failed to restart nginx. Reason: $(nginx -t 2>&1)"; exit 1; }
fi

# max_connections is given here, not only by jaaql.sql's ALTER SYSTEM: that takes effect at the next restart, so a fresh
# cluster (a first boot, a release that wipes the database) ran at the default 100, which JAAQL's pools fill on their own.
# log_error_verbosity=terse: PostgreSQL's own log, the container's output (a box's journal), writes a failed statement's
# ERROR line and its STATEMENT, and no longer its DETAIL, HINT, QUERY or CONTEXT, which quote the values it refused
# (Key (email)=(...), Failing row contains (...)), the statement a procedure EXECUTEd and a deadlock's statements; the client
# still gets every field of the error, and JAAQL's own log names the constraint, table and column and where in a procedure it
# failed (jaaql/utilities/logged_errors.py). log_lock_waits=on: a statement that waits for a lock longer than
# deadlock_timeout (1 s) is logged with its STATEMENT, so the other statement of a deadlock is named again whenever it had
# waited that long. Given on the command line, which no setting in postgresql.conf or postgresql.auto.conf outranks, so they
# hold on a data directory an older image made as on a new one: the image never rewrites those files
docker-entrypoint.sh postgres -c max_connections=300 -c log_error_verbosity=terse -c log_lock_waits=on $(sh /pg_dev_settings.sh) &

# PID 1 is this shell, so the kernel discards any signal whose disposition is still the default:
# a `docker stop` therefore waited out the full grace period and SIGKILLed the container, taking
# postgres down uncleanly. Trap both the image's STOPSIGNAL and SIGTERM and shut the cluster down.
# Gunicorn is stopped with TERM, not QUIT: a background child of a non-interactive shell has INT and
# QUIT set to ignored, so a QUIT here would leave the wait below hanging until docker's kill.
JAAQL_GUNICORN_PID=""

stop_jaaql() {
  trap '' INT TERM
  if [ -n "$JAAQL_GUNICORN_PID" ]; then
    kill -TERM "$JAAQL_GUNICORN_PID" 2>/dev/null || true
    wait "$JAAQL_GUNICORN_PID" 2>/dev/null || true
  fi
  su postgres -c "/usr/lib/postgresql/$PG_MAJOR/bin/pg_ctl -D $PG_DATA_DIR -m fast -w -t 30 stop" || exit 1
  exit 0
}

trap stop_jaaql INT TERM

# Before any service connects. A cluster this boot initialised was made by this image's C library, and its
# databases get this image's plpgsql_check
if [ "$WAS_EMPTY" != "true" ]; then
  refresh_collation_versions
  update_plpgsql_check
fi
install_audit_trail

(
	echo "TZ=$TZ"
	echo "PATH=/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin"
) | /usr/bin/crontab -

if [ "$IS_HTTPS" = "TRUE" ] ; then
  if [ "$SELF_CERTIFICATES" = "TRUE" ] ; then
    echo "Skipping certbot renewal as certificates provided by user"
  elif [ "$PIGGYBACK_LETSENCRYPT" = "TRUE" ] ; then
    echo "Skipping certbot renewal as piggybacking implementation"
  else
    # Do NOT run `certbot renew --dry-run` here. Certbot 5.x's nginx plugin
    # writes ACME-challenge blocks into /etc/nginx/conf.d/jaaql.conf during a
    # dry-run and never rolls them back; reset_app.sh's set_web_config then
    # consumes that corrupted input and emits a config without
    # `listen 443 ssl;`, breaking HTTPS until manual recovery.
    (/usr/bin/crontab -l 2>/dev/null; echo "0 0,12 * * * flock -n /var/run/certbot.lock $CERTBOT_PATH renew -q") | /usr/bin/crontab -
  fi
fi

cd $INSTALL_PATH
export PYTHONPATH=.

if [ "$JAAQL_DEBUGGING" = "TRUE" ] ; then
  export PYTHONUNBUFFERED=TRUE
fi

if [ "$SKIP_EMAIL_SERVICE" = "TRUE" ]; then
	echo "Skipping email service (SKIP_EMAIL_SERVICE=TRUE)"
elif [ -f /pki/ca.cert.pem ]; then
	echo "Starting patch_ems.py with IGNORE_CERTS=TRUE"
	IGNORE_CERTS=TRUE $PY_PATH /JAAQL-middleware-python/jaaql/email/patch_ems.py > $LOG_FILE_EMAILS 2>&1 &
else
	$PY_PATH /JAAQL-middleware-python/jaaql/email/patch_ems.py > $LOG_FILE_EMAILS 2>&1 &
fi
$PY_PATH /JAAQL-middleware-python/jaaql/services/patch_mms.py > $LOG_FILE_MIGRATIONS 2>&1 &
$PY_PATH /JAAQL-middleware-python/jaaql/services/patch_shared_var_service.py > $LOG_FILE_SHARED_VAR_SERVICE 2>&1 &

echo "from jaaql.patch import monkey_patch" >> wsgi_patch.py
echo "monkey_patch()" >> wsgi_patch.py
echo "from wsgi import build_app" >> wsgi_patch.py

if [ -z "${GUNICORN_WORKERS}" ]; then
  GUNICORN_WORKERS="5"
fi

if [ -z "${GUNICORN_TIMEOUT}" ]; then
  GUNICORN_TIMEOUT="10"
fi

echo "workers = ${GUNICORN_WORKERS}" | cat - /JAAQL-middleware-python/docker/gunicorn_config.py > /JAAQL-middleware-python/docker/gunicorn_config.py.tmp
mv /JAAQL-middleware-python/docker/gunicorn_config.py.tmp /JAAQL-middleware-python/docker/gunicorn_config.py
echo "timeout = ${GUNICORN_TIMEOUT}" | cat - /JAAQL-middleware-python/docker/gunicorn_config.py > /JAAQL-middleware-python/docker/gunicorn_config.py.tmp
mv /JAAQL-middleware-python/docker/gunicorn_config.py.tmp /JAAQL-middleware-python/docker/gunicorn_config.py

cp -n /JAAQL-middleware-python/docker/generate_jwks.py generate_jwks.py
$PY_PATH generate_jwks.py

if [ "${USE_EASYAUTH}" != "TRUE" ]; then
  CN_VALUE="jaaql-key-$(echo "$SERVER_ADDRESS" | cut -c1-54)"
  openssl req -new -x509 -key /tmp/client_key.pem -out /tmp/client_cert.pem -days 3650 -subj "/CN=$CN_VALUE"
fi

if [ $WAS_EMPTY = "true" ]; then
  until psql -U "postgres" -d "postgres" -c "select 1" > /dev/null 2>&1; do
    echo "Waiting for postgres server"
    sleep 1
  done

  for sql_file in /docker-entrypoint-initdb.d/*.sql; do
    psql -U postgres -d postgres -f $sql_file
  done
fi

until psql -U "postgres" -d "jaaql" -c "select 1" > /dev/null 2>&1; do
  echo "Waiting for JAAQL db"
  sleep 1
done

if [ -f "$PG_DATA_DIR/.jaaql_needs_post_upgrade_analyze" ]; then
  echo "Rebuilding planner statistics missing after the postgres major upgrade (in background)"
  (su postgres -c "vacuumdb --all --analyze-in-stages --missing-stats-only" && rm -f $PG_DATA_DIR/.jaaql_needs_post_upgrade_analyze) &
fi

while :
do
  $GUNICORN_PATH -p app.pid --bind unix:jaaql.sock -m 777 --config /JAAQL-middleware-python/docker/gunicorn_config.py --access-logformat '%(h)s %(l)s %(u)s %(t)s "%(r)s" %(s)s %(b)s "%(f)s" "%(M)sms"' --access-logfile $ACCESS_LOG_FILE --log-file $LOG_FILE --capture-output --log-level info 'wsgi_patch:build_app()' &
  JAAQL_GUNICORN_PID=$!
  wait "$JAAQL_GUNICORN_PID"
  JAAQL_GUNICORN_PID=""
  chmod +777 /JAAQL-middleware-python/base_reboot.sh
  /JAAQL-middleware-python/base_reboot.sh
  replace_config
  if [ -f "reboot.sh" ] ; then
    chmod +777 reboot.sh
    ./reboot.sh
  fi
  touch has_restarted
  if [ -f "DO_EXIT" ] ; then
    break
  fi
done
