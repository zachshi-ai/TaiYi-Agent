FROM python:3.12-slim AS build
WORKDIR /build
COPY pyproject.toml setup.py README.md LICENSE ./
COPY src/ src/
COPY web/dist/ web/dist/
RUN python -m pip wheel --no-cache-dir --wheel-dir /wheels ".[live]"

FROM python:3.12-slim
ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    TAIYI_HOST=0.0.0.0 \
    TAIYI_PORT=8080 \
    TAIYI_BASE_DIR=/data
RUN groupadd -g 10001 taiyi && useradd --create-home -u 10001 -g taiyi taiyi \
    && install -d -m 0700 -o taiyi -g taiyi /data
COPY --from=build /wheels /wheels
RUN python -m pip install --no-cache-dir --no-index --find-links /wheels 'taiyi[live]' \
    && rm -rf /wheels
USER 10001:10001
WORKDIR /data
VOLUME ["/data"]
EXPOSE 8080
HEALTHCHECK --start-period=15s --interval=15s --timeout=5s --retries=3 \
    CMD ["python", "-c", "import os,urllib.request; urllib.request.build_opener(urllib.request.ProxyHandler({})).open('http://127.0.0.1:' + os.environ['TAIYI_PORT'] + '/healthz', timeout=3).close()"]
ENTRYPOINT ["taiyi"]
CMD ["serve"]
