# Use official Python image
FROM python:3.11-slim

# Set working directory
WORKDIR /app

# Copy requirements if you have them
COPY requirements.txt .

# Install dependencies (if you have requirements.txt)
RUN pip install --no-cache-dir -r requirements.txt

# todo: use mounts instead of copying - for dev, for prod baking-in is right

# Copy your script
COPY backend.py .
COPY daily_digest.py .
# COPY log.ini .
COPY logging_config.py .

# COPY secrets/stats_session.session.enc .

COPY csv_saver/ ./csv_saver/
COPY database_saver/ ./database_saver/
COPY storage_client/ ./storage_client/
COPY aitools/ ./aitools/
COPY api/ ./api/
COPY db/ ./db/
COPY metrics/ ./metrics/
COPY environment/ ./environment/
COPY synchronizer/ ./synchronizer/
COPY telegram/ ./telegram/

# Migrations (run by the `migrate` service in docker-compose.prod.yml)
COPY alembic.ini .
COPY alembic/ ./alembic/

# Run script once when container starts
# CMD ["python", "channel_stats.py"]
EXPOSE 8001

# , "--log-config", "logging_config.py"
CMD ["gunicorn", "--bind", "0.0.0.0:8001", "-k", "uvicorn.workers.UvicornWorker", "backend:app"]
