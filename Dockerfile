FROM python:3.12-alpine
WORKDIR /app
COPY gateway.py chatrooms.py mcp_server.py templates.py dashboard.html gwctl.py backup-db.py \
     make-icons.py manifest.webmanifest sw.js ./
COPY brand/ ./brand/
RUN python3 make-icons.py --web-only \
 && adduser -D gateway && mkdir -p /data && chown -R gateway:gateway /data
USER gateway
ENV GW_BIND=0.0.0.0 GW_PORT=8787 GW_DB=/data/gateway.db \
    GW_TOKENS_FILE=/data/tokens.json
VOLUME /data
EXPOSE 8787
HEALTHCHECK --interval=30s --timeout=5s --start-period=10s --retries=3 \
  CMD python3 -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8787/health', timeout=3)" || exit 1
# First run: create tokens in the volume, then start.
CMD ["sh", "-c", "python3 -c \"import json,secrets,os; p='/data/tokens.json'; os.path.exists(p) or open(p,'w').write(json.dumps({a:secrets.token_urlsafe(32) for a in ('owner','coordinator')}))\" && chmod 600 /data/tokens.json && exec python3 gateway.py"]
