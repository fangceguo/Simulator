#!/usr/bin/env python3
"""Real-time SUMO traffic signal control via TraCI.

Reads signal_config.json and controls the 12 traffic signals in osm.net.xml
using configurable per-intersection strategies:
  - "queue_adaptive" : Real-time queue, approaching flow & wait-age pressure control
                       with min/max green bounds and safe yellow/all-red transitions.
  - "fixed_time"     : Custom phase durations and green-wave offsets from signal_config.json.
  - "sumo_default"   : Leaves the controller on SUMO's built-in osm.net.xml program.
  - "custom"         : Calls custom_select_green_stage() below for user-defined logic.
"""

from __future__ import annotations

import argparse
import csv
import json
import os
import shutil
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any


# ==============================================================================
# USER EXTENSION HOOK (used when a controller's strategy is set to "custom")
# ==============================================================================
def custom_select_green_stage(
    tl_id: str,
    alias: str,
    sim_time: float,
    current_stage_idx: int,
    elapsed_green: float,
    min_green: float,
    max_green: float,
    stages_obs: list[dict[str, Any]],
) -> int:
    """Custom TraCI stage selector hook.

    Args:
      tl_id             : SUMO tlLogic ID
      alias             : Short readable intersection name from signal_config.json
      sim_time          : Current simulation time in seconds
      current_stage_idx : Currently active green stage (0 .. len(stages_obs)-1)
      elapsed_green     : Seconds spent in the current green stage so far
      min_green         : Configured minimum green time (seconds)
      max_green         : Configured maximum green time (seconds)
      stages_obs        : List of dicts (one per green stage), each containing:
                            - "stage_idx"            : int
                            - "state"                : str (SUMO RYG signal string)
                            - "halting_vehicles"     : int (queued vehicles, speed < 0.1 m/s)
                            - "approaching_vehicles" : int (moving vehicles on approach lanes)
                            - "total_vehicles"       : int
                            - "waiting_time_s"       : float (accumulated vehicle wait on lanes)
                            - "seconds_since_served" : float

    Returns:
      Target green stage index (int). Returning a different stage triggers an
      automatic safe yellow (+ optional all-red) clearance transition.
    """
    if elapsed_green < min_green or len(stages_obs) <= 1:
        return current_stage_idx

    # Example custom rule: Max-queue with anti-starvation after max_green
    best_idx = max(
        range(len(stages_obs)),
        key=lambda i: (
            stages_obs[i]["halting_vehicles"] * 2.0
            + stages_obs[i]["approaching_vehicles"] * 0.5
            + (0.2 * stages_obs[i]["seconds_since_served"] if stages_obs[i]["total_vehicles"] > 0 else 0.0)
        ),
    )
    if elapsed_green >= max_green and best_idx == current_stage_idx:
        competing = [i for i in range(len(stages_obs)) if i != current_stage_idx and stages_obs[i]["total_vehicles"] > 0]
        if competing:
            return max(competing, key=lambda i: stages_obs[i]["halting_vehicles"] + 0.1 * stages_obs[i]["seconds_since_served"])
    return best_idx


# ==============================================================================
# SUMO & TRACI DISCOVERY
# ==============================================================================
def find_sumo_home(explicit_sumo_home: str | None = None) -> Path:
    """Locate a valid SUMO directory with bin/sumo and tools/traci."""
    candidates: list[Path] = []
    if explicit_sumo_home:
        candidates.append(Path(explicit_sumo_home))

    for binary in ("sumo-gui", "sumo"):
        which_path = shutil.which(binary)
        if which_path:
            candidates.append(Path(which_path).resolve().parent.parent)

    env_sumo = os.environ.get("SUMO_HOME")
    if env_sumo:
        candidates.append(Path(env_sumo))

    candidates.extend([
        Path(r"C:\Program Files (x86)\SUMO"),
        Path(r"C:\Program Files\Eclipse\Sumo"),
        Path(r"C:\Program Files (x86)\Eclipse\Sumo"),
        Path(r"F:\Program Files (x86)\Eclipse\Sumo"),
    ])

    exe_suffix = ".exe" if os.name == "nt" else ""
    for cand in candidates:
        if (cand / "bin" / f"sumo{exe_suffix}").is_file() and (cand / "tools" / "traci").is_dir():
            return cand

    raise FileNotFoundError(
        "Could not locate SUMO installation with tools/traci. Set SUMO_HOME or pass --sumo-home."
    )


