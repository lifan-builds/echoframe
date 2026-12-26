#!/usr/bin/env python3
# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 lifan-builds. EchoFrame; Section 7 attribution terms in ATTRIBUTION.md.
"""Automated background sync of exported `Ambient Mix` JPEGs into Amazon Photos via `fmu`.

Uses `faster-mac-use` (`mode="extension"`, `🤖 Agent` Chrome tab group, zero focus/cursor theft)
to upload any pending JPEGs in `data/export/amazon_photos_delta/` directly into the dedicated
`Ambient Mix` album in Amazon Photos. Verify membership before recording each batch.
"""

from __future__ import annotations

import argparse
from collections import Counter
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import time
from typing import Any, Dict, Optional

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from echoframe.export_amazon_photos import (  # noqa: E402
    DEFAULT_ALBUM_DIR,
    DEFAULT_DELTA_DIR,
    DEFAULT_EXPORT_DIR,
    DEFAULT_SYNC_STATE,
    export_amazon_photos_bundle,
    write_json_atomic,
)

PROFILE_PATH = Path.cwd() / "private" / "profile.json"
_PROFILE = json.loads(PROFILE_PATH.read_text(encoding="utf-8")) if PROFILE_PATH.is_file() else {}
DEFAULT_AMAZON_ALBUM_ID = os.environ.get("AMAZON_ALBUM_ID") or _PROFILE.get("amazon_album_id") or ""
DEFAULT_ALBUM_TITLE = os.environ.get("AMAZON_ALBUM_TITLE") or _PROFILE.get("amazon_album_title") or "Ambient Mix"


def resolve_fmu_bin(explicit: Optional[Path] = None) -> Path:
    if explicit and explicit.is_file():
        return explicit
    found = shutil.which("fmu")
    if found:
        return Path(found)
    raise FileNotFoundError("fmu CLI not found on PATH (install faster-mac-use)")


def run_fmu_json(fmu_bin: Path, payload: Dict[str, Any], timeout: int = 45) -> str:
    proc = subprocess.run(
        [str(fmu_bin), json.dumps(payload)],
        capture_output=True,
        text=True,
        timeout=timeout,
        check=False,
    )
    if proc.returncode != 0:
        raise RuntimeError(f"fmu failed ({proc.returncode}): {(proc.stderr or proc.stdout).strip()[:300]}")
    return proc.stdout


def eval_in_chrome_tab(fmu_bin: Path, url: str, js_expr: str, timeout: int = 45) -> str:
    code = (
        f'const tab = await cua.createBrowserTab("chrome", {json.dumps(url)}, '
        '{"sessionName": "🤖 Agent", "reuseExisting": true}); '
        f"return await tab.evaluate({json.dumps(js_expr)});"
    )
    return run_fmu_json(fmu_bin, {"mode": "extension", "code": code}, timeout=timeout).strip()


