"""Build a compressed XMLTV EPG file (epg.xml.gz) tailored to channels.json."""

from __future__ import annotations

import argparse
import copy
import gzip
import json
import lzma
import re
import sys
import time
import urllib.request
import xml.etree.ElementTree as ET
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timedelta, timezone
from pathlib import Path

SOURCES: list[tuple[str, str]] = [
    ("IT_open", "https://www.open-epg.com/files/italy.xml.gz"),
    ("IT_epgs", "https://epgshare01.online/epgshare01/epg_ripper_IT1.xml.gz"),
    ("IT_tvit", "https://tvit.leicaflorianrobert.dev/epg/list.xml"),
    ("IT_pluto", "https://i.mjh.nz/PlutoTV/it.xml.gz"),
    ("IT_samsung", "https://i.mjh.nz/SamsungTVPlus/it.xml.gz"),
    ("CH_open", "https://www.open-epg.com/files/switzerland.xml.gz"),
    ("CH_epgs", "https://epgshare01.online/epgshare01/epg_ripper_CH1.xml.gz"),
    ("DE_open", "https://www.open-epg.com/files/germany.xml.gz"),
    ("DE_epgs", "https://epgshare01.online/epgshare01/epg_ripper_DE1.xml.gz"),
    ("AT_open", "https://www.open-epg.com/files/austria.xml.gz"),
    ("AT_epgs", "https://epgshare01.online/epgshare01/epg_ripper_AT1.xml.gz"),
    ("FR_open", "https://www.open-epg.com/files/france.xml.gz"),
    ("FR_epgs", "https://epgshare01.online/epgshare01/epg_ripper_FR1.xml.gz"),
    ("ES_open", "https://www.open-epg.com/files/spain.xml.gz"),
    ("ES_epgs", "https://epgshare01.online/epgshare01/epg_ripper_ES1.xml.gz"),
    ("UK_open", "https://www.open-epg.com/files/unitedkingdom.xml.gz"),
    ("UK_epgs", "https://epgshare01.online/epgshare01/epg_ripper_UK1.xml.gz"),
    ("PL_adult", "https://epgshare01.online/epgshare01/epg_ripper_PL1.xml.gz"),
    ("BE_adult", "https://epgshare01.online/epgshare01/epg_ripper_BE2.xml.gz"),
    ("RAKUTEN", "https://epgshare01.online/epgshare01/epg_ripper_RAKUTEN1.xml.gz"),
    ("BEIN", "https://epgshare01.online/epgshare01/epg_ripper_BEIN1.xml.gz"),
    ("USSPORTS", "https://epgshare01.online/epgshare01/epg_ripper_US_SPORTS1.xml.gz"),
]

REGION_SOURCE_PRIORITY: dict[str, list[str]] = {
    "IT": ["IT_open", "IT_epgs", "IT_tvit", "IT_pluto", "IT_samsung", "RAKUTEN", "CH_open", "CH_epgs"],
    "CH": ["CH_open", "CH_epgs", "IT_open", "IT_epgs", "DE_open", "FR_open"],
    "DE": ["DE_open", "DE_epgs", "AT_open", "CH_open"],
    "AT": ["AT_open", "AT_epgs", "DE_open", "DE_epgs"],
    "FR": ["FR_open", "FR_epgs", "CH_open", "CH_epgs"],
    "ES": ["ES_open", "ES_epgs"],
    "GB": ["UK_open", "UK_epgs"],
    "XXX": ["PL_adult", "BE_adult", "DE_epgs", "ES_epgs"],
    "WORLD": ["BEIN", "USSPORTS", "UK_open", "DE_open", "IT_open", "FR_open", "ES_open", "RAKUTEN"],
}

