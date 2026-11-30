# epis-bot

A Discord Bot made for King's Raid mobile game

Game data in `kingsraid-data/` is supplied by a Git submodule, with SPRK as the default and optional versions per command. Initialize it with `git submodule update --init --recursive`.

## You can get

- Heroes's information, skills, perks, books, uws, uts, sws, splashart, visual splashart, costumes.
- Artifacts's information, Bosses's information and skills.
- New tweets from [@kingsraid_msg](https://x.com/kingsraid_msg) and official [KING's RAID RE:VERSE Steam announcements](https://store.steampowered.com/news/app/3689540).
- King's Raid Guide from KR Encyclopedia (the bot need to be in the server).
- Softcap and other things.
- GM commands for sprk testers in one configured channel, e.g. `gm world-boss protianus 48` to force a World Boss.

## Installations

### Requirements

- Python 3.12 (tested).
- Discord Bot's Token from [Discord Developers](https://discord.com/developers/applications).

### Installations

1. Create a virtual environment with `python -m venv .venv`. Activate it with `.venv\Scripts\activate` on Windows or `source .venv/bin/activate` on Linux/macOS.
2. Initialize game data with `git submodule update --init --recursive`, then install dependencies with `python -m pip install -r requirements.txt`.
3. Copy `.env.example` to `.env` and set `DISCORD_TOKEN`. On PowerShell: `Copy-Item .env.example .env`; on Linux/macOS: `cp .env.example .env`.
4. Run `python main.py`.

### Environment configuration

All settings come from environment variables. For local development, `settings.py` loads `.env` from the repository root. Variables already supplied by your shell or hosting platform take precedence. Restart the bot after changing settings. `.env` is ignored by Git; `.env.example` contains the documented template.

| Variable                 | Format and default                                                                                                                                                     |
| ------------------------ | ---------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `DISCORD_TOKEN`          | Required Discord bot token.                                                                                                                                            |
| `PREFIX`                 | JSON list of default prefixes; defaults to `["/", "."]`. In `.env`, use `PREFIX='["/", "."]'`. Per-server overrides in `data/prefixes.json` still apply.               |
| `BEARER_TOKEN`           | Optional X API bearer token with user lookup and timeline access for `kingsraid_msg`. Blank disables Twitter polling. Steam needs no API key.                          |
| `STEAM_PROXY_URL`        | Optional HTTP proxy for Steam announcements, e.g. `http://192.168.1.9:1080`. Blank connects directly. Uses the HTTP mode of proxies that support both HTTP and SOCKS5. |
| `GITHUB_REPO`            | Repository to track in `owner/repository` format, e.g. `faberuser/sprk-forge`. Blank disables tracking.                                                                      |
| `GITHUB_BRANCH`          | Exact branch name, e.g. `development`. Blank disables tracking.                                                                                                        |
| `GITHUB_DEPLOY_BRANCH`   | Branch to watch for merged PR deployments, defaults to `main`. Blank disables deployment alerts.                                                                       |
| `GITHUB_DEPLOY_WORKFLOW` | Deployment workflow filename, defaults to `build-and-deploy.yml`. Blank disables deployment alerts.                                                                    |
| `GITHUB_TOKEN`           | Optional for public repositories; recommended for frequent polling. A fine-grained token needs Contents read and Actions read access.                                  |
| `KR_DEFAULT_VERSION`     | Default game dataset, `sprk`. Override per command with the slash `version` option or prefix `--version <name>` or `-V <name>`.                                      |
| `KR_LANGUAGE`            | Default game-data language, `en`, for users without a saved preference.                                                                                                |
| `KRE_GUILD_ID`           | Guide source server ID, as an integer. Defaults to `0` (disabled).                                                                                                     |
| `KRE_CATEGORIES`         | Comma-separated category IDs, e.g. `123456789012345678,234567890123456789`. Blank disables guides.                                                                     |
| `KRE_INVITE`             | Optional invite URL displayed with guides. Blank omits the attribution link.                                                                                           |
| `GM_SERVER`              | sprk private admin listener as `host:port` or URL, e.g. `192.168.1.27:8082`. Not the game port or Cloudflare hostname. Blank disables GM commands.                     |
| `GM_KEY`                 | GM administrator key (`SPRK_GM_KEY` for `gm.py`). Blank disables GM commands.                                                                                          |
| `GM_CHANNEL_IDS`         | Comma-separated channel IDs where `gm` commands run, e.g. `123456789012345678,234567890123456789`. Blank disables GM commands.                                         |
