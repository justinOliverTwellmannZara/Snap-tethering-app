"""
Local WebSocket bridge between the browser UI and CameraWorker.

Binds to 127.0.0.1 only -- per spec, this must never be reachable from the
network. No auth is implemented because nothing but localhost can reach it.
"""
from __future__ import annotations

import asyncio
import json
import logging

import websockets

import config

log = logging.getLogger("ws_server")

_clients: set = set()
_quit_requested: asyncio.Event | None = None  # set by the app's QUIT button
active_port: int | None = None  # the port actually in use (see /service.json)
# TimeLapse Mode (engine 4.12): sees each command first; returns True when it
# has dealt with it. None, or False for a command, = Snap's own handling.
command_hook = None

# Commands that never touch the camera -- routed to CameraWorker's
# separate gallery thread pool instead of the serialized camera queue,
# so browsing/rating shots is never stuck waiting behind a scan or
# capture in progress. See CameraWorker.submit_gallery_command.
_GALLERY_COMMAND_TYPES = {"get_gallery", "set_rating", "get_thumbnail", "get_full_preview",
                          "new_session", "get_session"}


async def _broadcast_loop(out_queue: asyncio.Queue):
    """Drains events pushed by CameraWorker and fans them out to every
    connected browser tab."""
    while True:
        event = await out_queue.get()
        if not _clients:
            continue
        payload = json.dumps(event)
        dead = []
        for ws in _clients:
            try:
                await ws.send(payload)
            except websockets.exceptions.ConnectionClosed:
                dead.append(ws)
        for ws in dead:
            _clients.discard(ws)


async def _handle_client(websocket, camera_worker):
    _clients.add(websocket)
    log.info("Browser UI connected (%d client(s) total)", len(_clients))
    try:
        # Bring a newly-connected tab up to date immediately.
        camera_worker.submit({"type": "get_status"})
        camera_worker.submit_gallery_command({"type": "get_session"})
        async for raw_message in websocket:
            try:
                command = json.loads(raw_message)
            except json.JSONDecodeError:
                await websocket.send(json.dumps({
                    "type": "error",
                    "message": "Received malformed command.",
                }))
                continue
            if command_hook is not None:
                try:
                    if command_hook(command):
                        continue
                except Exception:
                    log.exception("TimeLapse command hook failed -- handling the command the usual way")
            if command.get("type") == "quit_app":
                log.info("QUIT pressed in the app -- shutting down")
                if _quit_requested is not None:
                    _quit_requested.set()
                continue
            if command.get("type") in _GALLERY_COMMAND_TYPES:
                camera_worker.submit_gallery_command(command)
            else:
                camera_worker.submit(command)
    except websockets.exceptions.ConnectionClosed:
        pass
    finally:
        _clients.discard(websocket)
        log.info("Browser UI disconnected (%d client(s) remain)", len(_clients))


async def run_server(camera_worker, out_queue: asyncio.Queue):
    """Runs until the app's QUIT button is pressed (returns True then) or the
    task is cancelled (Ctrl+C / the Mac app quitting)."""
    global _quit_requested
    _quit_requested = asyncio.Event()
    global active_port
    server = None
    for port in [config.WS_PORT, *getattr(config, "WS_PORT_FALLBACKS", [])]:
        try:
            server = await websockets.serve(
                lambda ws: _handle_client(ws, camera_worker), config.WS_HOST, port)
            break
        except OSError as e:
            log.warning("Port %d is already used by another program (%s) -- trying the next one", port, e)
    if server is None:
        raise OSError("No free port for the window connection (tried %d and %d-%d)"
                      % (config.WS_PORT, min(config.WS_PORT_FALLBACKS), max(config.WS_PORT_FALLBACKS)))
    active_port = port
    broadcaster = asyncio.create_task(_broadcast_loop(out_queue))
    try:
        log.info("WebSocket server listening on ws://%s:%d", config.WS_HOST, port)
        quitter = asyncio.create_task(_quit_requested.wait())
        await asyncio.wait({broadcaster, quitter}, return_when=asyncio.FIRST_COMPLETED)
        if not quitter.done():
            quitter.cancel()
            return False
        # Keep the window informed while the camera closes and queued RAWs copy.
        out_queue.put_nowait({"type": "quitting", "rawCount": len(camera_worker._pending_raw)})
        await asyncio.get_running_loop().run_in_executor(None, camera_worker.stop)
        out_queue.put_nowait({"type": "quit_done"})
        await asyncio.sleep(0.3)  # let the last messages reach the window
        broadcaster.cancel()
        return True
    finally:
        server.close()
        try:
            await asyncio.wait_for(server.wait_closed(), 5)
        except Exception:
            pass
