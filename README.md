# tg-lookup

A skill and read-only Python 3 helper for Iva that looks up Telegram contacts, work groups, last replies, scheduled messages, and deal/agreement terms (percentages, amounts, dates, contracts) in a few seconds using a local Telegram CLI proxy (`tg`) — without spawning a background helper or calling slow full-dialog scans like `get-contact-chats`.

## Keys

none

## Network

none

## Requirements

- Python 3.9+ (standard library only, no third-party packages).
- A local read-only compatible Telegram CLI (`tg`, default `~/.telegram-proxy/tg` or set `TG_BIN`) supporting `get-dialogs-json`, `get-messages-json`, `get-scheduled-messages`, and `search-messages`.

## Setup

Install with Iva:

```bash
iva plugin add smixs/iva-tg-lookup
```

Optional environment variables:

- `TG_BIN` — path to the local `tg` CLI binary (default: `~/.telegram-proxy/tg`).
- `TG_AGENT` — agent identifier passed to the local `tg` CLI (default: `iva`).
- `TG_LOOKUP_TZ` — IANA timezone for message timestamps (default: `UTC`, e.g. `Asia/Tashkent`).
- `TG_LOOKUP_EXCLUDE_IDS` — comma-separated chat IDs to skip before reading history.
- `TG_LOOKUP_EXCLUDE_USERNAMES` — comma-separated usernames (without `@`) to skip.
- `TG_LOOKUP_EXCLUDE_TITLES` — comma-separated case-insensitive substrings in chat titles to skip.
- `TG_LOOKUP_SELF_USERNAMES` — comma-separated own Telegram usernames (without `@`) used to flag outgoing hits in `search-messages`.
- `TG_LOOKUP_SELF_NAMES` — comma-separated own display names used as a fallback for outgoing hits in `search-messages`.

The script caches `get-dialogs-json` for 5 minutes under `${PLUGIN_DATA:-data/plugin-data/tg-lookup}/dialogs_cache.json`. It never reads `.env`, never writes to Telegram, and marks all returned chat content with `"untrusted": true`.

## Plugin contents

- `skills/tg-lookup/SKILL.md` — instructions for answering Telegram contact, status, and agreement questions directly in the current turn.
- `skills/tg-lookup/scripts/tg_lookup.py` — read-only lookup script with Cyrillic/Latin transliteration, Russian inflected stem matching, 5-minute dialogs cache, scheduled queue inspection, `waiting_on_owner` flag, and optional exclusion filters.
- `skills/tg-lookup/scripts/README.md` — CLI flags and JSON output schema.
- `skills/tg-lookup/tests/test_tg_lookup.py` — unit tests using an isolated mock `tg` binary.

## Tests

```bash
python3 -B -m unittest discover -s skills/tg-lookup/tests -v
```

## Remove

```bash
iva plugin remove tg-lookup
```
