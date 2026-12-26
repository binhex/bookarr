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
    author_query_variant,
    build_candidate_groups,
    candidate_matches_query,
    default_parse_result,
    filter_allowed_formats,
    parse_search_results_text,
)
from bookarr.xdcc import DccOffer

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


def test_author_query_variant_skips_separator_and_ordinary_short_names():
    assert author_query_variant("Terry Pratchett and Neil Gaiman") is None
    assert author_query_variant("TL AND Swan") == "T L AND Swan"
    assert author_query_variant("AND") is None
    assert author_query_variant("Dan Brown") is None
    assert author_query_variant("Sly") is None
    assert author_query_variant("Ursula Le Guin") is None
    assert author_query_variant("Ali Hazelwood") is None
    assert author_query_variant("AJ Smith") == "A J Smith"


def test_author_query_variant_spaces_short_alphabetic_tokens():
    assert author_query_variant("tl swan") == "t l swan"
    assert author_query_variant("JK Rowling") == "J K Rowling"
    assert author_query_variant("jrr tolkien") == "j r r tolkien"
    assert author_query_variant("Stephen King") is None
    assert author_query_variant("T.L. Swan") is None
    assert author_query_variant("") is None


def test_author_query_variant_ignores_non_initials_and_non_ascii_tokens():
    assert author_query_variant("A ABCD TL2 ÉL") is None


def test_candidate_query_matching_and_groups():
    a = Candidate("undernet", "#Bookz", "bot1", 1, "Author - Title.epub", "Title", "Author")
    b = Candidate("irchighway", "#ebooks", "bot2", 1, "Author - Title.epub", "Title", "Author")
    unknown = Candidate("undernet", "#Bookz", "bot3", 2, "Title.epub", "Title", None)
    other = Candidate("undernet", "#Bookz", "bot4", 3, "Other - Title.epub", "Title", "Other")
    assert candidate_matches_query(a, Query("author", " AUTHOR "))
    assert not candidate_matches_query(unknown, Query("author", "Anyone"))
    assert not candidate_matches_query(other, Query("author", "Author"))
    assert candidate_matches_query(
        Candidate("undernet", "#Bookz", "bot5", 4, "Fifty Shades.epub", "Fifty Shades", "James, E. L."),
        Query("author", "el james"),
    )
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


def test_parse_search_results_text_live_format():
    text = (
        "Search results from SearchBot\n"
        "!Bsk J K Rowling - The Ickabog.epub  ::INFO:: 6.7MB\n"
        "!Ook J K Rowling - The Ickabog (UK) (epub).epub  ::INFO:: 362KB ::HASH:: abc\n"
        "!Ook J K Rowling - The Ickabog (UK) (epub).rar\n"
        "!Oatmeal J K Rowling - The Ickabog.epub\n"
        "!Bsk Bad\x01Name.epub\n"
    )
    candidates = parse_search_results_text(text, network="undernet", channel="#Bookz")
    assert [(c.bot, c.filename, c.title, c.author) for c in candidates] == [
        ("Bsk", "J K Rowling - The Ickabog.epub", "The Ickabog", "J K Rowling"),
        ("Ook", "J K Rowling - The Ickabog (UK) (epub).epub", "The Ickabog", "J K Rowling"),
        ("Oatmeal", "J K Rowling - The Ickabog.epub", "The Ickabog", "J K Rowling"),
    ]
    assert all(c.network == "undernet" and c.channel == "#Bookz" for c in candidates)
    assert candidates[0].request == "!Bsk J K Rowling - The Ickabog.epub"
    assert candidates[0].request_target == "#Bookz"
    assert candidates[0].pack_number == 1788900606287462975
    assert candidates[0].pack_number != candidates[2].pack_number


def test_parse_search_results_text_rejects_overlong_trigger():
    filename = "A" * 600 + ".epub"
    assert parse_search_results_text(f"!Bsk {filename}\n", network="undernet", channel="#Bookz") == []


def test_parse_search_results_text_rejects_near_limit_trigger_with_prefix_margin():
    filename = "A" * 430 + ".epub"
    assert parse_search_results_text(f"!Bsk {filename}\n", network="undernet", channel="#Bookz") == []


def test_parse_search_results_text_worst_case_prefix_boundary():
    accepted = "A" * 165 + ".epub"
    rejected = "A" * 166 + ".epub"
    assert len(parse_search_results_text(f"!Bsk {accepted}\n", network="undernet", channel="#Bookz")) == 1
    assert parse_search_results_text(f"!Bsk {rejected}\n", network="undernet", channel="#Bookz") == []


def test_annotated_live_result_matches_title_query_and_owned_book():
    candidates = parse_search_results_text(
        "!Ook J K Rowling - The Ickabog (UK) (epub).epub\n", network="undernet", channel="#Bookz"
    )
    assert candidates[0].title == "The Ickabog"
    groups = build_candidate_groups(Query("title", "The Ickabog"), candidates, [])
    assert len(groups) == 1 and groups[0].candidates == (candidates[0],)
    owned = [OwnedBook(Path("/lib/ickabog.epub"), "The Ickabog", "J K Rowling", ".epub")]
    assert build_candidate_groups(Query("title", "The Ickabog"), candidates, owned) == []


def test_live_result_with_trailing_repeated_author_matches_title_and_ownership():
    candidates = parse_search_results_text(
        "!Bsk Rowling, J. K. - The Ickabog - Rowling, J. K_.epub  ::INFO:: 89.3MB\n",
        network="undernet",
        channel="#Bookz",
    )
    assert len(candidates) == 1
    assert candidates[0].title == "The Ickabog"
    assert candidates[0].author == "Rowling, J. K."
    groups = build_candidate_groups(Query("title", "The Ickabog"), candidates, [])
    assert len(groups) == 1 and groups[0].candidates == (candidates[0],)
    owned = [OwnedBook(Path("/lib/ickabog.epub"), "The Ickabog", "J. K. Rowling", ".epub")]
    assert build_candidate_groups(Query("title", "The Ickabog"), candidates, owned) == []


