"""JMRI DecoderPro roster reader (Section 6) - strictly read-only.

Supported sources
  Option A  Local JMRI XML: a folder, a roster.xml index, or a single locomotive .xml file.
  Option B  JMRI web server JSON (http://host:12080/json/roster) - read-only HTTP GET.
  Option C  Portable exports: a JMRI .roster/.zip export archive, a copied roster folder, an exported
            .xml/.json, or a .csv file.

STATUS: written from the documented JMRI file layout and tested against SYNTHETIC samples only.
Verify against a real roster.xml + locomotive files before relying on it (see README).
The parser is deliberately tolerant: it searches for the elements it needs anywhere in the tree.
"""
import csv
import hashlib
import json
import os
import re
import shutil
import tempfile
import urllib.request
import xml.etree.ElementTree as ET
import zipfile
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Dict, List, Optional


@dataclass
class RosterEntry:
    id: str
    address: int = 0
    road_name: str = ""
    road_number: str = ""
    mfg: str = ""
    model: str = ""
    decoder_family: str = ""
    decoder_model: str = ""
    long_address: Optional[bool] = None
    comment: str = ""
    file_name: str = ""
    image_path: str = ""                    # Resolved absolute path to an existing image file, or ""
    cvs: Dict[int, int] = field(default_factory=dict)
    function_labels: Dict[int, str] = field(default_factory=dict)
    source: str = "xml"

    @property
    def display_name(self) -> str:
        name = " ".join(p for p in (self.road_name, self.road_number) if p).strip()
        return name or self.id or f"#{self.address}"

    def cv(self, n: int) -> Optional[int]:
        return self.cvs.get(n)

    @property
    def cv29(self) -> Optional[int]:
        return self.cvs.get(29)

    @property
    def speed_step_capability(self) -> Optional[str]:
        """'14' or '28/128' from CV29 bit 1, or None if CV29 is not in the roster file."""
        v = self.cv29
        if v is None:
            return None
        return "28/128" if (v & 0x02) else "14"

    @property
    def transponding(self) -> Optional[bool]:
        v = self.cvs.get(61)
        return None if v is None else v in (2, 3)

    @property
    def locked(self) -> Optional[bool]:
        """Digitrax-style decoder lock: CV15 != CV16 means programming is locked."""
        a, b = self.cvs.get(15), self.cvs.get(16)
        if a is None or b is None:
            return None
        return a != b

    def label_for(self, fn: int) -> str:
        return self.function_labels.get(fn, "")


def _int(value, default: int = 0) -> int:
    try:
        return int(str(value).strip())
    except (TypeError, ValueError):
        return default


