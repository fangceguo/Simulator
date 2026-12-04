# SUMO Traffic Simulation — South Kensington, London

**Author:** Created by Fangce Guo

This folder contains an Eclipse SUMO simulation model of South Kensington / Knightsbridge, London (~2.63 km × 1.45 km, left-hand traffic) along with a configurable multi-class demand generator.

---

## 1. Key Files Overview

| File | Purpose |
| :--- | :--- |
| `demand_config.json` | **Main configuration file** to control demand volumes, vehicle/pedestrian classes, and vehicle parameters (`vtype_attributes`). |
| `generate_demand.bat` | **One-click launcher** on Windows that reads `demand_config.json`, generates validated `.trips.xml` files, and updates `osm.sumocfg`. |
| `generate_demand.py` | Python generator script called by `generate_demand.bat` (supports CLI overrides such as `--scale`, `--end`, `--dry-run`). |
| `osm.sumocfg` | Main SUMO simulation configuration file (double-click to open in `sumo-gui`, or run `run.bat`). |
| `osm.view.xml` | SUMO GUI display settings (`real world` styling with enlarged, high-contrast pedestrians). |
| `osm.net.xml` | SUMO road/footpath network (1,579 normal edges, 1,135 junctions, 12 actuated traffic light controllers). |
| `osm.*.trips.xml` | Generated and `duarouter`-validated trip files for each enabled class (`passenger`, `truck`, `pedestrian`, etc.). |

---

## 2. Step-by-Step: Update Parameters & Run the Simulation

Whenever you change demand volumes, vehicle classes, or driving parameters:

1. **Edit `demand_config.json`** and save the file.
2. **Generate the updated trips**:
   * Double-click **`generate_demand.bat`** *(or run `generate_demand.bat` in Command Prompt / PowerShell)*.
   * This automatically regenerates all enabled `osm.<class>.trips.xml` files and updates `<route-files>` inside `osm.sumocfg`.
3. **Run or reload the simulation in SUMO**:
   * **If `sumo-gui` is closed**: Double-click **`osm.sumocfg`** (or **`run.bat`**), then click the green **Play (`▶`)** button.
   * **If `sumo-gui` is already open**:
     * Press **`Ctrl+R`** (*File → Reload*) to reload updated trip files and `<vType>` parameters.
     * If you edited `osm.view.xml` (visual scheme/scaling), **close and reopen `osm.sumocfg`** so `sumo-gui` reloads the view scheme.

---

## 3. How to Change Demand

Open `demand_config.json` and adjust either the **global settings** or **per-class rates**:

### A. Scale All Classes Together (`global.demand_scale`)
Change `"demand_scale"` under `"global"` to scale every enabled class proportionally:
```json
"global": {
  "begin": 0,
  "end": 3600,
  "demand_scale": 0.3
}
```
* Example: With `"vehicles_per_hour": 8000` and `"demand_scale": 0.3`, the effective target rate is `8000 × 0.3 = 2400` veh/h. Set `"demand_scale": 1.0` to use the exact `vehicles_per_hour` / `persons_per_hour` values directly.

### B. Change Hourly Rate per Class (`vehicles_per_hour` / `persons_per_hour`)
Inside any entry in `"vehicle_classes"`, edit `"vehicles_per_hour"` (or `"persons_per_hour"` for pedestrians):
```json
{
  "name": "passenger",
  "enabled": true,
  "vclass": "passenger",
  "vehicles_per_hour": 8000
}
```
*(Alternative units: instead of `vehicles_per_hour`, you can specify `"total_vehicles": 2000` for a fixed count over `[begin, end]`, or `"period": 1.5` for a fixed 1.5 s departure headway.)*

### C. Time-Varying Peak / Off-Peak Demand (`demand_profile`)
Replace `"vehicles_per_hour"` on a class with `"demand_profile"` to vary flow across time intervals:
```json
"demand_profile": [
  { "begin": 0,    "end": 1800, "vehicles_per_hour": 4000 },
  { "begin": 1800, "end": 3600, "vehicles_per_hour": 9000 }
]
```

