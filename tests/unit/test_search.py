"""Unit tests for Bookarr search command building, reply parsing and grouping."""

from pathlib import Path

import pytest
from loguru import logger

from bookarr.config import ChannelConfig
from bookarr.events import IrcMessage
from bookarr.library import OwnedBook
from bookarr.search import (
    Candidate,
    ChannelSearchState,
    Query,
    build_candidate_groups,
    candidate_matches_query,
    default_parse_result,
)

pytestmark = pytest.mark.unit


def msg(text, sender="searchbot", network="undernet", channel="#Bookz"):
    return IrcMessage(network=network, sender=sender, target=channel, text=text)


def test_default_parse_result_variants():
    assert default_parse_result("#101 Author - Book.epub", "bot") == ("bot", 101, "Author - Book.epub")
    assert default_parse_result("pack 42 Title.mobi", "bot") == ("bot", 42, "Title.mobi")
    assert default_parse_result("xdcc send #7 'Some Title.pdf'", "bot") == ("bot", 7, "Some Title.pdf")
    assert default_parse_result("#5 Book.epub (2MB)", "bot") == ("bot", 5, "Book.epub")
    assert default_parse_result("no marker Book.epub", "bot") is None
    assert default_parse_result("#10 Book.txt", "bot") is None


def test_channel_state_custom_pattern_and_auto_detect():
    custom = ChannelSearchState(
        ChannelConfig(
            "#Bookz",
            "undernet",
            search_command="@find {query}",
            result_pattern=r"\[(?P<pack>\d+)\] (?P<filename>.+\.epub) by (?P<bot>\S+)",
        )
    )
    assert custom.channel.name == "#Bookz"
    assert custom.command_for("Tolkien") == "@find Tolkien"
    cand = custom.parse(msg("[12] Author - Title.epub by bota"))
    assert cand == Candidate("undernet", "#Bookz", "bota", 12, "Author - Title.epub", "Title", "Author")
    assert custom.parse(msg("garbage")) is None

    optional = ChannelSearchState(
        ChannelConfig("#Bookz", "undernet", result_pattern=r"(?P<pack>\d+)?(?P<filename>.*)?")
    )
    assert optional.parse(msg("")) is None
    no_bot = ChannelSearchState(
        ChannelConfig("#Bookz", "undernet", result_pattern=r"#(?P<pack>\d+) (?P<filename>.+\.epub)")
    )
    no_bot_cand = no_bot.parse(msg("#12 Book.epub", sender="botx"))
    assert no_bot_cand is not None and no_bot_cand.bot == "botx"

    auto = ChannelSearchState(ChannelConfig("#Bookz", "undernet", search_command=""))
    assert auto.command_for("Tolkien") == "@search Tolkien"
    first = auto.parse(msg("xdcc #5 First.epub", sender="botx"))
    assert first is not None and auto.detected_bot == "botx"
    assert auto.parse(msg("xdcc #6 Second.epub", sender="boty")) is None
    restricted = ChannelSearchState(ChannelConfig("#Bookz", "undernet", search_bot="realbot"))
    assert restricted.parse(msg("xdcc #9 Nope.epub", sender="other")) is None


def test_candidate_query_matching_and_groups():
    a = Candidate("undernet", "#Bookz", "bot1", 1, "Author - Title.epub", "Title", "Author")
    b = Candidate("irchighway", "#ebooks", "bot2", 1, "Author - Title.epub", "Title", "Author")
    unknown = Candidate("undernet", "#Bookz", "bot3", 2, "Title.epub", "Title", None)
    other = Candidate("undernet", "#Bookz", "bot4", 3, "Other - Title.epub", "Title", "Other")
    assert candidate_matches_query(a, Query("author", " AUTHOR "))
    assert candidate_matches_query(unknown, Query("author", "Anyone"))
    assert not candidate_matches_query(other, Query("author", "Author"))
    assert candidate_matches_query(a, Query("title", "title"))
    assert not candidate_matches_query(unknown, Query("title", "Other"))
    owned = [OwnedBook(Path("/lib/x.epub"), "Title", "Author", ".epub")]
    assert build_candidate_groups(Query("title", "Unrelated"), [a], []) == []
    groups = build_candidate_groups(Query("title", "Title"), [a, b, a, unknown], [])
    assert len(groups) == 1 and groups[0].title_key == "title"
    assert [c.network for c in groups[0].candidates] == ["undernet", "irchighway", "undernet"]
    assert build_candidate_groups(Query("title", "Title"), [a], owned) == []


def test_non_numeric_custom_pack_returns_none():
    state = ChannelSearchState(
        ChannelConfig("#Bookz", "undernet", result_pattern=r"\[(?P<pack>\w+)\] (?P<filename>.+\.epub)")
    )
    assert state.parse(msg("[abc] Book.epub")) is None


