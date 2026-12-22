# FILE_BUILD: bld-20261222T1500Z-4b8d2f1a | prana_local_bridge/Dockerfile
FROM python:3.12-alpine

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1

RUN apk add --no-cache tzdata

WORKDIR /app
COPY config.yaml /app/config.yaml
COPY src/ /app/src/
COPY run.sh /run.sh
RUN chmod a+x /run.sh

EXPOSE 8099

CMD ["/run.sh"]
# BUILD_END: bld-20261222T1500Z-4b8d2f1a | prana_local_bridge/Dockerfile | copy config.yaml into container for ADDON_VERSION
