"""Minimal stand-in for the Domoticz plugin module, for the unit tests.

Records log lines and remembers every Domoticz call or device update made
from a thread other than the main thread (OFF_THREAD), so the tests can
check that the worker thread never touches Domoticz.
"""
import builtins
import threading

LOG = []
OFF_THREAD = []
HEARTBEAT = []


def reset():
    LOG.clear()
    OFF_THREAD.clear()
    HEARTBEAT.clear()
    builtins.Devices = {}
    builtins.Images = {}


def _record(level, msg):
    if threading.current_thread() is not threading.main_thread():
        OFF_THREAD.append((level, msg))
    LOG.append((level, msg))


def Log(msg):
    _record("Log", msg)


def Error(msg):
    _record("Error", msg)


def Debug(msg):
    _record("Debug", msg)


def Debugging(level):
    pass


def Heartbeat(seconds):
    HEARTBEAT.append(seconds)


class _Device:
    def __init__(self, Name=None, Unit=None, Image=0, **kwargs):
        self.Name = Name
        self.Unit = Unit
        self.Image = Image
        self.nValue = 0
        self.sValue = ""
        self.updates = []

    def Create(self):
        builtins.Devices[self.Unit] = self

    def Update(self, nValue, sValue, Image=None, **kwargs):
        if threading.current_thread() is not threading.main_thread():
            OFF_THREAD.append(("Update", self.Unit))
        self.nValue = nValue
        self.sValue = sValue
        if Image is not None:
            self.Image = Image
        self.updates.append(sValue)


def Device(**kwargs):
    return _Device(**kwargs)


class _Image:
    def __init__(self, filename):
        self.filename = filename

    def Create(self):
        base = "RootedToonPlugInv" if "inv" in self.filename.lower() else "RootedToonPlug"
        builtins.Images[base] = type("Image", (), {"ID": 100 + len(builtins.Images)})()


def Image(filename):
    return _Image(filename)