def test_annotated_title_stripping_preserves_non_format_parentheses():
    candidates = parse_search_results_text(
        "!Bsk Frank Herbert - Dune (Dune Chronicles, Book 1).epub\n", network="undernet", channel="#Bookz"
    )
    assert candidates[0].title == "Dune (Dune Chronicles, Book 1)"
    groups = build_candidate_groups(Query("title", "Dune (Dune Chronicles, Book 1)"), candidates, [])
    assert len(groups) == 1


def test_live_archive_queries_filter_unrelated_formats():
    text = (
        "!AlternaServ [Book] UFO.Crash.Secrets.at.Wright.Patterson.Air.Force.Base.James.W.Moseley.pdf\n"
        "!AlternaServ McAndrew,_James_-_Roswell_Report;_Fact_vs._Fiction_(1995).pdf\n"
        "!adiroman The Sun Down Motel by Simone St. James.epub\n"
        "!Bsk James,_E._L._-_Fifty_Shades_of_Grey.epub\n"
        "!artemis_serv 062a76aa057f | brave vessel_ the true tale of the castaways.epub\n"
        "!Bsk Warhammer_40K_-_[Blood_Angels_02]_-_Deus_Sanguinius_-_James_Swallow.epub\n"
    )
    candidates = parse_search_results_text(text, network="undernet", channel="#Bookz")
    parsed = [(c.author, c.title) for c in candidates]
    assert parsed == [
        (None, "UFO.Crash.Secrets.at.Wright.Patterson.Air.Force.Base.James.W.Moseley"),
        ("McAndrew, James", "Roswell Report; Fact vs. Fiction (1995)"),
        ("Simone St. James", "The Sun Down Motel"),
        ("James, E. L.", "Fifty Shades of Grey"),
        (None, "brave vessel the true tale of the castaways"),
        ("James Swallow", "Deus Sanguinius"),
    ]
    author_groups = build_candidate_groups(Query("author", "el james"), candidates, [])
    assert [group.candidates[0].title for group in author_groups] == ["Fifty Shades of Grey"]
    warhammer_groups = build_candidate_groups(Query("author", "James Swallow"), candidates, [])
    assert [group.candidates[0].title for group in warhammer_groups] == ["Deus Sanguinius"]
    title_groups = build_candidate_groups(Query("title", "The Sun Down Motel"), candidates, [])
    assert [group.candidates[0].author for group in title_groups] == ["Simone St. James"]


def test_trailing_annotation_is_stripped_from_author():
    candidates = parse_search_results_text(
        "!adiroman The Sun Down Motel by Simone St. James (epub).epub\n", network="undernet", channel="#Bookz"
    )
    assert (candidates[0].author, candidates[0].title) == ("Simone St. James", "The Sun Down Motel")
    groups = build_candidate_groups(Query("author", "Simone St. James"), candidates, [])
    assert len(groups) == 1


def test_channel_reply_trailing_annotation_is_stripped_from_author():
    state = ChannelSearchState(ChannelConfig("#Bookz", "undernet"))
    candidate = state.parse(msg("#12 The Sun Down Motel by Simone St. James (epub).epub"))
    assert candidate is not None
    assert (candidate.author, candidate.title) == ("Simone St. James", "The Sun Down Motel")


def test_series_filename_with_title_parts_and_trailing_annotation():
    candidates = parse_search_results_text(
        "!Bsk Warhammer_40K_-_[Blood_Angels_02]_-_Deus_Sanguinius_-_Part_2_-_James_Swallow_[epub].epub\n",
        network="undernet",
        channel="#Bookz",
    )
    assert (candidates[0].author, candidates[0].title) == ("James Swallow", "Deus Sanguinius - Part 2")


def test_title_only_by_filename_archive_remains_unparsed():
    candidates = parse_search_results_text("!Bsk Death by Black Hole.epub\n", network="undernet", channel="#Bookz")
    assert (candidates[0].author, candidates[0].title) == (None, "Death by Black Hole")
    groups = build_candidate_groups(Query("title", "Death by Black Hole"), candidates, [])
    assert len(groups) == 1


def test_pinned_bot_notice_strips_italic_formatting():
    state = ChannelSearchState(ChannelConfig("#Bookz", "undernet"))
    state.observe_private_sender(
        "SearchOok", '<<SearchBot>> Your search for "\x1dTitle\x1d" has been accepted. Searching...', "Title"
    )
    assert state.trusts_private_sender("SearchOok")


def test_private_sender_observation_auto_detects_bot_on_custom_channel():
    state = ChannelSearchState(ChannelConfig("#Custom", "net"))
    state.observe_private_sender(
        "Oatmeal", '<<SearchBot>> Your search for "Title" has been accepted. Searching...', "Title"
    )
    assert state.trusts_private_sender("Oatmeal")
    assert not state.trusts_private_sender("OtherBot")


def test_private_sender_observation_rejects_unpinned_sender_on_default_channel():
    state = ChannelSearchState(ChannelConfig("#Bookz", "undernet"))
    state.observe_private_sender(
        "Oatmeal", '<<SearchBot>> Your search for "Title" has been accepted. Searching...', "Title"
    )
    assert not state.trusts_private_sender("Oatmeal")


def test_private_sender_observation_rejects_empty_sender_on_custom_channel():
    state = ChannelSearchState(ChannelConfig("#Custom", "net"))
    state.observe_private_sender("", '<<SearchBot>> Your search for "Title" has been accepted. Searching...', "Title")
    assert not state.trusts_private_sender("")


def test_private_sender_observation_only_trusts_first_custom_sender():
    state = ChannelSearchState(ChannelConfig("#Custom", "net"))
    notice = '<<SearchBot>> Your search for "Title" has been accepted. Searching...'
    state.observe_private_sender("Oatmeal", notice, "Title")
    state.observe_private_sender("Attacker", notice, "Title")
    assert state.trusts_private_sender("Oatmeal")
    assert not state.trusts_private_sender("Attacker")


