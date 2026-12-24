# Dockerfile tuỳ chọn — dùng khi chạy local bằng Docker hoặc deploy lên VPS.
# Render Blueprint (render.yaml) dùng runtime python trực tiếp, không cần file này.
FROM python:3.12-slim

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PORT=8080 \
    DATA_DIR=/app/data

WORKDIR /app

COPY requirements.txt ./
RUN pip install --no-cache-dir -r requirements.txt

COPY app ./app

RUN mkdir -p /app/data
VOLUME ["/app/data"]
EXPOSE 8080

CMD ["python", "-m", "app.main"]
