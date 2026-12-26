import sqlite3

import pytest

from Whatsapp_Chat_Exporter.__main__ import (
    setup_argument_parser,
    validate_args,
    validate_chat_filters,
)
from Whatsapp_Chat_Exporter.utility import (
    FilterType,
    build_chat_filter,
    find_group_jids_by_name,
    get_chat_condition,
)

FAMILY_JID = "987654321-111111111@g.us"
WORK_JID = "987654321-222222222@g.us"


def make_args(extra_args):
    parser = setup_argument_parser()
    return parser.parse_args(["-a", "-j", "out.json", *extra_args])


def make_ios_args(extra_args):
    parser = setup_argument_parser()
    return parser.parse_args(["-i", "-j", "out.json", *extra_args])


# build_chat_filter


def test_build_chat_filter_without_filters():
    args = make_args([])
    assert build_chat_filter(None, args) == (None, None)


def test_build_chat_filter_phone_numbers_only():
    args = make_args(["--include", "1234567890", "--exclude", "0987654321"])
    # include and exclude together are rejected later by validation; the
    # merge itself must still keep both lists intact
    assert build_chat_filter(None, args) == (["1234567890"], ["0987654321"])


def test_build_chat_filter_merges_group_names_into_include():
    args = make_args(["--include", "1234567890", "--include-chat", "Family Group"])
    filter_chat = build_chat_filter(_android_msg_db(), args)
    assert filter_chat[0] == ["1234567890", (FAMILY_JID, True)]
    assert filter_chat[1] is None


def test_build_chat_filter_merges_group_names_into_exclude():
    args = make_args(["--exclude", "0987654321", "--exclude-chat", "Family Group"])
    filter_chat = build_chat_filter(_android_msg_db(), args)
    assert filter_chat[0] is None
    assert filter_chat[1] == ["0987654321", (FAMILY_JID, True)]


# validate_chat_filters


def test_validate_phone_filter_accepts_numbers():
    parser = setup_argument_parser()
    validate_chat_filters(parser, ["1234567890"])


def test_validate_phone_filter_rejects_non_numeric(capsys):
    parser = setup_argument_parser()
    with pytest.raises(SystemExit):
        validate_chat_filters(parser, ["family group"])
    assert "Enter a phone number in the chat filter" in capsys.readouterr().err


def test_validate_group_name_filter_accepts_names():
    parser = setup_argument_parser()
    validate_chat_filters(parser, ["Family Group"], FilterType.GROUP_NAME)
    validate_chat_filters(parser, ["Doe's birthday"], FilterType.GROUP_NAME)


@pytest.mark.parametrize("value", ["", "   "])
def test_validate_group_name_filter_rejects_empty_names(value):
    parser = setup_argument_parser()
    with pytest.raises(SystemExit):
        validate_chat_filters(parser, [value], FilterType.GROUP_NAME)


# Argument validation


def test_include_and_exclude_filters_cannot_be_combined():
    parser = setup_argument_parser()
    args = make_args(["--include", "1234567890", "--exclude-chat", "Family Group"])
    with pytest.raises(SystemExit):
        validate_args(parser, args)


def test_group_include_and_exclude_filters_cannot_be_combined():
    parser = setup_argument_parser()
    args = make_args(["--include-chat", "Family Group", "--exclude-chat", "Work"])
    with pytest.raises(SystemExit):
        validate_args(parser, args)


def test_group_filter_alone_is_valid():
    parser = setup_argument_parser()
    args = make_args(["--include-chat", "Family Group"])
    validate_args(parser, args)
    assert build_chat_filter(_android_msg_db(), args)[0] == [(FAMILY_JID, True)]


# Group name resolution


def _android_msg_db():
    """Android message database with a couple of groups and a private chat."""
    db = sqlite3.connect(":memory:")
    db.row_factory = sqlite3.Row
    db.execute("CREATE TABLE jid (_id INTEGER PRIMARY KEY, raw_string TEXT, type INTEGER)")
    db.execute("CREATE TABLE chat (_id INTEGER PRIMARY KEY, jid_row_id INTEGER, subject TEXT)")
    db.executemany("INSERT INTO jid VALUES (?, ?, ?)", [
        (1, "15550001111@s.whatsapp.net", 0),
        (2, FAMILY_JID, 1),
        (3, WORK_JID, 1),
    ])
    db.executemany("INSERT INTO chat VALUES (?, ?, ?)", [
        (10, 1, None),
        (11, 2, "Family Group"),
        (12, 3, "Work Group"),
    ])
    return db


