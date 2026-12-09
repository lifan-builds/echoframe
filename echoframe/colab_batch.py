# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 lifan-builds. EchoFrame; Section 7 attribution terms in ATTRIBUTION.md.
"""Colab batch export/import, atomic JSON cache helpers, and slide embedding indexers."""

from __future__ import annotations

import base64
from collections.abc import Callable
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import sys
import tempfile
from typing import Any, Dict, List, Optional, Tuple

import numpy as np

from echoframe.gateway_client import (
    EMBEDDING_DIMENSIONS,
    EMBEDDING_MODEL,
    LocalGateway,
    NoEmbeddingAccounts,
)

BATCH_FORMAT_V1 = "echoframe.curate_batch.v1"
RESULTS_FORMAT_V1 = "echoframe.curate_results.v1"

_FLAT_VISION_KEYS = frozenset(
    {"ambient_safe", "frame_score", "channels", "focal_xy", "color_palette", "visual_theme", "display_caption"}
)


def read_json_dict(path: Path) -> Dict[str, Any]:
    """Read a JSON object from `path`, returning `{}` if missing or malformed."""
    if not path.is_file():
        return {}
    try:
        parsed = json.loads(path.read_text(encoding="utf-8"))
        return parsed if isinstance(parsed, dict) else {}
    except (OSError, UnicodeDecodeError, json.JSONDecodeError):
        return {}


def write_json_atomic(path: Path, data: Any, *, sort_keys: bool = False) -> None:
    """Atomically write JSON to `path` via a unique sibling temp file and `os.replace`."""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path: Optional[Path] = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w",
            dir=path.parent,
            prefix=f".{path.name}.",
            suffix=".tmp",
            delete=False,
            encoding="utf-8",
        ) as tmp:
            tmp_path = Path(tmp.name)
            json.dump(data, tmp, indent=2, sort_keys=sort_keys)
        os.replace(tmp_path, path)
    except Exception:
        if tmp_path is not None:
            tmp_path.unlink(missing_ok=True)
        raise


def _normalize_unit_vec(raw_vec: Any) -> Optional[np.ndarray]:
    if not isinstance(raw_vec, (list, tuple, np.ndarray)) or len(raw_vec) == 0:
        return None
    arr = np.asarray(raw_vec, dtype=np.float32)
    if arr.ndim != 1 or not np.all(np.isfinite(arr)):
        return None
    norm = float(np.linalg.norm(arr))
    if norm <= 0.0:
        return None
    return arr / norm


def write_slide_vectors(
    path: Path,
    slide_ids: List[str],
    by_id: dict,
    *,
    default_dim: int = EMBEDDING_DIMENSIONS,
) -> int:
    indexed = [sid for sid in slide_ids if sid in by_id]
    matrix = (
        np.stack([by_id[sid] for sid in indexed])
        if indexed else np.empty((0, default_dim), dtype=np.float32)
    )
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.", suffix=".npz")
    os.close(fd)
    tmp_path = Path(tmp_name)
    try:
        np.savez_compressed(tmp_path, ids=np.array(indexed, dtype=str), vectors=matrix)
        os.replace(tmp_path, path)
    except Exception:
        tmp_path.unlink(missing_ok=True)
        raise
    return len(indexed)


def load_reusable_slide_vectors(
    out_dir: Path,
    docs: Dict[str, str],
    *,
    embed_model: str,
    doc_builder: Callable[[Dict[str, Any]], str],
    expected_dim: Optional[int] = None,
) -> Tuple[Dict[str, np.ndarray], Optional[int]]:
    """Load unchanged slide vectors from an existing `album_embeddings.npz` for matching `embed_model`."""
    path = out_dir / "album_embeddings.npz"
    manifest_path = out_dir / "manifest.json"
    vectors: Dict[str, np.ndarray] = {}
    existing_dim: Optional[int] = None
    if not (path.exists() and manifest_path.exists()):
        return vectors, existing_dim

    prev_manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    prev_model = prev_manifest.get("embedding_model") or EMBEDDING_MODEL
    if prev_model != embed_model:
        return vectors, existing_dim

    reusable = {
        s["id"]
        for s in (prev_manifest.get("slides") or [])
        if docs.get(s["id"]) == doc_builder(s)
    }
    with np.load(path, allow_pickle=False) as index:
        arr = index["vectors"]
        if arr.ndim == 2 and arr.shape[1] > 0:
            existing_dim = int(arr.shape[1])
        for sid, vec in zip(index["ids"].tolist(), arr, strict=True):
            if sid in reusable and (not expected_dim or vec.shape[0] == expected_dim):
                vectors[sid] = vec.astype(np.float32)
    return vectors, existing_dim


