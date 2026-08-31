#!/usr/bin/env python3
"""Extract crop-transition statistics from the agri_cd_001_p change-detection rasters.

The numbers behind index.html come from the GDAL raster attribute table (RAT)
embedded in each raster's ``.aux.xml`` sidecar, not from the pixel data. Every
RAT row is one transition class (CLASS_FROM -> CLASS_TO) with a pixel COUNT and
an AREA in square metres, so the full 5x5 matrix per year-pair is available
without touching the ~570 MB rasters.

Usage
-----
    python tools/extract_rat.py [SRC_DIR] [-o OUT_DIR]

SRC_DIR defaults to the parent of this repository (where the rasters live).
Writes data/crop_area_by_year_2015_2024_rai.csv,
data/crop_transition_matrix_2015_2024_rai.csv and data/transitions.json.
"""

from __future__ import annotations

import argparse
import csv
import json
import re
import sys
import xml.etree.ElementTree as ET
from pathlib import Path

# Fixed display order. Every table, chart and CSV in this project uses it.
CROPS = ["Rice", "Sugarcane", "Maize", "Cassava", "Others"]
CROPS_TH = ["ข้าว", "อ้อย", "ข้าวโพด", "มันสำปะหลัง", "พืชอื่น ๆ"]

SQM_PER_RAI = 1600.0
PAIR_RE = re.compile(r"_p_(\d{4})to(\d{4})\.tif\.aux\.xml$")


def read_rat(path: Path) -> list[dict[str, str]]:
    """Return the raster attribute table of band 1 as a list of field dicts."""
    band = ET.parse(path).getroot().find("PAMRasterBand")
    if band is None:
        raise ValueError(f"{path.name}: no PAMRasterBand")
    rat = band.find("GDALRasterAttributeTable")
    if rat is None:
        raise ValueError(f"{path.name}: no GDALRasterAttributeTable")
    names = [fd.findtext("Name") for fd in rat.findall("FieldDefn")]
    return [
        dict(zip(names, [f.text for f in row.findall("F")]))
        for row in rat.findall("Row")
    ]


def matrix_from_rat(rows: list[dict[str, str]]) -> list[list[float]]:
    """Collapse RAT rows into a 5x5 from->to matrix in rai."""
    idx = {c: i for i, c in enumerate(CROPS)}
    m = [[0.0] * len(CROPS) for _ in CROPS]
    for r in rows:
        src, dst = r.get("CLASS_FROM"), r.get("CLASS_TO")
        if src not in idx or dst not in idx:
            raise ValueError(f"unexpected class pair: {src!r} -> {dst!r}")
        m[idx[src]][idx[dst]] += float(r["AREA"]) / SQM_PER_RAI
    return m


def collect(src_dir: Path) -> list[dict]:
    pairs = []
    for path in sorted(src_dir.glob("agri_cd_001_p_*.tif.aux.xml")):
        hit = PAIR_RE.search(path.name)
        if not hit:
            continue
        y0, y1 = int(hit.group(1)), int(hit.group(2))
        pairs.append({"y0": y0, "y1": y1, "m": matrix_from_rat(read_rat(path))})
    pairs.sort(key=lambda p: p["y0"])
    if not pairs:
        raise SystemExit(f"no agri_cd_001_p_*.tif.aux.xml found in {src_dir}")
    return pairs


def write_csv(path: Path, rows: list[list]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    # utf-8-sig so Excel on a Thai locale reads the crop names correctly.
    with path.open("w", encoding="utf-8-sig", newline="") as fh:
        csv.writer(fh, lineterminator="\r\n").writerows(rows)
    print(f"wrote {path}")


def main(argv: list[str] | None = None) -> int:
    here = Path(__file__).resolve().parent.parent
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("src_dir", nargs="?", default=str(here.parent),
                    help="directory holding the rasters and their .aux.xml sidecars")
    ap.add_argument("-o", "--out-dir", default=str(here / "data"),
                    help="where to write the CSV and JSON output")
    args = ap.parse_args(argv)

    pairs = collect(Path(args.src_dir))
    out = Path(args.out_dir)

    # Annual area: the origin side of each pair, plus the destination side of
    # the last pair to stand in for the final year.
    years, series = [], []
    for p in pairs:
        years.append(p["y0"])
        series.append([sum(p["m"][i]) for i in range(len(CROPS))])
    years.append(pairs[-1]["y1"])
    series.append([sum(r[j] for r in pairs[-1]["m"]) for j in range(len(CROPS))])

    rows = [["year", *CROPS_TH, "total_rai"]]
    for y, vals in zip(years, series):
        rows.append([y, *(round(v) for v in vals), round(sum(vals))])
    rows.append([f"change_{years[0]}_{years[-1]}",
                 *(round(series[-1][i] - series[0][i]) for i in range(len(CROPS))),
                 round(sum(series[-1]) - sum(series[0]))])
    write_csv(out / "crop_area_by_year_2015_2024_rai.csv", rows)

    # Long-format transitions: every pair, then the 9-pair total.
    rows = [["period", "from_crop", "to_crop", "area_rai"]]
    agg = [[0.0] * len(CROPS) for _ in CROPS]
    for p in pairs:
        for i in range(len(CROPS)):
            for j in range(len(CROPS)):
                v = p["m"][i][j]
                agg[i][j] += v
                if v > 0:
                    rows.append([f"{p['y0']}-{p['y1']}", CROPS_TH[i], CROPS_TH[j], round(v)])
    span = f"{years[0]}-{years[-1]}_total"
    for i in range(len(CROPS)):
        for j in range(len(CROPS)):
            if agg[i][j] > 0:
                rows.append([span, CROPS_TH[i], CROPS_TH[j], round(agg[i][j])])
    write_csv(out / "crop_transition_matrix_2015_2024_rai.csv", rows)

    # The exact object index.html embeds, so the page can be regenerated.
    payload = {
        "crops": CROPS,
        "agg": [[round(v) for v in r] for r in agg],
        "pairs": [
            {"id": f"{p['y0']}to{p['y1']}", "y0": p["y0"], "y1": p["y1"],
             "m": [[round(v) for v in r] for r in p["m"]]}
            for p in pairs
        ],
    }
    out.mkdir(parents=True, exist_ok=True)
    (out / "transitions.json").write_text(
        json.dumps(payload, separators=(",", ":")), encoding="utf-8")
    print(f"wrote {out / 'transitions.json'}")

    changed = sum(agg[i][j] for i in range(len(CROPS))
                  for j in range(len(CROPS)) if i != j)
    print(f"\n{len(pairs)} year-pairs, crop switching {changed:,.0f} rai cumulative")
    return 0


if __name__ == "__main__":
    sys.exit(main())
