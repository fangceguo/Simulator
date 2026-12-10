#!/usr/bin/env python3
"""Partition osm.net.xml into a balanced cols×rows TAZ grid and create starter OD CSVs.

Usage:
  python generate_zones.py --cols 4 --rows 4
"""

from __future__ import annotations

import argparse
import csv
import math
import xml.etree.ElementTree as ET
from collections import Counter
from pathlib import Path


PALETTE = [
    "255,99,71",   "70,170,255",  "100,220,100", "255,185,50",
    "190,120,255", "64,224,208",  "255,105,180", "173,255,47",
    "255,140,0",   "0,191,255",   "144,238,144", "255,215,0",
    "218,112,214", "32,178,170",  "240,128,128", "135,206,250",
]


def lane_allows(lane: ET.Element, vclass: str) -> bool:
    allow = lane.get("allow")
    disallow = lane.get("disallow", "")
    if allow is not None:
        return vclass in allow.split() or "all" in allow.split()
    return vclass not in disallow.split() and "all" not in disallow.split()


def distribute_integer_matrix(
    weights: list[list[float]],
    target_total: int,
) -> list[list[int]]:
    """Scale non-negative weights to exact integer cell counts summing to target_total."""
    n = len(weights)
    flat_sum = sum(sum(row) for row in weights)
    if flat_sum <= 0 or target_total <= 0:
        return [[0] * n for _ in range(n)]

    exact = [[w * target_total / flat_sum for w in row] for row in weights]
    floored = [[int(math.floor(val)) for val in row] for row in exact]
    remainder = target_total - sum(sum(row) for row in floored)

    fracs: list[tuple[float, int, int]] = []
    for i in range(n):
        for j in range(n):
            fracs.append((exact[i][j] - floored[i][j], i, j))
    fracs.sort(reverse=True)

    for k in range(remainder):
        _, i, j = fracs[k]
        floored[i][j] += 1
    return floored


def write_matrix_csv(csv_path: Path, zone_ids: list[str], matrix: list[list[int]]) -> None:
    with csv_path.open("w", newline="", encoding="utf-8") as f:
        writer = csv.writer(f)
        writer.writerow(["origin\\destination"] + zone_ids)
        for zid, row in zip(zone_ids, matrix):
            writer.writerow([zid] + row)


