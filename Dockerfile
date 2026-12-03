# ApoCorp Soft-Serve backend (Django API) — one image for any AWS service: ECS Fargate (recommended), App Runner,
# Elastic Beanstalk (Docker) or an EC2 server. Settings come from environment variables (see config/settings.py);
# nothing secret is inside the image.
#
#   docker build -t softserve-api ./backend
#   docker run -p 8000:8000 --env-file my.env softserve-api
FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1

WORKDIR /app

# packages first, so a code change does not reinstall them
COPY requirements.txt .
RUN pip install -r requirements.txt

COPY . .
# the Django admin's styles and scripts, collected into the image and served by WhiteNoise (a throw-away key is
# needed only to load the settings for this step; it is never used when the app runs)
RUN SECRET_KEY=collectstatic-only-never-used-at-runtime-0000000000 DEBUG=0 python manage.py collectstatic --noinput -v 0 \
    && sed -i 's/\r$//' start-server.sh \
    && chmod +x start-server.sh \
    && useradd --create-home --uid 10001 appuser \
    && chown -R appuser /app
USER appuser

EXPOSE 8000
HEALTHCHECK --interval=30s --timeout=5s --start-period=40s --retries=3 \
  CMD python -c "import urllib.request,sys; sys.exit(0 if urllib.request.urlopen('http://127.0.0.1:8000/api/health/', timeout=4).status == 200 else 1)"

CMD ["./start-server.sh"]
