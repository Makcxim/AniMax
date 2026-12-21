FROM python:3.12-slim
WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY animax.py .
COPY static ./static
ENV ANIMAX_HOST=0.0.0.0 ANIMAX_DATA_DIR=/data
VOLUME /data
EXPOSE 8790
CMD ["python", "animax.py"]
