# -*- coding: utf-8 -*-
import os
import json
import time
import signal
import hashlib
import logging
from typing import Optional

import pika
from pythonjsonlogger import jsonlogger
from src.mailer import render_order_email, send_email

# ------------------------------------------------------------------------------
# Config & JSON logging
# ------------------------------------------------------------------------------
ENV = os.getenv("ENV", "local")
LOG_LEVEL = os.getenv("LOG_LEVEL", "INFO")
LOG_HASH_SALT = os.getenv("LOG_HASH_SALT", "dev-salt")

RABBITMQ_URL = os.getenv("RABBITMQ_URL", "amqp://rabbit:rabbit@rabbitmq:5672/eci")
QUEUE_NAME = os.getenv("NOTIFY_QUEUE", "notifications.q")

SMTP_HOST = os.getenv("SMTP_HOST", "mailhog")
SMTP_PORT = int(os.getenv("SMTP_PORT", "1025"))
MAIL_FROM = os.getenv("MAIL_FROM") or os.getenv("FROM_ADDR", "no-reply@eci.local")

# JSON logger to stdout
#_handler = logging.StreamHandler()
#fmt = "%(asctime)s %(levelname)s %(message)s %(name)s %(service)s %(env)s %(request_id)s %(event)s %(queue)s %(routing_key)s %(order_id_hash)s %(to_hash)s"
#h.setFormatter(jsonlogger.JsonFormatter(
  #  fmt,
   # rename_fields={"asctime":"timestamp","levelname":"level","name":"logger","message":"message"},
    #datefmt="%Y-%m-%dT%H:%M:%S%z"
#))
# replace these two lines
# fmt = "...(unused)..."
# h.setFormatter(jsonlogger.JsonFormatter(...))

# with:
# --------------------------------------------------------------------------
# JSON logger to stdout
# --------------------------------------------------------------------------
from pythonjsonlogger import jsonlogger

_handler = logging.StreamHandler()
_formatter = jsonlogger.JsonFormatter(
    "%(asctime)s %(levelname)s %(message)s %(name)s %(service)s %(env)s %(request_id)s %(event)s %(queue)s %(routing_key)s %(order_id_hash)s %(to_hash)s",
    rename_fields={
        "asctime": "timestamp",
        "levelname": "level",
        "name": "logger",
        "message": "message",
    },
    datefmt="%Y-%m-%dT%H:%M:%S%z",
)
_handler.setFormatter(_formatter)

log = logging.getLogger("notification-worker")
log.setLevel(LOG_LEVEL)
log.handlers.clear()
log.addHandler(_handler)

def hash_safe(value: Optional[str]) -> str:
    if not value:
        return ""
    return hashlib.sha256((LOG_HASH_SALT + str(value)).encode("utf-8")).hexdigest()[:16]

# ------------------------------------------------------------------------------
# Rabbit connection lifecycle
# ------------------------------------------------------------------------------
_stop = False
_connection = None
_channel = None

def _connect():
    global _connection, _channel
    params = pika.URLParameters(RABBITMQ_URL)
    _connection = pika.BlockingConnection(params)
    _channel = _connection.channel()

    # ---- Bind queue to exchange/routing key (Fix 3) ----
    ORDERS_EXCHANGE   = os.getenv("ORDERS_EXCHANGE", "orders.x")
    ORDERS_ROUTING_KEY = os.getenv("ORDERS_ROUTING_KEY", "order.confirmed")

     # declare durable topic exchange (idempotent)
    _channel.exchange_declare(exchange=ORDERS_EXCHANGE, exchange_type="topic", durable=True)

    # Ensure queue exists (idempotent)
    _channel.queue_declare(queue=QUEUE_NAME, durable=True)

    # bind queue to exchange on the routing key
    _channel.queue_bind(queue=QUEUE_NAME, exchange=ORDERS_EXCHANGE, routing_key=ORDERS_ROUTING_KEY)

    # Fair dispatch
    _channel.basic_qos(prefetch_count=10)
    log.info(
        "worker_started",
        extra={
            "service": "notification-worker",
            "env": ENV,
            "queue": QUEUE_NAME,
            "exchange": ORDERS_EXCHANGE,
            "routing_key": ORDERS_ROUTING_KEY,
        },
    )

