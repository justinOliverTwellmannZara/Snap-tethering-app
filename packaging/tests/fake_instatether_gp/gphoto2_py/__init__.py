"""Test stand-in for the in-house gphoto2 wrapper: no camera. Shots are made
by dropping JPEGs into static/images (as gphoto2 --capture-tethered does)."""
class GPhoto2_Py:
    def __init__(self, threaded=True):
        self.process = None
        self.send_output_to = None
    def command(self, args, cwd=None):
        self.process = object()
        if self.send_output_to:
            self.send_output_to({"pipe": "stdout", "line": "Waiting for events from camera. Press Ctrl-C to abort."})
    def stop(self):
        self.process = None
