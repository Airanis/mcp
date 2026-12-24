# The sandbox of the "code" server: Python and its libraries, no network (see ../docker-compose.example.yml).
FROM python:3.12-slim
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
RUN apt-get update && apt-get install -y --no-install-recommends fonts-dejavu-core && rm -rf /var/lib/apt/lists/*
COPY requirements.txt /sandbox/
RUN pip install --no-cache-dir -r /sandbox/requirements.txt
COPY runner.py launch.py /sandbox/
# Starts as root to give each run its own account; the runs themselves have no right at all.
CMD ["python", "-I", "/sandbox/runner.py"]
