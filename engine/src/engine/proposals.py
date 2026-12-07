"""Analyses Magonia proposes (requirement AI-07).

When the researcher asks for an analysis, a forecast or another period, the model may call a
tool that describes it. Code checks the description against what the workspace has, and the
interface shows it as a card to add with one click. Nothing is run, added or changed until
the researcher clicks: the model can suggest, never act.
"""

import re

from engine.catalogue import CATALOGUE
from engine.models import LABELS

KINDS = {
    "correlation": "Correlation and lag",
    "decomposition": "Trend and season",
    "trend": "Long-term trend",
    "phenology": "Season dates",
    "lags": "Memory and lags",
    "experiment": "Forecast experiment",
    "purity": "Pixel purity",
}
# The words a model reaches for, mapped to the kinds above
ALIASES = {
    "forecast": "experiment",
    "forecasting": "experiment",
    "model": "experiment",
    "models": "experiment",
    "prediction": "experiment",
    "wavelet": "decomposition",
    "decompose": "decomposition",
    "season": "phenology",
    "seasons": "phenology",
    "season dates": "phenology",
    "lag": "lags",
    "memory": "lags",
    "trends": "trend",
    "mann-kendall": "trend",
    "pixel purity": "purity",
    "pure pixels": "purity",
    "mixed pixels": "purity",
}
VARIABLES = set(CATALOGUE)
SHORT = {"lst": "LST", "lai": "LAI", "gpp": "GPP", "et": "ET"}
# how a model may name each variable, most specific first: "air temperature" before "temperature"
WORDS = {
    "evi": ("evi", "enhanced vegetation"),
    "savi": ("savi", "soil-adjusted", "soil adjusted"),
    "ndmi": ("ndmi", "ndwi", "moisture index", "leaf water"),
    "ndvi": ("ndvi", "greenness", "vegetation index"),
    "lai": ("lai", "leaf area"),
    "fpar": ("fpar", "absorbed"),
    "gpp": ("gpp", "primary production", "productivity"),
    "et": ("evapotranspiration",),
    "soil_moisture": ("soil moisture", "soil water"),
    "nbr": ("nbr", "burn"),
    "air_temperature": ("air temperature", "air temp"),
    "lst": ("lst", "land surface temperature", "temperature"),
    "rain": ("rain", "precipitation"),
    "spei": ("spei", "drought"),
}
# every model the Model page offers (models.LABELS), by any name a researcher may write
MODELS = {
    **{key.lower(): key for key in LABELS},
    **{label.lower(): key for key, label in LABELS.items()},
}
MONTH = re.compile(r"^(\d{4})(?:-(\d{2}))?$")

PROPOSE_TOOL = {
    "type": "function",
    "function": {
        "name": "propose_analysis",
        "description": (
            "Propose an analysis for the researcher to add with one click: nothing runs until "
            "they confirm. Kinds: trend (is it rising or falling over the years), phenology (when "
            "the growing season starts, peaks and ends), decomposition (trend and seasonal part), "
            "correlation (does one variable follow another), lags (which past months matter), "
            "experiment (forecast models, which models and how many years held out for testing), "
            "purity (splits each pixel around the area into evergreen cover, such as olive "
            "trees, which stays green all year, and cover that greens up and dries out within "
            "the year, such as annual crops or grass: it tells an orchard's trees from what "
            "grows between or under them)."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "kind": {"type": "string", "enum": list(KINDS)},
                "variable": {
                    "type": "string",
                    "description": f"{', '.join(CATALOGUE)}: the one studied or forecast",
                },
                "driver": {
                    "type": "string",
                    "description": "for a correlation: the other variable",
                },
                "drivers": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "for lags or an experiment",
                },
                "area": {"type": "string", "description": "area name, for lags or an experiment"},
                "start": {
                    "type": "string",
                    "description": "first month of the period, YYYY or YYYY-MM, if asked",
                },
                "end": {
                    "type": "string",
                    "description": "last month of the period, YYYY or YYYY-MM, if asked",
                },
                "models": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "for an experiment",
                },
                "test_years": {
                    "type": "integer",
                    "description": "for an experiment: years held out",
                },
                "why": {"type": "string", "description": "one sentence: what it will show"},
            },
            "required": ["kind", "why"],
        },
    },
}


class ProposalError(ValueError):
    """A proposal that does not fit the workspace; the message goes back to the model."""


