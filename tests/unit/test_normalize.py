"""Unit tests for Bookarr normalization and filename helpers."""

from pathlib import Path

import pytest

from bookarr.library import OwnedBook, is_owned, parse_filename_metadata
from bookarr.normalize import (
    SUPPORTED_EXTENSIONS,
    author_matches,
    author_matches_full,
    candidate_format,
    canonical_author_name,
    is_normalized_match,
    normalize_text,
    sanitize_filename,
    split_filename_stem,
    strip_repeated_trailing_author,
    strip_supported_extension,
)

pytestmark = pytest.mark.unit


def test_supported_extensions():
    expected = frozenset({".epub", ".mobi", ".azw", ".azw3", ".pdf"})
    assert expected == SUPPORTED_EXTENSIONS
    assert strip_supported_extension("Book.EPUB") == "Book"
    assert strip_supported_extension("Book.txt") == "Book.txt"


def test_candidate_format_returns_lowercase_dotted_suffix():
    assert candidate_format("Author - Title.EPUB") == ".epub"
    assert candidate_format("Author - Title.mobi") == ".mobi"
    assert candidate_format("Author - Title") == ""
    assert candidate_format(".epub") == ""
    assert candidate_format("Author - Title.epub.txt") == ".txt"


def test_normalize_text_rules():
    assert normalize_text("The Hobbit.epub") == "the hobbit"
    assert normalize_text("Dune: Messiah") == "dune messiah"
    assert normalize_text("  A   &   B  ") == "a and b"
    assert normalize_text("Café  Vol. 2") == "café vol 2"


def test_is_normalized_match_author_rules():
    assert is_normalized_match("The Hobbit", "J.R.R. Tolkien", "the hobbit", "j r r tolkien")
    assert is_normalized_match("The Hobbit", None, "The Hobbit", "Tolkien")
    assert is_normalized_match("The Hobbit", "Tolkien", "The Hobbit", None)
    assert not is_normalized_match("The Hobbit", "Tolkien", "The Hobbit", "Someone Else")
    assert not is_normalized_match("The Hobbit", "Tolkien", "The Silmarillion", "Tolkien")


