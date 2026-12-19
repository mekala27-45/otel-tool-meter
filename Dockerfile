FROM python:3.12-slim

WORKDIR /app
COPY . .

CMD ["python", "-m", "otel_tool_meter.benchmark"]
