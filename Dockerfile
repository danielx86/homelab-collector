FROM python:3.13-slim

ARG SUPERCRONIC_VERSION=v0.2.52
ARG SUPERCRONIC_SHA256=e618162b8c48b42027460defcfebf68349011c99c65e263a9965623a035be48f

RUN apt-get update \
 && apt-get install -y --no-install-recommends git ca-certificates curl openssh-client tzdata \
 && curl -fsSLo /usr/local/bin/supercronic \
      "https://github.com/aptible/supercronic/releases/download/${SUPERCRONIC_VERSION}/supercronic-linux-amd64" \
 && echo "${SUPERCRONIC_SHA256}  /usr/local/bin/supercronic" | sha256sum -c - \
 && chmod +x /usr/local/bin/supercronic \
 && apt-get purge -y curl && apt-get autoremove -y && rm -rf /var/lib/apt/lists/*

WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY collector ./collector
COPY docker ./docker
COPY config.example.yaml ./

ARG APP_UID=568
RUN groupadd -g ${APP_UID} apps && useradd -u ${APP_UID} -g ${APP_UID} -m collector
USER collector
ENV PYTHONUNBUFFERED=1 TZ=America/Chicago
EXPOSE 8765
ENTRYPOINT ["/app/docker/entrypoint.sh"]
