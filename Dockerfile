# 1. Usamos una imagen oficial de Python ligera
FROM python:3.11-slim

# 2. Configuración para que Python no guarde archivos de caché (.pyc) y muestre logs al instante
ENV PYTHONDONTWRITEBYTECODE=1
ENV PYTHONUNBUFFERED=1

# 3. Creamos y nos situamos en la carpeta de trabajo dentro del contenedor
WORKDIR /app

# 3b. curl para el healthcheck y Tesseract (OCR en inglés) para reconocer cartas desde el escáner
RUN apt-get update && apt-get install -y --no-install-recommends curl tesseract-ocr tesseract-ocr-eng && rm -rf /var/lib/apt/lists/*

# 4. Copiamos e instalamos primero las librerías para aprovechar la caché de Docker
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

# 5. Copiamos el resto de los archivos del proyecto (main.py, init_db.py, templates, etc.)
COPY . .

# 6. Exponemos el puerto 8000 donde escuchará FastAPI
EXPOSE 8000

# 6b. Healthcheck de Docker (Coolify usa el suyo si lo activas en el panel)
HEALTHCHECK --interval=10s --timeout=5s --start-period=10s --retries=5 CMD curl -fsS http://localhost:8000/health || exit 1

# 7. Comando para arrancar el servidor web
CMD ["uvicorn", "main:app", "--host", "0.0.0.0", "--port", "8000"]