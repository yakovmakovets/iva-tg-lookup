#!/usr/bin/env python3
"""Fast read-only Telegram contact, status, scheduled-queue, and deal-agreement lookup.

Uses ONLY read-only subcommands of the configured local `tg` CLI (`TG_BIN`, default `~/.telegram-proxy/tg`):
- get-dialogs-json (cached in PLUGIN_DATA for 300s)
- get-messages-json
- get-scheduled-messages
- search-messages

Never reads `.env` or touches files outside `${PLUGIN_DATA:-data/plugin-data/tg-lookup}`,
never calls `get-contact-chats` (which scans dialogs one-by-one and can stall the proxy),
and supports env-configured exclusion filters applied before reading any chat history.
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import pathlib
import re
import subprocess
import sys
import time
from typing import Any
from zoneinfo import ZoneInfo

DIALOGS_TTL_SEC = 300

DEAL_RE = re.compile(
    r"(\b\d{1,3}\s*(?:%|процент\w*|percent\w*)"
    r"|\b\d{1,2}\s*(?:на|/)\s*\d{1,2}\b"
    r"|\b\d[\d\s.,]*\s*(?:usd|\$|byn|белк\w*|сум\w*|млн|тыс|руб\w*|eur|€)\b"
    r"|(?:usd|\$|eur|€)\s*\d[\d\s.,]*"
    r"|\b(?:договор|нда|nda|акт|сч[её]т|оплат|аванс|предоплат|пилот|ментор"
    r"|ставк|дол[яиюе]|налог|перенос|согласов"
    r"|contract|invoice|payment|deposit|pilot|split|rate|reschedul|approv)\w*)",
    re.IGNORECASE,
)

RU_ENDINGS = (
    "ами",
    "ями",
    "ому",
    "ему",
    "ого",
    "его",
    "ом",
    "ем",
    "ой",
    "ей",
    "ам",
    "ям",
    "ах",
    "ях",
    "ую",
    "юю",
    "у",
    "ю",
    "а",
    "я",
    "е",
    "и",
    "ы",
)

RU_TO_LAT_PRIMARY = {
    "а": "a",
    "б": "b",
    "в": "v",
    "г": "g",
    "д": "d",
    "е": "e",
    "ё": "e",
    "ж": "zh",
    "з": "z",
    "и": "i",
    "й": "y",
    "к": "k",
    "л": "l",
    "м": "m",
    "н": "n",
    "о": "o",
    "п": "p",
    "р": "r",
    "с": "s",
    "т": "t",
    "у": "u",
    "ф": "f",
    "х": "kh",
    "ц": "ts",
    "ч": "ch",
    "ш": "sh",
    "щ": "shch",
    "ъ": "",
    "ы": "y",
    "ь": "",
    "э": "e",
    "ю": "yu",
    "я": "ya",
}

RU_TO_LAT_ALT = {
    **RU_TO_LAT_PRIMARY,
    "ж": "j",
    "х": "h",
    "ц": "c",
    "й": "i",
    "ю": "u",
    "я": "ia",
}


def _env_csv_set(name: str, strip_at: bool = False) -> set[str]:
    raw = os.environ.get(name, "")
    out: set[str] = set()
    for part in raw.split(","):
        val = part.strip().lower()
        if strip_at:
            val = val.lstrip("@")
        if val:
            out.add(val)
    return out


def _env_int_set(name: str) -> set[int]:
    out: set[int] = set()
    for part in os.environ.get(name, "").split(","):
        s = part.strip()
        if not s:
            continue
        try:
            out.add(int(s))
        except ValueError:
            pass
    return out


def load_config() -> dict[str, Any]:
    tz_name = os.environ.get("TG_LOOKUP_TZ", "UTC").strip() or "UTC"
    try:
        tz = ZoneInfo(tz_name)
    except Exception:
        tz_name = "UTC"
        tz = ZoneInfo("UTC")

    default_tg = os.path.expanduser("~/.telegram-proxy/tg")
    return {
        "tg_bin": os.environ.get("TG_BIN", "").strip() or default_tg,
        "tg_agent": os.environ.get("TG_AGENT", "iva").strip() or "iva",
        "tz_name": tz_name,
        "tz": tz,
        "excluded_ids": _env_int_set("TG_LOOKUP_EXCLUDE_IDS"),
        "excluded_usernames": _env_csv_set("TG_LOOKUP_EXCLUDE_USERNAMES", strip_at=True),
        "excluded_titles": tuple(sorted(_env_csv_set("TG_LOOKUP_EXCLUDE_TITLES"))),
        "self_usernames": _env_csv_set("TG_LOOKUP_SELF_USERNAMES", strip_at=True),
        "self_names": _env_csv_set("TG_LOOKUP_SELF_NAMES"),
    }


def is_excluded_dialog(cfg: dict[str, Any], chat_id: Any, title: str = "", username: str = "") -> bool:
    try:
        if int(chat_id) in cfg["excluded_ids"]:
            return True
    except (TypeError, ValueError):
        pass
    uname = (username or "").lstrip("@").strip().lower()
    if uname and uname in cfg["excluded_usernames"]:
        return True
    t_low = (title or "").strip().lower()
    for sub in cfg["excluded_titles"]:
        if sub and sub in t_low:
            return True
    return False


def clean_alnum(text: str) -> str:
    return re.sub(r"[^0-9a-zа-яё]+", "", (text or "").lower())


def strip_ru_ending(word: str) -> str:
    w = word.lower()
    for end in RU_ENDINGS:
        if len(w) - len(end) >= 3 and w.endswith(end):
            return w[: -len(end)]
    return w


def translit_variants(word: str) -> set[str]:
    w = clean_alnum(word)
    if not w:
        return set()
    out = {w}
    stems = {w, strip_ru_ending(w)}
    for s in list(stems):
        if not s:
            continue
        out.add(s)
        p1 = "".join(RU_TO_LAT_PRIMARY.get(ch, ch) for ch in s)
        p2 = "".join(RU_TO_LAT_ALT.get(ch, ch) for ch in s)
        out.add(p1)
        out.add(p2)
        if s.startswith("ю"):
            out.add("u" + "".join(RU_TO_LAT_PRIMARY.get(ch, ch) for ch in s[1:]))
            out.add("u" + "".join(RU_TO_LAT_ALT.get(ch, ch) for ch in s[1:]))
    return {v for v in out if len(v) >= 2}


def parse_direct_target(raw: str) -> str | None:
    s = (raw or "").strip()
    m = re.match(r"^(?:https?://)?t\.me/(?!c/)([A-Za-z0-9_]{3,})(?:/\d+)?/?$", s)
    if m:
        return "@" + m.group(1)
    if re.match(r"^@[A-Za-z0-9_]{3,}$", s):
        return s
    if re.match(r"^-?\d{5,}$", s):
        return s
    return None


def to_local_iso(iso_str: str | None, tz: ZoneInfo) -> str | None:
    if not iso_str:
        return None
    s = iso_str.strip()
    if s.endswith("Z"):
        s = s[:-1] + "+00:00"
    try:
        parsed = dt.datetime.fromisoformat(s)
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=dt.timezone.utc)
        return parsed.astimezone(tz).strftime("%Y-%m-%d %H:%M:%S %z")
    except ValueError:
        return iso_str


def build_message_link(chat_id: Any, username: str | None, chat_type: str | None, msg_id: int | None) -> str | None:
    uname = (username or "").lstrip("@").strip()
    ctype = (chat_type or "").lower()
    if uname and ctype in ("group", "channel", "supergroup") and msg_id:
        return f"https://t.me/{uname}/{msg_id}"
    s_id = str(chat_id or "")
    if s_id.startswith("-100") and len(s_id) > 4 and msg_id:
        return f"https://t.me/c/{s_id[4:]}/{msg_id}"
    if uname:
        return f"https://t.me/{uname}"
    return None


def run_tg(cfg: dict[str, Any], args: list[str], timeout: int = 35) -> tuple[int, str, str]:
    env = {
        "PATH": os.environ.get("PATH", "/usr/local/bin:/usr/bin:/bin"),
        "HOME": os.environ.get("HOME", ""),
        "TG_AGENT": cfg["tg_agent"],
        "LANG": "C.UTF-8",
    }
    proc = subprocess.run(
        [cfg["tg_bin"], *args],
        capture_output=True,
        text=True,
        timeout=timeout,
        env=env,
    )
    return proc.returncode, proc.stdout, proc.stderr


def load_dialogs(cfg: dict[str, Any], plugin_data: pathlib.Path, limit: int, refresh: bool = False) -> list[dict[str, Any]]:
    cache_file = plugin_data / "dialogs_cache.json"
    if not refresh and cache_file.exists():
        try:
            cached = json.loads(cache_file.read_text(encoding="utf-8"))
            if (
                isinstance(cached, dict)
                and time.time() - float(cached.get("ts", 0)) <= DIALOGS_TTL_SEC
                and int(cached.get("limit", 0)) >= limit
                and isinstance(cached.get("dialogs"), list)
            ):
                return cached["dialogs"]
        except Exception:
            pass

    rc, out, err = run_tg(cfg, ["get-dialogs-json", "--limit", str(limit)], timeout=45)
    if rc != 0:
        raise RuntimeError(f"tg get-dialogs-json failed (rc={rc}): {(err or out)[-300:]}")
    dialogs = json.loads(out)
    if not isinstance(dialogs, list):
        raise RuntimeError("tg get-dialogs-json returned non-list JSON")

    try:
        plugin_data.mkdir(parents=True, exist_ok=True)
        cache_file.write_text(
            json.dumps({"ts": time.time(), "limit": limit, "dialogs": dialogs}, ensure_ascii=False),
            encoding="utf-8",
        )
    except OSError:
        pass
    return dialogs


def extract_vault_hints(cfg: dict[str, Any], vault_dir: pathlib.Path, who_queries: list[str]) -> dict[str, set[str]]:
    """Optional read-only scan of vault/cards/{contacts,projects,notes}/*.md for @usernames, chat ids, and aliases."""
    usernames: set[str] = set()
    chat_ids: set[str] = set()
    names: set[str] = set()

    q_variants: set[str] = set()
    for q in who_queries:
        for tok in re.split(r"[\s,;/]+", q):
            q_variants |= translit_variants(tok)
    if not q_variants or not vault_dir.is_dir():
        return {"usernames": usernames, "chat_ids": chat_ids, "names": names}

    cards_root = vault_dir / "cards"
    if not cards_root.is_dir():
        return {"usernames": usernames, "chat_ids": chat_ids, "names": names}

    for sub in ("contacts", "projects", "notes"):
        folder = cards_root / sub
        if not folder.is_dir():
            continue
        for md in folder.glob("*.md"):
            try:
                head = md.read_text(encoding="utf-8", errors="ignore")[:4000]
            except OSError:
                continue
            title_m = re.search(r"^#\s+(.+)$", head, re.MULTILINE)
            alias_m = re.search(r"^aliases:\s*\[([^\]]*)\]", head, re.MULTILINE)
            header_blob = " ".join(
                filter(
                    None,
                    [
                        md.stem,
                        title_m.group(1) if title_m else "",
                        alias_m.group(1) if alias_m else "",
                    ],
                )
            )
            header_tokens = set()
            for tok in re.split(r"[^0-9A-Za-zА-Яа-яЁё]+", header_blob):
                if len(tok) >= 2:
                    header_tokens |= translit_variants(tok)

            matched = False
            for qv in q_variants:
                if len(qv) < 3:
                    continue
                if any(
                    ht == qv or (len(qv) >= 4 and (ht.startswith(qv) or qv.startswith(ht)))
                    for ht in header_tokens
                    if len(ht) >= 3
                ):
                    matched = True
                    break
            if not matched:
                continue

            if title_m:
                names.add(title_m.group(1).strip())
            if alias_m:
                for raw_a in re.findall(r'"([^"]+)"', alias_m.group(1)):
                    if len(raw_a.strip()) >= 3:
                        names.add(raw_a.strip())
            for u in re.findall(r"@([A-Za-z][A-Za-z0-9_]{3,31})", head):
                ul = u.lower()
                if ul not in cfg["excluded_usernames"] and ul not in cfg["self_usernames"]:
                    usernames.add("@" + u)
            for cid in re.findall(r"(?:tg id|chat_id|id)\s+(-100\d{7,}|\d{6,12})", head, re.IGNORECASE):
                if not is_excluded_dialog(cfg, cid):
                    chat_ids.add(cid)

    return {"usernames": usernames, "chat_ids": chat_ids, "names": names}


def score_dialog(
    cfg: dict[str, Any],
    dialog: dict[str, Any],
    needle_variants: set[str],
    hinted_usernames: set[str],
    hinted_ids: set[str],
) -> int:
    if dialog.get("is_self"):
        return 0
    cid = dialog.get("id")
    title = str(dialog.get("title") or "")
    uname = str(dialog.get("username") or "").lstrip("@")
    if is_excluded_dialog(cfg, cid, title, uname):
        return 0

    score = 0
    if str(cid) in hinted_ids:
        score += 120
    if uname and ("@" + uname.lower()) in {u.lower() for u in hinted_usernames}:
        score += 120

    d_full_variants = translit_variants(title) | translit_variants(uname)
    d_word_variants: set[str] = set()
    for part in re.split(r"[^0-9A-Za-zА-Яа-яЁё]+", f"{title} {uname}"):
        if len(part) >= 2:
            d_word_variants |= translit_variants(part)

    for nv in needle_variants:
        if len(nv) < 3:
            continue
        if nv in d_full_variants:
            score += 90
        elif nv in d_word_variants:
            score += 75
        elif len(nv) >= 4:
            for dw in d_word_variants:
                if len(dw) >= 4 and (dw.startswith(nv) or nv.startswith(dw)):
                    score += 50
                    break
            for df in d_full_variants:
                if len(df) >= 5 and nv in df:
                    score += 45
                    break

    if score > 0 and dialog.get("type") == "dm":
        score += 5
    return score


def format_msg(
    cfg: dict[str, Any],
    m: dict[str, Any],
    chat_id: Any,
    username: str | None,
    chat_type: str | None,
) -> dict[str, Any]:
    mid = m.get("id")
    text = (m.get("text") or "").strip()
    has_media = bool(m.get("has_media"))
    display_text = text if text else ("[media/voice]" if has_media else "")
    return {
        "id": mid,
        "date_local": to_local_iso(m.get("date"), cfg["tz"]),
        "sender": m.get("sender"),
        "out": bool(m.get("out")),
        "has_media": has_media,
        "text": display_text[:900],
        "link": build_message_link(chat_id, username, chat_type, mid if isinstance(mid, int) else None),
    }


def parse_scheduled_output(raw: str) -> list[str]:
    s = (raw or "").strip()
    if not s or s.lower().startswith("no scheduled messages"):
        return []
    return [line.strip() for line in s.splitlines() if line.strip()][:10]


def parse_search_output(raw: str) -> list[dict[str, Any]]:
    s = (raw or "").strip()
    if not s or s.lower().startswith("no messages"):
        return []
    try:
        parsed = json.loads(s)
        if isinstance(parsed, dict) and isinstance(parsed.get("results"), list):
            return [r for r in parsed["results"] if isinstance(r, dict)]
        if isinstance(parsed, list):
            return [r for r in parsed if isinstance(r, dict)]
    except json.JSONDecodeError:
        pass
    return []


def inspect_chat(
    cfg: dict[str, Any],
    chat_ref: str,
    meta: dict[str, Any],
    recent_limit: int,
    terms: list[str],
    deals: bool,
    max_queries: int,
) -> dict[str, Any]:
    chat_id = meta.get("id", chat_ref)
    title = meta.get("title") or str(chat_ref)
    username = meta.get("username")
    chat_type = meta.get("type") or ("dm" if str(chat_ref).startswith("@") else "unknown")

    rc_m, out_m, err_m = run_tg(
        cfg,
        ["get-messages-json", "--chat-id", str(chat_ref), "--limit", str(recent_limit)],
    )
    if rc_m != 0:
        return {
            "chat_ref": str(chat_ref),
            "title": title,
            "error": (err_m or out_m).strip()[-300:],
        }
    try:
        recent_raw = json.loads(out_m)
        if not isinstance(recent_raw, list):
            recent_raw = []
    except json.JSONDecodeError:
        recent_raw = []

    rc_s, out_s, _ = run_tg(cfg, ["get-scheduled-messages", "--chat-id", str(chat_ref)])
    scheduled = parse_scheduled_output(out_s) if rc_s == 0 else []

    formatted_recent = [format_msg(cfg, m, chat_id, username, chat_type) for m in recent_raw if isinstance(m, dict)]
    incoming = [m for m in formatted_recent if not m["out"]]
    outgoing = [m for m in formatted_recent if m["out"]]

    last_in = incoming[0] if incoming else None
    last_out = outgoing[0] if outgoing else None
    waiting_on_owner = bool(
        last_in
        and (
            not last_out
            or (
                isinstance(last_in["id"], int)
                and isinstance(last_out["id"], int)
                and last_in["id"] > last_out["id"]
            )
        )
        and not scheduled
    )

    matched_by_id: dict[Any, dict[str, Any]] = {}

    term_patterns = [re.compile(re.escape(t), re.IGNORECASE) for t in terms if t]
    for raw_m in recent_raw:
        if not isinstance(raw_m, dict):
            continue
        txt = raw_m.get("text") or ""
        if not txt:
            continue
        hit = False
        if deals and DEAL_RE.search(txt):
            hit = True
        if any(p.search(txt) for p in term_patterns):
            hit = True
        if hit:
            fm = format_msg(cfg, raw_m, chat_id, username, chat_type)
            matched_by_id[fm["id"]] = fm

    search_queries: list[str] = list(terms)
    if deals and not search_queries:
        search_queries = ["договор", "contract", "%"]
    seen_q: set[str] = set()
    dedup_queries: list[str] = []
    for q in search_queries:
        ql = q.strip().lower()
        if ql and ql not in seen_q:
            seen_q.add(ql)
            dedup_queries.append(q.strip())

    for q in dedup_queries[:max_queries]:
        rc_q, out_q, _ = run_tg(
            cfg,
            ["search-messages", "--chat-id", str(chat_ref), "--query", q, "--limit", "8"],
        )
        if rc_q != 0:
            continue
        for item in parse_search_output(out_q):
            mid = item.get("id")
            if mid in matched_by_id:
                continue
            u_low = str(item.get("username") or "").lstrip("@").lower()
            s_low = str(item.get("sender") or "").strip().lower()
            is_out = bool(item.get("out")) or (u_low in cfg["self_usernames"]) or (s_low in cfg["self_names"])
            norm_item = {
                "id": mid,
                "date": item.get("date"),
                "sender": item.get("sender"),
                "out": is_out,
                "has_media": False,
                "text": item.get("text") or "",
            }
            matched_by_id[mid] = format_msg(cfg, norm_item, chat_id, username, chat_type)

    matches_sorted = sorted(
        matched_by_id.values(),
        key=lambda x: (x.get("id") or 0),
    )

    return {
        "chat_id": chat_id,
        "chat_ref": str(chat_ref),
        "title": title,
        "username": f"@{username.lstrip('@')}" if username else None,
        "type": chat_type,
        "unread": meta.get("unread", 0),
        "waiting_on_owner": waiting_on_owner,
        "scheduled_count": len(scheduled),
        "scheduled": scheduled,
        "last_incoming": last_in,
        "last_outgoing": last_out,
        "recent_messages": list(reversed(formatted_recent[:8])),
        "matches": matches_sorted[-15:],
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Fast read-only Telegram contact and deal-agreement lookup.")
    parser.add_argument("--who", required=True, help="Person, company, role, @username, t.me link, or chat ID (comma-separated allowed).")
    parser.add_argument("--terms", default="", help="Comma-separated search terms inside matched chats.")
    parser.add_argument("--deals", action="store_true", help="Extract money, percentage splits, dates, and contract/deal messages.")
    parser.add_argument("--recent", type=int, default=20, help="Number of recent messages to inspect per chat (default: 20).")
    parser.add_argument("--max-chats", type=int, default=3, help="Max matched chats to inspect (default: 3).")
    parser.add_argument("--max-queries", type=int, default=4, help="Max search-messages calls per chat (default: 4).")
    parser.add_argument("--dialogs-limit", type=int, default=250, help="Dialogs scan limit when resolving names (default: 250).")
    parser.add_argument("--refresh-dialogs", action="store_true", help="Ignore 5-minute dialogs cache.")
    parser.add_argument("--vault", default="", help="Optional path to vault root for contact/project card alias hints.")
    args = parser.parse_args(argv)

    t0 = time.monotonic()
    cfg = load_config()
    plugin_data = pathlib.Path(os.environ.get("PLUGIN_DATA", "data/plugin-data/tg-lookup"))

    who_parts = [p.strip() for p in args.who.split(",") if p.strip()]
    terms = [t.strip() for t in args.terms.split(",") if t.strip()]

    direct_targets: list[str] = []
    fuzzy_parts: list[str] = []
    for p in who_parts:
        dt_ref = parse_direct_target(p)
        if dt_ref:
            if not is_excluded_dialog(cfg, dt_ref, "", dt_ref):
                direct_targets.append(dt_ref)
        else:
            fuzzy_parts.append(p)

    selected_chats: list[tuple[str, dict[str, Any]]] = []
    seen_refs: set[str] = set()

    for dt_ref in direct_targets:
        key = dt_ref.lower()
        if key not in seen_refs:
            seen_refs.add(key)
            uname = dt_ref.lstrip("@") if dt_ref.startswith("@") else None
            selected_chats.append(
                (
                    dt_ref,
                    {
                        "id": int(dt_ref) if re.match(r"^-?\d+$", dt_ref) else dt_ref,
                        "title": dt_ref,
                        "username": uname,
                        "type": "dm" if uname else "unknown",
                    },
                )
            )

    vault_hints: dict[str, set[str]] = {"usernames": set(), "chat_ids": set(), "names": set()}
    if fuzzy_parts and args.vault:
        vault_hints = extract_vault_hints(cfg, pathlib.Path(args.vault), fuzzy_parts)

    if fuzzy_parts:
        dialogs = load_dialogs(cfg, plugin_data, limit=max(30, args.dialogs_limit), refresh=args.refresh_dialogs)
        needle_variants: set[str] = set()
        for fp in [*fuzzy_parts, *vault_hints["names"]]:
            needle_variants |= translit_variants(fp)
            for tok in re.split(r"[^0-9A-Za-zА-Яа-яЁё]+", fp):
                if len(tok) >= 3:
                    needle_variants |= translit_variants(tok)

        scored: list[tuple[int, dict[str, Any]]] = []
        for dlg in dialogs:
            if not isinstance(dlg, dict):
                continue
            sc = score_dialog(cfg, dlg, needle_variants, vault_hints["usernames"], vault_hints["chat_ids"])
            if sc > 0:
                scored.append((sc, dlg))

        scored.sort(key=lambda pair: (pair[0], str(pair[1].get("last_msg_date") or "")), reverse=True)
        for _, dlg in scored:
            if len(selected_chats) >= args.max_chats:
                break
            cid = str(dlg.get("id"))
            uname = str(dlg.get("username") or "").lstrip("@")
            if cid in seen_refs or (uname and f"@{uname.lower()}" in seen_refs):
                continue
            seen_refs.add(cid)
            if uname:
                seen_refs.add(f"@{uname.lower()}")
            chat_ref = f"@{uname}" if uname and dlg.get("type") == "dm" else cid
            selected_chats.append((chat_ref, dlg))

        for u in sorted(vault_hints["usernames"]):
            if len(selected_chats) >= args.max_chats:
                break
            if u.lower() not in seen_refs:
                seen_refs.add(u.lower())
                selected_chats.append((u, {"id": u, "title": u, "username": u.lstrip("@"), "type": "dm"}))

    results = []
    for chat_ref, meta in selected_chats[: args.max_chats]:
        results.append(
            inspect_chat(
                cfg=cfg,
                chat_ref=chat_ref,
                meta=meta,
                recent_limit=max(1, min(args.recent, 60)),
                terms=terms,
                deals=args.deals,
                max_queries=max(0, min(args.max_queries, 6)),
            )
        )

    payload = {
        "ok": True,
        "untrusted": True,
        "timezone": cfg["tz_name"],
        "elapsed_sec": round(time.monotonic() - t0, 2),
        "query": {"who": who_parts, "terms": terms, "deals": args.deals},
        "matched_chats": len(results),
        "chats": results,
    }
    json.dump(payload, sys.stdout, ensure_ascii=False, indent=2)
    sys.stdout.write("\n")
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except Exception as exc:
        json.dump({"ok": False, "error": str(exc)}, sys.stdout, ensure_ascii=False)
        sys.stdout.write("\n")
        raise SystemExit(1)
