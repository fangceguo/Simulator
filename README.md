# SUMO Traffic Simulation — South Kensington, London

**Author:** Created by Fangce Guo

This folder contains an Eclipse SUMO simulation model of South Kensington / Knightsbridge, London (~2.63 km × 1.45 km, left-hand traffic) along with a configurable multi-class demand generator supporting **editable Origin–Destination (OD) matrices** as well as random trip generation.

---

## 1. Key Files Overview

| File / Folder | Purpose |
| :--- | :--- |
| `demand_config.json` | **Main configuration file** controlling `demand_mode` (`"od"` or `"random"`), demand scaling, vehicle/pedestrian classes, and `<vType>` parameters. |
| `od_matrices/` | **Editable CSV OD matrices** (`od_passenger.csv`, `od_truck.csv`, `od_pedestrian.csv`, `od_bus.csv`) and zone street lookup (`zones_info.csv`). |
| `districts.taz.xml` | Traffic Analysis Zone (TAZ) definitions partitioning the network into **16 geographic zones (`4 × 4` grid, `TAZ_01_R1C1` to `TAZ_16_R4C4`)**. |
| `generate_zones.py` | Helper script to change the number of TAZ grid columns/rows (`--cols`, `--rows`) and regenerate `districts.taz.xml` + starter OD CSVs. |
| `generate_demand.bat` | **One-click demand launcher** on Windows that reads `demand_config.json` (and `od_matrices/*.csv`), generates validated `.trips.xml` files, and updates `osm.sumocfg`. |
| `generate_demand.py` | Python demand generator script called by `generate_demand.bat` (supports `--mode`, `--scale`, `--end`, `--dry-run`). |
| `signal_config.json` | **Editable signal control configuration** for all 12 traffic light controllers (`queue_adaptive`, `fixed_time`, `sumo_default`, or `custom`). |
| `run_traci.bat` | **One-click TraCI launcher** that opens `sumo-gui` (or `--headless`) under live Python TraCI signal control and logs `signal_metrics.csv`. |
| `traci_signal_control.py` | Python TraCI signal controller with real-time queue/pressure control, safe yellow/all-red intergreens, and a custom Python control hook. |
| `detectors.add.xml` | **Inductive loop detectors (`<inductionLoop>` / E1)** monitoring motor-vehicle flow on Kensington Road link `-1070232809` (loaded via `osm.sumocfg`). |
| `loop_output.xml` | Recorded `300` s (5-minute) vehicle counts, hourly flow rates, occupancy, and speed from `detectors.add.xml`. |
| `osm.sumocfg` | Main SUMO simulation configuration file (double-click to open without TraCI, or run **`run_traci.bat`** to run with TraCI signal control). |
| `osm.view.xml` | SUMO GUI display settings (`real world` styling with enlarged, high-contrast pedestrians). |
| `osm.net.xml` | SUMO road/footpath network (1,579 normal edges, 1,135 junctions, 12 actuated traffic light controllers). |

---

## 2. Step-by-Step: Update OD / Parameters & Run the Simulation

1. **Edit the OD matrix or parameters**:
   * To change zone-to-zone flows: edit the `.csv` file in `od_matrices/` (e.g., `od_matrices/od_passenger.csv`) in Excel or any text editor and save.
   * To change `demand_scale`, vehicle classes, or driving parameters: edit **`demand_config.json`** and save.
2. **Regenerate the trips**:
   * Double-click **`generate_demand.bat`** *(or run `generate_demand.bat` in Command Prompt / PowerShell)*.
   * This runs SUMO's `od2trips` + `duarouter` validation for each enabled class and updates `osm.sumocfg`.
3. **Run or reload in SUMO**:
   * **If `sumo-gui` is closed**: Double-click **`osm.sumocfg`** (or **`run.bat`**), then click **Play (`▶`)**.
   * **If `sumo-gui` is already open**:
     * Press **`Ctrl+R`** (*File → Reload*) to reload updated trip files and `<vType>` parameters.
     * If you edited `osm.view.xml`, **close and reopen `osm.sumocfg`**.

---

## 3. Traffic Analysis Zones (TAZ) & Editable OD Matrices

