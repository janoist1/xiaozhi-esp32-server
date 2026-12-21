# Mikrobi board (household prototype)

The private admin panel's **Tábla** tab shows one link per known robot. Anyone with the link can view that board. Keep it private. Rotating the link disconnects current viewers and invalidates the previous URL. Tokens live in `data/admin/board.json`. Scenes and the replay log stay in memory.

Set the public origin of the HTTP listener (normally port 8003 behind the tunnel) in `data/.config.yaml`. Without it the link uses the admin request's scheme and host, which may be private.

```yaml
board:
  public_base_url: https://robot.example.org
selected_module:
  Intent: function_call
```

- Public GET `/board/{token}`, assets `/board/static/board.js` and `/board/static/board.css`, WebSocket `/board/{token}/live`. Keep token paths out of proxy logs.
- Private GET `/api/boards` returns device, name, URL and an SVG QR code per row. Without Segno, `qr` is null. POST `/api/boards/rotate` accepts `{"device":"aa:bb:cc:dd:ee:ff"}` with the usual JSON and `X-Robi-Admin: 1` headers.

## Voice and wire contract

`board_show({"ops":[{"op":"clear"},{"op":"text","id":"title","text":"Törtek"}]})` accepts only operations. The authenticated robot connection starts a board session and supplies the device and turn. The tool queues a validated batch without waiting for paint. A spoken preamble yields RECORD. A silent call, unavailable viewer, invalid batch or busy board yields REQLLM.

Each WS text message carries one `{v:1,session,seq,turn,ops}` frame. The only viewer messages are `{"v":1,"resume":0}` (or the last applied sequence) and `{"v":1,"ack":1}` after paint. Use 1–12 operations per batch, at most 8 KiB, four batches per second and 120 per session. Clear goes first. IDs upsert within their original type.

Supported operations are clear, text, markdown, math, shape, svg, diagram, image, quiz and highlight. Vector assets are `pizza4` (clockwise from upper right), `halves` (right first), `tenframe` (reading order) and `line10` (0–10). Parts start at 1. The raster manifest is empty, so image requests currently fail validation.

## Standalone demo

From the repository root, with the server dependencies available, run

```sh
cd main/xiaozhi-server && python3 tools/board_demo.py --port 8013
```

The script binds only to 127.0.0.1 and prints an ephemeral URL. The first viewer starts the fixture and four more steps spaced 1.5 seconds apart. Restart the script for a fresh walkthrough.
