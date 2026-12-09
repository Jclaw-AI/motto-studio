# Motto Studio guide

This is the English guide to Motto Studio: the terms used throughout the app and how to make a drama. The app's screens are in Japanese; the full reference (detailed rules for automatic generation and the long FAQ) is the Japanese help.

## Getting started: from a story to a finished drama

Give Motto Studio the text of a story and the AI writes the script, draws the characters and locations, generates the videos and cuts them into a vertical short drama with subtitles and music. You do three things:

1. **Start**: in "Create" on the left, paste the text into the "Turn a story into a short drama" box or upload a .txt / .md file (or an Aozora Bunko .zip) with "File", keep the default options and press "Start".
2. **Review and fix**: play the episode, pause where something is wrong and press "Fix here". When you have marked everything, send them together; the AI remakes only those parts as a new version.
3. **Finish**: save with "Download" on a version, or send it to a **publisher** that your admin has set up.

Everything in between (script → character and location images → direction and prompts → videos, checked and remade automatically → joined with transitions, subtitles and music) runs on its own, even with the page closed. How long it takes depends on the video API and on how many jobs the server sends at once. To make many dramas, add stories to the "Story library" and let the "Pipeline" make them one after another (sending finished episodes to a publisher automatically is off unless you turn it on).

## Before you start (admins)

- **AI**: register an OpenAI-compatible or Anthropic-compatible API (APIRouter by default) under "AI" in the admin screen — base URL, key and models. Writing, checking and the assistant all use it.
- **Video**: enter the video generation API (APIRouter by default, OpenAI Videos API format) and choose the models: Seedance 2.0 Fast, Kling 3.0 and Wan 2.7. Add your own backend with the `MOTTO_BACKENDS` environment variable.
- **Images**: any OpenAI-compatible Images API.
- **Publishers**: where finished episodes go. The default, "local", writes them to `publish/` in the project folder; a webhook publisher is built in, and you can add your own with `MOTTO_PUBLISHERS`.
- **Costs**: text, image and video generation are billed per use by each API. Enter unit prices in the admin screen to see cost estimates per project and per person.

## How a drama is made

Source story → script → character and location images → direction and prompts (per beat) → videos (checked automatically) → one episode with subtitles and music → review and fix → download / publish

## Planning terms

| Term | Meaning | Where |
|---|---|---|
| **Concept** | Your idea for the story, in your own words. The AI assistant starts from it | The input on the home page; "Concept" on the overview card |
| **Overview** | The design of the story: title, logline (one-line summary), the big promise (the main appeal), synopsis, world, and each episode's synopsis. **Viewers never see it** — anything viewers should know goes into dialogue or narration | "Project overview" card and the top of each episode card |
| **Script** | The body text, structured as scene → beat → shot → line. **This is where you edit.** Seconds, line readings, positions and the reference assets all come from the script | The scene cards opened from "Show/edit script" on each episode card |
| **Screenplay** | An **English export** of the script for people to read (INT./EXT., BEAT N., action, speaker, dialogue). Read-only; to change it, change the script | "Screenplay (English)" on each episode card (copy / save as .txt) |

## Script structure (largest first)

| Unit | Meaning | What it decides |
|---|---|---|
| **Episode** | One video (1–3 minutes). A single-episode project has just one | Title, synopsis, length |
| **Scene** | One continuous place and time | Location, time of day, cast, blocking. These do not change within a scene |
| **Beat** | **One clip that the video model makes in a single run** (a few seconds up to 15, depending on the model). Never spans scenes. Same as BEAT in the screenplay | Seconds, reference images, prompt, video versions. Shown one by one on the production strip |
| **Shot** | **A camera change inside a beat.** Each time slot in the prompt, such as `[0-3s · …]`, is one shot, with one camera setup | Camera (size, angle, movement) and the action and dialogue during it. 1–3 shots per beat |
| **Line** | One line of dialogue or one piece of action | Speaker, dialogue, reading, seconds, English translation |

A beat is the unit of generation; a shot is the unit of camera work. Often one beat is one shot, but a back-and-forth conversation is split into two or three shots inside one beat.

## Shot (just ask, and a video gets made)

On the home page you make **Shot** projects **from a source story** (some frameworks can also start from a concept).

1. **Upload the source**: paste it, click "File", or drop a file onto the box. Plain text (.txt / .md) or an Aozora Bunko .zip. Upload only stories you have the right to use, such as public-domain works.
2. **Choose** the video model, framework, style, format (vertical 9:16 or horizontal 16:9) and **how many episodes to make first** (1, 3, 5 or 10; default 3).
3. Press **"Start"**. The AI reads the story, splits it into episodes, writes each one, makes the characters, locations and props, writes the prompts and generates the videos. You are notified when it is done. Later episodes show as dashed cards in the episode list — click one to make every episode up to it.

