"""One privacy-conscious, independently named log for each application launch."""
from contracts import VERSION
import logging
import os
import re
from datetime import datetime
from pathlib import Path

LOG_FILE = None


class RedactedFormatter(logging.Formatter):
    def format(self, record):
        text=super().format(record)
        text=re.sub(r'(?i)(access_token|client_id|client_secret|api_key|secret_key|authorization)([=:\s]+)[^&\s\'\"]+',r'\1\2[REDACTED]',text)
        return re.sub(r'(https?://[^\s?]+)\?[^\s]+',r'\1?[REDACTED]',text)


def close_logging():
    logger=get_logger()
    for handler in logger.handlers[:]:
        logger.removeHandler(handler)
        handler.flush()
        handler.close()


def configure_logging(root):
    """Create a new log per boot; never append to an earlier run's file."""
    global LOG_FILE
    directory = Path(root) / 'data' / 'logs'
    directory.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now().strftime('%Y%m%d_%H%M%S')
    pid = os.getpid()
    # Exclusive creation ensures even near-simultaneous starts cannot overwrite logs.
    candidate = directory / f'app_{stamp}_{pid}.log'
    number = 1
    while candidate.exists():
        candidate = directory / f'app_{stamp}_{pid}_{number}.log'
        number += 1
    logger = logging.getLogger('xkw_grader')
    logger.setLevel(logging.INFO)
    for handler in logger.handlers[:]:
        logger.removeHandler(handler)
        handler.flush()
        handler.close()
    handler = logging.FileHandler(candidate, mode='x', encoding='utf-8')
    handler.setFormatter(RedactedFormatter('%(asctime)s %(levelname)s [%(threadName)s] %(message)s'))
    logger.addHandler(handler)
    logger.propagate = False
    LOG_FILE = candidate
    logger.info('==== XKW AI Grader v%s 启动；PID=%s；本次日志=%s；不记录密钥和OCR全文 ====', VERSION, pid, candidate.name)
    return logger


def current_log_file():
    return LOG_FILE


def get_logger():
    return logging.getLogger('xkw_grader')
