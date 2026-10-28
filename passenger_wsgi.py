"""
Entry point for cPanel/Phusion Passenger.

Passenger specifically looks for a file named passenger_wsgi.py at the
application root, exposing a WSGI callable named `application`. This is a
thin adapter over the real Flask app in app.py so the same instance is used
across every deployment target (gunicorn, Passenger).
"""
import os

os.environ.setdefault("FLASK_ENV", "production")

from app import app as application  # noqa: E402
