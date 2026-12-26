# Bookarr

Bookarr is a command-line tool that finds and downloads e-books over IRC (XDCC) and maintains
existing e-book libraries.

## Language

**Bookarr**:
The CLI application that searches IRC channels for e-books and downloads them.

**Search mode**:
The operating mode where the user supplies comma-separated author names and/or book titles and
Bookarr downloads matching books.
_Avoid_: query mode, by-author mode

**Backlog mode**:
The operating mode where the user supplies comma-separated library paths and Bookarr detects each
library's authors and existing books, then downloads missing books for those authors.
_Avoid_: scan mode, sync mode, missing mode

**Library path**:
A directory containing an existing collection of e-book files that Bookarr scans in backlog mode.
Each library path is evaluated independently for authors and owned books.

**Search bot**:
An automated bot in an IRC channel that answers a trigger command with e-book results.
_Avoid_: search engine, indexer

**Pack**:
A single downloadable file offered by an IRC XDCC bot, identified by its bot and pack number.
_Avoid_: offer, listing, file request

**Candidate**:
A parsed search-bot reply line describing a pack offered by a bot, including bot, pack number and
book details.
_Avoid_: result line, hit

**Pending download**:
A pack recorded in the database as planned or attempted but not yet completed.
_Avoid_: queued item, job

**Normalized match**:
Equality of two titles or authors after case, punctuation and common formatting differences are
removed; author comparison also tolerates `&`/`and`/`;` and comma-separated co-author lists (when every
non-empty comma-separated segment has at least two name words and does not end with a single-letter
initial), `Last, First` order, initials spacing and Unicode NFKC forms.

**Owned book**:
An IRC search result whose normalized title and author match a book already present in a library
path.

**Missing book**:
An IRC search result for an author detected in a library path that does not match any owned book.

**Generated config**:
The YAML configuration file written with all built-in default options when the target configuration
file does not exist; an existing config file is back-filled with missing defaults on any valid run
where defaults are missing, keeping its original as `<file>.bak` beside the resolved target file
when no backup exists yet (an existing backup is kept; the real target's name for a symlinked
config).
_Avoid_: template config, bootstrap config

**IRC nickname**:
The nickname Bookarr registers with an IRC network when connecting; defaults to `bookarr`.
_Avoid_: client nick, login name

## Download reliability

**Pack user**:
The IRC bot nick that offers a pack. A pack user is identified by the pair (network, casefolded
bot nick); the same nick on another network is a different pack user.
_Avoid_: source user, downloader, uploader, bot account

**Reliability score**:
The count of a pack user's completed packs minus the count of its failed packs on one network. A
completed download adds one; any failed pack, including one with no DCC offer, subtracts one.
_Avoid_: reputation, rating, ratio

**Known good user**:
A pack user whose reliability score is greater than zero.
_Avoid_: trusted user, preferred user

**Known bad user**:
A pack user whose reliability score is less than zero. A pack user with a score of zero is neither
known good nor known bad.
_Avoid_: bad actor, blocked user

## Download formats

**Format list**:
The ordered list of allowed formats that a download may use, configured as `download.formats` and
overridden by the global `--format` option. The built-in default is `[epub]`, so by default only
epub files are downloaded.
_Avoid_: whitelist, format preference, extension filter

**Allowed format**:
A supported e-book extension named in the format list. A candidate whose filename extension is not
an allowed format is never downloaded, with no fallback to another format.
_Avoid_: permitted type, accepted extension, format mask

## Search results storage

**Search results archive**:
The `.zip` or `.txt` file a search bot sends over DCC containing the result lines for one search
query. Only downloaded archives are stored; chat-line search replies are not.
_Avoid_: result file, dump, search log

**Search results directory**:
The directory where Bookarr saves downloaded search results archives and their parsed results
listings. Configured as `search.results_dir`, overridden by the global `--results-dir` option, and
defaulting to `searches` under the project root.
_Avoid_: results output dir, downloads dir, results folder

**Parsed results listing**:
The JSON file saved beside a search results archive, containing the search metadata and every
candidate parsed from the archive before owned-book and format filtering.
_Avoid_: candidate dump, parsed file, report

## Download destinations

**Download directory**:
The base directory for search-mode downloads of e-books. Configured as `search.output_dir`
(default `downloads`, resolved against the project root), overridden for search mode by
`search --output-dir`. Backlog-mode downloads are written inside each library path instead.
_Avoid_: output folder, download root, destination dir

**Download path pattern**:
The template that builds the path of a downloaded e-book below the Download directory. Configured as
`search.output_pattern` (default `%a/%a - %t.%e`) and overridden by the global `--output-pattern`
option. Its tokens are `%a` (author), `%t` (title) and `%e` (lowercase extension without the leading
dot), plus `%%` for a literal percent sign; only those are recognised and `%e` is required in the
final `/`-separated segment. In search mode the whole pattern resolves below the Download directory;
in backlog mode only its final `/`-separated segment applies inside the library's author folder.
Author and title values are sanitised as single path components, while the pattern's literal text
is used as written (including `..` segments and a leading `/`). The `%a` value is the Canonical
author name.
_Avoid_: output format, filename format, naming template

**Canonical author name**:
The `<firstname> <surname>` form of an author used in download destinations. A `Surname, Given`
name is reordered to `Given Surname` with any suffix last, whitespace and trailing annotations
are tidied, initials render as `J. K.`, multiple creators are joined with ` & `; in search mode,
when the candidate matches an author query, a one-word author takes that query's canonicalised
spelling (its all-lowercase words capitalised), while backlog leaves it unchanged; stored
records, listings and matching keep the raw author text.
_Avoid_: normalized author, display author, author alias