def test_private_sender_observation_accepts_punctuation_normalized_notice_query():
    state = ChannelSearchState(ChannelConfig("#Bookz", "undernet"))
    state.observe_private_sender(
        "SearchOok",
        '\x031,9\x16\x02<<SearchBot>>\x02\x16 Your search for "\x0312,09T L Swan\x0301,09" has been accepted. Search...',
        "T.L. Swan",
    )
    assert state.trusts_private_sender("SearchOok")


def test_private_sender_observation_accepts_apostrophe_in_single_quoted_notice():
    state = ChannelSearchState(ChannelConfig("#Bookz", "undernet"))
    state.observe_private_sender(
        "SearchOok",
        "<<SearchBot>> Your search for 'Devil's Advocate' has been accepted. Searching...",
        "Devil's Advocate",
    )
    assert state.trusts_private_sender("SearchOok")


def test_private_sender_observation_accepts_double_quote_in_double_quoted_notice():
    state = ChannelSearchState(ChannelConfig("#Bookz", "undernet"))
    state.observe_private_sender(
        "SearchOok",
        '<<SearchBot>> Your search for "Dune "Messiah"" has been accepted. Searching...',
        'Dune "Messiah"',
    )
    assert state.trusts_private_sender("SearchOok")


def test_private_sender_observation_ignores_stray_apostrophes_around_notice_quote():
    state = ChannelSearchState(ChannelConfig("#Bookz", "undernet"))
    state.observe_private_sender(
        "SearchOok",
        "<<SearchBot>> don't your search for \"Title\" has been accepted. you're welcome",
        "Title",
    )
    assert state.trusts_private_sender("SearchOok")


def test_private_sender_observation_accepts_single_quoted_punctuation_query():
    state = ChannelSearchState(ChannelConfig("#Bookz", "undernet"))
    state.observe_private_sender(
        "SearchOok",
        "<<SearchBot>> Your search for 'T L Swan' has been accepted. Searching...",
        "T.L. Swan",
    )
    assert state.trusts_private_sender("SearchOok")


def test_private_sender_observation_rejects_punctuation_only_notice_query():
    state = ChannelSearchState(ChannelConfig("#Bookz", "undernet"))
    state.observe_private_sender(
        "SearchOok", '<<SearchBot>> Your search for "!!!" has been accepted. Searching...', "!!!"
    )
    assert not state.trusts_private_sender("SearchOok")


def test_private_sender_observation_rejects_punctuation_normalized_mismatch():
    state = ChannelSearchState(ChannelConfig("#Bookz", "undernet"))
    state.observe_private_sender(
        "SearchOok", '<<SearchBot>> Your search for "T L Other" has been accepted. Searching...', "T.L. Swan"
    )
    assert not state.trusts_private_sender("SearchOok")


def test_private_sender_observation_rejects_query_matching_internal_quote_subspan():
    state = ChannelSearchState(ChannelConfig("#Bookz", "undernet"))
    state.observe_private_sender(
        "SearchOok",
        "<<SearchBot>> Your search for 'Devil's Advocate' has been accepted. Searching...",
        "Devil",
    )
    assert not state.trusts_private_sender("SearchOok")


def test_private_sender_observation_accepts_trailing_quoted_text():
    state = ChannelSearchState(ChannelConfig("#Bookz", "undernet"))
    state.observe_private_sender(
        "SearchOok",
        '<<SearchBot>> Your search for "Title" has been accepted. Searching for "Other"',
        "Title",
    )
    assert state.trusts_private_sender("SearchOok")


def test_private_sender_observation_accepts_trailing_quoted_text_without_search_phrase():
    state = ChannelSearchState(ChannelConfig("#Bookz", "undernet"))
    state.observe_private_sender(
        "SearchOok",
        '<<SearchBot>> Your search for "Title" has been accepted. See "Other"',
        "Title",
    )
    assert state.trusts_private_sender("SearchOok")


def test_private_sender_observation_accepts_internal_quoted_text_with_trailing_quote():
    state = ChannelSearchState(ChannelConfig("#Bookz", "undernet"))
    state.observe_private_sender(
        "SearchOok",
        '<<SearchBot>> Your search for "The "Miracle" Worker" has been accepted. See "Other"',
        'The "Miracle" Worker',
    )
    assert state.trusts_private_sender("SearchOok")


def test_private_sender_observation_accepts_plural_possessive_query():
    state = ChannelSearchState(ChannelConfig("#Bookz", "undernet"))
    state.observe_private_sender(
        "SearchOok",
        "<<SearchBot>> Your search for 'The Girls' Guide' has been accepted. Searching...",
        "The Girls' Guide",
    )
    assert state.trusts_private_sender("SearchOok")


def test_private_sender_observation_rejects_subspan_before_apostrophe_suffix():
    state = ChannelSearchState(ChannelConfig("#Bookz", "undernet"))
    state.observe_private_sender(
        "SearchOok",
        "<<SearchBot>> Your search for 'Teachers' Lounge' has been accepted. Searching...",
        "Teachers",
    )
    assert not state.trusts_private_sender("SearchOok")


def test_private_sender_observation_accepts_internal_quote_before_continuation_word():
    state = ChannelSearchState(ChannelConfig("#Bookz", "undernet"))
    state.observe_private_sender(
        "SearchOok",
        '<<SearchBot>> Your search for ""I" Is for Innocent" has been accepted. Searching...',
        '"I" Is for Innocent',
    )
    assert state.trusts_private_sender("SearchOok")


def test_private_sender_observation_accepts_plural_possessive_before_continuation_word():
    state = ChannelSearchState(ChannelConfig("#Bookz", "undernet"))
    state.observe_private_sender(
        "SearchOok",
        "<<SearchBot>> Your search for 'Teachers' Results' has been accepted. Searching...",
        "Teachers' Results",
    )
    assert state.trusts_private_sender("SearchOok")


