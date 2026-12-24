"""
<plugin key="RootedToonPlug" name="Toon Rooted" author="MadPatrick" version="2.13.0" externallink="https://github.com/MadPatrick/domoticz_toon">
      <description>
          <h2>Toon Rooted</h2>
          <p><strong>Version:</strong> 2.13.0</p>
          <p>Connects Domoticz to a rooted Toon thermostat through its local API.</p>
          <h3>Features</h3>
          <ul>
              <li>Current temperature, setpoint, scenes and thermostat program control.</li>
              <li>Boiler pressure, operating mode, modulation and setpoint information.</li>
              <li>Optional electricity and gas monitoring through Toon's P1/Z-Wave interface.</li>
              <li>Automatic P1 address detection for Toon v1 and v2, with manual address support.</li>
              <li>Configurable summer mode and expected daily downtime through <code>config.txt</code>.</li>
          </ul>
          <h3>Configuration</h3>
          <p>Enter the rooted Toon address and select its version. Leave P1 addresses empty for automatic detection.</p>
      </description>
      <params>
        <param field="Address" label="IP Address" width="150px" required="true" default="192.168.1.200">
            <description>
                <h4 style="margin:4px 0 6px 0;">Connection</h4>
            </description>
        </param>
        <param field="Port" label="Port" width="150px" required="true" default="80" />
        <param field="FastRefreshInterval" label="Fast refresh interval" width="150px">
            <description>
                <h4 style="margin:14px 0 6px 0; border-top:1px solid #ccc; padding-top:8px;">Polling</h4>
                <br/>Fast: thermostat (temperature, setpoint, program, burner, modulation).
                <br/>Normal: boiler flow/return/pressure, P1/Z-Wave and summer mode.
                <br/>Slow: scenes.
            </description>
            <options>
                <option label="10s" value="10"/>
                <option label="20s" value="20" default="true"/>
                <option label="30s" value="30"/>
                <option label="1m" value="60"/>
            </options>
        </param>
        <param field="RefreshInterval" label="Normal refresh interval" width="150px">
            <options>
                <option label="10s" value="10"/>
                <option label="20s" value="20"/>
                <option label="30s" value="30"/>
                <option label="1m" value="60" default="true"/>
                <option label="5m" value="300"/>
                <option label="10m" value="600"/>
                <option label="15m" value="900"/>
            </options>
        </param>
        <param field="SceneRefreshInterval" label="Slow refresh interval" width="150px">
            <options>
                <option label="30s" value="30"/>
                <option label="30m" value="1800"/>
                <option label="1hr" value="3600" default="true"/>
                <option label="2hr" value="7200"/>
                <option label="6hr" value="21600"/>
            </options>
        </param>
        <param field="EnableP1Data" label="P1 data" width="150px">
            <description>
                <h4 style="margin:14px 0 6px 0; border-top:1px solid #ccc; padding-top:8px;">P1 / Z-Wave</h4>
            </description>
            <options>
                <option label="Yes" value="Yes"/>
                <option label="No" value="No" default="true"/>
            </options>
        </param>
        <param field="ToonVersion" label="Toon version" width="150px" required="true">
            <options>
                <option label="v1" value="v1"/>
                <option label="v2" value="v2" default="true" />
                <option label="user defined" value="user"/>
            </options>
        </param>
        <param field="P1Addresses" label="P1 addresses" width="300px" default="">
        <description><br/>Enter five P1 device addresses separated by semicolons (for example: 2.1;2.4;2.6;2.5;2.7).
                     <br/><span style="color: yellow;">Leave empty for automatic detection.</span></description>
        </param>
        <param field="EnableDebug" type="boolean" label="Debug" default="false">
            <description>
                <h4 style="margin:14px 0 6px 0; border-top:1px solid #ccc; padding-top:8px;">Logging</h4>
            </description>
        </param>
    </params>
</plugin>
"""

import Domoticz
import requests
import math
import os
import shutil
import threading
import queue
from datetime import datetime
from time import time, strftime

# --- Constants ---
programStates = ['10','20','30','40']  # index 3 = vacation mode = "Vakantie"
burnerInfos = ['10','20','30']
# Scene selector level <-> Toon temperature state (activeState / temperatureState)
SCENE_TO_STATE = {10: 3, 20: 2, 30: 1, 40: 0}
STATE_TO_SCENE = {state: level for level, state in SCENE_TO_STATE.items()}
SCENE_MANUAL = 50
SCENE_LABELS = {"10": "Weg", "20": "Slapen", "30": "Thuis", "40": "Comfort", "50": "Manual"}
# Auto Program selector level <-> Toon programState, and the selector labels
PROGRAM_TO_STATE = {10: 0, 20: 1, 30: 2, 40: 3}
PROGRAM_LABELS = {"10": "Uit", "20": "Aan", "30": "Tijdelijk", "40": "Vakantie"}
BOILER_LABELS = {"10": "Uit", "20": "CV", "30": "WW"}
# Request timeouts (connect, read) in seconds. The worker stays well below
# the 9 s onStop waits for it; commands run on Domoticz's own thread, so a
# Toon that is offline must not hold it up for long.
WORKER_TIMEOUT = (3, 5)
COMMAND_TIMEOUT = (2, 5)
# Re-detect automatically found P1 addresses after this many cycles with
# incomplete electricity data (e.g. after re-pairing the meter adapter).
P1_REDETECT_AFTER = 10
OPTIONAL_ERROR_LOG_INTERVAL = 1800  # Log optional errors at most once every 30 minutes
STALE_RESULT_GRACE = 5.0  # Seconds after a Domoticz command during which fetch results are not trusted
MIN_SETPOINT = 5.0  # Sane lower bound (°C) for a manually entered thermostat setpoint
MAX_SETPOINT = 30.0  # Sane upper bound (°C) for a manually entered thermostat setpoint
BOILER_VALUES_PATH = "/boilerstatus/boilervalues.txt"
BOILER_VALUES_404_LIMIT = 3  # Consecutive 404s before boilervalues.txt is skipped
BOILER_VALUES_RECHECK = 86400  # Seconds to skip boilervalues.txt after repeated 404s (re-checked once a day)
NOT_FOUND = object()  # Returned by fetchJson(..., notFoundSentinel=True) on HTTP 404
# hcb_rrd loggers read as a source for boiler data (key in boiler data -> logger name).
# thermstat_boilerTemp/-RetTemp only exist on a Toon with the happ_thermstat logger patch.
RRD_BOILER_LOGGERS = {
    'boilerPressure': 'thermstat_boilerChPressure',
    'boilerFlowTemp': 'thermstat_boilerTemp',
    'boilerReturnTemp': 'thermstat_boilerRetTemp',
}
# Domoticz heartbeat. Kept short (Domoticz advises 30 s at most) so fetch
# results are processed within seconds; RefreshInterval sets how often the
# Toon is actually polled.
HEARTBEAT_SECS = 10
RRD_WINDOW = 900  # Seconds of hcb_rrd history requested per fetch (small response, latest value used)

# Device unit numbers
curTemp = 1
setTemp = 2
autoProgram = 3
scene = 4
boilerPressure = 5
programInfo = 6
gas = 7
electricity = 8
genElectricity = 9
p1electricity = 10
boilerState = 11
boilerModulation = 12
boilerSetPoint = 13
summerMode = 14
boilerFlowTemp = 15    # Created on the first value from hcb_rrd thermstat_boilerTemp
boilerReturnTemp = 16  # Created on the first value from hcb_rrd thermstat_boilerRetTemp

