# Build from the repo root:  docker build -f Docker/Dockerfile -t patient-harm .
# Run with config mounted (it is never baked in; see .dockerignore):
#   docker run --rm -v "$PWD/configs/config.json:/app/configs/config.json:ro" patient-harm list-items
FROM python:3.12-slim-bookworm

# msodbcsql18: the item bank will be read from SQL Server (ItemBank:Source "sqlserver").
RUN apt-get update \
 && apt-get install -y --no-install-recommends curl gnupg ca-certificates \
 && curl -fsSL https://packages.microsoft.com/keys/microsoft.asc | gpg --dearmor -o /usr/share/keyrings/microsoft-prod.gpg \
 && curl -fsSL https://packages.microsoft.com/config/debian/12/prod.list > /etc/apt/sources.list.d/mssql-release.list \
 && apt-get update \
 && ACCEPT_EULA=Y apt-get install -y --no-install-recommends msodbcsql18 unixodbc \
 && rm -rf /var/lib/apt/lists/*

WORKDIR /app
COPY requirements.txt /tmp/requirements.txt
RUN pip install --no-cache-dir -r /tmp/requirements.txt

# src/'s contents become /app, so imports are `from utils...`, never `from src...`.
COPY src/ /app/
COPY configs/ /app/configs/
RUN rm -f /app/configs/config.Dev.json
COPY data/raw/synthetic/ /app/data/raw/synthetic/
COPY Docker/entrypoint.sh /app/entrypoint.sh
RUN chmod +x /app/entrypoint.sh

ENTRYPOINT ["/app/entrypoint.sh"]
CMD ["list-items"]
