# epis-bot

A Discord Bot made for King's Raid mobile game

Game data in `kingsraid-data/` is supplied by a Git submodule, with SPRK as the default and optional versions per command. Initialize it with `git submodule update --init --recursive`.

## You can get

- Heroes's information, skills, perks, books, uws, uts, sws, splashart, visual splashart, costumes.
- Artifacts's information, Bosses's information and skills.
- New tweets from [@kingsraid_msg](https://x.com/kingsraid_msg) and official [KING's RAID RE:VERSE Steam announcements](https://store.steampowered.com/news/app/3689540).
- King's Raid Guide from KR Encyclopedia (the bot need to be in the server).
- Softcap and other things.
- GM commands for sprk testers in one configured channel, e.g. `gm world-boss protianus 48` to force a World Boss, `gm conquest battle [guild]` to open Guild Conquest's battle now (optionally registering a guild; `gm conquest apply [<n>h]` reopens registration, `gm conquest auto` returns to the weekly calendar), `gm guild-reset <guild> [all|raid|conquest]` to restore a guild's Guild Raid/Conquest bosses to full HP, and `gm guild-ticket <raid|conquest> <amount> <account ID | username | guild:<name or ID>>` to add Guild Raid tickets or Conquest keys to a player or every member of a guild, and `gm shakmeh-ticket <amount> <target>` / `gm eclipse-ticket <amount> <target>` for Devourer Shakmeh tickets and Eclipse keys (same targets; may go past the normal cap).
- New-member verification: a timed English test, typed reading questions and a rules/install quiz before members see the server.
- Game accounts linked to Discord: verified members create, link and delete their sprk accounts with `/account`, or the same commands as `e.account <verify|create|link|list|delete|reset-password>`. The prefix commands that take a password, ask for confirmation or show accounts answer with a button only that member can press, which opens the same private form or reply.
- Player surveys answered in Discord, with a reward mailed to the member's game account; see [Surveys](#surveys).
- In-game events as Discord scheduled events: festivals, the Challenge Raid boss and the World Boss of one game server, with banners, added, updated and removed as the game changes.
- `e.say [#channel] <text>` for members with Manage Server: post as the bot, with Discord markdown and line breaks kept as typed, or from an attached `.md`/`.txt` file (longer text is split into several messages). `e.say-edit <message link> <new text>` (or with a file attached) edits a message the bot posted. Neither ever pings.
- `e.summarize <count>` (or `/summarize`) for members with Pin Messages: an AI summary of the channel's latest messages, 1000 at most, bots' messages left out. The messages are sent to Google's Gemini API, which on the free tier may use them to improve Google's products. Needs `GEMINI_API_KEY`.
- `e.honeypot on [#channel] [#log-channel]` for members with Manage Server: a trap for hacked accounts that post scam links everywhere. After you confirm, the bot posts a warning there, then bans anyone who sends a message in it and deletes what they sent in the server in the last hour. Bots and moderators (Manage Server, Manage Messages, Pin Messages, Timeout, Kick or Ban Members, unless @everyone has it) are left alone. `e.honeypot off [#channel]` turns it off. The bot needs Ban Members and a role above the members'.
- `e.clear-invites` for members with Manage Server: delete every invite link of the server after confirming with a button. The bot needs Manage Server too; the vanity URL is left alone.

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
| `GITHUB_TOKEN`           | Optional for public repositories; recommended for frequent polling (with a token, merges are checked every minute and live deploy progress every 15 s; without one, both every 5 minutes). A fine-grained token needs Contents read and Actions read access. |
| `KR_DEFAULT_VERSION`     | Default game dataset, `sprk`. Override per command with the slash `version` option or prefix `--version <name>` or `-V <name>`.                                      |
| `KR_LANGUAGE`            | Default game-data language, `en`, for users without a saved preference.                                                                                                |
| `KRE_GUILD_ID`           | Guide source server ID, as an integer. Defaults to `0` (disabled).                                                                                                     |
| `KRE_CATEGORIES`         | Comma-separated category IDs, e.g. `123456789012345678,234567890123456789`. Blank disables guides.                                                                     |
| `KRE_INVITE`             | Optional invite URL displayed with guides. Blank omits the attribution link.                                                                                           |
| `GM_SERVER`              | sprk private admin listener as `host:port` or URL, e.g. `192.168.1.27:8082`. Not the game port or Cloudflare hostname. Blank disables GM commands.                     |
| `GM_KEY`                 | GM administrator key (`SPRK_GM_KEY` for `gm.py`). Blank disables GM commands.                                                                                          |
| `GM_CHANNEL_IDS`         | Comma-separated channel IDs where `gm` commands run, e.g. `123456789012345678,234567890123456789`. Blank disables GM commands.                                         |
| `BOT_CHANNEL_IDS`        | Comma-separated bot channel IDs, e.g. a bot-spam channel. Some prefix commands (`e.account`) only work there: elsewhere the message is deleted and a short notice points there. Blank allows any channel; `/account` works anywhere. |
| `BALANCE_URL`            | Address of the krinfo website whose balance board the bot posts from, e.g. `https://krinfo.net`. Blank disables it; see [Balance board](#balance-board). |
| `BALANCE_BOT_KEY`        | Key shared with that website's `BALANCE_BOT_KEY`, at least 32 characters. Blank disables the posts. |
| `VERIFY_GUILD_ID`        | Server where new members must pass verification. Blank disables it.                                                                                                    |
| `VERIFY_MEMBER_ROLE_ID`  | Role given on passing; every channel except the verification channel should need it. Blank disables verification.                                                    |
| `VERIFY_LOG_CHANNEL_ID`  | Optional channel for pass/fail reports with scores, answer times and every question with the member's answer. Blank disables reports.                                                                           |
| `VERIFY_PHRASE`          | Phrase mode: when set, **Start verification** opens a box asking for this phrase (hide it in the rules, e.g. "if you understand, type *i understand*") and gives the role when it matches; capitals, spaces and punctuation don't matter. No test, thread or cooldown, but blocks and `VERIFY_MIN_ACCOUNT_AGE_DAYS` still apply, and wrong phrases are reported in the log channel. Blank (default) runs the test. Run `verify panel` again after switching so the panel's text matches. |
| `VERIFY_QUESTIONS_PATH`  | Private question bank, defaults to `data/verify/questions.json`. Never commit it; see [New-member verification](#new-member-verification).                            |
| `VERIFY_ENGLISH_PASS`    | Pass mark for the English part, in percent; defaults to `60`.                                                                                                          |
| `VERIFY_RULES_PASS`      | Pass mark for the rules and install part, in percent; defaults to `60`.                                                                                                |
| `VERIFY_ENGLISH_QUESTIONS` | English questions per test, drawn at random from the bank; defaults to `10`. `0` turns this part off, and a number above the bank's size asks all of them. At least one part must stay on.                                                                                         |
| `VERIFY_RULES_QUESTIONS` | Rules questions per test, drawn at random; defaults to `10`. `0` turns this part off, and a number above the bank's size asks all of them.                                                                                                          |
| `VERIFY_QUESTION_SECONDS` | Time for each question, at least `10`; defaults to `30`.                                                                                                              |
| `VERIFY_TYPED_PASS`      | Pass mark for the typed-answer part, in percent; defaults to `60`. |
| `VERIFY_TYPED_QUESTIONS` | Typed-answer questions per test, drawn at random; defaults to `10`. `0` turns this part off, and a number above the bank's size asks all of them. The part is also skipped when the bank has no `typed` list. |
| `VERIFY_TYPED_SECONDS`   | Time for each typed-answer question, at least `15`; defaults to `60`. |
| `VERIFY_QUESTION_IMAGES` | `1` (default) shows each question as a picture with light noise and slightly uneven letters, so it can't be copied as text and text-recognition tools misread it; `window` shows it as an animated GIF that plays the question a few words at a time, so a screenshot catches only a few words; its first frame has no words, so Copy Image, and chatbots given the GIF, get no question; `0` shows plain text. |
| `VERIFY_THREAD_KEEP_MINUTES` | Minutes a finished test's private thread stays, so the member can read the result; defaults to `10`. |
| `VERIFY_MIN_ACCOUNT_AGE_DAYS` | Minimum Discord account age before testing; defaults to `30`.                                                                                                     |
| `VERIFY_COOLDOWN_HOURS`  | Wait after each failure, e.g. `24,72,168`; the last value repeats for later failures.                                                                                 |
| `GAME_SERVERS`           | JSON list of game servers for `/account`, e.g. `[{"name": "Grinding", "address": "192.168.1.27:8082", "key": "..."}]`: each server's private GM listener and `SPRK_GM_KEY`, plus an optional `"max_accounts"`: accounts per member on that server. Blank uses `GM_SERVER` and `GM_KEY` as one server. Needs verification. |
| `GAME_MAX_ACCOUNTS`      | Game accounts per member on servers whose `GAME_SERVERS` entry has no `"max_accounts"`. Default 2. |
| `EVENTS_GUILD_ID`        | Discord server where in-game events are shown as scheduled events. Blank disables them. |
| `EVENTS_SERVER`          | Game server the events follow: a `name` from `GAME_SERVERS`. Blank uses the first one. |
| `EVENTS_POLL_MINUTES`    | Minutes between checks of the game's events, 5 to 1440. Default 30. |
| `SHAME_CHANNEL_ID`       | Optional public Hall of Shame channel for new game bans; see [Game accounts](#game-accounts). Blank disables it. |
| `SHAME_STAFF_CHANNEL_ID` | Optional staff-only channel for the same bans with the accounts and members each one reached, and for security alerts. Blank disables it. |
| `SHAME_ALERT_KINDS`      | Security flag kinds posted to the staff channel, comma separated; defaults to `honeypot,decoy`, and `none` turns alerts off. |
| `TITLE_ROLES`            | `1` gives linked members a coloured role for the title they wear in the game; see [Title roles](#title-roles). Default `0`. |
| `TITLE_SERVERS`          | Names from `GAME_SERVERS` whose titles count for title roles, comma separated, e.g. `Grinding`. Blank uses all of them. |
| `TITLE_ROLES_BELOW`      | ID of the role new title roles are placed below. Blank uses the bot's own role. |
| `SURVEY_REWARD_SERVERS`  | Names from `GAME_SERVERS` that pay survey rewards, comma separated, e.g. `Grinding`. Blank uses all of them; see [Surveys](#surveys). |
| `GEMINI_API_KEY`         | [Gemini API key](https://aistudio.google.com) for `summarize`. Blank disables the command. |
| `SUMMARY_MODEL`          | Gemini model that writes the summaries; defaults to `gemini-3.5-flash-lite`. |

## Balance board

The bot posts from the private balance board on [krinfo](https://github.com/faberuser/krinfo#balance-board) and pings who is needed: reviewers for new changes, the author when someone asks for changes or finds a problem, owners when a change is approved, and testers when it's on the test server. Posts have buttons to vote, comment and edit, and stay up to date with votes made on the website. The website checks every press against that person's role there.

Set `BALANCE_URL` and `BALANCE_BOT_KEY` (the same key on both sides, made with `openssl rand -hex 32`), restart, then enter the channel's ID on the board's **Members** page. The bot needs View Channel, Send Messages and Embed Links in it. In that channel, `balance` shows everything in progress; elsewhere the command is ignored.

When `GITHUB_DEPLOY_BRANCH` is `testing`, the bot also marks changes as in test after a successful deployment. It sends the board the pull requests that were deployed, including earlier ones whose own deployment failed. The board marks an approved change when a description or commit names its revision, such as `theo-r3`, or a commit starts with its name, such as `feat: theo s2 30%`. This doesn't need the `merges` announcements, but for a private repository `GITHUB_TOKEN` also needs Pull requests read access.

## New-member verification

Members press **Start verification** in the verification channel, and the bot opens a private thread only they and moderators can see: English questions first, then reading questions answered by typing a normal message in the thread, then questions about the server rules and install guide. Each question is timed, and the answer order is shuffled. Passing every part gives the member role. The thread is locked when the test ends and deleted `VERIFY_THREAD_KEEP_MINUTES` later; the log channel gets the scores with the whole test, every question and answer, as an attached text file. Failing shows only the scores, never which answers were wrong, and starts a cooldown that grows with each failure. The next test skips the parts already passed: failing the rules part means retaking only that part, and failing the first part means taking all of them. `verify reset` keeps the parts passed; `verify revoke` and `verify block` clear them. Passes, cooldowns and blocks are kept per Discord account, so leaving and rejoining changes nothing; a member who passed gets the role back on rejoining.

### Setup

1. In the [Developer Portal](https://discord.com/developers/applications), enable **Server Members Intent** for the bot. The bot asks for it once verification is configured and won't connect without it.
2. Give the bot **Manage Roles** and move its role above the member role. In the verification channel, give the bot **Create Private Threads**, **Send Messages in Threads** and **Manage Threads**, and give members **Send Messages in Threads** (they don't need Send Messages or Create Threads there). **Message Content Intent** must be on in the Developer Portal, so the bot can read typed answers.
3. Make every channel except the verification channel (and, if members should read them first, the rules and install channels) require the member role. Setting the server's verification level to **Highest** (verified phone number) also makes alternative accounts costlier.
4. Set `VERIFY_GUILD_ID`, `VERIFY_MEMBER_ROLE_ID` and optionally `VERIFY_LOG_CHANNEL_ID`, then restart.
5. Upload the question bank (below), then run `verify panel` in the verification channel.

### The question bank

The questions and answers are private: they are not in this repository or the Docker image (which copies only the files `.dockerignore` lists), so testers can't look them up. Write the bank following [verify-questions.example.json](verify-questions.example.json): an `english` list and a `rules` list, each question with a unique `id`, the `question`, 2 to 5 `choices`, and the `answer`, written as one of the choices (capitals don't matter). An optional `source` is shown under the question as a credit line, e.g. `Text: Simple English Wikipedia, CC BY-SA 4.0` for adapted Wikipedia passages. Keep your copy at `data/verify/questions.json`, which Git ignores.

An optional `typed` list adds a part between English and rules where members type each answer instead of choosing one, usually about a short passage shown in the question. A typed question has no `choices`; it is right when the answer either matches one of its `answers` exactly (capitals, spaces and punctuation ignored), or holds at least one word from **every** group in `keywords` and none of the words in `reject` (e.g. `"keywords": [["mother", "mom", "mum"]], "reject": ["father"]` accepts "his mom drove him"). A plural `s` still matches. Questions with the same `group` (the same passage) are never asked in one test. Keep `reject` to words a right answer wouldn't use. The moderator log shows what each member typed.

With the Docker deployment, put it on the host at `/root/epis-bot/data/verify/questions.json` (the bot's data folder, see [Docker data folder](#docker-data-folder)), readable by the bot's user:

```sh
scp questions.json root@<host>:/root/epis-bot/data/verify/questions.json
ssh root@<host> 'chown 10001:10001 /root/epis-bot/data/verify/questions.json && chmod 600 /root/epis-bot/data/verify/questions.json'
```

Then run `verify reload` in the server; no restart is needed. If the file is invalid, the bot says why and keeps using the questions it loaded before.

### Moderator commands

Members with Manage Roles in the verification server can use `verify panel`, `verify status <user>`, `verify stats [days]` (pass rates of all finished tests, or of the last few days, with a chart of which part tests failed in and of passes and failures over time), `verify pass <member>`, `verify revoke <member>`, `verify reset <user>` (clear failures, cooldown and block), `verify block <user>` and `verify reload`. Records are kept in `data/verify/state.sqlite3`.

When turning verification on in a server that already has members, run `verify grant-existing` once: it shows how many members would get the role, and with `e.verify grant-existing true` gives it to everyone already there (not bots or blocked users) and records them as verified. It respects Discord's rate limits, so a few thousand members take a while; progress is posted in the channel. Run it again to retry anyone it missed.

## Game accounts

Verified members (with the member role) manage their sprk accounts with `/account` or the same commands as `e.account …`; everything they see is private to them:

- `/account create <server>` and `/account link <server>` open a form for a username and password. Creating works while public registration is closed; linking needs the account's password.
- `e.account verify <code>` (what SprkLauncher and the Android app tell players to type; `/account verify <code>` works too) confirms the code SprkLauncher or the Android app shows when a game server has `SPRK_DISCORD_CHECKS=1`: signing up in the launcher or the app, or signing in with a newer account that isn't linked yet. It creates or links that account for the member, and the launcher or app then signs in by itself. The bot tries each server in `GAME_SERVERS` until one knows the code. Players with an old account can also link it by choice with the launcher's **Link to Discord** button (**Link an account to Discord** in the Android app), which shows the same kind of code. The prefix command deletes the member's message at once, since whoever confirms a code first gets the link, then answers in the channel briefly and sends the account details by DM. With `BOT_CHANNEL_IDS` set, the `e.account` commands only work in those channels (and their threads).
- `/account list` shows their accounts on every server, free slots, and when a deleted account's slot frees up.
- `/account delete <server> <username>` deletes an account and its save after a confirmation.
- `/account reset-password <server> <username>` opens a form for a new password for one of their linked accounts; no old password is needed, since the link proves the account is theirs. The account is signed out everywhere (launcher and game). Needs a game server with the `password` action.

Each game server allows `max_accounts` accounts per member (default `GAME_MAX_ACCOUNTS`, 2) and holds a deleted account's slot for `SPRK_DISCORD_SLOT_HOLD_DAYS` (default 7); servers count separately. Members who leave the Discord server, are blocked with `verify block` or have their pass taken away with `verify revoke` are suspended on every server, and unsuspended when they return or pass verification again (`verify reset` lifts a block but not a revoke: they still need to pass); the bot also re-checks every 30 minutes, for changes it missed while offline.

Suspensions and missing links only refuse logins once a game server runs with `SPRK_DISCORD_CHECKS=1`. Only new players need a link: accounts that already existed when the server first ran this feature never do (they can still link, and are then suspended like anyone else if they leave). `/account-admin status` shows both counts.

Every minute the bot also sends each game ban (`gm.py ban` on a game server) to every other game server in `GAME_SERVERS`: each follows the chain from the same devices and Discord members (accounts on those devices, accounts linked to those members, their devices and members, and so on) and sends back anything new it finds, until no server finds more, so a cheater is banned everywhere at once. Unbanning on any game server lifts the ban on all of them. A game ban of an account linked to a member also bans that member from the Discord server within a minute, with a reason starting `sprk game ban`; when the game ban is lifted or runs out, and no other game server still bans them, the bot lifts that Discord ban. It never lifts a ban a moderator made by hand. This needs the bot's **Ban Members** permission, with its role above the member's.

With `SHAME_CHANNEL_ID` set, each new game ban is also posted there within a minute (the Hall of Shame): the game nickname and username of the account the ban was made on, the Discord member linked to it, the reason, the game server and how long the ban lasts, and the rest of the chain the ban reached on every game server: the accounts on the same devices or Discord members (nickname and username, with the game server when it's another one, and why the chain reached it: the same device, the same PC's hardware such as its motherboard, or the same Discord account, and as which account) and the other Discord members linked to them. Sharing a ban with the other game servers finishes after it is posted, so the bot updates the post as they ban more of the chain. `SHAME_STAFF_CHANNEL_ID` gets the same post with the case and account IDs and its account, device and member counts. A ban that came from another game server is posted once, by the server where it was made. When a ban is lifted or runs out, the public post is deleted and the staff post is marked lifted. IP addresses, locations and device IDs are never posted. On first start the bot begins with the next ban and doesn't post older ones. The game servers need the `shame` GM action (sprk-forge `/cheat/ban`); the bot needs **Send Messages** and **Embed Links** in both channels.

The staff channel also gets security alerts within a minute: each new game-server security flag of a kind in `SHAME_ALERT_KINDS` (by default `honeypot`, a decoy server route only a cheater calls, and `decoy`, a client decoy that was changed), one post per account, with the route or decoy, the account and its Discord member, and the account's open weight toward a ban wave. Alerts never ban anyone: review and ban with `gm.py security-review` and `ban-wave`, which are delayed on purpose so a cheater can't tell what was caught. Keep the staff channel private for the same reason. This needs the `flag-feed` GM action.

Moderators (Manage Roles) have `/account-admin`: `list <user>`, `whois <server> <username>`, `exempt <server> <username> <reason>` for moderator and test accounts that should skip the Discord checks, `unexempt`, and `status`.

`/account` and `/account-admin` are the bot's only slash commands besides the general ones: after deploying, the bot owner runs `e.sync` (or `e.sync global`) once so Discord shows them. The `gm` and `verify` commands are prefix commands only (`e.gm …`, `e.verify …`).

### Title roles

With `TITLE_ROLES=1`, a member linked to a game account gets a role with the name, colour and icon of the title they wear in the game, within a minute. If they have several accounts, on any of the servers in `TITLE_SERVERS` (all of `GAME_SERVERS` when blank), the title they put on **last** counts, so members choose what Discord shows by equipping it. Taking that title off shows the one another account still wears; wearing none removes the role. Banned accounts and suspended members show nothing.

The four weekly rank 1 titles (Titanfall, Arena Champion, Victory Sovereign and Velkazar's Doom) are shown apart from other members in the member list and leave with the title when the week ends. The bot makes those four roles when it starts; every other title role is made when someone first wears the title and deleted after a week without anyone wearing it (sooner when the server nears Discord's limit of 250 roles).

The bot needs **Manage Roles**, with its role above the title roles. It places each new role once, below `TITLE_ROLES_BELOW`; you can move the roles afterwards. A member's name takes the colour of their highest coloured role, and they are listed under their highest separately shown role, so put title roles below staff roles to keep those as they are. Title roles have no permissions and can't be mentioned, and only the bot should give them: it removes one given by hand. The bot never touches a role it didn't make; it keeps their IDs in `title_roles.json` beside the question bank. Turning `TITLE_ROLES` off leaves the roles as they are; delete them by hand if you no longer want them.

Names, colours and icons come from the game server (sprk-forge's `server/tables/TitleCatalog.json` and `TitleIcons/`), so a new or changed title needs no change to the bot: it updates the roles it already made within a minute, and undoes a name, colour or separate listing changed by hand in Discord. Icons need a Discord server with role icons (boost level 2); without them, or with a game server that sends none, roles have only a name and colour. Discord shows the icon of a member's highest role that has one, next to their name. If servers disagree, the first one in `TITLE_SERVERS` (or `GAME_SERVERS`) counts; a title in no server's list gets no role, and while no server sends a list the roles stay as they are. The game servers need the `discord` action of sprk-forge's `/cheat/title`; servers without it count as wearing no titles.

### In-game events

With `EVENTS_GUILD_ID` set, the bot shows what the game server lists as current and upcoming (this and next week's Challenge Raid and World Boss, and festivals starting within a week) as scheduled events, and checks for changes every `EVENTS_POLL_MINUTES`. Give the bot **Create Events** in that Discord server.

Names, texts, times and banners all come from the game server (sprk-forge `/cheat/events` and `/cheat/event-banner`; see "Discord events" in its `server/README.md`), so new events and bosses need no bot update. The bot only touches events it created. If a moderator deletes one of them, it stays deleted for that run. While the game server is unreachable nothing changes. The record of created events is `data/events/scheduled.json`.

## Surveys

Verified members answer surveys in Discord and get the reward by mail in the game. Surveys need the verification settings; rewards also need `GAME_SERVERS`.

Members with Manage Server in the verification server use:

1. `e.survey example`: sends an example file to edit.
2. `e.survey create` with the edited file attached: checks it, including the reward on every reward server, and gives the survey a number.
3. `e.survey post <id> [#channel]`: posts the survey with its button.
4. `e.survey results <id>`: sends you a summary and a CSV of every answer by DM. `e.survey list` shows how many answered.
5. `e.survey close <id>`: stops answers (`open` allows them again). Members who finished can still get their reward.

A created survey can't be changed; create a new one instead. The file is JSON:

- `title`, and optionally `description`.
- `questions`: 1 to 50, each with `text`, `type` and optionally `"required": false`. Types: `choice` (one of `options`), `multiple` (several of `options`), `scale` (`from` and `to`, optionally named with `low` and `high`) and `text` (`"long": true` for a large box).
- `reward` (optional): `gem` (rubies), `items` such as `["ITEM_CODE:5"]`, or both. `label` is what members are told they get, required with items. `days` is how long the mail can be claimed (30 by default); `title` and `content` are the mail's text.

Each member answers once, and members are told that the team sees their answers with their Discord name. Every page is saved, so they can stop and press the button again later.

The reward is paid once per member on **each** server in `SURVEY_REWARD_SERVERS` (all of `GAME_SERVERS` when blank), to a linked account that has entered the game. A member with several accounts on a server picks one. Without an account, or when a server can't be reached, they press the survey's button again later. The game server keeps its own record, so nobody is paid twice, even after deleting an account. The game servers need the `discord` and `check` actions of sprk-forge's `/cheat/mail`; `survey create` refuses a reward while a listed server lacks them.

Surveys, answers and rewards are kept in `data/surveys/surveys.sqlite3`.

## Docker data folder

`docker-compose.yml` mounts the host folder `/root/epis-bot/data` (override with `BOT_DATA_DIR`) at `/app/data`. It holds the log, prefixes, announcement state and the verification bank and records. The bot runs as user `10001`, so create the folder with that owner before the first start:

```sh
mkdir -p /root/epis-bot/data/verify
chown -R 10001:10001 /root/epis-bot/data
```

Earlier versions kept this data in the named volume `bot-data`. Copy it over before switching, or the bot loses its prefixes and may announce old Steam, X and GitHub posts again. Stop the stack, find the volume (Portainer prefixes the stack name, e.g. `epis-bot_bot-data`), then:

```sh
docker volume ls | grep bot-data
docker run --rm -v <stack>_bot-data:/from -v /root/epis-bot/data:/to alpine sh -c 'cp -a /from/. /to/ && chown -R 10001:10001 /to'
```

Deploy the updated stack, check the bot, then remove the old volume with `docker volume rm <stack>_bot-data`.
