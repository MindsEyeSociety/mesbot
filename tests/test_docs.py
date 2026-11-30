<<<<<<< HEAD
"""Offline documentation checks (FR-23, FR-24, AC-21, AC-22).

README.md's command tables and the ``!help`` reply are compared with the commands ``on_message``
handles. Nothing here fetches the online documentation page (Q-007). The self-tests feed the same
comparison functions a changed command set or changed help text and show the check fails.
"""
import ast
import re
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
DOC_URL = "https://www.modernenigmasociety.org/mesbot-documentation/"


def handled_commands(main_source):
    """Commands ``on_message`` dispatches on: every ``message.content.startswith('!x')``."""
    tree = ast.parse(main_source)
    cmds = set()
    for fn in ast.walk(tree):
        if isinstance(fn, ast.AsyncFunctionDef) and fn.name == "on_message":
            for n in ast.walk(fn):
                if (isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute) and n.func.attr == "startswith"
                        and n.args and isinstance(n.args[0], ast.Constant)
                        and isinstance(n.args[0].value, str) and n.args[0].value.startswith("!")):
                    cmds.add(n.args[0].value)
    return cmds


def readme_commands(readme_text):
    """Commands in the README's command tables (the ``## Commands`` section)."""
    section = re.search(r"^## Commands\s*$(.*?)(?=^## )", readme_text, re.S | re.M)
    assert section, "README.md has no '## Commands' section"
    return set(re.findall(r"^\|\s*`(![a-z]+)", section.group(1), re.M))


def help_replies(main_source):
    """The reply texts of the ``!help`` branch of ``on_message`` (admin and non-admin variants)."""
    tree = ast.parse(main_source)
    texts = []
    for fn in ast.walk(tree):
        if isinstance(fn, ast.AsyncFunctionDef) and fn.name == "on_message":
            for n in ast.walk(fn):
                if (isinstance(n, ast.If) and isinstance(n.test, ast.Call)
                        and isinstance(n.test.func, ast.Attribute) and n.test.func.attr == "startswith"
                        and n.test.args and isinstance(n.test.args[0], ast.Constant)
                        and n.test.args[0].value == "!help"):
                    for c in ast.walk(n):
                        if (isinstance(c, ast.Call) and isinstance(c.func, ast.Attribute) and c.func.attr == "reply"
                                and c.args and isinstance(c.args[0], ast.Constant)):
                            texts.append(c.args[0].value)
    return texts


def mentions(text, command):
    return re.search(r"(?<![\w!])" + re.escape(command) + r"(?!\w)", text) is not None


def readme_diff(readme_cmds, handled):
    """Return (in README only, handled only)."""
    return sorted(readme_cmds - handled), sorted(handled - readme_cmds)


def help_problems(texts, handled):
    joined = "\n".join(texts)
    problems = [f"help does not mention {c}" for c in sorted(handled) if not mentions(joined, c)]
    if DOC_URL not in joined:
        problems.append("help does not carry the documentation URL")
    return problems


@pytest.fixture(scope="module")
def main_source():
    return (ROOT / "main.py").read_text(encoding="utf-8")


@pytest.fixture(scope="module")
def readme():
    return (ROOT / "README.md").read_text(encoding="utf-8")


# --- FR-23 / AC-21 ------------------------------------------------------------------------------

def test_handled_commands_are_found(main_source):
    assert {"!help", "!auth", "!expire", "!id", "!role", "!setlog", "!setver", "!setevent",
            "!clearevent"} <= handled_commands(main_source)


def test_readme_command_tables_match_the_commands_on_message_handles(main_source, readme):
    readme_only, code_only = readme_diff(readme_commands(readme), handled_commands(main_source))
    assert readme_only == [], f"documented in README.md but not handled: {readme_only}"
    assert code_only == [], f"handled by on_message but not in README.md: {code_only}"


def test_selftest_a_command_added_only_to_the_code_fails_the_readme_check(main_source, readme):
    code = main_source + "\n\nasync def on_message(self, message):\n    if message.content.startswith('!newcmd'):\n        pass\n"
    readme_only, code_only = readme_diff(readme_commands(readme), handled_commands(code))
    assert code_only == ["!newcmd"]


