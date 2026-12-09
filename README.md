# FactCheckTheirGrift

Follows a list of X accounts and fact-checks each new post with Claude (Opus 5.5 with web search and web fetch). Every analysis is written to a SQLite database and a Markdown file, and comes with a drafted reply and quote post. The drafts wait on a review page until you post them, either through the X API or through X's own composer.

Each analysis records:

- the claims the post makes or implies, each marked true, false, misleading, missing context, unverifiable or opinion, with sources
- what the post leaves out that changes its meaning
- the narrative it is selling, and to whom
- the fears, news events, prejudices or people it uses to get reach
- bigotry, when the post demeans or stereotypes people for who they are, with the specific words or framing
- whether it singles out a private individual (a teacher, a nurse, a parent)
- a verdict and a confidence level, and whether a public reply is warranted

When a post is accurate, or is opinion with nothing factual to correct, the analysis is still logged and no reply is drafted for posting.

## How a post moves through

1. Every `POLL_SECONDS` (default 300) the bot asks X for posts newer than the last one it saw from each account. Reposts are skipped; replies are skipped unless `INCLUDE_REPLIES=true`.
2. Video posts are transcribed on the box with faster-whisper (CPU), so the spoken words are checked as well as the caption.
3. Claude gets the post text, linked URLs, the quoted post, the transcript and up to four images. It searches and reads sources, then returns the analysis through a strict tool schema.
4. The result goes to `data/factcheck.sqlite3` and `data/log/<date>/<account>-<post id>.md`.
5. The review page lists it under **To review**. You read the analysis, edit the drafts (a counter shows X's weighted length), then:
   - **Save and post through the API**: posts the quote post, then the reply, then up to three follow-up replies under it with the sources. Needs the X user-context keys.
   - **Reply in X composer** / **Quote in X composer**: opens x.com with the text filled in, so you post it yourself.
   - **Skip**.

## Why posting is not automatic by default

`POST_MODE=review` holds every draft for a person to approve. This is deliberate:

- X's automation rules allow automated replies only to users who opted in, and X's developer guidelines say an app whose AI writes and posts replies needs X's approval first. An account that auto-replies to someone else's posts is likely to be restricted or suspended, which ends the project.
- A fact-check can be wrong. The drafts say in public that someone's post is false or bigoted; a person should read the sources before that goes out under their name.
- Many of these posts single out private people. The prompt tells Claude never to name or locate them, and the review step is the check that it did not.

`POST_MODE=auto` exists for the case where X approves the app. In that mode only analyses with `should_respond`, high confidence, at least one source, and a verdict of false, misleading or missing context (or bigotry present) are posted without review. Everything else still waits.

The bot posts a quote post rather than a plain repost: a repost would push the original to your followers with no correction attached.

## Costs

- X API reads are pay-per-use: X's pricing page lists $0.005 per post returned. An account posting 50 times a day costs well under $10 a month to follow. Writes are billed separately; check the Developer Console.
- Claude: one fact-check is one to a few requests with up to `MAX_SEARCHES` web searches. Expect somewhere around $0.20 to $0.60 per post on Opus 5.5; the token and search counts are stored with each analysis (`usage_json`, and `factcheck check` prints them), so measure before relying on that range. `DAILY_ANALYSIS_LIMIT` (default 60) caps the daily spend; posts past the cap wait in **Queued**.
- `CLAUDE_MODEL=claude-sonnet-5-5` costs about half as much per token. Opus is the default because the research and the judgment calls are the whole product.

The host only runs the poller, the review page and speech-to-text, all on CPU. Small local models are not good enough for this kind of research, so the fact-checking itself runs on the Claude API.

## Setup

You need:

1. An X developer app (developer.x.com) with pay-per-use credits. Copy its **Bearer token** for reading. For posting through the API, give the app Read and write permission and generate the **API key and secret** and an **Access token and secret** for the account that will post.
2. A Claude API key from console.anthropic.com.

Local run:

```bash
cp .env.example .env
```

```bash
uv venv -p 3.12 && uv pip install -e '.[dev,transcribe]'
```

```bash
.venv/bin/factcheck run
```

The review page is at http://127.0.0.1:8799. Set `REVIEW_PASSWORD` before binding it to anything other than localhost; the app refuses to start otherwise.

Check one post without following anyone:

```bash
.venv/bin/factcheck check https://x.com/<account>/status/<id>
```

`--post-json file.json` takes a saved X API v2 response instead of fetching, which needs no X credentials.

### Docker

```bash
docker build -t factcheck-their-grift .
```

```bash
docker run -d --name factcheck --env-file .env -v factcheck-data:/data -p 127.0.0.1:8799:8799 factcheck-their-grift
```

### BoxPilot

`boxpilot/factcheck-their-grift.yaml` is the catalog manifest (validated against BoxPilot's schema). Pushing a `v*` tag that matches the version in `pyproject.toml` runs `.github/workflows/image.yml`, which tests and publishes `ghcr.io/aes256afro/factcheck-their-grift:<version>`. The manifest then goes into the BoxPilot repository's `catalog/` by pull request, and the app installs from its card. BoxPilot generates the review password and session secret; you enter the Claude and X keys on the card.

## Settings

All settings are environment variables; `.env.example` lists them with comments.

| Variable | Default | Meaning |
|---|---|---|
| `WATCH_ACCOUNTS` | | X usernames to follow, comma separated |
| `ANTHROPIC_API_KEY` | | Claude API key |
| `CLAUDE_MODEL` / `CLAUDE_EFFORT` | `claude-opus-5-5` / `high` | Model and effort level |
| `MAX_SEARCHES` | 8 | Web searches allowed per fact-check |
| `X_BEARER_TOKEN` | | Reading posts |
| `X_API_KEY`, `X_API_SECRET`, `X_ACCESS_TOKEN`, `X_ACCESS_TOKEN_SECRET` | | Posting through the API (optional) |
| `POST_MODE` | `review` | `review` or `auto` (see above) |
| `POST_QUOTE` / `POST_REPLY` | true / true | Which of the two drafts get posted |
| `POLL_SECONDS` | 300 | Seconds between polls (minimum 60) |
| `BACKFILL` | 0 | Posts per account to check on the first poll |
| `INCLUDE_REPLIES` / `INCLUDE_QUOTES` | false / true | Which kinds of post to check |
| `DAILY_ANALYSIS_LIMIT` | 60 | Fact-checks per UTC day |
| `TRANSCRIBE_VIDEO` / `WHISPER_MODEL` | true / `small` | Speech-to-text for video posts |
| `HOST` / `PORT` | 127.0.0.1 / 8799 | Review page address |
| `REVIEW_PASSWORD` / `SESSION_SECRET` | | Review page sign-in |
| `DATA_DIR` | `data` | Database, Markdown log and models |

## Limits

- Claude sees a video's preview image and its transcript, not its frames. A clip whose point is visual can be misread; the analysis says when it could not verify something.
- Speech-to-text needs `faster-whisper` and `ffmpeg` (both in the container image). Without them, video posts are checked from the caption and preview image only.
- Replies to an account that limits who can reply fail with a 403; the error is recorded on the analysis and the quote post still goes out. Retrying never posts the same quote or reply twice.
- Replies longer than 280 weighted characters need X Premium, so drafts are kept under 270.

## Development

```bash
.venv/bin/python -m pytest -q
```

The tests use a scripted stand-in for the Claude client and the X API, so they need no keys and spend nothing.