def test_private_sender_observation_rejects_subspan_before_continuation_word():
    state = ChannelSearchState(ChannelConfig("#Bookz", "undernet"))
    state.observe_private_sender(
        "SearchOok",
        "<<SearchBot>> Your search for 'Teachers' Results' has been accepted. Searching...",
        "Teachers",
    )
    assert not state.trusts_private_sender("SearchOok")


def test_private_sender_observation_accepts_query_ending_at_closing_quote():
    state = ChannelSearchState(ChannelConfig("#Bookz", "undernet"))
    state.observe_private_sender("SearchOok", '<<SearchBot>> Your search for "Title"', "Title")
    assert state.trusts_private_sender("SearchOok")


def test_private_sender_observation_rejects_subspan_before_returned_keyword():
    state = ChannelSearchState(ChannelConfig("#Bookz", "undernet"))
    state.observe_private_sender(
        "SearchOok",
        "<<SearchBot>> Your search for 'Teachers' Returned' has been accepted. Searching...",
        "Teachers",
    )
    assert not state.trusts_private_sender("SearchOok")


def test_private_sender_observation_rejects_subspan_before_accepted_keyword():
    state = ChannelSearchState(ChannelConfig("#Bookz", "undernet"))
    state.observe_private_sender(
        "SearchOok",
        "<<SearchBot>> Your search for 'Teachers' Accepted' has been accepted. Searching...",
        "Teachers",
    )
    assert not state.trusts_private_sender("SearchOok")


def test_private_sender_observation_accepts_query_with_continuation_word_inside():
    state = ChannelSearchState(ChannelConfig("#Bookz", "undernet"))
    state.observe_private_sender(
        "SearchOok",
        '<<SearchBot>> Your search for "Title "Accepted" More" has been accepted. Searching...',
        'Title "Accepted" More',
    )
    assert state.trusts_private_sender("SearchOok")


def test_private_sender_observation_rejects_unrelated_notice_tail():
    state = ChannelSearchState(ChannelConfig("#Bookz", "undernet"))
    state.observe_private_sender("SearchOok", '<<SearchBot>> Your search for "Title" failed', "Title")
    assert not state.trusts_private_sender("SearchOok")


@pytest.mark.parametrize(
    "notice",
    [
        '<<SearchBot>> Your search for "Title" has returned 5 matches',
        '<<SearchBot>> Your search for "Title" returned 5 matches',
        '<<SearchBot>> Your search for "Title" accepted',
        '<<SearchBot>> Your search for "Title" searching...',
        '<<SearchBot>> Your search for "Title" is being processed',
        '<<SearchBot>> Your search for "Title" was accepted',
        '<<SearchBot>> Your search for "Title" has been accepted and put into searching queue. Please wait...',
    ],
)
def test_private_sender_observation_accepts_notice_continuation_variants(notice):
    state = ChannelSearchState(ChannelConfig("#Bookz", "undernet"))
    state.observe_private_sender("SearchOok", notice, "Title")
    assert state.trusts_private_sender("SearchOok")


def test_private_sender_observation_accepts_later_matching_phrase_opening():
    state = ChannelSearchState(ChannelConfig("#Bookz", "undernet"))
    state.observe_private_sender(
        "SearchOok",
        '<<SearchBot>> Searching for "Other". Your search for "Title" has been accepted. Searching...',
        "Title",
    )
    assert state.trusts_private_sender("SearchOok")


def test_private_sender_observation_accepts_query_with_internal_quote_ending_notice():
    state = ChannelSearchState(ChannelConfig("#Bookz", "undernet"))
    state.observe_private_sender("SearchOok", '<<SearchBot>> Your search for "A "B" Returned C"', 'A "B" Returned C')
    assert state.trusts_private_sender("SearchOok")


def test_private_sender_observation_rejects_subspan_in_query_ending_notice():
    state = ChannelSearchState(ChannelConfig("#Bookz", "undernet"))
    state.observe_private_sender("SearchOok", '<<SearchBot>> Your search for "A "B" Returned C"', 'A "B"')
    assert not state.trusts_private_sender("SearchOok")


def test_private_sender_observation_accepts_trailing_quoted_text_with_continuation_keyword():
    state = ChannelSearchState(ChannelConfig("#Bookz", "undernet"))
    state.observe_private_sender(
        "SearchOok",
        '<<SearchBot>> Your search for "Title" has been accepted. See "Other" has returned 5 matches',
        "Title",
    )
    assert state.trusts_private_sender("SearchOok")


def test_private_sender_observation_accepts_query_containing_search_phrase():
    state = ChannelSearchState(ChannelConfig("#Bookz", "undernet"))
    state.observe_private_sender(
        "SearchOok",
        '<<SearchBot>> Your search for "How to Be Searching for" has been accepted. Searching...',
        "How to Be Searching for",
    )
    assert state.trusts_private_sender("SearchOok")


def test_private_sender_observation_accepts_single_quoted_notice_with_apostrophe_tail():
    state = ChannelSearchState(ChannelConfig("#Bookz", "undernet"))
    state.observe_private_sender(
        "SearchOok",
        "<<SearchBot>> don't your search for 'Title' has been accepted. you're welcome",
        "Title",
    )
    assert state.trusts_private_sender("SearchOok")


def test_private_sender_observation_rejects_quote_after_continuation_keyword():
    state = ChannelSearchState(ChannelConfig("#Bookz", "undernet"))
    state.observe_private_sender("SearchOok", '<<SearchBot>> Your search for "Title" returned" abc"', "Title")
    assert not state.trusts_private_sender("SearchOok")


def test_private_sender_observation_accepts_possessive_apostrophe_tail():
    state = ChannelSearchState(ChannelConfig("#Bookz", "undernet"))
    state.observe_private_sender(
        "SearchOok",
        "<<SearchBot>> Your search for 'Title' has been accepted. authors' picks",
        "Title",
    )
    assert state.trusts_private_sender("SearchOok")


