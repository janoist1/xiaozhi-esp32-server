# Admin MCP

**Never add port 8098 to the Cloudflare tunnel.** Connect directly to the Pi.
Prefer Tailscale. HTTP carries credentials in clear text on a LAN. Restrict the
port to trusted clients and protect backups.

## Enable

Add the following to the server's persistent `data/.config.yaml` and restart.
In the separate Home Assistant add-on repository, add `8098/tcp: 8098` under
`ports` in the add-on's `config.yaml` and rebuild or reload the add-on.

```yaml
admin_mcp:
  enabled: true
  port: 8098
  allowed_hosts: ["ha-perczel"]
  # allowed_networks: ["100.64.0.0/10", "192.168.1.0/24"]
```

The listener is off by default. `allowed_networks` replaces the loopback, RFC1918,
Tailscale, IPv6 ULA and IPv6 link-local defaults. Only the socket peer counts.
Private IP literals and localhost always pass the Host check. Optional
`allowed_hosts` adds exact, case-insensitive names and defaults to an empty list.
Omit schemes, ports and wildcards. Requests with Origin, CF-Ray,
CF-Connecting-IP, Cdn-Loop or X-Forwarded-For are refused.

First start creates `admin-mcp/token` (0600) under `log.data_dir` (normally
`data`, mapped to `/config`). Delete it and restart to rotate. A damaged or
unreadable token prevents startup. Transfer it privately to the Mac. Supply
`ADMIN_MCP_TOKEN` through the environment of Claude Code. The single quotes
keep the [environment reference](https://code.claude.com/docs/en/mcp#environment-variable-expansion-in-mcp-json)
in the configuration. Use the configured name or the Pi's private IP below.

```sh
export ADMIN_MCP_URL=http://ha-perczel:8098
claude mcp add --transport http robot-admin "$ADMIN_MCP_URL/mcp" \
  --header 'Authorization: Bearer ${ADMIN_MCP_TOKEN}'
```

## Operation

Use `list_robots` for device IDs and household names. Audio requires one live
session with device MCP permission. Speaker `volume` (0–100) is separate from
`post_gain_playback_db`. The current isolated robot policy blocks device MCP.

`get_settings` takes one device or group (household). Defaults are overridden
first by group, then by robot. Pass JSON null to clear a key. Feature patches
merge `humor` and `story_mode` individually. Clear `features` to reset both.
`content_age` is 4–14, default 4. It limits jokes, and riddles only when no
[children's age band](KIDS_MODES.md) applies. `humor` covers jokes and riddles,
not the quiz. Only robots can override the YAML display
name or pin a firmware version. Settings live in `admin-mcp/settings.json`.

[Enable OTA](OTA_SERVER.md) for firmware operations. Changes to `updates_enabled`,
`release_channel` or `pinned_version` apply only those fields to current robots.
Check per-robot errors and repeat the patch after a failure or membership change.
The OTA database controls delivery. When it differs, `get_settings` shows
`applied` alongside the layered value. Assign releases to channels in ingress.

Call `ota_upload_begin` and run its curl command on the Mac beside `release.tar`
with `ADMIN_MCP_URL` set. The raw POST uses the returned private path once,
within five minutes, without the admin bearer. A failed POST consumes the path.
Keep the path out of logs. Upload verifies the signature and leaves assignments
unchanged.

`admin-mcp/audit.jsonl` (0600) records UTC write intents and outcomes with
bounded, redacted arguments. Successful uploads include the version and SHA-256.
One previous 1 MiB file is retained. Writes stop if the intent cannot be recorded.
Access checks that fail go to `rejected.jsonl` (0600), capped at 60 lines per
minute with a suppressed count on the next entry. It retains one previous
64 KiB file. Repair corrupt settings offline and restart.
