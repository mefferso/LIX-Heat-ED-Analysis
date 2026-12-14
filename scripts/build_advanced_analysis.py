#!/usr/bin/env python3
"""Build adjusted heat-health model summaries for the dashboard.

Models are fitted at region-day resolution so combined-CWA analysis does not
average four regions equally. The response is ED count with a log-population
offset. Each candidate exposure is modeled nonlinearly with a cubic B-spline
and adjusted for year, month, day-of-week, and region (for combined models).
A discrete negative-binomial model is preferred; Poisson GLM is a fallback.
"""
from __future__ import annotations

import csv
import json
import math
from datetime import date, datetime, timezone
from pathlib import Path

import numpy as np
import pandas as pd
import statsmodels.api as sm
import statsmodels.formula.api as smf

ROOT = Path(__file__).resolve().parents[1]
ANALYSIS = ROOT / "data/analysis_region_daily.csv"
WEATHER = ROOT / "data/weather_region_daily.csv"
WBGT = ROOT / "data/wbgt_region_daily.csv"
OUTPUT = ROOT / "data/advanced_analysis.json"
CONFIG = ROOT / "config/geography.json"

METRICS = [
    ("high_f", "High temperature", "°F"),
    ("low_f", "Low temperature", "°F"),
    ("average_f", "Average temperature", "°F"),
    ("peak_heat_index_f", "Peak heat index", "°F"),
    ("regional_wbgt_max_f", "Outdoor WBGT", "°F"),
    ("morning_low_f", "Overnight / morning low", "°F"),
    ("hi_hours_105", "Hours with HI ≥105°F", "hours"),
    ("hi_hours_108", "Hours with HI ≥108°F", "hours"),
    ("hi_2day_mean_f", "2-day mean peak HI", "°F"),
    ("hi_3day_mean_f", "3-day mean peak HI", "°F"),
    ("consecutive_hi108_days", "Consecutive HI ≥108°F days", "days"),
]


def read_csv(path):
    if not path.exists():
        return pd.DataFrame()
    return pd.read_csv(path)


def merge_data():
    a = read_csv(ANALYSIS)
    w = read_csv(WEATHER)
    if a.empty or w.empty:
        return pd.DataFrame()
    keys = ["date", "ldh_region"]
    df = a.merge(w, on=keys, how="left", suffixes=("", "_wx"))
    b = read_csv(WBGT)
    if not b.empty:
        df = df.merge(b[["date", "ldh_region", "regional_wbgt_max_f"]], on=keys, how="left")
    else:
        df["regional_wbgt_max_f"] = np.nan
    df["date"] = pd.to_datetime(df["date"])
    df["year"] = df["date"].dt.year.astype(str)
    df["month"] = df["date"].dt.month.astype(str)
    df["dow"] = df["date"].dt.dayofweek.astype(str)
    df["ldh_region"] = df["ldh_region"].astype(str)

    # Be compatible with analysis CSVs generated just before the population columns
    # were introduced. This also makes weather and LDH workflows safe to serialize
    # in either order after a code deployment.
    cfg = json.loads(CONFIG.read_text())
    configured_population = {}
    for rid, region in cfg["regions"].items():
        base = sum(
            int(p.get("population_2020") or 0)
            for p in cfg["parishes"] if str(p.get("region")) == str(rid)
        )
        configured_population[str(rid)] = base + int(region.get("health_population_extra_2020") or 0)

    if "health_population_2020" not in df.columns:
        df["health_population_2020"] = df["ldh_region"].map(configured_population)
    else:
        population = pd.to_numeric(df["health_population_2020"], errors="coerce")
        fallback = df["ldh_region"].map(configured_population)
        # Whole-column replacement avoids Pandas rejecting an empty masked write
        # into an integer column when every published population is already valid.
        df["health_population_2020"] = population.where(population.gt(0), fallback)

    df["ed_visits"] = pd.to_numeric(df["ed_visits"], errors="coerce")
    if "ed_visits_per_100k" not in df.columns:
        df["ed_visits_per_100k"] = df["ed_visits"] / df["health_population_2020"] * 100000.0
    else:
        df["ed_visits_per_100k"] = pd.to_numeric(df["ed_visits_per_100k"], errors="coerce")
    for key, _, _ in METRICS:
        df[key] = pd.to_numeric(df.get(key), errors="coerce")
    return df