def test_selftest_a_command_added_only_to_the_readme_fails_the_readme_check(main_source, readme):
    text = readme.replace("| `!clearevent` |", "| `!newcmd` | Does a thing. |\n| `!clearevent` |")
    assert text != readme
    readme_only, code_only = readme_diff(readme_commands(text), handled_commands(main_source))
    assert readme_only == ["!newcmd"]


def test_selftest_a_command_removed_from_the_readme_fails_the_readme_check(main_source, readme):
    text = readme.replace("| `!clearevent` |", "| `!notacommand` |")
    readme_only, code_only = readme_diff(readme_commands(text), handled_commands(main_source))
    assert code_only == ["!clearevent"]


# --- FR-24 / AC-22 ------------------------------------------------------------------------------

def test_help_has_an_admin_and_a_non_admin_variant(main_source):
    assert len(help_replies(main_source)) == 2


def test_help_reply_lists_every_handled_command_and_the_documentation_url(main_source):
    assert help_problems(help_replies(main_source), handled_commands(main_source)) == []


def test_help_reply_for_each_variant_carries_the_documentation_url(main_source):
    for text in help_replies(main_source):
        assert DOC_URL in text


def test_selftest_a_missing_command_fails_the_help_check(main_source):
    texts = [t.replace("!setlog", "") for t in help_replies(main_source)]
    assert any("!setlog" in p for p in help_problems(texts, handled_commands(main_source)))


def test_selftest_a_new_handled_command_fails_the_help_check(main_source):
    handled = handled_commands(main_source) | {"!newcmd"}
    assert any("!newcmd" in p for p in help_problems(help_replies(main_source), handled))


def test_selftest_a_missing_url_fails_the_help_check(main_source):
    texts = [t.replace(DOC_URL, "") for t in help_replies(main_source)]
    assert any("URL" in p for p in help_problems(texts, handled_commands(main_source)))


def test_command_matching_does_not_confuse_prefixes():
    assert not mentions("use !identify now", "!id")
    assert mentions("use !id <user>", "!id")
    assert not mentions("!roles", "!role")
=======
"""Offline documentation tests (FR-23, FR-24, AC-21, AC-22).

README.md's command tables must list exactly the commands ``on_message`` handles, and the
``!help`` replies (admin and non-admin together) must list every command the reader may run and
the documentation URL. Nothing here fetches the online page.
"""
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock

import discord
import pytest

import docs_check as dc
import main

ROOT = Path(__file__).resolve().parent.parent
README = (ROOT / "README.md").read_text(encoding="utf-8")
MAIN_SOURCE = (ROOT / "main.py").read_text(encoding="utf-8")


async def send_help(author_kind):
    """Send ``!help`` as an admin guild member, a non-admin guild member, or a DM user; return
    the reply mock."""
    client = MagicMock(name="client")
    client.user.id = 1
    message = MagicMock(name="message")
    message.content = "!help"
    if author_kind == "dm_user":
        message.author = MagicMock(spec=discord.User)
    else:
        message.author = MagicMock(spec=discord.Member)
        message.author.guild_permissions.administrator = author_kind == "admin"
    message.author.id = 2
    message.reply = AsyncMock(name="reply")
    await main.MyClient.on_message(client, message)
    return message.reply


async def help_reply(is_admin):
    """The admin variant (admin member) or the non-admin variant (a user without admin rights,
    who talks to the bot in a DM)."""
    reply = await send_help("admin" if is_admin else "dm_user")
    assert reply.await_count == 1, "!help must send exactly one reply"
    return reply.await_args.args[0]


async def test_a_non_admin_guild_member_also_gets_the_help_reply():
    """FR-24: the non-admin variant must reach non-admin members, not only DM users."""
    reply = await send_help("member")
    assert reply.await_count == 1, "a non-admin member sending !help in a server got no reply"
    assert dc.DOC_URL in reply.await_args.args[0]