class AlbumTab:
    """Read the virtualized album grid in the same background tab as the uploader."""

    def __init__(self, fmu: Path, url: str, title: str):
        self.fmu = fmu
        self.url = url
        self.title = title
        code = f'const tab = await cua.createBrowserTab("chrome", {json.dumps(url)}, {{reuseExisting: false}}); return JSON.stringify(tab.id);'
        raw = run_fmu_json(fmu, {"mode": "extension", "code": code})
        self.tab_id = json.loads(raw.splitlines()[-1])

    def run(self, code: str) -> str:
        source = f"const tab = await cua.getTab({json.dumps(self.tab_id)});\n" + code
        return run_fmu_json(self.fmu, {"mode": "extension", "code": source}, timeout=75)

    def evaluate(self, expr: str) -> Any:
        raw = self.run(f"return await tab.evalValue({json.dumps(expr)});")
        if not raw.strip():
            raise RuntimeError("Amazon Photos returned no confirmation. Batch still pending.")
        return json.loads(raw.splitlines()[-1])

    def members(self) -> dict[str, str]:
        # Amazon recycles thumbnail nodes while scrolling. Count distinct remote IDs,
        # not DOM elements or filenames (replacements can share a filename).
        url = f"{self.url}?echoframe_sync={time.time_ns()}"
        self.run(f'await tab.goto({json.dumps(url)}).waitFor({{selector: ".album-head .album-count"}}, 20000);')
        header = self.evaluate("""JSON.stringify({
          url: location.origin + location.pathname,
          title: document.querySelector(".album-head h1").innerText.trim(),
          count: document.querySelector(".album-head .album-count").innerText
        })""")
        if header["title"] != self.title or header["url"].rstrip("/") != self.url:
            raise RuntimeError(f"Could not confirm Amazon Photos destination {self.title!r}.")
        expected = int(header["count"].split()[0].replace(",", ""))
        items = {}
        top = 0
        while top is not None and len(items) < expected:
            page = self.evaluate("""(async (top) => {
              const items = new Map();
              for (let i = 0; i < 16; i++) {
                window.scrollTo(0, top);
                await new Promise(resolve => setTimeout(resolve, 250));
                for (const el of document.querySelectorAll('.thumbnail-selection-link button.selector')) {
                  let fiber = el[Object.keys(el).find(k => k.startsWith('__reactFiber'))];
                  while (fiber && !fiber.memoizedProps?.model) fiber = fiber.return;
                  const model = fiber?.memoizedProps.model;
                  if (model?._id && model._name) items.set(model._id, model._name);
                }
                if (window.scrollY + innerHeight >= document.scrollingElement.scrollHeight - 1) {
                  top = null;
                  break;
                }
                const next = window.scrollY + Math.floor(innerHeight * 0.75);
                if (next <= top) throw new Error("Album grid stopped scrolling");
                top = next;
              }
              return JSON.stringify({top, items: Array.from(items)});
            })(""" + str(top) + ")")
            items.update(page["items"])
            top = page["top"]
        if len(items) != expected:
            raise RuntimeError(f"Incomplete Amazon album scan ({len(items)}/{expected} items).")
        return items

    def upload(self, files: list[str], timeout: int) -> None:
        self.run(f'await tab.upload("input.uploader-file-selector", {json.dumps(files)});')
        deadline = time.monotonic() + timeout
        while not self.evaluate("""JSON.stringify(!!document.querySelector(
            'button.uploader-status-completed-add-to-album:not(:disabled)'))"""):
            if time.monotonic() >= deadline:
                raise TimeoutError("Amazon upload did not finish. Batch still pending.")
            time.sleep(2)
        self.run('await tab.click({selector: "button.uploader-status-completed-add-to-album"})'
                 '.waitFor({selector: "button.album-select .album-title"}, 15000);')
        picked = self.evaluate("""((title) => {
          const matches = Array.from(document.querySelectorAll("button.album-select"))
            .filter(b => !b.disabled && b.querySelector(".album-title")?.textContent.trim() === title);
          if (matches.length !== 1) return JSON.stringify(null);
          matches[0].click();
          return JSON.stringify(title);
        })(""" + json.dumps(self.title) + ")")
        if not picked or picked != self.title:
            raise RuntimeError(f"Could not select exactly one album named {self.title!r}. Batch still pending.")


