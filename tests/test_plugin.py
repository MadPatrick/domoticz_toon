"""Unit tests for the Toon plugin, against a fake Domoticz and a fake Toon.

Run from the repository root:  python3 -m unittest discover -s tests -v
Needs only the 'requests' package.
"""
import builtins
import importlib.util
import json
import os
import shutil
import sys
import tempfile
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

TESTS_DIR = os.path.dirname(os.path.abspath(__file__))
REPO_DIR = os.path.dirname(TESTS_DIR)
sys.path.insert(0, TESTS_DIR)

import Domoticz  # noqa: E402  (the fake module in this folder)


class FakeToon:
    """Local HTTP server that answers like a rooted Toon."""

    def __init__(self):
        self.up = True
        self.booting = False   # answers like a Toon that is still starting up
        self.slow = 0.0
        self.requests = []
        # temperatureState -> setpoint * 100 (0=Comfort, 1=Thuis, 2=Slapen, 3=Weg)
        self.temps = {0: 2000, 1: 1940, 2: 1600, 3: 1200}
        self.active = 1
        self.summer = False
        self.no_active_state = False
        toon = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_GET(self):
                toon.requests.append(self.path)
                if toon.slow:
                    time.sleep(toon.slow)
                if not toon.up:
                    self.send_response(500)
                    self.end_headers()
                    return
                body = toon.answer(self.path)
                if body is None:
                    self.send_response(404)
                    self.end_headers()
                    return
                data = json.dumps(body).encode()
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(data)

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.port = self.server.server_port
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def answer(self, path):
        if self.booting:
            if "getThermostatInfo" in path:
                return {"currentTemp": "2050", "programState": "-", "burnerInfo": "-"}
            if "getDevices" in path:
                return []
        if "tscSettings" in path:
            return {"summerMode": 1 if self.summer else 0}
        if "getThermostatInfo" in path and self.no_active_state:
            return {"currentTemp": "2050", "currentSetpoint": str(self.temps[self.active])}
        if "getThermostatInfo" in path:
            return {
                "currentTemp": "2050", "currentSetpoint": str(self.temps[self.active]),
                "activeState": str(self.active), "programState": "1", "burnerInfo": "0",
                "nextProgram": "1", "nextSetpoint": "1600", "nextTime": "1800000000", "nextState": "2",
                "currentModulationLevel": "30", "currentInternalBoilerSetpoint": "45",
            }
        if "getObjectConfigTree" in path:
            return {"states": [{"state": [
                {"id": [str(i)], "tempValue": [str(t)]} for i, t in self.temps.items()
            ]}]}
        if "hcb_rrd" in path:
            return {str(int(time.time()) - 60): 1.6} if "Pressure" in path else {}
        if "changeSchemeState" in path or "setSetpoint" in path:
            return {"result": "ok"}
        if "getDevices" in path:
            return {
                "dev_2.1": {"internalAddress": "2.1", "CurrentGasQuantity": "1234"},
                "dev_2.4": {"internalAddress": "2.4", "CurrentElectricityQuantity": "1000",
                            "CurrentElectricityFlow": "300"},
                "dev_2.6": {"internalAddress": "2.6", "CurrentElectricityQuantity": "2000",
                            "CurrentElectricityFlow": "0"},
            }
        return None  # boilervalues.txt and anything else: 404

    def stop(self):
        self.server.shutdown()
        self.server.server_close()