def _ios_msg_db():
    db = sqlite3.connect(":memory:")
    db.row_factory = sqlite3.Row
    db.execute(
        "CREATE TABLE ZWACHATSESSION (Z_PK INTEGER PRIMARY KEY, ZCONTACTJID TEXT, "
        "ZGROUPINFO INTEGER, ZPARTNERNAME TEXT)")
    db.executemany("INSERT INTO ZWACHATSESSION VALUES (?, ?, ?, ?)", [
        (1, "15550001111@s.whatsapp.net", None, "+1555 000 1111"),
        (2, FAMILY_JID, 1, "Family Group"),
        (3, WORK_JID, 1, "Work Group"),
    ])
    return db


def test_find_group_jids_by_name_android():
    args = make_args([])
    assert find_group_jids_by_name(_android_msg_db(), args, "Family") == {FAMILY_JID}


def test_find_group_jids_by_name_is_case_insensitive_and_substring():
    args = make_args([])
    assert find_group_jids_by_name(_android_msg_db(), args, "group") == {FAMILY_JID, WORK_JID}


def test_find_group_jids_by_name_ignores_private_chats():
    args = make_args([])
    # The private chat has no subject, and only group rows may match.
    assert find_group_jids_by_name(_android_msg_db(), args, "1555") == set()


def test_find_group_jids_by_name_treats_wildcards_literally():
    db = _android_msg_db()
    db.execute("INSERT INTO chat VALUES (13, 3, '50% off')")
    db.execute("DELETE FROM chat WHERE _id = 12")
    args = make_args([])
    assert find_group_jids_by_name(db, args, "50%") == {WORK_JID}
    assert find_group_jids_by_name(db, args, "50x") == set()


def test_find_group_jids_by_name_ios():
    args = make_ios_args([])
    assert find_group_jids_by_name(_ios_msg_db(), args, "work") == {WORK_JID}


def test_find_group_jids_by_name_falls_back_to_contacts(tmp_path):
    # Older Android exports keep the group name in wa_contacts only.
    contacts_db = tmp_path / "wa.db"
    with sqlite3.connect(contacts_db) as db:
        db.execute("CREATE TABLE wa_contacts (jid TEXT, display_name TEXT, wa_name TEXT)")
        db.executemany("INSERT INTO wa_contacts VALUES (?, ?, ?)", [
            (FAMILY_JID, "Family Group", None),
            ("15550001111@s.whatsapp.net", "Someone", None),
        ])
    args = make_args(["--wa", str(contacts_db)])
    empty_msg_db = sqlite3.connect(":memory:")
    assert find_group_jids_by_name(empty_msg_db, args, "Family") == {FAMILY_JID}


def test_build_chat_filter_resolves_group_names_to_jids():
    args = make_args(["--include-chat", "Family Group"])
    filter_chat = build_chat_filter(_android_msg_db(), args)
    assert filter_chat[0] == [(FAMILY_JID, True)]
    assert filter_chat[1] is None


def test_build_chat_filter_keeps_phone_entries():
    args = make_args(["--include", "15550001111", "--include-chat", "Family Group"])
    filter_chat = build_chat_filter(_android_msg_db(), args)
    assert filter_chat[0] == ["15550001111", (FAMILY_JID, True)]


def test_build_chat_filter_resolves_excludes():
    args = make_args(["--exclude-chat", "Work Group"])
    filter_chat = build_chat_filter(_android_msg_db(), args)
    assert filter_chat == (None, [(WORK_JID, True)])


def test_build_chat_filter_unmatched_exclude_is_empty():
    # An unmatched exclude is a harmless no-op.
    args = make_args(["--exclude-chat", "Missing Group"])
    assert build_chat_filter(_android_msg_db(), args) == (None, None)


def test_build_chat_filter_errors_when_include_matches_nothing():
    args = make_args(["--include-chat", "Missing Group"])
    with pytest.raises(SystemExit) as error:
        build_chat_filter(_android_msg_db(), args)
    assert error.value.code == 7


def test_build_chat_filter_keeps_phone_filter_when_group_missing(caplog):
    args = make_args(["--include", "15550001111", "--include-chat", "Missing Group"])
    filter_chat = build_chat_filter(_android_msg_db(), args)
    assert filter_chat[0] == ["15550001111"]
    assert any("Missing Group" in record.getMessage() for record in caplog.records)


def test_build_chat_filter_without_group_filters_preserves_phone_filter():
    args = make_args(["--include", "15550001111"])
    assert build_chat_filter(_android_msg_db(), args) == (["15550001111"], None)


# The generated group conditions must be valid SQL with the intended semantics.


