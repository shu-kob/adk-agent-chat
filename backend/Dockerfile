# Cloud Run デプロイ用 軽量 Dockerfile (backend/Dockerfile)
FROM python:3.11-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PORT=8080

WORKDIR /app

# 依存パッケージのインストール (テスト用パッケージも含め requirements.txt からキャッシュなしで導入)
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

# アプリケーションコードのコピー (.dockerignore により .env / .venv 等は除外)
COPY . .

EXPOSE 8080

# Cloud Run の PORT 環境変数に対応して Uvicorn を起動
CMD ["sh", "-c", "exec uvicorn main:app --host 0.0.0.0 --port ${PORT:-8080}"]
