"""
Logs never contain actual file or folder names (they may be shared as
reports). Every log line of TimeLapse Mode goes through this: paths become
[path], session names / labels / chosen folders become [folder name].
"""
from __future__ import annotations

import logging
import re
import traceback

_names: set = set()
_PATH = re.compile(r"(?:/(?:Users|Volumes|private|tmp|home|var)/[^\s'\",)\]]*)|(?:~/[^\s'\",)\]]*)")


def no_names(*names):
    """Remember names that must never appear in a log."""
    for n in names:
        if n and len(str(n).strip()) > 2:
            _names.add(str(n).strip())


def scrub(text) -> str:
    text = str(text)
    for n in sorted(_names, key=len, reverse=True):   # chosen folders and names first (may hold spaces)
        text = text.replace(n, "[folder name]")
    return _PATH.sub("[path]", text)


class NoNames(logging.Filter):
    def filter(self, record):
        try:
            msg = record.getMessage()
            if record.exc_info:
                msg += "\n" + "".join(traceback.format_exception(*record.exc_info)).rstrip()
                record.exc_info = None
                record.exc_text = None
        except Exception:
            return True
        record.msg, record.args = scrub(msg), ()
        return True


for _name in ("timelapse", "session", "export", "tl_worker", "tl_main"):
    logging.getLogger(_name).addFilter(NoNames())
