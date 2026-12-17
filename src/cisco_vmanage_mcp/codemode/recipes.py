"""Versioned examples for MCP clients and the fixed Operations Canvas action."""

from dataclasses import dataclass


@dataclass(frozen=True)
class Recipe:
    description: str
    required: tuple[str, ...]
    program: str


CHANGE_BRIEF = Recipe(
    "Compare two ordered captures and highlight reachability changes and session deltas.",
    ("before_id", "after_id"),
    """
comparison = await compare_snapshots(before_id=inputs["before_id"], after_id=inputs["after_id"], limit=100)
lost = []
recovered = []
for row in comparison["changes"]["items"]:
    if row["kind"] == "reachable":
        if row["before"] is True and row["after"] is False:
            lost.append(row["system_ip"])
        if row["before"] is False and row["after"] is True:
            recovered.append(row["system_ip"])
{"verdict": comparison["verdict"], "lost": lost, "recovered": recovered,
 "bfd_down_delta": comparison["bfd_down_delta"], "control_down_delta": comparison["control_down_delta"],
 "alarm_delta": comparison["alarm_delta"]}
""",
)

RECIPES = {
    "change_brief": CHANGE_BRIEF,
    "transport_risk": Recipe(
        "Join sites with at most one up BFD colour to measured loss above 1% and local ownership.",
        ("snapshot_id",),
        """
risk = await find_path_risks(snapshot_id=inputs["snapshot_id"], limit=100)
rows = []
matched = 0
for site in risk["low_redundancy"]["items"]:
    key = site["site_id"]
    paths = [v for v in risk["violations"]["items"] if v["site_id"] == key and "loss_percent" in v["violations"]]
    if paths:
        matched = matched + 1
    if paths and len(rows) < 10:
        meta = await service_context(site_id=key)
        owner = meta["local_cmdb"] or {}
        rows.append({"site_id": key, "up_colors": site["up_colors"], "peak_loss_percent": max([p["loss_percent"] for p in paths]),
                     "owner": owner.get("owner"), "criticality": owner.get("criticality"),
                     "providers": [c["provider"] for c in owner.get("circuits", [])]})
{"first_ten_matches": rows, "matches_in_pages": matched, "unknown_sites": risk["unknown_sites"]["total"], "low_redundancy": risk["low_redundancy"]["total"]}
""",
    ),
    "site_handover": Recipe(
        "Prepare a site report and a NOC handover preview for one capture.",
        ("snapshot_id", "site_id"),
        """
report = await site_report(site_id=inputs["site_id"], snapshot_id=inputs["snapshot_id"])
draft = await handover(site_id=inputs["site_id"], snapshot_id=inputs["snapshot_id"])
{"health": report["health"], "alarms": report["alarms"], "preview": draft["preview"], "digest": draft["content_sha256"]}
""",
    ),
    "recurring_loss": Recipe(
        "Review repeated loss and observation gaps at one site between two ISO timestamps.",
        ("site_id", "start", "end"),
        """
history = await incident_timeline(site_id=inputs["site_id"], start=inputs["start"], end=inputs["end"])
{"longest": history["longest_repeated_loss"], "gaps": history["gap_count"], "counts": history["counts"],
 "next_check": history["next_check"], "causation": history["causation"]}
""",
    ),
}