def index_album_slides(
    gateway: LocalGateway,
    out_dir: Path,
    slides: List[Dict[str, Any]],
    *,
    embed_model: str = EMBEDDING_MODEL,
    allow_unavailable_endpoint: bool = False,
    doc_builder: Optional[Callable[[Dict[str, Any]], str]] = None,
) -> int:
    from echoframe import extract_iphone_album as _eia

    build_doc = doc_builder or _eia.build_slide_embedding_doc
    path = out_dir / "album_embeddings.npz"
    docs = {s["id"]: build_doc(s) for s in slides}
    vectors, existing_dim = load_reusable_slide_vectors(
        out_dir,
        docs,
        embed_model=embed_model,
        doc_builder=build_doc,
    )
    pending = [sid for sid in docs if sid not in vectors]
    for start in range(0, len(pending), 64):
        batch = pending[start : start + 64]
        try:
            if embed_model == EMBEDDING_MODEL:
                fresh = gateway.embed_texts([docs[sid] for sid in batch])
            else:
                fresh = gateway.embed_texts([docs[sid] for sid in batch], model=embed_model)
        except NoEmbeddingAccounts:
            print(f"[embeddings] Deferred {len(docs) - len(vectors)} slides: no eligible API account.", flush=True)
            break
        except Exception as exc:
            if allow_unavailable_endpoint:
                print(f"[embeddings] Deferred {len(docs) - len(vectors)} slides: endpoint unavailable ({exc}).", flush=True)
                break
            raise
        if fresh.ndim == 2 and fresh.shape[0] > 0:
            fresh_dim = int(fresh.shape[1])
            vectors = {sid: v for sid, v in vectors.items() if v.shape[0] == fresh_dim}
        vectors.update(zip(batch, fresh, strict=True))
    dim = (
        int(next(iter(vectors.values())).shape[0])
        if vectors
        else (existing_dim or EMBEDDING_DIMENSIONS)
    )
    return write_slide_vectors(path, list(docs), vectors, default_dim=dim)


def export_curation_batch(
    candidates: List[Dict[str, Any]],
    source_catalog_count: int,
    batch_path: Path,
    cache_path: Path,
    *,
    vision_model: str,
    embed_model: str,
) -> Dict[str, Any]:
    """Export filtered candidates + 640px thumbnails into a self-contained Colab GPU batch JSON."""
    from echoframe import extract_iphone_album as _eia

    cache = read_json_dict(cache_path)

    exported_candidates: List[Dict[str, Any]] = []
    cached_hits = 0
    for item in candidates:
        lid = item["local_id"]
        dhash = item.get("dhash_hex") or ""
        ck = f"{vision_model}::{lid}::{dhash}"
        cached_vis = _eia.normalize_vision_result(item, cache[ck]) if ck in cache else None
        if cached_vis is not None:
            cached_hits += 1
        meta_hint = _eia.build_vision_meta_hint(item)
        b64 = base64.b64encode(Path(item["thumb_path"]).read_bytes()).decode("ascii")
        exported_candidates.append(
            {
                "local_id": lid,
                "dhash_hex": dhash,
                "creation_date": item.get("creation_date"),
                "aspect_ratio": round(float(item.get("aspect_ratio") or 1.0), 4),
                "is_favorite": bool(item.get("is_favorite")),
                "caption": item.get("caption") or "",
                "scene_tags": list(item.get("scene_tags") or []),
                "aesthetic_score": item.get("aesthetic_score"),
                "meta_hint": meta_hint,
                "user_prompt": _eia.build_vision_user_prompt(meta_hint),
                "thumb_jpeg_b64": b64,
                "cached_vision": cached_vis,
            }
        )

    batch_payload = {
        "format": BATCH_FORMAT_V1,
        "schema_version": 1,
        "created_at": datetime.now(timezone.utc).isoformat(),
        "vision_model": vision_model,
        "embedding_model": embed_model,
        "system_prompt": _eia.AMBIENT_SYSTEM_PROMPT,
        "source_catalog_count": source_catalog_count,
        "candidate_count": len(exported_candidates),
        "cached_vision_count": cached_hits,
        "uncached_vision_count": len(exported_candidates) - cached_hits,
        "candidates": exported_candidates,
    }
    write_json_atomic(batch_path, batch_payload)
    return {
        "batch_path": str(batch_path),
        "format": BATCH_FORMAT_V1,
        "source_catalog_count": source_catalog_count,
        "candidate_count": len(exported_candidates),
        "cached_vision_count": cached_hits,
        "uncached_vision_count": len(exported_candidates) - cached_hits,
        "vision_model": vision_model,
        "embedding_model": embed_model,
    }