XMLTV_TS_RE = re.compile(r"^(\d{14})(?:\s*([+\-]\d{4}))?$")
TIMESHIFT_RE = re.compile(r"(?:plus|\+)\s*([1-4])\b", re.I)
COUNTRY_PREFIX_RE = re.compile(r"^(de|fr|es|uk|gb|at|ch|it|swiss|xxx|xxm|adulti|vip|mgsky)\s*[\.:•\-\|\*]+\s*", re.I)
COUNTRY_SPACE_RE = re.compile(r"^(de|fr|es|uk|gb|at|ch|it|swiss)\s+(?=[a-z0-9])", re.I)
TLD_RE = re.compile(r"\.(it|de|ch|at|fr|es|uk|pl|be|cz|nl|ro|us2|plex|al|hr|rs|gr)\b", re.I)
NOISE_WORDS_RE = re.compile(
    r"\b(full\s*hd|ultra\s*hd|fhd|uhd|hd|sd|lq|4k|8k|raw|hevc|h265|h\.265|"
    r"5\.1|2\.0|script\s*8mb|vip|backup|bak|sat|dvs|hermes|stellina|stel|skynet\+?|"
    r"kali|kaly|quality|power|magenta|wow|tv|channel|italia|europe)\b",
    re.I,
)
IT_NUMBERED_DAZN_RE = re.compile(
    r"(?:^(?:it\|\s*)?(?:zona\s*(?:dazn|goal)?\s*(?:serie\s*[ab])|dazn\s*(?:sport\s*serie\s*[ab]|it\|\s*event|events?|multisport|serie\s*[ab])|serie\s*[ab])|"
    r"^(?:\[dazn\]|\[kali\]|\[dvs\]|\[stel\])\s*(?:dazn[-\s]*(?:script[-\s]*)?serie[-\s]*[ab]|events?)|"
    r"^dazn)\s*[-_\s]*0*(\d{1,2})\b",
    re.I,
)


def extract_timeshift(text: str) -> tuple[str, int]:
    """Return (base_text, shift_hours) for +1..+4 timeshift channels."""
    if not text or "+24" in text or "plus24" in text.lower():
        return text, 0
    m = TIMESHIFT_RE.search(text)
    if not m:
        return text, 0
    shift = int(m.group(1))
    base = (text[: m.start()] + " " + text[m.end() :]).strip()
    return base, shift


def clean_display_name(name: str) -> str:
    """Strip common IPTV prefix/quality tags to produce a clean fallback display-name."""
    s = name.strip()
    s = s.replace("ˢᴬᵀ", " ")
    s = re.sub(r"^\?\s*onexxxplay\s+", "", s, flags=re.I)
    s = re.sub(r"\s*\?\?$", "", s)
    s = re.sub(r"^\|pornbox\|\s*", "", s, flags=re.I)
    for _ in range(2):
        s = COUNTRY_PREFIX_RE.sub("", s)
        s = COUNTRY_SPACE_RE.sub("", s)
    s = re.sub(r"^[•\-\|\*:\s]+", "", s)
    s = re.sub(r"[《\(][^》\)]*[》\)]", " ", s)
    s = re.sub(r"\[[^\]]*\]", " ", s)
    s = re.sub(
        r"\b(full\s*hd|ultra\s*hd|fhd|uhd|hd|sd|lq|4k|8k|raw|hevc|h265|h\.265|"
        r"5\.1|2\.0|script\s*8mb|vip|backup|bak|sat|dvs|hermes|stellina|stel|skynet\+?|"
        r"kali|kaly|quality|power|magenta|wow)\b",
        " ",
        s,
        flags=re.I,
    )
    return re.sub(r"\s+", " ", s).strip()


def normalize_key(text: str, region: str = "") -> str:
    """Normalize a channel name or ID into a canonical lookup key."""
    if not text:
        return ""
    s = text.lower().strip().replace("ˢᵃᵗ", " ").replace("ˢᴬᵀ", " ")
    s = re.sub(r"^\?\s*onexxxplay\s+", "", s)
    s = re.sub(r"\s*\?\?$", "", s)
    s = re.sub(r"^\|pornbox\|\s*", "", s)
    for _ in range(2):
        s = COUNTRY_PREFIX_RE.sub("", s)
        s = COUNTRY_SPACE_RE.sub("", s)
    if region == "FR":
        s = re.sub(r"^dazn\s+(?=(canal\+|prime\s*video))", "", s)
    if region == "ES":
        s = re.sub(r"\bm\+", "movistar ", s)
    s = re.sub(r"^[•\-\|\*:\s]+", "", s)
    s = re.sub(r"^(pluto\s*tv|rakuten\s*tv|discovery|mediaset|vip)\s+", "", s)
    s = re.sub(r"\s*-\s*rakuten\s*tv$", "", s)
    s = re.sub(r"[《\(][^》\)]*[》\)]", " ", s)
    s = re.sub(r"\[[^\]]*\]", " ", s)
    s = TLD_RE.sub("", s)
    s = NOISE_WORDS_RE.sub(" ", s)
    s = s.replace("+", " plus ")
    return re.sub(r"[^a-z0-9]+", "", s)


