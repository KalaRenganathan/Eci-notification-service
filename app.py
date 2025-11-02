# -*- coding: utf-8 -*-
import os
import logging
import hashlib
from flask import Flask, jsonify, request, abort, Response
from src.mailer import render_order_email, send_email
from prometheus_client import generate_latest, CONTENT_TYPE_LATEST
from pythonjsonlogger import jsonlogger

# ------------------------------------------------------------------------------
# App & JSON logging setup
# ------------------------------------------------------------------------------
app = Flask(__name__)

LOG_LEVEL = os.getenv("LOG_LEVEL", "INFO")
ENV_NAME = os.getenv("ENV", "local")
LOG_HASH_SALT = os.getenv("LOG_HASH_SALT", "dev-salt")
# Custom JSON format + key renames (pretty, tool-friendly)
fmt = "%(asctime)s %(levelname)s %(message)s %(name)s %(service)s %(env)s %(request_id)s %(event)s %(http_method)s %(http_path)s %(http_status)s %(duration_ms)s %(queue)s %(routing_key)s %(order_id_hash)s %(to_hash)s"
formatter = jsonlogger.JsonFormatter(
    fmt,
    rename_fields={
        "asctime": "timestamp",
        "levelname": "level",
        "name": "logger",
        "message": "message"
    },
    datefmt="%Y-%m-%dT%H:%M:%S%z"
)
handler = logging.StreamHandler()
# Keep formatter minimal; downstream (Loki/ELK) can enrich further
handler.setFormatter(jsonlogger.JsonFormatter())
root = logging.getLogger()
root.setLevel(LOG_LEVEL)
root.handlers.clear()
root.addHandler(handler)

def hash_safe(value: str) -> str:
    """PII-safe short hash for emails/order ids etc."""
    if not value:
        return ""
    return hashlib.sha256((LOG_HASH_SALT + value).encode("utf-8")).hexdigest()[:16]

@app.before_request
def _before():
    # Correlation id per request (prefer client-sent)
    rid = request.headers.get("X-Request-ID")
    if not rid:
        # 16-hex request id
        rid = os.urandom(8).hex()
    # Stash on flask.g via request context
    request.request_id = rid

@app.after_request
def _after(response):
    # Lightweight HTTP access log (no PII)
    logging.getLogger("notification").info(
        "http_request",
        extra={
            "event": "http.request",
            "service": "notification",
            "env": ENV_NAME,
            "request_id": getattr(request, "request_id", None),
            "http_method": request.method,
            "http_path": request.path,
            "http_status": response.status_code,
        },
    )
    return response

# ------------------------------------------------------------------------------
# Config (env)
# ------------------------------------------------------------------------------
SMTP_HOST = os.getenv("SMTP_HOST", "mailhog")
SMTP_PORT = int(os.getenv("SMTP_PORT", "1025"))
# Allow either var name; prefer MAIL_FROM, fallback to FROM_ADDR
MAIL_FROM = os.getenv("MAIL_FROM") or os.getenv("FROM_ADDR", "no-reply@eci.local")
WEBHOOK_TOKEN = os.getenv("WEBHOOK_TOKEN", "dev-secret")  # shared secret

# ------------------------------------------------------------------------------
# Routes
# ------------------------------------------------------------------------------
@app.get("/health")   # the only health route
def health():
    return {"status": "ok"}, 200

@app.get("/metrics", endpoint="metrics")
def metrics():
    data = generate_latest()
    return Response(response=data, mimetype=CONTENT_TYPE_LATEST)

@app.post("/test-send")
def test_send():
    try:
        p = request.get_json(force=True) or {}
        html = render_order_email(p)
        to_addr = (p.get("customer") or {}).get("email")
        if not to_addr:
            return {"error": "customer.email required"}, 400
        subj = f"Order {p.get('orderNumber','N/A')} confirmed"
        send_email(SMTP_HOST, SMTP_PORT, MAIL_FROM, to_addr, subj, html)

        logging.getLogger("notification").info(
            "email_sent",
            extra={
                "event": "email.sent",
                "service": "notification",
                "env": ENV_NAME,
                "request_id": getattr(request, "request_id", None),
                "to_hash": hash_safe(to_addr),
                "order_id_hash": hash_safe(str(p.get("orderNumber"))),
                "route": "test-send",
            },
        )
        return {"ok": True}, 200
    except Exception as e:
        # Avoid logging raw PII; exception stack goes to JSON logger
        app.logger.exception("test-send failed")
        return {"error": str(e)}, 500

# demo idempotency (use a DB/Redis in real apps)
_seen = set()

@app.post("/order-confirmed")
def order_confirmed():
    # 1) simple auth
    if request.headers.get("X-Webhook-Token") != WEBHOOK_TOKEN:
        abort(401)

    # 2) parse + idempotency
    p = request.get_json(force=True) or {}
    idem = p.get("idempotencyKey")
    if not idem:
        return {"error": "idempotencyKey required"}, 400
    if idem in _seen:
        logging.getLogger("notification").info(
            "idempotent_duplicate",
            extra={
                "event": "webhook.duplicate",
                "service": "notification",
                "env": ENV_NAME,
                "request_id": getattr(request, "request_id", None),
                "idempotency_key_hash": hash_safe(idem),
            },
        )
        return {"ok": True, "duplicate": True}, 200

    # 3) render + send
    try:
        html = render_order_email(p)
        to_addr = (p.get("customer") or {}).get("email")
        if not to_addr:
            return {"error": "customer.email required"}, 400

        subject = f"Order {p.get('orderNumber','N/A')} confirmed"
        send_email(SMTP_HOST, SMTP_PORT, MAIL_FROM, to_addr, subject, html)
        _seen.add(idem)

        logging.getLogger("notification").info(
            "email_sent",
            extra={
                "event": "email.sent",
                "service": "notification",
                "env": ENV_NAME,
                "request_id": getattr(request, "request_id", None),
                "to_hash": hash_safe(to_addr),
                "order_id_hash": hash_safe(str(p.get("orderNumber"))),
                "idempotency_key_hash": hash_safe(idem),
                "route": "order-confirmed",
            },
        )
        return {"ok": True}, 202
    except Exception as e:
        app.logger.exception("order-confirmed failed")
        _seen.discard(idem)  # allow retry
        return {"error": str(e)}, 500

# ------------------------------------------------------------------------------
# Main
# ------------------------------------------------------------------------------
if __name__ == "__main__":
    # Gunicorn will usually run this module; keeping for local runs
    app.run(host="0.0.0.0", port=8001)
