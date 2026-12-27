FROM node:22-bookworm-slim AS frontend
WORKDIR /build
COPY frontend/package*.json ./
RUN npm ci
COPY frontend/ ./
RUN npm run build

FROM python:3.12-slim-bookworm
WORKDIR /app
ENV PYTHONUNBUFFERED=1
COPY requirements.txt ./
COPY backend/requirements.txt ./backend/requirements.txt
RUN pip install --no-cache-dir -r requirements.txt -r backend/requirements.txt webdriver-manager setuptools
COPY src/ ./src/
COPY backend/auth.py backend/api.py backend/cloudbase.py backend/task_progress.py backend/delivery_guard.py ./backend/
COPY config/config.example.yaml ./config/
COPY --from=frontend /build/dist ./frontend/dist
EXPOSE 8000
CMD ["python", "-m", "uvicorn", "backend.cloudbase:app", "--host", "0.0.0.0", "--port", "8000"]
