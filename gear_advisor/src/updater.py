"""Update interface for E7 Gear Advisor data foundation.

Supports:
1. rebuild(): recompile dist/hero_builds.json from raw seed + custom builds (with timestamped backup)
2. import_clusters(): merge or replace cluster records from external JSON payload/file
3. sync_fribbels_base_stats(): update hero Lv60 base stats from online Fribbels herodata.json or local cache
4. upsert_custom_build() / delete_custom_build(): manage user's custom builds safely outside auto-updates
5. rollback(): restore previous dist/hero_builds.json backup
"""

import json
import tempfile
import urllib.request
from collections import defaultdict
from datetime import datetime, timezone
from pathlib import Path
from threading import RLock
from typing import Dict, List, Optional, Tuple
from .builder import compile_library
from .hero_library_sync import fetch_zh_hero_names, has_chinese_name, hero_name_key, sync_live_hero_library
from .schema import build_provenance, validate_built_library, validate_cluster_record

FRIBBELS_HERODATA_URL = "http://e7-optimizer-game-data.s3-accelerate.amazonaws.com/herodata.json"
_LIBRARY_LOCK = RLock()


class DataFoundationUpdater:
    def __init__(self, project_root: Path):
        self.root = Path(project_root)
        self.raw_dir = self.root / "data" / "raw"
        self.dist_dir = self.root / "data" / "dist"
        self.backup_dir = self.root / "data" / "backups"
        self.seed_path = self.raw_dir / "hero_clusters_seed.json"
        self.custom_path = self.raw_dir / "custom_builds.json"
        self.dist_path = self.dist_dir / "hero_builds.json"
        for d in (self.raw_dir, self.dist_dir, self.backup_dir):
            d.mkdir(parents=True, exist_ok=True)

    def _load_json(self, path: Path, default):
        if not path.exists():
            return default
        return json.loads(path.read_text(encoding="utf-8"))

    def _atomic_write(self, path: Path, obj: Dict) -> None:
        self._atomic_write_bytes(path, json.dumps(obj, ensure_ascii=False, indent=2).encode("utf-8"))

    def _atomic_write_bytes(self, path: Path, data: bytes) -> None:
        tmp = None
        try:
            with tempfile.NamedTemporaryFile(dir=path.parent, suffix=".tmp", delete=False) as stream:
                tmp = Path(stream.name)
                stream.write(data)
            tmp.replace(path)
        finally:
            if tmp is not None:
                tmp.unlink(missing_ok=True)

    def _backup_state(self, previous: Dict[Path, Optional[Dict]]) -> None:
        if previous[self.dist_path] is None:
            return
        ts = datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S_%f")
        self._atomic_write(self.backup_dir / f"snapshot_{ts}.json", {
            "snapshot_version": 1,
            "hero_builds": previous[self.dist_path],
            "hero_clusters_seed": previous[self.seed_path],
            "custom_builds": previous[self.custom_path],
        })
        # Keep latest 15 backups
        for old in self.list_backups()[15:]:
            (self.backup_dir / old).unlink(missing_ok=True)

    def _read_state(self) -> Dict[Path, Optional[Dict]]:
        return {path: self._load_json(path, None) for path in (self.seed_path, self.custom_path, self.dist_path)}

    def _replace_state(self, changes: Dict[Path, Optional[Dict]]) -> None:
        previous = {path: path.read_bytes() if path.exists() else None for path in changes}
        written = []
        try:
            for path, value in changes.items():
                if value is None:
                    path.unlink(missing_ok=True)
                else:
                    self._atomic_write(path, value)
                written.append(path)
        except OSError:
            for path in reversed(written):
                if previous[path] is None:
                    path.unlink(missing_ok=True)
                else:
                    self._atomic_write_bytes(path, previous[path])
            raise

    def load_dist(self) -> Dict:
        with _LIBRARY_LOCK:
            if not self.dist_path.exists():
                return self.rebuild()
            return self._load_json(self.dist_path, {})

    def rebuild(self, version_tag: Optional[str] = None) -> Dict:
        with _LIBRARY_LOCK:
            return self._compile_and_publish(version_tag=version_tag)

    def _curated_hero_names(self) -> Dict[str, Tuple[str, List[str]]]:
        names = {}
        for english, entry in self._load_json(self.raw_dir / "hero_names_zh.json", {}).items():
            display, aliases = (entry.get("zh"), entry.get("aliases", [])) if isinstance(entry, dict) else (entry, [])
            if has_chinese_name(display):
                names[hero_name_key(english)] = (display, aliases)
        return names

    def _localize_live_hero_names(self, clusters: List[Dict]) -> List[Dict]:
        translations = {}
        locale_path = self.raw_dir / "zh_hero_names.json"
        if locale_path.is_file():
            try:
                translations = {hero_name_key(name): (value, []) for name, value in fetch_zh_hero_names(locale_path).items()}
            except (OSError, ValueError):
                pass
        translations.update(self._curated_hero_names())
        localized = []
        for record in clusters:
            display = record["hero_name"]
            if not has_chinese_name(display) and build_provenance(record)["data_source"] == "fribbels_live":
                aliases = record.get("aliases", [])
                keys = (record["hero_id"], display, *aliases)
                match = next((translations[key] for key in map(hero_name_key, keys) if key in translations), None)
                if match:
                    name, known_aliases = match
                    record = {**record, "hero_name": name, "aliases": list(dict.fromkeys([*aliases, display, *known_aliases]))}
            localized.append(record)
        return localized

    def _compile_and_publish(self, version_tag: Optional[str] = None, *, seed_doc=None, custom_doc=None) -> Dict:
        previous = self._read_state()
        changes = {}
        if seed_doc is not None:
            changes[self.seed_path] = seed_doc
        if custom_doc is not None:
            changes[self.custom_path] = custom_doc
        seed_doc = changes.get(self.seed_path, previous[self.seed_path]) or {}
        custom_doc = changes.get(self.custom_path, previous[self.custom_path]) or {}
        seed_clusters = seed_doc.get("clusters", [])
        localized_clusters = self._localize_live_hero_names(seed_clusters)
        if localized_clusters != seed_clusters:
            changes[self.seed_path] = {**seed_doc, "clusters": localized_clusters}
        lib = compile_library(
            seed_clusters=localized_clusters,
            custom_clusters=custom_doc.get("clusters", []),
            version_tag=version_tag,
        )
        ok, errs = validate_built_library(lib)
        if not ok:
            raise ValueError("Compiled library failed validation: " + "; ".join(errs[:10]))
        self._backup_state(previous)
        changes[self.dist_path] = lib
        self._replace_state(changes)
        return lib

    def import_clusters(self, new_clusters: List[Dict], mode: str = "merge") -> Dict:
        """Import new hero clusters (e.g. from Fribbels Hero Library / RTA clustering script).
        mode='merge' upserts by (hero_id, primary set4, build_id); mode='replace' replaces all seed clusters.
        """
        for i, rec in enumerate(new_clusters):
            errs = validate_cluster_record(rec, i)
            if errs:
                raise ValueError("; ".join(errs))
        new_clusters = [{**rec, **build_provenance(rec)} for rec in new_clusters]

        with _LIBRARY_LOCK:
            seed_doc = self._load_json(self.seed_path, {"clusters": []})
            if mode == "replace":
                merged = list(new_clusters)
            else:
                # Replace at hero_id granularity so fresh clusters for a hero cleanly supersede stale ones
                incoming_heroes = {r["hero_id"] for r in new_clusters}
                existing = [r for r in seed_doc.get("clusters", []) if r.get("hero_id") not in incoming_heroes]
                merged = existing + list(new_clusters)

            seed_doc["clusters"] = merged
            seed_doc["updated_at"] = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
            return self._compile_and_publish(seed_doc=seed_doc)

    def upsert_custom_build(self, cluster_rec: Dict) -> Dict:
        cluster_rec = {**cluster_rec, **build_provenance(cluster_rec, "custom")}
        errs = validate_cluster_record(cluster_rec, 0)
        if errs:
            raise ValueError("; ".join(errs))
        with _LIBRARY_LOCK:
            custom_doc = self._load_json(self.custom_path, {"clusters": []})
            clusters = custom_doc.get("clusters", [])
            bid = cluster_rec.get("build_id") or f"custom_{cluster_rec['hero_id']}_{cluster_rec['set4'][0].replace('Set','').lower()}"
            cluster_rec["build_id"] = bid
            replaced = False
            for i, c in enumerate(clusters):
                if c.get("build_id") == bid:
                    clusters[i] = cluster_rec
                    replaced = True
                    break
            if not replaced:
                clusters.append(cluster_rec)
            custom_doc["clusters"] = clusters
            return self._compile_and_publish(custom_doc=custom_doc)

    def delete_custom_build(self, build_id: str) -> Tuple[bool, Dict]:
        with _LIBRARY_LOCK:
            custom_doc = self._load_json(self.custom_path, {"clusters": []})
            clusters = custom_doc.get("clusters", [])
            new_list = [c for c in clusters if c.get("build_id") != build_id]
            if len(new_list) == len(clusters):
                return False, self.load_dist()
            custom_doc["clusters"] = new_list
            return True, self._compile_and_publish(custom_doc=custom_doc)

    def sync_fribbels_base_stats(self, local_herodata_path: Optional[str] = None, url: str = FRIBBELS_HERODATA_URL) -> Dict:
        """Refresh Lv60 awakened base stats in seed clusters from Fribbels herodata.json (local cache or URL)."""
        if local_herodata_path:
            raw = json.loads(Path(local_herodata_path).read_text(encoding="utf-8"))
        else:
            req = urllib.request.Request(url, headers={"User-Agent": "E7GearAdvisor/2.1"})
            with urllib.request.urlopen(req, timeout=15) as resp:
                raw = json.loads(resp.read().decode("utf-8"))

        # Map English name & lowercase slug -> lv60SixStarFullyAwakened stats
        lookup = {}
        for name, info in raw.items():
            stats = info.get("calculatedStatus", {}).get("lv60SixStarFullyAwakened")
            if not stats:
                continue
            parsed = {
                "atk": int(round(stats.get("atk", 0))),
                "def": int(round(stats.get("def", 0))),
                "hp": int(round(stats.get("hp", 0))),
                "spd": int(round(stats.get("spd", 0))),
                "cr": int(round(stats.get("chc", 0.15) * 100)),
                "cd": int(round(stats.get("chd", 1.5) * 100)),
                "eff": int(round(stats.get("eff", 0.0) * 100)),
                "er": int(round(stats.get("efr", 0.0) * 100)),
            }
            slug = name.lower().replace(" ", "_").replace("-", "_").replace("'", "")
            lookup[name.lower()] = parsed
            lookup[slug] = parsed

        with _LIBRARY_LOCK:
            seed_doc = self._load_json(self.seed_path, {"clusters": []})
            updated_cnt = 0
            for rec in seed_doc.get("clusters", []):
                candidates = [rec["hero_id"].lower()] + [a.lower() for a in rec.get("aliases", [])]
                matched = next((lookup[c] for c in candidates if c in lookup), None)
                if matched and matched["atk"] > 0:
                    rec["base"] = matched
                    updated_cnt += 1

            lib = self._compile_and_publish(seed_doc=seed_doc)
            return {"synced_clusters": updated_cnt, "total_builds": lib["build_count"], "version": lib["version"]}

    def sync_hero_library(
        self,
        only_heroes: Optional[List[str]] = None,
        max_workers: int = 1,
        mode: str = "merge",
        progress_callback=None,
        cancel_event=None,
        refresh_herodata: bool = True,
        adaptive: bool = False,
        only_missing: bool = False,
        incremental: bool = False,
    ) -> Dict:
        """Pull live global builds directly from Fribbels Hero Library API, auto-cluster, and rebuild."""
        # Load permanent zh-CN name & alias map (never overwritten by sync) + existing seed overrides
        overrides = self._curated_hero_names()
        existing_seed = self._load_json(self.seed_path, {"clusters": []}).get("clusters", [])
        covered_ids = set()
        published_times = {}
        for rec in existing_seed:
            if has_chinese_name(rec["hero_name"]):
                aliases = rec.get("aliases", [])
                for key in (rec["hero_id"], *aliases):
                    overrides.setdefault(hero_name_key(key), (rec["hero_name"], aliases))
            provenance = build_provenance(rec)
            if provenance["data_source"] != "fribbels_live":
                continue
            hero_id = rec["hero_id"]
            covered_ids.add(hero_id)
            if incremental and provenance["synced_at"]:
                try:
                    synced = datetime.fromisoformat(provenance["synced_at"].replace("Z", "+00:00"))
                except ValueError:
                    continue
                if synced.tzinfo is None:
                    synced = synced.replace(tzinfo=timezone.utc)
                published_times[hero_id] = max(published_times.get(hero_id, 0), synced.timestamp())

        adaptive = adaptive or incremental
        clusters, stats = sync_live_hero_library(
            raw_dir=self.raw_dir,
            only_heroes=only_heroes,
            max_workers=max_workers,
            cn_name_overrides=overrides,
            progress_callback=progress_callback,
            cancel_event=cancel_event,
            refresh_herodata=refresh_herodata,
            adaptive=adaptive,
            covered_hero_ids=covered_ids if only_missing else None,
            published_hero_times=published_times if incremental else None,
            on_cached_clusters=self._merge_live_clusters if adaptive else None,
        )
        if not clusters and not adaptive:
            raise RuntimeError(f"未能从 Fribbels Hero Library 拉取到有效流派数据，统计信息: {stats}")
        effective_mode = "merge" if adaptive or stats.get("cancelled") or stats.get("failed") else mode
        if not clusters:
            lib = self.load_dist()
        elif adaptive:
            lib = self._merge_live_clusters(clusters)
        else:
            lib = self.import_clusters(clusters, mode=effective_mode)
        return {
            **stats,
            "mode_used": effective_mode,
            "published": bool(clusters or stats.get("cached_clusters_published")),
            "hero_count": lib["hero_count"],
            "build_count": lib["build_count"],
            "version": lib["version"],
        }

    def _merge_live_clusters(self, clusters: List[Dict]) -> Dict:
        """Refresh matching hero/set variants and keep variants no new sample represents."""
        def primary_key(record):
            return record["hero_id"], record["set4"][0]

        with _LIBRARY_LOCK:
            seed = self._load_json(self.seed_path, {"clusters": []})
            existing = seed["clusters"]
            by_key = defaultdict(list)
            for index, record in enumerate(existing):
                by_key[primary_key(record)].append(index)
            replaced = set()
            for incoming in clusters:
                candidates = [index for index in by_key[primary_key(incoming)] if index not in replaced]
                if candidates:
                    def rank(index):
                        record = existing[index]
                        preset = build_provenance(record)["data_source"] != "fribbels_live"
                        distance = sum(abs(record["median"][stat] - value) / max(value, 100)
                                       for stat, value in incoming["median"].items())
                        return preset, distance

                    replaced.add(min(candidates, key=rank))
            seed["clusters"] = [record for index, record in enumerate(existing) if index not in replaced] + clusters
            seed["updated_at"] = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
            return self._compile_and_publish(seed_doc=seed)

    def list_custom_builds(self) -> List[Dict]:
        return self._load_json(self.custom_path, {"clusters": []}).get("clusters", [])

    def get_cache_summary(self) -> Dict:
        cache_dir = self.raw_dir / "hero_library_cache"
        cached = list(cache_dir.glob("*.json")) if cache_dir.exists() else []
        return {
            "cached_heroes": len(cached),
            "custom_builds": len(self.list_custom_builds()),
            "backups": len(self.list_backups()),
        }

    def list_backups(self) -> List[str]:
        paths = [*self.backup_dir.glob("hero_builds_*.json"), *self.backup_dir.glob("snapshot_*.json")]
        return [p.name for p in sorted(paths, key=lambda path: path.stem.split("_", 1)[1].removeprefix("builds_"), reverse=True)]

    def rollback(self, backup_filename: Optional[str] = None) -> Dict:
        with _LIBRARY_LOCK:
            backups = self.list_backups()
            if not backups:
                raise FileNotFoundError("没有可回滚的历史备份")
            name = backup_filename or backups[0]
            if name not in backups:
                raise FileNotFoundError(f"找不到备份文件: {name}")
            snapshot = self._load_json(self.backup_dir / name, None)
            changes = {}
            if name.startswith("snapshot_"):
                if snapshot.get("snapshot_version") != 1:
                    raise ValueError("不支持的快照版本")
                changes[self.seed_path] = snapshot["hero_clusters_seed"]
                changes[self.custom_path] = snapshot["custom_builds"]
                for raw in changes.values():
                    if raw is not None and (not isinstance(raw, dict) or not isinstance(raw.get("clusters"), list)):
                        raise ValueError("快照源数据格式错误")
                lib = snapshot["hero_builds"]
            else:
                lib = snapshot
            ok, errors = validate_built_library(lib)
            if not ok:
                raise ValueError("备份校验失败: " + "; ".join(errors[:10]))
            changes[self.dist_path] = lib
            self._replace_state(changes)
            return lib
