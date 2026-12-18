# FILE_BUILD: bld-20261218T1330Z-9c0d1e2f | Dockerfile
FROM python:3.12-alpine

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1

RUN apk add --no-cache tzdata

WORKDIR /app
COPY src/ /app/src/
COPY run.sh /run.sh
RUN chmod a+x /run.sh

EXPOSE 8099

CMD ["/run.sh"]
# BUILD_END: bld-20261218T1330Z-9c0d1e2f | Dockerfile | Home Assistant OS local add-on container
