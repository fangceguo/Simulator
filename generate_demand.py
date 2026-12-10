#!/usr/bin/env python3
"""Generate SUMO demand files from editable OD matrices or randomTrips rules.

Reads a JSON configuration file (default: demand_config.json). Each enabled
vehicle/pedestrian class can use either:
  - "demand_mode": "od"     -> reads an editable CSV OD matrix + districts.taz.xml,
                               runs SUMO's od2trips + duarouter validation/routing.
  - "demand_mode": "random" -> runs SUMO's randomTrips.py + duarouter validation.

Applies custom <vType> attributes and automatically updates <route-files> and
<additional-files> in the target .sumocfg file.
"""

from __future__ import annotations

import argparse
import csv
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
    """Locate a valid SUMO installation containing tools/randomTrips.py, bin/duarouter, and bin/od2trips."""
    candidates: list[Path] = []
    if explicit_sumo_home:
        candidates.append(Path(explicit_sumo_home))

    for binary in ("od2trips", "duarouter", "sumo"):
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
        od2trips = cand / "bin" / f"od2trips{exe_suffix}"
        if random_trips.is_file() and duarouter.is_file() and od2trips.is_file():
            return cand

    for cand in candidates:
        if (cand / "tools" / "randomTrips.py").is_file():
            return cand

    raise FileNotFoundError(
        "Could not find SUMO installation (tools/randomTrips.py & bin/od2trips). "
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
        "'vehicles_per_hour', 'persons_per_hour', 'total_vehicles', 'period', or 'demand_profile'."
    )


def parse_od_csv(
    csv_path: Path,
    default_begin: float,
    default_end: float,
    demand_scale: float,
    od_units: str = "per_hour",
) -> tuple[list[tuple[float, float, list[tuple[str, str, float]]]], float]:
    """Parse an editable OD CSV (either a 2D Origin×Destination table or long-format rows).

    Returns:
      - list of (interval_begin, interval_end, [(origin_taz, dest_taz, scaled_count), ...])
      - total scaled trip count across all intervals/cells
    """
    raw_rows: list[list[str]] = []
    with csv_path.open("r", encoding="utf-8-sig", newline="") as f:
        reader = csv.reader(f)
        for row in reader:
            cleaned = [cell.strip() for cell in row]
            if not any(cleaned) or cleaned[0].startswith("#"):
                continue
            raw_rows.append(cleaned)

    if len(raw_rows) < 2:
        raise ValueError(f"OD CSV file '{csv_path}' must contain a header row and at least one data row.")

    header_lower = [h.lower() for h in raw_rows[0]]
    is_long_format = ("origin" in header_lower or "from" in header_lower) and (
        "destination" in header_lower or "to" in header_lower
    )

    intervals_map: dict[tuple[float, float], list[tuple[str, str, float]]] = {}
    total_scaled = 0.0

    if is_long_format:
        orig_idx = header_lower.index("origin") if "origin" in header_lower else header_lower.index("from")
        dest_idx = header_lower.index("destination") if "destination" in header_lower else header_lower.index("to")
        flow_idx = next(
            (header_lower.index(k) for k in ("flow", "count", "trips", "vehicles_per_hour", "persons_per_hour") if k in header_lower),
            None,
        )
        if flow_idx is None:
            raise ValueError(f"Long-format OD CSV '{csv_path}' needs a 'flow' or 'count' column.")
        begin_idx = header_lower.index("begin") if "begin" in header_lower else None
        end_idx = header_lower.index("end") if "end" in header_lower else None

        for row in raw_rows[1:]:
            b_val = float(row[begin_idx]) if begin_idx is not None and row[begin_idx] else default_begin
            e_val = float(row[end_idx]) if end_idx is not None and row[end_idx] else default_end
            orig = row[orig_idx]
            dest = row[dest_idx]
            val = float(row[flow_idx]) if row[flow_idx] else 0.0
            if val <= 0:
                continue
            time_factor = ((e_val - b_val) / 3600.0) if od_units == "per_hour" else 1.0
            scaled_count = val * time_factor * demand_scale
            if scaled_count > 0:
                intervals_map.setdefault((b_val, e_val), []).append((orig, dest, scaled_count))
                total_scaled += scaled_count
    else:
        # 2D Matrix format: Row 0 = [corner_label, dest_1, dest_2, ...], Row i = [origin_i, val_1, val_2, ...]
        dest_zones = [d for d in raw_rows[0][1:] if d]
        time_factor = ((default_end - default_begin) / 3600.0) if od_units == "per_hour" else 1.0
        pairs: list[tuple[str, str, float]] = []
        for row in raw_rows[1:]:
            orig = row[0]
            if not orig or orig.lower() in ("total", "sum"):
                continue
            for col_i, dest in enumerate(dest_zones, start=1):
                if col_i >= len(row) or not row[col_i]:
                    continue
                val = float(row[col_i])
                if val <= 0:
                    continue
                scaled_count = val * time_factor * demand_scale
                if scaled_count > 0:
                    pairs.append((orig, dest, scaled_count))
                    total_scaled += scaled_count
        intervals_map[(default_begin, default_end)] = pairs

    intervals_list = sorted(
        [(b, e, pairs) for (b, e), pairs in intervals_map.items()],
        key=lambda item: item[0],
    )
    return intervals_list, total_scaled