The South Kensington network is divided into **16 geographic zones (`4 × 4` grid)** defined in `districts.taz.xml` (`R1`–`R4` = North to South, `C1`–`C4` = West to East; see `od_matrices/zones_info.csv` for edge counts):

| Zone ID | Grid (`Row, Col`) | Key Streets |
| :--- | :--- | :--- |
| `TAZ_01_R1C1` | Row 1 (North), Col 1 (West) | Kensington Road, Victoria Road, Prince of Wales Terrace |
| `TAZ_02_R1C2` | Row 1 (North), Col 2 | Hyde Park Gate, Kensington Road, Kensington Gore |
| `TAZ_03_R1C3` | Row 1 (North), Col 3 | Kensington Gore, Kensington Road, Jay Mews |
| `TAZ_04_R1C4` | Row 1 (North), Col 4 (East) | Rutland Gate, Kensington Road, Portland Gate |
| `TAZ_05_R2C1` | Row 2, Col 1 (West) | Victoria Road, Canning Place, St Alban's Grove |
| `TAZ_06_R2C2` | Row 2, Col 2 | Hyde Park Gate, Queen's Gate Mews, Prince Consort Road |
| `TAZ_07_R2C3` | Row 2, Col 3 | Exhibition Road, Prince's Gardens, Ennismore Gardens |
| `TAZ_08_R2C4` | Row 2, Col 4 (East) | Rutland Gate, Ennismore Mews, Ennismore Gardens |
| `TAZ_09_R3C1` | Row 3, Col 1 (West) | Launceston Place, Gloucester Road, Victoria Grove |
| `TAZ_10_R3C2` | Row 3, Col 2 | Elvaston Place, Elvaston Mews, Queen's Gate Place |
| `TAZ_11_R3C3` | Row 3, Col 3 | Dangoor Plaza, Exhibition Road, Imperial College Road |
| `TAZ_12_R3C4` | Row 3, Col 4 (East) | Brompton Road, Cheval Place, Egerton Terrace |
| `TAZ_13_R4C1` | Row 4 (South), Col 1 (West) | Emperor's Gate, Cornwall Gardens, Grenville Place |
| `TAZ_14_R4C2` | Row 4 (South), Col 2 | Queen's Gate Gardens, Cromwell Road, Queen's Gate |
| `TAZ_15_R4C3` | Row 4 (South), Col 3 | Thurloe Place, Cromwell Road, Exhibition Road |
| `TAZ_16_R4C4` | Row 4 (South), Col 4 (East) | Egerton Gardens, Brompton Road, Egerton Terrace |

### A. Editing the 16×16 OD Matrix CSVs (`od_matrices/*.csv`)
Each class points to its own CSV via `"od_file"` in `demand_config.json` (e.g., `"od_matrices/od_passenger.csv"`). Rows are **Origins** and columns are **Destinations** (values are **hourly flow rates** when `"od_units": "per_hour"`, multiplied by `global.demand_scale`):

```csv
origin\destination,TAZ_01_R1C1,TAZ_02_R1C2,...,TAZ_16_R4C4
TAZ_01_R1C1,5,44,...,65
TAZ_02_R1C2,44,5,...,49
...
```
*(Tip: If you want exact unscaled counts from your CSV, set `"demand_scale": 1.0` in `demand_config.json`.)*

### B. Changing the Number of Zones Later (`generate_zones.py`)
If you ever want to resize the TAZ grid (for example to `5 × 4 = 20` zones or `6 × 4 = 24` zones), run:
```bat
F:\anaconda3\python.exe generate_zones.py --cols 5 --rows 4
generate_demand.bat
```

### C. Optional Time-Sliced Long-Format OD CSV
If you need time-varying OD flows (e.g., separate half-hour matrices in one file), `generate_demand.py` also automatically accepts a column-based CSV with `begin,end,origin,destination,flow`:
```csv
begin,end,origin,destination,flow
0,1800,TAZ_01_R1C1,TAZ_16_R4C4,45
1800,3600,TAZ_01_R1C1,TAZ_16_R4C4,90
```

