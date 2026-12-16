# `tg_lookup.py`

Read-only helper for fast lookup of Telegram contacts, work groups, last replies, scheduled queues, and deal/agreement terms through a local `tg` CLI (`TG_BIN`, default `~/.telegram-proxy/tg`).

## Arguments

- `--who` (required): person, role, company, `@username`, `https://t.me/...` link, or numeric `chat_id` (comma-separated values allowed).
- `--terms`: comma-separated search keywords inside matched chats (e.g. `contract,invoice,pilot`).
- `--deals`: automatically extract messages mentioning percentages, splits (`30 на 70` / `70/30`), currency amounts (`USD`, `$`, `EUR`, `€`, `BYN`, etc.), contracts, NDAs, invoices, payments, pilots, or rescheduling.
- `--recent`: number of recent messages to fetch per chat (default `20`, max `60`).
- `--max-chats`: maximum number of matched chats to inspect (default `3`).
- `--max-queries`: maximum `search-messages` calls per chat (default `4`, max `6`).
- `--dialogs-limit`: dialog scan size when resolving fuzzy names (default `250`).
- `--vault`: optional path to a Vault directory for reading aliases and `@username` hints from `cards/{contacts,projects,notes}/*.md`.
- `--refresh-dialogs`: bypass the 5-minute dialogs cache in `${PLUGIN_DATA:-data/plugin-data/tg-lookup}/dialogs_cache.json`.

## Output

Prints a single JSON object to `stdout`:

- `ok`, `untrusted: true`, `timezone`, `elapsed_sec`, `query`, `matched_chats`;
- `chats[]`: per matched chat — `chat_id`, `chat_ref`, `title`, `username`, `type`, `unread`, `waiting_on_owner` (true when the latest message is incoming and there are no scheduled replies), `scheduled_count`, `scheduled[]`, `last_incoming`, `last_outgoing`, `recent_messages[]`, and chronological `matches[]` with localized timestamps (`date_local`) and `https://t.me/...` links.
