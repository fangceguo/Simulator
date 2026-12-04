#!/usr/bin/env python3
"""Generate SUMO demand files for configurable vehicle classes and flow rates.

Reads a JSON configuration file (default: demand_config.json), runs SUMO's
randomTrips.py (and duarouter validation/routing) for each enabled vehicle
class, applies custom <vType> attributes, and optionally updates <route-files>
in the target .sumocfg file.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Any


def find_sumo_home(explicit_sumo_home: str | None = None) -> Path:
    """Locate a valid SUMO installation containing both tools/randomTrips.py and bin/duarouter."""
    candidates: list[Path] = []
    if explicit_sumo_home:
        candidates.append(Path(explicit_sumo_home))

    # Check sumo/duarouter on PATH first (often most up-to-date on Windows)
    for binary in ("duarouter", "sumo"):
        which_path = shutil.which(binary)
        if which_path:
            candidates.append(Path(which_path).resolve().parent.parent)

    env_sumo = os.environ.get("SUMO_HOME")
    if env_sumo:
        candidates.append(Path(env_sumo))

    candidates.extend([
        Path(r"F:\Program Files (x86)\Eclipse\Sumo"),
        Path(r"C:\Program Files (x86)\Eclipse\Sumo"),
        Path(r"C:\Program Files\Eclipse\Sumo"),
        Path(r"C:\Program Files (x86)\SUMO"),
    ])

    exe_suffix = ".exe" if os.name == "nt" else ""
    for cand in candidates:
        random_trips = cand / "tools" / "randomTrips.py"
        duarouter = cand / "bin" / f"duarouter{exe_suffix}"
        if random_trips.is_file() and duarouter.is_file():
            return cand

    for cand in candidates:
        if (cand / "tools" / "randomTrips.py").is_file():
            return cand

    raise FileNotFoundError(
        "Could not find SUMO installation (tools/randomTrips.py). "
        "Set SUMO_HOME or pass --sumo-home."
    )


def compute_period(
    spec: dict[str, Any],
    begin: float,
    end: float,
    demand_scale: float,
) -> float:
    """Compute insertion period (seconds/vehicle) from vehicles_per_hour, total_vehicles, or period."""
    if demand_scale <= 0:
        raise ValueError(f"demand_scale must be > 0, got {demand_scale}")

    duration = end - begin
    if duration <= 0:
        raise ValueError(f"Interval end ({end}) must be > begin ({begin})")

    vph_raw = spec.get("vehicles_per_hour", spec.get("persons_per_hour"))
    if vph_raw is not None:
        vph = float(vph_raw) * demand_scale
        if vph <= 0:
            raise ValueError(f"vehicles_per_hour/persons_per_hour must be > 0, got {vph_raw}")
        return 3600.0 / vph

    total_raw = spec.get("total_vehicles", spec.get("total_persons"))
    if total_raw is not None:
        total = float(total_raw) * demand_scale
        if total <= 0:
            raise ValueError(f"total_vehicles/total_persons must be > 0, got {total_raw}")
        return duration / total

    if spec.get("period") is not None:
        raw_period = float(spec["period"])
        if raw_period <= 0:
            raise ValueError(f"period must be > 0, got {raw_period}")
        return raw_period / demand_scale

    raise ValueError(
        f"Vehicle class '{spec.get('name', spec.get('vclass'))}' must specify one of: "
        "'vehicles_per_hour', 'total_vehicles', 'period', or 'demand_profile'."
    )


def build_random_trips_cmd(
    python_exe: str,
    random_trips_py: Path,
    net_file: Path,
    vc: dict[str, Any],
    global_cfg: dict[str, Any],
    begin: float,
    end: float,
    period: float,
    prefix: str,
    output_trip_file: Path,
    output_route_file: Path | None,
    seed: int | None,
) -> list[str]:
    """Assemble command-line arguments for SUMO's randomTrips.py."""
    vclass = vc["vclass"]
    cmd = [
        python_exe,
        str(random_trips_py),
        "-n", str(net_file),
        "-b", str(begin),
        "-e", str(end),
        "-p", f"{period:.6f}",
        "-o", str(output_trip_file),
        "--prefix", prefix,
    ]

    if vclass == "pedestrian":
        cmd.append("--pedestrians")
        if vc.get("walk_factor") is not None:
            cmd.extend(["--persontrip.walkfactor", str(vc["walk_factor"])])
    else:
        edge_perm = vc.get("edge_permission", vclass)
        cmd.extend(["--vclass", edge_perm, "--vehicle-class", vclass])

    if output_route_file is not None:
        cmd.extend(["-r", str(output_route_file)])

    if seed is not None:
        cmd.extend(["-s", str(seed)])
    elif global_cfg.get("random_seed", False):
        cmd.append("--random")

    if vc.get("random_depart", global_cfg.get("random_depart", False)):
        cmd.append("--random-depart")

    if vc.get("fringe_factor") is not None:
        cmd.extend(["--fringe-factor", str(vc["fringe_factor"])])

    if vc.get("min_distance") is not None:
        cmd.extend(["--min-distance", str(vc["min_distance"])])

    if vc.get("max_distance") is not None:
        cmd.extend(["--max-distance", str(vc["max_distance"])])

    if vc.get("allow_fringe_min_length") is not None:
        cmd.extend(["--allow-fringe.min-length", str(vc["allow_fringe_min_length"])])
    elif vc.get("allow_fringe", False):
        cmd.append("--allow-fringe")

    if vc.get("lanes_weighted", False):
        cmd.append("--lanes")

    if vc.get("length_weighted", False):
        cmd.append("--length")

    if vc.get("speed_exponent") is not None:
        cmd.extend(["--speed-exponent", str(vc["speed_exponent"])])

    if vc.get("weights_prefix"):
        cmd.extend(["--weights-prefix", str(vc["weights_prefix"])])

    # Assemble trip-attributes and fringe-start-attributes
    trip_attrs: list[str] = []
    if vc.get("depart_lane"):
        trip_attrs.append(f'departLane="{vc["depart_lane"]}"')
    if vc.get("depart_speed"):
        trip_attrs.append(f'departSpeed="{vc["depart_speed"]}"')
    if vc.get("trip_attributes"):
        trip_attrs.append(str(vc["trip_attributes"]).strip())
    if trip_attrs and vclass != "pedestrian":
        cmd.extend(["--trip-attributes", " ".join(trip_attrs)])

    fringe_attrs: list[str] = []
    if vc.get("fringe_depart_speed"):
        fringe_attrs.append(f'departSpeed="{vc["fringe_depart_speed"]}"')
    if vc.get("fringe_start_attributes"):
        fringe_attrs.append(str(vc["fringe_start_attributes"]).strip())
    if fringe_attrs and vclass != "pedestrian":
        cmd.extend(["--fringe-start-attributes", " ".join(fringe_attrs)])

    if vc.get("validate", global_cfg.get("validate_trips", True)):
        cmd.append("--validate")

    for extra in vc.get("additional_args", []):
        cmd.append(str(extra))

    return cmd


