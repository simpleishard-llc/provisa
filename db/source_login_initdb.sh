# REQ-2387: the source login on first init, after init.sql (the postgres entrypoint runs its
# scripts in name order and sources a .sh file). db/source_login.sql takes the schemas the sources
# are given as its psql variable source_schemas; docker-compose.core.yml sets it in
# PROVISA_SOURCE_LOGIN_SCHEMAS, the same value postgres-source-login passes at every start.
psql -X -q -v ON_ERROR_STOP=1 -U "$POSTGRES_USER" -d "$POSTGRES_DB" \
  -v "$PROVISA_SOURCE_LOGIN_SCHEMAS" -f /source_login.sql
