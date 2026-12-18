FROM python:3.11-slim

WORKDIR /app

RUN apt-get update && apt-get install -y --no-install-recommends git && rm -rf /var/lib/apt/lists/*

COPY pyproject.toml setup.py README.md ./
COPY specguard ./specguard

RUN pip install --no-cache-dir -e .

EXPOSE 3000

CMD ["specguard", "demo", "--host", "0.0.0.0", "--port", "3000"]
