FROM python:3.12-slim

# libgomp1 = OpenMP, krävs av LightGBM
RUN apt-get update && apt-get install -y --no-install-recommends libgomp1 \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY *.py config.toml README.md ./

# auto var 15:e minut (gör bara det som behövs just då)
CMD ["sh", "-c", "while true; do python v85.py auto; sleep 900; done"]