def alnum_key(text: str) -> str:
    """Simple alphanumeric fallback key without stripping words like 'tv' or 'channel'."""
    if not text:
        return ""
    s = TLD_RE.sub("", text.lower())
    return re.sub(r"[^a-z0-9]+", "", s)


def fetch_xml_source(tag: str, url: str, cache_dir: Path | None) -> tuple[str, ET.Element | None]:
    """Download (or load cached) XML/XML.GZ feed and parse ElementTree root."""
    cache_path = (cache_dir / f"{tag}.xml") if cache_dir else None
    if cache_path and cache_path.exists():
        return tag, ET.fromstring(cache_path.read_bytes())

    last_err: Exception | None = None
    for attempt in range(2):
        try:
            req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0 (iptv-epg-builder)"})
            raw = urllib.request.urlopen(req, timeout=45).read()
            if raw[:2] == b"\x1f\x8b":
                raw = gzip.decompress(raw)
            if cache_path:
                cache_path.parent.mkdir(parents=True, exist_ok=True)
                cache_path.write_bytes(raw)
            return tag, ET.fromstring(raw)
        except Exception as exc:
            last_err = exc
            if attempt == 0:
                time.sleep(2)
    print(f"[WARN] Failed {tag} ({url}): {last_err}", file=sys.stderr)
    return tag, None


def parse_xmltv_ts(ts_str: str) -> datetime | None:
    """Parse XMLTV timestamp into an aware UTC datetime for window filtering."""
    m = XMLTV_TS_RE.match((ts_str or "").strip())
    if not m:
        return None
    dt = datetime.strptime(m.group(1), "%Y%m%d%H%M%S")
    tz_raw = m.group(2) or "+0000"
    sign = 1 if tz_raw[0] == "+" else -1
    tz = timezone(sign * timedelta(hours=int(tz_raw[1:3]), minutes=int(tz_raw[3:5])))
    return dt.replace(tzinfo=tz).astimezone(timezone.utc)


def shift_xmltv_ts(ts_str: str, shift_hours: int) -> str:
    """Shift an XMLTV timestamp string by shift_hours while preserving its timezone suffix."""
    if shift_hours == 0:
        return ts_str
    m = XMLTV_TS_RE.match((ts_str or "").strip())
    if not m:
        return ts_str
    dt = datetime.strptime(m.group(1), "%Y%m%d%H%M%S") + timedelta(hours=shift_hours)
    tz_part = f" {m.group(2)}" if m.group(2) else ""
    return dt.strftime("%Y%m%d%H%M%S") + tz_part


def build_source_indexes(
    roots: dict[str, ET.Element],
    window_start: datetime,
    window_end: datetime,
) -> tuple[dict[str, dict], dict[tuple[str, str], list[ET.Element]]]:
    """Index active channels and windowed programmes across all loaded XMLTV feeds."""
    indexes: dict[str, dict] = {}
    programmes_by_src: dict[tuple[str, str], list[ET.Element]] = defaultdict(list)

    for tag, root in roots.items():
        seen_progs: dict[str, set[tuple[str, str, str]]] = defaultdict(set)
        for prog in root.findall("programme"):
            cid = prog.attrib.get("channel", "")
            if not cid:
                continue
            start_dt = parse_xmltv_ts(prog.attrib.get("start", ""))
            stop_dt = parse_xmltv_ts(prog.attrib.get("stop", "")) or start_dt
            if start_dt is None:
                continue
            if stop_dt < window_start or start_dt > window_end:
                continue
            title_el = prog.find("title")
            title_txt = (title_el.text or "").strip() if title_el is not None else ""
            dedup = (prog.attrib.get("start", ""), prog.attrib.get("stop", ""), title_txt)
            if dedup in seen_progs[cid]:
                continue
            seen_progs[cid].add(dedup)
            programmes_by_src[(tag, cid)].append(prog)

        exact: dict[str, str] = {}
        norm_map: dict[str, list[str]] = defaultdict(list)
        alnum_map: dict[str, list[str]] = defaultdict(list)
        chan_elems: dict[str, ET.Element] = {}
        region_hint = tag.split("_")[0]

        for ch_el in root.findall("channel"):
            cid = ch_el.attrib.get("id", "")
            if not cid or (tag, cid) not in programmes_by_src:
                continue
            chan_elems[cid] = ch_el
            exact[cid] = cid
            exact[cid.lower()] = cid
            dns = [d.text.strip() for d in ch_el.findall("display-name") if d.text and d.text.strip()]
            for key in [cid] + dns:
                nk = normalize_key(key, region_hint)
                if nk and cid not in norm_map[nk]:
                    norm_map[nk].append(cid)
                ak = alnum_key(key)
                if ak and cid not in alnum_map[ak]:
                    alnum_map[ak].append(cid)

        indexes[tag] = {
            "exact": exact,
            "norm": norm_map,
            "alnum": alnum_map,
            "channels": chan_elems,
        }
        print(f"[INFO] {tag:10}: {len(chan_elems):4} active channels")

    return indexes, programmes_by_src


