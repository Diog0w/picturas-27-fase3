FROM python:3.11-slim

# ffmpeg/ffprobe and OpenCV runtime isolated in the container
RUN apt-get update \
    && apt-get install -y --no-install-recommends ffmpeg libglib2.0-0 fonts-dejavu-core fonts-noto-core fonts-noto-cjk \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app

COPY ./video .
COPY ./utils ./utils
COPY ./models/face_detection_yunet_2023mar.onnx ./models/face_detection_yunet_2023mar.onnx
RUN pip install --no-cache-dir -r ./utils/requirements.txt
RUN pip install --no-cache-dir -r requirements.txt

CMD [ "python", "-u", "video.py" ]
