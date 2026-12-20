FROM python:3.12-slim
WORKDIR /workspace
COPY requirements.txt .
RUN python -m pip install --no-cache-dir -r requirements.txt && useradd --create-home --uid 10001 reviewer && mkdir /data && chown reviewer /data
COPY . .
USER reviewer
EXPOSE 8765
ENV PYTHONDONTWRITEBYTECODE=1
CMD ["python", "-m", "uvicorn", "container_app:app", "--host", "0.0.0.0", "--port", "8765", "--no-proxy-headers"]
