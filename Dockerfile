
FROM python:3.12-slim

WORKDIR /app

ENV PYTHONUNBUFFERED=1
ENV HF_HOME=/models

COPY backend/requirements.txt ./requirements.txt

RUN pip install --no-cache-dir -r requirements.txt gunicorn \
    && python -m spacy download en_core_web_sm

COPY . .

EXPOSE 10000

CMD ["sh", "-c", "gunicorn --chdir /app -w 1 --threads 4 --bind 0.0.0.0:${PORT:-10000} --timeout 300 backend.app:app"]