### D. Switching Between `"od"` Mode and `"random"` Mode
* In `demand_config.json`, `"demand_mode": "od"` under `"global"` uses `"od_file"` for every class that defines one (and automatically falls back to `"random"` for classes without `"od_file"`).
* Set `"demand_mode": "random"` (globally or on a specific class, or pass `generate_demand.bat --mode random`) to use `vehicles_per_hour` / `persons_per_hour` with `randomTrips.py` instead.

---

## 4. How to Change Demand Scaling & Horizons

* **Global multiplier (`global.demand_scale`)**: Scales all OD cells (and random rates) proportionally—for example, `"demand_scale": 0.3` runs at 30% of the nominal hourly flows, while `1.0` runs at 100%.
* **CLI overrides** (without editing `demand_config.json`):
  ```bat
  generate_demand.bat --dry-run
  generate_demand.bat --scale 1.0
  generate_demand.bat --mode random --end 7200
  ```

---

## 5. How to Enable or Add Vehicle Classes

### A. Enable Built-In Templates
In `demand_config.json`, change `"enabled": false` to `"enabled": true` on **`bus`** (already linked to `od_matrices/od_bus.csv`), **`delivery`**, **`motorcycle`**, or **`bicycle`**, then run `generate_demand.bat`.

### B. Add a New Class (e.g., Autonomous Cars vs. Human-Driven Cars)
1. Copy `od_matrices/od_passenger.csv` to a new CSV (e.g., `od_matrices/od_av.csv`) and edit its flows.
2. Add a new object to `"vehicle_classes"` in `demand_config.json` with a unique `"name"`, `"prefix"`, and `"output_file"`:
```json
{
  "name": "autonomous_car",
  "enabled": true,
  "vclass": "passenger",
  "prefix": "av",
  "output_file": "osm.av.trips.xml",
  "od_file": "od_matrices/od_av.csv",
  "fringe_factor": 5.0,
  "lanes_weighted": true,
  "depart_lane": "best",
  "fringe_depart_speed": "max",
  "vtype_attributes": {
    "carFollowModel": "IDM",
    "tau": "0.6",
    "accel": "2.8",
    "decel": "4.5",
    "color": "0,255,255"
  }
}
```

---

## 6. Updating Vehicle Parameters & Visual Settings

* **Driver / Vehicle Physics (`vtype_attributes`)**: Supports any SUMO `<vType>` attribute (`carFollowModel`, `sigma`, `tau`, `accel`, `decel`, `maxSpeed`, `length`, `color`).
* **Pedestrian & TAZ Visibility in `sumo-gui`**:
  * Pedestrians use bright magenta (`"255,0,255"`) with `person_minSize="6.00"` and `person_exaggeration="4.00"` in `osm.view.xml`.
  * Press **`F9`** (*View Settings*) → **Persons** / **Vehicles** / **Additional** tabs to adjust exaggeration or display TAZ labels (`Draw TAZ` / `Show additional name`) live.

---

## 7. Controlling Traffic Signals via Python TraCI