def test_split_filename_stem():
    assert split_filename_stem("Author - Title") == ("Author", "Title")
    assert split_filename_stem("Author - Title - Part 2") == ("Author", "Title - Part 2")
    assert split_filename_stem("Rowling, J. K. - The Ickabog - Rowling, J. K_") == (
        "Rowling, J. K.",
        "The Ickabog",
    )
    assert split_filename_stem("Just a title") == (None, "Just a title")
    assert split_filename_stem("McAndrew,_James_-_Roswell_Report") == ("McAndrew, James", "Roswell Report")
    assert split_filename_stem("James,_E._L._-_Fifty_Shades_of_Grey") == (
        "James, E. L.",
        "Fifty Shades of Grey",
    )
    assert split_filename_stem("The Sun Down Motel by Simone St. James") == (
        "Simone St. James",
        "The Sun Down Motel",
    )
    assert split_filename_stem("Stand by Me by Stephen King") == ("Stephen King", "Stand by Me")
    assert split_filename_stem("Death by Black Hole") == (None, "Death by Black Hole")
    assert split_filename_stem("Cabin by the Lake") == (None, "Cabin by the Lake")
    assert split_filename_stem("Murder by the Book") == (None, "Murder by the Book")
    assert split_filename_stem("Death by Chocolate") == (None, "Death by Chocolate")
    assert split_filename_stem("Candide by Voltaire") == (None, "Candide by Voltaire")
    assert split_filename_stem("The House by the Lake") == (None, "The House by the Lake")
    assert parse_filename_metadata(Path("/lib/The Sun Down Motel by Simone St. James.epub"), Path("/lib")) == (
        "Simone St. James",
        "The Sun Down Motel",
    )
    assert parse_filename_metadata(Path("/lib/Author/Title (epub).epub"), Path("/lib")) == ("Author", "Title")
    library_author, library_title = parse_filename_metadata(Path("/lib/Author - Title (epub).epub"), Path("/lib"))
    assert (library_author, library_title) == ("Author", "Title")
    owned = [OwnedBook(Path("/lib/Author - Title.epub"), library_title, library_author, ".epub")]
    assert is_owned("Title", "Author", owned)
    assert split_filename_stem("[Book] - Title") == (None, "Title")
    assert split_filename_stem("John Smith - [Book 1] - The Title") == ("John Smith", "The Title")
    assert split_filename_stem("Smith, John - [Book 1] - The Title") == ("Smith, John", "The Title")
    assert split_filename_stem("Mercedes Lackey & James Mallory - [Book] - Title") == (
        "Mercedes Lackey & James Mallory",
        "Title",
    )
    assert split_filename_stem("Weis, Margaret - [Book] - Dragons of Autumn Twilight") == (
        "Weis, Margaret",
        "Dragons of Autumn Twilight",
    )
    assert split_filename_stem("Saga, Volume 1 - [Book] - Dragons of Autumn") == (
        "Saga, Volume 1",
        "Dragons of Autumn",
    )
    assert split_filename_stem("Author - Title - [Tag] - Extra") == ("Author", "Title - [Tag] - Extra")
    assert split_filename_stem("Author (UK) - Title") == ("Author", "Title")
    assert split_filename_stem("Author [retail] - Title") == ("Author", "Title")
    assert split_filename_stem("Warhammer_40K_-_[Blood_Angels_02]_-_Deus_Sanguinius_-_James_Swallow_[UK]_[epub]") == (
        "James Swallow",
        "Deus Sanguinius",
    )
    assert split_filename_stem("[Book] [Fiction] Title") == (None, "Title")
    assert split_filename_stem("[Book] 062a76aa057f | Title") == (None, "Title")
    assert split_filename_stem("Warhammer_40K_-_[Blood_Angels_02]_-_Deus_Sanguinius_-_James_Swallow") == (
        "James Swallow",
        "Deus Sanguinius",
    )
    assert split_filename_stem("[Dragonlance] - [Book] - Dragons of Autumn Twilight - Margaret Weis") == (
        "Margaret Weis",
        "Dragons of Autumn Twilight",
    )
    assert split_filename_stem("Warhammer_40K_-_[Blood_Angels_02]_-_Deus_Sanguinius_-_Part_2_-_James_Swallow") == (
        "James Swallow",
        "Deus Sanguinius - Part 2",
    )
    assert split_filename_stem("Warhammer_40K_-_[Blood_Angels_02]_-_Deus_Sanguinius_-_James_Swallow_[epub]") == (
        "James Swallow",
        "Deus Sanguinius",
    )
    assert split_filename_stem("Series - [Tag1] - [Tag2] - Title - Author") == ("Author", "Title")
    assert split_filename_stem("Warhammer_40K_-_[Blood_Angels_02]_-_Deus_Sanguinius_-_James_Swallow_[UK]_(epub)") == (
        "James Swallow",
        "Deus Sanguinius",
    )
    assert split_filename_stem("Warhammer_40K_-_[Blood_Angels_02]_-_Deus_Sanguinius") == (
        None,
        "Deus Sanguinius",
    )
    assert split_filename_stem("[Book] UFO.Crash.Secrets") == (None, "UFO.Crash.Secrets")
    assert split_filename_stem("062a76aa057f | brave vessel_ the true tale") == (
        None,
        "brave vessel the true tale",
    )


def test_strip_repeated_trailing_author_never_returns_empty_title():
    assert strip_repeated_trailing_author("Author", " - Author") == " - Author"


def test_split_filename_stem_does_not_strip_title_ending_with_coauthor():
    assert split_filename_stem("Vi Keeland, Penelope Ward - Title - Penelope Ward") == (
        "Vi Keeland, Penelope Ward",
        "Title - Penelope Ward",
    )