def write_tazrelation_xml(
    intervals: list[tuple[float, float, list[tuple[str, str, float]]]],
    out_xml_path: Path,
) -> None:
    """Write SUMO <data><interval><tazRelation .../></interval></data> XML."""
    data_root = ET.Element("data", {
        "xmlns:xsi": "http://www.w3.org/2001/XMLSchema-instance",
        "xsi:noNamespaceSchemaLocation": "http://sumo.dlr.de/xsd/datamode_file.xsd",
    })
    for idx, (b_val, e_val, pairs) in enumerate(intervals):
        iv_elem = ET.SubElement(data_root, "interval", {
            "id": f"od_interval_{idx}",
            "begin": f"{b_val:g}",
            "end": f"{e_val:g}",
        })
        for orig, dest, count in pairs:
            ET.SubElement(iv_elem, "tazRelation", {
                "from": orig,
                "to": dest,
                "count": f"{count:.4f}",
            })
    tree = ET.ElementTree(data_root)
    ET.indent(tree, space="    ")
    tree.write(out_xml_path, encoding="UTF-8", xml_declaration=True)


def load_network_edge_metadata(net_file: Path) -> tuple[dict[str, dict[str, Any]], set[str], set[str]]:
    """Pre-load normal edge lengths, lane counts, permissions, and boundary/fringe status."""
    net_root = ET.parse(net_file).getroot()
    edges_meta: dict[str, dict[str, Any]] = {}
    incoming_normal: set[str] = set()
    outgoing_normal: set[str] = set()

    for edge in net_root.findall("edge"):
        if edge.get("function") == "internal":
            continue
        eid = edge.get("id", "")
        lanes = edge.findall("lane")
        if not lanes:
            continue
        length = float(lanes[0].get("length", "1.0"))
        lane_perms: list[tuple[set[str] | None, set[str]]] = []
        for lane in lanes:
            allow_attr = lane.get("allow")
            disallow_attr = lane.get("disallow", "")
            allow_set = set(allow_attr.split()) if allow_attr is not None else None
            disallow_set = set(disallow_attr.split()) if disallow_attr else set()
            lane_perms.append((allow_set, disallow_set))
        edges_meta[eid] = {
            "length": max(length, 1.0),
            "num_lanes": len(lanes),
            "lane_perms": lane_perms,
        }

    for conn in net_root.findall("connection"):
        f_id = conn.get("from", "")
        t_id = conn.get("to", "")
        if f_id in edges_meta and t_id in edges_meta:
            outgoing_normal.add(f_id)
            incoming_normal.add(t_id)

    for eid, meta in edges_meta.items():
        meta["has_out"] = eid in outgoing_normal
        meta["has_in"] = eid in incoming_normal

    # Entry fringe = has outgoing connections into network, no incoming normal edges
    entry_fringe = outgoing_normal - incoming_normal
    # Exit fringe = has incoming connections from network, no outgoing normal edges
    exit_fringe = incoming_normal - outgoing_normal
    return edges_meta, entry_fringe, exit_fringe


