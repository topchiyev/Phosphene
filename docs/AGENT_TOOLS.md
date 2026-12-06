# Driving Phosphene from an agent: the CLI and the MCP server

Phosphene is one local server (the studio) that the browser page, the Mac app and agent tools all
talk to over the same HTTP API ([`API.md`](API.md)). Two small tools sit on top of it, in `agents/`:

| | what | run it with |
|---|---|---|
| `agents/phosphene_cli.py` | the `phosphene` command: make video / images / speech / music, list jobs, wait, fetch files, status | any `python3` (3.9+, standard library only) |
| `agents/phosphene_mcp.py` | an MCP server (stdio) with the same actions, for Claude Code, Codex or any MCP client | same |

Both are thin layers over `agents/phosphene_client.py`, so they find the studio the same way and say
the same thing when it is not running.

## Connect an agent

The running studio prints the exact line for this install (its own Python and path).
Ask the CLI, which finds the studio whatever port it is on (the Mac app picks a free
one in 8930–8999 at each start; Pinokio uses 8198):

```bash
python3 agents/phosphene_cli.py mcp-config                          # finds the studio itself
cat ~/.phosphene/servers/*.json                                     # or: every running studio, with its port
curl -s http://127.0.0.1:<port>/agents/info | python3 -m json.tool  # the same answer over HTTP, see "agents"
```

Then, for example:

```bash
claude mcp add phosphene -- python3 /path/to/phosphene/agents/phosphene_mcp.py
codex  mcp add phosphene -- python3 /path/to/phosphene/agents/phosphene_mcp.py
```

In the Mac app the studio code lives under `~/Library/Application Support/Phosphene/app/<version>/`;
`/agents/info` gives the quoted path (it has a space in it).

MCP tools: `phosphene_status`, `phosphene_make_video`, `phosphene_make_image`, `phosphene_make_speech`,
`phosphene_make_music`, `phosphene_list_jobs`, `phosphene_wait`, `phosphene_fetch`, `phosphene_stop`.
Renders take minutes: a `make_*` tool queues and returns a job id; `phosphene_wait` blocks up to
`timeout_sec` (default 1500 s) and can be called again.

**Tool titles and labels.** Every MCP tool has a plain title (for example "Make a video clip") and labels that say
whether it only reads or can change things (`readOnlyHint`, `destructiveHint`), so Claude, Codex and agent
directories can show it. Two are marked destructive: `phosphene_stop` cancels the render in progress, and
`phosphene_fetch` replaces a file with the same name in the folder you give it. No tool deletes your files.

## The CLI

```bash
phosphene status
phosphene video "A night ferry crosses a dark harbour in light rain ..." --seconds 5 --out ./clips
phosphene video "..." --engine h3 --quality draft --seconds 10 --wait
phosphene video "..." --image still.png             # image to video (the picture is uploaded first)
phosphene image "a travel poster of a red tram" --n 2 --aspect 3:4 --out ./stills
phosphene jobs ; phosphene wait JOB --out DIR ; phosphene fetch JOB --out DIR ; phosphene stop
phosphene servers                                    # every studio answering on this Mac
```

On `--engine h3`, `--quality` defaults to `draft` and `--seconds` to 5. A quality or length this studio
does not list in `/agents/info` is refused (exit `1`, with the ones it offers) rather than rendered as
some other clip; the MCP `phosphene_make_video` tool does the same.

`--json` on any command gives machine-readable output. Exit codes: `0` ok, `1` the studio refused
or the job failed (its sentence is printed), `2` bad arguments, `3` Phosphene is not running.
(`phosphene` here is `python3 agents/phosphene_cli.py`; alias it as you like.)

## How a tool finds the studio

The studio's port depends on where it runs: **8198** in Pinokio, **8199** for the dev profile, a free
port in **8930–8999** in the Mac app (`PanelProcess.freePort`), anything with `LTX_PORT`. So:

1. `PHOSPHENE_URL`, when set, is used and nothing else.
2. Every studio writes `~/.phosphene/servers/<port>.json` once its listener is bound and removes it
   when it stops (`agent_discovery.py`). A record is trusted only if its pid is alive and the URL
   answers `GET /agents/info` with `"app": "phosphene"`. Newest first.
   `PHOSPHENE_DISCOVERY_DIR` moves the folder; `PHOSPHENE_DISCOVERY=0` turns announcing off.
3. With no record (an older studio): 8198, 8199, then 8930–8999.

Nothing answering: *"Phosphene is not running on this Mac. Start it first: open the Phosphene app,
or press Start on Phosphene in Pinokio."* (CLI exit 3; an MCP tool error, never a crash).