def test_author_matches_comma_separated_coauthors():
    authors = (
        "Vi Keeland, Penelope Ward, Samantha Young, Aurora Rose Reynolds, Lani Lynn Vale, TL Swan, Natasha Madison"
    )
    assert author_matches(authors, "TL Swan")
    assert author_matches(authors, "Penelope Ward")
    assert not author_matches(authors, "Stephen King")
    assert not author_matches("Rowling, J. K.", "Rowling")
    assert author_matches("Rowling, J. K.", "J K Rowling")


def test_author_matches_initialed_coauthors_but_not_surname_fragments():
    assert author_matches("Vi Keeland, J. D. Robb", "J D Robb")
    assert author_matches("Vi Keeland, T L Swan", "tl swan")
    assert not author_matches("Smith, John Michael", "John Michael")
    assert author_matches("Smith, John Michael", "John Michael Smith")
    assert not author_matches("Rowling, J. K.", "Rowling")
    assert author_matches("Rowling, J. K.", "J K Rowling")


def test_author_matches_full_compares_complete_author_sets():
    assert author_matches_full("TL Swan and Someone Long", "TL Swan, Someone Long")
    assert not author_matches_full("TL Swan", "TL Swan and Someone Long")
    assert not author_matches_full("Vi Keeland, Penelope Ward, TL Swan", "TL Swan")
    assert author_matches_full("J. D. Robb, Vi Keeland", "Vi Keeland, J. D. Robb")
    assert author_matches_full("Rowling, J. K.", "J K Rowling")
    assert not author_matches_full("Rowling, J. K.", "Rowling")


def test_author_matches_comma_list_ignores_empty_segments():
    assert author_matches("Vi Keeland, Penelope Ward, and TL Swan", "Penelope Ward")
    assert author_matches("Vi Keeland, Penelope Ward, and TL Swan", "Vi Keeland")
    assert author_matches("Vi Keeland, Penelope Ward, TL Swan,", "Penelope Ward")
    assert author_matches_full("Vi Keeland, Penelope Ward, and TL Swan", "Vi Keeland, Penelope Ward, TL Swan")


def test_author_matches_apostrophe_and_hyphen_surnames_are_single_words():
    assert not author_matches("O'Reilly, J. K.", "O'Reilly")
    assert not author_matches("O'Reilly, J. K.", "J. K.")
    assert not author_matches("Smith-Jones, John Paul", "John Paul")
    assert author_matches_full("O'Reilly, J. K.", "J K O'Reilly")


def test_author_matches_full_handles_compound_surnames():
    assert author_matches_full("Le Guin, Ursula K.", "Ursula K. Le Guin")
    assert author_matches_full("Ursula K. Le Guin", "Le Guin, Ursula K.")
    assert not author_matches_full("Le Guin, Ursula K.", "Le Guin")
    assert not author_matches("Le Guin, Ursula K.", "Le Guin")
    assert not author_matches("Le Guin, Ursula K.", "Ursula K.")
    assert author_matches_full("Le Guin, Ursula K. and Someone Else", "Ursula K. Le Guin and Someone Else")
    assert author_matches_full("Van Vogt, A. E.", "A. E. van Vogt")
    assert not author_matches_full("Vi Keeland, Penelope Ward", "Penelope Ward")
    assert split_filename_stem("Le Guin, Ursula K. - The Left Hand of Darkness - Ursula K. Le Guin") == (
        "Le Guin, Ursula K.",
        "The Left Hand of Darkness",
    )
    assert split_filename_stem("Le Guin, Ursula K. and Someone Else - Book - Ursula K. Le Guin and Someone Else") == (
        "Le Guin, Ursula K. and Someone Else",
        "Book",
    )


def test_author_matches_full_handles_many_repeated_overlapping_names():
    count = 12
    authors_a = " and ".join(["Smith, John"] * (count - 1) + ["Smith John"])
    authors_b = " and ".join(["Smith John"] + ["John Smith"] * (count - 1))
    assert author_matches_full(authors_a, authors_b)


