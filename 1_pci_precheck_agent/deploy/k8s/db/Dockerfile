# The cluster's database image: Postgres 16 + pgvector, loaded with a snapshot of the local database (reviews,
# the PCI DSS standard and playbook chunks with their embeddings). deploy/k8s/up.ps1 writes snapshot.sql.gz with
# pg_dump, builds this image and loads it into kind.
#
# The snapshot holds the licensed PCI DSS text: this image is only ever loaded into the local kind cluster,
# never pushed to a registry, and snapshot.sql.gz is in .gitignore.
#
# Postgres runs /docker-entrypoint-initdb.d in name order, only when its volume is empty (the first start;
# the StatefulSet's volume keeps the data after that):
#   00_roles.sh             the roles the snapshot's row-level security policies name (pg_dump never copies roles)
#   snapshot.sql.gz         the tables, views, policies and data
#   zz_readers.sh           the read-only users (analytics_reader, grafana_reader) and the view owners
FROM pgvector/pgvector:pg16
COPY 00_roles.sh /docker-entrypoint-initdb.d/
COPY snapshot.sql.gz /docker-entrypoint-initdb.d/
COPY zz_readers.sh /docker-entrypoint-initdb.d/
