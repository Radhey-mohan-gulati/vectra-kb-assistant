FROM python:3.13-slim

WORKDIR /app
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 PORT=8040

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY app ./app
COPY kb ./kb
COPY static ./static

# Keys come from the environment at run time, never baked into the image.
RUN useradd --create-home appuser && mkdir data && chown appuser data
USER appuser

EXPOSE 8040
HEALTHCHECK CMD python -c "import os, urllib.request; urllib.request.urlopen(f'http://localhost:{os.environ[\"PORT\"]}/live')"
# One worker: the daily limits, saved answers and tickets live inside the process.
CMD ["sh", "-c", "exec uvicorn app.api:app --host 0.0.0.0 --port $PORT --no-access-log"]
