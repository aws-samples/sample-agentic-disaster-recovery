# DR Control Panel - FastAPI + HTMX on ECS Fargate
#checkov:skip=CKV_DOCKER_3:Ensure that a user for the container has been created
FROM public.ecr.aws/docker/library/python:3.12-slim

WORKDIR /app

# Install curl for health checks
RUN apt-get update && apt-get install -y --no-install-recommends curl && \
    rm -rf /var/lib/apt/lists/*

# Install dependencies first for better layer caching
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

# Copy application code
COPY . .

# Create non-root user
RUN useradd -m -u 1000 appuser
USER appuser

ENV PYTHONUNBUFFERED=1
ENV PYTHONDONTWRITEBYTECODE=1

EXPOSE 8000

HEALTHCHECK --interval=30s --timeout=5s --start-period=10s --retries=3 \
    CMD curl -f http://localhost:8000/health || exit 1

# Authentication is stateless: the ALB authenticates against Cognito and injects
# a signed identity header that the app verifies per request (middleware/auth.py).
# There is no in-process session store, so multiple workers and multiple ECS
# tasks are safe. --host 0.0.0.0 binds inside the container only; the boundary is
# the ECS task security group, which admits traffic from the ALB alone.
CMD ["uvicorn", "main:app", "--host", "0.0.0.0", "--port", "8000", "--workers", "2", "--log-level", "info", "--proxy-headers", "--forwarded-allow-ips", "*"]
