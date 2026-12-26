FROM python:3.13-slim
WORKDIR /app
ENV PYTHONUNBUFFERED=1 DATA_DIR=/data
RUN mkdir -p /data
COPY server.py .
COPY public ./public
EXPOSE 8000
CMD ["python", "server.py"]
