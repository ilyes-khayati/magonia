"""Reproduce the research's forecast (notebook 04) through Magonia's API, live from Earth Engine.

This was once a button on the Model page. It checks the platform against the research notebooks,
which is a developer's task, not a researcher's, so it lives here. Start the API, then from engine/:

    uv run python scripts/reproduce_research.py            # the API on http://127.0.0.1:8000
    uv run python scripts/reproduce_research.py --api URL

It extracts the orchard's NDVI, LST and SPEI-6 with the research's recipe (the strict cloud filter,
March 2000 to December 2024, monthly means after filling gaps on the native dates), fits notebook
04's predictors with its tuned settings, and prints each test RMSE beside the notebook's. On Apple
silicon Ridge, XGBoost and persistence match to every digit; the others differ by at most 0.1%.
"""

import argparse
import json
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

ORCHARD = Path(__file__).parent.parent / "tests" / "data" / "jendouba_orchard.geojson"

# results/04_test_scores.csv of the research repository, original series
NOTEBOOK = {
    "Ridge": 0.059658326223408095,
    "XGBoost": 0.053580356625794745,
    "RandomForest": 0.05834443663862761,
    "SVR": 0.05344341157655594,
    "SARIMAX": 0.054099912278087185,
    "persistence": 0.0971880554489173,
    "climatology": 0.07509957912791944,
}

# Notebook 04's predictors and tuned settings (results/04_best_params.json)
RECIPE = {
    "own_lags": [1, 3, 8, 11, 12, 14, 18, 23, 24],
    "driver_lags": {"spei": [2], "lst": [1]},
    "test_years": 3,
    "models": ["Ridge", "SVR", "RandomForest", "XGBoost", "SARIMAX"],
    "params": {
        "Ridge": {"alpha": 5.011872336272725},
        "SVR": {
            "C": 7.599528920757915,
            "epsilon": 0.05972082434777331,
            "gamma": 0.0194539422879406,
        },
        "RandomForest": {
            "max_depth": 8,
            "max_features": 0.75,
            "min_samples_leaf": 2,
            "n_estimators": 428,
        },
        "XGBoost": {
            "colsample_bytree": 0.7869378119471999,
            "learning_rate": 0.003066396019416707,
            "max_depth": 8,
            "min_child_weight": 4,
            "n_estimators": 2361,
            "reg_lambda": 1.089853846878525,
            "subsample": 0.36046388625944886,
        },
    },
    "rolling": False,
    "research": True,
}


def call(
    api: str, path: str, body: dict | None = None, method: str | None = None
) -> tuple[int, dict]:
    data = json.dumps(body).encode() if body is not None else None
    method = method or ("POST" if body is not None else "GET")
    request = urllib.request.Request(
        api + path, data, {"Content-Type": "application/json"}, method=method
    )
    try:
        with urllib.request.urlopen(request, timeout=60) as response:
            return response.status, (json.load(response) if response.status != 204 else {})
    except urllib.error.HTTPError as error:
        sys.exit(f"{path}: {error.code} {error.read().decode()[:300]}")


def series(area_id: int, variable: str) -> dict:
    """The research's recipe for one variable, as the Data page sends it on the strict filter."""
    gridded = variable == "spei"  # climate grids have no quality flags
    return {
        "area_id": area_id,
        "variable": variable,
        "start": "2000-03-01",
        "end": "2025-01-01",
        "masking": "none" if gridded else "strict",
        "scale": 6 if variable == "spei" else None,
        "resolution": "monthly",
        "max_gap": 12,
        **({} if gridded else {"fill_before": True}),
    }


def extract(api: str, body: dict) -> None:
    _, job = call(api, "/jobs", body)
    while job["status"] not in ("done", "failed"):
        time.sleep(3)
        _, job = call(api, f"/jobs/{job['id']}")
    if job["status"] == "failed":
        sys.exit(f"{body['variable']}: {job.get('error')}")
    print(f"  {body['variable']}: extracted")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("--api", default="http://127.0.0.1:8000")
    api = parser.parse_args().api.rstrip("/")
    geometry = json.loads(ORCHARD.read_text())
    geometry = geometry.get("geometry", geometry)
    if geometry.get("type") == "FeatureCollection":
        geometry = geometry["features"][0]["geometry"]

    # a forecast reads saved areas, so the orchard goes into a workspace that is removed at the end
    _, workspace = call(api, "/workspaces", {"name": "Reproduction check (temporary)"})
    try:
        _, area = call(
            api,
            f"/workspaces/{workspace['id']}/areas",
            {"name": "Jendouba orchard", "geometry": geometry},
        )
        print("Extracting the orchard's series with the research's recipe")
        ndvi, spei, lst = (series(area["id"], v) for v in ("ndvi", "spei", "lst"))
        for body in (ndvi, spei, lst):
            extract(api, body)

        print("Fitting notebook 04's forecast (this takes a few minutes the first time)")
        body = {"response": ndvi, "drivers": [spei, lst], **RECIPE}
        _, result = call(api, "/models", body)
        while result["status"] == "running":
            time.sleep(5)
            _, result = call(api, "/models", body)
        if result["status"] != "done":
            sys.exit(result.get("error", "the forecast failed"))
    finally:
        call(api, f"/workspaces/{workspace['id']}", method="DELETE")
        call(api, f"/workspaces/{workspace['id']}?forever=true", method="DELETE")

    found = {m["name"]: m["test"]["RMSE"] for m in result["models"]}
    found.update({name: b["RMSE"] for name, b in result["baselines"].items()})
    print(f"\n{'Forecaster':14} {'Magonia':>14} {'Notebook 04':>14} {'Difference':>11}")
    for name, notebook in NOTEBOOK.items():
        ours = found.get(name)
        if ours is None:
            print(f"{name:14} {'missing':>14} {notebook:14.10f}")
            continue
        gap = abs(ours - notebook) / notebook
        print(
            f"{name:14} {ours:14.10f} {notebook:14.10f} {'none' if gap < 1e-12 else f'{gap:.2%}':>11}"
        )


if __name__ == "__main__":
    main()
