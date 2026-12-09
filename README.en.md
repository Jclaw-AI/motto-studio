<p align="center">
  <img src="docs/brand/hero.png" alt="Motto Studio — A browser-based tool that turns a novel or an idea into a vertical AI short drama." width="100%">
</p>

<p align="center"><b>A browser-based tool that turns a novel or an idea into a vertical AI short drama.</b></p>

<p align="center">
  <a href="https://github.com/Jclaw-AI/motto-studio/actions/workflows/ci.yml"><img alt="CI" src="https://img.shields.io/github/actions/workflow/status/Jclaw-AI/motto-studio/ci.yml?branch=main&style=for-the-badge&label=CI&labelColor=0A0D14&color=00D2FF"></a>
  <a href="LICENSE"><img alt="License" src="https://img.shields.io/badge/License-Apache_2.0-2E5BFF?style=for-the-badge&labelColor=0A0D14"></a>
  <a href="https://apirouter.jp/register?utm_source=github&utm_medium=readme&utm_campaign=motto-studio"><img alt="Powered by APIRouter" src="https://img.shields.io/badge/Powered_by-APIRouter-2E5BFF?style=for-the-badge&labelColor=0A0D14"></a>
  <a href="https://jclawai.net"><img alt="JClawAI" src="https://img.shields.io/badge/JClawAI-open_source-00D2FF?style=for-the-badge&labelColor=0A0D14"></a>
</p>

<p align="center"><a href="README.md">日本語</a> · <b>English</b> · <a href="#quick-start">Quick start</a> · <a href="https://jclawai.net">jclawai.net</a></p>

## Made with Motto Studio

