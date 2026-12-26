FROM python:3.12-slim@sha256:df5f432ededef71dda688441d1e57f631b2427541ac6cce5cf65da41745d3f76
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 TMPDIR=/tmp
WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir --no-deps -r requirements.txt \
    && groupadd --gid 1000 vwadmin \
    && useradd --uid 1000 --gid 1000 --no-create-home --shell /usr/sbin/nologin vwadmin
COPY app.py admin_parser.py backup.py security.py vw-decrypt.py ./
COPY backup_core ./backup_core
COPY templates ./templates
COPY static ./static
EXPOSE 8090
USER 1000:1000
CMD ["gunicorn", "-w", "1", "--threads", "8", "-b", "127.0.0.1:8090", "--timeout", "600", "--access-logfile", "-", "--error-logfile", "-", "app:app"]