Instead of opening `osm.sumocfg` directly (which uses SUMO's embedded `osm.net.xml` timings), run **`run_traci.bat`** to control the 12 traffic signals in real time via Python TraCI.

### A. Running with TraCI
```bat
REM Double-click run_traci.bat, or run in terminal (launches sumo-gui + TraCI):
run_traci.bat

REM Fast headless batch simulation (no GUI) for 1800s:
run_traci.bat --headless -e 1800

REM Override all signals with a specific strategy on the command line:
run_traci.bat --strategy fixed_time
run_traci.bat --strategy custom
```
At the end of every run (or when `sumo-gui` is closed), per-intersection phase switches, average queue lengths, maximum queues, and waiting times are saved to **`signal_metrics.csv`**.

### B. Editing `signal_config.json`
`signal_config.json` lists all 12 signal controllers (with readable aliases like `cromwell_exhibition`, `cromwell_queens_gate`, `kensington_queens_gate`, etc.). For each controller you can set:
* `"strategy"`:
  * `"queue_adaptive"` *(default on multi-stage junctions)*: Polls real-time queued vehicles (`getLastStepHaltingNumber`), approaching vehicles, and waiting age per green stage, enforcing `min_green` (`8` s) and `max_green` (`50` s) with automatic `3` s yellow (+ optional `all_red_duration`) transitions.
  * `"fixed_time"` *(default on 1-stage pedestrian crossings)*: Applies the exact phase `"duration"` values and green-wave `"offset"` from `signal_config.json` without editing `osm.net.xml`.
  * `"sumo_default"`: Leaves that specific intersection under SUMO's built-in logic (useful when testing TraCI control on only 1 or 2 target intersections).
  * `"custom"`: Calls `custom_select_green_stage(...)` at the top of `traci_signal_control.py` so you can plug in custom RL, MPC, or CAV-priority algorithms in a few lines of Python.
* `"enabled": false`: Equivalent to `"sumo_default"` (disables TraCI override on that signal).

---

## 8. Inductive Loop Detectors (Link Flow Monitoring)

Inductive loop detectors (`<inductionLoop>`, E1) are defined in **`detectors.add.xml`** and loaded automatically via `<additional-files>` in `osm.sumocfg`.

### A. Installed Detectors
* **Monitored Link**: Kensington Road link `-1070232809` (approaching signal `12196781`), with one loop on each vehicle lane (`-1070232809_0` and `-1070232809_1`) placed `10` m upstream of the stop line (`pos="-10"`, `period="300"` s):
  ```xml
  <inductionLoop id="loop_-1070232809_0" name="Kensington Rd (-1070232809) Lane 0" lane="-1070232809_0" pos="-10" friendlyPos="true" period="300" file="loop_output.xml"/>
  <inductionLoop id="loop_-1070232809_1" name="Kensington Rd (-1070232809) Lane 1" lane="-1070232809_1" pos="-10" friendlyPos="true" period="300" file="loop_output.xml"/>
  ```
* **Vehicles Only (Pedestrians Excluded)**: By default in SUMO, `<inductionLoop>` detects **vehicles only** and completely ignores `<person>` pedestrians. To restrict detection further to specific vehicle types (e.g., excluding bicycles), add `vTypes="veh_passenger truck_truck"`.

### B. Adding Loops to Another Link
1. In `sumo-gui`, right-click each vehicle lane of your target road link → **Copy name to clipboard** (e.g., `<edge_id>_0`, `<edge_id>_1`; skip grey pedestrian sidewalk lanes).
2. Add one `<inductionLoop .../>` line per vehicle lane inside `detectors.add.xml`:
   * `pos="-10"`: `10` m upstream from the downstream stop line (`pos="15"` measures `15` m from the upstream entry; `friendlyPos="true"` clamps safely on short lanes).
   * `period="300"`: Aggregation interval in seconds (`"60"` = 1 min, `"300"` = 5 min, `"900"` = 15 min, `"3600"` = 1 hour).

### C. Reading Flow Output & Live TraCI Values
* **XML Output (`loop_output.xml`)**: Written automatically on every simulation run. Key attributes per `<interval>`:
  * `nVehContrib` / `nVehEntered`: Vehicle count passing that lane during `[begin, end]`.
  * `flow`: Equivalent hourly flow rate (**veh/h**) on that lane (**sum `flow` across all lanes of the link** for total link flow).
  * `occupancy`: Percentage of time `[0–100%]` the loop was occupied.
  * `speed` / `harmonicMeanSpeed`: Mean vehicle speed (`m/s`).
* **Convert `loop_output.xml` to CSV**:
  ```bat
  F:\anaconda3\python.exe "C:\Program Files (x86)\SUMO\tools\xml\xml2csv.py" loop_output.xml
  ```
* **Read Live via TraCI** (inside `traci_signal_control.py`):
  ```python
  veh_this_step = traci.inductionloop.getLastStepVehicleNumber("loop_-1070232809_0")
  occ_pct = traci.inductionloop.getLastStepOccupancy("loop_-1070232809_0")
  ```
* **GUI Visualization Tips**:
  * Right-click any loop rectangle in `sumo-gui` → **Show Parameter** / **Open Tracker** to inspect live counts.
  * SUMO hardcodes E1 `<inductionLoop>` wireframes in yellow; to display a different color, enable **Show additional name** under **`F9` → Additional**, overlay a colored `<poly fill="1" layer="10" .../>` in `detectors.add.xml`, or use a `2` m `<laneAreaDetector>` (E2, rendered in cyan).