# sValue a new device starts with (in the format its device type expects)
INITIAL_SVALUES = {
    programInfo: "",
}
# Meter counters get no start value: a first value of 0 followed by the real
# meter reading would show up as a huge usage on the day the device is made.
COUNTER_UNITS = (gas, electricity, genElectricity, p1electricity)

# --- BasePlugin class ---
class BasePlugin:
    def __init__(self):
        self.useZwave = False
        self.scene_map = {}
        self.ia_gas = ''
        self.ia_ednt = ''
        self.ia_edlt = ''
        self.ia_ernt = ''
        self.ia_erlt = ''
        self._p1DetectFailedLogged = False
        self._p1AutoDetected = False
        self._zwaveIncompleteLogged = False
        self._zwaveIncompleteCount = 0
        self._lastFetchStart = 0.0
        self._lastNormalTime = 0.0
        self._lastSlowTime = 0.0
        self.errorCooldown = 0
        self.lastErrorTime = None
        self.optionalErrorLastLog = {}
        self.imageID = 0
        self.imageInvID = 0
        # Three polling speeds: fast = thermostat, normal (fetch_interval) =
        # boiler loggers and Z-Wave/P1, slow (scene_interval) = scenes and summer mode.
        self.fast_interval = 20
        self.fetch_interval = 60
        self.scene_interval = 3600
        # Expected daily reboot window
        self.expectedDowntimeStart = "03:00"
        self.expectedDowntimeEnd   = "04:00"
        self.expectedDowntimeLogged = False
        self._cycleHadProblem = False
        self.useSummerMode = False
        # config.txt UseBoilerValuesFile=no skips /boilerstatus/boilervalues.txt
        # (not available on every Toon); modulation/setpoint then come from getThermostatInfo.
        self.useBoilerValuesFile = True
        # Auto-skip for a Toon that answers 404 on boilervalues.txt, so the log
        # isn't filled with the same warning every 30 minutes.
        self._boilerValues404Count = 0
        self._boilerValuesSkipUntil = 0.0
        self._boilerValuesMissingLogged = False
        # Time of the last command sent from Domoticz. Fetch results that were
        # started before it (+ grace) may still carry the old state and are dropped.
        self._lastCommandTime = 0.0
        self.session = requests.Session()
        # requests.Session is not thread-safe. The heartbeat worker thread uses
        # its own session (only one worker runs at a time, see _fetch_in_progress),
        # so an onCommand() on the main thread never shares a session with it.
        self.worker_session = requests.Session()
        self._thread_local = threading.local()

        # Heartbeat fetch cycles run on a background thread so a slow/unreachable
        # Toon never blocks Domoticz's single callback thread. The worker thread
        # only calls fetchJson() (which itself never touches Devices); parsing
        # and all Devices[...] updates happen in onHeartbeat, on the main thread.
        self._fetch_lock = threading.Lock()
        self._fetch_in_progress = False
        self._result_queue = queue.Queue()
        self._worker = None
        # Set by onStop: a running worker skips its remaining requests.
        self._stop_event = threading.Event()
        # Set by updateSceneFromSetpoint()/summer-mode-off instead of blocking
        # immediately; consumed by the next heartbeat fetch cycle.
        self._pending_scheme_state = None
        self._scenes_refresh_pending = False

    def _intParam(self, field, default):
        """A positive whole-number hardware setting, or *default*."""
        try:
            value = int(self._param(field, str(default)))
        except (TypeError, ValueError):
            return default
        return value if value > 0 else default

    @staticmethod
    def _param(field, default=""):
        """A hardware setting, or *default* when it is empty."""
        raw = Parameters.get(field, "")
        if raw is None or str(raw).strip() == "":
            return default
        return str(raw).strip()

    def _ensureConfigFile(self):
        """config.txt is the user's own file and not part of the repository,
        so 'git pull' never touches it. Create it from config.example.txt
        when it doesn't exist yet. Returns its path, or None."""
        config_path = os.path.join(Parameters["HomeFolder"], "config.txt")
        if os.path.isfile(config_path):
            return config_path
        example_path = os.path.join(Parameters["HomeFolder"], "config.example.txt")
        if not os.path.isfile(example_path):
            return None
        try:
            shutil.copyfile(example_path, config_path)
            Domoticz.Log(f"config.txt created from config.example.txt ({config_path}).")
            return config_path
        except Exception as e:
            Domoticz.Log(f"Could not create config.txt from config.example.txt: {e}")
            return None

    # --- Config laden ---
    def loadConfig(self):
        config_path = self._ensureConfigFile()
        if config_path is None:
            Domoticz.Log("config.txt not found, default values used.")
            return
        try:
            with open(config_path, "r", encoding="utf-8") as f:
                for line in f:
                    line = line.strip()
                    if not line or line.startswith("#"):
                        continue
                    if "=" in line:
                        key, _, value = line.partition("=")
                        key = key.strip()
                        value = value.strip()
                        if key == "DowntimeStart":
                            if isValidHHMM(value):
                                self.expectedDowntimeStart = value
                            else:
                                Domoticz.Log(f"Invalid format for DowntimeStart: '{value}', default values used.")
                        elif key == "DowntimeEnd":
                            if isValidHHMM(value):
                                self.expectedDowntimeEnd = value
                            else:
                                Domoticz.Log(f"Invalid format for DowntimeEnd: '{value}', default values used.")
                        elif key == "SummerMode":
                            # yes = follow the Toon's summer mode
                            self.useSummerMode = (value.lower() == "yes")
                        elif key == "UseBoilerValuesFile":
                            self.useBoilerValuesFile = (value.lower() != "no")
            Domoticz.Log(
                f"Expected downtime window: {self.expectedDowntimeStart} - {self.expectedDowntimeEnd} "
                f"(server time, now {strftime('%H:%M %Z')})"
            )
            Domoticz.Log(f"Summer mode: {'follows the Toon' if self.useSummerMode else 'disabled'}")
            if not self.useBoilerValuesFile:
                Domoticz.Log("boilervalues.txt disabled in config.txt, boiler data taken from getThermostatInfo and hcb_rrd.")
        except Exception as e:
            Domoticz.Log(f"Error reading config.txt: {e}")

    # --- Device helper ---
    def createDeviceIfNotExists(self, unit, name, typeName=None, type_=None,
                                subtype=None, options=None, used=1, image=None):
        if unit not in Devices:
            params = {
                "Name": name,
                "Unit": unit,
                "Used": used
            }
            if typeName: params["TypeName"] = typeName
            if type_ is not None: params["Type"] = type_
            if subtype is not None: params["Subtype"] = subtype
            if options: params["Options"] = options
            if image is not None: params["Image"] = image

            Domoticz.Device(**params).Create()

            if unit in Devices:
                if unit not in COUNTER_UNITS:
                    Devices[unit].Update(nValue=0, sValue=INITIAL_SVALUES.get(unit, "0"))
                Domoticz.Log(f"Device '{name}' (Unit {unit}) created")

    # --- P1 / Zwave helper ---
    def setupP1Devices(self):
        p1_addresses = self._param("P1Addresses")
        if p1_addresses:
            paramList = p1_addresses.split(";")
            if len(paramList) == 5:
                self.ia_gas, self.ia_ednt, self.ia_edlt, self.ia_ernt, self.ia_erlt = paramList
                Domoticz.Log(f"Manual P1-addresses used: {paramList}")
                self._logP1Addresses("Usermode")
            else:
                Domoticz.Log("P1Addresses set, but wrong number of addresses (5 expected)")

        if not self.hasP1Addresses():
            # Automatic detection runs on the first Z-Wave answer the heartbeat
            # worker fetches (see detectP1Addresses), so it is retried until it
            # succeeds - also when the Toon is offline while Domoticz starts.
            Domoticz.Log("P1-addresses will be detected automatically from the Toon's Z-Wave data.")

        p1_devices = [
            {"unit": gas, "name": "Gas", "typeName": "Gas"},
            {"unit": electricity, "name": "Electriciteit", "typeName": "kWh", "used": 0},
            {"unit": genElectricity, "name": "Opgewekte Electriciteit", "typeName": "Usage", "used": 0},
            {"unit": p1electricity, "name": "P1 Electriciteit", "type": 250, "subtype": 1}
        ]
        for dev in p1_devices:
            self.createDeviceIfNotExists(
                unit=dev["unit"],
                name=dev["name"],
                typeName=dev.get("typeName"),
                type_=dev.get("type"),
                subtype=dev.get("subtype"),
                used=dev.get("used", 1)
            )

    def hasP1Addresses(self):
        return all((self.ia_gas, self.ia_ednt, self.ia_edlt, self.ia_ernt, self.ia_erlt))

    def _logP1Addresses(self, detected_version):
        Domoticz.Log(
            f"P1-devices {detected_version} : Gas={self.ia_gas}, DeliveredNT={self.ia_ednt}, "
            f"DeliveredLT={self.ia_edlt}, ReceivedNT={self.ia_ernt}, "
            f"ReceivedLT={self.ia_erlt}"
        )

    def detectP1Addresses(self, zwave_json):
        """Derive the five P1 addresses from a getDevices.json answer.
        Main thread only. Returns True when the addresses are set."""
        try:
            internal_addresses = [
                str(dev["internalAddress"]) for dev in zwave_json.values()
                if isinstance(dev, dict) and "internalAddress" in dev
            ]
            valid_addresses = [
                addr for addr in internal_addresses
                if addr.replace(".", "").isdigit()
            ]
            if not valid_addresses:
                if not self._p1DetectFailedLogged:
                    Domoticz.Log("WARNING: No valid meter addresses detected in Z-Wave response, retrying on the next update.")
                    self._p1DetectFailedLogged = True
                return False

            prefixes = set(addr.split(".")[0] for addr in valid_addresses)
            detected_prefix = max(prefixes, key=lambda p: sum(1 for a in valid_addresses if a.startswith(p + ".")))
            toon_version = self._param("ToonVersion", "v2")
            suffixes = ["1","3","5","4","6"] if toon_version == "v1" else ["1","4","6","5","7"]
            self.ia_gas, self.ia_ednt, self.ia_edlt, self.ia_ernt, self.ia_erlt = [
                f"{detected_prefix}.{s}" for s in suffixes
            ]
            self._p1DetectFailedLogged = False
            self._p1AutoDetected = True
            self._zwaveIncompleteCount = 0
            self._logP1Addresses(f"{toon_version} ({detected_prefix}.x)")
            return True
        except Exception as e:
            if not self._p1DetectFailedLogged:
                Domoticz.Log(f"Error with automatic detection of Z-Wave version: {e}")
                self._p1DetectFailedLogged = True
            return False

    # --- onStart ---
    def onStart(self):
        Domoticz.Log("Starting Plugin")

        self.fast_interval = self._intParam("FastRefreshInterval", 20)
        self.fetch_interval = self._intParam("RefreshInterval", 60)
        self.scene_interval = self._intParam("SceneRefreshInterval", 3600)

        self.loadConfig()

        if self._param("EnableP1Data", "No") == "Yes":
            self.useZwave = True
            Domoticz.Log("P1-data Collection Enabled")

        if self._param("EnableDebug", "false").lower() in ("true", "1", "yes", "on"):
            Domoticz.Debugging(1)
            Domoticz.Log("Debug logging enabled")
            self._dumpConfigToLog()
        else:
            Domoticz.Debugging(0)

        # --- Icon Packs ---
        # Each zip file on disk keeps its historical short name, but the
        # icon's Base (in icons.txt, used as the Images dict key) must start
        # with this plugin's key ("RootedToonPlug") - Domoticz only loads a
        # plugin's pre-existing custom icons into Images at startup when
        # Base LIKE '<PluginKey>%'. The short "Toon"/"Toon_inv" Bases used
        # before didn't satisfy that, so Images never contained them on
        # restart and they were silently recreated (and re-logged as
        # "created") every single time instead of found.
        icon_packs = {
            "Toon": ("imageID", "RootedToonPlug"),
            "Toon_inv": ("imageInvID", "RootedToonPlugInv"),
        }

        for zip_stem, (attr_name, base_name) in icon_packs.items():
            existing_image = next(
                (image for name, image in Images.items()
                 if str(name).casefold() == base_name.casefold()),
                None,
            )
            if existing_image is not None:
                setattr(self, attr_name, existing_image.ID)
                Domoticz.Log(
                    f"Icons found in database (ImageID={existing_image.ID})."
                )
                continue

            try:
                Domoticz.Image(f"{zip_stem}.zip").Create()
                created_image = next(
                    (image for name, image in Images.items()
                     if str(name).casefold() == base_name.casefold()),
                    None,
                )
                if created_image is not None:
                    setattr(self, attr_name, created_image.ID)
                    Domoticz.Log("Icons created and loaded.")
                else:
                    Domoticz.Error(f"Unable to load icon pack '{zip_stem}.zip'")
            except Exception as e:
                Domoticz.Error(f"Error loading icon pack '{zip_stem}': {e}")

        devices_to_create = [
            {"unit": curTemp, "name": "Temperatuur", "typeName": "Temperature", "image": self.imageID},
            {"unit": setTemp, "name": "Setpunt Temperatuur", "type": 242, "subtype": 1, "image": self.imageID},
            {"unit": autoProgram, "name": "Auto Program", "typeName": "Selector Switch", "options": {"LevelActions": "|||", "LevelNames": "|Uit|Aan|Tijdelijk|Vakantie", "LevelOffHidden": "true", "SelectorStyle": "0"}, "image": self.imageInvID},
            {"unit": scene, "name": "Scene", "typeName": "Selector Switch", "options": {"LevelActions": "||||", "LevelNames": "|Weg|Slapen|Thuis|Comfort|Manual", "LevelOffHidden": "true", "SelectorStyle": "0"}, "image": self.imageInvID},
            {"unit": boilerPressure, "name": "Keteldruk", "typeName": "Pressure", "image": self.imageID},
            {"unit": boilerState, "name": "Ketelmode", "typeName": "Selector Switch", "options": {"LevelActions": "||", "LevelNames": "|Uit|CV|WW", "LevelOffHidden": "true", "SelectorStyle": "0"}, "image": self.imageInvID},
            {"unit": boilerModulation, "name": "Ketel modulatie", "type": 243, "subtype": 6, "image": self.imageID},
            {"unit": boilerSetPoint, "name": "Ketel setpoint", "type": 80, "subtype": 5, "used": 0, "image": self.imageID},
            {"unit": programInfo, "name": "ProgramInfo", "typeName": "Text", "image": self.imageID},
            {"unit": summerMode, "name": "Zomermodus", "typeName": "Switch", "image": self.imageID}
        ]

        for dev in devices_to_create:
            self.createDeviceIfNotExists(
                unit=dev["unit"],
                name=dev["name"],
                typeName=dev.get("typeName"),
                type_=dev.get("type"),
                subtype=dev.get("subtype"),
                options=dev.get("options"),
                used=dev.get("used", 1),
                image=dev.get("image")
            )

        if self.useZwave:
            self.setupP1Devices()

        # The Zomermodus switch shows the Toon's summer mode. Without
        # SummerMode=yes it isn't followed, so the switch stays off; with it,
        # the switch keeps its last value until the first poll.
        if summerMode in Devices and not self.useSummerMode:
            UpdateDevice(summerMode, 0, "Off")

        Domoticz.Heartbeat(HEARTBEAT_SECS)
        # First fetch (including the scenes) runs on the worker thread right
        # away, so a Toon that is offline at startup doesn't block Domoticz.
        # Its result is processed on the first heartbeat.
        self._stop_event.clear()
        self._triggerFetchCycle("normal", True, self.useZwave, self.useSummerMode,
                                not self.isSummerModeActive(), None)

        Domoticz.Log(
            f"Refresh intervals: fast (thermostat) {self._fmtInterval(self._fastInterval())}, "
            f"normal (boiler, P1, summer mode) {self._fmtInterval(self.fetch_interval)}, "
            f"slow (scenes) {self._fmtInterval(self.scene_interval)}"
        )

    @staticmethod
    def _fmtInterval(seconds):
        if seconds < 60:
            return f"{seconds} sec"
        if seconds < 3600:
            return f"{seconds // 60} min"
        return f"{seconds // 3600} hr"

    def _fastInterval(self):
        """The thermostat is never polled slower than the normal data."""
        return min(self.fast_interval, self.fetch_interval)

    def onStop(self):
        self._stop_event.set()
        worker = self._worker
        if worker is not None and worker.is_alive():
            # A request in progress ends within WORKER_TIMEOUT (8 s at most);
            # Domoticz itself waits about 10 s for plugin threads.
            worker.join(timeout=9)
            if worker.is_alive():
                Domoticz.Error("Toon fetch thread did not stop in time.")
        try:
            self.session.close()
        except Exception:
            pass
        try:
            self.worker_session.close()
        except Exception:
            pass
        Domoticz.Log("Plugin stopped")

    def onCommand(self, Unit, Command, Level, Hue):
        Domoticz.Debug(f"onCommand Unit {Unit} Command {Command} Level {Level}")
        if Unit in (setTemp, scene, autoProgram):
            self._lastCommandTime = time()
        if Unit == setTemp:
            clampedLevel = min(max(Level, MIN_SETPOINT), MAX_SETPOINT)
            setpoint = int(round(clampedLevel * 100))
            # Alleen updaten in Domoticz als de Toon API akkoord geeft
            if self.commandFetchJson(f"/happ_thermstat?action=setSetpoint&Setpoint={setpoint}", f"setpoint {clampedLevel:.1f}") is not None:
                UpdateDevice(setTemp, 0, str(clampedLevel))
                if not self.isSummerModeActive():
                    self.updateSceneFromSetpoint(clampedLevel)
        elif Unit == scene:
            scene_level = int(Level)
            if scene_level == 0:
                # Level 0 is the hidden "Off" entry; it is not a Toon scene
                # (e.g. a script switching by a level name Domoticz could not resolve).
                Domoticz.Log("Ignoring scene command with level 0 (no valid scene selected).")
                return
            newState = SCENE_TO_STATE.get(scene_level, None)
            if newState is not None:
                # changeSchemeState also sets the scene's temperature on the
                # Toon, so no separate setSetpoint is needed.
                if self.commandFetchJson(f"/happ_thermstat?action=changeSchemeState&state=2&temperatureState={newState}", "scene change") is not None:
                    UpdateDevice(scene, 0, str(scene_level))
                    temp = self.scene_map.get(str(scene_level))
                    if temp is not None and not self.isSummerModeActive():
                        UpdateDevice(setTemp, 0, "%.1f" % temp)
            else:
                # "Manual" (or any scene without a mapped Toon state) doesn't call the Toon
                # API, but the selector's new value still needs to be confirmed/persisted
                # in Domoticz so the UI reflects the user's selection.
                UpdateDevice(scene, 0, str(scene_level))
        elif Unit == autoProgram:
            prog_level = int(Level)
            prog_state = PROGRAM_TO_STATE.get(prog_level, None)
            if prog_state is not None:
                if self.commandFetchJson(f"/happ_thermstat?action=changeSchemeState&state={prog_state}", "program state change") is not None:
                    UpdateDevice(autoProgram, 0, str(prog_level))
        elif Unit == summerMode:
            # The switch only shows the Toon's summer mode; it is changed on
            # the Toon itself. Put the switch back to the value it shows.
            Domoticz.Log("Zomermodus follows the Toon: change summer mode on the Toon itself.")
            if summerMode in Devices:
                dev = Devices[summerMode]
                UpdateDevice(summerMode, dev.nValue, "On" if dev.nValue else "Off", always=True)

    def isSummerModeActive(self):
        return self.useSummerMode and summerMode in Devices and Devices[summerMode].nValue == 1

    def startCooldown(self, seconds=300):
        self.errorCooldown = seconds
        self.lastErrorTime = time()
        Domoticz.Log(f"Connection failed. Cooldown started of {seconds}s, next attempt in {seconds // 60} minutes.")

    def isExpectedDowntime(self):
        """True during the Toon's daily reboot window. Thread-safe: no logging
        (the times are validated in loadConfig)."""
        now = datetime.now().time()
        start = datetime.strptime(self.expectedDowntimeStart, "%H:%M").time()
        end = datetime.strptime(self.expectedDowntimeEnd, "%H:%M").time()
        if start <= end:
            return start <= now <= end
        return now >= start or now <= end

    def _noteExpectedDowntime(self):
        """Log once that the Toon is in its daily restart window."""
        if not self.expectedDowntimeLogged:
            Domoticz.Log(
                f"Toon not reachable during its expected restart "
                f"({self.expectedDowntimeStart}-{self.expectedDowntimeEnd}), errors are not logged."
            )
            self.expectedDowntimeLogged = True

    def logProblem(self, msg):
        """Domoticz.Error for a problem with the Toon's data or connection,
        except during the expected restart window: a Toon that is booting can
        answer with incomplete data, so there it is only logged at debug level."""
        self._cycleHadProblem = True
        if self.isExpectedDowntime():
            self._noteExpectedDowntime()
            Domoticz.Debug(f"During expected restart: {msg}")
        else:
            Domoticz.Error(msg)

    def onHeartbeat(self):
        # Process any fetch cycle(s) the background worker finished since the
        # last tick - this is the main/callback thread, so it's safe here to
        # touch Devices[...] via the update*/UpdateDevice calls inside.
        while True:
            try:
                result = self._result_queue.get_nowait()
            except queue.Empty:
                break
            try:
                self._processFetchResult(result)
            except Exception as e:
                self.logProblem(f"Error processing Toon data: {e}")

        # --- Cooldown check ---
        if self.lastErrorTime and self.errorCooldown > 0:
            elapsed = time() - self.lastErrorTime
            if elapsed < self.errorCooldown:
                Domoticz.Debug(f"Cooldown mode({int(self.errorCooldown - elapsed)}s remaining), heartbeat skipped.")
                return
            Domoticz.Log("Cooldown ended, connection tested...")
            self.errorCooldown = 0
            self.lastErrorTime = None
            mode = "cooldown_test"
        else:
            mode = "normal"

        now = time()
        # Three speeds share one worker cycle: every cycle reads the thermostat
        # (fast); the boiler loggers and Z-Wave/P1 only when the normal
        # interval has passed; scenes and summer mode when the slow one has.
        want_normal = (
            mode == "cooldown_test"
            or now - self._lastNormalTime >= self.fetch_interval - 1
        )
        slow_due = now - self._lastSlowTime >= self.scene_interval
        slow_wanted = not self.isSummerModeActive() and (self._scenes_refresh_pending or slow_due)
        due = (
            mode == "cooldown_test"
            or want_normal
            or now - self._lastFetchStart >= self._fastInterval() - 1
            or self._pending_scheme_state is not None
            or slow_wanted
        )
        if not due:
            return

        # A worker that is still running keeps its slot. Return before taking
        # the pending scheme state / scene refresh, so they are sent by the
        # next cycle that actually starts instead of being dropped.
        # (_fetch_in_progress only goes True -> False outside this thread, so
        # the check stays valid until _triggerFetchCycle below.)
        with self._fetch_lock:
            busy = self._fetch_in_progress
        if busy:
            Domoticz.Debug("Fetch cycle still in progress, retrying next heartbeat.")
            return

        # Anything deferred by updateSceneFromSetpoint()/summer-mode-off since
        # the previous cycle is picked up by this one instead of blocking here.
        pending_scheme_state = self._pending_scheme_state
        self._pending_scheme_state = None
        scenes_refresh_needed = self._scenes_refresh_pending
        self._scenes_refresh_pending = False

        want_scenes = (not self.isSummerModeActive()) and (scenes_refresh_needed or slow_due)
        want_summer = self.useSummerMode and want_normal

        self._triggerFetchCycle(mode, want_normal, self.useZwave and want_normal, want_summer,
                                want_scenes, pending_scheme_state)

    def _triggerFetchCycle(self, mode, want_normal, want_zwave, want_summer, want_scenes,
                           pending_scheme_state):
        """Starts the background worker for one heartbeat fetch cycle. Runs on
        the main thread; only starts a thread and returns immediately."""
        with self._fetch_lock:
            if self._fetch_in_progress:
                Domoticz.Debug("Fetch cycle already in progress, skipping this heartbeat trigger.")
                return
            self._fetch_in_progress = True
        self._lastFetchStart = time()
        if want_normal:
            self._lastNormalTime = self._lastFetchStart
        if want_scenes:
            self._lastSlowTime = self._lastFetchStart

        self._worker = threading.Thread(
            target=self._fetchWorker,
            args=(mode, want_normal, want_zwave, want_summer, want_scenes, pending_scheme_state),
            name="ToonFetch",
            daemon=True
        )
        self._worker.start()

    def _fetchWorker(self, mode, want_normal, want_zwave, want_summer, want_scenes,
                     pending_scheme_state):
        """Runs on a background thread. Only does HTTP requests and hands the
        raw results back through self._result_queue. It never calls Domoticz.*,
        touches Devices[...] or changes plugin state: fetch errors are
        collected in result["errors"] and handled by _processFetchResult()
        on the main thread."""
        result = {"mode": mode, "want_normal": want_normal, "want_scenes": want_scenes,
                  "started": time(), "errors": []}
        # Route every fetchJson() on this thread through the worker session,
        # and collect its errors instead of logging them here.
        self._thread_local.session = self.worker_session
        self._thread_local.errors = result["errors"]
        try:
            if pending_scheme_state is not None:
                done = self.fetchJson(
                    f"/happ_thermstat?action=changeSchemeState&state=2&temperatureState={pending_scheme_state}",
                    critical=False, quiet=True
                )
                result["scheme_state_failed"] = done is None

            thermostat_data = self.fetchJson("/happ_thermstat?action=getThermostatInfo")
            result["thermostat"] = thermostat_data
            if thermostat_data is None:
                # Toon unreachable: the other requests would only wait for
                # their timeouts as well.
                return

            if want_normal:
                result["rrd"] = self._fetchRrdBoilerValues()

            if want_normal and self.useBoilerValuesFile and time() >= self._boilerValuesSkipUntil:
                result["boiler_raw"] = self.fetchJson(BOILER_VALUES_PATH, critical=False, notFoundSentinel=True)
                result["boiler_fetched"] = True

            if want_zwave and not self._stop_event.is_set():
                result["zwave"] = self.fetchJson("/hdrv_zwave?action=getDevices.json", critical=False)

            if want_summer and not self._stop_event.is_set():
                result["summer"] = self.fetchJson("/tsc/tscSettings.userSettings.json", critical=False)

            if want_scenes and not self._stop_event.is_set():
                result["scenes_config"] = self.fetchJson(
                    "/hcb_config?action=getObjectConfigTree&package=happ_thermstat&internalAddress=thermostatStates",
                    critical=False
                )
                result["scenes_fetched"] = True
        finally:
            self._thread_local.errors = None
            if not self._stop_event.is_set():
                self._result_queue.put(result)
            with self._fetch_lock:
                self._fetch_in_progress = False

    def _processFetchResult(self, result):
        """Processes one completed fetch cycle's raw data: all Devices[...]
        reads/writes and all logging happen here, on the main thread."""
        self._cycleHadProblem = False
        for error in result.get("errors", []):
            self._handleFetchError(*error)

        if result.get("scheme_state_failed"):
            self.logProblem("Toon command failed (scene change after setpoint): no response from Toon.")

        cooldown_test = result["mode"] == "cooldown_test"
        thermostat_data = result.get("thermostat")

        if result.get("want_scenes") and not result.get("scenes_fetched"):
            # Not fetched in this cycle (Toon unreachable): try again next cycle.
            self._scenes_refresh_pending = True

        # Fetched before (or right after) a command from Domoticz: the
        # thermostat and scene data can still report the previous
        # scene/setpoint and would briefly undo the user's choice, so they are
        # skipped (the next cycle picks up the new state). Boiler, P1 and
        # summer mode data are not affected by a command and are used.
        stale = result.get("started", 0) < self._lastCommandTime + STALE_RESULT_GRACE
        if stale:
            Domoticz.Debug("Thermostat data of this cycle predates the last command, not used.")
            if result.get("want_scenes"):
                self._scenes_refresh_pending = True

        if thermostat_data is None:
            if cooldown_test:
                self.logProblem("No connection after cooldown. Check the device.")
            return
        if cooldown_test:
            Domoticz.Log("Connection restored after cooldown.")

        if not stale:
            self.updateThermostatDevices(thermostat_data)

        boiler_values, boiler_ok = self._processBoilerValuesResult(result)
        boiler_data = self._mergeBoilerData(boiler_values, thermostat_data, result.get("rrd"))
        if boiler_data:
            self.updateBoilerDevices(boiler_data)

        zwave_ok = True
        if self.useZwave and result.get("want_normal"):
            zw = result.get("zwave")
            zwave_ok = zw is not None
            if zw and (self.hasP1Addresses() or self.detectP1Addresses(zw)):
                self.updateZwaveDevices(zw)

        if self.useSummerMode:
            self._processSummerModeResult(result.get("summer"))

        # After a cooldown an optional boiler/Z-Wave error must not reset the
        # expected-downtime state, so only a normal cycle checks it.
        # A Toon that is still booting can answer with incomplete data, so a
        # cycle with a processing problem doesn't count as restored either.
        if (not cooldown_test and boiler_ok and zwave_ok and not self._cycleHadProblem
                and self.expectedDowntimeLogged):
            Domoticz.Log("Connection restored after expected restart.")
            self.expectedDowntimeLogged = False

        if result.get("scenes_fetched") and not stale:
            self._processScenesResult(result.get("scenes_config"))

    def _processSummerModeResult(self, data):
        if data is None or 'summerMode' not in data:
            return
        toon_summer_on = bool(data['summerMode'])
        if summerMode in Devices:
            if Devices[summerMode].nValue != (1 if toon_summer_on else 0):
                Domoticz.Log(f"Summer mode on the Toon: {'Aan' if toon_summer_on else 'Uit'}")
                UpdateDevice(summerMode, 1 if toon_summer_on else 0, "On" if toon_summer_on else "Off")
                if not toon_summer_on:
                    # Refresh the scenes in the next heartbeat cycle.
                    self._scenes_refresh_pending = True

    def _fetchRrdBoilerValues(self):
        """Fetch the latest boiler readings from the Toon's hcb_rrd loggers
        (worker thread). Only the last RRD_WINDOW seconds are requested, which
        keeps each response at a few hundred bytes. Loggers a Toon doesn't have
        just yield no value; failures are logged at debug level only."""
        values = {}
        since = int(time()) - RRD_WINDOW
        for key, logger in RRD_BOILER_LOGGERS.items():
            data = self.fetchJson(
                f"/hcb_rrd?action=getRrdData&loggerName={logger}&rra=30days&from={since}",
                critical=False, quiet=True
            )
            value = latestRrdValue(data)
            if value is not None:
                values[key] = value
        return values

    def _processBoilerValuesResult(self, result):
        """Handle the boilervalues.txt answer of a fetch cycle (main thread).

        Returns (data, ok). A 404 means the Toon is reachable but has no such
        file, so it counts as ok. After BOILER_VALUES_404_LIMIT consecutive 404s
        the file is skipped for BOILER_VALUES_RECHECK seconds; that is logged
        once and later re-checks stay at debug level."""
        if not result.get("boiler_fetched"):
            return None, True

        data = result.get("boiler_raw")
        if data is NOT_FOUND:
            self._boilerValues404Count += 1
            if self._boilerValues404Count >= BOILER_VALUES_404_LIMIT:
                self._boilerValuesSkipUntil = time() + BOILER_VALUES_RECHECK
                if not self._boilerValuesMissingLogged:
                    Domoticz.Log(
                        f"{BOILER_VALUES_PATH} not found on this Toon. Skipping it and using "
                        "getThermostatInfo and hcb_rrd for boiler data (checked again once a day). "
                        "Set UseBoilerValuesFile=no in config.txt to skip it from startup."
                    )
                    self._boilerValuesMissingLogged = True
                else:
                    Domoticz.Debug(f"{BOILER_VALUES_PATH} still not found, skipping for another day.")
            else:
                Domoticz.Debug(
                    f"{BOILER_VALUES_PATH} not found "
                    f"({self._boilerValues404Count}/{BOILER_VALUES_404_LIMIT})."
                )
            return None, True

        if data is not None:
            if self._boilerValuesMissingLogged:
                Domoticz.Log(f"{BOILER_VALUES_PATH} is available again.")
            self._boilerValues404Count = 0
            self._boilerValuesMissingLogged = False
            return data, True

        return None, False

    def commandFetchJson(self, path, description):
        """fetchJson() for commands from Domoticz. A failed command is always
        reported once (also during the expected downtime window) and does not
        start the heartbeat error cooldown."""
        result = self.fetchJson(path, critical=False, quiet=True)
        if result is None:
            Domoticz.Error(f"Toon command failed ({description}): no response from Toon.")
        return result

    # --- Fetch functies ---
    def fetchJson(self, path, critical=True, notFoundSentinel=False, quiet=False):
        """GET a Toon API path and return the decoded JSON, or None on an error.

        On the worker thread the error is only recorded (see _fetchWorker);
        on the main thread it is handled straight away."""
        if self._stop_event.is_set():
            return None
        try:
            url = f"http://{Parameters['Address']}:{Parameters['Port']}{path}"
            worker_session = getattr(self._thread_local, "session", None)
            if worker_session is not None:
                r = worker_session.get(url, timeout=WORKER_TIMEOUT)
            else:
                r = self.session.get(url, timeout=COMMAND_TIMEOUT)
            if notFoundSentinel and r.status_code == 404:
                return NOT_FOUND
            r.raise_for_status()
            return r.json()
        except Exception as e:
            error = (path, cleanError(e), critical, quiet, self.isExpectedDowntime())
            errors = getattr(self._thread_local, "errors", None)
            if errors is not None:
                errors.append(error)
            else:
                self._handleFetchError(*error)
            return None

    def _handleFetchError(self, path, errorText, critical, quiet, in_downtime):
        """Log a failed fetch and start the cooldown when needed (main thread)."""
        if in_downtime:
            self._noteExpectedDowntime()
            Domoticz.Debug(f"Fetch failed during expected restart ({path}): {errorText}")
            return
        if critical:
            if self.errorCooldown == 0:
                Domoticz.Error(f"Fetch failed ({path}): {errorText}")
                self.startCooldown()
        elif quiet:
            Domoticz.Debug(f"Optional fetch failed ({path}): {errorText}")
        else:
            now = time()
            last = self.optionalErrorLastLog.get(path, 0)
            if now - last >= OPTIONAL_ERROR_LOG_INTERVAL:
                Domoticz.Log(f"Optional fetch failed ({path}): {errorText}. Continuing without this data.")
                self.optionalErrorLastLog[path] = now
            else:
                Domoticz.Debug(f"Optional fetch still failing ({path}): {errorText}")

    def _processScenesResult(self, data):
        """Update the scene temperatures from a getObjectConfigTree answer.
        Main thread only. The active scene itself is synced from
        getThermostatInfo in updateThermostatDevices()."""
        old_scene_map = self.scene_map.copy()

        if data and 'states' in data and len(data['states']) > 0:
            new_scene_map = {}
            try:
                for s in data['states'][0]['state']:
                    id_ = int(s['id'][0])
                    temp = float(s['tempValue'][0]) / 100
                    if id_ in STATE_TO_SCENE:
                        new_scene_map[str(STATE_TO_SCENE[id_])] = temp
            except (KeyError, IndexError, TypeError, ValueError) as e:
                # Keep the previous scene temperatures on an unexpected answer.
                self.logProblem(f"Unexpected scene configuration from Toon, keeping previous scenes: {cleanError(e)}")
                new_scene_map = None
            if new_scene_map is not None:
                self.scene_map = new_scene_map

            if self.scene_map != old_scene_map:
                Domoticz.Log("Toon Scene settings updated.")
                for scene_id, temp in sorted(self.scene_map.items()):
                    scene_name = SCENE_LABELS.get(str(scene_id), str(scene_id))
                    Domoticz.Log(f"  {scene_name}: {temp:.1f}\u00B0C")

    def _syncSceneFromActiveState(self, value):
        """Set the Scene selector to the Toon's activeState (main thread)."""
        active_state = SafeInt(value)
        if active_state is None:
            Domoticz.Debug(f"Unexpected activeState from Toon: {value!r}")
            return
        toon_scene = STATE_TO_SCENE.get(active_state, SCENE_MANUAL)
        current_scene_val = SafeInt(Devices[scene].sValue) if scene in Devices else None
        if current_scene_val != toon_scene:
            UpdateDevice(scene, 0, str(toon_scene))

    def updateSceneFromSetpoint(self, setpoint, send=True):
        """Set the Scene selector to the scene whose temperature matches
        *setpoint*. With send=True (a setpoint command from Domoticz) the
        matching scene is also sent to the Toon; a poll never sends one."""
        if self.isSummerModeActive():
            Domoticz.Debug("Summer mode active, automatic scene sync from setpoint skipped.")
            return

        matched_scene_id = None
        for scene_id, temp in self.scene_map.items():
            if abs(temp - setpoint) < 0.05:
                matched_scene_id = int(scene_id)
                break
        current_scene_val = SafeInt(Devices[scene].sValue) if scene in Devices else None
        if matched_scene_id is not None and current_scene_val != matched_scene_id:
            UpdateDevice(scene, 0, str(matched_scene_id))
            newState = SCENE_TO_STATE.get(matched_scene_id, None)
            if newState is not None and send:
                # Sent by the next heartbeat fetch cycle, so this method
                # (called from onCommand too) never blocks.
                self._pending_scheme_state = newState
        elif matched_scene_id is None and current_scene_val != SCENE_MANUAL:
            UpdateDevice(scene, 0, str(SCENE_MANUAL))

    def updateThermostatDevices(self, Response):
        try:
            if 'currentTemp' in Response:
                UpdateDevice(curTemp, 0, "%.1f" % (float(Response['currentTemp']) / 100))
            if 'currentSetpoint' in Response:
                setpoint = float(Response['currentSetpoint']) / 100
                UpdateDevice(setTemp, 0, "%.1f" % setpoint)

                if not self.isSummerModeActive():
                    if 'activeState' in Response:
                        self._syncSceneFromActiveState(Response['activeState'])
                    else:
                        self.updateSceneFromSetpoint(setpoint, send=False)
                else:
                    Domoticz.Debug("Summer mode active, automatic scene sync from thermostat data skipped.")
            self.updateProgramInfo(Response)
            if 'programState' in Response:
                prog_idx = int(Response['programState'])
                if 0 <= prog_idx < len(programStates):
                    UpdateDevice(autoProgram, 0, programStates[prog_idx])
            if 'burnerInfo' in Response:
                burner_idx = int(Response['burnerInfo'])
                if 0 <= burner_idx < len(burnerInfos):
                    UpdateDevice(boilerState, 0, burnerInfos[burner_idx])
        except Exception as e:
            self.logProblem(f"Error processing thermostat data: {e}")

    def updateProgramInfo(self, Response):
        if all(k in Response for k in ("nextProgram","nextSetpoint","nextTime","nextState")):
            nextProgram = int(Response["nextProgram"])
            if nextProgram == -1:
                strInfo = "No program scheduled"
            elif nextProgram == 0:
                strInfo = "Program is off"
            else:
                dt = datetime.fromtimestamp(int(Response["nextTime"]))
                strNextTime = dt.strftime("%d-%m-%Y %H:%M:%S")
                next_state = int(Response["nextState"])
                # nextState uses the Toon's temperature states (0=Comfort ... 3=Weg)
                strNextProgram = SCENE_LABELS.get(str(STATE_TO_SCENE.get(next_state)), str(next_state))
                strNextSetpoint = "%.1f" % (float(Response["nextSetpoint"]) / 100)
                strInfo = f"Next program {strNextProgram} ({strNextSetpoint} C) at {strNextTime}"
            if programInfo in Devices and Devices[programInfo].sValue != strInfo:
                UpdateDevice(Unit=programInfo, nValue=0, sValue=strInfo)

    def _mergeBoilerData(self, boiler_data, thermostat_data, rrd_data=None):
        """Boiler modulation and boiler setpoint are also reported by
        getThermostatInfo (currentModulationLevel / currentInternalBoilerSetpoint),
        and boiler pressure (plus flow/return temperature on a patched Toon) by
        the hcb_rrd loggers. Some Toons have no usable boilervalues.txt, so use
        those as a fallback; values from boilervalues.txt win when present."""
        merged = {}
        if thermostat_data:
            modulation = thermostat_data.get('currentModulationLevel')
            if modulation is not None:
                try:
                    merged['boilerModulationLevel'] = int(float(modulation))
                except (TypeError, ValueError):
                    pass
            setpoint = thermostat_data.get('currentInternalBoilerSetpoint')
            if setpoint is not None:
                try:
                    merged['boilerSetpoint'] = float(setpoint)
                except (TypeError, ValueError):
                    pass
        if rrd_data:
            merged.update(rrd_data)
        if boiler_data:
            if boiler_data.get('dataStale'):
                # BoilerStatus marks its file stale when it has no fresh
                # OpenTherm readings (e.g. right after the Toon restarted).
                Domoticz.Debug(f"{BOILER_VALUES_PATH} is stale, its values are not used.")
            else:
                merged.update({k: v for k, v in boiler_data.items() if v is not None})
        return merged

    def updateBoilerDevices(self, data):
        try:
            def safe_update(unit, value, always=False):
                if unit in Devices:
                    dev = Devices[unit]
                    if always or dev.sValue != str(value):
                        UpdateDevice(unit, 0, str(value), always=always)

            pressure = validBoilerPressure(data.get('boilerPressure'))
            if pressure is not None:
                safe_update(boilerPressure, pressure, always=True)
            elif data.get('boilerPressure') is not None:
                # A Toon without (yet) an OpenTherm reading, e.g. just after its
                # restart, reports 0. Writing that would set off a false
                # "pressure too low" notification, so keep the last value.
                Domoticz.Debug(f"Invalid boiler pressure {data['boilerPressure']!r}, keeping the previous value.")

            if 'boilerSetpoint' in data and data['boilerSetpoint'] is not None:
                safe_update(boilerSetPoint, float(data['boilerSetpoint']))

            if 'boilerModulationLevel' in data and data['boilerModulationLevel'] is not None:
                safe_update(boilerModulation, int(data['boilerModulationLevel']), always=True)

            # Only Toons with the happ_thermstat logger patch report these, so
            # the devices are created on the first value instead of in onStart.
            for unit, key, name in ((boilerFlowTemp, 'boilerFlowTemp', "Ketel aanvoer"),
                                    (boilerReturnTemp, 'boilerReturnTemp', "Ketel retour")):
                if data.get(key) is None:
                    continue
                if unit not in Devices:
                    self.createDeviceIfNotExists(unit=unit, name=name, typeName="Temperature",
                                                 image=self.imageID)
                safe_update(unit, round(float(data[key]), 1), always=True)

        except Exception as e:
            self.logProblem(f"Error processing boiler data: {e}")

    def updateZwaveDevices(self, Response):
        """Update gas and electricity from a getDevices.json answer.

        Meter readings are cumulative counters. A missing or invalid reading
        must never be written as 0: Domoticz would see the counter drop and
        record a huge usage spike when the real value returns. So a device is
        only updated when all readings it needs are valid."""
        try:
            def safe_float(value):
                try:
                    result = float(value)
                except (ValueError, TypeError):
                    return None
                return None if math.isnan(result) or math.isinf(result) else result

            meters = {}
            for info in Response.values():
                if isinstance(info, dict) and 'internalAddress' in info:
                    meters[str(info['internalAddress'])] = info

            # --- Gas ---
            gas_info = meters.get(self.ia_gas)
            gas_val = safe_float(gas_info.get('CurrentGasQuantity')) if gas_info else None
            if gas_val is not None and gas_val > 0:
                UpdateDevice(Unit=gas, nValue=0, sValue=str(int(gas_val)))
            else:
                Domoticz.Debug(f"No valid gas reading for {self.ia_gas}, gas not updated.")

            # --- Electricity ---
            def read_meter(address, required):
                """(flow, quantity) for one meter, or None when unusable.
                Return meters (required=False) that the Toon doesn't list at
                all count as 0, e.g. a home without solar panels."""
                info = meters.get(address)
                if info is None:
                    return None if required else (0.0, 0.0)
                quantity = safe_float(info.get('CurrentElectricityQuantity'))
                if quantity is None:
                    return None
                flow = safe_float(info.get('CurrentElectricityFlow'))
                return (flow if flow is not None else 0.0, quantity)

            readings = {
                "DeliveredNT": read_meter(self.ia_ednt, True),
                "DeliveredLT": read_meter(self.ia_edlt, True),
                "ReceivedNT": read_meter(self.ia_ernt, False),
                "ReceivedLT": read_meter(self.ia_erlt, False),
            }
            missing = [name for name, value in readings.items() if value is None]
            if missing or readings["DeliveredNT"][1] + readings["DeliveredLT"][1] <= 0:
                self._zwaveIncompleteCount += 1
                if self._p1AutoDetected and self._zwaveIncompleteCount >= P1_REDETECT_AFTER:
                    Domoticz.Log("Electricity data still incomplete, detecting the P1-addresses again.")
                    self.ia_gas = self.ia_ednt = self.ia_edlt = self.ia_ernt = self.ia_erlt = ''
                    self._p1AutoDetected = False
                    self._zwaveIncompleteCount = 0
                    self._zwaveIncompleteLogged = False
                    return
                if not self._zwaveIncompleteLogged:
                    Domoticz.Log(
                        f"Incomplete electricity data from Toon (missing/invalid: {', '.join(missing) or 'delivered total is 0'}), "
                        "electricity not updated until the data is complete."
                    )
                    self._zwaveIncompleteLogged = True
                return
            self._zwaveIncompleteCount = 0
            if self._zwaveIncompleteLogged:
                Domoticz.Log("Electricity data from Toon complete again.")
                self._zwaveIncompleteLogged = False

            zwaveDeliveredNtFlow, zwaveDeliveredNtQ = readings["DeliveredNT"]
            zwaveDeliveredLtFlow, zwaveDeliveredLtQ = readings["DeliveredLT"]
            zwaveReceivedNtFlow, zwaveReceivedNtQ = readings["ReceivedNT"]
            zwaveReceivedLtFlow, zwaveReceivedLtQ = readings["ReceivedLT"]

            zwaveDeliveredFlow = int(zwaveDeliveredNtFlow + zwaveDeliveredLtFlow)
            zwaveDeliveredQ    = int(zwaveDeliveredNtQ + zwaveDeliveredLtQ)
            UpdateDevice(Unit=electricity, nValue=0, sValue=f"{zwaveDeliveredFlow};{zwaveDeliveredQ}")

            zwaveReceivedFlow = int(zwaveReceivedNtFlow + zwaveReceivedLtFlow)
            zwaveReceivedQ    = int(zwaveReceivedNtQ + zwaveReceivedLtQ)
            UpdateDevice(Unit=genElectricity, nValue=0, sValue=f"{zwaveReceivedFlow};{zwaveReceivedQ}")

            UpdateDevice(Unit=p1electricity, nValue=0, sValue="{};{};{};{};{};{}".format(
                int(zwaveDeliveredNtQ), int(zwaveDeliveredLtQ),
                int(zwaveReceivedNtQ), int(zwaveReceivedLtQ),
                zwaveDeliveredFlow, zwaveReceivedFlow
            ))
        except Exception as e:
            self.logProblem(f"Error processing Z-Wave data: {e}")

    def _dumpConfigToLog(self):
        Domoticz.Debug("Parameters:")
        for x in Parameters:
            Domoticz.Debug(f"'{x}':'{Parameters[x]}'")


