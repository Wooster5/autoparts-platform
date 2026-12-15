FROM python:3.11-slim
WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY services services
ARG SERVICE
RUN case "$SERVICE" in catalog|inventory|delivery) ;; *) exit 1 ;; esac
ENV SERVICE=$SERVICE PYTHONDONTWRITEBYTECODE=1
USER 10001
EXPOSE 8000
CMD ["uvicorn", "services.standalone:app", "--host", "0.0.0.0", "--port", "8000"]