def _close():
    global _connection
    try:
        if _connection and _connection.is_open:
            _connection.close()
    except Exception:
        pass

def _graceful_shutdown(signum, frame):
    global _stop
    _stop = True
    log.info("shutdown_signal", extra={"service": "notification-worker", "env": ENV, "signal": signum})
    try:
        if _connection:
            _connection.add_callback_threadsafe(_connection.ioloop.stop)
    except Exception:
        pass

signal.signal(signal.SIGINT, _graceful_shutdown)
signal.signal(signal.SIGTERM, _graceful_shutdown)

# ------------------------------------------------------------------------------
# Message handler
# ------------------------------------------------------------------------------
def _handle(ch, method, props, body: bytes):
    """
    Expected payload (JSON). Flexible keys:
      {
        "to": "demo@eci.local",                 # OR  customer.email
        "subject": "Order Confirmed",           # optional; fallback built from orderNumber
        "body": "Thanks for your order #123",   # optional if you use templating
        "orderNumber": "ORD-123",
        "customer": {"email": "demo@eci.local"},
        ... (anything render_order_email needs)
      }
    """
    # Correlate if present (props or headers)
    req_id = None
    try:
        req_id = getattr(props, "correlation_id", None) or (props.headers or {}).get("X-Request-ID")
    except Exception:
        req_id = None
    if not req_id:
        req_id = os.urandom(8).hex()

    try:
        payload = json.loads(body.decode("utf-8"))

        # Resolve recipient + subject
        to_addr = payload.get("to") or ((payload.get("customer") or {}).get("email"))
        if not to_addr:
            raise ValueError("customer email ('to' or customer.email) is required")

        subject = payload.get("subject") or f"Order {payload.get('orderNumber','N/A')} confirmed"
        html = render_order_email(payload)

        # Send mail
        send_email(SMTP_HOST, SMTP_PORT, MAIL_FROM, to_addr, subject, html)

        log.info(
            "email_sent",
            extra={
                "event": "mq.consume",
                "service": "notification-worker",
                "env": ENV,
                "request_id": req_id,
                "queue": QUEUE_NAME,
                "routing_key": method.routing_key,
                "to_hash": hash_safe(to_addr),
                "order_id_hash": hash_safe(payload.get("orderNumber")),
            },
        )
        ch.basic_ack(delivery_tag=method.delivery_tag)
    except Exception:
        # Log error without PII; requeue message for retry
        log.exception(
            "email_failed",
            extra={
                "event": "mq.consume.error",
                "service": "notification-worker",
                "env": ENV,
                "request_id": req_id,
                "queue": QUEUE_NAME,
                "routing_key": getattr(method, "routing_key", ""),
            },
        )
        try:
            ch.basic_nack(delivery_tag=method.delivery_tag, requeue=True)
        except Exception:
            # If nack fails (connection drop), let it be redelivered after reconnect
            pass

# ------------------------------------------------------------------------------
# Main consume loop with reconnects
# ------------------------------------------------------------------------------
def main():
    backoff = 1
    while not _stop:
        try:
            _connect()
            _channel.basic_consume(queue=QUEUE_NAME, on_message_callback=_handle, auto_ack=False)
            _channel.start_consuming()  # blocking
        except pika.exceptions.AMQPConnectionError:
            log.warning("broker_connect_retry", extra={"service": "notification-worker", "env": ENV, "backoff_s": backoff})
            time.sleep(min(backoff, 30))
            backoff = min(backoff * 2, 60)
        except Exception:
            log.exception("consume_loop_error", extra={"service": "notification-worker", "env": ENV})
            time.sleep(2)
        finally:
            _close()
        if _stop:
            break

if __name__ == "__main__":
    main()