def _extract_entry_vision(entry: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    """Extract the vision payload from an imported result entry, or None if omitted/skipped."""
    if "vision" in entry:
        raw_vis = entry.get("vision")
        return raw_vis if isinstance(raw_vis, dict) else None
    if any(k in entry for k in _FLAT_VISION_KEYS):
        return entry
    return None


def load_imported_curation_results(
    results_path: Path,
    candidates: List[Dict[str, Any]],
    cache_path: Path,
    *,
    fallback_vision_model: str,
    fallback_embed_model: str,
) -> Dict[str, Any]:
    """Validate an offline Colab GPU results JSON, update ambient_vision_cache.json, and extract embeddings."""
    from echoframe import extract_iphone_album as _eia

    if not results_path.is_file():
        raise FileNotFoundError(f"Colab results file not found: {results_path}")
    payload = json.loads(results_path.read_text(encoding="utf-8"))
    if not isinstance(payload, dict) or payload.get("format") != RESULTS_FORMAT_V1:
        raise ValueError(
            f"Unsupported curation results format in {results_path}: expected {RESULTS_FORMAT_V1!r}, "
            f"got {payload.get('format') if isinstance(payload, dict) else type(payload).__name__!r}"
        )
    raw_results = payload.get("results")
    if not isinstance(raw_results, dict):
        raise ValueError(f"Invalid {RESULTS_FORMAT_V1} payload in {results_path}: 'results' must be an object")

    vision_model = str(payload.get("vision_model") or fallback_vision_model).strip() or fallback_vision_model
    embed_model = str(payload.get("embedding_model") or fallback_embed_model).strip() or fallback_embed_model

    cache = read_json_dict(cache_path)

    vision_map: Dict[str, Dict[str, Any]] = {}
    photo_embeddings: Dict[str, np.ndarray] = {}
    inferred_dim: Optional[int] = None
    imported_vision_count = 0
    cached_hits = 0
    dhash_mismatches: List[str] = []
    cache_dirty = False

    for item in candidates:
        lid = item["local_id"]
        dhash = item.get("dhash_hex") or ""
        ck = f"{vision_model}::{lid}::{dhash}"
        entry = raw_results.get(lid)
        if isinstance(entry, dict):
            entry_dhash = str(entry.get("dhash_hex") or "")
            if entry_dhash and dhash and entry_dhash != dhash:
                dhash_mismatches.append(lid)
                print(
                    f"  [import-warn] dHash mismatch for {lid} (results={entry_dhash} != local={dhash}); ignoring imported entry",
                    file=sys.stderr,
                    flush=True,
                )
                entry = None

        if isinstance(entry, dict):
            raw_vis = _extract_entry_vision(entry)
            if raw_vis is not None:
                norm = _eia.normalize_vision_result(item, raw_vis)
                vision_map[lid] = norm
                if cache.get(ck) != norm:
                    cache[ck] = norm
                    cache_dirty = True
                imported_vision_count += 1
            elif ck in cache:
                vision_map[lid] = _eia.normalize_vision_result(item, cache[ck])
                cached_hits += 1
            else:
                vision_map[lid] = _eia.normalize_vision_result(
                    item,
                    {"ambient_safe": False, "frame_score": 1.0, "channels": [], "display_caption": ""},
                )

            vec = _normalize_unit_vec(entry.get("embedding"))
            if vec is not None:
                if inferred_dim is None:
                    inferred_dim = int(vec.shape[0])
                elif int(vec.shape[0]) != inferred_dim:
                    raise ValueError(
                        f"Inconsistent embedding dimension for {lid}: expected {inferred_dim}, got {vec.shape[0]}"
                    )
                photo_embeddings[lid] = vec
        elif ck in cache:
            vision_map[lid] = _eia.normalize_vision_result(item, cache[ck])
            cached_hits += 1
        else:
            vision_map[lid] = _eia.normalize_vision_result(
                item,
                {"ambient_safe": False, "frame_score": 1.0, "channels": [], "display_caption": ""},
            )

    slide_embeddings: Dict[str, np.ndarray] = {}
    raw_slide_embs = payload.get("slide_embeddings")
    if isinstance(raw_slide_embs, dict):
        for sid, raw_vec in raw_slide_embs.items():
            vec = _normalize_unit_vec(raw_vec)
            if vec is None:
                continue
            if inferred_dim is None:
                inferred_dim = int(vec.shape[0])
            elif int(vec.shape[0]) != inferred_dim:
                raise ValueError(
                    f"Inconsistent slide embedding dimension for {sid}: expected {inferred_dim}, got {vec.shape[0]}"
                )
            slide_embeddings[str(sid)] = vec

    if cache_dirty:
        write_json_atomic(cache_path, cache, sort_keys=True)

    declared_dim = payload.get("embedding_dimensions")
    resolved_dim: Optional[int] = (
        int(inferred_dim)
        if inferred_dim is not None
        else (int(declared_dim) if isinstance(declared_dim, int) and declared_dim > 0 else None)
    )
    return {
        "vision_model": vision_model,
        "embedding_model": embed_model,
        "embedding_dimensions": resolved_dim,
        "vision_map": vision_map,
        "photo_embeddings": photo_embeddings,
        "slide_embeddings": slide_embeddings,
        "imported_vision_count": imported_vision_count,
        "vision_cached_hits": cached_hits,
        "dhash_mismatches": dhash_mismatches,
    }


def index_slides_from_imported_results(
    out_dir: Path,
    slides: List[Dict[str, Any]],
    single_records: List[Dict[str, Any]],
    photo_embeddings: Dict[str, np.ndarray],
    slide_embeddings: Dict[str, np.ndarray],
    *,
    embed_model: str,
    default_dim: Optional[int] = None,
    doc_builder: Optional[Callable[[Dict[str, Any]], str]] = None,
) -> Tuple[int, int]:
    """Write album_embeddings.npz from offline Colab vectors (reusing valid prior vectors & synthesizing diptychs)."""
    from echoframe import extract_iphone_album as _eia

    build_doc = doc_builder or _eia.build_slide_embedding_doc
    path = out_dir / "album_embeddings.npz"
    docs = {s["id"]: build_doc(s) for s in slides}
    lid_by_pid = {rec["id"]: rec["local_id"] for rec in single_records}

    imported_dim: Optional[int] = None
    for vec_map in (slide_embeddings, photo_embeddings):
        if vec_map:
            imported_dim = int(next(iter(vec_map.values())).shape[0])
            break
    expected_reuse_dim = imported_dim or (int(default_dim) if default_dim and default_dim > 0 else None)

    vectors, existing_dim = load_reusable_slide_vectors(
        out_dir,
        docs,
        embed_model=embed_model,
        doc_builder=build_doc,
        expected_dim=expected_reuse_dim,
    )

    # Pass 1: apply explicit slide embeddings and single-photo imported embeddings
    for slide in slides:
        sid = slide["id"]
        if sid in slide_embeddings:
            vectors[sid] = slide_embeddings[sid]
        elif slide.get("kind") == "single":
            lid = lid_by_pid.get(slide.get("photo_id") or sid)
            if lid and lid in photo_embeddings:
                vectors[sid] = photo_embeddings[lid]

    # Pass 2: synthesize diptych embeddings from both newly imported photo_embeddings AND reused vectors[mid]
    for slide in slides:
        if slide.get("kind") != "diptych":
            continue
        sid = slide["id"]
        if sid in slide_embeddings:
            continue
        members = slide.get("member_ids") or []
        member_vecs: List[np.ndarray] = []
        for mid in members:
            lid = lid_by_pid.get(mid)
            mvec = photo_embeddings.get(lid) if lid else None
            if mvec is None:
                mvec = vectors.get(mid)
            if mvec is not None:
                member_vecs.append(mvec)
        if len(member_vecs) == len(members) and member_vecs:
            if len({int(v.shape[0]) for v in member_vecs}) == 1:
                combined = np.sum(np.stack(member_vecs), axis=0)
                norm = float(np.linalg.norm(combined))
                if norm > 0.0:
                    vectors[sid] = (combined / norm).astype(np.float32)

    if imported_dim is not None:
        actual_dim = imported_dim
    elif vectors:
        actual_dim = int(next(iter(vectors.values())).shape[0])
    elif default_dim and default_dim > 0:
        actual_dim = int(default_dim)
    elif existing_dim and existing_dim > 0:
        actual_dim = existing_dim
    else:
        actual_dim = EMBEDDING_DIMENSIONS

    vectors = {sid: v for sid, v in vectors.items() if v.shape[0] == actual_dim}
    count = write_slide_vectors(path, list(docs), vectors, default_dim=actual_dim)
    return count, actual_dim
