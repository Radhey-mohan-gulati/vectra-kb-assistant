FROM python:3.13-slim

WORKDIR /app
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY app ./app
COPY kb ./kb
COPY static ./static

# Keys come from the environment at run time, never baked into the image.
RUN useradd --create-home appuser
USER appuser

EXPOSE 8040
HEALTHCHECK CMD python -c "import urllib.request; urllib.request.urlopen('http://localhost:8040/health')"
CMD ["uvicorn", "app.api:app", "--host", "0.0.0.0", "--port", "8040", "--workers", "2"]