def resolve_channel(
    ch: dict[str, str],
    aliases: dict[str, list[str]],
    indexes: dict[str, dict],
) -> tuple[str, str, int] | None:
    """Resolve a channels.json entry to (source_tag, source_channel_id, shift_hours)."""
    reg = ch["region"]
    eid = ch.get("epg_id", "").strip()
    name = ch["name"].strip()

    base_eid, sh_eid = extract_timeshift(eid)
    base_name, sh_name = extract_timeshift(name)
    shift = sh_eid or sh_name

    # Special rule for regional Rai 3 TGR channels
    if reg == "IT" and name.lower().startswith("rai 3 tgr"):
        for tag in REGION_SOURCE_PRIORITY["IT"]:
            if tag in indexes and "Rai3.it" in indexes[tag]["exact"]:
                return tag, indexes[tag]["exact"]["Rai3.it"], shift

    # Prevent wrong provider epg_id on Amazon Prime Video SD from matching Sky Documentaries
    if reg == "IT" and "prime" in name.lower() and "documentaries" in eid.lower():
        eid = ""
        base_eid = ""

    priority_tags = REGION_SOURCE_PRIORITY.get(reg, [])

    # 1. Exact ID match
    for tag in priority_tags:
        if tag not in indexes:
            continue
        exact = indexes[tag]["exact"]
        for cand in (eid, base_eid):
            if cand and cand.lower() in exact:
                return tag, exact[cand.lower()], shift

    # 2. Explicit alias lookup
    alias_cands: list[str] = []
    for raw_cand in (eid, base_eid, name, base_name):
        nk = normalize_key(raw_cand, reg)
        if nk in aliases:
            for target_id in aliases[nk]:
                if target_id not in alias_cands:
                    alias_cands.append(target_id)
    if alias_cands:
        for tag in priority_tags:
            if tag not in indexes:
                continue
            exact = indexes[tag]["exact"]
            for target_id in alias_cands:
                if target_id.lower() in exact:
                    return tag, exact[target_id.lower()], shift

    # 2.5 Numbered Italian DAZN / Serie A / Serie B / Events feeds -> DAZN1.it .. DAZN100.it
    if reg == "IT":
        m_dazn = IT_NUMBERED_DAZN_RE.match(base_name)
        if m_dazn:
            num = int(m_dazn.group(1))
            if 1 <= num <= 100:
                dazn_cid = f"dazn{num}.it"
                for tag in REGION_SOURCE_PRIORITY["IT"]:
                    if tag in indexes and dazn_cid in indexes[tag]["exact"]:
                        return tag, indexes[tag]["exact"][dazn_cid], shift

    # 3. Alnum / normalized name & ID match
    for tag in priority_tags:
        if tag not in indexes:
            continue
        amap = indexes[tag]["alnum"]
        nmap = indexes[tag]["norm"]
        for cand in (eid, base_eid, name, base_name):
            ak = alnum_key(cand)
            if ak and ak in amap:
                return tag, amap[ak][0], shift
        for cand in (eid, base_eid, name, base_name):
            nk = normalize_key(cand, reg)
            if nk and nk in nmap:
                return tag, nmap[nk][0], shift

    return None


