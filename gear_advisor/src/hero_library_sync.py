"""Live Fribbels Hero Library fetcher and automatic 2-stage build clustering engine.

Pulls:
1. Official Lv60 awakened base stats from Fribbels herodata.json (S3)
2. Real high-GS global player builds from Fribbels Hero Library getBuilds API
3. Automatically clusters each hero's recent builds by 4-piece set + 2-means split (zero numpy needed)
   to discover all active builds, exact median stats, top 2-piece sets, and real usage_rate.
"""

import json
import math
import time
import urllib.error
import urllib.request
from collections import Counter, defaultdict, deque
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timedelta, timezone
from email.utils import parsedate_to_datetime
from pathlib import Path
from threading import Lock
from typing import Dict, List, Optional, Tuple
from unicodedata import normalize
from .schema import SET2_KEYS, SET4_KEYS, VALID_SETS

FRIBBELS_HERODATA_URL = "https://e7-optimizer-game-data.s3-accelerate.amazonaws.com/herodata.json"
FRIBBELS_GET_BUILDS_URL = "https://krivpfvxi0.execute-api.us-west-2.amazonaws.com/dev/getBuilds"
FRIBBELS_ZH_LOCALE_URL = "https://api.github.com/repos/fribbels/Fribbels-Epic-7-Optimizer/contents/data/locales/zh-TW/translation.json?ref=main"

INTERNAL_SET_MAP = {
    "set_acc": "HitSet",
    "set_att": "AttackSet",
    "set_chase": "PursuitSet",
    "set_coop": "UnitySet",
    "set_counter": "CounterSet",
    "set_cri": "CriticalSet",
    "set_cri_dmg": "DestructionSet",
    "set_def": "DefenseSet",
    "set_immune": "ImmunitySet",
    "set_max_hp": "HealthSet",
    "set_might": "FervorSet",
    "set_opener": "WarfareSet",
    "set_penetrate": "PenetrationSet",
    "set_rage": "RageSet",
    "set_res": "ResistSet",
    "set_revenant": "ReversalSet",
    "set_revenge": "RevengeSet",
    "set_riposte": "RiposteSet",
    "set_scar": "InjurySet",
    "set_shield": "ProtectionSet",
    "set_speed": "SpeedSet",
    "set_torrent": "TorrentSet",
    "set_vampire": "LifestealSet",
    "set_weak": "WeakeningSet",
}

# Popular 3-star & 4-star PvP heroes worth including alongside all 5-star heroes
NOTABLE_LOW_STAR_HEROES = {
    "Crimson Armin", "General Purrgis", "Sinful Angelica", "Auxiliary Lots",
    "Blood Blade Karin", "Challenger Dominiel", "Assassin Cidd", "Assassin Coli",
    "Cidd", "Watcher Schuri", "Schuri", "Celestial Mercedes", "Mercedes",
    "Angelica", "Angelic Montmorancy", "Adventurer Ras", "Unbound Knight Arowell",
    "Shadow Knight Pyllis", "Magic Scholar Doris", "Savior Adin", "Christy",
    "Moon Bunny Dominiel", "Last Piece Karin", "Inferno Khawazu", "Amiki",
    "Blaze Dingo", "Shooting Star Achates", "Achates", "Karin", "Mirsa",
    "Crescent Moon Rin", "Troublemaker Crozet", "Great Chief Khawana",
    "Peacemaker Furious", "Wanderer Silk", "Roana", "Benevolent Romann",
    "Infinite Horizon Achates", "Tempest Surin", "Light Angel of Light Angelica",
    "Angel of Light Angelica", "Vigilante Leader Glenn", "Shepherd Jena",
}


def _http_get_json(url: str, timeout: int = 20, *, accept: Optional[str] = None) -> Dict:
    headers = {"User-Agent": "E7GearAdvisor/2.2"}
    if accept:
        headers["Accept"] = accept
    req = urllib.request.Request(url, headers=headers)
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8"))


def fetch_herodata(cache_path: Optional[Path] = None, force: bool = False) -> Dict:
    if cache_path and cache_path.exists() and not force:
        return json.loads(cache_path.read_text(encoding="utf-8"))
    data = _http_get_json(FRIBBELS_HERODATA_URL, timeout=25)
    if not isinstance(data, dict) or not data:
        raise ValueError("Fribbels 英雄名录为空或格式错误")
    if cache_path:
        cache_path.parent.mkdir(parents=True, exist_ok=True)
        cache_path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    return data


