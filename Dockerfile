# One image for all the servers; the command chooses one: python -m airanis_servers.<name>.
# airanis_mcp (the server base) comes from the harness repository, given as the build context "harness":
#   docker build --build-context harness=../harness -t airanis-mcp .
FROM python:3.12.16-slim@sha256:df5f432ededef71dda688441d1e57f631b2427541ac6cce5cf65da41745d3f76

WORKDIR /app
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
RUN apt-get update && apt-get install -y --no-install-recommends fonts-dejavu-core ffmpeg && rm -rf /var/lib/apt/lists/*

# The harness' packages and ours, locked together (tools/lock.sh).
COPY requirements.lock .
RUN pip install --no-cache-dir --require-hashes -r requirements.lock

COPY --from=harness airanis_harness ./airanis_harness
COPY --from=harness airanis_mcp ./airanis_mcp
COPY airanis_servers ./airanis_servers
COPY texts ./texts
COPY LICENSE NOTICE ./

RUN useradd --system --home /app airanis && mkdir -p /app/tile-cache /app/data && chown airanis /app/tile-cache /app/data
USER airanis
CMD ["python", "-m", "airanis_servers"]