def clone_channel_elem(
    target_id: str,
    src_elem: ET.Element,
    extra_names: set[str],
) -> ET.Element:
    """Create a <channel> element with source metadata plus matched playlist display-names."""
    out_ch = ET.Element("channel", {"id": target_id})
    seen_names: set[str] = set()
    for dn in src_elem.findall("display-name"):
        if dn.text and dn.text.strip() and dn.text.strip() not in seen_names:
            seen_names.add(dn.text.strip())
            el = ET.SubElement(out_ch, "display-name")
            el.text = dn.text.strip()
    for nm in sorted(extra_names):
        if nm and nm not in seen_names:
            seen_names.add(nm)
            el = ET.SubElement(out_ch, "display-name")
            el.text = nm
    for icon in src_elem.findall("icon"):
        if icon.attrib:
            ET.SubElement(out_ch, "icon", dict(icon.attrib))
    return out_ch


def clone_programme_elem(
    src_prog: ET.Element,
    target_channel_id: str,
    shift_hours: int,
) -> ET.Element:
    """Clone a <programme> element for target_channel_id with optional timeshift."""
    new_prog = copy.deepcopy(src_prog)
    new_prog.attrib["channel"] = target_channel_id
    if shift_hours:
        if "start" in new_prog.attrib:
            new_prog.attrib["start"] = shift_xmltv_ts(new_prog.attrib["start"], shift_hours)
        if "stop" in new_prog.attrib:
            new_prog.attrib["stop"] = shift_xmltv_ts(new_prog.attrib["stop"], shift_hours)
    return new_prog


def clone_kodi_programme_elem(
    src_prog: ET.Element,
    target_channel_id: str,
    shift_hours: int,
) -> ET.Element | None:
    """Create a lightweight Kodi-friendly <programme> with only <title> and <desc>."""
    start = src_prog.attrib.get("start", "").strip()
    stop = src_prog.attrib.get("stop", "").strip()
    if not start or not stop:
        return None
    title_el = src_prog.find("title")
    title_txt = (title_el.text or "").strip() if title_el is not None else ""
    if not title_txt:
        return None
    if shift_hours:
        start = shift_xmltv_ts(start, shift_hours)
        stop = shift_xmltv_ts(stop, shift_hours)
    new_prog = ET.Element("programme", {"start": start, "stop": stop, "channel": target_channel_id})
    out_title = ET.SubElement(new_prog, "title")
    if title_el is not None and title_el.attrib.get("lang"):
        out_title.attrib["lang"] = title_el.attrib["lang"]
    out_title.text = title_txt
    desc_el = src_prog.find("desc")
    desc_txt = (desc_el.text or "").strip() if desc_el is not None else ""
    if desc_txt:
        out_desc = ET.SubElement(new_prog, "desc")
        if desc_el is not None and desc_el.attrib.get("lang"):
            out_desc.attrib["lang"] = desc_el.attrib["lang"]
        out_desc.text = desc_txt
    return new_prog