def test_private_sender_observation_accepts_tail_with_quoted_phrase_and_possessive():
    state = ChannelSearchState(ChannelConfig("#Bookz", "undernet"))
    state.observe_private_sender(
        "SearchOok",
        "<<SearchBot>> Your search for 'Title' has been accepted. See 'Girls' Guide'",
        "Title",
    )
    assert state.trusts_private_sender("SearchOok")


def test_private_sender_observation_accepts_query_with_nested_search_phrase():
    state = ChannelSearchState(ChannelConfig("#Bookz", "undernet"))
    state.observe_private_sender(
        "SearchOok",
        '<<SearchBot>> Your search for "Searching for "Alpha"" has been accepted. Searching...',
        'Searching for "Alpha"',
    )
    assert state.trusts_private_sender("SearchOok")


def test_private_sender_observation_rejects_single_quoted_subspan_in_ending_notice():
    state = ChannelSearchState(ChannelConfig("#Bookz", "undernet"))
    state.observe_private_sender("SearchOok", "<<SearchBot>> Your search for 'A 'B' Returned C'", "A 'B'")
    assert not state.trusts_private_sender("SearchOok")


def test_private_sender_observation_rejects_quote_inside_continuation_phrase_tail():
    state = ChannelSearchState(ChannelConfig("#Bookz", "undernet"))
    state.observe_private_sender("SearchOok", '<<SearchBot>> Your search for "Title" has returned 5 matches"', "Title")
    assert not state.trusts_private_sender("SearchOok")


def test_private_sender_observation_accepts_full_query_with_internal_accepted_period():
    state = ChannelSearchState(ChannelConfig("#Bookz", "undernet"))
    state.observe_private_sender(
        "SearchOok", "<<SearchBot>> Your search for 'Teachers' Accepted. More'", "Teachers' Accepted. More"
    )
    assert state.trusts_private_sender("SearchOok")


def test_private_sender_observation_rejects_subspan_with_internal_accepted_period():
    state = ChannelSearchState(ChannelConfig("#Bookz", "undernet"))
    state.observe_private_sender("SearchOok", "<<SearchBot>> Your search for 'Teachers' Accepted. More'", "Teachers")
    assert not state.trusts_private_sender("SearchOok")


def test_private_sender_observation_rejects_nested_phrase_subspan_trust():
    state = ChannelSearchState(ChannelConfig("#Bookz", "undernet"))
    state.observe_private_sender(
        "SearchOok",
        '<<SearchBot>> Your search for "Book about Searching for "Title"" has been accepted. Searching...',
        "Title",
    )
    assert not state.trusts_private_sender("SearchOok")


def test_private_sender_observation_accepts_was_accepted_and_searching():
    state = ChannelSearchState(ChannelConfig("#Bookz", "undernet"))
    state.observe_private_sender(
        "SearchOok", '<<SearchBot>> Your search for "Title" was accepted and searching...', "Title"
    )
    assert state.trusts_private_sender("SearchOok")


def test_private_sender_observation_accepts_singular_match_variant():
    state = ChannelSearchState(ChannelConfig("#Bookz", "undernet"))
    state.observe_private_sender("SearchOok", '<<SearchBot>> Your search for "Title" has returned 1 match', "Title")
    assert state.trusts_private_sender("SearchOok")


def test_private_sender_observation_accepts_sole_searching_after_sentence():
    state = ChannelSearchState(ChannelConfig("#Bookz", "undernet"))
    state.observe_private_sender("SearchOok", '<<SearchBot>> Please wait. Searching for "Title". Please wait.', "Title")
    assert state.trusts_private_sender("SearchOok")


def test_private_sender_observation_rejects_trailing_searching_phrase_other_query():
    state = ChannelSearchState(ChannelConfig("#Bookz", "undernet"))
    state.observe_private_sender(
        "SearchOok",
        '<<SearchBot>> Your search for "Title" has been accepted. Searching for "Other"',
        "Other",
    )
    assert not state.trusts_private_sender("SearchOok")


def test_private_sender_observation_rejects_unseparated_phrase_quote():
    state = ChannelSearchState(ChannelConfig("#Bookz", "undernet"))
    state.observe_private_sender("SearchOok", '<<SearchBot>> Your search for"Title" has been accepted', "Title")
    assert not state.trusts_private_sender("SearchOok")


def test_private_sender_observation_accepts_semicolon_please_wait_continuation():
    state = ChannelSearchState(ChannelConfig("#Bookz", "undernet"))
    state.observe_private_sender(
        "SearchOok", '<<SearchBot>> Your search for "Title" has been accepted; please wait...', "Title"
    )
    assert state.trusts_private_sender("SearchOok")


def test_private_sender_observation_accepts_being_processed_with_following_sentence():
    state = ChannelSearchState(ChannelConfig("#Bookz", "undernet"))
    state.observe_private_sender(
        "SearchOok", '<<SearchBot>> Your search for "Title" is being processed. Searching...', "Title"
    )
    assert state.trusts_private_sender("SearchOok")


def test_private_sender_observation_accepts_please_wait_with_following_sentence():
    state = ChannelSearchState(ChannelConfig("#Bookz", "undernet"))
    state.observe_private_sender(
        "SearchOok", '<<SearchBot>> Your search for "Title" please wait. Searching...', "Title"
    )
    assert state.trusts_private_sender("SearchOok")


def test_private_sender_observation_rejects_nested_phrase_after_period_in_title():
    state = ChannelSearchState(ChannelConfig("#Bookz", "undernet"))
    state.observe_private_sender(
        "SearchOok",
        '<<SearchBot>> Your search for "T.L. Book about Searching for "Alpha"" has been accepted. Searching...',
        "Alpha",
    )
    assert not state.trusts_private_sender("SearchOok")


