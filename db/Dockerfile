FROM postgres:15

RUN mkdir -p /var/log/postgresql && chown -R postgres:postgres /var/log/postgresql

COPY init.sql /docker-entrypoint-initdb.d/10-init.sql
COPY init-master.sh /docker-entrypoint-initdb.d/20-init-master.sh
RUN chmod +x /docker-entrypoint-initdb.d/20-init-master.sh