def synthesize_yellow_state(curr_green: str, next_green: str) -> str:
    """Build a collision-safe yellow clearance string from curr_green -> next_green."""
    chars: list[str] = []
    for c_ch, n_ch in zip(curr_green, next_green):
        if c_ch in ("G", "g"):
            if n_ch in ("G", "g"):
                chars.append(n_ch)
            else:
                chars.append("y")
        else:
            chars.append("r")
    return "".join(chars)


def synthesize_all_red_state(curr_green: str, next_green: str) -> str:
    """Build an all-red clearance string (keeping only movements that stay continuously green)."""
    chars: list[str] = []
    for c_ch, n_ch in zip(curr_green, next_green):
        if c_ch in ("G", "g") and n_ch in ("G", "g"):
            chars.append(n_ch)
        else:
            chars.append("r")
    return "".join(chars)


@dataclass
class GreenStage:
    stage_idx: int
    phase_index: int
    default_duration: float
    state: str
    lanes: list[str] = field(default_factory=list)
    last_served_time: float = 0.0


class SignalAgent:
    """Manages one SUMO traffic light controller via TraCI."""

    def __init__(
        self,
        ctrl_cfg: dict[str, Any],
        global_cfg: dict[str, Any],
        strategy_override: str | None = None,
    ) -> None:
        self.tl_id: str = ctrl_cfg["id"]
        self.alias: str = ctrl_cfg.get("alias", self.tl_id)
        self.location: str = ctrl_cfg.get("location", self.tl_id)
        self.enabled: bool = bool(ctrl_cfg.get("enabled", True))

        raw_strategy = strategy_override or ctrl_cfg.get(
            "strategy", global_cfg.get("default_strategy", "queue_adaptive")
        )
        self.strategy: str = raw_strategy if self.enabled else "sumo_default"

        self.offset: float = float(ctrl_cfg.get("offset", 0.0))
        self.min_green: float = float(ctrl_cfg.get("min_green", global_cfg.get("min_green", 8.0)))
        self.max_green: float = float(ctrl_cfg.get("max_green", global_cfg.get("max_green", 50.0)))
        self.yellow_duration: float = float(
            ctrl_cfg.get("yellow_duration", global_cfg.get("yellow_duration", 3.0))
        )
        self.all_red_duration: float = float(
            ctrl_cfg.get("all_red_duration", global_cfg.get("all_red_duration", 0.0))
        )

        self.queue_weight: float = float(global_cfg.get("queue_weight", 2.0))
        self.approaching_weight: float = float(global_cfg.get("approaching_weight", 0.5))
        self.wait_age_weight: float = float(global_cfg.get("wait_age_weight", 0.15))
        self.switch_hysteresis: float = float(global_cfg.get("switch_hysteresis", 1.5))
        self.decision_interval: float = float(global_cfg.get("decision_interval", 1.0))

        self.phases: list[dict[str, Any]] = ctrl_cfg.get("phases", [])
        self.green_stages: list[GreenStage] = []
        for p in self.phases:
            st = p["state"]
            is_green = ("G" in st or "g" in st) and ("y" not in st)
            if is_green:
                self.green_stages.append(
                    GreenStage(
                        stage_idx=len(self.green_stages),
                        phase_index=int(p.get("index", 0)),
                        default_duration=float(p["duration"]),
                        state=st,
                    )
                )

        # Fallback to fixed_time if an intersection only has 1 green stage (e.g., pedestrian pelican crossing)
        if self.strategy in ("queue_adaptive", "custom") and len(self.green_stages) < 2:
            self.strategy = "fixed_time"

        # Fixed-time cycle lookup
        self.cycle_length: float = sum(float(p["duration"]) for p in self.phases) or 90.0

        # Runtime state machine for adaptive/custom modes
        self.all_controlled_lanes: list[str] = []
        self.mode_state: str = "GREEN"  # GREEN | YELLOW | ALL_RED
        self.current_stage_idx: int = 0
        self.target_stage_idx: int = 0
        self.state_start_time: float = 0.0
        self.last_decision_time: float = -1e9
        self.last_applied_ryg: str | None = None

        # Telemetry accumulators
        self.phase_switches: int = 0
        self.samples: int = 0
        self.sum_halting: float = 0.0
        self.max_halting: int = 0
        self.sum_wait_time: float = 0.0

    def bind_traci(self, traci_mod: Any, sim_time: float) -> None:
        """Map signal link indices to incoming vehicle lanes once SUMO starts."""
        controlled_links = traci_mod.trafficlight.getControlledLinks(self.tl_id)
        all_lanes_set: set[str] = set()

        for gs in self.green_stages:
            stage_lanes: list[str] = []
            for link_idx, ch in enumerate(gs.state):
                if link_idx >= len(controlled_links):
                    break
                for incoming_lane, _, _ in controlled_links[link_idx]:
                    if not incoming_lane or incoming_lane.startswith(":"):
                        continue
                    all_lanes_set.add(incoming_lane)
                    if ch in ("G", "g") and incoming_lane not in stage_lanes:
                        stage_lanes.append(incoming_lane)
            gs.lanes = stage_lanes
            gs.last_served_time = sim_time

        self.all_controlled_lanes = sorted(all_lanes_set)
        self.state_start_time = sim_time

        if self.strategy in ("queue_adaptive", "custom") and self.green_stages:
            init_state = self.green_stages[0].state
            traci_mod.trafficlight.setRedYellowGreenState(self.tl_id, init_state)
            self.last_applied_ryg = init_state
        elif self.strategy == "fixed_time":
            self._apply_fixed_time(traci_mod, sim_time)

    def _apply_ryg(self, traci_mod: Any, ryg: str) -> None:
        if ryg != self.last_applied_ryg:
            traci_mod.trafficlight.setRedYellowGreenState(self.tl_id, ryg)
            self.last_applied_ryg = ryg

    def _apply_fixed_time(self, traci_mod: Any, sim_time: float) -> None:
        if not self.phases:
            return
        pos = (sim_time - self.offset) % self.cycle_length
        acc = 0.0
        chosen_state = self.phases[-1]["state"]
        for p in self.phases:
            acc += float(p["duration"])
            if pos < acc:
                chosen_state = p["state"]
                break
        prev = self.last_applied_ryg
        self._apply_ryg(traci_mod, chosen_state)
        if prev is not None and chosen_state != prev and ("G" in chosen_state or "g" in chosen_state) and ("y" not in chosen_state):
            self.phase_switches += 1

    def _observe_stages(self, traci_mod: Any, sim_time: float) -> list[dict[str, Any]]:
        obs: list[dict[str, Any]] = []
        for gs in self.green_stages:
            halting = 0
            total = 0
            wait_s = 0.0
            for lane_id in gs.lanes:
                h = traci_mod.lane.getLastStepHaltingNumber(lane_id)
                v = traci_mod.lane.getLastStepVehicleNumber(lane_id)
                w = traci_mod.lane.getWaitingTime(lane_id)
                halting += h
                total += v
                wait_s += w
            approaching = max(0, total - halting)
            age = 0.0 if gs.stage_idx == self.current_stage_idx else max(0.0, sim_time - gs.last_served_time)
            obs.append({
                "stage_idx": gs.stage_idx,
                "phase_index": gs.phase_index,
                "state": gs.state,
                "halting_vehicles": halting,
                "approaching_vehicles": approaching,
                "total_vehicles": total,
                "waiting_time_s": wait_s,
                "seconds_since_served": age,
            })
        return obs

    def _select_adaptive_stage(self, elapsed_green: float, stages_obs: list[dict[str, Any]]) -> int:
        if elapsed_green < self.min_green:
            return self.current_stage_idx

        scores: list[float] = []
        for item in stages_obs:
            has_demand = item["total_vehicles"] > 0
            age_bonus = (self.wait_age_weight * item["seconds_since_served"]) if has_demand else 0.0
            score = (
                self.queue_weight * item["halting_vehicles"]
                + self.approaching_weight * item["approaching_vehicles"]
                + age_bonus
            )
            scores.append(score)

        curr_obs = stages_obs[self.current_stage_idx]
        curr_score = scores[self.current_stage_idx]

        competing_indices = [i for i in range(len(stages_obs)) if i != self.current_stage_idx]
        best_comp_idx = max(competing_indices, key=lambda i: scores[i])
        best_comp_obs = stages_obs[best_comp_idx]
        best_comp_score = scores[best_comp_idx]

        # 1. Max-green reached: serve highest-demand waiting approach if any vehicle is waiting/approaching
        if elapsed_green >= self.max_green:
            if best_comp_obs["total_vehicles"] > 0:
                return best_comp_idx
            return self.current_stage_idx

        # 2. Gap-out: active approach is empty while a competing approach has demand
        if curr_obs["total_vehicles"] == 0 and best_comp_obs["total_vehicles"] > 0:
            return best_comp_idx

        # 3. Pressure switch: competing stage exceeds current stage by hysteresis margin
        if best_comp_obs["total_vehicles"] > 0 and best_comp_score > (curr_score + self.switch_hysteresis):
            return best_comp_idx

        return self.current_stage_idx

    def step(self, traci_mod: Any, sim_time: float) -> None:
        """Execute one simulation step of telemetry collection and signal control."""
        # Record approach metrics across all controlled vehicle lanes
        step_halting = 0
        step_wait = 0.0
        for lane_id in self.all_controlled_lanes:
            step_halting += traci_mod.lane.getLastStepHaltingNumber(lane_id)
            step_wait += traci_mod.lane.getWaitingTime(lane_id)
        self.samples += 1
        self.sum_halting += step_halting
        if step_halting > self.max_halting:
            self.max_halting = step_halting
        self.sum_wait_time += step_wait

        if self.strategy == "sumo_default":
            return

        if self.strategy == "fixed_time":
            self._apply_fixed_time(traci_mod, sim_time)
            return

        # Adaptive / Custom state machine
        elapsed = sim_time - self.state_start_time
        curr_green_stage = self.green_stages[self.current_stage_idx]
        curr_green_stage.last_served_time = sim_time

        if self.mode_state == "YELLOW":
            if elapsed >= self.yellow_duration:
                next_green_stage = self.green_stages[self.target_stage_idx]
                if self.all_red_duration > 0:
                    ar_state = synthesize_all_red_state(curr_green_stage.state, next_green_stage.state)
                    self._apply_ryg(traci_mod, ar_state)
                    self.mode_state = "ALL_RED"
                    self.state_start_time = sim_time
                else:
                    self._apply_ryg(traci_mod, next_green_stage.state)
                    self.current_stage_idx = self.target_stage_idx
                    next_green_stage.last_served_time = sim_time
                    self.mode_state = "GREEN"
                    self.state_start_time = sim_time
                    self.phase_switches += 1
            return

        if self.mode_state == "ALL_RED":
            if elapsed >= self.all_red_duration:
                next_green_stage = self.green_stages[self.target_stage_idx]
                self._apply_ryg(traci_mod, next_green_stage.state)
                self.current_stage_idx = self.target_stage_idx
                next_green_stage.last_served_time = sim_time
                self.mode_state = "GREEN"
                self.state_start_time = sim_time
                self.phase_switches += 1
            return

        # mode_state == "GREEN"
        if (sim_time - self.last_decision_time) < self.decision_interval:
            return
        self.last_decision_time = sim_time

        stages_obs = self._observe_stages(traci_mod, sim_time)
        if self.strategy == "custom":
            next_idx = custom_select_green_stage(
                tl_id=self.tl_id,
                alias=self.alias,
                sim_time=sim_time,
                current_stage_idx=self.current_stage_idx,
                elapsed_green=elapsed,
                min_green=self.min_green,
                max_green=self.max_green,
                stages_obs=stages_obs,
            )
        else:
            next_idx = self._select_adaptive_stage(elapsed, stages_obs)

        if next_idx != self.current_stage_idx and 0 <= next_idx < len(self.green_stages):
            self.target_stage_idx = next_idx
            next_green_stage = self.green_stages[next_idx]
            y_state = synthesize_yellow_state(curr_green_stage.state, next_green_stage.state)
            if "y" in y_state and self.yellow_duration > 0:
                self._apply_ryg(traci_mod, y_state)
                self.mode_state = "YELLOW"
                self.state_start_time = sim_time
            else:
                self._apply_ryg(traci_mod, next_green_stage.state)
                self.current_stage_idx = next_idx
                next_green_stage.last_served_time = sim_time
                self.state_start_time = sim_time
                self.phase_switches += 1