def test_private_sender_observation_accepts_sibling_search_phrase_in_same_sentence():
    state = ChannelSearchState(ChannelConfig("#Bookz", "undernet"))
    state.observe_private_sender(
        "SearchOok",
        '<<SearchBot>> Your search for "Other" and your search for "Title" has been accepted. Searching...',
        "Title",
    )
    assert state.trusts_private_sender("SearchOok")


def test_private_sender_observation_rejects_nested_phrase_in_sole_skipped_searching():
    state = ChannelSearchState(ChannelConfig("#Bookz", "undernet"))
    state.observe_private_sender(
        "SearchOok",
        '<<SearchBot>> Please wait. Searching for "Book about Searching for "Title"" has been accepted. Searching...',
        "Title",
    )
    assert not state.trusts_private_sender("SearchOok")


def test_private_sender_observation_rejects_subspan_before_accepted_and_more():
    state = ChannelSearchState(ChannelConfig("#Bookz", "undernet"))
    state.observe_private_sender(
        "SearchOok",
        "<<SearchBot>> Your search for 'Teachers' Accepted and More' has been accepted. Searching...",
        "Teachers",
    )
    assert not state.trusts_private_sender("SearchOok")


def test_private_sender_observation_accepts_comma_searching_for_trailer():
    state = ChannelSearchState(ChannelConfig("#Bookz", "undernet"))
    state.observe_private_sender(
        "SearchOok",
        '<<SearchBot>> Your search for "Title" has been accepted, searching for "Other"',
        "Title",
    )
    assert state.trusts_private_sender("SearchOok")


def test_private_sender_observation_accepts_single_quoted_apostrophe_tail_after_semicolon():
    state = ChannelSearchState(ChannelConfig("#Bookz", "undernet"))
    state.observe_private_sender(
        "SearchOok", "<<SearchBot>> Your search for 'Title' has been accepted; you're welcome", "Title"
    )
    assert state.trusts_private_sender("SearchOok")


def test_private_sender_observation_accepts_and_after_being_processed():
    state = ChannelSearchState(ChannelConfig("#Bookz", "undernet"))
    state.observe_private_sender(
        "SearchOok", '<<SearchBot>> Your search for "Title" is being processed and searching...', "Title"
    )
    assert state.trusts_private_sender("SearchOok")


def test_private_sender_observation_accepts_and_after_please_wait():
    state = ChannelSearchState(ChannelConfig("#Bookz", "undernet"))
    state.observe_private_sender(
        "SearchOok", '<<SearchBot>> Your search for "Title" please wait and searching...', "Title"
    )
    assert state.trusts_private_sender("SearchOok")


def test_private_sender_observation_rejects_depth_two_nested_phrase_subspan():
    state = ChannelSearchState(ChannelConfig("#Bookz", "undernet"))
    state.observe_private_sender(
        "SearchOok",
        '<<SearchBot>> Your search for "Book about Searching for "How to Be Searching for "Alpha""" has been accepted. Searching...',
        "Alpha",
    )
    assert not state.trusts_private_sender("SearchOok")


def test_private_sender_observation_rejects_mixed_quote_nested_phrase_subspan():
    state = ChannelSearchState(ChannelConfig("#Bookz", "undernet"))
    state.observe_private_sender(
        "SearchOok",
        "<<SearchBot>> Your search for ''Twas the Night Searching for \"Alpha\"' has been accepted. Searching...",
        "Alpha",
    )
    assert not state.trusts_private_sender("SearchOok")


def test_private_sender_observation_accepts_earlier_non_query_phrase():
    state = ChannelSearchState(ChannelConfig("#Bookz", "undernet"))
    state.observe_private_sender(
        "SearchOok",
        '<<SearchBot>> Searching for results... Your search for "Title" has been accepted',
        "Title",
    )
    assert state.trusts_private_sender("SearchOok")


def test_private_sender_observation_accepts_colon_separator_before_query():
    state = ChannelSearchState(ChannelConfig("#Bookz", "undernet"))
    state.observe_private_sender(
        "SearchOok",
        '<<SearchBot>> Your search for: "Title" has been accepted',
        "Title",
    )
    assert state.trusts_private_sender("SearchOok")


def test_parse_search_results_text_rejects_invalid_bot_entries():
    text = "!bad@bot Author - Title.epub\n!1bot Author - Title.epub\n!okbot Short.epub\n"
    candidates = parse_search_results_text(text, network="undernet", channel="#Bookz")
    assert [c.bot for c in candidates] == ["okbot"]


def test_private_sender_observation_requires_live_notice_shape_and_query():
    state = ChannelSearchState(ChannelConfig("#Bookz", "undernet", search_command=""))
    state.observe_private_sender("attacker", "searching for Title results", "Title")
    assert not state.trusts_private_sender("attacker")
    state.observe_private_sender(
        "SearchOok", '<<SearchBot>> Your search for "Other" has been accepted. Searching...', "Title"
    )
    assert not state.trusts_private_sender("SearchOok")
    state.observe_private_sender(
        "SearchOok",
        '<<SearchBot>> Your search for "\x0312,09Title\x0301,09" has been accepted. Searching...',
        "Title",
    )
    assert state.trusts_private_sender("searcHOOK")


def test_private_sender_observation_rejects_invalid_bot_and_trusts_custom_notice():
    state = ChannelSearchState(ChannelConfig("#Bookz", "undernet", search_command=""))
    state.observe_private_sender(
        "bad\rnick", '<<SearchBot>> Your search for "Title" has been accepted. Searching...', "Title"
    )
    assert not state.trusts_private_sender("bad\rnick")
    custom = ChannelSearchState(ChannelConfig("#Custom", "undernet"))
    custom.observe_private_sender(
        "SearchOok", '<<SearchBot>> Your search for "Title" has been accepted. Searching...', "Title"
    )
    assert custom.trusts_private_sender("SearchOok")
    auto = ChannelSearchState(ChannelConfig("#Bookz", "undernet", search_command=""))
    assert auto.parse(msg("xdcc #5 First.epub", sender="BotX")) is not None
    assert not auto.trusts_private_sender("botx")