# --- Global instance ---
_plugin = BasePlugin()
def onStart(): _plugin.onStart()
def onStop(): _plugin.onStop()
def onCommand(Unit, Command, Level, Hue): _plugin.onCommand(Unit, Command, Level, Hue)
def onHeartbeat(): _plugin.onHeartbeat()

# --- Helpers ---
def cleanError(e):
    msg = str(e).lower()
    if "refused" in msg: return "Connection refused"
    if "timeout" in msg: return "Timeout"
    if "max retries" in msg: return "Max retries reached"
    if "not found" in msg: return "Not found"
    return msg.split('(')[0].strip()

def latestRrdValue(data):
    """Return the newest numeric value from a getRrdData response
    ({"<epoch>": value, ...}), or None when there is none."""
    if not isinstance(data, dict):
        return None
    for ts in sorted(data, key=lambda k: SafeInt(k) or 0, reverse=True):
        try:
            value = float(data[ts])
        except (TypeError, ValueError):
            continue
        if not math.isnan(value):
            return value
    return None

def validBoilerPressure(value):
    """Boiler pressure in bar as a float, or None when it is missing or not a
    real reading. The Toon reports 0 (or nothing) when it has no OpenTherm
    pressure reading, for example while it starts up after a restart. A real
    boiler never reads exactly 0 bar: it drops gradually, so a low-pressure
    notification still fires well before that."""
    try:
        pressure = float(value)
    except (TypeError, ValueError):
        return None
    if math.isnan(pressure) or math.isinf(pressure) or pressure <= 0:
        return None
    return pressure

