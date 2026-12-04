FROM python:3.11-slim
WORKDIR /app
COPY requirements.txt .
RUN apt-get update && apt-get install -y --no-install-recommends ffmpeg && rm -rf /var/lib/apt/lists/*
RUN pip install --no-cache-dir -r requirements.txt
COPY . .
# Nunca commitar credencial: vem de secret / env do host
ENV TZ=America/Sao_Paulo
CMD ["python3", "daemon.py"]