### Working with a finished episode

- **Fix here**: pause the video and press it. Pick common fixes (remove extra people, no looking at the camera, move in closer, …) or describe the fix in words, for the whole beat or just one shot. "Send all" remakes those beats.
- **Versions**: every fix adds a new **version** on top. Earlier versions stay watchable and downloadable.
- **BGM**: choose a track per episode from mood categories (with preview), or upload your own (only music you have the right to use). "Project BGM (16 tracks)" picks a set of tracks that fit the story's era and place from the BGM library, and can assign them to sections automatically.
- **Subtitles** are added automatically. "Remake subtitles" rebuilds them from transcription.
- **Like prompt**: insert a short "tap the heart" shot after a chosen beat (saved videos only).
- **Closing cut-in**: pause on the key moment and use it as a short still at the end of the downloaded video.
- **Downloads** follow the current settings (subtitles on/off, speed, BGM).
- **Mark complete** puts a "complete" mark on the episode. You can still fix it afterwards.
- **Human review** (frameworks that include it): the pipeline pauses after each episode so you can judge every beat — keep, trim, fix later, suggest a remake, must remake, or cover with a neighbouring beat.

### Tabs on the project screen

- **Production**: videos, fixes and downloads per episode.
- **Assets**: the characters, locations and props the AI made, and which episodes they appear in.
- **Novel & prompts**: each episode's novel and the generation prompt of every beat.
- **Thumbnail**: make vertical cover images from the title, synopsis, style, main characters and location.
- **Project overview**: title, catch copy, synopses, genre, tags, characters and setting; "Fill with AI" fills only the empty fields.

## Making a drama from a source story

- **The plot stays faithful, the telling becomes a short drama**: the plot, ending, relationships, decisive moments, era and setting are kept, and no facts are added. Episode 1 may open on its outcome and then go back, side characters with the same role may be merged, and side plots that do not serve the main line may be cut. Before any video is made, the script is checked for whether a first-time viewer understands the story; if not, it is rewritten.
- **Any length**: short stories and novels follow the same flow. Long sources are read in parts.
- **Episodes are decided automatically** from the events, and each episode ends at a point that makes you want the next one. Each finished episode is 2 min 30 s to 3 min.
- **Frameworks** decide the steps used to write the story and the shots. Only frameworks that support the chosen video model are listed. See `docs/フレームワークの作り方.md` to write your own.
- The source is stored in the project folder as `original/原作.md`.

## Film Studio

Film Studio builds a film on a canvas of cards — characters, scenes, images and clips — and can export the whole film from its Timeline. See "Film Studio guide" at the top of the help window.

## Accounts, teams and quotas

- **Sign-in**: each person has their own account. Depending on the server's settings, new accounts are added by an admin, need an invite code, or are open to anyone. An invite link looks like `/login?invite=CODE`.
- **Your workspace**: new projects are private. Share one with a team from "…" → "Share with a team" on its card. Team members can open and edit it; only the owner (and admins) can delete it or change who it is shared with.
- **Account page** (user menu → Account): change your name, email and password, see this month's usage and quota, and manage API tokens.
- **Quotas**: an admin can set a monthly limit on spend (USD) and on the number of generations per person. When it is used up, new generations do not start until next month or until an admin raises it.

## Using Motto Studio from other tools (API and MCP)

- Create an **API token** on the Account page. Choose its scopes: **read** (read only), **write** (create, edit, ask the AI, generate — uses your quota), **admin** (admins only). The token is shown once; copy it then.
- **REST API**: send `Authorization: Bearer <token>` to `/api/v1/…`. The full specification is at `/api/v1/openapi.json`.
- **MCP**: connect an MCP client to `/mcp` with the same header. Tools include list/create projects, ask the assistant, generate and check jobs.
- A token can do what you can do, no more. Revoke it on the Account page when you no longer need it.

## Talking with the AI assistant

- Describe what you want in plain words. The assistant proposes, you confirm, and then it writes into the project — changes appear on screen automatically.
- After the script exists, discuss changes freely; when you are happy, press **"Apply all"** to have the agreed changes written in one go.
- The assistant uses the API registered under "AI". It can read and edit the files of this project and run Motto Studio commands that cost nothing (validation, reading and writing beats, checks). Paid generation (images and videos) is requested by the server, not by the assistant.
- Use @ to point at a character, location or card, and / to use a skill.

## Something wrong?

Send it with **"Feedback"** at the bottom of the left navigation. The current screen (project, tab, beat, latest error) is attached automatically.
