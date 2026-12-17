"""Auto-detect and normalize client soil-moisture CSV datasets."""
from __future__ import annotations

import csv
import io
import numpy as np
import pandas as pd

from .dataset_pipeline import REQUIRED_DATA_COLUMNS


def _add_motion_columns(
    df: pd.DataFrame,
    speed_kmh: float = 10.0,
    depth_cm: float = 5.0,
) -> pd.DataFrame:
    """Add depth_cm, tractor_speed_kmh, and time_s if missing."""
    speed_kmh = float(speed_kmh)
    depth_cm = float(depth_cm)
    if not np.isfinite(speed_kmh) or speed_kmh <= 0:
        raise ValueError("speed_kmh must be finite and greater than 0")
    if not np.isfinite(depth_cm) or depth_cm <= 0:
        raise ValueError("depth_cm must be finite and greater than 0")
    speed_m_s = speed_kmh / 3.6

    out = df.copy()
    if "depth_cm" not in out.columns:
        out["depth_cm"] = depth_cm
    if "tractor_speed_kmh" not in out.columns:
        out["tractor_speed_kmh"] = speed_kmh
    if "time_s" not in out.columns:
        out["time_s"] = out["longitudinal_distance_m"] / speed_m_s
    if "semi_synthetic_moisture_vwc_pct" not in out.columns:
        out["semi_synthetic_moisture_vwc_pct"] = out["provided_moisture_vwc_pct"]
    return out


def _parse_expanded_grid(
    raw_bytes: bytes,
    speed_kmh: float,
    depth_cm: float,
) -> pd.DataFrame:
    """Parse multi-header spatial grid (Longitudinal x Lateral moisture %)."""
    text = raw_bytes.decode("utf-8-sig", errors="replace")
    rows = list(csv.reader(io.StringIO(text)))

    header_idx = None
    for idx, row in enumerate(rows[:10]):
        if row and "longitudinal" in row[0].strip().lower():
            header_idx = idx
            break
    if header_idx is None:
        raise ValueError("Could not locate 'Longitudinal distance' header row.")

    header = rows[header_idx]
    lateral_cols: list[tuple[int, float]] = []
    for col_idx, cell in enumerate(header[1:], start=1):
        cell_str = cell.strip()
        if not cell_str:
            continue
        try:
            lateral_cols.append((col_idx, float(cell_str)))
        except ValueError:
            continue

    if not lateral_cols:
        raise ValueError("No numeric lateral distance columns found in header.")

    records = []
    for row in rows[header_idx + 1:]:
        if not row or not row[0].strip():
            continue
        try:
            pos_m = float(row[0].strip())
        except ValueError:
            continue
        for col_idx, lat_m in lateral_cols:
            if col_idx >= len(row):
                continue
            val_str = row[col_idx].strip()
            if not val_str:
                continue
            try:
                moist = float(val_str)
            except ValueError:
                continue
            if np.isfinite(pos_m) and np.isfinite(moist):
                records.append({
                    "longitudinal_distance_m": pos_m,
                    "lateral_distance_m": lat_m,
                    "provided_moisture_vwc_pct": moist,
                })

    if not records:
        raise ValueError("No valid numeric moisture observations found in grid.")

    df = pd.DataFrame(records).sort_values(
        ["lateral_distance_m", "longitudinal_distance_m"]
    ).reset_index(drop=True)
    return _add_motion_columns(df, speed_kmh=speed_kmh, depth_cm=depth_cm)


def load_any_dataset(
    raw_bytes: bytes,
    *,
    default_speed_kmh: float = 10.0,
    default_depth_cm: float = 5.0,
) -> tuple[pd.DataFrame, str]:
    """Load internal 7-column CSV, 2-column client CSV, or expanded spatial grid.

    Returns (normalized_dataframe, format_label).
    """
    text_preview = raw_bytes[:1024].decode("utf-8-sig", errors="replace").lower()

    # 1. Expanded multi-header spatial grid
    if "longitudinal distance" in text_preview and "lateral distance" in text_preview:
        return (
            _parse_expanded_grid(
                raw_bytes,
                speed_kmh=default_speed_kmh,
                depth_cm=default_depth_cm,
            ),
            "raw_spatial_grid",
        )

    df = pd.read_csv(io.BytesIO(raw_bytes))
    cols = set(df.columns)

    # 2. Already in internal 7-column schema
    if REQUIRED_DATA_COLUMNS.issubset(cols):
        return df, "internal_schema"

    # 3. Initial 2-column client CSV (distance_m, soil_moisture_content_pct)
    lower_map = {c.strip().lower(): c for c in df.columns}
    if "distance_m" in lower_map and "soil_moisture_content_pct" in lower_map:
        out = pd.DataFrame({
            "longitudinal_distance_m": pd.to_numeric(df[lower_map["distance_m"]], errors="coerce"),
            "lateral_distance_m": 0.0,
            "provided_moisture_vwc_pct": pd.to_numeric(df[lower_map["soil_moisture_content_pct"]], errors="coerce"),
        }).dropna().sort_values("longitudinal_distance_m").reset_index(drop=True)
        return (
            _add_motion_columns(
                out,
                speed_kmh=default_speed_kmh,
                depth_cm=default_depth_cm,
            ),
            "raw_single_line",
        )

    missing = sorted(REQUIRED_DATA_COLUMNS - cols)
    raise ValueError(
        "Unrecognised CSV format. Expected either the client spatial grid, "
        "a 2-column (distance_m, soil_moisture_content_pct) CSV, or the "
        f"internal schema (missing: {', '.join(missing)})."
    )