def test_private_sender_observation_requires_bot_marker_and_pinned_sender():
    state = ChannelSearchState(ChannelConfig("#Bookz", "undernet", search_command=""))
    state.observe_private_sender("attacker", '>> Your search for "Title" has been accepted', "Title")
    assert not state.trusts_private_sender("attacker")
    state.observe_private_sender("Oatmeal", '>> Searching for "Title". Please wait.', "Title")
    assert not state.trusts_private_sender("Oatmeal")
    state.observe_private_sender("SearchOok", '>> Searching for "Title". Please wait.', "Title")
    assert state.trusts_private_sender("SearchOok")


def test_pinned_bot_notice_accepts_single_quoted_query():
    state = ChannelSearchState(ChannelConfig("#Bookz", "undernet"))
    state.observe_private_sender(
        "SearchOok", "<<SearchBot>> Your search for 'Title' has been accepted. Searching...", "Title"
    )
    assert state.trusts_private_sender("SearchOok")


def test_private_sender_trust_requires_configured_or_pinned_default_bot():
    custom = ChannelSearchState(ChannelConfig("#Custom", "undernet", search_bot="MyBot"))
    assert custom.trusts_private_sender("mybot")
    default_ebooks = ChannelSearchState(ChannelConfig("#ebooks", "irchighway"))
    default_ebooks.observe_private_sender(
        "Search", '<<SearchBot>> Your search for "Title" has been accepted. Searching...', "Title"
    )
    assert default_ebooks.trusts_private_sender("search")
    default_ebooks.observe_private_sender(
        "SearchOok", '<<SearchBot>> Your search for "Title" has been accepted. Searching...', "Title"
    )
    assert not default_ebooks.trusts_private_sender("SearchOok")


def test_pinned_bot_notice_requires_quoted_query_phrase_and_marker():
    state = ChannelSearchState(ChannelConfig("#Bookz", "undernet"))
    state.observe_private_sender("SearchOok", "<<SearchBot>> Your search for Title", "Title")
    assert not state.trusts_private_sender("SearchOok")
    state.observe_private_sender("SearchOok", '<<SearchBot>> "Title" results', "Title")
    assert not state.trusts_private_sender("SearchOok")
    state.observe_private_sender("SearchOok", 'Your search for "Title" has been accepted', "Title")
    assert not state.trusts_private_sender("SearchOok")


def test_private_bot_trust_expires_between_queries():
    state = ChannelSearchState(ChannelConfig("#Bookz", "undernet", search_command=""))
    state.observe_private_sender(
        "SearchOok", '<<SearchBot>> Your search for "Title" has been accepted. Searching...', "Title"
    )
    assert state.trusts_private_sender("SearchOok")
    state.begin_query()
    assert not state.trusts_private_sender("SearchOok")


def test_dedupe_dedupes_same_bot_pack_with_different_filenames():
    first = Candidate("undernet", "#Bookz", "bot1", 101, "Author - Title.epub", "Title", "Author")
    second = Candidate("undernet", "#Bookz", "bot1", 101, "Author - Title (2).epub", "Title", "Author")
    groups = build_candidate_groups(Query("title", "Title"), [first, second], [])
    assert len(groups) == 1 and [c.filename for c in groups[0].candidates] == ["Author - Title.epub"]


def test_archive_offer_claims_and_warnings_reset_between_queries():
    state = ChannelSearchState(ChannelConfig("#Bookz", "undernet"))
    offer = DccOffer("SearchBot_results_for_Title.txt", "127.0.0.1", 5000, 4)
    assert state.claim_archive_offer("SearchOok", offer)
    assert not state.claim_archive_offer("SearchOok", offer)
    assert state.claim_archive_warning("attacker", offer)
    assert not state.claim_archive_warning("attacker", offer)
    state.begin_query()
    assert state.claim_archive_offer("SearchOok", offer)
    assert state.claim_archive_warning("attacker", offer)


def test_build_candidate_groups_orders_good_neutral_bad_stably():
    neutral = Candidate("undernet", "#Bookz", "Neutral", 1, "A - Title.epub", "Title", "A")
    neutral_second = Candidate("undernet", "#Bookz", "AaaNeutral", 5, "A - Title.epub", "Title", "A")
    bad = Candidate("undernet", "#Bookz", "Bad", 2, "A - Title.epub", "Title", "A")
    bad_second = Candidate("undernet", "#Bookz", "AaaBad", 6, "A - Title.epub", "Title", "A")
    good_first = Candidate("undernet", "#Bookz", "GoodOne", 3, "A - Title.epub", "Title", "A")
    good_second = Candidate("undernet", "#Bookz", "GoodTwo", 4, "A - Title.epub", "Title", "A")
    scores = {
        ("undernet", "goodone"): 1,
        ("undernet", "goodtwo"): 5,
        ("undernet", "bad"): -2,
        ("undernet", "aaabad"): -5,
    }
    groups = build_candidate_groups(
        Query("title", "Title"),
        [neutral, bad, good_first, neutral_second, bad_second, good_second],
        [],
        user_scores=scores,
    )
    assert [c.bot for c in groups[0].candidates] == [
        "GoodOne",
        "GoodTwo",
        "Neutral",
        "AaaNeutral",
        "Bad",
        "AaaBad",
    ]


def test_build_candidate_groups_matches_casefolded_bot_and_keeps_network_scope():
    good = Candidate("undernet", "#Bookz", "GoodBot", 1, "A - Title.epub", "Title", "A")
    other_network = Candidate("irchighway", "#ebooks", "GoodBot", 2, "A - Title.epub", "Title", "A")
    neutral = Candidate("undernet", "#Bookz", "Neutral", 3, "A - Title.epub", "Title", "A")
    scores = {("undernet", "goodbot"): 1}
    groups = build_candidate_groups(Query("title", "Title"), [neutral, other_network, good], [], user_scores=scores)
    assert [c.network for c in groups[0].candidates] == ["undernet", "undernet", "irchighway"]
    assert [c.bot for c in groups[0].candidates] == ["GoodBot", "Neutral", "GoodBot"]


