FROM python:3.12-slim
RUN apt-get update && apt-get install -y --no-install-recommends ffmpeg git && rm -rf /var/lib/apt/lists/*
WORKDIR /app
RUN pip install --no-cache-dir torch torchaudio --index-url https://download.pytorch.org/whl/cpu
RUN pip install --no-cache-dir "gigaam @ git+https://github.com/salute-developers/GigaAM"
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY bot.py access.py demo.py claude.py report.py transcribe.py jobs.py web.py index.html ./
ENV PYTHONUNBUFFERED=1 HF_HOME=/models WHISPER_CACHE=/models DATA_DIR=/app/data
CMD ["python", "bot.py"]