Motto Studio is the production tool behind **[motto](https://mottoplay.com/?utm_source=github&utm_medium=readme&utm_campaign=motto-studio)**, a Japanese short-drama streaming service. The dramas made with it are streaming on motto today.

- **10,000+ members** and **1,000,000+ total plays**
- Romance, suspense, period drama, horror, coming-of-age and more

<a href="https://mottoplay.com/?utm_source=github&utm_medium=readme&utm_campaign=motto-studio"><img src="docs/showcase.jpg" alt="Dramas streaming on motto (weekly top ranking)" width="100%"></a>

<p align="center"><a href="https://mottoplay.com/?utm_source=github&utm_medium=readme&utm_campaign=motto-studio"><b>▶ Watch on motto — mottoplay.com</b></a></p>

## What it does

- **Episode by episode from a source text**: give it a novel (.txt, .md, or an Aozora Bunko .zip). The AI splits it into episodes, writes the script, generates character and location images and a video for each beat, then joins them with subtitles, BGM and transitions.
- **Watch and fix**: pause the player, write what to fix, and only that beat is regenerated. Each fix is stacked as a new "round"; earlier rounds stay available.
- **AI checks before moving on**: every generated video is checked against the script by an AI reviewer and regenerated with a revised prompt if it fails. You can compare the reviewer with your own star ratings.
- **Swappable frameworks**: the chain of steps from script to video prompts is packaged as a "framework". Pick a version, or write and upload your own ([docs/フレームワークの作り方.md](docs/フレームワークの作り方.md)).
- **Batch production**: queue works from the source library and let the production line build them one by one, handing finished episodes to a publisher.
- **AI assistant**: discuss and edit the script and settings with an AI in the work page.
- **Team use**: login, teams, change history, cost reports, and admin pages (AI accounts, video endpoint, enabled models).
- **MCP server**: `python -m motto_studio mcp` lets other AI tools drive the app.

## Highlights

- **Bring your own API**: language models via OpenAI- or Anthropic-compatible APIs, images via an OpenAI-compatible Images API, and videos via the OpenAI Videos API shape. APIRouter is the default endpoint; change `base_url` to use the official APIs or your own server.
- **Pluggable video backends**: the backend is chosen by the endpoint prefix (e.g. `openai:`). Point `MOTTO_BACKENDS` at a Python file with `submit` and `poll` to connect any API or your own GPU inference server.
- **Queue with a concurrency limit**: videos are sent `MOTTO_VIDEO_PARALLEL` at a time; admin priority jobs go first, and batch jobs rotate between works so one work cannot hog the queue.
- **Failures are classified and recorded**: moderation refusals get a rewritten prompt, network errors are retried after a wait, and every failure is logged and counted by reason on the overview page.
- **Full mock mode**: `--mock` runs the whole pipeline with fake assets and no API calls. Tests use fake endpoints too, so they need neither keys nor network.
- **Encrypted secrets**: API keys entered in the admin pages are stored encrypted, and only their last characters are shown.

## Quick start

Requirements: Python 3.11+, [ffmpeg](https://ffmpeg.org/), Japanese fonts (Noto Sans CJK / Noto Serif CJK, used for subtitles and captions).

```bash
git clone https://github.com/Jclaw-AI/motto-studio.git
cd motto-studio
python3 -m venv .venv && . .venv/bin/activate
pip install -r requirements.txt
cp .env.example .env          # set OPENAI_API_KEY etc.
python -m motto_studio serve
```

Your browser opens http://127.0.0.1:8770/.

To try the flow without API keys, use mock mode (works are stored separately in `projects_mock/`):

```bash
python -m motto_studio serve --mock
```

### Docker

```bash
cp .env.example .env
docker compose up -d          # http://localhost:8770/
```

See [docker/README.md](docker/README.md) for details.

## API settings

Write them in `.env`, or enter them in the admin tabs "AI" and "供給元とモデル" (providers and models) (admin values win). The main ones are below; see [.env.example](.env.example) for all.

| Variable | Description | Default |
|---|---|---|
| `OPENAI_API_KEY` / `OPENAI_BASE_URL` | OpenAI-compatible API key and endpoint (language models, images, videos) | `https://apirouter.jp/v1` |
| `ANTHROPIC_API_KEY` / `ANTHROPIC_BASE_URL` | Anthropic-compatible API key and endpoint | `https://apirouter.jp` |
| `MOTTO_AI_PROVIDER` | Default provider for language models (`openai` or `anthropic`) | `openai` |
| `MOTTO_ASSIST_MODEL` etc. | Model per role (assistant, script, prompts, checks, review, images) | admin default |
| `MOTTO_VIDEO_BASE_URL` / `MOTTO_VIDEO_API_KEY` | Send videos to a different endpoint | same as the OpenAI-compatible account |
| `MOTTO_VIDEO_PARALLEL` | Videos generated in parallel | `4` |
| `MOTTO_BACKENDS` | Your own video backends (module names or .py files, comma-separated) | none |

Endpoints used:

- Language models: `POST /chat/completions` (OpenAI-compatible) or `POST /v1/messages` (Anthropic-compatible)
- Images: `POST /images/generations`, `POST /images/edits`
- Videos: `POST /videos`, `GET /videos/{id}`, `GET /videos/{id}/content`

Seedance 2.0 Fast, Kling 3.0 and Wan 2.7 are registered as video models, each with its own prompt style (how reference images and dialogue are written). Add more with `MOTTO_VIDEO_MODELS`.

## Powered by APIRouter

All AI APIs used to develop, test and demo this repository are provided by [APIRouter](https://apirouter.jp/register?utm_source=github&utm_medium=readme&utm_campaign=motto-studio): language models, image generation and editing, and video generation with a single key.

APIRouter is run by the team behind JClawAI. Motto Studio works with any OpenAI- or Anthropic-compatible API, so you can use the official APIs or other compatible services as they are.

## Video backends

### Your own inference server

If your server exposes the same three endpoints as the OpenAI Videos API, set its address and key in `.env`.

```bash
MOTTO_VIDEO_BASE_URL=http://127.0.0.1:9000/v1
MOTTO_VIDEO_API_KEY=
```

| Endpoint | Request | Response |
|---|---|---|
| `POST /videos` | multipart: `model`, `prompt`, `seconds`, `size` (e.g. `720x1280`), `input_reference` (storyboard or reference images) | `{"id": "...", "status": "queued"}` |
| `GET /videos/{id}` | — | `{"status": "queued" / "in_progress" / "completed" / "failed", "progress": 0-100, "error": ...}` |
| `GET /videos/{id}/content` | — | the finished mp4 |

Only the first reference image is sent by default. If your endpoint accepts several, turn on the `video.extra_refs` setting in the admin page.

### Plugins for other APIs

Connect a different API with a single Python file:

```python
PREFIX = "mine:"          # endpoints with this prefix go to this backend
RID_PREFIX = "mine-"      # prefix of request IDs

def submit(endpoint, args):   # args: prompt, duration, aspect_ratio, resolution, reference_images (local paths)
    return "mine-123"         # request ID

def poll(endpoint, rid):      # None while running, {"video": {"url": ...}} when done
    ...
```

```bash
MOTTO_BACKENDS=/path/to/mine.py
```

`download`, `cancel`, `configured` and others are optional. Read secrets such as keys or cookies from environment variables instead of writing them in the file, and follow the terms of service of whatever you connect to.

## Publishers and webhooks

- **Publishers** decide where finished episodes go. Built in: `local` (writes to `publish/` in the work folder) and `webhook` (POST to `MOTTO_PUBLISH_WEBHOOK`). Load your own with `MOTTO_PUBLISHERS`.
- **Progress webhook**: set `MOTTO_PROGRESS_WEBHOOK` to receive a JSON POST whenever the queue changes. With `MOTTO_PROGRESS_WEBHOOK_SECRET`, requests are signed with `X-Motto-Signature` (HMAC-SHA256).

## Costs

Images, videos and language models are billed per use by your API provider. An episode of 2-3 minutes has roughly 15-25 beats, and regenerations cost extra. Try the flow with `--mock` first, then make a single episode and check it before going further. The admin tab "費用の集計" (cost report) shows spending per work and per user (enter unit prices in the "価格" tab).

## Known limitations

- Video models differ in supported durations, sizes and number of reference images. Values the endpoint does not accept are rejected.
- Character consistency relies on reference images and prompts and is not perfect. Regenerate beats that look off with "ここを直す".
- Burning in subtitles needs ffmpeg with libass and Japanese fonts.
- No end-card video or thumbnail badge images are bundled. To use them, provide your own and set `MOTTO_ENDCARD` and `MOTTO_BADGE_DIR` in `.env` (nothing is added otherwise).
- Before exposing the app on the internet, create users so that login is required, and run it behind an HTTPS reverse proxy with `--proxy`.
- Do not create videos of real people, works or brands, or copies of other people's footage. Follow the terms of each API for generated content. Use public-domain source texts or texts you have rights to.

## Tests

```bash
pip install pytest
python -m pytest -q
```

## Contributing

Issues and pull requests are welcome. See [CONTRIBUTING.md](CONTRIBUTING.md).
For questions and chat, join the [JClawAI community](https://jclawai.net).

## License

[Apache-2.0](LICENSE). Licenses of bundled third-party files are listed in [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md).

---

<a href="https://jclawai.net">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="docs/brand/logotype-dark-bg.svg">
    <img alt="JClawAI" src="docs/brand/logotype.svg" width="140">
  </picture>
</a>

JClawAI is an open-source community for AI developers and app builders in Japan. We publish the tools we use in our own work. → [jclawai.net](https://jclawai.net)
