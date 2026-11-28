"""Load MIMIC-IV-ED Demo v2.2 (ODbL-1.0) and build per-stay pre-outage dose timelines."""
from __future__ import annotations

import csv
import gzip
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Dict, List, Optional

from . import formulary as F
from .models import PreOutageDose, parse_ts

REPO_ROOT = Path(__file__).resolve().parents[2]
DEFAULT_DATA_DIR = REPO_ROOT / "data" / "mimic_iv_ed_demo"
SHOWCASE_DRUGS = ["morphine", "hydromorphone", "insulin", "heparin", "vancomycin", "ondansetron", "fentanyl",
                  "acetaminophen"]


def _rows(data_dir: Path, name: str) -> List[Dict[str, str]]:
    with gzip.open(Path(data_dir) / ("%s.csv.gz" % name), "rt", newline="") as fh:
        return list(csv.DictReader(fh))


@dataclass
class StayTimeline:
    stay_id: str
    intime: str
    outtime: str
    acuity: str
    chiefcomplaint: str
    doses: List[PreOutageDose] = field(default_factory=list)
    n_pyxis_rows: int = 0
    n_medrecon_rows: int = 0

    @property
    def last_dose_time(self) -> Optional[str]:
        return max((d.charttime for d in self.doses), default=None)


def _route_from_label(name: str) -> str:
    up = name.upper()
    if re.search(r"\b(TAB|CAP)\b", up):
        return "PO"
    if re.search(r"\b(BAG|BTL)\b", up):
        return "IV"
    return ""


def _package_text(name: str) -> str:
    m = re.search(r"\d[\d.,]*\s?(?:mg|mcg|gm|g|unit|meq|ml)\S*.*$", name, re.I)
    return m.group(0).strip() if m else ""


def load_stays(data_dir: Optional[Path] = None) -> Dict[str, StayTimeline]:
    d = Path(data_dir) if data_dir else DEFAULT_DATA_DIR
    triage = {r["stay_id"]: r for r in _rows(d, "triage")}
    stays: Dict[str, StayTimeline] = {}
    for r in _rows(d, "edstays"):
        t = triage.get(r["stay_id"], {})
        stays[r["stay_id"]] = StayTimeline(r["stay_id"], r["intime"], r["outtime"], t.get("acuity", ""),
                                           t.get("chiefcomplaint", ""))
    for r in _rows(d, "pyxis"):
        st = stays.get(r["stay_id"])
        if st is None:
            continue
        st.n_pyxis_rows += 1
        canon = F.normalize_drug(r["name"])
        st.doses.append(PreOutageDose(
            stay_id=r["stay_id"], charttime=r["charttime"], raw_name=r["name"], canonical_drug=canon,
            drug_class=F.drug_class(canon), gsn=r.get("gsn", ""), dose_text=_package_text(r["name"]),
            route=_route_from_label(r["name"])))
    for r in _rows(d, "medrecon"):
        if r["stay_id"] in stays:
            stays[r["stay_id"]].n_medrecon_rows += 1
    for st in stays.values():
        st.doses.sort(key=lambda x: (x.charttime, x.raw_name))
    return stays


def known_dose_stays(stays: Dict[str, StayTimeline]) -> List[StayTimeline]:
    """Stays with at least one Pyxis dose whose drug is in the formulary, sorted by stay_id."""
    out = [s for s in stays.values() if any(x.canonical_drug for x in s.doses)]
    return sorted(out, key=lambda s: s.stay_id)


def default_outage(stay: StayTimeline) -> Dict[str, str]:
    last = parse_ts(stay.last_dose_time or stay.intime)
    from datetime import timedelta
    return {"t_down": (last + timedelta(minutes=5)).strftime("%Y-%m-%dT%H:%M:%S"),
            "t_up": (last + timedelta(minutes=185)).strftime("%Y-%m-%dT%H:%M:%S"),
            "reference_date": last.strftime("%Y-%m-%d")}


def showcase_stays(stays: Dict[str, StayTimeline], n: int = 8) -> List[StayTimeline]:
    """One stay per showcase drug (distinct stays), preferring stays with >= 2 Pyxis rows."""
    chosen: List[StayTimeline] = []
    used = set()
    for drug in SHOWCASE_DRUGS:
        cands = [s for s in known_dose_stays(stays)
                 if s.stay_id not in used and any(x.canonical_drug == drug for x in s.doses)]
        cands.sort(key=lambda s: (-min(len([x for x in s.doses if x.canonical_drug]), 4), s.stay_id))
        if cands:
            chosen.append(cands[0])
            used.add(cands[0].stay_id)
    return chosen[:n]