def write_kodi_epg(
    channel_jobs: list[tuple[str, str, str, int, set[str]]],
    primary_keys: set[tuple[str, str, str, int]],
    key_regions: dict[tuple[str, str, int], set[str]],
    key_clean_names: dict[tuple[str, str, int], set[str]],
    key_empty_eid_names: dict[tuple[str, str, int], set[str]],
    indexes: dict[str, dict],
    programmes_by_src: dict[tuple[str, str], list[ET.Element]],
    now_utc: datetime,
    kodi_gz_path: Path | None,
    kodi_xz_path: Path | None,
    kodi_days_ahead: int,
    kodi_hours_back: int,
) -> None:
    """Write lightweight Kodi-optimized XMLTV files (epg-kodi.gz and epg-kodi.xz)."""
    if not kodi_gz_path and not kodi_xz_path:
        return

    kodi_start = now_utc - timedelta(hours=kodi_hours_back)
    kodi_end = now_utc + timedelta(days=kodi_days_ahead)

    tv = ET.Element(
        "tv",
        {
            "generator-info-name": "iptv-epg-builder-kodi",
            "date": now_utc.strftime("%Y%m%d%H%M%S +0000"),
        },
    )
    tv.text = "\n"

    seen_ids_ci: set[str] = set()
    seen_dns_ci: set[str] = set()
    kodi_jobs: list[tuple[str, str, str, int]] = []
    total_dns = 0

    for target_id, src_tag, src_id, shift, raw_names in channel_jobs:
        cid_low = target_id.lower()
        if cid_low in seen_ids_ci:
            continue
        seen_ids_ci.add(cid_low)

        is_primary = (target_id, src_tag, src_id, shift) in primary_keys
        key = (src_tag, src_id, shift)
        regs = key_regions.get(key, set())

        out_ch = ET.Element("channel", {"id": target_id})
        ch_dns: list[str] = []

        if is_primary:
            cands: list[str] = []
            # Clean canonical names first (e.g. "Rai 1", "Canale 5", "Sky TG 24")
            for nm in sorted(key_clean_names.get(key, set())):
                cands.append(nm)
                # Also add compact variant for names like "Sky TG 24" -> "Sky TG24"
                if "tg 24" in nm.lower():
                    cands.append(re.sub(r"(?i)tg\s+24", "TG24", nm))
            # Source display-names without TLD suffixes (skip "Rai 1.it", "Canale 5.it")
            src_el = indexes[src_tag]["channels"][src_id]
            for dn in src_el.findall("display-name"):
                txt = (dn.text or "").strip()
                if txt and not TLD_RE.search(txt):
                    cands.append(txt)
            # For Italian channels, include standard quality variants actually present in playlist
            if "IT" in regs:
                for nm in sorted(raw_names):
                    if re.search(r"(?i)\b(hd|fhd|full\s*hd|sd|4k|uhd)\b", nm) and not re.search(
                        r"(?i)\b(script|stellina|kali|dvs|hermes|quality|raw|hevc|h265|backup|bak|sat|vip)\b", nm
                    ):
                        cands.append(nm)
            # Include exact names of streams that have no epg_id so Kodi can match them by name
            for nm in sorted(key_empty_eid_names.get(key, set())):
                cands.append(nm)

            for nm in cands:
                nm_clean = nm.strip()
                if not nm_clean:
                    continue
                low = nm_clean.lower()
                if low in seen_dns_ci:
                    continue
                seen_dns_ci.add(low)
                ch_dns.append(nm_clean)
        else:
            # Alias channel: single display-name matching its own ID (epg-guide.com style)
            ch_dns.append(target_id)
            seen_dns_ci.add(target_id.lower())

        if not ch_dns:
            fallback = TLD_RE.sub("", target_id).strip() or target_id
            ch_dns.append(fallback)

        for nm in ch_dns:
            el = ET.SubElement(out_ch, "display-name")
            el.text = nm
            total_dns += 1

        out_ch.tail = "\n"
        tv.append(out_ch)
        kodi_jobs.append((target_id, src_tag, src_id, shift))

    prog_count = 0
    for target_id, src_tag, src_id, shift in kodi_jobs:
        for src_prog in programmes_by_src[(src_tag, src_id)]:
            st_dt = parse_xmltv_ts(src_prog.attrib.get("start", ""))
            sp_dt = parse_xmltv_ts(src_prog.attrib.get("stop", "")) or st_dt
            if st_dt is None:
                continue
            if shift:
                st_dt = st_dt + timedelta(hours=shift)
                sp_dt = sp_dt + timedelta(hours=shift)
            if sp_dt < kodi_start or st_dt > kodi_end:
                continue
            kp = clone_kodi_programme_elem(src_prog, target_id, shift)
            if kp is not None:
                kp.tail = "\n"
                tv.append(kp)
                prog_count += 1

    print(
        f"\n[Kodi] Generated {len(kodi_jobs)} channels, {total_dns} display-names, "
        f"and {prog_count} lightweight programmes."
    )
    if len(kodi_jobs) < 100 or prog_count < 1000:
        raise RuntimeError(
            f"Kodi sanity check failed: only {len(kodi_jobs)} channels / {prog_count} programmes."
        )

    xml_bytes = b'<?xml version="1.0" encoding="utf-8"?>\n' + ET.tostring(tv, encoding="utf-8")

    if kodi_gz_path:
        tmp_gz = kodi_gz_path.with_suffix(".gz.tmp")
        with tmp_gz.open("wb") as raw_fh:
            with gzip.GzipFile(filename="", mode="wb", fileobj=raw_fh, mtime=0, compresslevel=9) as gz:
                gz.write(xml_bytes)
        tmp_gz.replace(kodi_gz_path)
        print(
            f"[Kodi] Wrote {kodi_gz_path} ({kodi_gz_path.stat().st_size / 1048576:.2f} MB gz / "
            f"{len(xml_bytes) / 1048576:.2f} MB xml)"
        )

    if kodi_xz_path:
        tmp_xz = kodi_xz_path.with_suffix(".xz.tmp")
        with lzma.open(tmp_xz, "wb", format=lzma.FORMAT_XZ, preset=6) as xz:
            xz.write(xml_bytes)
        tmp_xz.replace(kodi_xz_path)
        print(f"[Kodi] Wrote {kodi_xz_path} ({kodi_xz_path.stat().st_size / 1048576:.2f} MB xz)")


