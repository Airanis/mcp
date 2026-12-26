# Airanis MCP servers

Small, general [MCP](https://modelcontextprotocol.io) servers for the [Airanis](https://github.com/airanis) harness
(or any MCP client). No GPU, no account, no heavy install: Python, Pillow, vl-convert (charts), python-docx/openpyxl/python-pptx (office),
trafilatura (news).

| Server | Port | Tools | Calls out to |
|---|---|---|---|
| `geo` | 8411 | distance, bearing, destination_point, midpoint, alignment, line_intersection, solar_azimuth | nothing |
| `weather` | 8412 | get_weather (now + up to 16 days) | Open-Meteo |
| `web` | 8413 | search_web, read_page | your SearXNG; the page asked |
| `encyclopedia` | 8414 | search_encyclopedia (Wikipedia, Vikidia for children) | Wikipedia, Vikidia |
| `map` | 8415 | show_map (points and tracks on OpenStreetMap) | OSM tiles (cached) |
| `images` | 8416 | crop, resize, rotate, adjust, blur, add_text, annotate, combine, convert, info, remove_metadata | nothing |
| `chart` | 8417 | create_chart (bar, line, area, scatter, pie, donut, heatmap) | nothing |
| `office` | 8418 | read/edit/write_docx, _xlsx, _pptx | nothing |
| `reading` | 8421 | long_documents, plan/search/read/notes/analyse_document (novels, reports, big PDFs) | your model and embeddings server |
| `news` | 8419 | search_news, read_article, list_news_sources | your SearXNG; your RSS/Atom feeds; the article asked |
| `shopping` | 8422 | show_list, lists, add_items, remove_items, clear_list, usual_items, scan_product, photograph_list, add_barcode | Open Food Facts (barcodes, optional) |
| `music` | 8423 | metronome, show_tablature (ASCII or notes, transposed, another tuning), chord_shapes; shown as widgets | nothing |
| `code` | 8424 | run_python (calculations, CSV and Excel files, charts) | its sandbox, below |
| `create` | 8425 | make_image, read_aloud, make_sound | your own image, voice and sound servers, below |

### The code server and its sandbox
`code` runs nothing itself: it sends the program to `sandbox/`, a container of its own reached through a Unix socket
(docker-compose.example.yml). Ready-made image: `ghcr.io/airanis/sandbox:0.3` (amd64, arm64), of the same version as
the servers' image; start it with the same options as in that file, they are its walls. The sandbox has **no
network**, a read-only system and no privilege; each run has its own account, an empty folder with the files of the
conversation, 60 s, 2 GB, and everything it started is killed at the end. Nothing is kept from one run to the next.
`tools/check-sandbox.sh <servers' container>` checks these walls from the inside: run it after installing. A container
shares the machine's kernel; `runtime: runsc` (gVisor) adds a wall there. Do not give the group to children
(`profiles`), and do not start `sandbox/runner.py` outside of its container.

### Pictures, voices, sounds, videos
`create` makes nothing itself: it asks a model you already run, and is started only when named in `AIRANIS_SERVERS`.
Only the tools whose address is given are offered.

| Tool | Address | Works with |
|---|---|---|
| `make_image` | `CREATE_IMAGE_URL`, `CREATE_IMAGE_API` | `openai` (default): LocalAI and others with that API; `sdwebui`: AUTOMATIC1111, Forge, SD.Next (`--api`); `comfyui` |
| `read_aloud` | `CREATE_SPEECH_URL` | any server with OpenAI's speech API: Kokoro-FastAPI, LocalAI, openedai-speech |
| `make_sound` | `CREATE_SOUND_URL` | ComfyUI, with a workflow for sound or music |
| `make_video` | `CREATE_VIDEO_URL` | ComfyUI, with a workflow for a short MP4 or WebM video |

For ComfyUI, build the workflow there, export it for the API and write `"%prompt%"`, `"%negative%"`, `"%width%"`,
`"%height%"`, `"%seconds%"`, `"%frames%"` and `"%seed%"` where the values go; give the file as `CREATE_IMAGE_WORKFLOW`,
`CREATE_SOUND_WORKFLOW` or `CREATE_VIDEO_WORKFLOW`. Videos last `CREATE_VIDEO_SECONDS` at most (5), at `CREATE_VIDEO_FPS` (16),
and 25 MB. One creation at a time; each shows in "Work in progress", then in the conversation. An image
model has no idea of who is asking: `CREATE_NEGATIVE` only asks it to avoid nudity and gore, it is not a filter. Do not
give this group to children (`profiles`).

## Run

Ready-made image: `ghcr.io/airanis/mcp:0.3` (amd64, arm64). To build it yourself:

    docker build --build-context harness=../harness -t airanis-mcp .
    docker run --rm -e AIRANIS_SERVERS=geo,weather -p 8411:8411 -p 8412:8412 \
        -e GEO_MCP_HOST=0.0.0.0 -e WEATHER_MCP_HOST=0.0.0.0 airanis-mcp

`python -m airanis_servers` runs the servers listed in `AIRANIS_SERVERS` (default: all) in one process, each on its
port; `python -m airanis_servers.<name>` runs one. Each server reads `<NAME>_MCP_HOST`, `_PORT`, `_TRANSPORT`
(`sse`, the default, or `http`) and `_TOKEN` (a bearer token the client must send). See `docker-compose.example.yml`.

Then, in harness.toml:

    [mcp.weather]
    url = "http://127.0.0.1:8412/sse"
    profiles = ["user", "child"]

    [texts]
    dirs = ["/path/to/airanis-mcp/texts"]     # French names and descriptions of the tools (texts/fr.toml)

## Files and pictures

`map`, `chart` and `images` do not publish anything: their pictures go in the tool's answer
(`McpService.file`), and the harness keeps them in the person's Creations and shows them under the answer.

`images` works on the picture the person sent with the message, or the last one a tool made in the same answer: the
harness fills its `images_base64` parameter, which the model never sees. Positions are in percent of the picture.
Metadata (GPS position, camera) is removed from everything it gives back.

`office` works the same way with whole files: the harness fills its `files` parameter with the documents the client
sent in the request's `files` ({name, type, data}) and those tools made during the answer; the model names one by its
file name. An edit never changes the original: the new version (report-v2.docx…) goes to the Creations.

`reading` gets long texts the same way (a `.txt`/`.md` file in `files`, e.g. the text a client extracted from a book):
it indexes each one once per person (the harness gives a key of the caller in `airanis_user`), splits it into
chapters, searches it by keywords and by meaning, and prepares a reading note per chapter in the background when no
conversation is being answered (`READING_ACTIVITY_URL`: the harness's `/activity`).

## Servers that keep data

`shopping` has no database: its lists are documents of the Airanis store and what was bought a memory, both under its
own name and for the person calling, through the harness (`airanis_mcp.Data`). Allow it in harness.toml:

    [mcp.shopping]
    url = "http://127.0.0.1:8422/sse"
    data = true                               # the harness gives its tools a signed grant (airanis_data)
    profiles = ["user", "child"]

`SHOPPING_GROUP=family`: the members of that group (as the identity provider says) share their lists; the others
keep their own. Adding by voice is the assistant's ordinary chat ("add milk"); scanning asks the person's app to open
its barcode scanner (`McpService.ask`), the code coming back in the next message. `SHOPPING_PRODUCTS_URL` (Open Food
Facts by default; empty: never call out) names scanned products, and the name is kept for the next scan.

## Settings

| Variable | Server | |
|---|---|---|
| `AIRANIS_LANG` | all | `en` (default) or `fr`: the few words a server writes itself (days, months, sky) |
| `SHOPPING_GROUP` | shopping | a group whose members share their lists (e.g. `family`); empty: everyone has their own |
| `SHOPPING_PRODUCTS_URL` | shopping | product lookup by barcode, `{code}` in it (Open Food Facts by default); empty: none |
| `AIRANIS_DATA_URL` | shopping | the harness as this server reaches it, when not the address the harness gives (`[mcp_data] url`) |
| `SEARXNG_URL` | web | your SearXNG instance, with the JSON format enabled; without it, only read_page |
| `SEARXNG_SAFESEARCH` | web | `0`, `1` or `2`: run a second instance with `2` for children's profiles |
| `ENCYCLOPEDIA_LANG` | encyclopedia | wikis' language (default `AIRANIS_LANG`) |
| `MAP_TILES`, `MAP_TILE_CACHE` | map | tile server (default OpenStreetMap: light use only, respect its tile policy) and cache folder |
| `CHART_MAX_ROWS` | chart | default 2000 |
| `NEWS_FEEDS` | news | RSS/Atom feeds, comma-separated or a file with one per line (read when asked, cached 10 min) |
| `READING_DB`, `READING_LLM_URL`, `READING_LLM_MODEL`, `READING_EMBED_URL`, `READING_EMBED_MODEL`, `READING_ACTIVITY_URL`, `READING_KEEP_DAYS` | reading | database, Ollama-compatible model and embeddings, the harness's /activity, days a document unused is kept (90) |
| `NEWS_TIMEZONE` | news | for "today", "yesterday"… (default UTC) |
| `CREATE_IMAGE_MODEL`, `CREATE_IMAGE_STEPS`, `CREATE_NEGATIVE`, `CREATE_SPEECH_MODEL`, `CREATE_SPEECH_VOICE`, `CREATE_IMAGE_KEY`, `CREATE_SPEECH_KEY`, `CREATE_SOUND_KEY` | create | model, steps (sdwebui, 25), what to avoid, voice, bearer tokens of those servers |
| `HTTPS_PROXY` | all | honoured for outgoing calls |

`read_page` and `read_article` only read public addresses (no localhost, private networks or other ports, redirects checked
again), so neither the model nor a page it reads can reach your local services.

## Tests

    pip install -r ../harness/requirements.txt -r requirements.txt pytest
    pytest

## Changelog

The changes of all the services: [CHANGELOG.md](https://github.com/Airanis/harness/blob/main/CHANGELOG.md) in harness.

## Disclaimer

Airanis is free software made by an individual, provided "as is", without warranty of any kind, as its
[license](LICENSE) states (sections 7 and 8). You run it, and you are responsible for how you use it.

- **An AI can be wrong.** Check important information, above all medical, legal or financial. Never rely on it in an
  emergency.
- **Third-party APIs.** With one, your messages go to that provider, under its terms and at your expense, with your own
  API key. Anonymization reduces what is sent; it is not infallible. The `child` profile is refused when the model is a
  third-party API.
- **Not affiliated.** Names such as Claude, Anthropic, OpenAI, Google or Android belong to their owners and are cited
  only to describe compatibility. Airanis is neither affiliated with nor endorsed by them.

Privacy: <https://airanis.org/legal.html#app-privacy>.

## License

Apache-2.0, see LICENSE and NOTICE.
