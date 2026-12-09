# Local Album Server

Covered by `scripts/verify_e2e.py`: boots `echoframe.serve_album` on `127.0.0.1:0` against the demo album, checks `/`, `/gallery`, `/remote`, JSON APIs (`/api/status`, `/api/state`, `/api/album`, `/api/search?q=mountain`), and an `image/jpeg` slide.

Gotchas:
- Run from isolated scratch cwd so repo `private/profile.json` is never read.
- Bind `127.0.0.1` port `0` (ephemeral, no LAN exposure or `:8765` conflict).
