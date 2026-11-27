# Imagem oficial do Playwright: já traz o Chromium e as dependências do sistema
FROM mcr.microsoft.com/playwright/python:v1.49.0-noble

RUN apt-get update \
 && apt-get install -y --no-install-recommends ffmpeg fonts-inter fonts-jetbrains-mono fonts-noto-color-emoji \
 && rm -rf /var/lib/apt/lists/*

WORKDIR /app
COPY requirements.txt requirements-dev.txt ./
RUN pip install --no-cache-dir -r requirements-dev.txt

COPY . .
RUN mkdir -p /app/data/media && chown -R pwuser:pwuser /app/data
USER pwuser

ENV PYTHONUNBUFFERED=1
EXPOSE 8000
HEALTHCHECK --interval=30s --timeout=5s CMD python -c "import urllib.request; urllib.request.urlopen('http://localhost:8000/saude')"
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000"]