def hero_name_key(name: str) -> str:
    return "".join(char for char in normalize("NFKC", name).casefold().replace("&", "and") if char.isalnum())


def has_chinese_name(name: str) -> bool:
    return isinstance(name, str) and any("\u3400" <= char <= "\u9fff" for char in name)


def fetch_zh_hero_names(cache_path: Optional[Path] = None, force: bool = False) -> Dict[str, str]:
    from_cache = cache_path and cache_path.exists() and not force
    raw = json.loads(cache_path.read_text(encoding="utf-8")) if from_cache else _http_get_json(
        FRIBBELS_ZH_LOCALE_URL, timeout=15, accept="application/vnd.github.raw+json")
    # Fribbels publishes names alongside other UI translations in a flat table.
    # Older caches may have wrapped the mapping under `heroes`.
    if not isinstance(raw, dict):
        raise ValueError("Fribbels 中文名录为空或格式错误")
    source = raw.get("heroes") if isinstance(raw.get("heroes"), dict) else raw
    heroes_map = {name: value.strip() for name, value in source.items() if has_chinese_name(value)}
    if not heroes_map:
        raise ValueError("Fribbels 中文名录为空或格式错误")
    if cache_path and not from_cache:
        cache_path.parent.mkdir(parents=True, exist_ok=True)
        cache_path.write_text(json.dumps(heroes_map, ensure_ascii=False, indent=2), encoding="utf-8")
    return heroes_map


def _hero_cache_path(cache_dir: Path, hero_name: str) -> Path:
    slug = hero_name.lower().replace(" ", "_").replace("-", "_").replace("'", "").replace("&", "and")
    return cache_dir / f"{slug}.json"


_RATE_ERRORS = {"http_403", "http_429"}
_TRANSIENT_HTTP_ERRORS = {"http_500", "http_502", "http_503", "http_504"}
_SECONDS_PER_DAY = 86400
_RAW_CACHE_DAYS = 7
INCREMENTAL_REFRESH_DAYS = 30


def _fresh_cache_timestamp(path: Path, max_age_days: int) -> Optional[float]:
    try:
        modified = path.stat().st_mtime
    except OSError:
        return None
    return modified if time.time() - modified < max_age_days * _SECONDS_PER_DAY else None


def _read_cached_rows(path: Path) -> Optional[List[Dict]]:
    try:
        rows = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return rows if isinstance(rows, list) and all(isinstance(row, dict) for row in rows) else None


class _RequestBudget:
    """Process-wide budget for the interactive sync, shared across starts and stops."""

    def __init__(self):
        self._requests = deque()
        self._lock = Lock()
        self._limit = 10
        self._resume_at = 0.0
        self._wait_reason = "pacing"

    def acquire(self, cancel_event=None, on_wait=None) -> bool:
        while cancel_event is None or not cancel_event.is_set():
            with self._lock:
                now = time.monotonic()
                while self._requests and self._requests[0] <= now - 300:
                    self._requests.popleft()
                window_time = self._requests[-self._limit] + 300 if len(self._requests) >= self._limit else now
                burst_time = self._requests[-2] + 20 if len(self._requests) >= 2 else now
                next_time = max(window_time, burst_time, self._resume_at)
                if next_time <= now:
                    self._requests.append(now)
                    return True
                reason = self._wait_reason if next_time == self._resume_at else "pacing"
            remaining = next_time - now
            if on_wait:
                on_wait(reason, math.ceil(remaining))
            wait_for = min(1.0, remaining) if on_wait else remaining
            if cancel_event is not None:
                if cancel_event.wait(wait_for):
                    return False
            else:
                time.sleep(wait_for)
        return False

    def defer(self, reason: str, delay: float):
        with self._lock:
            resume = time.monotonic() + delay
            if reason == "rate_limited":
                self._limit = max(4, self._limit - 2)
            if resume >= self._resume_at:
                self._resume_at = resume
                self._wait_reason = reason


_APP_REQUEST_BUDGET = _RequestBudget()