class ToonPluginTest(unittest.TestCase):

    def setUp(self):
        Domoticz.reset()
        self.toon = FakeToon()
        self.home = tempfile.mkdtemp()
        for name in ("config.example.txt", "Toon.zip", "Toon_inv.zip"):
            shutil.copy(os.path.join(REPO_DIR, name), self.home)
        builtins.Parameters = {
            "Address": "127.0.0.1", "Port": str(self.toon.port), "HomeFolder": self.home + "/",
            "RefreshInterval": "60", "SceneRefreshInterval": "3600", "EnableP1Data": "Yes",
            "ToonVersion": "v2", "P1Addresses": "", "EnableDebug": "false",
        }
        # A fresh plugin module per test (it keeps state in a module-level _plugin).
        spec = importlib.util.spec_from_file_location("toon_plugin", os.path.join(REPO_DIR, "plugin.py"))
        self.plugin = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(self.plugin)
        self.p = self.plugin._plugin

    def tearDown(self):
        self.p._stop_event.set()
        if self.p._worker is not None:
            self.p._worker.join(5)
        self.toon.stop()
        shutil.rmtree(self.home, ignore_errors=True)

    # --- helpers ---
    def wait_for_worker(self):
        for _ in range(200):
            with self.p._fetch_lock:
                if not self.p._fetch_in_progress:
                    return
            time.sleep(0.02)
        self.fail("worker did not finish")

    def drain(self):
        """Wait for the running cycle and process its result, without
        starting a new one (so the next onHeartbeat starts a fresh cycle)."""
        self.wait_for_worker()
        while not self.p._result_queue.empty():
            self.p._processFetchResult(self.p._result_queue.get_nowait())

    def start(self):
        self.plugin.onStart()
        self.wait_for_worker()
        self.plugin.onHeartbeat()
        self.drain()
        # Poll on every heartbeat in the tests (the real interval is tested separately).
        self.p.fetch_interval = 0
        self.outside_downtime()

    def outside_downtime(self):
        """A restart window that never contains the current time, so the
        tests don't depend on when they run."""
        self.p.isExpectedDowntime = lambda: False

    def inside_downtime(self):
        self.p.isExpectedDowntime = lambda: True

    def errors(self):
        return [m for level, m in Domoticz.LOG if level == "Error"]

    def cycle(self):
        """One heartbeat that starts a cycle, plus the heartbeat that processes it."""
        self.wait_for_worker()
        self.plugin.onHeartbeat()
        self.wait_for_worker()
        self.plugin.onHeartbeat()

    def assertNoWorkerDomoticzCalls(self):
        self.assertEqual(Domoticz.OFF_THREAD, [], "Domoticz was called from the worker thread")

    # --- tests ---
    def test_start_does_not_block_and_loads_everything(self):
        started = time.time()
        self.plugin.onStart()
        self.assertLess(time.time() - started, 1.0)
        self.wait_for_worker()
        self.plugin.onHeartbeat()
        self.assertEqual(self.p.scene_map, {"40": 20.0, "30": 19.4, "20": 16.0, "10": 12.0})
        self.assertEqual(Devices[4].sValue, "30")      # activeState 1 -> Thuis
        self.assertEqual(Devices[1].sValue, "20.5")    # temperature
        self.assertEqual(Devices[5].sValue, "1.6")     # pressure from hcb_rrd
        self.assertEqual(Devices[12].sValue, "30")     # modulation from getThermostatInfo
        self.assertEqual(self.p.ia_gas, "2.1")         # P1 detected from Z-Wave data
        self.assertEqual(Devices[7].sValue, "1234")    # gas
        self.assertEqual(Devices[10].sValue, "1000;2000;0;0;300;0")
        self.assertTrue(os.path.isfile(os.path.join(self.home, "config.txt")))
        self.assertNoWorkerDomoticzCalls()

    def test_boilervalues_skipped_after_three_404s(self):
        self.start()
        self.cycle()
        self.cycle()
        self.assertGreater(self.p._boilerValuesSkipUntil, time.time())
        before = len(self.toon.requests)
        self.cycle()
        self.assertFalse(any("boilervalues" in r for r in self.toon.requests[before:]))
        self.assertNoWorkerDomoticzCalls()

    def test_scene_command_sends_one_command(self):
        self.start()
        self.toon.active = 3   # Toon on Weg, so the scene changes
        self.cycle()
        self.drain()
        self.toon.requests.clear()
        self.plugin.onCommand(4, "Set Level", 30, 0)   # Thuis = 19.4
        self.assertEqual(self.toon.requests,
                         ["/happ_thermstat?action=changeSchemeState&state=2&temperatureState=1"])
        self.assertEqual(Devices[4].sValue, "30")
        self.assertEqual(Devices[2].sValue, "19.4")    # setpoint from the scene map

    def test_polls_only_every_refresh_interval(self):
        self.start()
        self.p.fetch_interval = 60
        self.toon.requests.clear()
        for _ in range(3):
            self.plugin.onHeartbeat()
            self.wait_for_worker()
        self.assertEqual(self.toon.requests, [])
        self.assertEqual(Domoticz.HEARTBEAT, [10])
        self.p._lastFetchStart -= 61
        self.plugin.onHeartbeat()
        self.wait_for_worker()
        self.assertTrue(any("getThermostatInfo" in r for r in self.toon.requests))

    # --- three polling speeds ---
    def settle_timers(self):
        """Fast/normal/slow all just ran; nothing is due yet."""
        now = time.time()
        self.p.fetch_interval = 60
        self.p._lastFetchStart = self.p._lastNormalTime = self.p._lastSlowTime = now
        self.toon.requests.clear()

    def run_one_cycle(self):
        self.plugin.onHeartbeat()
        self.wait_for_worker()
        self.plugin.onHeartbeat()

    def test_fast_cycle_only_reads_the_thermostat(self):
        self.start()
        self.settle_timers()
        self.p._lastFetchStart -= 21           # only the fast interval (20 s) has passed
        self.run_one_cycle()
        self.assertEqual(self.toon.requests, ["/happ_thermstat?action=getThermostatInfo"])
        self.assertNoWorkerDomoticzCalls()

    def test_nothing_is_fetched_before_the_fast_interval(self):
        self.start()
        self.settle_timers()
        self.p._lastFetchStart -= 10
        self.run_one_cycle()
        self.assertEqual(self.toon.requests, [])

    def test_normal_cycle_adds_boiler_loggers_and_zwave(self):
        self.start()
        self.settle_timers()
        self.p._lastNormalTime -= 61
        self.p._lastFetchStart -= 61
        self.run_one_cycle()
        paths = self.toon.requests
        self.assertTrue(any("getThermostatInfo" in r for r in paths))
        self.assertTrue(any("hcb_rrd" in r for r in paths))
        self.assertTrue(any("hdrv_zwave" in r for r in paths))
        self.assertFalse(any("hcb_config" in r or "tscSettings" in r for r in paths))

    def test_slow_cycle_adds_scenes(self):
        self.start()
        self.p.useSummerMode = True
        self.settle_timers()
        self.p._lastSlowTime -= 3601
        self.p._lastFetchStart -= 21
        self.run_one_cycle()
        paths = self.toon.requests
        self.assertTrue(any("hcb_config" in r for r in paths))
        self.assertFalse(any("hdrv_zwave" in r or "hcb_rrd" in r or "tscSettings" in r for r in paths))

    def test_summer_mode_is_read_with_the_normal_data(self):
        self.start()
        self.p.useSummerMode = True
        self.settle_timers()
        self.p._lastNormalTime -= 61
        self.p._lastFetchStart -= 61
        self.run_one_cycle()
        self.assertTrue(any("tscSettings" in r for r in self.toon.requests))

    def test_fast_cycle_keeps_boiler_and_gas_devices(self):
        self.start()
        self.assertEqual(Devices[5].sValue, "1.6")
        self.assertEqual(Devices[7].sValue, "1234")
        self.settle_timers()
        self.p._lastFetchStart -= 21
        self.run_one_cycle()
        self.assertEqual(Devices[5].sValue, "1.6")     # pressure not blanked
        self.assertEqual(Devices[7].sValue, "1234")    # gas not written as 0
        self.assertEqual(self.errors(), [])

    def test_interval_settings_have_defaults_and_fast_is_capped(self):
        self.plugin.onStart()
        self.wait_for_worker()
        self.assertEqual((self.p.fast_interval, self.p.fetch_interval, self.p.scene_interval),
                         (20, 60, 3600))                # FastRefreshInterval not set: default 20 s
        builtins.Parameters["FastRefreshInterval"] = "bad"
        builtins.Parameters["RefreshInterval"] = "10"
        self.p.fast_interval = self.p._intParam("FastRefreshInterval", 20)
        self.p.fetch_interval = self.p._intParam("RefreshInterval", 60)
        self.assertEqual(self.p.fast_interval, 20)
        self.assertEqual(self.p._fastInterval(), 10)    # never slower than the normal interval

    def test_new_devices_get_a_valid_start_value_and_icon_is_not_forced(self):
        self.start()
        # Counters get no start value: the first value is the real reading.
        self.assertEqual(Devices[8].updates[0], "300;3000")
        self.assertNotIn("0", Devices[7].updates)
        Devices[1].Image = 55                            # user picked another icon
        self.plugin.onStop()
        spec = importlib.util.spec_from_file_location("toon_plugin2", os.path.join(REPO_DIR, "plugin.py"))
        plugin2 = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(plugin2)
        plugin2.onStart()
        plugin2._plugin._worker.join(5)
        self.assertEqual(Devices[1].Image, 55)
        plugin2.onStop()

    def test_program_info_and_downtime_logging(self):
        self.start()
        self.assertTrue(Devices[6].sValue.startswith("Next program Slapen (16.0 C)"), Devices[6].sValue)
        self.inside_downtime()
        self.toon.up = False
        Domoticz.LOG.clear()
        self.cycle()
        self.cycle()
        restarts = [m for l, m in Domoticz.LOG if l == "Log" and "expected restart" in m]
        self.assertEqual(len(restarts), 1)
        self.assertFalse(any(l == "Error" for l, _ in Domoticz.LOG))
        self.assertEqual(self.p.errorCooldown, 0)

    def test_no_errors_while_toon_restarts(self):
        """Daily restart: offline, then booting with incomplete data, then back."""
        self.start()
        self.inside_downtime()
        Domoticz.LOG.clear()
        self.toon.up = False
        self.cycle()
        self.toon.up, self.toon.booting = True, True
        self.cycle()
        self.p.scene_map = {}
        self.p._processScenesResult({"states": [{"state": [{"id": "x"}]}]})
        self.assertEqual(self.errors(), [])
        self.assertEqual(self.p.errorCooldown, 0)
        self.assertEqual(len([m for l, m in Domoticz.LOG if l == "Log" and "not reachable during its expected restart" in m]), 1)
        self.toon.booting = False
        self.cycle()
        self.assertTrue(any("restored after expected restart" in m for _, m in Domoticz.LOG))
        self.assertEqual(self.errors(), [])

    def test_bad_data_outside_restart_window_is_an_error(self):
        self.start()
        self.toon.booting = True
        Domoticz.LOG.clear()
        self.cycle()
        self.assertTrue(any("thermostat data" in m for m in self.errors()), Domoticz.LOG)

    def test_cooldown_running_into_restart_window_logs_no_error(self):
        self.start()
        self.p.errorCooldown = 300
        self.p.lastErrorTime = time.time() - 400
        self.toon.up = False
        self.inside_downtime()
        Domoticz.LOG.clear()
        self.cycle()
        self.assertEqual(self.errors(), [])

    def test_restart_window_uses_server_time(self):
        p = self.p
        p.expectedDowntimeStart, p.expectedDowntimeEnd = "03:00", "04:00"
        real = self.plugin.datetime

        class Clock(real):
            moment = None

            @classmethod
            def now(cls, tz=None):
                return cls.moment

        self.plugin.datetime = Clock
        try:
            for hhmm, expected in (("02:59", False), ("03:00", True), ("03:30", True),
                                   ("04:00", True), ("04:01", False)):
                h, m = map(int, hhmm.split(":"))
                Clock.moment = real(2026, 11, 30, h, m)
                self.assertEqual(p.isExpectedDowntime(), expected, hhmm)
        finally:
            self.plugin.datetime = real

    def test_setpoint_matching_a_scene_is_sent_by_the_worker(self):
        self.start()
        self.plugin.onCommand(2, "Set Level", 16.0, 0)  # = Slapen
        self.assertEqual(self.p._pending_scheme_state, 2)
        self.assertEqual(Devices[4].sValue, "20")
        self.toon.requests.clear()
        self.wait_for_worker()
        self.plugin.onHeartbeat()
        self.wait_for_worker()
        self.assertIn("/happ_thermstat?action=changeSchemeState&state=2&temperatureState=2",
                      self.toon.requests)
        self.assertNoWorkerDomoticzCalls()

    def test_offline_toon_stops_cycle_early_and_starts_cooldown(self):
        self.start()
        self.toon.up = False
        self.toon.requests.clear()
        Domoticz.LOG.clear()
        self.p._lastSlowTime = 0   # a scene refresh is due
        self.plugin.onHeartbeat()
        self.wait_for_worker()
        self.assertEqual(len(self.toon.requests), 1)  # only getThermostatInfo
        self.plugin.onHeartbeat()
        self.assertEqual(self.p.errorCooldown, 300)
        self.assertTrue(any(level == "Error" and "Fetch failed" in msg for level, msg in Domoticz.LOG))
        self.assertTrue(self.p._scenes_refresh_pending)
        self.assertNoWorkerDomoticzCalls()

    def test_connection_restored_after_cooldown(self):
        self.start()
        self.p.errorCooldown = 300
        self.p.lastErrorTime = time.time() - 400
        Domoticz.LOG.clear()
        self.plugin.onHeartbeat()
        self.wait_for_worker()
        self.plugin.onHeartbeat()
        self.assertTrue(any("Connection restored after cooldown" in msg for _, msg in Domoticz.LOG))

    def test_failed_scene_change_after_setpoint_is_reported(self):
        self.start()
        self.plugin.onCommand(2, "Set Level", 16.0, 0)
        self.toon.up = False
        Domoticz.LOG.clear()
        self.wait_for_worker()
        self.plugin.onHeartbeat()
        self.wait_for_worker()
        self.plugin.onHeartbeat()
        self.assertTrue(any(level == "Error" and "scene change after setpoint" in msg
                            for level, msg in Domoticz.LOG))

    def test_summer_switch_follows_the_toon(self):
        with open(os.path.join(self.home, "config.example.txt"), "a", encoding="utf-8") as fh:
            fh.write("\nSummerMode=yes\n")
        self.toon.summer = True
        self.start()
        self.assertTrue(self.p.useSummerMode)
        self.assertEqual(Devices[14].nValue, 1)
        # A command from Domoticz changes nothing: no request, no config change,
        # and the switch is put back to the Toon's value.
        with open(os.path.join(self.home, "config.txt"), encoding="utf-8") as fh:
            config_before = fh.read()
        self.toon.requests.clear()
        self.plugin.onCommand(14, "Off", 0, 0)
        self.assertEqual(self.toon.requests, [])
        self.assertEqual(Devices[14].nValue, 1)
        with open(os.path.join(self.home, "config.txt"), encoding="utf-8") as fh:
            self.assertEqual(fh.read(), config_before)
        self.assertTrue(self.p.useSummerMode)
        # Summer mode switched off on the Toon: the switch follows.
        self.toon.summer = False
        self.toon.requests.clear()
        self.cycle()
        self.assertEqual(Devices[14].nValue, 0)
        self.wait_for_worker()   # the cycle started after it refreshes the scenes
        self.assertTrue(any("hcb_config" in r for r in self.toon.requests))

    def test_summer_switch_stays_off_when_not_followed(self):
        self.toon.summer = True
        self.start()
        self.assertFalse(self.p.useSummerMode)
        self.assertEqual(Devices[14].nValue, 0)
        self.assertFalse(any("tscSettings" in r for r in self.toon.requests))

    def test_result_after_a_command_keeps_boiler_and_p1_data(self):
        self.start()
        self.p.updateZwaveDevices({})        # nothing: devices keep their value
        Devices[5].Update(nValue=0, sValue="1.2")
        self.p._lastCommandTime = time.time() + 60   # every result now predates a command
        self.toon.active = 3                          # Weg on the Toon, Domoticz shows Thuis
        self.cycle()
        self.assertEqual(Devices[5].sValue, "1.6")    # boiler pressure still updated
        self.assertEqual(Devices[4].sValue, "30")     # scene not changed back
        self.assertEqual(self.errors(), [])

    def test_poll_without_active_state_never_sends_a_scene(self):
        self.start()
        self.p.scene_map = {"20": 16.0}
        self.toon.no_active_state = True
        self.toon.active = 2                          # setpoint 16.0 = Slapen
        self.cycle()
        self.assertEqual(Devices[4].sValue, "20")
        self.assertIsNone(self.p._pending_scheme_state)

    def test_p1_addresses_detected_again_after_incomplete_data(self):
        self.start()
        self.assertEqual(self.p.ia_ednt, "2.4")
        for _ in range(self.plugin.P1_REDETECT_AFTER):
            self.p.updateZwaveDevices({"dev_3.1": {"internalAddress": "3.1"}})
        self.assertFalse(self.p.hasP1Addresses())
        self.p.detectP1Addresses({"dev_3.1": {"internalAddress": "3.1"}, "dev_3.4": {"internalAddress": "3.4"}})
        self.assertEqual(self.p.ia_ednt, "3.4")

    def test_manual_p1_addresses_are_never_replaced(self):
        builtins.Parameters["P1Addresses"] = "2.1;2.4;2.6;2.5;2.7"
        self.start()
        for _ in range(self.plugin.P1_REDETECT_AFTER + 1):
            self.p.updateZwaveDevices({})
        self.assertEqual(self.p.ia_ednt, "2.4")

    def test_request_timeouts_fit_in_on_stop(self):
        self.assertLess(sum(self.plugin.WORKER_TIMEOUT), 9)
        self.assertLessEqual(sum(self.plugin.COMMAND_TIMEOUT), 7)

    def test_on_stop_waits_for_a_slow_worker(self):
        self.start()
        self.toon.slow = 2
        self.p._lastCommandTime = 0
        self.plugin.onHeartbeat()
        time.sleep(0.2)
        self.plugin.onStop()
        self.assertFalse(self.p._worker.is_alive())
        self.assertNoWorkerDomoticzCalls()

    def test_missing_meter_reading_never_writes_zero(self):
        self.start()
        before = list(Devices[8].updates)
        self.p.updateZwaveDevices({"dev_2.1": {"internalAddress": "2.1", "CurrentGasQuantity": "nan"}})
        self.assertEqual(Devices[8].updates, before)
        self.assertEqual(Devices[7].sValue, "1234")


    def test_zero_boiler_pressure_after_restart_is_not_written(self):
        """After the daily restart the Toon briefly reports 0 bar; that must not
        reach the device (it set off a 'pressure too low' notification)."""
        self.start()
        self.assertEqual(Devices[5].sValue, "1.6")
        before = list(Devices[5].updates)
        self.p.updateBoilerDevices({"boilerPressure": 0})
        self.p.updateBoilerDevices({"boilerPressure": "0.0"})
        self.p.updateBoilerDevices({"boilerPressure": "nan"})
        self.assertEqual(Devices[5].updates, before)
        self.assertEqual(Devices[5].sValue, "1.6")
        self.p.updateBoilerDevices({"boilerPressure": 1.4})
        self.assertEqual(Devices[5].sValue, "1.4")

    def test_stale_boilervalues_file_is_ignored(self):
        merged = self.p._mergeBoilerData(
            {"boilerPressure": 0, "boilerModulationLevel": 0, "dataStale": True},
            {"currentModulationLevel": "30"}, {"boilerPressure": 1.6})
        self.assertEqual(merged["boilerPressure"], 1.6)
        self.assertEqual(merged["boilerModulationLevel"], 30)


