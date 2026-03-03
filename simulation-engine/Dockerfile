FROM python:3.11-slim

# Install system dependencies for SUMO (pip-based install)
RUN apt-get update && apt-get install -y --no-install-recommends \
    gcc g++ libxml2-dev libxslt1-dev \
    && rm -rf /var/lib/apt/lists/*

ENV SUMO_HOME=/usr/local/lib/python3.11/site-packages/sumo

WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY . .

# data volume for SUMO network + route files
VOLUME ["/data"]

CMD ["python", "main.py"]