def _retry_after_seconds(value: Optional[str]) -> float:
    if not value:
        return 0
    if value.strip().isdigit():
        return int(value)
    try:
        deadline = parsedate_to_datetime(value)
        if deadline.tzinfo is None:
            deadline = deadline.replace(tzinfo=timezone.utc)
        return max(0, (deadline - datetime.now(timezone.utc)).total_seconds())
    except (TypeError, ValueError, OverflowError):
        return 0


def fetch_hero_builds_raw(
    hero_name: str,
    cache_dir: Optional[Path] = None,
    max_cache_age_days: int = _RAW_CACHE_DAYS,
    timeout: int = 18,
    retries: int = 4,
    *,
    request_budget: Optional[_RequestBudget] = None,
    cancel_event=None,
    on_wait=None,
) -> Tuple[List[Dict], str]:
    """Fetch builds for one hero with local disk caching and polite exponential backoff on 429/5xx."""
    cache_file = _hero_cache_path(cache_dir, hero_name) if cache_dir else None
    if cache_file and _fresh_cache_timestamp(cache_file, max_cache_age_days) is not None:
        rows = _read_cached_rows(cache_file)
        if rows is not None:
            return rows, "cache"

    payload = hero_name.encode("utf-8")
    for attempt in range(retries + 1):
        if request_budget and not request_budget.acquire(cancel_event, on_wait):
            return [], "cancelled"
        try:
            req = urllib.request.Request(
                FRIBBELS_GET_BUILDS_URL,
                data=payload,
                method="POST",
                headers={"User-Agent": "E7GearAdvisor/2.2", "Content-Type": "text/plain; charset=utf-8"},
            )
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                obj = json.loads(resp.read().decode("utf-8"))
                rows = obj.get("data", []) or []
                if cache_file:
                    cache_file.parent.mkdir(parents=True, exist_ok=True)
                    cache_file.write_text(json.dumps(rows, ensure_ascii=False), encoding="utf-8")
                return rows, "live"
        except urllib.error.HTTPError as he:
            status = f"http_{he.code}"
            if request_budget:
                retry_after = _retry_after_seconds(he.headers.get("Retry-After") if he.headers else None)
                if status in _RATE_ERRORS:
                    request_budget.defer("rate_limited", max(300, retry_after))
                elif status in _TRANSIENT_HTTP_ERRORS:
                    request_budget.defer("retry_wait", max(15, retry_after))
                return [], status
            if he.code in (429, 500, 502, 503, 504) and attempt < retries:
                time.sleep(1.5 * (2 ** attempt))
            else:
                return [], f"http_{he.code}"
        except Exception as e:
            if request_budget:
                request_budget.defer("retry_wait", 15)
                return [], f"err:{type(e).__name__}"
            if attempt < retries:
                time.sleep(1.0 * (2 ** attempt))
            else:
                return [], f"err:{type(e).__name__}"
    return [], "failed"


def _median(vals: List[float]) -> float:
    if not vals:
        return 0.0
    s = sorted(vals)
    n = len(s)
    mid = n // 2
    return float(s[mid]) if n % 2 == 1 else (s[mid - 1] + s[mid]) / 2.0


def _extract_sets(sets_dict: Dict) -> Tuple[Optional[str], List[str]]:
    set4 = None
    set2s: List[str] = []
    for raw_k, cnt in (sets_dict or {}).items():
        std = INTERNAL_SET_MAP.get(raw_k)
        if not std or std not in VALID_SETS:
            continue
        c = int(cnt)
        if std in SET4_KEYS and c >= 4:
            set4 = std
        elif std in SET2_KEYS and c >= 2:
            set2s.append(std)
    return set4, set2s


