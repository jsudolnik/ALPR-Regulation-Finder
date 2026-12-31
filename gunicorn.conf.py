"""Production server settings. Start with: gunicorn app:app"""

import logging
import os

bind = f"0.0.0.0:{os.environ.get('PORT', '10000')}"
workers = 1  # request limits and camera data live in one process
threads = 16
timeout = 120
# No visitor addresses or page paths in the request log.
access_log_format = "%(m)s %(s)s %(L)ss"


def post_worker_init(worker):
    # Started here because a thread started before the worker forks would not survive.
    from app import store

    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    logging.getLogger("httpx2").setLevel(logging.WARNING)
    store.start()
