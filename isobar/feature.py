"""Build script.json for an in-depth feature (e.g. the Load-Bearing series) from a feature spec.

A feature is not a news bulletin: no ranking, no outlet counts, no Below the Radar. It reuses the bulletin's
scenes (cold open, sting, chapter scenes with map/card panels, documentary slot, outro) and render.py swaps the
news-only screens when script.json carries a "feature" block.

Spec (features/<slug>/editorial.json):
  {"feature": {"series", "episode", "title", "strapline", "yt_title", "next", "ask"},
   "cold_open": str, "intro": str, "outro": str, "title_tags": [3 short tags],
   "chapters": [{"id", "kicker", "headline", "facts": [3], "narration", "place"?, "country"?, "card"?, "chart"?,
                 "source_line"}],
   "doc": {"story": <chapter id>, "timeline"?: {...}, "clippings"?: {...}},
   "sources": [names for the closing credit roll]}

Usage: python -m isobar.feature features/load-bearing-01
"""
import argparse
from pathlib import Path

from .common import load, save
from .script import geocode


def build(spec):
    f = spec["feature"]
    label = f"{f['series'].upper()} · EPISODE {f['episode']}"
    stories = []
    for k, c in enumerate(spec["chapters"]):
        lat, lon = geocode(c.get("place"))
        stories.append({
            "id": c["id"], "segment": "top", "category": c["kicker"].upper(), "label": c.get("label") or c["kicker"].title(),
            "headline": c["headline"], "facts": c["facts"][:3], "narration": c["narration"].strip(), "next": None,
            "place": c.get("place") if lat is not None else None, "country": c.get("country"), "countries": c.get("countries"),
            "lat": lat, "lon": lon, "sources": 0, "outlets": [], "outlet_line": "", "why": "",
            "card": c.get("card"), "photo": c.get("photo"), "chart": c.get("chart"), "source_line": c.get("source_line", ""),
        })
    ids = {s["id"] for s in stories}
    doc = spec.get("doc") or {}
    docs = ({"story": doc["story"], "timeline": doc.get("timeline"), "clippings": doc.get("clippings")}
            if doc.get("story") in ids else None)
    return {
        "show": "Isobar.News", "feature": {**f, "label": label}, "title_lead": f.get("yt_title"), "title_tags": spec.get("title_tags"),
        "cold_open": (spec.get("cold_open") or "").strip() or None, "doc": docs, "date": label,
        "strapline": f.get("strapline"), "source": "feature",
        "intro": {"narration": spec["intro"].strip()}, "radar_bumper": "", "outro": {"narration": spec["outro"].strip()},
        "stories": stories, "all_outlets": spec.get("sources", []),
        "credit": "Researched from public reporting; sources in the description",
    }


def main():
    ap = argparse.ArgumentParser(); ap.add_argument("folder"); a = ap.parse_args()
    d = Path(a.folder)
    s = build(load(d / "editorial.json"))
    save(d / "script.json", s)
    texts = [s["cold_open"] or "", s["intro"]["narration"], s["outro"]["narration"]] + [x["narration"] for x in s["stories"]]
    if s["doc"]:
        texts += [x["narration"] for x in (s["doc"].get("timeline"), s["doc"].get("clippings")) if x]
    n = sum(len(t.split()) for t in texts)
    print(f"feature: {len(s['stories'])} chapters, {n} words (~{n / 136:.1f} min of speech)")


if __name__ == "__main__":
    main()
