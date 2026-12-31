FROM python:3.13-slim-bookworm

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1

WORKDIR /usr/src/app

RUN groupadd --system app \
    && useradd --system --gid app --no-create-home app \
    && mkdir -p /data /config \
    && chown app:app /data

COPY requirements.txt ./
RUN pip install --no-cache-dir -r requirements.txt

COPY luxmed_sniper.py ./

USER app
WORKDIR /data

ENTRYPOINT ["python3", "/usr/src/app/luxmed_sniper.py"]
CMD ["-c", "/config/luxmed_sniper.yaml", "-d", "1800"]
