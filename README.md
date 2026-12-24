# domoticz-rooted-toon 🏠🌡️
![Status](https://img.shields.io/badge/Status-Stable-brightgreen)
![Domoticz](https://img.shields.io/badge/Domoticz-Python%20Plugin%20Framework-blue)
![Python](https://img.shields.io/badge/Python-3.x-yellow)
![License](https://img.shields.io/badge/License-GPL--2.0-lightgrey)

A Python plugin to interface Domoticz with a **rooted Toon thermostat**.

This plugin enables full control over setpoints and program synchronization, while providing extensive monitoring of energy data (via P1 port or Z-Wave) and boiler status.

## 📥 Installation

### Prerequisites

1. A recent Domoticz installation with Python plugin support enabled.
2. Python 3 with the matching Python development package for your system.
3. Install the required Python library:

```bash
sudo apt-get update
sudo apt-get install python3 python3-dev python3-requests
```

Or install the Python dependency with pip:

```bash
python3 -m pip install -r requirements.txt
```

`Domoticz` is provided by Domoticz and is not a pip dependency.

### Install the plugin

Follow these steps to install the plugin in your Domoticz environment.

1.  Navigate to the `plugins` directory in your Domoticz installation:
    ```bash
    cd domoticz/plugins
    ```
2.  Clone the repository:
    ```bash
    git clone https://github.com/MadPatrick/domoticz_toon Toon_Thermostat
    ```
3.  *(Optional — only needed for Summer Mode)* **Create a symlink** on the Toon via SSH so the plugin can read the settings file:
    ```bash
    ln -s /mnt/data/tsc/tscSettings.userSettings.json /qmf/www/tsc/tscSettings.userSettings.json
    ```
    > ℹ️ Skip this step if you do not plan to use the Summer Mode feature.
4.  **Restart** Domoticz to load the plugin:
    ```bash
    sudo systemctl restart domoticz
    ```

---

## ⚙️ Key Functionality Overview

The plugin provides **bidirectional synchronization** and comprehensive monitoring of your Toon:

### Thermostat & Programs
* **Room Temperature** 🌡️: Displays the current measured temperature.
* **Setpoint** (Read & Write): Allows reading and writing the desired temperature.
* **Scene Synchronization**: Automatic synchronization between the setpoint and Toon Scenes:
    * **Away / Sleep / Home / Comfort / Manual**
* **Program Status**: Shows the current program mode:
    * **Off / On / Temporary / Vacation**
* **Program Info**: Detailed information on the next scheduled program (time, setpoint, and state).

### Boiler & Heating System
* **Boiler Status**: Displays the current burner activity:
    * **Off / CH** (Central Heating) / **HW** (Hot Water)
* **Boiler Pressure**
* **Boiler Modulation Percentage**
* **Boiler Internal Setpoint**

### Energy Monitoring (P1 / Z-Wave)
* **Gas Consumption** (Z-Wave / P1 port).
* **Power Consumption**: Delivered (normal and low tariff).
* **Power Production**: Generated/Received (normal and low tariff, for solar PV).
* **Combined P1 Electricity Meter**: A single Domoticz device combining all flows.

### System & Compatibility
* Support for **Toon v1, v2, and user-defined** Z-Wave/P1 address mappings.
* **Automatic Cooldown**: Implements a pause/timeout mechanism when the Toon becomes unreachable, preventing Domoticz error spam.

---

## 📝 `config.txt`

The plugin's settings file is `config.txt` in the plugin directory. It is **not** part of the repository, so `git pull` never overwrites your settings. On the first start the plugin creates it from `config.example.txt`; you can also copy it yourself:

```bash
cp config.example.txt config.txt
```

> ℹ️ **Updating from a version before this change:** `config.txt` used to be in the repository. If you changed it (or toggled the Summer Mode switch), `git pull` stops with *"local changes would be overwritten"*. Keep your settings like this:
> ```bash
> cp config.txt config.txt.bak && git checkout config.txt && git pull && mv config.txt.bak config.txt
> ```

---

## 🕒 Configurable Downtime Window (`config.txt`)

The Toon performs a daily reboot, typically between **03:00 and 04:00**. During this window the plugin suppresses error logging. You can customize this window by editing the `config.txt` file in the plugin directory:

```ini
# Expected daily reboot window of the Toon
# Times in HH:MM format (24-hour)
DowntimeStart=03:00
DowntimeEnd=04:00
```

If the file is missing, the plugin falls back to the built-in defaults (`03:00`–`04:00`). A log message will indicate which values are in use at startup.

### ☀️ Summer Mode (`SummerMode`)

When Summer Mode is active, all Toon scene setpoints are usually set to a low value (e.g. 10 C) because heating is not needed. The plugin therefore stops automatic scene refresh/synchronization from Toon while Summer Mode is active, so Domoticz will not bounce between scenes that all have the same target temperature.

In Summer Mode the Scene selector in Domoticz is **fully manual**: the plugin will not override it automatically. You can freely switch between Weg, Slapen, Thuis, Comfort, or Manual at any time. Selecting Weg, Slapen, Thuis, or Comfort still sends the scene state to Toon; the plugin just does not force a cached scene setpoint first. This keeps Slapen usable at night for the screen sleep behavior while avoiding setpoint oscillation.

The Toon is leading: switch summer mode on or off on the Toon itself. To let the plugin follow it, add this line to `config.txt`:

```ini
SummerMode=yes
```

The **Zomermodus** switch in Domoticz then shows the Toon's summer mode (read with the normal refresh interval). It is a display only: switching it in Domoticz does not change the Toon or `config.txt`, and the plugin puts it back to the Toon's value.

Set it back to `no` (or remove the line) to stop following the Toon; the switch then stays off:

```ini
SummerMode=no
```

> ⚠️ **Prerequisite**: Summer Mode requires the symlink on the Toon described in the [Installation](#-installation) section (step 3). Without it, the plugin cannot read the `tscSettings.userSettings.json` file and Summer Mode will not function.

### 🔥 Boiler values (`UseBoilerValuesFile`)

Some Toons have no working `/boilerstatus/boilervalues.txt`. Set `UseBoilerValuesFile=no` to skip that file from the start; boiler modulation and setpoint then come from `getThermostatInfo`, and boiler pressure from the `hcb_rrd` loggers. Without this setting the plugin stops asking for the file by itself after three 404 answers (and checks again once a day).

---

## 🔌 P1 / Z-Wave Address Configuration (Advanced)

**⚠️ Use at your own risk.** The internal Z-Wave/P1 device addresses may vary across Toon versions and installations.

The plugin provides automatic mapping of the P1 addresses, 
Select the type of Toon (v1 or V2) and leave the field **"P1 Addresses"** empty
After completion and added the plugin check the log. You will see the devices which have been found.

If they are incorrect, you may need to specify the addresses manually:

1.  **Find the Addresses**: Open the JSON link in your browser to view the live internal addresses:
    ```
    http://TOON_IP/hdrv_zwave?action=getDevices.json
    ```
2.  **Identification**: Search the JSON output for the Z-Wave devices (*e.g., dev\_2.1, dev\_2.4, dev\_3.1*) and identify which contain relevant values (e.g., `CurrentElectricityFlow`, `CurrentGasQuantity`). Note that different Toons might use `dev_2.x` or `dev_3.x` structures.

    **Example for an Electricity Meter:**
    If `dev_2.4` shows values in the fields **CurrentElectricityFlow** and **CurrentElectricityQuantity**, it is likely one of the electricity meters.

    ![image](https://user-images.githubusercontent.com/81873830/214092186-e73b1482-96ec-4488-b056-1754836a0d1b.png)

3.  **Address Sequence**: Enter the internal Z-Wave/P1 addresses into the plugin's configuration in the following **required order**, separated by a semicolon (**;**):

    ```
    Gas ; elec_delivered_normal ; elec_delivered_low ; elec_received_normal ; elec_received_low
    ```
    *Example: `2.1;2.4;2.6;2.5;2.7`*

---

## 📟 Configuration Menu in Domoticz

Set up the connection details and Z-Wave/P1 behavior of the plugin via the Domoticz hardware setup menu.

<img width="693" height="374" alt="image" src="https://github.com/user-attachments/assets/7ec88de3-7ca1-4554-a371-835a3ca6d8e5" />


### 🕒 Polling speeds

The plugin reads the Toon at three speeds, each with its own setting in the hardware menu:

| Setting | Default | What is read |
|---|---|---|
| Fast refresh interval | 20 s | Thermostat: temperature, setpoint, program, burner, modulation, boiler setpoint (`getThermostatInfo`) |
| Normal refresh interval | 1 m | Boiler flow/return temperature and pressure (`hcb_rrd`, `boilervalues.txt`), P1/Z-Wave (`hdrv_zwave`) and summer mode (`tscSettings`) |
| Slow refresh interval | 1 hr | Scenes (`hcb_config`) |

The fast interval is never slower than the normal one. Existing installations keep their *Refresh interval* (now the normal interval) and *Scene refresh interval* (now the slow interval); only the fast interval is new. Summer mode is read with the normal interval.

## 📲 Installed Domoticz Devices

A list of the devices created by the plugin in your Domoticz Devices tab.
<img width="922" height="404" alt="image" src="https://github.com/user-attachments/assets/3bdb38ff-4f2e-4a1a-b2db-9d9cf0bdc621" />



**Boiler flow/return temperature:** on a Toon with the `happ_thermstat` logger patch (which restores the `thermstat_boilerTemp` and `thermstat_boilerRetTemp` loggers), the plugin also creates **Ketel aanvoer** and **Ketel retour** temperature devices as soon as the first reading comes in. Boiler pressure is read from the `thermstat_boilerChPressure` logger as well, so it keeps working on Toons without `/boilerstatus/boilervalues.txt`.

---

## 🧪 Tests

The tests run the plugin against a fake Domoticz module and a local fake Toon, so no Domoticz or Toon is needed:

```bash
python3 -m unittest discover -s tests -v
```

They also run on GitHub for every pull request.
