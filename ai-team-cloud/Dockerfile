FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1

WORKDIR /app

COPY requirements.txt .
RUN python -m pip install --no-cache-dir -r requirements.txt \
    && python -m pip check

COPY main.py test_orchestrator.py ./
RUN python -m compileall -q main.py test_orchestrator.py \
    && python -m unittest -v test_orchestrator

RUN useradd --system --uid 10001 --create-home appuser
USER 10001:10001

EXPOSE 10000

CMD ["sh", "-c", "uvicorn main:app --host 0.0.0.0 --port ${PORT:-10000}"]