def edge_allows_vclass(meta: dict[str, Any], vclass: str) -> bool:
    """Return True if at least one lane of the edge allows vclass."""
    for allow_set, disallow_set in meta["lane_perms"]:
        if allow_set is not None:
            if vclass in allow_set or "all" in allow_set:
                return True
        else:
            if vclass not in disallow_set and "all" not in disallow_set:
                return True
    return False


def build_vclass_filtered_taz(
    base_taz_file: Path,
    out_taz_file: Path,
    vclass: str,
    edges_meta: dict[str, dict[str, Any]],
    entry_fringe: set[str],
    exit_fringe: set[str],
    lanes_weighted: bool,
    fringe_factor: float,
) -> None:
    """Create a vClass-specific TAZ XML with weighted <tazSource> and <tazSink> edges."""
    src_root = ET.parse(base_taz_file).getroot()
    dst_root = ET.Element("tazs")

    for taz in src_root.findall("taz"):
        tid = taz.get("id", "")
        edge_ids = taz.get("edges", "").split()
        for child in taz.findall("tazSource"):
            if child.get("id") not in edge_ids:
                edge_ids.append(child.get("id", ""))

        taz_elem = ET.SubElement(dst_root, "taz", {"id": tid})
        kept_src = 0
        kept_snk = 0
        is_ped = vclass == "pedestrian"
        for eid in edge_ids:
            meta = edges_meta.get(eid)
            if meta is None or not edge_allows_vclass(meta, vclass):
                continue
            base_w = meta["length"] * (meta["num_lanes"] if lanes_weighted else 1.0)
            if is_ped or meta.get("has_out", True):
                src_w = base_w * (fringe_factor if eid in entry_fringe and fringe_factor > 0 else 1.0)
                ET.SubElement(taz_elem, "tazSource", {"id": eid, "weight": f"{src_w:.2f}"})
                kept_src += 1
            if is_ped or meta.get("has_in", True):
                snk_w = base_w * (fringe_factor if eid in exit_fringe and fringe_factor > 0 else 1.0)
                ET.SubElement(taz_elem, "tazSink", {"id": eid, "weight": f"{snk_w:.2f}"})
                kept_snk += 1

        if kept_src == 0 or kept_snk == 0:
            raise ValueError(
                f"TAZ '{tid}' in {base_taz_file.name} lacks connected source/sink edges for vClass='{vclass}'."
            )

    tree = ET.ElementTree(dst_root)
    ET.indent(tree, space="    ")
    tree.write(out_taz_file, encoding="UTF-8", xml_declaration=True)