class HelperTest(unittest.TestCase):

    def setUp(self):
        builtins.Devices = {}
        spec = importlib.util.spec_from_file_location("toon_plugin_helpers", os.path.join(REPO_DIR, "plugin.py"))
        self.plugin = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(self.plugin)

    def test_valid_boiler_pressure(self):
        v = self.plugin.validBoilerPressure
        self.assertEqual(v("1.6"), 1.6)
        self.assertEqual(v(0.4), 0.4)
        for bad in (0, "0", "0.0", -1, None, "", "nan", "inf"):
            self.assertIsNone(v(bad), bad)

    def test_valid_hhmm(self):
        self.assertTrue(self.plugin.isValidHHMM("03:00"))
        self.assertTrue(self.plugin.isValidHHMM("23:59"))
        self.assertFalse(self.plugin.isValidHHMM("25:00"))
        self.assertFalse(self.plugin.isValidHHMM("3:00"))

    def test_latest_rrd_value(self):
        self.assertEqual(self.plugin.latestRrdValue({"100": 1.2, "200": 1.5, "300": "nan"}), 1.5)
        self.assertIsNone(self.plugin.latestRrdValue({}))
        self.assertIsNone(self.plugin.latestRrdValue(None))

    def test_scene_maps_are_consistent(self):
        for level, state in self.plugin.SCENE_TO_STATE.items():
            self.assertEqual(self.plugin.STATE_TO_SCENE[state], level)
            self.assertIn(str(level), self.plugin.SCENE_LABELS)


if __name__ == "__main__":
    unittest.main()