def test_dedupe_uses_bot_and_pack_globally():
    first = Candidate("undernet", "#Bookz", "bot1", 101, "Author - Title.epub", "Title", "Author")
    second = Candidate("undernet", "#Other", "bot1", 101, "Author - Title.epub", "Title", "Author")
    groups = build_candidate_groups(Query("title", "Title"), [first, second], [])
    assert [c.channel for c in groups[0].candidates] == ["#Bookz"]


def test_unparseable_reply_logs_debug():
    state = ChannelSearchState(ChannelConfig("#Bookz", "undernet"))
    logged: list[str] = []
    handler_id = logger.add(lambda m: logged.append(str(m)), level="DEBUG")
    try:
        assert state.parse(msg("garbage not a reply")) is None
    finally:
        logger.remove(handler_id)
    assert any("unparseable" in line.lower() or "ignored" in line.lower() for line in logged)


def test_pm_reply_keeps_configured_channel():
    state = ChannelSearchState(ChannelConfig("#Bookz", "undernet", search_bot="bot1"))
    candidate = state.parse(msg("xdcc #5 Author - Title.epub", sender="bot1", channel="bookarr"))
    assert candidate is not None
    assert candidate.channel == "#Bookz"


def test_auto_detect_tracks_sender_not_pattern_bot():
    state = ChannelSearchState(
        ChannelConfig(
            "#Bookz",
            "undernet",
            search_command="",
            result_pattern=r"(?P<pack>\d+) (?P<filename>\S+\.epub) (?P<bot>\S+)",
        )
    )
    first = state.parse(msg("1 First.epub DisplayBot", sender="realbot"))
    assert first is not None
    assert state.detected_bot == "realbot"
    assert state.parse(msg("2 Second.epub OtherDisplay", sender="otherbot")) is None
    assert state.parse(msg("3 Third.epub DisplayBot", sender="RealBot")) is not None


def test_search_bot_and_auto_detect_are_case_insensitive():
    restricted = ChannelSearchState(ChannelConfig("#Bookz", "undernet", search_bot="bot"))
    assert restricted.parse(msg("xdcc #5 Author - Title.epub", sender="Bot")) is not None
    auto = ChannelSearchState(ChannelConfig("#Bookz", "undernet", search_command=""))
    assert auto.parse(msg("xdcc #5 First.epub", sender="BotX")) is not None
    assert auto.parse(msg("xdcc #6 Second.epub", sender="botx")) is not None


def test_default_parse_result_strips_bot_prefix():
    assert default_parse_result("BotName: #101 Author - Title.epub", "bot") == ("bot", 101, "Author - Title.epub")


def test_default_and_custom_parsers_reject_non_positive_pack_numbers():
    assert default_parse_result("#0 Book.epub", "bot") is None
    custom = ChannelSearchState(
        ChannelConfig("#Bookz", "undernet", result_pattern=r"(?P<pack>-?\d+) (?P<filename>.+\.epub)")
    )
    assert custom.parse(msg("-5 Book.epub")) is None
    assert custom.parse(msg("0 Book.epub")) is None
    assert custom.parse(msg("1000000 Book.epub")) is None
    assert custom.parse(msg("101 Book.epub")) is not None


def test_default_parse_result_ignores_pack_markers_inside_filenames():
    assert default_parse_result("Author - Book #2.epub (pack 45)", "bot") == ("bot", 45, "Author - Book #2.epub")
    assert default_parse_result("The Backpack 2.epub", "bot") is None


def test_dedupe_keeps_same_bot_pack_on_different_networks():
    first = Candidate("undernet", "#Bookz", "bot1", 101, "Author - Title.epub", "Title", "Author")
    second = Candidate("irchighway", "#ebooks", "bot1", 101, "Author - Title.epub", "Title", "Author")
    groups = build_candidate_groups(Query("title", "Title"), [first, second], [])
    assert [c.network for c in groups[0].candidates] == ["undernet", "irchighway"]


def test_dedupe_treats_bot_nick_case_insensitively():
    first = Candidate("undernet", "#Bookz", "SearchBot", 101, "Author - Title.epub", "Title", "Author")
    second = Candidate("undernet", "#Bookz", "searchbot", 101, "Author - Title.epub", "Title", "Author")
    groups = build_candidate_groups(Query("title", "Title"), [first, second], [])
    assert len(groups) == 1 and len(groups[0].candidates) == 1


def test_default_parse_result_strips_leading_decorations():
    assert default_parse_result("#101 (2 MB) Author - Title.epub", "bot") == ("bot", 101, "Author - Title.epub")
    assert default_parse_result("#101 (2 MB) Title.epub", "bot") == ("bot", 101, "Title.epub")
    assert default_parse_result("Bot: Author - Title.epub (#101)", "bot") == ("bot", 101, "Author - Title.epub")


def test_custom_pattern_with_invalid_bot_group_is_ignored():
    state = ChannelSearchState(
        ChannelConfig("#Bookz", "undernet", result_pattern=r"(?P<pack>\d+) (?P<filename>.+\.epub) (?P<bot>.+)")
    )
    assert state.parse(msg("1 Book.epub bad bot")) is None
    assert state.parse(msg("1 Book.epub bad\rbot")) is None