def test_the_handled_commands_are_found_in_on_message():
    handled = dc.handled_commands(MAIN_SOURCE)
    assert {"help", "auth", "expire", "id", "role", "setlog", "setver", "setevent", "clearevent"} <= handled


def test_readme_command_tables_match_the_commands_on_message_handles():
    diff = dc.compare_readme_to_code(README, MAIN_SOURCE)
    assert diff == {"only_in_readme": [], "only_in_code": []}, diff


def test_readme_has_a_member_table_and_an_admin_table():
    member, admin = dc.readme_tables(README)
    assert {"help", "auth", "expire", "id"} <= member
    assert {"role", "setlog", "setver", "setevent", "clearevent"} <= admin


async def test_help_replies_list_every_command_the_reader_may_run_and_the_docs_url():
    member_cmds, admin_cmds = dc.readme_tables(README)
    admin_reply = await help_reply(True)
    member_reply = await help_reply(False)
    assert dc.missing_from_help(admin_reply, member_reply, member_cmds, admin_cmds) == []


async def test_both_help_variants_carry_the_documentation_url():
    assert dc.DOC_URL == "https://www.modernenigmasociety.org/mesbot-documentation/"
    assert dc.DOC_URL in await help_reply(True)
    assert dc.DOC_URL in await help_reply(False)


async def test_non_admin_help_does_not_advertise_admin_only_commands():
    _, admin_cmds = dc.readme_tables(README)
    reply = await help_reply(False)
    import re
    for cmd in admin_cmds:
        assert not re.search(rf"!{cmd}\b", reply), f"non-admin help shows admin-only !{cmd}"


# ------------------------------------------------------------------ self-tests (AC-21, AC-22)

def test_selftest_a_command_added_only_to_the_readme_is_caught():
    altered = README.replace("| `!clearevent` |", "| `!newcmd` | made up |\n| `!clearevent` |")
    assert altered != README
    diff = dc.compare_readme_to_code(altered, MAIN_SOURCE)
    assert diff["only_in_readme"] == ["newcmd"] and diff["only_in_code"] == []


def test_selftest_a_command_added_only_to_the_code_is_caught():
    altered = MAIN_SOURCE.replace(
        "if message.content.startswith('!clearevent'):",
        "if message.content.startswith('!newcmd'):\n                pass\n"
        "            if message.content.startswith('!clearevent'):")
    assert altered != MAIN_SOURCE
    diff = dc.compare_readme_to_code(README, altered)
    assert diff["only_in_code"] == ["newcmd"] and diff["only_in_readme"] == []


def test_selftest_a_command_removed_from_the_readme_is_caught():
    altered = "\n".join(l for l in README.splitlines() if not l.startswith("| `!setver"))
    assert dc.compare_readme_to_code(altered, MAIN_SOURCE)["only_in_code"] == ["setver"]


def test_selftest_help_missing_a_command_is_caught():
    member, admin = {"auth", "id"}, {"role"}
    ok_member = f"!auth !id see {dc.DOC_URL}"
    ok_admin = f"!auth !id !role see {dc.DOC_URL}"
    assert dc.missing_from_help(ok_admin, ok_member, member, admin) == []
    assert dc.missing_from_help(ok_admin.replace("!role", ""), ok_member, member, admin) == ["admin help lacks !role"]
    assert dc.missing_from_help(ok_admin, ok_member.replace("!id", ""), member, admin) == ["member help lacks !id"]


def test_selftest_help_missing_the_url_is_caught():
    member, admin = {"auth"}, {"role"}
    problems = dc.missing_from_help("!auth !role", f"!auth {dc.DOC_URL}", member, admin)
    assert problems == ["admin help lacks the documentation URL"]


def test_selftest_a_longer_command_name_does_not_satisfy_a_shorter_one():
    assert dc.missing_from_help("!identify !auth", f"!auth {dc.DOC_URL}", {"auth"}, {"id"}) == [
        "admin help lacks !id", "admin help lacks the documentation URL"]
>>>>>>> 6856d03be7a08ade9c5786f43c86fa02265e4d15
