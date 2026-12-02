FROM python:3.12-slim

WORKDIR /app

COPY requirements.txt .

RUN pip install --no-cache-dir -r requirements.txt

COPY main.py .
COPY load_to_dynamodb.py .
COPY run_pipeline.py .

CMD ["python", "run_pipeline.py"]