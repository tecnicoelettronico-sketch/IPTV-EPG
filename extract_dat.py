"""Extract sanitized channel metadata from an Xtream .dat export into channels.json."""

from __future__ import annotations

import base64
import json
import re
import sys
import zlib
from pathlib import Path

REGION_RULES = [
    ("IT", "🇮🇹"),
    ("CH", "🇨🇭"),
    ("DE", "🇩🇪"),
    ("AT", "🇦🇹"),
    ("FR", "🇫🇷"),
    ("ES", "🇪🇸"),
    ("GB", "🇬🇧"),
    ("XXX", "🔞"),
    ("WORLD", "🌍"),
]

# Skip pure 24/7 loop/event-only categories inside WORLD/IT that have no linear TV guide,
# while keeping all linear sports, Pluto TV, Rakuten TV, Cinema, Adult, etc.
SKIP_WORLD_SUBSTRINGS = (
    "PAESI ARABI",
    "EX JUGOSLAVIA",
    "AFRICA",
    "AMERICA LATINA",
    "CARAIBI",
    "PAESI BALTICI",
    "Kurdish",
    "SCANDINAVIA",
)

HEADER_RE = re.compile(r"^[\-\•=\*\s]+.*[\-\•=\*\s]+$")


def decode_dat(dat_path: Path) -> dict:
    raw = dat_path.read_bytes()
    layer1 = zlib.decompress(raw, -15)
    b64_start = 3 if layer1[:3] not in (b"",) and chr(layer1[3:4][0]).isalnum() else 0
    # Find valid base64 boundary cleanly
    for off in range(8):
        candidate = layer1[off:]
        if len(candidate) % 4 == 0:
            try:
                layer2 = base64.b64decode(candidate, validate=True)
                break
            except Exception:
                continue
    else:
        raise ValueError("Unable to locate base64 payload inside decompressed .dat")

    layer3 = zlib.decompress(layer2, -15)
    raw_json_str = base64.b64decode(layer3).decode("utf-8")
    inner = json.loads(raw_json_str)
    if isinstance(inner, str):
        inner = json.loads(inner)
    return inner


def detect_region(cat_name: str) -> str | None:
    for region, prefix in REGION_RULES:
        if cat_name.startswith(prefix):
            if region == "WORLD" and any(s in cat_name for s in SKIP_WORLD_SUBSTRINGS):
                return None
            return region
    return None


def main() -> None:
    dat_file = Path(sys.argv[1]) if len(sys.argv) > 1 else Path(r"C:\Users\tecni\Desktop\26757b.dat")
    out_file = Path(sys.argv[2]) if len(sys.argv) > 2 else Path(__file__).with_name("channels.json")

    obj = decode_dat(dat_file)
    cats = {c["category_id"]: c["category_name"] for c in json.loads(obj["LiveCatJson"])}
    streams = json.loads(obj["LiveStreamJson"])

    seen: set[tuple[str, str, str]] = set()
    entries: list[dict[str, str]] = []
    counts: dict[str, int] = {}

    for s in streams:
        cat_name = cats.get(s.get("category_id"), "")
        region = detect_region(cat_name)
        if not region:
            continue

        name = (s.get("name") or "").strip()
        if not name or HEADER_RE.match(name) or name.startswith("---"):
            continue

        eid = (s.get("epg_channel_id") or "").strip()
        # Keep only sanitized channel metadata (no URLs, no stream IDs, no credentials)
        dedup_key = (region, name, eid)
        if dedup_key in seen:
            continue
        seen.add(dedup_key)

        entries.append(
            {
                "region": region,
                "category": cat_name,
                "name": name,
                "epg_id": eid,
            }
        )
        counts[region] = counts.get(region, 0) + 1

    out_file.write_text(json.dumps(entries, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"Wrote {len(entries)} sanitized channels to {out_file}")
    for reg, cnt in sorted(counts.items()):
        print(f"  {reg:6}: {cnt}")


if __name__ == "__main__":
    main()