def write_metrics_and_summary(agents: list[SignalAgent], csv_path: Path | None, steps_run: int) -> None:
    """Write per-controller performance metrics to CSV and print a console summary."""
    rows: list[dict[str, Any]] = []
    for ag in agents:
        denom = max(1, ag.samples)
        rows.append({
            "controller_id": ag.tl_id,
            "alias": ag.alias,
            "location": ag.location,
            "strategy": ag.strategy,
            "green_stages": len(ag.green_stages),
            "controlled_lanes": len(ag.all_controlled_lanes),
            "phase_switches": ag.phase_switches,
            "avg_halting_vehicles": round(ag.sum_halting / denom, 3),
            "max_halting_vehicles": ag.max_halting,
            "avg_waiting_time_s": round(ag.sum_wait_time / denom, 3),
        })

    if csv_path is not None and steps_run > 0:
        with csv_path.open("w", newline="", encoding="utf-8") as f:
            writer = csv.DictWriter(f, fieldnames=list(rows[0].keys()))
            writer.writeheader()
            writer.writerows(rows)

    print("-" * 92)
    print(f"{'Alias':<30} {'Strategy':<15} {'Stages':>6} {'Switches':>9} {'AvgQueue':>10} {'MaxQueue':>9}")
    print("-" * 92)
    for r in rows:
        print(
            f"{r['alias'][:29]:<30} {r['strategy']:<15} {r['green_stages']:>6d} "
            f"{r['phase_switches']:>9d} {r['avg_halting_vehicles']:>10.2f} {r['max_halting_vehicles']:>9d}"
        )
    print("-" * 92)
    if csv_path is not None and steps_run > 0:
        print(f"Saved signal telemetry -> {csv_path}")


