#!/usr/bin/env python3
"""Review and repair external city/venue masters; never write into the solution ZIP.

Default is report-only. --apply writes validated replacements after copying the
originals to a timestamped backup directory. Close TLO/builds before applying.
"""
from __future__ import annotations
import argparse
from collections import defaultdict
from contextlib import closing
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import shutil
import sqlite3
import sys
import tempfile
import os

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from match_city import normalize
from tlo_constants import US_STATE_CODE_TO_NAME
from tlo_venue_sqlite import malformed_venue_display

REGIONS = {
    "nireland": "Northern Ireland", "northernireland": "Northern Ireland",
    "korea": "South Korea", "southkorea": "South Korea",
    "nsw": "New South Wales", "newsouthwales": "New South Wales",
    "pausa": "PA", "luxembourg": "Luxembourg",
    "zaire": "Democratic Republic of Congo", "swaziland": "Eswatini",
    "macedonia": "North Macedonia",
}
NATIONS = {"england", "scotland", "wales", "northernireland"}
# Keep real independent settlements Geißen, Manheim and Groeningen.
# Other suspected names are not automatically collapsed without evidence
# that the source refers to the proposed city (e.g. Belin/Bellin/Berlin).
REVIEWED_TYPOS = {("seol", "southkorea"): "seoul", ("aarhus", "denmark"): "arhus",
                   ("breme", "germany"): "bremen"}
UNRESOLVED = ("Belin, Germany", "Muchen, Germany")
RETAINED_REAL_PLACES = ("Groeningen, Netherlands", "Manheim, Germany", "Geißen, Germany",
                        "Auchen, Germany", "Dressen, Germany")


def venue_fix(db):
    output = []
    for display, in db.execute("SELECT DISTINCT display_name FROM names UNION SELECT DISTINCT display_name FROM locations").fetchall():
        if not malformed_venue_display(display, strict=False):
            continue
        compact = " ".join(display.split()).rstrip(",;:-").strip()
        # Never manufacture a full institution from broken source fragments.
        drop = (bool(db.execute("SELECT 1 FROM names WHERE display_name=? AND kind='room' LIMIT 1", (display,)).fetchone())
                and any(part in display for part in ("   Brook", "   At Aust", ",  ,", ",  /")))
        if display == "Austin J. Tobin Plz.,/ World Trade Center":
            compact = "Austin J. Tobin Plz., World Trade Center"
        drop = drop or display in {"1) Virgin Megastore 2) BBC's Radio 2 studios *", "Ai Zhi Yun Shu Wen Hua senta-", "beisaidozieni-"} or not compact or malformed_venue_display(compact, strict=False)
        output.append({"old": display, "new": None if drop else compact})
        if not drop:
            db.execute("INSERT OR IGNORE INTO names SELECT spelling,normalized_key,?,anchor,strength,kind,institution FROM names WHERE display_name=?", (compact, display))
            db.execute("INSERT OR IGNORE INTO locations SELECT normalized_key,city_key,state_key,? FROM locations WHERE display_name=?", (compact, display))
        db.execute("DELETE FROM names WHERE display_name=?", (display,))
        db.execute("DELETE FROM locations WHERE display_name=?", (display,))
    db.execute("UPDATE metadata SET value=(SELECT COUNT(DISTINCT anchor) FROM names) WHERE key='source_master_count'")
    return output


def city_rows(db):
    return db.execute("SELECT city_id,canonical_city,region,city_norm,region_norm FROM cities ORDER BY city_id").fetchall()


def equivalent_city_groups(db):
    by_name = defaultdict(list)
    for row in city_rows(db):
        by_name[row[3]].append(row)
    for rows in by_name.values():
        categories = defaultdict(list)
        for row in rows:
            categories[normalize(REGIONS.get(row[4], row[2]))].append(row)
        for key, group in categories.items():
            if len(group) > 1:
                preferred = next((r for r in group if r[2] == REGIONS.get(r[4], r[2]) and r[4] == key), group[0])
                yield preferred, [r for r in group if r != preferred]
        nations = [r for r in rows if normalize(REGIONS.get(r[4],r[2])) in NATIONS]
        uk = [r for r in rows if r[4] in {"uk", "unitedkingdom", "greatbritain"}]
        # A broad UK row cannot establish which same-named town was intended.
        if len(nations) == 1 and uk:
            yield nations[0], uk
        if rows[0][3] == "tyagarah":
            preferred = next((r for r in rows if r[4] == "newsouthwales"), None)
            others = [r for r in rows if r[4] in {"australia", "nsw"}]
            if preferred and others:
                yield preferred, others


