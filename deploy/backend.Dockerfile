FROM python:3.14-slim
WORKDIR /opt/opsguard/backend
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 HF_HOME=/state/huggingface
COPY backend/requirements-rag.lock.txt ./
RUN pip install --no-cache-dir --index-url https://download.pytorch.org/whl/cpu $(grep '^torch==' requirements-rag.lock.txt) && \
    pip install --no-cache-dir -r requirements-rag.lock.txt
RUN useradd -m -u 10001 opsguard && install -d -o opsguard /state
COPY backend/alembic.ini ./
COPY backend/migrations ./migrations
COPY backend/app ./app
COPY services /opt/opsguard/services
USER opsguard
CMD ["python","-m","uvicorn","app.main:app","--host","0.0.0.0","--port","8000","--workers","1","--proxy-headers"]