def generate_od_class_demand(
    sumo_home: Path,
    env: dict[str, str],
    net_file: Path,
    base_taz_file: Path,
    od_csv_path: Path,
    vc: dict[str, Any],
    global_cfg: dict[str, Any],
    begin: float,
    end: float,
    demand_scale: float,
    prefix: str,
    out_trip_path: Path,
    out_route_path: Path | None,
    seed: int | None,
    edges_meta: dict[str, dict[str, Any]],
    entry_fringe: set[str],
    exit_fringe: set[str],
    dry_run: bool,
) -> None:
    """Generate validated trips (and optional routes) for a single class from an OD CSV matrix."""
    exe_suffix = ".exe" if os.name == "nt" else ""
    od2trips_bin = sumo_home / "bin" / f"od2trips{exe_suffix}"
    duarouter_bin = sumo_home / "bin" / f"duarouter{exe_suffix}"

    vclass = vc["vclass"]
    edge_perm = vc.get("edge_permission", vclass)
    vtype_id = vc.get("vtype_id") or f"{prefix}_{vclass}"
    vtype_attrs = vc.get("vtype_attributes")
    od_units = vc.get("od_units", global_cfg.get("od_units", "per_hour"))

    intervals, total_scaled = parse_od_csv(od_csv_path, begin, end, demand_scale, od_units=od_units)
    unit_label = "pers" if vclass == "pedestrian" else "veh"
    print(
        f"[{vc.get('name', vclass)}] mode=OD ({od_csv_path.name}) | vClass={vclass} | "
        f"scheduled={total_scaled:.1f} {unit_label}"
    )

    od_cmd_base = [
        str(od2trips_bin),
        "--different-source-sink",
        "--no-step-log",
        "--no-warnings",
        "-b", str(begin),
        "-e", str(end),
        "--prefix", prefix,
    ]
    if seed is not None:
        od_cmd_base.extend(["--seed", str(seed)])
    if vc.get("spread_uniform", False):
        od_cmd_base.append("--spread.uniform")

    if vclass == "pedestrian":
        od_cmd_base.append("--persontrips")
    else:
        od_cmd_base.extend(["--vtype", vtype_id])
        if vc.get("depart_lane"):
            od_cmd_base.extend(["--departlane", str(vc["depart_lane"])])
        depart_spd = vc.get("depart_speed") or vc.get("fringe_depart_speed")
        if depart_spd:
            od_cmd_base.extend(["--departspeed", str(depart_spd)])

    if dry_run:
        preview = od_cmd_base + ["-n", str(base_taz_file), "-z", "<staged_tazrel.xml>", "-o", str(out_trip_path)]
        print("  CMD:", subprocess.list2cmdline(preview))
        return

    with tempfile.TemporaryDirectory() as tmpdir:
        tmp = Path(tmpdir)
        filtered_taz = tmp / f"filtered_{vclass}.taz.xml"
        tazrel_xml = tmp / "od_relations.xml"
        raw_trips = tmp / "raw_od.trips.xml"
        validated_trips = tmp / out_trip_path.name
        staged_routes = (tmp / out_route_path.name) if out_route_path is not None else None

        build_vclass_filtered_taz(
            base_taz_file=base_taz_file,
            out_taz_file=filtered_taz,
            vclass=edge_perm,
            edges_meta=edges_meta,
            entry_fringe=entry_fringe,
            exit_fringe=exit_fringe,
            lanes_weighted=bool(vc.get("lanes_weighted", False)),
            fringe_factor=float(vc.get("fringe_factor", 1.0) or 1.0),
        )
        write_tazrelation_xml(intervals, tazrel_xml)

        od_cmd = od_cmd_base + ["-n", str(filtered_taz), "-z", str(tazrel_xml), "-o", str(raw_trips)]
        subprocess.run(od_cmd, cwd=tmpdir, env=env, check=True)

        # Ensure <vType> (including vClass & custom attributes) is present BEFORE duarouter validation
        apply_vtype_customizations(
            raw_trips,
            vclass=vclass,
            prefix=prefix,
            vtype_id=vtype_id,
            vtype_attrs=vtype_attrs,
            force_vtype=(vclass != "pedestrian"),
        )

        should_validate = bool(vc.get("validate", global_cfg.get("validate_trips", True)))
        walk_factor = vc.get("walk_factor")

        if should_validate:
            dua_trip_cmd = [
                str(duarouter_bin),
                "-n", str(net_file),
                "-a", str(base_taz_file),
                "-r", str(raw_trips),
                "-b", str(begin),
                "-e", str(end),
                "--ignore-errors",
                "--no-step-log",
                "--no-warnings",
                "--write-trips",
                "-o", str(validated_trips),
            ]
            if vclass == "pedestrian" and walk_factor is not None:
                dua_trip_cmd.extend(["--persontrip.walkfactor", str(walk_factor)])
            subprocess.run(dua_trip_cmd, cwd=tmpdir, env=env, check=True)
        else:
            shutil.copyfile(raw_trips, validated_trips)

        if staged_routes is not None and out_route_path is not None:
            dua_route_cmd = [
                str(duarouter_bin),
                "-n", str(net_file),
                "-a", str(base_taz_file),
                "-r", str(validated_trips),
                "-b", str(begin),
                "-e", str(end),
                "--ignore-errors",
                "--no-step-log",
                "--no-warnings",
                "-o", str(staged_routes),
            ]
            if vclass == "pedestrian" and walk_factor is not None:
                dua_route_cmd.extend(["--persontrip.walkfactor", str(walk_factor)])
            subprocess.run(dua_route_cmd, cwd=tmpdir, env=env, check=True)
            shutil.copyfile(staged_routes, out_route_path)

        shutil.copyfile(validated_trips, out_trip_path)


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
    force_vtype: bool = False,
) -> int:
    """Apply custom vType ID/attributes, sort departures chronologically, and return element count."""
    if not xml_path.is_file():
        return 0

    tree = ET.parse(xml_path)
    root = tree.getroot()
    items = root.findall("trip") + root.findall("vehicle") + root.findall("person")

    needs_vtype = force_vtype or bool(vtype_id) or bool(vtype_attrs)
    vtype_elem = root.find("vType")

    if needs_vtype:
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

    # Ensure strict chronological sorting by depart time
    vtypes = [child for child in root if child.tag == "vType"]
    others = [child for child in root if child.tag != "vType"]
    others.sort(key=lambda el: float(el.get("depart", "0")))

    for child in list(root):
        root.remove(child)
    for vt in vtypes:
        root.append(vt)
    for el in others:
        root.append(el)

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