def merge(db, target, source):
    if target == source or not db.execute("SELECT 1 FROM cities WHERE city_id=?", (source,)).fetchone():
        return False
    db.execute("INSERT OR IGNORE INTO city_names SELECT ?,name,name_norm,name_length,0 FROM city_names WHERE city_id=?", (target, source))
    db.execute("INSERT OR IGNORE INTO region_names SELECT ?,region_name,region_norm,0 FROM region_names WHERE city_id=?", (target, source))
    db.execute("DELETE FROM city_names WHERE city_id=?", (source,))
    db.execute("DELETE FROM region_names WHERE city_id=?", (source,))
    db.execute("DELETE FROM cities WHERE city_id=?", (source,))
    return True


def city_fix(db):
    report = {"merges": [], "renamed_regions": [], "removed_dead_guards": [], "unresolved_typo_review": list(UNRESOLVED), "retained_real_places": list(RETAINED_REAL_PLACES)}
    while groups := list(equivalent_city_groups(db)):
        for preferred, others in groups:
            if not db.execute("SELECT 1 FROM cities WHERE city_id=?", (preferred[0],)).fetchone():
                continue
            for old in others:
                if merge(db, preferred[0], old[0]):
                    report["merges"].append([old[1], old[2], preferred[1], preferred[2]])
    for ident, city, region, city_norm, region_norm in city_rows(db):
        new = REGIONS.get(region_norm, region)
        if new != region:
            db.execute("UPDATE cities SET region=?,region_norm=? WHERE city_id=?", (new, normalize(new), ident))
            db.execute("UPDATE region_names SET is_canonical=0 WHERE city_id=?", (ident,))
            db.execute("INSERT OR REPLACE INTO region_names VALUES(?,?,?,1)", (ident,new,normalize(new)))
            report["renamed_regions"].append([city,region,new])
        if new in US_STATE_CODE_TO_NAME:
            name = US_STATE_CODE_TO_NAME[new]
            db.execute("INSERT OR IGNORE INTO region_names VALUES(?,?,?,0)", (ident, name, normalize(name)))
    for (bad, region), good in REVIEWED_TYPOS.items():
        mapping = dict(db.execute("SELECT city_norm,city_id FROM cities WHERE region_norm=? AND city_norm IN (?,?)", (region,bad,good)).fetchall())
        if bad in mapping and good in mapping and merge(db,mapping[good],mapping[bad]):
            report["merges"].append([bad,region,good,region])
    # The current region spelling is Aarhus, with Århus and erroneous Åarhus aliases.
    row = db.execute("SELECT city_id FROM cities WHERE city_norm='arhus' AND region_norm='denmark'").fetchone()
    if row and not db.execute("SELECT 1 FROM cities WHERE city_norm='aarhus' AND region_norm='denmark'").fetchone():
        ident = row[0]
        db.execute("UPDATE cities SET canonical_city='Aarhus',city_norm='aarhus' WHERE city_id=?", (ident,))
        db.execute("UPDATE city_names SET is_canonical=0 WHERE city_id=?", (ident,))
        db.execute("INSERT OR REPLACE INTO city_names VALUES(?,?,?,?,1)", (ident,"Aarhus","aarhus",6))
    for city, region, reason in db.execute("SELECT city_norm,region_norm,reason FROM fuzzy_review_guards WHERE region_norm NOT IN (SELECT DISTINCT region_norm FROM region_names)").fetchall():
        report["removed_dead_guards"].append([city, region, reason])
        db.execute("DELETE FROM fuzzy_review_guards WHERE city_norm=? AND region_norm=?", (city,region))
    for name, query in {"cities":"SELECT COUNT(*) FROM cities","city_aliases":"SELECT COUNT(*) FROM city_names WHERE is_canonical=0","region_aliases":"SELECT COUNT(*) FROM region_names WHERE is_canonical=0","review_guards":"SELECT COUNT(*) FROM fuzzy_review_guards"}.items():
        db.execute("INSERT OR REPLACE INTO metadata VALUES(?,?)", (name,str(db.execute(query).fetchone()[0])))
    report["ambiguous_uk_names"] = [r[0] for r in db.execute("SELECT city_norm FROM cities GROUP BY city_norm HAVING SUM(region_norm='uk')>0 AND SUM(region_norm IN ('england','scotland','wales','northernireland'))>1")]
    return report


