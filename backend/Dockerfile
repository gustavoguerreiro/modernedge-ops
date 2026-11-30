# Backend image: Python API and ingestion pipeline.
# Same base image as the client's mock systems (Python 3.12, slim Debian).
FROM python:3.12-slim

WORKDIR /srv

# PYTHONDONTWRITEBYTECODE: don't write .pyc files into the image.
# PYTHONUNBUFFERED: print logs immediately so `docker compose logs` is live.
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1

# Install dependencies before copying the code. Docker caches each step, so
# editing the code does not reinstall every library on the next build.
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY app ./app
# Tests ship in the image so they run with exactly the deployed dependencies:
#   docker compose run --rm --no-deps backend pytest
COPY pytest.ini ./
COPY tests ./tests

# Configuration is not baked into the image: Compose mounts .env.example at
# /srv/.env.example and passes overrides as environment variables.

EXPOSE 8000
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000"]
