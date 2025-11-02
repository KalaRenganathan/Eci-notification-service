from flask import Flask
from .metrics import metrics_bp

def create_app():
    app = Flask(__name__)
    app.register_blueprint(metrics_bp)  # mounts /metrics
    return app