def update_sumocfg(
    sumocfg_path: Path,
    route_files: list[str],
    taz_rel_file: str | None = None,
) -> None:
    """Update <route-files> (and ensure taz_rel_file in <additional-files> when OD is active)."""
    content = sumocfg_path.read_text(encoding="utf-8")
    joined_routes = ",".join(route_files)
    route_pattern = r'(<route-files\s+value=")[^"]*("\s*/>)'
    if re.search(route_pattern, content):
        content = re.sub(route_pattern, rf"\g<1>{joined_routes}\2", content, count=1)
    else:
        content = content.replace(
            "</input>",
            f'        <route-files value="{joined_routes}"/>\n    </input>',
            1,
        )

    if taz_rel_file:
        add_pattern = r'(<additional-files\s+value=")([^"]*)("\s*/>)'
        m = re.search(add_pattern, content)
        if m:
            existing = [x.strip() for x in m.group(2).split(",") if x.strip()]
            if taz_rel_file not in existing:
                existing.append(taz_rel_file)
                content = re.sub(
                    add_pattern,
                    rf"\g<1>{','.join(existing)}\3",
                    content,
                    count=1,
                )
        else:
            content = content.replace(
                "</input>",
                f'        <additional-files value="{taz_rel_file}"/>\n    </input>',
                1,
            )

    sumocfg_path.write_text(content, encoding="utf-8")


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Generate SUMO demand from editable OD CSV matrices or randomTrips rules."
    )
    parser.add_argument(
        "-c", "--config",
        default="demand_config.json",
        help="Path to demand JSON configuration file (default: demand_config.json)",
    )
    parser.add_argument(
        "--mode",
        choices=["od", "random"],
        default=None,
        help="Override demand_mode ('od' or 'random') for classes that support it",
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
        help="Print the resolved SUMO commands without executing them",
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
    default_mode = args.mode or global_cfg.get("demand_mode", "od")
    default_taz_rel = global_cfg.get("taz_file", "districts.taz.xml")

    enabled_classes = [vc for vc in vehicle_classes if vc.get("enabled", True)]
    if not enabled_classes:
        print("Warning: No enabled vehicle classes found in configuration.", file=sys.stderr)
        return 1

    print(f"SUMO_HOME    : {sumo_home}")
    print(f"Config       : {config_path}")
    print(f"Network      : {net_file.name}")
    print(f"Time horizon : {begin:.0f}s - {end:.0f}s | Demand scale: {demand_scale:g}x | Default mode: {default_mode}")
    print("-" * 78)

    edges_meta_cache: tuple[dict[str, dict[str, Any]], set[str], set[str]] | None = None
    used_taz_rel: str | None = None
    active_sumo_inputs: list[str] = []
    summary_rows: list[tuple[str, str, str, str, int]] = []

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

        requested_mode = args.mode or vc.get("demand_mode", default_mode)
        od_rel = vc.get("od_file")
        use_od = (requested_mode == "od") and bool(od_rel)

        if use_od:
            od_csv_path = (base_dir / str(od_rel)).resolve()
            if not od_csv_path.is_file():
                print(f"Error: OD CSV file not found for '{name}': {od_csv_path}", file=sys.stderr)
                return 1
            taz_rel = vc.get("taz_file", default_taz_rel)
            taz_path = (base_dir / taz_rel).resolve()
            if not taz_path.is_file():
                print(f"Error: TAZ file not found: {taz_path}", file=sys.stderr)
                return 1
            used_taz_rel = taz_rel

            if edges_meta_cache is None and not args.dry_run:
                edges_meta_cache = load_network_edge_metadata(net_file)

            edges_meta, entry_fringe, exit_fringe = edges_meta_cache or ({}, set(), set())
            generate_od_class_demand(
                sumo_home=sumo_home,
                env=env,
                net_file=net_file,
                base_taz_file=taz_path,
                od_csv_path=od_csv_path,
                vc=vc,
                global_cfg=global_cfg,
                begin=begin,
                end=end,
                demand_scale=demand_scale,
                prefix=prefix,
                out_trip_path=out_trip_path,
                out_route_path=out_route_path,
                seed=class_seed,
                edges_meta=edges_meta,
                entry_fringe=entry_fringe,
                exit_fringe=exit_fringe,
                dry_run=args.dry_run,
            )
            if args.dry_run:
                active_sumo_inputs.append(out_route_rel if use_routes else out_trip_rel)
                continue
            mode_tag = "OD"
        else:
            mode_tag = "random"
            profile = vc.get("demand_profile")
            if not profile:
                period = compute_period(vc, begin, end, demand_scale)
                rate_vph = 3600.0 / period
                unit_label = "pers/h" if vclass == "pedestrian" else "veh/h"
                print(
                    f"[{name}] mode=random | vClass={vclass} | "
                    f"target={rate_vph:.1f} {unit_label} (period={period:.4f}s)"
                )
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
                print(f"[{name}] mode=random | vClass={vclass} | multi-interval profile ({len(profile)} intervals)")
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
        trip_count = apply_vtype_customizations(
            out_trip_path,
            vclass=vclass,
            prefix=prefix,
            vtype_id=vtype_id,
            vtype_attrs=vtype_attrs,
            force_vtype=(use_od and vclass != "pedestrian"),
        )
        if use_routes and out_route_path is not None:
            route_count = apply_vtype_customizations(
                out_route_path,
                vclass=vclass,
                prefix=prefix,
                vtype_id=vtype_id,
                vtype_attrs=vtype_attrs,
                force_vtype=(use_od and vclass != "pedestrian"),
            )
            chosen_rel = out_route_rel
            final_count = route_count
        else:
            chosen_rel = out_trip_rel
            final_count = trip_count

        active_sumo_inputs.append(chosen_rel)
        summary_rows.append((name, mode_tag, vclass, chosen_rel, final_count))

    should_update_cfg = (
        bool(global_cfg.get("update_sumocfg", True)) and not args.no_update_sumocfg
    )
    sumocfg_rel = global_cfg.get("sumocfg_file", "osm.sumocfg")
    sumocfg_path = (base_dir / sumocfg_rel).resolve()

    if should_update_cfg and sumocfg_path.is_file():
        if args.dry_run:
            print(f"[dry-run] Would update {sumocfg_rel} <route-files> -> {','.join(active_sumo_inputs)}")
        else:
            update_sumocfg(sumocfg_path, active_sumo_inputs, taz_rel_file=used_taz_rel)
            print("-" * 78)
            print(f"Updated {sumocfg_rel} <route-files>: {','.join(active_sumo_inputs)}")

    if summary_rows:
        print("-" * 78)
        print(f"{'Class Name':<14} {'Mode':<8} {'vClass':<12} {'Output File':<27} {'Validated Trips':>13}")
        print("-" * 78)
        total_generated = 0
        for name, mode_tag, vclass, rel_file, count in summary_rows:
            total_generated += count
            print(f"{name:<14} {mode_tag:<8} {vclass:<12} {rel_file:<27} {count:>13,d}")
        print("-" * 78)
        print(f"{'TOTAL':<63} {total_generated:>13,d}")

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