def one_edit_city_pairs(db):
    # Index one-character deletions (including transposition), avoiding a
    # quadratic scan across country-sized collections.
    from match_city import edit_distance
    groups = defaultdict(set)
    for _, city, _, norm, region in city_rows(db):
        if len(norm) >= 4:
            groups[region].add((norm, city))
    pairs = set()
    for region, names in groups.items():
        keys = defaultdict(set)
        for norm, city in names:
            for token in {norm, *(norm[:i]+norm[i+1:] for i in range(len(norm)))}:
                for other, other_city in keys[token]:
                    if other != norm and edit_distance(norm,other,1) == 1:
                        pairs.add((region,*sorted((city,other_city))))
                keys[token].add((norm,city))
    return sorted(pairs)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--master-root", type=Path, required=True)
    parser.add_argument("--apply", action="store_true")
    parser.add_argument("--report", type=Path)
    args = parser.parse_args()
    root = args.master_root.resolve(strict=True)
    from tools.stage_city_database import validate as validate_city
    from tools.stage_venue_database import validate as validate_venue
    result = {}
    with tempfile.TemporaryDirectory(prefix=".tlo-master-review-", dir=root) as tmp:
        work = Path(tmp)
        originals = {}
        for name, fix, validate in (("cities.sqlite",city_fix,validate_city),("venues.sqlite",venue_fix,validate_venue)):
            src = root/name
            if src.is_symlink() or not src.is_file() or any(Path(str(src)+suffix).exists() for suffix in ("-wal","-shm","-journal")):
                raise ValueError(f"Close database writers and supply a regular master: {src}")
            originals[name] = hashlib.sha256(src.read_bytes()).hexdigest()
            shutil.copy2(src, work/name)
            with closing(sqlite3.connect(work/name)) as db:
                if db.execute("PRAGMA integrity_check").fetchone()[0] != "ok":
                    raise ValueError(f"Corrupt master: {src}")
                db.execute("PRAGMA foreign_keys=ON")
                result[name] = fix(db)
                if name == "cities.sqlite":
                    result[name]["one_edit_review_pairs"] = one_edit_city_pairs(db)
                if db.execute("PRAGMA foreign_key_check").fetchone():
                    raise ValueError(f"Invalid foreign keys: {src}")
                db.commit()
            validate(work/name)
        if args.apply:
            for name, digest in originals.items():
                if hashlib.sha256((root/name).read_bytes()).hexdigest() != digest:
                    raise ValueError("Master changed while preparing repairs. No replacement performed.")
            backup = root / ("TLO-reference-backup-" + datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ"))
            backup.mkdir()
            for name in originals:
                shutil.copy2(root/name, backup/name)
            applied = []
            try:
                for name in originals:
                    os.replace(work/name,root/name)
                    applied.append(name)
            except OSError:
                for name in applied:
                    shutil.copy2(backup/name, work/name)
                    os.replace(work/name,root/name)
                raise
            result["backup"] = str(backup)
    result["applied"] = args.apply
    out = json.dumps(result, ensure_ascii=False, indent=2)
    if args.report:
        args.report.write_text(out+"\n",encoding="utf-8")
    else:
        print(out)
    return 0

if __name__ == "__main__":
    raise SystemExit(main())