def isValidHHMM(value):
    """True for a 24-hour time in HH:MM format, e.g. '03:00'."""
    if len(value) != 5:
        return False
    try:
        datetime.strptime(value, "%H:%M")
        return True
    except ValueError:
        return False

def SafeInt(value):
    try:
        return int(value)
    except (ValueError, TypeError):
        return None

def UpdateDevice(Unit, nValue, sValue, always=False):
    try:
        if Unit in Devices:
            dev = Devices[Unit]
            if always or (dev.nValue != nValue) or (dev.sValue != str(sValue)):
                old_s = dev.sValue
                readable_new = sValue
                readable_old = old_s

                if Unit == scene:
                    readable_new = SCENE_LABELS.get(str(sValue), str(sValue))
                    readable_old = SCENE_LABELS.get(str(old_s), str(old_s))
                elif Unit == autoProgram:
                    readable_new = PROGRAM_LABELS.get(str(sValue), str(sValue))
                    readable_old = PROGRAM_LABELS.get(str(old_s), str(old_s))
                elif Unit == boilerState:
                    readable_new = BOILER_LABELS.get(str(sValue), str(sValue))
                    readable_old = BOILER_LABELS.get(str(old_s), str(old_s))
                elif Unit == summerMode:
                    readable_new = "Aan" if str(sValue) == "On" else "Uit"
                    readable_old = "Aan" if str(old_s) == "On" else "Uit"

                dev.Update(nValue=nValue, sValue=str(sValue))

                silent_units = [
                    gas, electricity, genElectricity, p1electricity,
                    boilerSetPoint, curTemp, boilerModulation, boilerPressure,
                    boilerFlowTemp, boilerReturnTemp
                ]

                if Unit not in silent_units:
                    Domoticz.Log(f"{dev.Name}: {readable_old} -> '{readable_new}'")
                Domoticz.Debug(f"{dev.Name}: {readable_old} -> '{readable_new}'")
    except Exception as e:
        Domoticz.Log(f"Update of device {Unit} failed: {e}")
