# SMGD Home – byggs av Home Assistant själv (ingen image:-rad i config.yaml). Egen bas från Docker Hub i stället för
# Home Assistants s6-bas: den gav "can only run as pid 1" för SMGD Bridge, och appen behöver ingen init.
# Två språk i en avbild: Python (startpunkt och rapportdel, bara standardbiblioteket) och Node (åtkomstdelen).
#  * Båda basavbilderna är låsta med digest (index över alla arkitekturer, amd64 och aarch64), så att bygget ger samma Python och samma Node som provades. De är
#    båda Alpine 3.24 (musl och libstdc++ passar). Nya versioner kräver ett nytt digest här, medvetet och provat: hämta med `docker pull <tagg>` och
#    `docker image inspect <tagg> --format '{{index .RepoDigests 0}}'`, kör sedan nuc/home/smgd-home/prov/samlat.sh.
#  * Node kommer ur node:22-alpine (kopierat: node och libstdc++/libgcc); inget apk, inget npm och inga nedladdningar vid bygget utöver de två avbilderna från Docker Hub.
#  * Åtkomstdelen är ETT färdigt paket (app/tjanster/atkomst/atkomst.mjs, esbuild) byggt ur smgd-infrastructure (se app/tjanster/atkomst/KALLA.json),
#    så inga npm-beroenden behöver hämtas här.
# Koden ligger i app/ (delat/ = kopior från smgd-infrastructure).
FROM node:22-alpine@sha256:1314fb30ec37592d5845e5a160d522c0e680972aa534549940b8d73bde88481a AS node

FROM python:3.13-alpine@sha256:9ef1a599f863231c3d91e941389bfdc4a2d6070557243d54df1a4e57015b960e

ARG BUILD_VERSION=0.0.0
ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1

COPY --from=node /usr/local/bin/node /usr/local/bin/node
COPY --from=node /usr/lib/libstdc++.so.6* /usr/lib/libgcc_s.so.1 /usr/lib/
RUN node --version && ls -l /usr/lib/libstdc++.so.6*

COPY app /app
WORKDIR /app

HEALTHCHECK --interval=60s --timeout=10s --start-period=120s --retries=3 CMD ["python3", "/app/start.py", "--halsa"]

LABEL io.hass.type="addon" \
      io.hass.version="${BUILD_VERSION}" \
      io.hass.name="SMGD Home" \
      io.hass.description="Status report for the machine running Home Assistant, and optional access for Claude Code (off by default)" \
      org.opencontainers.image.title="SMGD Home" \
      org.opencontainers.image.source="https://github.com/MANNEGARD/smgd-ha-apps"

ENTRYPOINT []
CMD ["python3", "-u", "/app/start.py"]
