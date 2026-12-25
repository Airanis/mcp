# The sandbox of the "code" server: Python and its libraries, no network (see ../docker-compose.example.yml).
FROM python:3.12.16-slim@sha256:df5f432ededef71dda688441d1e57f631b2427541ac6cce5cf65da41745d3f76
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
RUN apt-get update && apt-get install -y --no-install-recommends fonts-dejavu-core && rm -rf /var/lib/apt/lists/*
COPY requirements.lock /sandbox/
RUN pip install --no-cache-dir --require-hashes -r /sandbox/requirements.lock
COPY runner.py launch.py /sandbox/
# Starts as root to give each run its own account; the runs themselves have no right at all.
CMD ["python", "-I", "/sandbox/runner.py"]
