"""
Gunicorn configuration for Image Filter Studio.

Start with:  gunicorn -c deploy/gunicorn_config.py app:app
"""

import multiprocessing

# Bind to localhost only - Nginx terminates TLS and proxies to us.
bind = "127.0.0.1:8000"

# Sync workers suit CPU-bound image processing. 2*cores+1 is the classic
# starting point; tune down if RAM is tight (each worker holds an image
# cache of up to ~12 preview-sized images).
workers = multiprocessing.cpu_count() * 2 + 1
worker_class = "sync"

# Full-resolution exports of 6000x6000 images can take tens of seconds.
timeout = 120
graceful_timeout = 30
keepalive = 5

# Recycle workers periodically to keep memory tidy.
max_requests = 500
max_requests_jitter = 50

# Logging (systemd/journald captures stdout/stderr).
accesslog = "-"
errorlog = "-"
loglevel = "info"

# Ensure the app builds correct URLs when mounted under a path prefix.
# Uncomment if serving at https://fastclippingpath.com/image-filter/
# raw_env = ["SCRIPT_NAME=/image-filter"]