def test_build_candidate_groups_keeps_title_group_order_when_ranking():
    first = Candidate("undernet", "#Bookz", "Bad", 1, "A - First.epub", "First", "A")
    second = Candidate("undernet", "#Bookz", "Good", 2, "A - Second.epub", "Second", "A")
    groups = build_candidate_groups(
        Query("author", "A"),
        [first, second],
        [],
        user_scores={("undernet", "good"): 1, ("undernet", "bad"): -1},
    )
    assert [g.title_key for g in groups] == ["first", "second"]
    assert [c.bot for c in groups[0].candidates] == ["Bad"]


def test_build_candidate_groups_without_user_scores_keeps_arrival_order():
    first = Candidate("undernet", "#Bookz", "Bad", 1, "A - Title.epub", "Title", "A")
    second = Candidate("undernet", "#Bookz", "Good", 2, "A - Title.epub", "Title", "A")
    groups = build_candidate_groups(Query("title", "Title"), [first, second], [])
    assert [c.bot for c in groups[0].candidates] == ["Bad", "Good"]


def test_build_candidate_groups_without_allowed_formats_keeps_mixed_format_arrival_order():
    mobi = Candidate("undernet", "#Bookz", "bot1", 1, "Author - Title.mobi", "Title", "Author")
    epub = Candidate("undernet", "#Bookz", "bot2", 2, "Author - Title.epub", "Title", "Author")
    groups = build_candidate_groups(Query("title", "Title"), [mobi, epub], [])
    assert [c.filename for c in groups[0].candidates] == ["Author - Title.mobi", "Author - Title.epub"]


def test_filter_allowed_formats_keeps_allowed_in_input_order():
    epub = Candidate("undernet", "#Bookz", "bot1", 1, "Author - Title.EPUB", "Title", "Author")
    mobi = Candidate("undernet", "#Bookz", "bot2", 2, "Author - Title.mobi", "Title", "Author")
    pdf = Candidate("undernet", "#Bookz", "bot3", 3, "Author - Title.pdf", "Title", "Author")
    assert filter_allowed_formats([mobi, epub, pdf], (".epub", ".mobi")) == [mobi, epub]
    assert filter_allowed_formats([], (".epub",)) == []


def test_filter_allowed_formats_drops_extensionless_candidate():
    bare = Candidate("undernet", "#Bookz", "bot1", 1, "Author - Title", "Title", "Author")
    assert filter_allowed_formats([bare], (".epub",)) == []


def test_filter_allowed_formats_logs_dropped_candidate_at_debug():
    mobi = Candidate("undernet", "#Bookz", "bot2", 2, "Author - Title.mobi", "Title", "Author")
    logged: list[str] = []
    handler_id = logger.add(lambda m: logged.append(str(m)), level="DEBUG")
    try:
        assert filter_allowed_formats([mobi], (".epub",)) == []
    finally:
        logger.remove(handler_id)
    assert any("Title.mobi" in line and "mobi" in line and "bot2" in line for line in logged)


def test_build_candidate_groups_orders_format_list_after_reliability_class():
    good_mobi = Candidate("undernet", "#Bookz", "goodbot", 1, "Author - Title.mobi", "Title", "Author")
    good_epub = Candidate("undernet", "#Bookz", "goodbot2", 2, "Author - Title.epub", "Title", "Author")
    bad_epub = Candidate("undernet", "#Bookz", "badbot", 3, "Author - Title.epub", "Title", "Author")
    scores = {("undernet", "goodbot"): 2, ("undernet", "goodbot2"): 1, ("undernet", "badbot"): -2}
    groups = build_candidate_groups(
        Query("title", "Title"),
        [good_mobi, bad_epub, good_epub],
        [],
        user_scores=scores,
        allowed_formats=(".epub", ".mobi"),
    )
    assert [c.bot for c in groups[0].candidates] == ["goodbot2", "goodbot", "badbot"]


def test_build_candidate_groups_format_order_keeps_arrival_within_same_format():
    first = Candidate("undernet", "#Bookz", "bot1", 1, "Author - Title.epub", "Title", "Author")
    second = Candidate("undernet", "#Bookz", "bot2", 2, "Author - Title.epub", "Title", "Author")
    mobi = Candidate("undernet", "#Bookz", "bot3", 3, "Author - Title.mobi", "Title", "Author")
    groups = build_candidate_groups(
        Query("title", "Title"), [mobi, first, second], [], allowed_formats=(".epub", ".mobi")
    )
    assert [c.bot for c in groups[0].candidates] == ["bot1", "bot2", "bot3"]


def test_build_candidate_groups_unlisted_format_uses_index_zero():
    pdf = Candidate("undernet", "#Bookz", "bot1", 1, "Author - Title.pdf", "Title", "Author")
    mobi = Candidate("undernet", "#Bookz", "bot2", 2, "Author - Title.mobi", "Title", "Author")
    groups = build_candidate_groups(Query("title", "Title"), [pdf, mobi], [], allowed_formats=(".mobi",))
    assert [c.bot for c in groups[0].candidates] == ["bot1", "bot2"]


def test_build_candidate_groups_allowed_formats_handles_case_and_duplicates():
    mobi = Candidate("undernet", "#Bookz", "bot1", 1, "Author - Title.mobi", "Title", "Author")
    epub = Candidate("undernet", "#Bookz", "bot2", 2, "Author - Title.EPUB", "Title", "Author")
    groups = build_candidate_groups(
        Query("title", "Title"), [mobi, epub], [], allowed_formats=(".epub", ".mobi", ".EPUB")
    )
    assert [c.bot for c in groups[0].candidates] == ["bot2", "bot1"]


def test_author_query_variant_handles_mixed_case_vowel_less_tokens():
    assert author_query_variant("Tl Swan") == "T l Swan"
    assert author_query_variant("Jk Rowling") == "J k Rowling"
