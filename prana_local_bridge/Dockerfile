# FILE_BUILD: bld-20261229T1610Z-6c4e8a2f | prana_local_bridge/Dockerfile
FROM python:3.12-alpine

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1

RUN apk add --no-cache tzdata py3-cryptography

WORKDIR /app
COPY config.yaml /app/config.yaml
COPY src/ /app/src/
COPY run.sh /run.sh
RUN chmod a+x /run.sh

EXPOSE 8099

CMD ["/run.sh"]
# BUILD_END: bld-20261229T1610Z-6c4e8a2f | prana_local_bridge/Dockerfile | install py3-cryptography for Ed25519 controller verification