def test_author_matches_full_is_order_independent_with_overlapping_keys():
    authors_a = "Smith, John and Smith John"
    authors_b = "Smith, John and John Smith"
    assert author_matches_full(authors_a, authors_b)
    assert author_matches_full(authors_b, authors_a)
    assert author_matches_full(authors_a, "Smith John and John Smith")
    assert author_matches_full("Smith John and John Smith", authors_a)


def test_author_matches_full_ignores_comma_coauthor_splitting():
    authors = "Vi Keeland, Penelope Ward, TL Swan"
    assert not author_matches_full(authors, "TL Swan")
    assert author_matches_full("T L Swan", "tl swan")
    assert author_matches_full("Rowling, J. K.", "J K Rowling")


def test_is_normalized_match_author_order_and_initials():
    assert is_normalized_match("Fifty Shades", "James, E. L.", "fifty shades", "E L James")
    assert is_normalized_match("Fifty Shades", "El James", "fifty shades", "E.L. James")
    assert not is_normalized_match("Roswell Report", "McAndrew, James", "Roswell Report", "El James")
    assert not is_normalized_match(
        "Deliverance of Dragons",
        "Lackey, Mercedes & Mallory, James",
        "Deliverance of Dragons",
        "El James",
    )


def test_is_normalized_match_author_equivalence_and_comma_variants():
    assert is_normalized_match(
        "Good Omens",
        "Terry Pratchett & Neil Gaiman",
        "good omens",
        "Terry Pratchett and Neil Gaiman",
    )
    assert is_normalized_match("Book", "John Smith, Jr.", "Book", "John Smith Jr.")
    assert is_normalized_match("Book", "O'Reilly Media, Inc.", "Book", "O'Reilly Media Inc")
    assert is_normalized_match("Book", "McAndrew, James", "Book", "McAndrew James")
    assert is_normalized_match("Book", "Smith, John; Doe, Jane", "Book", "Doe, Jane")
    assert is_normalized_match("Book", "Smith, John, Jr.", "Book", "John Smith Jr.")
    assert is_normalized_match("Book", "Smith, John Jr.", "Book", "John Smith Jr.")
    assert not is_normalized_match("Book", " & ", "Book", "Someone")


def test_author_matching_normalizes_unicode_forms():
    assert is_normalized_match("Book", "José", "Book", "Jose\u0301")
    assert is_normalized_match("Book", "Jose\u0301", "Book", "José")


def test_sanitize_filename_strips_paths_and_unsafe_chars():
    assert sanitize_filename("../../Author/Book: One*.epub") == "Book_ One_.epub"
    assert sanitize_filename("bad\\name\x01?.pdf") == "badname_.pdf"
    assert sanitize_filename("  ..  ") == "unknown"


def test_sanitize_filename_strips_leading_dots_and_spaces():
    assert sanitize_filename(".NET") == "NET"
    assert sanitize_filename("  ..hidden  ") == "hidden"


def test_canonical_author_name_reorders_and_tidies():
    assert canonical_author_name("Walliams, David") == "David Walliams"
    assert canonical_author_name("David Walliams") == "David Walliams"
    assert canonical_author_name("  David   Walliams  ") == "David Walliams"
    assert canonical_author_name("Walliams, David (epub)") == "David Walliams"
    assert canonical_author_name("Walliams, David [retail]") == "David Walliams"


def test_canonical_author_name_normalises_initials_and_handles_non_initials():
    for value in ("J.K. Rowling", "J. K. Rowling", "JK Rowling", "J K Rowling"):
        assert canonical_author_name(value) == "J. K. Rowling"
    assert canonical_author_name("TL Swan") == "T. L. Swan"
    assert canonical_author_name("St. John") == "St. John"
    assert canonical_author_name("Li Wei") == "Li Wei"
    assert canonical_author_name("John Smith Jr.") == "John Smith Jr."


def test_canonical_author_name_reorders_suffix_without_comma():
    assert canonical_author_name("King, Martin Luther, Jr.") == "Martin Luther King Jr."
    assert canonical_author_name("King, Martin Luther, Jr. (epub)") == "Martin Luther King Jr."
    assert canonical_author_name("Smith, John, III") == "John Smith III"