def month(text: str, end: bool) -> str:
    m = MONTH.match(text.strip())
    if not m:
        raise ProposalError(f"the period must be written YYYY or YYYY-MM, not {text!r}")
    return f"{m[1]}-{m[2] or ('12' if end else '01')}"


def named(text: str) -> list[str]:
    """The variables a message names, each once: "air temperature" is not also LST."""
    text = text.lower()
    found = []
    for w, key in sorted(((w, k) for k, ws in WORDS.items() for w in ws), key=lambda p: -len(p[0])):
        pattern = rf"\b{re.escape(w)}\w*"
        if re.search(pattern, text):
            found.append(key)
            text = re.sub(pattern, " ", text)
    return list(dict.fromkeys(found))


def proposal(arguments: dict, areas: list[str], question: str = "") -> dict:
    """The proposal, checked and in the interface's terms. A one-variable analysis of the one
    variable the question names is of that variable, whatever the model wrote (measured, a01)."""
    kind = str(arguments.get("kind", "")).lower().strip()
    kind = ALIASES.get(kind, kind)
    if kind not in KINDS:
        raise ProposalError(f"kind must be one of {', '.join(KINDS)}")
    out: dict = {"kind": kind, "label": KINDS[kind], "why": str(arguments.get("why", "")).strip()}

    def variable(name: str, value) -> str:
        v = str(value or "").strip().lower()
        if v in VARIABLES:
            return v
        for key, words in WORDS.items():
            if any(w in v for w in words):
                return key
        raise ProposalError(f"{name} must be one of {', '.join(CATALOGUE)}")

    if kind in ("correlation", "decomposition", "trend", "lags", "experiment"):
        out["variable"] = variable("variable", arguments.get("variable") or "ndvi")
    if kind in ("decomposition", "trend") and len(asked := named(question)) == 1:
        out["variable"] = asked[0]
    if kind == "phenology":
        out["variable"] = "ndvi"
    if kind == "correlation":
        out["driver"] = variable("driver", arguments.get("driver"))
    if kind in ("lags", "experiment"):
        given = arguments.get("drivers") or [v for v in ("lst", "spei") if v != out["variable"]]
        if isinstance(given, str):
            given = [given]
        # names that are not variables (an area, a model) are left out rather than refused
        known = [
            k
            for d in given
            for k, words in WORDS.items()
            if any(w in str(d).lower() for w in words)
        ]
        out["drivers"] = list(dict.fromkeys(k for k in known if k != out["variable"]))
    if area := str(arguments.get("area") or "").strip():
        found = [a for a in areas if a.lower() == area.lower()]
        if not found:
            raise ProposalError(f"no area is called {area!r}; the areas are {', '.join(areas)}")
        out["area"] = found[0]
    if kind == "experiment":
        names = [MODELS.get(str(m).lower()) for m in arguments.get("models") or []]
        if any(n is None for n in names):
            raise ProposalError(f"models must be among {', '.join(LABELS.values())}")
        # in the Model page's order; none named, the three fast ones it starts with
        out["models"] = [n for n in LABELS if n in names] or ["Ridge", "RandomForest", "XGBoost"]
        years = arguments.get("test_years")
        out["test_years"] = min(max(int(years), 1), 10) if str(years or "").isdigit() else 3
    # an experiment runs on the workspace's period; its test years are its own choice
    start, end = arguments.get("start"), arguments.get("end")
    if (start or end) and kind != "experiment":
        out["period"] = {
            "start": month(str(start), False) if start else None,
            "end": month(str(end), True) if end else None,
        }
    return out


def describe(p: dict) -> str:
    """The proposal in one line, as the researcher will see it on the button."""
    words = {key: SHORT.get(key, v.name) for key, v in CATALOGUE.items()}
    what = p["label"]
    if p["kind"] == "correlation":
        what += f": {words[p['variable']]} and {words[p['driver']]}"
    elif "variable" in p:
        what += f": {words[p['variable']]}"
    if p.get("drivers"):
        what += f" with {', '.join(words[d] for d in p['drivers'])}"
    if p.get("area"):
        what += f", {p['area']}"
    if p["kind"] == "experiment":
        names = {"RandomForest": "Random Forest"}
        what += f"; {', '.join(names.get(m, m) for m in p['models'])}; last {p['test_years']} years held out"
    if period := p.get("period"):
        what += f", period {period['start'] or '…'} to {period['end'] or '…'}"
    return what
