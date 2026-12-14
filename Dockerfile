FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1

WORKDIR /app

COPY pyproject.toml requirements.txt README.md ./
COPY src ./src
COPY scripts ./scripts
COPY data/policy ./data/policy
COPY data/sample_invoices ./data/sample_invoices

RUN pip install --upgrade pip && \
    pip install --no-cache-dir -r requirements.txt && \
    pip install --no-cache-dir --no-deps -e . && \
    python scripts/generate_synthetic_data.py

EXPOSE 8000 8501

# Default starts FastAPI; override command for Streamlit or use docker-compose.yml
CMD ["uvicorn", "invoice_auditor.api.main:app", "--host", "0.0.0.0", "--port", "8000"]
