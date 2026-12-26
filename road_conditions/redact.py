"""Keep provider keys out of every log line, whoever logs it.

The WSDOT access code (``?AccessCode=``) and the 511 Alberta key (``?key=``) travel in the
query string, and ``requests`` /
``urllib3`` log full request lines at DEBUG. Rather than trusting each logger,
:func:`install` wraps the process's LogRecord factory so every record — message,
arguments and attached traceback — is scrubbed when it is created, before any
handler or filter sees it. Importable without Django (the feed checker uses it).
"""
from __future__ import annotations

import logging
import re
import traceback

_CODE = re.compile(r"(?i)(access_?code(?:%3D|=|[\"']?\s*:\s*[\"']?)|(?:[?&]|%3F|%26)key(?:%3D|=))[^&\s\"',;)}\]]+")
MARK = "REDACTED"
_installed = False


def scrub(text):
    """``text`` with every ``AccessCode=<value>`` and ``?key=<value>`` value replaced."""
    if not text:
        return text
    low = text.lower()
    return _CODE.sub(r"\g<1>" + MARK, text) if "ccess" in low or "key" in low else text


def _scrub_record(record):
    try:
        msg = record.getMessage()
    except Exception:  # noqa: BLE001 - a bad format string; keep the raw parts, scrubbed
        msg = str(record.msg) + " " + " ".join(map(str, record.args or ()))
    clean = scrub(msg)
    if clean != msg:
        record.msg, record.args = clean, ()
    if record.exc_info and record.exc_info[1] is not None:
        text = "".join(traceback.format_exception(*record.exc_info))
        if scrub(text) != text:
            record.exc_text = scrub(text).rstrip("\n")
            record.exc_info = None
    if record.stack_info:
        record.stack_info = scrub(record.stack_info)
    return record


def install():
    """Idempotently wrap the LogRecord factory (process-wide)."""
    global _installed
    if _installed:
        return
    base = logging.getLogRecordFactory()

    def factory(*args, **kwargs):
        return _scrub_record(base(*args, **kwargs))

    logging.setLogRecordFactory(factory)
    _installed = True