def main() -> int:
    parser = argparse.ArgumentParser(description="Generate balanced grid TAZ zones and starter OD CSVs.")
    parser.add_argument("--cols", type=int, default=4, help="Number of West-to-East columns (default: 4)")
    parser.add_argument("--rows", type=int, default=4, help="Number of North-to-South rows (default: 4)")
    parser.add_argument("--net", default="osm.net.xml", help="Input SUMO network file")
    parser.add_argument("--taz-out", default="districts.taz.xml", help="Output SUMO TAZ XML file")
    parser.add_argument("--od-dir", default="od_matrices", help="Output folder for OD CSVs and zones_info.csv")
    parser.add_argument("--passenger-total", type=int, default=8000, help="Unscaled passenger trips/h total")
    parser.add_argument("--truck-total", type=int, default=100, help="Unscaled truck trips/h total")
    parser.add_argument("--pedestrian-total", type=int, default=5800, help="Unscaled pedestrian trips/h total")
    parser.add_argument("--bus-total", type=int, default=120, help="Unscaled bus trips/h total")
    args = parser.parse_args()

    base_dir = Path(__file__).resolve().parent
    net_path = (base_dir / args.net).resolve()
    taz_path = (base_dir / args.taz_out).resolve()
    od_dir = (base_dir / args.od_dir).resolve()
    od_dir.mkdir(parents=True, exist_ok=True)

    net_root = ET.parse(net_path).getroot()

    all_records: list[tuple[float, float, ET.Element, bool, bool]] = []
    car_xs: list[float] = []
    car_ys: list[float] = []

    for edge in net_root.findall("edge"):
        if edge.get("function") == "internal":
            continue
        if edge.get("type", "").startswith("railway."):
            continue
        lanes = edge.findall("lane")
        if not lanes:
            continue
        has_car = any(lane_allows(l, "passenger") for l in lanes)
        has_ped = any(lane_allows(l, "pedestrian") for l in lanes)
        if not (has_car or has_ped):
            continue
        pts = [tuple(map(float, p.split(","))) for p in lanes[0].get("shape", "").split()]
        mx = sum(p[0] for p in pts) / len(pts)
        my = sum(p[1] for p in pts) / len(pts)
        all_records.append((mx, my, edge, has_car, has_ped))
        if has_car:
            car_xs.append(mx)
            car_ys.append(my)

    car_xs.sort()
    car_ys.sort()
    nx, ny = args.cols, args.rows

    x_splits = [0.0] + [car_xs[int(i * len(car_xs) / nx)] for i in range(1, nx)] + [3000.0]
    # Sort Y splits ascending; Row 1 is North (highest Y), Row ny is South (lowest Y)
    y_splits_asc = [0.0] + [car_ys[int(j * len(car_ys) / ny)] for j in range(1, ny)] + [2000.0]

    min_vis_x, max_vis_x = min(car_xs) - 20.0, max(car_xs) + 20.0
    min_vis_y, max_vis_y = min(car_ys) - 20.0, max(car_ys) + 20.0

    # Define zones in reading order: Row 1 (North) -> Row ny (South), Col 1 (West) -> Col nx (East)
    total_zones = nx * ny
    pad = max(2, len(str(total_zones)))
    zones_meta: list[dict[str, object]] = []
    grid_to_idx: dict[tuple[int, int], int] = {}

    idx = 0
    for r_north in range(1, ny + 1):
        y_band = ny - r_north  # ny-1 is northernmost band, 0 is southernmost band
        y0, y1 = y_splits_asc[y_band], y_splits_asc[y_band + 1]
        for c_west in range(1, nx + 1):
            c_band = c_west - 1
            x0, x1 = x_splits[c_band], x_splits[c_band + 1]
            zid = f"TAZ_{idx + 1:0{pad}d}_R{r_north}C{c_west}"
            grid_to_idx[(r_north, c_west)] = idx
            zones_meta.append({
                "id": zid,
                "row": r_north,
                "col": c_west,
                "x0": x0,
                "x1": x1,
                "y0": y0,
                "y1": y1,
                "is_boundary": (r_north in (1, ny) or c_west in (1, nx)),
                "color": PALETTE[idx % len(PALETTE)],
                "edges": [],
                "car_count": 0,
                "ped_count": 0,
                "streets": Counter(),
            })
            idx += 1

    for mx, my, edge, has_car, has_ped in all_records:
        c_band = next((i for i in range(nx) if x_splits[i] <= mx < x_splits[i + 1]), nx - 1)
        y_band = next((j for j in range(ny) if y_splits_asc[j] <= my < y_splits_asc[j + 1]), ny - 1)
        r_north = ny - y_band
        c_west = c_band + 1
        z = zones_meta[grid_to_idx[(r_north, c_west)]]
        z["edges"].append(edge.get("id", ""))  # type: ignore[attr-defined]
        if has_car:
            z["car_count"] = int(z["car_count"]) + 1  # type: ignore[arg-type]
        if has_ped:
            z["ped_count"] = int(z["ped_count"]) + 1  # type: ignore[arg-type]
        nm = edge.get("name")
        if nm and nm != "edge":
            z["streets"][nm] += 1  # type: ignore[index]

    tazs_root = ET.Element("tazs", {
        "xmlns:xsi": "http://www.w3.org/2001/XMLSchema-instance",
        "xsi:noNamespaceSchemaLocation": "http://sumo.dlr.de/xsd/taz_file.xsd",
    })

    row_labels = {1: "North", ny: "South"}
    col_labels = {1: "West", nx: "East"}

    with (od_dir / "zones_info.csv").open("w", newline="", encoding="utf-8") as f:
        writer = csv.writer(f)
        writer.writerow([
            "taz_id", "grid_row", "grid_col", "position", "key_streets",
            "car_edges", "pedestrian_edges", "total_edges",
        ])
        for z in zones_meta:
            r_i = int(z["row"])  # type: ignore[arg-type]
            c_i = int(z["col"])  # type: ignore[arg-type]
            r_lbl = row_labels.get(r_i, f"Mid-Row-{r_i}")
            c_lbl = col_labels.get(c_i, f"Mid-Col-{c_i}")
            pos_desc = f"R{r_i}C{c_i} ({r_lbl} / {c_lbl})"

            streets_ctr: Counter[str] = z["streets"]  # type: ignore[assignment]
            top_streets = "; ".join(s for s, _ in streets_ctr.most_common(3)) or "Local streets"

            vx0 = max(min_vis_x, float(z["x0"]))  # type: ignore[arg-type]
            vx1 = min(max_vis_x, float(z["x1"]))  # type: ignore[arg-type]
            vy0 = max(min_vis_y, float(z["y0"]))  # type: ignore[arg-type]
            vy1 = min(max_vis_y, float(z["y1"]))  # type: ignore[arg-type]
            shape = f"{vx0:.1f},{vy0:.1f} {vx1:.1f},{vy0:.1f} {vx1:.1f},{vy1:.1f} {vx0:.1f},{vy1:.1f} {vx0:.1f},{vy0:.1f}"

            edges_list: list[str] = z["edges"]  # type: ignore[assignment]
            ET.SubElement(tazs_root, "taz", {
                "id": str(z["id"]),
                "name": f"{pos_desc}: {top_streets}",
                "color": str(z["color"]),
                "fill": "0",
                "shape": shape,
                "edges": " ".join(edges_list),
            })
            writer.writerow([
                z["id"], r_i, c_i, pos_desc, top_streets,
                z["car_count"], z["ped_count"], len(edges_list),
            ])

    tree = ET.ElementTree(tazs_root)
    ET.indent(tree, space="    ")
    tree.write(taz_path, encoding="UTF-8", xml_declaration=True)

    # Build realistic spatial test OD weights across the N×N grid
    zone_ids = [str(z["id"]) for z in zones_meta]
    pass_w: list[list[float]] = []
    truck_w: list[list[float]] = []
    ped_w: list[list[float]] = []
    bus_w: list[list[float]] = []

    for i, zi in enumerate(zones_meta):
        ri, ci = int(zi["row"]), int(zi["col"])  # type: ignore[arg-type]
        bi = bool(zi["is_boundary"])
        p_row, t_row, w_row, b_row = [], [], [], []
        for j, zj in enumerate(zones_meta):
            rj, cj = int(zj["row"]), int(zj["col"])  # type: ignore[arg-type]
            bj = bool(zj["is_boundary"])
            dist_grid = math.hypot(ri - rj, ci - cj)

            # Passenger: moderate through/arterial preference + cross-district trips, light intra-zone
            if i == j:
                pw = 0.25
            else:
                b_boost = (1.6 if bi else 1.0) * (1.6 if bj else 1.0)
                pw = b_boost * (0.7 + 0.35 * dist_grid)
            p_row.append(pw)

            # Truck: boundary-to-boundary and medium/long cross-district trips, 0 intra-zone
            if dist_grid < 1.1:
                tw = 0.0
            else:
                tb = (2.0 if bi else 0.7) * (2.0 if bj else 0.7)
                tw = tb * dist_grid
            t_row.append(tw)

            # Pedestrian: distance-decaying local & neighboring zone walks (< ~2 km)
            ped_attract_i = 1.0 + 0.002 * int(zi["ped_count"])  # type: ignore[arg-type]
            ped_attract_j = 1.0 + 0.002 * int(zj["ped_count"])  # type: ignore[arg-type]
            if i == j:
                ww = 1.8 * ped_attract_i
            elif dist_grid <= 2.3:
                ww = ped_attract_i * ped_attract_j * math.exp(-0.85 * dist_grid)
            else:
                ww = 0.0
            w_row.append(ww)

            # Bus: corridor movements along rows (East-West) or columns (North-South) between boundary zones
            if i != j and (ri == rj or ci == cj) and (bi or bj) and dist_grid >= 2.0:
                bw = 2.0 if (bi and bj) else 1.0
            else:
                bw = 0.0
            b_row.append(bw)

        pass_w.append(p_row)
        truck_w.append(t_row)
        ped_w.append(w_row)
        bus_w.append(b_row)

    write_matrix_csv(od_dir / "od_passenger.csv", zone_ids, distribute_integer_matrix(pass_w, args.passenger_total))
    write_matrix_csv(od_dir / "od_truck.csv", zone_ids, distribute_integer_matrix(truck_w, args.truck_total))
    write_matrix_csv(od_dir / "od_pedestrian.csv", zone_ids, distribute_integer_matrix(ped_w, args.pedestrian_total))
    write_matrix_csv(od_dir / "od_bus.csv", zone_ids, distribute_integer_matrix(bus_w, args.bus_total))

    print(f"Generated {total_zones} TAZ zones ({nx} cols × {ny} rows) -> {taz_path.name}")
    print(f"Wrote zone summary -> {od_dir / 'zones_info.csv'}")
    print(f"Wrote {total_zones}×{total_zones} OD CSV matrices in {od_dir.name}/")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