def _try_split_two_clusters(rows: List[Dict]) -> Optional[Tuple[List[Dict], List[Dict]]]:
    """Lightweight deterministic 2-means split inside a single 4-piece set bucket.
    Only accepts the split if the two resulting sub-builds are genuinely distinct in gameplay stats.
    """
    if len(rows) < 60:
        return None

    # Normalized feature vector: spd/60, chc/50, chd/70, eff/80, efr/80, def/600, hp/5000, atk/1000
    def feat(r):
        return (
            r["spd"] / 60.0,
            r["chc"] / 50.0,
            r["chd"] / 70.0,
            r["eff"] / 80.0,
            r["efr"] / 80.0,
            r["def"] / 600.0,
            r["hp"] / 5000.0,
            r["atk"] / 1000.0,
        )

    vecs = [feat(r) for r in rows]
    # Pick deterministic extreme seeds along highest-variance axis
    dims = len(vecs[0])
    variances = []
    for d in range(dims):
        col = [v[d] for v in vecs]
        mean = sum(col) / len(col)
        variances.append((sum((x - mean) ** 2 for x in col) / len(col), d))
    variances.sort(reverse=True)
    top_var, top_dim = variances[0]
    if top_var < 0.18:
        return None

    order = sorted(range(len(vecs)), key=lambda i: vecs[i][top_dim])
    c0 = list(vecs[order[len(order) // 10]])
    c1 = list(vecs[order[(len(order) * 9) // 10]])

    labels = [0] * len(vecs)
    for _ in range(12):
        changed = False
        for i, v in enumerate(vecs):
            d0 = sum((v[k] - c0[k]) ** 2 for k in range(dims))
            d1 = sum((v[k] - c1[k]) ** 2 for k in range(dims))
            lbl = 0 if d0 <= d1 else 1
            if lbl != labels[i]:
                labels[i] = lbl
                changed = True
        g0 = [vecs[i] for i in range(len(vecs)) if labels[i] == 0]
        g1 = [vecs[i] for i in range(len(vecs)) if labels[i] == 1]
        if not g0 or not g1:
            return None
        c0 = [sum(v[k] for v in g0) / len(g0) for k in range(dims)]
        c1 = [sum(v[k] for v in g1) / len(g1) for k in range(dims)]
        if not changed:
            break

    part0 = [rows[i] for i in range(len(rows)) if labels[i] == 0]
    part1 = [rows[i] for i in range(len(rows)) if labels[i] == 1]
    min_sz = max(18, int(len(rows) * 0.22))
    if len(part0) < min_sz or len(part1) < min_sz:
        return None

    # Verify meaningful gameplay separation between the two sub-cluster medians
    m0 = {k: _median([r[k] for r in part0]) for k in ("spd", "chc", "chd", "eff", "efr", "hp", "atk")}
    m1 = {k: _median([r[k] for r in part1]) for k in ("spd", "chc", "chd", "eff", "efr", "hp", "atk")}

    distinct = (
        abs(m0["spd"] - m1["spd"]) >= 45 or
        abs(m0["chc"] - m1["chc"]) >= 45 or
        abs(m0["chd"] - m1["chd"]) >= 65 or
        abs(m0["eff"] - m1["eff"]) >= 75 or
        abs(m0["efr"] - m1["efr"]) >= 75
    )
    if not distinct:
        return None
    return (part0, part1) if len(part0) >= len(part1) else (part1, part0)


def cluster_hero_builds(
    hero_name: str,
    hero_info: Dict,
    raw_builds: List[Dict],
    zh_name: Optional[str] = None,
    cn_aliases: Optional[List[str]] = None,
    recent_days: int = 540,
    synced_at: Optional[str] = None,
) -> List[Dict]:
    """Convert raw Fribbels Hero Library rows for one hero into validated cluster records."""
    if len(raw_builds) < 8:
        return []

    base_raw = hero_info.get("calculatedStatus", {}).get("lv60SixStarFullyAwakened")
    if not base_raw or not base_raw.get("atk"):
        return []
    base = {
        "atk": int(round(base_raw.get("atk", 0))),
        "def": int(round(base_raw.get("def", 0))),
        "hp": int(round(base_raw.get("hp", 0))),
        "spd": int(round(base_raw.get("spd", 0))),
        "cr": int(round(base_raw.get("chc", 0.15) * 100)),
        "cd": int(round(base_raw.get("chd", 1.5) * 100)),
        "eff": int(round(base_raw.get("eff", 0.0) * 100)),
        "er": int(round(base_raw.get("efr", 0.0) * 100)),
    }

    # Normalize & prefer recent builds (last 18 months) when enough samples exist
    parsed = []
    cutoff = (datetime.now(timezone.utc) - timedelta(days=recent_days)).strftime("%Y-%m-%d")
    for r in raw_builds:
        set4, set2s = _extract_sets(r.get("sets", {}))
        if not set4:
            continue
        parsed.append({
            "atk": int(r.get("atk", 0)),
            "def": int(r.get("def", 0)),
            "hp": int(r.get("hp", 0)),
            "spd": int(r.get("spd", 0)),
            "chc": int(r.get("chc", 15)),
            "chd": int(r.get("chd", 150)),
            "eff": int(r.get("eff", 0)),
            "efr": int(r.get("efr", 0)),
            "gs": int(r.get("gs", 0)),
            "date": str(r.get("createDate", "")),
            "set4": set4,
            "set2s": set2s,
        })

    if len(parsed) < 8:
        return []

    recent = [r for r in parsed if r["date"] >= cutoff]
    pool = recent if len(recent) >= 50 else parsed
    total_n = len(pool)

    # Meta weight gently reflects real active player upload volume
    recent_cnt = len(recent)
    if recent_cnt >= 600:
        meta_w = 1.2
    elif recent_cnt >= 250:
        meta_w = 1.1
    elif recent_cnt >= 80:
        meta_w = 1.0
    elif recent_cnt >= 25:
        meta_w = 0.9
    else:
        meta_w = 0.78

    # Group by 4-piece set
    by_set4: Dict[str, List[Dict]] = defaultdict(list)
    for r in pool:
        by_set4[r["set4"]].append(r)

    sorted_groups = sorted(by_set4.items(), key=lambda kv: -len(kv[1]))
    kept_groups: List[Tuple[str, List[Dict]]] = []
    for s4, grp in sorted_groups:
        share = len(grp) / total_n
        if (share >= 0.12 and len(grp) >= 12) or (not kept_groups and len(grp) >= 8):
            kept_groups.append((s4, grp))
        if len(kept_groups) >= 3:
            break

    slug = hero_name.lower().replace(" ", "_").replace("-", "_").replace("'", "").replace("&", "and")
    display_hero = zh_name or hero_name
    aliases = list(dict.fromkeys([hero_name] + (cn_aliases or [])))

    out_clusters: List[Dict] = []
    if synced_at is None:
        synced_at = datetime.now(timezone.utc).isoformat(timespec="seconds")
    for s4, grp in kept_groups:
        sub_parts = _try_split_two_clusters(grp)
        parts = list(sub_parts) if sub_parts else [grp]
        for part in parts:
            s2_counter = Counter()
            for r in part:
                for s2 in r["set2s"]:
                    s2_counter[s2] += 1
            top_set2 = [s for s, c in s2_counter.most_common(4) if c >= max(2, len(part) * 0.10)]
            if not top_set2:
                top_set2 = [s for s, _ in s2_counter.most_common(2)] or ["ImmunitySet", "HealthSet"]

            med = {
                "atk": int(round(_median([r["atk"] for r in part]))),
                "def": int(round(_median([r["def"] for r in part]))),
                "hp": int(round(_median([r["hp"] for r in part]))),
                "spd": int(round(_median([r["spd"] for r in part]))),
                "cr": int(round(_median([r["chc"] for r in part]))),
                "cd": int(round(_median([r["chd"] for r in part]))),
                "eff": int(round(_median([r["eff"] for r in part]))),
                "er": int(round(_median([r["efr"] for r in part]))),
            }
            out_clusters.append({
                "hero_id": slug,
                "hero_name": display_hero,
                "aliases": aliases,
                "usage_rate": round(len(part) / total_n, 3),
                "meta_weight": meta_w,
                "sample_count": len(part),
                "data_source": "fribbels_live",
                "sample_size": len(part),
                "synced_at": synced_at,
                "hero_total_samples": total_n,
                "set4": [s4],
                "set2": top_set2,
                "base": base,
                "median": med,
            })

    return out_clusters


def sync_live_hero_library(
    raw_dir: Path,
    only_heroes: Optional[List[str]] = None,
    max_workers: int = 1,
    min_recent_or_total: int = 15,
    cn_name_overrides: Optional[Dict[str, Tuple[str, List[str]]]] = None,
    request_delay: float = 0.3,
    progress_callback=None,
    cancel_event=None,
    refresh_herodata: bool = True,
    adaptive: bool = False,
    covered_hero_ids: Optional[set] = None,
    published_hero_times: Optional[Dict[str, float]] = None,
    on_cached_clusters=None,
) -> Tuple[List[Dict], Dict]:
    """Fetch live Fribbels herodata + Hero Library builds with polite throttling, resumable cache & GUI progress."""
    herodata_path = raw_dir / "herodata.json"
    zh_path = raw_dir / "zh_hero_names.json"
    refresh_catalog = refresh_herodata
    if adaptive and refresh_catalog:
        refresh_catalog = _fresh_cache_timestamp(herodata_path, 1) is None
    herodata_fallback = False
    try:
        herodata = fetch_herodata(herodata_path, force=refresh_catalog)
    except (OSError, ValueError):
        if not refresh_herodata or not herodata_path.exists():
            raise
        herodata = fetch_herodata(herodata_path, force=not refresh_catalog)
        herodata_fallback = refresh_catalog
    cache_dir = raw_dir / "hero_library_cache"
    overrides = {hero_name_key(name): item for name, item in (cn_name_overrides or {}).items() if has_chinese_name(item[0])}

    unknown_heroes = []
    if only_heroes:
        catalog_names = {name.casefold(): name for name in herodata}
        target_names = []
        for entry in dict.fromkeys(name.strip() for name in only_heroes):
            name = catalog_names.get(entry.casefold())
            if name is None:
                unknown_heroes.append(entry)
            elif name not in target_names:
                target_names.append(name)
    else:
        target_names = [
            name for name, info in herodata.items()
            if info.get("rarity", 0) >= 5 or name in NOTABLE_LOW_STAR_HEROES
        ]

    considered = len(target_names)
    if covered_hero_ids is not None and not only_heroes:
        target_names = [name for name in target_names if _hero_cache_path(cache_dir, name).stem not in covered_hero_ids]
    target_names.sort()
    incremental = adaptive and published_hero_times is not None and not only_heroes
    cache_days = INCREMENTAL_REFRESH_DAYS if incremental else _RAW_CACHE_DAYS
    cache_times = {name: _fresh_cache_timestamp(_hero_cache_path(cache_dir, name), cache_days)
                   for name in target_names} if adaptive else {}
    if incremental:
        cutoff = time.time() - INCREMENTAL_REFRESH_DAYS * _SECONDS_PER_DAY

        def published_at(name: str) -> float:
            return published_hero_times.get(_hero_cache_path(cache_dir, name).stem, 0.0)

        target_names = [name for name in target_names if published_at(name) < cutoff
                        or int(cache_times[name] or 0) > published_at(name)]
        target_names.sort(key=lambda name: (published_at(name), -herodata[name].get("rarity", 0), name))

    zh_fallback = False
    zh_map = {}
    if any(hero_name_key(name) not in overrides for name in target_names):
        try:
            if zh_path.is_file():
                zh_map = {hero_name_key(name): value for name, value in fetch_zh_hero_names(zh_path).items()}
        except (OSError, ValueError):
            zh_map = {}
        if refresh_herodata and (not adaptive or any(hero_name_key(name) not in overrides and hero_name_key(name) not in zh_map
                                                    for name in target_names)):
            if not adaptive or _fresh_cache_timestamp(zh_path, 1) is None:
                try:
                    zh_map.update({hero_name_key(name): value for name, value in fetch_zh_hero_names(zh_path, force=True).items()})
                except (OSError, ValueError):
                    zh_fallback = bool(zh_map)
    localized_names = {}
    for name in target_names:
        key = hero_name_key(name)
        localized_names[name] = overrides.get(key, (zh_map.get(key, name), []))

    all_clusters: List[Dict] = []
    stats = {
        "queried": len(target_names),
        "processed": 0,
        "with_builds": 0,
        "from_cache": 0,
        "from_live": 0,
        "failed": 0,
        "cancelled": False,
        "paused": False,
        "retries": 0,
        "skipped_covered": considered - len(target_names),
        "unknown_heroes": unknown_heroes,
        "without_clusters": 0,
        "error_codes": {},
        "total_raw_rows": 0,
        "clusters_created": 0,
        "cached_clusters_published": 0,
        "herodata_fallback": herodata_fallback,
        "zh_names_fallback": zh_fallback,
    }

    def _handle_one(name: str, rows: List[Dict], status: str, cache_time: Optional[float] = None):
        stats["processed"] += 1
        display_name, aliases = localized_names[name]
        if status == "cache":
            stats["from_cache"] += 1
        elif status == "live":
            stats["from_live"] += 1
        else:
            stats["failed"] += 1
            stats["error_codes"][status] = stats["error_codes"].get(status, 0) + 1
            if progress_callback:
                progress_callback(stats["processed"], stats["queried"], display_name, status, 0)
            return
        clusters = []
        if len(rows) >= min_recent_or_total:
            stats["with_builds"] += 1
            stats["total_raw_rows"] += len(rows)
            synced_at = None
            if status == "cache":
                synced_time = cache_time if cache_time is not None else _fresh_cache_timestamp(
                    _hero_cache_path(cache_dir, name), cache_days)
                if synced_time is not None:
                    synced_at = datetime.fromtimestamp(synced_time, timezone.utc).isoformat(timespec="seconds")
            clusters = cluster_hero_builds(
                name, herodata[name], rows, zh_name=display_name, cn_aliases=aliases, synced_at=synced_at,
            )
            all_clusters.extend(clusters)
        if not clusters:
            stats["without_clusters"] += 1
            if adaptive:
                status = "no_samples"
        if progress_callback:
            progress_callback(stats["processed"], stats["queried"], display_name, status, len(rows))

    workers = max(1, min(max_workers, 4))
    if adaptive:
        local_names = [name for name in target_names if cache_times[name] is not None]
        online_names = [name for name in target_names if cache_times[name] is None]
        if progress_callback:
            progress_callback(0, len(target_names), str(len(local_names)), "plan", len(online_names))
        unresolved_names = []
        for name in local_names:
            if cancel_event and cancel_event.is_set():
                stats["cancelled"] = True
                break
            rows = _read_cached_rows(_hero_cache_path(cache_dir, name))
            if rows is None:
                unresolved_names.append(name)
            else:
                _handle_one(name, rows, "cache", cache_times[name])
        online_names = unresolved_names + online_names
        if online_names and all_clusters and on_cached_clusters and not stats["cancelled"]:
            on_cached_clusters(all_clusters)
            stats["cached_clusters_published"] = len(all_clusters)
            all_clusters.clear()
            if progress_callback:
                progress_callback(stats["processed"], len(target_names), "", "cache_published", stats["cached_clusters_published"])

        def report_wait(reason: str, seconds: int):
            progress_callback(stats["processed"], stats["queried"], localized_names[name][0], reason, seconds)

        for name in online_names:
            if cancel_event and cancel_event.is_set():
                stats["cancelled"] = True
                break
            if progress_callback:
                progress_callback(stats["processed"], stats["queried"], localized_names[name][0], "fetching", 0)
            fetch_options = {
                "cache_dir": cache_dir, "retries": 0, "request_budget": _APP_REQUEST_BUDGET,
                "cancel_event": cancel_event, "on_wait": report_wait if progress_callback else None,
                "max_cache_age_days": cache_days,
            }
            rows, status = fetch_hero_builds_raw(name, **fetch_options)
            if status in _RATE_ERRORS or status in _TRANSIENT_HTTP_ERRORS or status.startswith("err:"):
                stats["retries"] += 1
                rows, status = fetch_hero_builds_raw(name, **fetch_options)
            if status == "cancelled":
                stats["cancelled"] = True
                break
            if status in _RATE_ERRORS:
                stats["paused"] = True
                stats["error_codes"][status] = stats["error_codes"].get(status, 0) + 1
                break
            _handle_one(name, rows, status)
    elif workers == 1:
        for name in target_names:
            if cancel_event and cancel_event.is_set():
                stats["cancelled"] = True
                break
            rows, status = fetch_hero_builds_raw(name, cache_dir=cache_dir)
            _handle_one(name, rows, status)
            if status == "live" and request_delay > 0:
                time.sleep(request_delay)
    else:
        def _job(name: str):
            if cancel_event and cancel_event.is_set():
                return name, [], "cancelled"
            rows, status = fetch_hero_builds_raw(name, cache_dir=cache_dir)
            if status == "live" and request_delay > 0:
                time.sleep(request_delay)
            return name, rows, status

        with ThreadPoolExecutor(max_workers=workers) as pool:
            futs = [pool.submit(_job, name) for name in target_names]
            for fut in as_completed(futs):
                name, rows, status = fut.result()
                if status == "cancelled":
                    stats["cancelled"] = True
                    continue
                _handle_one(name, rows, status)

    all_clusters.sort(key=lambda c: (-c.get("hero_total_samples", 0), c["hero_id"], -c["usage_rate"]))
    stats["clusters_created"] = len(all_clusters) + stats["cached_clusters_published"]
    stats["pending"] = stats["queried"] - stats["processed"]
    return all_clusters, stats
