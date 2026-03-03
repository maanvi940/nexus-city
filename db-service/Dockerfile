FROM python:3.11-slim

RUN apt-get update && apt-get install -y --no-install-recommends \
    gcc g++ \
    libgdal-dev \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY . .

# Data directory for SUMO .net.xml output
RUN mkdir -p /data
ENV SUMO_NET_PATH=/data/noida_gzb.net.xml

CMD ["python", "ingest_network.py"]