def apply_vtype_customizations(
    xml_path: Path,
    vclass: str,
    prefix: str,
    vtype_id: str | None,
    vtype_attrs: dict[str, Any] | None,
) -> int:
    """Apply custom vType ID and attributes to a generated trip/route XML file and return element count."""
    if not xml_path.is_file():
        return 0

    tree = ET.parse(xml_path)
    root = tree.getroot()
    items = root.findall("trip") + root.findall("vehicle") + root.findall("person")

    if vtype_id or vtype_attrs:
        vtype_elem = root.find("vType")
        if vtype_elem is None:
            target_id = vtype_id or f"{prefix}_{vclass}"
            vtype_elem = ET.Element("vType", {"id": target_id, "vClass": vclass})
            root.insert(0, vtype_elem)
            for item in items:
                item.set("type", target_id)
        else:
            old_id = vtype_elem.get("id")
            if vtype_id and vtype_id != old_id:
                vtype_elem.set("id", vtype_id)
                for item in items:
                    if item.get("type") == old_id:
                        item.set("type", vtype_id)
        if vtype_attrs:
            for key, val in vtype_attrs.items():
                if val is not None:
                    vtype_elem.set(str(key), str(val))
        ET.indent(tree, space="    ")
        tree.write(xml_path, encoding="UTF-8", xml_declaration=True)

    return len(items)


