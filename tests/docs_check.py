"""Offline documentation checks: README command tables and the ``!help`` reply (FR-23, FR-24).

Pure functions over text so the tests can run them on the real files and, as self-tests, on
altered copies to show a mismatch is caught.
"""
import re

DOC_URL = "https://www.modernenigmasociety.org/mesbot-documentation/"


def handled_commands(main_source):
    """Commands ``on_message`` handles: every ``message.content.startswith('!x')`` literal."""
    start = main_source.index("async def on_message")
    end = main_source.index("async def on_member_join")
    body = main_source[start:end]
    return set(re.findall(r"content\.startswith\(\s*['\"]!(\w+)['\"]\s*\)", body))


def readme_tables(readme_text):
    """Commands in the README command tables, split into (member, admin) sets.

    Reads the rows ``| `!cmd ...` | ... |`` under the ``### Member Commands`` and
    ``### Admin Commands`` headings of the ``## Commands`` section.
    """
    section = readme_text.split("## Commands", 1)[1]
    section = re.split(r"\n## (?!#)", section, maxsplit=1)[0]
    member_part, admin_part = section.split("### Admin Commands", 1)
    member_part = member_part.split("### Member Commands", 1)[1]
    pattern = re.compile(r"^\|\s*`!(\w+)", re.M)
    return set(pattern.findall(member_part)), set(pattern.findall(admin_part))


def compare_readme_to_code(readme_text, main_source):
    """Return the differences: commands only in the README and commands only in the code."""
    member, admin = readme_tables(readme_text)
    documented = member | admin
    handled = handled_commands(main_source)
    return {"only_in_readme": sorted(documented - handled), "only_in_code": sorted(handled - documented)}


def missing_from_help(admin_reply, member_reply, member_commands, admin_commands):
    """What the two ``!help`` replies leave out.

    The member reply must list every command a non-admin may run; the admin reply must list all
    commands. Both must carry the documentation URL.
    """
    missing = []
    for cmd in sorted(member_commands):
        if not re.search(rf"!{cmd}\b", member_reply):
            missing.append(f"member help lacks !{cmd}")
    for cmd in sorted(member_commands | admin_commands):
        if not re.search(rf"!{cmd}\b", admin_reply):
            missing.append(f"admin help lacks !{cmd}")
    for label, reply in (("member", member_reply), ("admin", admin_reply)):
        if DOC_URL not in reply:
            missing.append(f"{label} help lacks the documentation URL")
    return missing