def fit_one(data, metric, include_region):
    cols = ["ed_visits", "health_population_2020", metric, "year", "month", "dow"]
    if include_region:
        cols.append("ldh_region")
    d = data[cols].replace([np.inf, -np.inf], np.nan).dropna().copy()
    if len(d) < 80 or d[metric].nunique() < 8:
        return {"n": int(len(d)), "status": "insufficient_data"}

    terms = [f"bs({metric}, df=4, degree=3)", "C(year)", "C(month)", "C(dow)"]
    if include_region:
        terms.append("C(ldh_region)")
    formula = "ed_visits ~ " + " + ".join(terms)
    offset = np.log(d["health_population_2020"].clip(lower=1))

    kind = "negative_binomial"
    try:
        model = smf.negativebinomial(formula, data=d, offset=offset).fit(disp=0, maxiter=200)
        if not model.mle_retvals.get("converged") or not math.isfinite(float(model.aic)):
            raise ValueError("Negative-binomial fit did not converge with finite AIC")
    except Exception:
        kind = "poisson_fallback"
        try:
            model = smf.glm(
                formula, data=d, family=sm.families.Poisson(), offset=offset
            ).fit()
            if not model.converged or not math.isfinite(float(model.aic)):
                return {"n": int(len(d)), "status": "not_converged"}
        except (ValueError, ArithmeticError, np.linalg.LinAlgError):
            return {"n": int(len(d)), "status": "fit_failed"}

    p50, p90 = [float(x) for x in d[metric].quantile([0.50, 0.90])]
    prototype = d.iloc[[len(d)//2]].copy()
    low = prototype.copy()
    high = prototype.copy()
    low[metric] = p50
    high[metric] = p90
    pop = float(prototype["health_population_2020"].iloc[0])
    pred_low = float(np.asarray(model.predict(low, offset=np.log([pop])))[0])
    pred_high = float(np.asarray(model.predict(high, offset=np.log([pop])))[0])
    rr = pred_high / pred_low if pred_low > 0 else None

    return {
        "status": "ok",
        "model": kind,
        "n": int(len(d)),
        "aic": float(model.aic) if math.isfinite(float(model.aic)) else None,
        "p50": p50,
        "p90": p90,
        "rate_ratio_p90_vs_p50": float(rr) if rr is not None and math.isfinite(rr) else None,
    }


def model_group(df, regions, summer_only=False):
    d = df[df["ldh_region"].isin(regions)].copy()
    if summer_only:
        d = d[d["date"].dt.month.isin([6, 7, 8])]
    include_region = len(regions) > 1
    core_keys = [key for key, _, _ in METRICS[:5]]
    common = d.replace([np.inf, -np.inf], np.nan).dropna(
        subset=[*core_keys, "ed_visits", "health_population_2020"]
    )
    common = common[common["health_population_2020"].gt(0)]
    # Define one tail mask from the same complete rows before fitting any metric.
    keep = pd.Series(True, index=common.index)
    for key in core_keys:
        lo, hi = common[key].quantile([0.01, 0.99])
        keep &= common[key].between(lo, hi)
    common = common.loc[keep]
    results = {}
    families = {}
    for key, label, unit in METRICS:
        if key in common:
            sample = common.loc[np.isfinite(common[key])]
            result = fit_one(sample, key, include_region)
        else:
            sample = common.iloc[0:0]
            result = {"n": 0, "status": "unavailable"}
        result["label"] = label
        result["unit"] = unit
        results[key] = result
        if result.get("status") == "ok" and result.get("aic") is not None and sample.index.equals(common.index):
            families.setdefault(result["model"], []).append(key)
    for keys in families.values():
        if len(keys) < 2:
            continue
        best = min(results[key]["aic"] for key in keys)
        for key in keys:
            results[key]["delta_aic"] = float(results[key]["aic"] - best)
    return results


def main():
    df = merge_data()
    if df.empty:
        OUTPUT.write_text(json.dumps({"generated_at": datetime.now(timezone.utc).isoformat(),
                                      "status": "no_data", "groups": {}}, indent=2) + "\n")
        return

    groups = {
        "all": ["1", "2", "3", "9"],
        "1": ["1"], "2": ["2"], "3": ["3"], "9": ["9"],
    }
    payload = {
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "status": "ok",
        "comparison_version": 2,
        "method": (
            "Region-day count models with log(population) offset; cubic B-spline exposure; "
            "adjusted for year, month, day-of-week, and region for combined models. "
            "One complete core exposure cohort with a shared 1st–99th percentile tail screen per group and period. "
            "Discrete negative binomial preferred; Poisson fallback if fitting fails. ΔAIC only within identical rows and likelihood family."
        ),
        "groups": {},
    }
    for name, regions in groups.items():
        payload["groups"][name] = {
            "all_months": model_group(df, regions, False),
            "jja": model_group(df, regions, True),
        }
    OUTPUT.write_text(json.dumps(payload, indent=2) + "\n")
    print(f"Wrote adjusted analysis for {len(groups)} groups")


if __name__ == "__main__":
    main()
