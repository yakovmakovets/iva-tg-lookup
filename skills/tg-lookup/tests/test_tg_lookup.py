import json
import os
import pathlib
import stat
import subprocess
import sys
import tempfile
import textwrap
import unittest

SCRIPT = pathlib.Path(__file__).resolve().parents[1] / "scripts" / "tg_lookup.py"


class TgLookupTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.root = pathlib.Path(self.tmp.name)
        self.plugin_data = self.root / "plugin-data"
        self.calls_log = self.root / "calls.jsonl"
        self.fake_tg = self.root / "fake_tg"
        self._write_fake_tg()

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def _write_fake_tg(self) -> None:
        code = textwrap.dedent(
            f"""\
            #!/usr/bin/env python3
            import json, sys

            with open({str(self.calls_log)!r}, "a", encoding="utf-8") as fh:
                fh.write(json.dumps(sys.argv[1:], ensure_ascii=False) + "\\n")

            cmd = sys.argv[1]
            if cmd == "get-dialogs-json":
                print(json.dumps([
                    {{"id": 1000001, "title": "Owner Account", "type": "dm", "is_self": True, "username": "owner_user", "unread": 0}},
                    {{"id": 2000002, "title": "Partner", "type": "dm", "is_self": False, "username": "alex_partner", "unread": 0, "last_msg_date": "2026-12-15T15:14:14+00:00"}},
                    {{"id": -1001234567890, "title": "U-Beta Pilot", "type": "group", "is_self": False, "username": "", "unread": 0, "last_msg_date": "2026-12-15T12:00:00+00:00"}},
                    {{"id": 3000003, "title": "Bob Client", "type": "dm", "is_self": False, "username": "bob_client", "unread": 1, "last_msg_date": "2026-12-15T06:54:00+00:00"}},
                    {{"id": -1009999888777, "title": "Excluded Group", "type": "group", "is_self": False, "username": "", "unread": 3}},
                    {{"id": 4000004, "title": "Ops Bot", "type": "bot", "is_self": False, "username": "internal_ops_bot", "unread": 0}},
                ]))
            elif cmd == "get-messages-json":
                cid = sys.argv[sys.argv.index("--chat-id") + 1]
                if cid in ("@alex_partner", "2000002"):
                    print(json.dumps([
                        {{"id": 102, "date": "2026-12-15T15:14:14+00:00", "text": "ok, sending tomorrow", "sender": "Owner Account", "out": True, "has_media": False}},
                        {{"id": 101, "date": "2026-12-15T15:11:28+00:00", "text": "card transfer works", "sender": "Partner", "out": False, "has_media": False}},
                    ]))
                elif cid == "-1001234567890":
                    print(json.dumps([
                        {{"id": 201, "date": "2026-12-11T08:42:00+00:00", "text": "Approved the pilot for $2 500, please prepare the contract", "sender": "Alice", "out": False, "has_media": False}},
                    ]))
                elif cid == "@bob_client":
                    print(json.dumps([
                        {{"id": 302, "date": "2026-12-15T06:54:00+00:00", "text": "Thursday at 14:00 works for you?", "sender": "Bob", "out": False, "has_media": False}},
                        {{"id": 301, "date": "2026-12-14T13:10:00+00:00", "text": "Let us reschedule the session", "sender": "Owner Account", "out": True, "has_media": False}},
                    ]))
                else:
                    print("[]")
            elif cmd == "get-scheduled-messages":
                print("No scheduled messages in chat.")
            elif cmd == "search-messages":
                cid = sys.argv[sys.argv.index("--chat-id") + 1]
                q = sys.argv[sys.argv.index("--query") + 1]
                if cid in ("@alex_partner", "2000002") and q == "60":
                    print(json.dumps({{"results": [
                        {{"id": 51, "sender": "Partner", "date": "2026-11-05T07:35:21+00:00", "username": "alex_partner", "text": "40/60 split works for you?"}},
                        {{"id": 41, "sender": "Partner", "date": "2026-10-23T12:03:23+00:00", "username": "alex_partner", "text": "40 на 60 after taxes works?"}},
                    ]}}))
                else:
                    print("No messages found.")
            else:
                raise SystemExit("unexpected subcommand: " + cmd)
            """
        )
        self.fake_tg.write_text(code, encoding="utf-8")
        self.fake_tg.chmod(self.fake_tg.stat().st_mode | stat.S_IXUSR)

    def _run(self, *cli_args: str, extra_env: dict[str, str] | None = None) -> dict:
        env = {
            "PATH": os.environ.get("PATH", "/usr/bin:/bin"),
            "HOME": str(self.root),
            "TG_BIN": str(self.fake_tg),
            "PLUGIN_DATA": str(self.plugin_data),
            "TG_LOOKUP_TZ": "UTC",
        }
        if extra_env:
            env.update(extra_env)
        proc = subprocess.run(
            [sys.executable, str(SCRIPT), *cli_args],
            capture_output=True,
            text=True,
            env=env,
            check=True,
        )
        return json.loads(proc.stdout)

    def _logged_calls(self) -> list[list[str]]:
        if not self.calls_log.exists():
            return []
        return [json.loads(line) for line in self.calls_log.read_text(encoding="utf-8").splitlines() if line]

    def test_ru_inflected_translit_resolves_partner_and_extracts_split(self) -> None:
        res = self._run("--who", "партнёра", "--deals", "--terms", "60")
        self.assertTrue(res["ok"])
        self.assertEqual(res["matched_chats"], 1)
        chat = res["chats"][0]
        self.assertEqual(chat["username"], "@alex_partner")
        self.assertFalse(chat["waiting_on_owner"])
        match_texts = [m["text"] for m in chat["matches"]]
        self.assertIn("40/60 split works for you?", match_texts)
        self.assertEqual(chat["last_outgoing"]["date_local"], "2026-12-15 15:14:14 +0000")

    def test_inflected_group_matches_supergroup_link(self) -> None:
        res = self._run("--who", "Ю-Бетой", "--deals")
        self.assertEqual(res["matched_chats"], 1)
        chat = res["chats"][0]
        self.assertEqual(chat["title"], "U-Beta Pilot")
        self.assertTrue(chat["waiting_on_owner"])
        self.assertEqual(len(chat["matches"]), 1)
        self.assertEqual(chat["matches"][0]["link"], "https://t.me/c/1234567890/201")

    def test_direct_tme_link_skips_dialogs_scan_and_flags_waiting(self) -> None:
        res = self._run("--who", "https://t.me/bob_client", "--recent", "10")
        self.assertEqual(res["matched_chats"], 1)
        chat = res["chats"][0]
        self.assertTrue(chat["waiting_on_owner"])
        self.assertEqual(chat["last_incoming"]["date_local"], "2026-12-15 06:54:00 +0000")
        subcommands = [c[0] for c in self._logged_calls()]
        self.assertNotIn("get-dialogs-json", subcommands)
        self.assertNotIn("get-contact-chats", subcommands)

    def test_env_exclusions_filter_chats_before_history_reads(self) -> None:
        res = self._run(
            "--who",
            "Excluded Group,@internal_ops_bot,-1009999888777",
            extra_env={
                "TG_LOOKUP_EXCLUDE_IDS": "-1009999888777",
                "TG_LOOKUP_EXCLUDE_USERNAMES": "internal_ops_bot",
                "TG_LOOKUP_EXCLUDE_TITLES": "excluded group",
            },
        )
        self.assertEqual(res["matched_chats"], 0)
        for call in self._logged_calls():
            self.assertNotEqual(call[0], "get-messages-json")


if __name__ == "__main__":
    unittest.main()