def main() -> int:
    parser = argparse.ArgumentParser(description="Run SUMO with Python TraCI traffic signal control.")
    parser.add_argument(
        "-c", "--config",
        default="signal_config.json",
        help="Path to signal control JSON configuration (default: signal_config.json)",
    )
    parser.add_argument(
        "--strategy",
        choices=["queue_adaptive", "fixed_time", "sumo_default", "custom"],
        default=None,
        help="Override control strategy for all enabled signals",
    )
    mode_group = parser.add_mutually_exclusive_group()
    mode_group.add_argument("--gui", action="store_true", help="Force sumo-gui mode")
    mode_group.add_argument("--headless", action="store_true", help="Force headless sumo CLI mode")
    parser.add_argument("-e", "--end", type=float, default=None, help="Override simulation end time (seconds)")
    parser.add_argument("--sumo-home", default=None, help="Explicit SUMO installation directory")
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Validate signal_config.json and print SUMO launch command without starting TraCI",
    )
    args = parser.parse_args()

    config_path = Path(args.config).resolve()
    if not config_path.is_file():
        print(f"Error: Signal configuration file not found: {config_path}", file=sys.stderr)
        return 1

    base_dir = config_path.parent
    cfg = json.loads(config_path.read_text(encoding="utf-8"))
    global_cfg = cfg.get("global", {})
    ctrl_list = cfg.get("controllers", [])

    sumo_home = find_sumo_home(args.sumo_home)
    sys.path.insert(0, str(sumo_home / "tools"))
    import traci  # type: ignore[import-not-found]

    use_gui = True if args.gui else (False if args.headless else bool(global_cfg.get("gui", True)))
    exe_suffix = ".exe" if os.name == "nt" else ""
    sumo_bin = sumo_home / "bin" / (("sumo-gui" if use_gui else "sumo") + exe_suffix)

    sumocfg_path = (base_dir / global_cfg.get("sumocfg_file", "osm.sumocfg")).resolve()
    if not sumocfg_path.is_file():
        print(f"Error: SUMO configuration not found: {sumocfg_path}", file=sys.stderr)
        return 1

    end_time = args.end if args.end is not None else global_cfg.get("end")
    sumo_cmd = [str(sumo_bin), "-c", str(sumocfg_path)]
    if end_time is not None:
        sumo_cmd.extend(["-e", str(end_time)])
    if use_gui:
        if global_cfg.get("auto_start", True):
            sumo_cmd.append("--start")
        if global_cfg.get("quit_on_end", False):
            sumo_cmd.append("--quit-on-end")
    else:
        sumo_cmd.append("--no-warnings")

    agents = [SignalAgent(c, global_cfg, strategy_override=args.strategy) for c in ctrl_list]

    print(f"SUMO_HOME : {sumo_home}")
    print(f"Binary    : {sumo_bin.name}")
    print(f"Config    : {config_path.name} ({len(agents)} signal controllers)")
    print(f"End time  : {end_time if end_time is not None else 'until empty'}s")

    if args.dry_run:
        print("Launch CMD:", " ".join(f'"{x}"' if " " in x else x for x in sumo_cmd))
        write_metrics_and_summary(agents, csv_path=None, steps_run=0)
        return 0

    metrics_rel = global_cfg.get("metrics_output_csv", "signal_metrics.csv")
    metrics_path = (base_dir / metrics_rel).resolve() if metrics_rel else None

    traci.start(sumo_cmd)
    steps_run = 0
    try:
        active_tls = set(traci.trafficlight.getIDList())
        bound_agents: list[SignalAgent] = []
        sim_time = float(traci.simulation.getTime())
        for ag in agents:
            if ag.tl_id in active_tls:
                ag.bind_traci(traci, sim_time)
                bound_agents.append(ag)
            else:
                print(f"Warning: tlLogic '{ag.tl_id}' not found in loaded network.", file=sys.stderr)

        while traci.simulation.getMinExpectedNumber() > 0:
            traci.simulationStep()
            steps_run += 1
            sim_time = float(traci.simulation.getTime())
            if end_time is not None and sim_time >= float(end_time):
                break
            for ag in bound_agents:
                ag.step(traci, sim_time)
    except traci.exceptions.FatalTraCIError:
        print("\nSUMO GUI closed by user; finalizing signal metrics...")
    finally:
        try:
            traci.close()
        except Exception:
            pass

    print(f"\nCompleted {steps_run} TraCI simulation steps (t={sim_time:.1f}s).")
    write_metrics_and_summary(agents, csv_path=metrics_path, steps_run=steps_run)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
