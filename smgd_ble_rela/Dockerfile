# SMGD BLE-relä – byggs av Home Assistant själv (config.yaml har ingen image:-rad). rela.mjs är en liten ren
# Node-agent utan beroenden (inbyggd fetch i Node 22). Öppnar ingen port; gör bara utgående HTTP.
#
# Alltid Node 22 på Alpine – inte BUILD_FROM: Home Assistants egen basavbild (s6-overlay som init) ger
# "s6-overlay-suexec: fatal: can only run as pid 1" för en app som startas direkt.
FROM node:22-alpine

ARG BUILD_VERSION=0.0.0

ENV NODE_ENV=production \
    SMGD_BLE_RELA_DATA_DIR=/data

COPY rela.mjs /app/rela.mjs
WORKDIR /app

# Reläet lyssnar inte på något; hälsan är att det haft kontakt med portalen nyligen (rör /data/halsa).
HEALTHCHECK --interval=60s --timeout=10s --start-period=30s --retries=3 CMD ["node", "/app/rela.mjs", "--healthcheck"]

LABEL io.hass.type="addon" \
      io.hass.version="${BUILD_VERSION}" \
      io.hass.name="SMGD BLE-relä" \
      io.hass.description="Outbound relay: SMGD Portal BLE panel to SMGD Home access tools" \
      org.opencontainers.image.title="SMGD BLE-relä" \
      org.opencontainers.image.source="https://github.com/MANNEGARD/smgd-ha-apps"

ENTRYPOINT []
CMD ["node", "/app/rela.mjs"]