class Roster:
    """In-memory roster lookup by DCC address."""

    def __init__(self) -> None:
        self.entries: List[RosterEntry] = []
        self._by_addr: Dict[int, List[RosterEntry]] = {}
        self.source: str = ""
        self.mode: str = "none"
        self.errors: List[str] = []
        self.loaded_at: str = ""
        self.version: int = 0               # bumped on every (re)load so the UI can refresh

    # ---------------------------------------------------------------- lookup
    @property
    def count(self) -> int:
        return len(self.entries)

    def lookup(self, address: int) -> Optional[RosterEntry]:
        lst = self._by_addr.get(address)
        return lst[0] if lst else None

    def lookup_all(self, address: int) -> List[RosterEntry]:
        return list(self._by_addr.get(address, []))

    def name_for(self, address, default: str = "") -> str:
        try:
            e = self.lookup(int(address))
        except (TypeError, ValueError):
            return default
        return e.display_name if e else default

    def duplicates(self) -> Dict[int, List[RosterEntry]]:
        return {a: l for a, l in self._by_addr.items() if len(l) > 1}

    # ---------------------------------------------------------------- loading
    def _set(self, entries: List[RosterEntry], source: str, mode: str, errors: List[str]) -> int:
        self.entries = entries
        self._by_addr = {}
        for e in entries:
            if e.address > 0:
                self._by_addr.setdefault(e.address, []).append(e)
        self.source, self.mode, self.errors = source, mode, errors
        self.loaded_at = datetime.now().strftime("%H:%M:%S")
        self.version += 1
        return len(entries)

    def clear(self) -> None:
        self._set([], "", "none", [])

    def load(self, path: str) -> int:
        """Load from a folder, .xml, .json or .csv path. Returns number of entries; fills .errors."""
        p = Path(os.path.expandvars(os.path.expanduser(path.strip().strip('"'))))
        errors: List[str] = []
        if not path.strip():
            self.clear()
            return 0
        if not p.exists():
            self._set([], str(p), "none", [f"Path not found: {p}"])
            return 0
        try:
            if p.is_dir():
                entries, mode = self._load_dir(p, errors)
            elif p.suffix.lower() in (".roster", ".zip") or zipfile.is_zipfile(p):
                entries, _ = self._load_dir(extract_archive(p, errors), errors)
                mode = "archive"
            elif p.suffix.lower() == ".csv":
                entries, mode = load_csv(p, errors), "csv"
            elif p.suffix.lower() == ".json":
                entries, mode = parse_json_roster(json.loads(p.read_text(encoding="utf-8")), errors), "json"
            elif p.suffix.lower() == ".xml":
                entries, mode = self._load_xml_file(p, errors), "xml"
            else:
                entries, mode = [], "none"
                errors.append(f"Unsupported file type: {p.suffix}")
        except Exception as exc:  # never let a bad roster break the app
            entries, mode = [], "none"
            errors.append(f"{type(exc).__name__}: {exc}")
        return self._set(entries, str(p), mode, errors)

    def load_json_list(self, data, source: str) -> int:
        errors: List[str] = []
        entries = parse_json_roster(data, errors)
        return self._set(entries, source, "web", errors)

    # ---------------------------------------------------------------- XML internals
    def _load_dir(self, d: Path, errors: List[str]):
        for cand in (d / "roster.xml", d / "roster" / "roster.xml"):
            if cand.is_file():
                return self._load_index(cand, errors), "xml"
        # Portable folder of individual locomotive files (no roster.xml); JMRI exports keep them in roster/
        entries: List[RosterEntry] = []
        for folder in (d, d / "roster"):
            if not folder.is_dir():
                continue
            for f in sorted(folder.glob("*.xml")):
                if f.name.lower() == "roster.xml":
                    continue
                e = _parse_loco_file(f, errors)
                if e:
                    e.image_path = _resolve_image(e.image_path, [folder, d, d.parent])
                    entries.append(e)
        if not entries:
            errors.append(f"No roster.xml or locomotive .xml files found in {d}")
        return entries, "xml"

    def _load_xml_file(self, f: Path, errors: List[str]) -> List[RosterEntry]:
        root = ET.parse(f).getroot()
        if root.tag == "locomotive-config":
            e = _parse_loco_file(f, errors)
            return [e] if e else []
        return self._load_index(f, errors)

    def _load_index(self, index: Path, errors: List[str]) -> List[RosterEntry]:
        root = ET.parse(index).getroot()
        base = index.parent
        entries: List[RosterEntry] = []
        for loco in root.iter("locomotive"):
            a = loco.attrib
            e = RosterEntry(
                id=a.get("id", ""), address=_int(a.get("dccAddress")),
                road_name=a.get("roadName", ""), road_number=a.get("roadNumber", ""),
                mfg=a.get("mfg", ""), model=a.get("model", ""), comment=a.get("comment", ""),
                file_name=a.get("fileName", ""),
                image_path=a.get("imageFilePath", "") or a.get("iconFilePath", ""),
            )
            dec = loco.find("decoder")
            if dec is not None:
                e.decoder_family, e.decoder_model = dec.get("family", ""), dec.get("model", "")
            # Enrich from the individual locomotive file (CVs, function labels)
            if e.file_name:
                for cand in (base / "roster" / e.file_name, base / e.file_name, base.parent / "roster" / e.file_name):
                    if cand.is_file():
                        detail = _parse_loco_file(cand, errors)
                        if detail:
                            _merge(e, detail)
                        break
                else:
                    errors.append(f"Locomotive file not found for '{e.id}': {e.file_name}")
            e.image_path = _resolve_image(e.image_path, [base, base / "roster", base.parent])
            entries.append(e)
        if not entries:
            errors.append(f"No <locomotive> entries found in {index}")
        return entries


def _merge(e: RosterEntry, d: RosterEntry) -> None:
    e.cvs.update(d.cvs)
    e.function_labels.update(d.function_labels)
    if d.long_address is not None:
        e.long_address = d.long_address
    if not e.address and d.address:
        e.address = d.address
    for attr in ("road_name", "road_number", "mfg", "model", "decoder_family", "decoder_model"):
        if not getattr(e, attr) and getattr(d, attr):
            setattr(e, attr, getattr(d, attr))
    if not e.image_path and d.image_path:
        e.image_path = d.image_path