def merge_interval_xml_files(part_files: list[Path], output_path: Path) -> None:
    """Merge multiple interval XML trip/route files into one depart-sorted file."""
    base_tree = ET.parse(part_files[0])
    base_root = base_tree.getroot()

    vtypes: dict[str, ET.Element] = {}
    records: list[tuple[float, ET.Element]] = []

    for pf in part_files:
        root = ET.parse(pf).getroot()
        for child in root:
            if child.tag == "vType":
                vid = child.get("id", "")
                if vid not in vtypes:
                    vtypes[vid] = child
            else:
                depart = float(child.get("depart", "0"))
                records.append((depart, child))

    for child in list(base_root):
        base_root.remove(child)

    for vt in vtypes.values():
        base_root.append(vt)

    records.sort(key=lambda pair: pair[0])
    for _, elem in records:
        base_root.append(elem)

    ET.indent(base_tree, space="    ")
    base_tree.write(output_path, encoding="UTF-8", xml_declaration=True)


def update_sumocfg_routes(sumocfg_path: Path, route_files: list[str]) -> None:
    """Update <route-files value="..."/> inside the SUMO .sumocfg file while preserving layout."""
    content = sumocfg_path.read_text(encoding="utf-8")
    joined = ",".join(route_files)
    pattern = r'(<route-files\s+value=")[^"]*("\s*/>)'
    if re.search(pattern, content):
        updated = re.sub(pattern, rf"\g<1>{joined}\2", content, count=1)
    else:
        updated = content.replace(
            "</input>",
            f'        <route-files value="{joined}"/>\n    </input>',
            1,
        )
    sumocfg_path.write_text(updated, encoding="utf-8")


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Generate SUMO demand from a multi-class JSON configuration file."
    )
    parser.add_argument(
        "-c", "--config",
        default="demand_config.json",
        help="Path to demand JSON configuration file (default: demand_config.json)",
    )
    parser.add_argument(
        "--scale",
        type=float,
        default=None,
        help="Override global demand_scale multiplier (e.g., 1.5 for +50%% demand)",
    )
    parser.add_argument(
        "--end",
        type=float,
        default=None,
        help="Override global simulation end time in seconds",
    )
    parser.add_argument(
        "--sumo-home",
        default=None,
        help="Explicit path to SUMO installation directory",
    )
    parser.add_argument(
        "--no-update-sumocfg",
        action="store_true",
        help="Do not modify <route-files> in the .sumocfg file",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Print the resolved randomTrips.py commands without executing them",
    )
    args = parser.parse_args()

    config_path = Path(args.config).resolve()
    if not config_path.is_file():
        print(f"Error: Configuration file not found: {config_path}", file=sys.stderr)
        return 1

    base_dir = config_path.parent
    cfg = json.loads(config_path.read_text(encoding="utf-8"))
    global_cfg = cfg.get("global", {})
    vehicle_classes = cfg.get("vehicle_classes", [])

    sumo_home = find_sumo_home(args.sumo_home)
    random_trips_py = sumo_home / "tools" / "randomTrips.py"

    env = os.environ.copy()
    env["SUMO_HOME"] = str(sumo_home)
    env["PATH"] = str(sumo_home / "bin") + os.pathsep + env.get("PATH", "")

    net_file = (base_dir / global_cfg.get("net_file", "osm.net.xml")).resolve()
    if not net_file.is_file():
        print(f"Error: Network file not found: {net_file}", file=sys.stderr)
        return 1

    begin = float(global_cfg.get("begin", 0))
    end = float(args.end if args.end is not None else global_cfg.get("end", 3600))
    demand_scale = float(
        args.scale if args.scale is not None else global_cfg.get("demand_scale", 1.0)
    )
    base_seed = global_cfg.get("seed", None)
    generate_routes = bool(global_cfg.get("generate_routes", False))

    enabled_classes = [vc for vc in vehicle_classes if vc.get("enabled", True)]
    if not enabled_classes:
        print("Warning: No enabled vehicle classes found in configuration.", file=sys.stderr)
        return 1

    print(f"SUMO_HOME    : {sumo_home}")
    print(f"Config       : {config_path}")
    print(f"Network      : {net_file.name}")
    print(f"Time horizon : {begin:.0f}s - {end:.0f}s | Demand scale: {demand_scale:g}x")
    print("-" * 72)

    active_sumo_inputs: list[str] = []
    summary_rows: list[tuple[str, str, str, int]] = []

    for idx, vc in enumerate(enabled_classes):
        name = vc.get("name", vc["vclass"])
        vclass = vc["vclass"]
        prefix = vc.get("prefix", name)
        out_trip_rel = vc.get("output_file", f"osm.{name}.trips.xml")
        out_trip_path = (base_dir / out_trip_rel).resolve()

        use_routes = bool(vc.get("generate_routes", generate_routes))
        out_route_rel = vc.get("route_file", f"osm.{name}.rou.xml")
        out_route_path = (base_dir / out_route_rel).resolve() if use_routes else None

        class_seed = vc.get("seed", (int(base_seed) + idx * 100) if base_seed is not None else None)
        profile = vc.get("demand_profile")

        if not profile:
            period = compute_period(vc, begin, end, demand_scale)
            rate_vph = 3600.0 / period
            unit_label = "pers/h" if vclass == "pedestrian" else "veh/h"
            print(f"[{name}] vClass={vclass} | target={rate_vph:.1f} {unit_label} (period={period:.4f}s)")
            if args.dry_run:
                preview_cmd = build_random_trips_cmd(
                    python_exe=sys.executable,
                    random_trips_py=random_trips_py,
                    net_file=net_file,
                    vc=vc,
                    global_cfg=global_cfg,
                    begin=begin,
                    end=end,
                    period=period,
                    prefix=prefix,
                    output_trip_file=out_trip_path,
                    output_route_file=out_route_path,
                    seed=class_seed,
                )
                print("  CMD:", subprocess.list2cmdline(preview_cmd))
                active_sumo_inputs.append(out_route_rel if use_routes else out_trip_rel)
                continue

            # Stage inside a temporary directory so randomTrips.py's os.remove/rename
            # never collides with files held open by sumo-gui on Windows.
            with tempfile.TemporaryDirectory() as tmpdir:
                staged_trip = Path(tmpdir) / out_trip_path.name
                staged_route = (Path(tmpdir) / out_route_path.name) if out_route_path is not None else None
                cmd = build_random_trips_cmd(
                    python_exe=sys.executable,
                    random_trips_py=random_trips_py,
                    net_file=net_file,
                    vc=vc,
                    global_cfg=global_cfg,
                    begin=begin,
                    end=end,
                    period=period,
                    prefix=prefix,
                    output_trip_file=staged_trip,
                    output_route_file=staged_route,
                    seed=class_seed,
                )
                subprocess.run(cmd, cwd=tmpdir, env=env, check=True)
                shutil.copyfile(staged_trip, out_trip_path)
                if staged_route is not None and out_route_path is not None:
                    shutil.copyfile(staged_route, out_route_path)
        else:
            print(f"[{name}] vClass={vclass} | multi-interval profile ({len(profile)} intervals)")
            with tempfile.TemporaryDirectory() as tmpdir:
                trip_parts: list[Path] = []
                route_parts: list[Path] = []
                for p_idx, slot in enumerate(profile):
                    s_begin = float(slot.get("begin", begin))
                    s_end = float(slot.get("end", end))
                    s_period = compute_period(slot, s_begin, s_end, demand_scale)
                    part_trip = Path(tmpdir) / f"{name}_p{p_idx}.trips.xml"
                    part_route = (Path(tmpdir) / f"{name}_p{p_idx}.rou.xml") if use_routes else None
                    slot_seed = (class_seed + p_idx) if class_seed is not None else None

                    cmd = build_random_trips_cmd(
                        python_exe=sys.executable,
                        random_trips_py=random_trips_py,
                        net_file=net_file,
                        vc=vc,
                        global_cfg=global_cfg,
                        begin=s_begin,
                        end=s_end,
                        period=s_period,
                        prefix=f"{prefix}_s{p_idx}_",
                        output_trip_file=part_trip,
                        output_route_file=part_route,
                        seed=slot_seed,
                    )
                    print(
                        f"  Interval {s_begin:.0f}-{s_end:.0f}s: "
                        f"{3600.0 / s_period:.1f} veh/h (period={s_period:.4f}s)"
                    )
                    if args.dry_run:
                        print("    CMD:", subprocess.list2cmdline(cmd))
                        continue

                    subprocess.run(cmd, cwd=tmpdir, env=env, check=True)
                    trip_parts.append(part_trip)
                    if part_route is not None:
                        route_parts.append(part_route)

                if args.dry_run:
                    active_sumo_inputs.append(out_route_rel if use_routes else out_trip_rel)
                    continue

                merge_interval_xml_files(trip_parts, out_trip_path)
                if use_routes and out_route_path is not None:
                    merge_interval_xml_files(route_parts, out_route_path)

        vtype_id = vc.get("vtype_id")
        vtype_attrs = vc.get("vtype_attributes")
        trip_count = apply_vtype_customizations(out_trip_path, vclass, prefix, vtype_id, vtype_attrs)
        if use_routes and out_route_path is not None:
            route_count = apply_vtype_customizations(out_route_path, vclass, prefix, vtype_id, vtype_attrs)
            chosen_rel = out_route_rel
            final_count = route_count
        else:
            chosen_rel = out_trip_rel
            final_count = trip_count

        active_sumo_inputs.append(chosen_rel)
        summary_rows.append((name, vclass, chosen_rel, final_count))

    should_update_cfg = (
        bool(global_cfg.get("update_sumocfg", True)) and not args.no_update_sumocfg
    )
    sumocfg_rel = global_cfg.get("sumocfg_file", "osm.sumocfg")
    sumocfg_path = (base_dir / sumocfg_rel).resolve()

    if should_update_cfg and sumocfg_path.is_file():
        if args.dry_run:
            print(f"[dry-run] Would update {sumocfg_rel} <route-files> -> {','.join(active_sumo_inputs)}")
        else:
            update_sumocfg_routes(sumocfg_path, active_sumo_inputs)
            print("-" * 72)
            print(f"Updated {sumocfg_rel} <route-files>: {','.join(active_sumo_inputs)}")

    if summary_rows:
        print("-" * 72)
        print(f"{'Class Name':<15} {'vClass':<14} {'Output File':<28} {'Validated Trips':>15}")
        print("-" * 72)
        total_generated = 0
        for name, vclass, rel_file, count in summary_rows:
            total_generated += count
            print(f"{name:<15} {vclass:<14} {rel_file:<28} {count:>15,d}")
        print("-" * 72)
        print(f"{'TOTAL':<59} {total_generated:>15,d}")

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