def sync_delta_to_amazon_photos(
    album_dir: Path = DEFAULT_ALBUM_DIR,
    export_dir: Path = DEFAULT_EXPORT_DIR,
    delta_dir: Path = DEFAULT_DELTA_DIR,
    sync_state_path: Path = DEFAULT_SYNC_STATE,
    amazon_album_id: str = DEFAULT_AMAZON_ALBUM_ID,
    album_title: str = DEFAULT_ALBUM_TITLE,
    fmu_bin: Optional[Path] = None,
    poll_timeout_sec: int = 420,
    batch_size: int = 80,
) -> Dict[str, Any]:
    """Only checkpoint files newly observed in the target album after selection."""
    if batch_size <= 0 or not album_title.strip():
        raise ValueError("Provide a positive batch size and a nonempty album title.")
    summary = export_amazon_photos_bundle(album_dir, export_dir, delta_dir, sync_state_path)
    state = json.loads(sync_state_path.read_text(encoding="utf-8"))
    album_id = amazon_album_id or state.get("amazon_album_id")
    if not album_id:
        raise ValueError("Pass --amazon-album-id <ID> or set AMAZON_ALBUM_ID.")
    url = f"https://www.amazon.com/photos/album/{album_id}"
    tab = AlbumTab(resolve_fmu_bin(fmu_bin), url, album_title)
    try:
        members = tab.members()
        exported = state["exported_files"]
        synced = state["amazon_synced_sha256"]
        if state.get("amazon_album_id", album_id) != album_id:
            synced.clear()
        state.update(amazon_album_id=album_id, amazon_album_url=url)
        missing = sorted(exported.keys() - set(members.values()))
        for name in missing:
            synced.pop(name, None)

        def checkpoint() -> list[str]:
            pending = [name for name, rec in exported.items() if synced.get(name) != rec["export_sha256"]]
            state["pending_amazon_upload_files"] = pending
            state["summary"]["pending_amazon_upload_count"] = len(pending)
            write_json_atomic(sync_state_path, state)
            return pending

        pending = checkpoint()
        for name in pending:
            if not (delta_dir / name).exists():
                shutil.copy2(export_dir / name, delta_dir / name)
        uploaded = 0
        for start in range(0, len(pending), batch_size):
            chunk = pending[start:start + batch_size]
            tab.upload([str((delta_dir / name).resolve()) for name in chunk], poll_timeout_sec)
            deadline = time.monotonic() + poll_timeout_sec
            while True:
                time.sleep(2)
                current = tab.members()
                added = {current[key] for key in current.keys() - members.keys()}
                absent = sorted(set(chunk) - added)
                if not absent:
                    break
                if time.monotonic() >= deadline:
                    raise TimeoutError(f"Amazon album missing new slides: {', '.join(absent)}. Batch still pending.")
            members = current
            synced.update({name: exported[name]["export_sha256"] for name in chunk})
            checkpoint()
            for name in chunk:
                (delta_dir / name).unlink()
            uploaded += len(chunk)
    finally:
        tab.run("await tab.close();")

    counts = Counter(members.values())
    lost = sorted(exported.keys() - counts.keys())
    if lost:
        for name in lost:
            synced.pop(name, None)
            shutil.copy2(export_dir / name, delta_dir / name)
        checkpoint()
        raise RuntimeError(f"Slides disappeared during sync: {', '.join(lost)}. Staged for retry.")
    stale = sorted(name for name, count in counts.items() if name not in exported or count > 1)
    if stale:
        print(f"[amazon-sync] Review stale or duplicate album slides: {', '.join(stale)}", flush=True)
    summary.update(state["summary"])
    return {
        "uploaded": uploaded, "album_id": album_id, "album_url": url,
        "status": "review_stale" if stale else ("synced" if uploaded else "up_to_date"),
        "missing_before_sync": missing, "stale_slides": stale, "export_summary": summary,
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--album-dir", type=Path, default=DEFAULT_ALBUM_DIR)
    parser.add_argument("--export-dir", type=Path, default=DEFAULT_EXPORT_DIR)
    parser.add_argument("--delta-dir", type=Path, default=DEFAULT_DELTA_DIR)
    parser.add_argument("--sync-state", type=Path, default=DEFAULT_SYNC_STATE)
    parser.add_argument("--amazon-album-id", default=DEFAULT_AMAZON_ALBUM_ID)
    parser.add_argument("--album-title", default=DEFAULT_ALBUM_TITLE)
    args = parser.parse_args()

    res = sync_delta_to_amazon_photos(
        album_dir=args.album_dir,
        export_dir=args.export_dir,
        delta_dir=args.delta_dir,
        sync_state_path=args.sync_state,
        amazon_album_id=args.amazon_album_id,
        album_title=args.album_title,
    )
    print(json.dumps(res, indent=2), flush=True)


if __name__ == "__main__":
    main()
