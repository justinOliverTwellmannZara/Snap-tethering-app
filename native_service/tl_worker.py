"""
TimelapseWorker: Snap's CameraWorker (camera_worker.py, unchanged) with the
few hooks TimeLapse Mode needs. While no timelapse is running every hook
hands straight back to Snap's own code, so Snap behaves exactly as before:

  * every event Snap sends to the window is also passed to the timelapse
    controller (it learns about triggers, arrivals, settings...)
  * frames of a running timelapse from the camera's memory are named
    TL_000001... instead of Snap's CT_0001, and saved in the timelapse folder
    (any SAVE TO mode: card / both copies go there too)
  * while a timelapse runs, the in-memory preview cache keeps only the newest
    previews (Snap keeps them all -- 10,000 frames would not fit). A preview
    that was dropped is simply made again from the file when it's asked for.
"""
from __future__ import annotations

import logging
import time
import traceback

import tl_config
from camera_worker import CameraWorker

log = logging.getLogger("tl_worker")


class _PreviewCache(dict):
    """Snap's preview cache (a plain dict) that forgets its oldest entries
    while a timelapse is running, and only then."""

    def __init__(self, bounded, limit: int):
        super().__init__()
        self._bounded = bounded   # () -> bool
        self._limit = limit

    def __setitem__(self, key, value):
        if key in self:
            super().__delitem__(key)   # newest last
        super().__setitem__(key, value)
        try:
            if self._bounded():
                while len(self) > self._limit:
                    super().__delitem__(next(iter(self)))
        except Exception:
            pass


class TimelapseWorker(CameraWorker):
    def __init__(self, loop, out_queue, dest_dir_provider, session, controller):
        self._tl = controller
        self.listeners: list = []          # Wireless Mode (wireless.WirelessController)
        self._snap_dest = dest_dir_provider
        super().__init__(loop, out_queue, dest_dir_provider=self._dest_for_shot, session=session)
        self._preview_cache = _PreviewCache(lambda: self._tl._target is not None,
                                            int(getattr(tl_config, "PREVIEW_CACHE_ITEMS", 120)))

    # ---- where a new shot is saved: the running timelapse's folder, else Snap's
    def _dest_for_shot(self):
        try:
            d = self._tl.dest_for_new_shot()
        except Exception:
            log.error("timelapse folder lookup failed:\n%s", traceback.format_exc())
            d = None
        return d if d is not None else self._snap_dest()

    # ---- events: also to the timelapse controller
    def _emit(self, event: dict):
        event.setdefault("ts", time.time())
        for listener in [self._tl] + self.listeners:
            try:
                listener.on_worker_event(event)
            except Exception:
                log.error("mode listener failed on %s:\n%s", event.get("type"), traceback.format_exc())
        super()._emit(event)

    # ---- naming of camera-memory shots
    def _mem_new_shot(self):
        try:
            base = self._tl.frame_namer()
        except Exception:
            log.error("timelapse frame naming failed:\n%s", traceback.format_exc())
            base = None
        if base is None:
            return super()._mem_new_shot()   # Snap's own naming (CT_0001...)
        self._forget_stale(base)
        cap = self.registry.get_or_create(base)
        if cap.dest_dir is None:
            cap.dest_dir = self._dest_dir_provider()
        self._mem_shot = {"base": base, "kinds": set(), "capture": cap}
        return self._mem_shot

    def _forget_stale(self, base: str):
        """Frame names repeat from timelapse to timelapse (TL_000001 again):
        forget an older frame of the same name so the new one is saved in the
        new folder. Snap's filmstrip keeps showing the old one."""
        reg = self.registry
        try:
            with reg._lock:
                old = reg._by_base_name.get(base)
                if old is None:
                    return
                target = self._tl.dest_for_new_shot()
                if target is not None and old.dest_dir is not None and old.dest_dir == target:
                    return
                del reg._by_base_name[base]
                try:
                    reg._order.remove(base)
                except ValueError:
                    pass
        except Exception:
            log.warning("couldn't retire an old frame name:\n%s", traceback.format_exc())