def _parse_loco_file(path: Path, errors: List[str]) -> Optional[RosterEntry]:
    try:
        root = ET.parse(path).getroot()
    except Exception as exc:
        errors.append(f"{path.name}: {type(exc).__name__}: {exc}")
        return None
    loco = next(root.iter("locomotive"), None)
    if loco is None:
        errors.append(f"{path.name}: no <locomotive> element")
        return None
    a = loco.attrib
    e = RosterEntry(
        id=a.get("id", path.stem), address=_int(a.get("dccAddress")),
        road_name=a.get("roadName", ""), road_number=a.get("roadNumber", ""),
        mfg=a.get("mfg", ""), model=a.get("model", ""), comment=a.get("comment", ""),
        file_name=path.name, image_path=a.get("imageFilePath", "") or a.get("iconFilePath", ""),
    )
    dec = next(root.iter("decoder"), None)
    if dec is not None:
        e.decoder_family, e.decoder_model = dec.get("family", ""), dec.get("model", "")
    la = next(root.iter("dcclocoaddress"), None)
    if la is not None:
        if not e.address:
            e.address = _int(la.get("number"))
        lv = la.get("longaddress")
        if lv is not None:
            e.long_address = lv.strip().lower() in ("yes", "true", "1")
    for cv in root.iter("CVvalue"):
        n, v = _int(cv.get("name"), -1), cv.get("value")
        if n > 0 and v is not None and v.strip().lstrip("-").isdigit():
            e.cvs[n] = int(v)
    for fl in root.iter("functionlabel"):
        n = _int(fl.get("num"), -1)
        text = (fl.text or "").strip()
        if n >= 0 and text:
            e.function_labels[n] = text
    return e


def _resolve_image(raw: str, bases: List[Path]) -> str:
    """Resolve a JMRI image path (absolute, relative, or 'preference:'/'program:' style) to a real file."""
    if not raw:
        return ""
    cleaned = re.sub(r"^(preference|program|profile|resource|file):/*", "", raw.strip())
    candidates = [Path(raw), Path(cleaned)]
    for b in bases:
        candidates.append(b / cleaned)
        candidates.append(b / Path(cleaned).name)
    for c in candidates:
        try:
            if c.is_file():
                return str(c.resolve())
        except OSError:
            continue
    return ""


# ------------------------------------------------------------------- archive (Option C)
MAX_ARCHIVE_BYTES = 400 * 1024 * 1024
_KEEP_EXT = {".xml", ".jpg", ".jpeg", ".png", ".gif"}


def extract_archive(p: Path, errors: List[str]) -> Path:
    """Safely extract the XML + image files of a JMRI .roster/.zip export into a cache folder."""
    st = p.stat()
    key = hashlib.sha1(f"{p.resolve()}|{st.st_size}|{int(st.st_mtime)}".encode()).hexdigest()[:12]
    dest = Path(tempfile.gettempdir()) / "TotalTrainTool_roster" / key
    marker = dest / ".complete"
    if marker.is_file():
        return dest
    dest.mkdir(parents=True, exist_ok=True)
    root, total = dest.resolve(), 0
    with zipfile.ZipFile(p) as zf:
        for info in zf.infolist():
            name = info.filename.replace("\\", "/")
            if info.is_dir() or Path(name).suffix.lower() not in _KEEP_EXT:
                continue
            target = (dest / name).resolve()
            if root not in target.parents:                      # zip-slip guard
                errors.append(f"Skipped unsafe path in archive: {name}")
                continue
            total += info.file_size
            if total > MAX_ARCHIVE_BYTES:
                errors.append("Archive larger than the extraction limit; remaining files skipped")
                break
            try:
                target.parent.mkdir(parents=True, exist_ok=True)
                with zf.open(info) as src, target.open("wb") as out:
                    shutil.copyfileobj(src, out)
            except OSError as exc:
                errors.append(f"Could not extract {name}: {exc}")
    marker.write_text("ok")
    return dest


# ------------------------------------------------------------------- CSV (Option C)
def load_csv(path: Path, errors: List[str]) -> List[RosterEntry]:
    entries: List[RosterEntry] = []
    with path.open("r", encoding="utf-8-sig", newline="") as f:
        reader = csv.DictReader(f)
        heads = {h: h.lower().strip() for h in (reader.fieldnames or [])}

        def find(*needles) -> Optional[str]:
            for h, low in heads.items():
                if any(n in low for n in needles):
                    return h
            return None

        c_addr = find("address", "dcc")
        c_road = find("road name", "roadname", "road")
        c_num = find("road number", "roadnumber", "number")
        c_id = find("id", "name")
        c_mfg = find("manufacturer", "mfg")
        c_model = find("model")
        if c_addr is None:
            errors.append("CSV has no column containing 'address'")
            return []
        for i, row in enumerate(reader, start=2):
            addr = _int(row.get(c_addr))
            if addr <= 0:
                continue
            entries.append(RosterEntry(
                id=(row.get(c_id) or f"row{i}") if c_id else f"row{i}", address=addr,
                road_name=(row.get(c_road) or "") if c_road and c_road != c_num else "",
                road_number=(row.get(c_num) or "") if c_num else "",
                mfg=(row.get(c_mfg) or "") if c_mfg else "", model=(row.get(c_model) or "") if c_model else "",
                source="csv",
            ))
    return entries


