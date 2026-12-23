FROM python:3.11-slim

WORKDIR /app

COPY ./color_grade .
COPY ./utils ./utils

RUN pip install --no-cache-dir -r ./utils/requirements.txt \
    && pip install --no-cache-dir -r requirements.txt

CMD ["python", "-u", "color_grade.py"]