def _chat_db():
    db = sqlite3.connect(":memory:")
    db.row_factory = sqlite3.Row
    db.execute("CREATE TABLE m (key_remote_jid TEXT, remote_resource TEXT)")
    db.execute("CREATE TABLE jid (raw_string TEXT, type INTEGER)")
    db.executemany("INSERT INTO jid VALUES (?, ?)", [
        ("15550001111@s.whatsapp.net", 0),
        (FAMILY_JID, 1),
        (WORK_JID, 2),  # type 2: not a group in this schema
    ])
    db.executemany("INSERT INTO m VALUES (?, ?)", [
        ("15550001111@s.whatsapp.net", None),           # private chat message
        (FAMILY_JID, "15550002222"),                    # group message
        (WORK_JID, None),                               # non-group row
    ])
    return db


def _fetch(db, filter_chat):
    condition = get_chat_condition(
        filter_chat[0], True, ["m.key_remote_jid", "m.remote_resource"], "jid", "android")
    return {row["key_remote_jid"] for row in db.execute(
        f"""SELECT m.key_remote_jid FROM m
            INNER JOIN jid ON m.key_remote_jid = jid.raw_string
            WHERE 1=1 {condition}""")}


def test_group_only_condition_selects_groups_only():
    db = _chat_db()
    selected = _fetch(db, ([(FAMILY_JID, True)], None))
    assert selected == {FAMILY_JID}


def test_group_only_condition_without_group_match_selects_nothing():
    db = _chat_db()
    selected = _fetch(db, ([("999999999-999999999@g.us", True)], None))
    assert selected == set()


def test_phone_and_group_conditions_are_ored():
    db = _chat_db()
    selected = _fetch(db, (["15550001111", (FAMILY_JID, True)], None))
    assert selected == {"15550001111@s.whatsapp.net", FAMILY_JID}


def test_group_only_exclude_condition():
    db = _chat_db()
    condition = get_chat_condition(
        [(FAMILY_JID, True)], False,
        ["m.key_remote_jid", "m.remote_resource"], "jid", "android")
    selected = {row["key_remote_jid"] for row in db.execute(
        f"""SELECT m.key_remote_jid FROM m
            INNER JOIN jid ON m.key_remote_jid = jid.raw_string
            WHERE 1=1 {condition}""")}
    # The matching group is dropped, everything else stays.
    assert selected == {"15550001111@s.whatsapp.net", WORK_JID}


# Private, group and status messages, with the sender as the exporter reads it:
# only messages other people sent to a group or posted as a status carry one.
EXCLUDE_ROWS = [
    ("private A", "15550001111@s.whatsapp.net", None, 0),
    ("private B", "15550002222@s.whatsapp.net", None, 0),
    ("A in group", FAMILY_JID, "15550001111@s.whatsapp.net", 1),
    ("B in group", FAMILY_JID, "15550002222@s.whatsapp.net", 1),
    ("me in group", FAMILY_JID, None, 1),
    ("A in status", "status@broadcast", "15550001111@s.whatsapp.net", 5),
    ("B in status", "status@broadcast", "15550002222@s.whatsapp.net", 5),
    ("me in status", "status@broadcast", None, 5),
]


@pytest.mark.parametrize("platform", ["android", "ios"])
@pytest.mark.parametrize("excluded, dropped", [
    (["15550001111"], {"private A", "A in group", "A in status"}),
    (["15550001111", "15550002222"],
     {"private A", "private B", "A in group", "B in group", "A in status", "B in status"}),
    (["15550009999"], set()),
    ([FAMILY_JID], {"A in group", "B in group", "me in group"}),
    (["15550001111", (FAMILY_JID, True)],
     {"private A", "A in group", "B in group", "me in group", "A in status"}),
])
def test_phone_exclude_condition_drops_only_matches(platform, excluded, dropped):
    db = sqlite3.connect(":memory:")
    db.execute("CREATE TABLE m (body TEXT, chat_jid TEXT, sender_jid TEXT, type INTEGER, ZGROUPINFO INTEGER)")
    db.executemany(
        "INSERT INTO m VALUES (?, ?, ?, ?, ?)",
        [(*row, 1 if row[3] == 1 else None) for row in EXCLUDE_ROWS])
    condition = get_chat_condition(
        excluded, False, ["chat_jid", "sender_jid"],
        "m" if platform == "android" else "ZGROUPINFO", platform)
    selected = {row[0] for row in db.execute(f"SELECT body FROM m WHERE 1=1 {condition}")}
    assert selected == {row[0] for row in EXCLUDE_ROWS} - dropped