# ------------------------------------------------------------------- JSON (Option B)
def parse_json_roster(data, errors: List[str]) -> List[RosterEntry]:
    """Parse JMRI JSON-API roster output: a list of {'type':'rosterEntry','data':{...}} (or bare dicts)."""
    if isinstance(data, dict):
        data = data.get("data", [data])
    entries: List[RosterEntry] = []
    for item in data if isinstance(data, list) else []:
        d = item.get("data", item) if isinstance(item, dict) else None
        if not isinstance(d, dict):
            continue
        addr = _int(d.get("address"))
        if addr <= 0:
            continue
        e = RosterEntry(
            id=str(d.get("name") or d.get("id") or addr), address=addr,
            road_name=str(d.get("road") or ""), road_number=str(d.get("number") or ""),
            mfg=str(d.get("mfg") or ""), model=str(d.get("model") or ""),
            decoder_family=str(d.get("decoderFamily") or ""), decoder_model=str(d.get("decoderModel") or ""),
            long_address=d.get("isLongAddress"), comment=str(d.get("comment") or ""), source="web",
        )
        for fk in d.get("functionKeys") or []:
            m = re.search(r"(\d+)", str(fk.get("name", "")))
            label = str(fk.get("label") or "").strip()
            if m and label:
                e.function_labels[int(m.group(1))] = label
        entries.append(e)
    if not entries:
        errors.append("No roster entries with a DCC address found in JSON")
    return entries


def fetch_json_roster(url: str, timeout: float = 5.0):
    """Read-only HTTP GET of the JMRI web server roster. Blocking - call via asyncio.to_thread."""
    if not url.lower().startswith(("http://", "https://")):
        raise ValueError("URL must start with http:// or https://")
    req = urllib.request.Request(url, headers={"Accept": "application/json"}, method="GET")
    with urllib.request.urlopen(req, timeout=timeout) as resp:  # noqa: S310 - scheme validated above
        return json.loads(resp.read().decode("utf-8"))


# ------------------------------------------------------------------- auto-detect
def autodetect_roster_paths() -> List[str]:
    """Likely JMRI roster locations that actually contain a roster.xml."""
    home = Path(os.path.expanduser("~"))
    found: List[str] = []
    for base in (home / "JMRI", home / ".jmri"):
        if not base.is_dir():
            continue
        cands = [base, base / "roster"]
        try:
            for sub in base.iterdir():
                if sub.is_dir():
                    cands += [sub, sub / "roster"]
        except OSError:
            pass
        for c in cands:
            if (c / "roster.xml").is_file() and str(c) not in found:
                found.append(str(c))
    return found


if __name__ == "__main__":
    # Quick check against a real roster:  python roster_loader.py "C:\\path\\to\\export.roster"
    import sys
    if len(sys.argv) < 2:
        print("usage: python roster_loader.py <roster folder | roster.xml | .roster/.zip | .csv | .json>")
        raise SystemExit(1)
    r = Roster()
    n = r.load(sys.argv[1])
    print(f"Loaded {n} locomotives ({r.mode}) from {r.source}")
    with_cv29 = sum(1 for e in r.entries if e.cv29 is not None)
    print(f"  with CV29: {with_cv29}   with function labels: {sum(1 for e in r.entries if e.function_labels)}"
          f"   with image: {sum(1 for e in r.entries if e.image_path)}   no address: {sum(1 for e in r.entries if not e.address)}")
    dups = r.duplicates()
    print(f"  addresses shared by several entries: {len(dups)}")
    for e in r.entries[:8]:
        print(f"  #{e.address:<5} {e.display_name:<30} {e.decoder_family} {e.decoder_model} CV29={e.cv29} "
              f"labels={len(e.function_labels)} img={'yes' if e.image_path else 'no'}")
    print(f"  messages: {len(r.errors)}")
    for m in r.errors[:15]:
        print("   -", m)