### D. Command-Line Overrides (Without Editing `demand_config.json`)
```bat
REM Preview generated SUMO randomTrips commands without modifying files
generate_demand.bat --dry-run

REM Temporarily generate at 1.5x global scale or for a 7200s (2-hour) horizon
generate_demand.bat --scale 1.5 --end 7200
```

---

## 4. How to Enable or Add Vehicle Classes

### A. Enable Built-In Templates
`demand_config.json` already includes ready-to-use templates for **`bus`**, **`delivery`**, **`motorcycle`**, and **`bicycle`**. Change `"enabled": false` to `"enabled": true` and run `generate_demand.bat`:
```json
{
  "name": "bus",
  "enabled": true,
  "vclass": "bus",
  "prefix": "bus",
  "output_file": "osm.bus.trips.xml",
  "vehicles_per_hour": 120,
  "fringe_factor": 5.0,
  "min_distance": 800,
  "lanes_weighted": true,
  "depart_lane": "best",
  "fringe_depart_speed": "max",
  "vtype_attributes": {
    "color": "255,200,0"
  }
}
```
*(To disable any class later, set `"enabled": false` and re-run `generate_demand.bat`—it will automatically be removed from `osm.sumocfg`.)*

### B. Add a New Class (e.g., Autonomous Cars vs. Human-Driven Cars, EVs, Taxis)
Append a new object to the `"vehicle_classes"` list in `demand_config.json` with a **unique `"name"`, `"prefix"`, and `"output_file"`**.

Multiple classes can share `"vclass": "passenger"` (so they use standard car lanes) while having different driving models in `"vtype_attributes"`:
```json
{
  "name": "autonomous_car",
  "enabled": true,
  "vclass": "passenger",
  "prefix": "av",
  "output_file": "osm.av.trips.xml",
  "vehicles_per_hour": 2000,
  "fringe_factor": 5.0,
  "min_distance": 300,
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

Supported SUMO `vclass` values include: `passenger`, `truck`, `bus`, `delivery`, `taxi`, `evehicle`, `motorcycle`, `bicycle`, `pedestrian`, `hov`, `coach`, `trailer`, and `emergency`.

---

## 5. Updating Vehicle Parameters & Visual Settings

### Vehicle / Driver Parameters (`vtype_attributes`)
Any SUMO `<vType>` attribute placed in `"vtype_attributes"` is written directly into that class's XML `<vType>` definition when `generate_demand.bat` runs:
* `carFollowModel`: `"Krauss"` (default human model), `"IDM"`, `"EIDM"`, `"Wiedemann"`, `"ACC"`, `"CACC"`
* `sigma`: Driver imperfection `[0.0–1.0]` (`"0.5"` typical human, `"0.0"` deterministic)
* `tau`: Desired minimum time headway in seconds (e.g., `"1.0"` human, `"0.6"` autonomous)
* `accel` / `decel`: Max acceleration / deceleration in `m/s²` (e.g., `"2.6"`, `"4.5"`)
* `maxSpeed`: Max vehicle/walking speed in `m/s` (e.g., `"13.89"` for 50 km/h, `"1.39"` for walking)
* `color`: RGB string `"R,G,B"` (e.g., `"255,255,0"` yellow for passenger cars, `"255,0,255"` magenta for pedestrians)

### Adjusting Pedestrian & Vehicle Visibility in `sumo-gui`
* **Persistent defaults (`osm.view.xml`)**:
  * Pedestrians are configured with `person_minSize="6.00"` (minimum pixel size when zoomed out) and `person_exaggeration="4.00"` (`4×` scale when zoomed in).
* **Live adjustment inside `sumo-gui`**:
  * Press **`F9`** (or click the **View Settings** color-wheel icon) → open the **Vehicles** or **Persons** tab → adjust **`Exaggerate by`** or **`Minimum size (pixels)`**.