def test_canonical_author_name_splits_and_joins_coauthors():
    assert canonical_author_name("Francesca Simon, Tony Ross") == "Francesca Simon & Tony Ross"
    assert canonical_author_name("Francesca Simon & Tony Ross") == "Francesca Simon & Tony Ross"
    assert canonical_author_name("Francesca Simon; Tony Ross") == "Francesca Simon & Tony Ross"
    assert canonical_author_name("Francesca Simon and Tony Ross") == "Francesca Simon & Tony Ross"
    assert (
        canonical_author_name("Francesca Simon, Tony Ross; Someone Else and Fourth Writer")
        == "Francesca Simon & Tony Ross & Someone Else & Fourth Writer"
    )
    assert canonical_author_name("Walliams, David, Tony Ross") == "Walliams, David, Tony Ross"


def test_canonical_author_name_title_case_applies_only_when_requested():
    assert canonical_author_name("david walliams", title_case=True) == "David Walliams"
    assert canonical_author_name("de la Cruz, juan", title_case=True) == "Juan De La Cruz"
    assert canonical_author_name("McDonald, ronald", title_case=True) == "Ronald McDonald"
    assert canonical_author_name("josé saramago", title_case=True) == "José Saramago"
    assert canonical_author_name("david walliams") == "david walliams"


def test_canonical_author_name_is_idempotent():
    values = (
        "Walliams, David",
        "J K Rowling",
        "King, Martin Luther, Jr.",
        "Francesca Simon, Tony Ross",
        "david walliams",
    )
    for value in values:
        once = canonical_author_name(value, title_case=True)
        assert canonical_author_name(once, title_case=True) == once


def test_canonical_author_name_ignores_blank_parts():
    assert canonical_author_name("") == ""
    assert canonical_author_name(",") == ""
    assert canonical_author_name("Jr.") == "Jr."
    assert canonical_author_name("Tony Ross & ") == "Tony Ross"
    assert canonical_author_name(" ; ") == ""


def test_canonical_author_name_does_not_treat_names_as_initials():
    assert canonical_author_name("Ng, Wei") == "Wei Ng"
    assert canonical_author_name("BEN ELTON") == "BEN ELTON"
    assert canonical_author_name("TOM CLANCY") == "TOM CLANCY"
    assert canonical_author_name("LI, Wei") == "Wei LI"
    assert canonical_author_name("Ng") == "Ng"


def test_canonical_author_name_reorders_suffix_inside_given_name():
    assert canonical_author_name("Smith, John Jr.") == "John Smith Jr."


def test_canonical_author_name_title_cases_after_initials_and_suffix():
    assert canonical_author_name("jk rowling", title_case=True) == "J. K. Rowling"
    assert canonical_author_name("tl swan", title_case=True) == "T. L. Swan"
    assert canonical_author_name("jrr tolkien", title_case=True) == "J. R. R. Tolkien"
    assert canonical_author_name("john smith jr.", title_case=True) == "John Smith Jr."
    assert canonical_author_name("john smith iii", title_case=True) == "John Smith III"


def test_canonical_author_name_normalises_initials_inside_multi_comma_names():
    assert canonical_author_name("Smith, JK, Tony Ross") == "Smith, J. K., Tony Ross"


def test_canonical_author_name_normalises_lowercase_dotted_single_initials():
    assert canonical_author_name("J. k. Rowling") == "J. K. Rowling"
    assert canonical_author_name("j. k. rowling") == "J. K. rowling"
    assert canonical_author_name("j. k. rowling", title_case=True) == "J. K. Rowling"


def test_canonical_author_name_title_cases_hyphen_and_apostrophe_words():
    assert canonical_author_name("jean-paul sartre", title_case=True) == "Jean-Paul Sartre"
    assert canonical_author_name("o'neill", title_case=True) == "O'Neill"