def build_epg(
    channels_path: Path,
    aliases_path: Path,
    output_path: Path,
    cache_dir: Path | None,
    days_ahead: int,
    hours_back: int,
    kodi_gz_path: Path | None = None,
    kodi_xz_path: Path | None = None,
    kodi_days_ahead: int = 3,
    kodi_hours_back: int = 6,
) -> None:
    """Fetch sources, resolve channels, and write compressed epg.xml.gz."""
    channels = json.loads(channels_path.read_text(encoding="utf-8"))
    aliases_raw = json.loads(aliases_path.read_text(encoding="utf-8")).get("aliases", {})
    aliases = {k.lower(): v for k, v in aliases_raw.items()}

    roots: dict[str, ET.Element] = {}
    with ThreadPoolExecutor(max_workers=6) as pool:
        futures = [pool.submit(fetch_xml_source, tag, url, cache_dir) for tag, url in SOURCES]
        for fut in as_completed(futures):
            tag, root = fut.result()
            if root is not None:
                roots[tag] = root

    if not roots:
        raise RuntimeError("No EPG XMLTV sources could be fetched.")

    now_utc = datetime.now(timezone.utc)
    window_start = now_utc - timedelta(hours=hours_back)
    window_end = now_utc + timedelta(days=days_ahead)
    indexes, programmes_by_src = build_source_indexes(roots, window_start, window_end)

    # Group matched playlist streams by (source_tag, source_id, shift_hours)
    # and collect both display-names and distinct non-empty epg_ids.
    grouped_names: dict[tuple[str, str, int], set[str]] = defaultdict(set)
    alias_eids: dict[tuple[str, str, int], set[str]] = defaultdict(set)
    key_regions: dict[tuple[str, str, int], set[str]] = defaultdict(set)
    key_clean_names: dict[tuple[str, str, int], set[str]] = defaultdict(set)
    key_empty_eid_names: dict[tuple[str, str, int], set[str]] = defaultdict(set)
    stats_total: dict[str, int] = defaultdict(int)
    stats_hit: dict[str, int] = defaultdict(int)

    for ch in channels:
        reg = ch["region"]
        stats_total[reg] += 1
        res = resolve_channel(ch, aliases, indexes)
        if not res:
            continue
        stats_hit[reg] += 1
        src_tag, src_id, shift = res
        key = (src_tag, src_id, shift)
        key_regions[key].add(reg)
        raw_name = ch["name"].strip()
        grouped_names[key].add(raw_name)
        cleaned = clean_display_name(raw_name)
        if cleaned:
            grouped_names[key].add(cleaned)
            key_clean_names[key].add(cleaned)
        eid = (ch.get("epg_id") or "").strip()
        if eid:
            alias_eids[key].add(eid)
        else:
            key_empty_eid_names[key].add(raw_name)

    print("\n=== Channel Match Summary ===")
    for reg in sorted(stats_total):
        tot = stats_total[reg]
        hit = stats_hit[reg]
        print(f"  {reg:6}: {hit:4}/{tot:4} ({100.0 * hit / tot:5.1f}%)")

    # Assemble XMLTV tree: all <channel> elements first, then all <programme> elements.
    tv = ET.Element(
        "tv",
        {
            "generator-info-name": "iptv-epg-builder",
            "date": now_utc.strftime("%Y%m%d%H%M%S +0000"),
        },
    )

    emitted_ids: set[str] = set()
    primary_keys: set[tuple[str, str, str, int]] = set()
    channel_jobs: list[tuple[str, str, str, int, set[str]]] = []

    for key, names in sorted(grouped_names.items()):
        src_tag, src_id, shift = key
        eids = sorted(alias_eids.get(key, set()))
        if shift == 0:
            primary_id = src_id
        elif eids:
            primary_id = eids[0]
        else:
            primary_id = f"{src_id}_+{shift}h"
        if primary_id in emitted_ids:
            primary_id = f"{src_tag}.{primary_id}"
        emitted_ids.add(primary_id)
        primary_keys.add((primary_id, src_tag, src_id, shift))
        channel_jobs.append((primary_id, src_tag, src_id, shift, names))

        # Emit dedicated alias channel IDs for non-empty epg_ids that differ from primary_id
        for eid in eids:
            if eid in emitted_ids:
                continue
            emitted_ids.add(eid)
            channel_jobs.append((eid, src_tag, src_id, shift, names))

    for target_id, src_tag, src_id, _shift, names in channel_jobs:
        src_el = indexes[src_tag]["channels"][src_id]
        tv.append(clone_channel_elem(target_id, src_el, names))

    prog_count = 0
    for target_id, src_tag, src_id, shift, _names in channel_jobs:
        for src_prog in programmes_by_src[(src_tag, src_id)]:
            tv.append(clone_programme_elem(src_prog, target_id, shift))
            prog_count += 1

    print(f"\nGenerated {len(channel_jobs)} XMLTV channels and {prog_count} programmes.")
    if len(channel_jobs) < 100 or prog_count < 1000:
        raise RuntimeError(
            f"Sanity check failed: only {len(channel_jobs)} channels / {prog_count} programmes."
        )

    xml_bytes = b'<?xml version="1.0" encoding="UTF-8"?>\n' + ET.tostring(tv, encoding="utf-8")
    tmp_path = output_path.with_suffix(".gz.tmp")
    with tmp_path.open("wb") as raw_fh:
        with gzip.GzipFile(filename="epg.xml", mode="wb", fileobj=raw_fh, mtime=0) as gz:
            gz.write(xml_bytes)
    tmp_path.replace(output_path)
    print(f"Wrote {output_path} ({output_path.stat().st_size / 1048576:.2f} MB)")

    write_kodi_epg(
        channel_jobs=channel_jobs,
        primary_keys=primary_keys,
        key_regions=key_regions,
        key_clean_names=key_clean_names,
        key_empty_eid_names=key_empty_eid_names,
        indexes=indexes,
        programmes_by_src=programmes_by_src,
        now_utc=now_utc,
        kodi_gz_path=kodi_gz_path,
        kodi_xz_path=kodi_xz_path,
        kodi_days_ahead=kodi_days_ahead,
        kodi_hours_back=kodi_hours_back,
    )