## Free, Pro and licences

The tools add no route and decide nothing. Every request is a request the page itself makes
(`/queue/add`, `/speech/generate`, `/upload`, `/status`, `/file`), so the studio applies the same checks:
what this Mac can run, model licences (HTTP 451 until the person accepts), and what Free and Pro
include. A form cannot carry a Pro speed profile into a job (`make_job` builds `params` from an
allow-list; `test_agent_tools.py` pins it). There is deliberately **no tool that accepts a model
licence**: accepting on someone's behalf is accepting for them, so the person does it once in
Phosphene.

## GET /agents/info

```jsonc
{"app": "phosphene", "api": 1, "url": "http://127.0.0.1:8198", "port": 8198, "pid": 123,
 "version": "5.0.0", "distribution": "pinokio" | "mac-app", "edition": "free" | "pro", "profile": "production",
 "pro": {"active": false, ...},                       // GET /pro/status
 "engines": {"ltx": {"available": true, "qualities": [...]},
             "h3": {"available": false, "qualities": [...], "lengths": ["3s", "5s", "10s", "15s", ...]},
             "speech": {...}, "music": {...}, "image": {...}},
 "outputs_dir": "...",
 "agents": {"cli": "...", "mcp": "...", "python": "...", "mcp_config": {...}, "claude_code": "...", "codex": "..."}}
```

Cheap (no disk walk), safe to poll. Tests: `test_agent_tools.py`.

## Phosphene Ref2VA on macOS

Open **Phosphene Ref2VA** before rendering. The bundled stdio server connects
to this app on loopback port 8299. Its path stays the same after an app update.
To register it once for all projects, run the command from
`GET http://127.0.0.1:8299/agents/info` under `agents.codex`, or use

```bash
codex mcp add phosphene -- /usr/bin/python3 "$HOME/Applications/Phosphene Ref2VA.app/Contents/Resources/agents/phosphene_mcp.py"
```

Start with `phosphene_status`. Its `ref2va` section reports model and adapter
availability. Model installation and licence acceptance stay in Studio.
Supply absolute paths to local files. Studio keeps uploaded copies of
references and recordings, including during H3 checks. No project is required.

| Tool | Use |
|---|---|
| `phosphene_h3_ref2va` | Up to nine pictures, first and last frames, 2–15 seconds of motion reference, and three timed recordings in a 3 or 5 second shot. Use `check_only: true` for memory admission without a render. |
| `phosphene_lip_sync` | Drive LTX or H3 with one recording. LTX can generate a separate sound bed from `scene_prompt` during the same job. |
| `phosphene_add_sound` | Score the selected clip with picture-matched H3 effects. Exports silent picture and a stereo 48 kHz WAV. Listen for unwanted voices. |
| `phosphene_face_fix` | Check the size and frame limits with `check_only: true`, then queue the 2× pass. |
| `phosphene_h3_image` | Generate or edit stills using the MiniMax H3 Image pack. Refuses to substitute another model. |

Example arguments for `phosphene_h3_ref2va`

```json
{
  "prompt": "@image1 says @audio1. Follow the motion of @video1 from @start to @end.",
  "references": ["/path/actor.png"],
  "start_frame": "/path/start.png",
  "end_frame": "/path/end.png",
  "previs": {"path": "/path/motion.mp4", "in": 1, "out": 5},
  "dialogue": [{"path": "/path/line.wav", "in": 0, "out": 2.5, "at": 0.4}],
  "quality": "draft",
  "seconds": 5,
  "seed": 42,
  "separate_audio": true,
  "check_only": true
}
```

Review the verdict and submit with `check_only: false` to queue. File order
defines tag numbers. Source trim and shot offsets are in seconds. Overlapping
lines play together. Verify speaker assignment and lip sync visually.
Use `quality: "high"` for native 1024 × 576 landscape video. For the general
`phosphene_make_video` tool also set `native_size: true`.

Dialogue and Add Sound default to separate audio. A dialogue-only render
delivers silent video. A reference shot without dialogue retains H3 sound.
For picture-matched effects, pass the chosen clip as `video` and describe
its ambience in `prompt` to `phosphene_add_sound`.

Call `phosphene_wait` with the returned `job_id`. For short client timeouts,
poll with `timeout_sec: 15` until `finished` is true. Check `ok` and
`files`. Separate exports identify `silent_video` and, when generated,
`scene_wav`. Upscale only the silent video and retain the WAV from the
source job. Leave both files in Outputs for the user to copy in Finder.
