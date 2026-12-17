FROM python:3.14-slim
WORKDIR /app
COPY requirements.txt .
RUN python -m pip install --no-cache-dir -r requirements.txt && python -m pip check
COPY bot/ bot/
USER nobody
CMD ["python", "-B", "-m", "bot.main"]