def main() -> None:
    parser = argparse.ArgumentParser(description="Build tailored epg.xml.gz from XMLTV feeds.")
    base_dir = Path(__file__).resolve().parent
    parser.add_argument("--channels", type=Path, default=base_dir / "channels.json")
    parser.add_argument("--aliases", type=Path, default=base_dir / "aliases.json")
    parser.add_argument("--output", type=Path, default=base_dir / "epg.xml.gz")
    parser.add_argument("--kodi-gz", type=Path, default=base_dir / "epg-kodi.gz")
    parser.add_argument("--kodi-xz", type=Path, default=base_dir / "epg-kodi.xz")
    parser.add_argument("--no-kodi", action="store_true")
    parser.add_argument("--cache-dir", type=Path, default=None)
    parser.add_argument("--days-ahead", type=int, default=4)
    parser.add_argument("--hours-back", type=int, default=12)
    parser.add_argument("--kodi-days-ahead", type=int, default=3)
    parser.add_argument("--kodi-hours-back", type=int, default=6)
    args = parser.parse_args()

    build_epg(
        channels_path=args.channels,
        aliases_path=args.aliases,
        output_path=args.output,
        cache_dir=args.cache_dir,
        days_ahead=args.days_ahead,
        hours_back=args.hours_back,
        kodi_gz_path=None if args.no_kodi else args.kodi_gz,
        kodi_xz_path=None if args.no_kodi else args.kodi_xz,
        kodi_days_ahead=args.kodi_days_ahead,
        kodi_hours_back=args.kodi_hours_back,
    )


if __name__ == "__main__":
    main()
