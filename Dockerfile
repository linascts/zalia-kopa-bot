FROM python:3.12-slim
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 ZKBOT_DATA_DIR=/data TZ=Europe/Vilnius
WORKDIR /app
COPY pyproject.toml README.md ./
COPY zkbot ./zkbot
RUN pip install --no-cache-dir .
EXPOSE 8080
CMD ["python", "-m", "zkbot", "web", "--host", "0.0.0.0", "--port", "8080"]
