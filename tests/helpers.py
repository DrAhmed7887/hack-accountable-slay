from downtime_guard import formulary as F
from downtime_guard.models import OutageWindow, PreOutageDose

STAY = "S1"


def pre(drug_label, charttime="2150-03-11 14:00:00", stay=STAY):
    c = F.normalize_drug(drug_label)
    return PreOutageDose(stay, charttime, drug_label, c, F.drug_class(c), "000000", "", "")


def window(stay=STAY):
    return OutageWindow(stay, "2150-03-11T14:10:00", "2150-03-11T18:00:00", "RECOVERING")
