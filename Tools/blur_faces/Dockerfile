FROM python:3.11-slim

RUN apt-get update \
    && apt-get install -y --no-install-recommends libglib2.0-0 \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app

COPY ./blur_faces .
COPY ./utils ./utils
COPY ./models/face_detection_yunet_2023mar.onnx ./models/face_detection_yunet_2023mar.onnx

RUN pip install --no-cache-dir -r ./utils/requirements.txt \
    && pip install --no-cache-dir -r requirements.txt

CMD ["python", "-u", "blur_faces.py"]
