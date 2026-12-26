"""Search and backlog run orchestration for Bookarr."""

from __future__ import annotations

import errno
import io
import json
import lzma
import re
import shutil
import tempfile
import time
import zipfile
import zlib
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING

from loguru import logger

from bookarr.config import expand_output_pattern
from bookarr.db import PackSpec
from bookarr.events import IrcMessage
from bookarr.library import OwnedBook, is_owned, read_metadata, read_metadata_creators, scan_library
from bookarr.normalize import (
    SUPPORTED_EXTENSIONS,
    author_matches,
    author_matches_full,
    candidate_format,
    canonical_author_name,
    normalize_text,
    sanitize_filename,
)
from bookarr.queue import RequestClass, RequestPacer
from bookarr.search import (
    ChannelSearchState,
    Query,
    author_query_variant,
    build_candidate_groups,
    candidate_matches_query,
    filter_allowed_formats,
    parse_search_results_text,
)
from bookarr.xdcc import (
    DccOffer,
    NoDccOfferError,
    XdccError,
    download_offer,
    format_pack_request,
    parse_dcc_send,
)

if TYPE_CHECKING:
    from collections.abc import Sequence
    from typing import Literal

    from bookarr.config import AppConfig, ChannelConfig
    from bookarr.db import PackRepository
    from bookarr.irc_client import IrcGateway
    from bookarr.library import LibraryIndex
    from bookarr.models import PackRecord
    from bookarr.search import Candidate, CandidateGroup


@dataclass
class RunSummary:
    """Counters describing the outcome of one search or backlog run."""

    queries: int = 0
    candidates: int = 0
    downloaded: int = 0
    skipped_owned: int = 0
    failed_packs: int = 0
    failed_channels: int = 0
    unavailable_networks: int = 0
    failed_searches: int = 0

    @property
    def had_failures(self) -> bool:
        """Return whether any pack, search, channel or network failure occurred."""
        return bool(self.failed_packs or self.failed_channels or self.unavailable_networks or self.failed_searches)


@dataclass(frozen=True)
class PackResult:
    """Outcome of attempting to download one candidate pack."""

    success: bool
    destination_path: Path | None = None
    error: str | None = None
    skipped: bool = False
    cache_hit: bool = field(default=False, compare=False, repr=False)
    preflight_skip: bool = field(default=False, compare=False, repr=False)
    no_dcc_offer: bool = field(default=False, compare=False, repr=False)
    author: str | None = field(default=None, compare=False, repr=False)
    title: str | None = field(default=None, compare=False, repr=False)
    authors: tuple[str, ...] = field(default=(), compare=False, repr=False)


Downloader = Callable[[DccOffer, Path, float], Path]
MetadataReader = Callable[[Path], tuple[str | None, str | None]]


class OfferFormatError(XdccError):
    """Raised when a DCC offer's filename is not an allowed download format."""


_MAX_SEARCH_ARCHIVE_BYTES = 5 * 1024 * 1024
_MAX_SEARCH_RESULTS_BYTES = 1 * 1024 * 1024
_MAX_SEARCH_ARCHIVE_MEMBERS = 20


def _strip_offer_annotations(name: str) -> tuple[str, str]:
    """Strip trailing bracketed annotations and punctuation; return (name, annotated format)."""
    annotated = ""
    name = name.strip("'\"")
    while True:
        name = name.rstrip(" .!_*?,:;'\"-")
        match = re.search(r"\s*[\(\[][^\(\)\[\]]*[\)\]]\s*$", name)
        if match is None:
            return name.rstrip(")]}"), annotated
        if not annotated:
            for token in re.findall(r"[A-Za-z0-9]+", match.group(0)):
                suffix = f".{token.lower()}"
                if suffix in SUPPORTED_EXTENSIONS:
                    annotated = suffix
                    break
        name = name[: match.start()]


def _offer_extension(offer_filename: str, candidate_filename: str) -> str:
    """Return the offer's extension-shaped suffix, or "" for extensionless offers."""
    name, annotated = _strip_offer_annotations(Path(offer_filename).name)
    dot = name.rfind(".")
    if dot == -1:
        return annotated
    tail = name[dot + 1 :]
    if not tail or tail[0].isspace():
        return annotated
    suffix = f".{tail.split()[0].lower()}"
    if name.casefold() == Path(candidate_filename).stem.casefold() and suffix not in SUPPORTED_EXTENSIONS:
        return annotated
    return suffix


def _safe_extension(*filenames: str) -> str:
    for filename in filenames:
        name, annotated = _strip_offer_annotations(Path(filename).name)
        suffix = Path(name).suffix.lower()
        if suffix in SUPPORTED_EXTENSIONS:
            return suffix
        if annotated:
            return annotated
    return ""


def _display_component(value: str) -> str:
    return value.replace("\\", "_").replace("/", "_")


def resolve_destination(
    *,
    mode: Literal["search", "backlog"],
    author: str | None,
    title: str,
    extension: str,
    output_dir: Path,
    output_pattern: str,
    author_dir: Path | None = None,
) -> Path:
    """Return the destination path for a downloaded book."""
    ext = (extension if extension.startswith(".") else f".{extension}").lower()
    if ext not in SUPPORTED_EXTENSIONS:
        ext = ""
    expanded = expand_output_pattern(
        output_pattern,
        author=author,
        title=title,
        extension=ext[1:],
        backlog=mode == "backlog",
    )
    if mode == "search":
        return output_dir / expanded
    if author_dir is None:
        raise ValueError("author_dir is required in backlog mode")
    return author_dir / expanded


def _wait_for_offer(
    irc: IrcGateway,
    candidate: Candidate,
    timeout: float,
    clock: Callable[[], float],
) -> DccOffer | None:
    """Wait for a DCC SEND offer from the candidate's bot until the deadline."""
    deadline = clock() + timeout
    while clock() < deadline:
        event = irc.get_event(timeout=max(0.0, deadline - clock()))
        if event is None:
            return None
        if (
            isinstance(event, IrcMessage)
            and event.network == candidate.network
            and event.sender.casefold() == candidate.bot.casefold()
        ):
            offer = parse_dcc_send(event.text)
            if offer is not None:
                return offer
    return None


def _read_metadata(reader: MetadataReader, path: Path) -> tuple[str | None, str | None]:
    """Read metadata, falling back to missing values when extraction raises."""
    try:
        return reader(path)
    except Exception as exc:
        logger.debug("failed to read metadata from {}: {}", path, exc)
        return None, None


def _placement_metadata(metadata_reader: MetadataReader, temp: Path) -> tuple[tuple[str, ...], str | None, str | None]:
    if metadata_reader is read_metadata:
        creators, title = read_metadata_creators(temp)
        return creators, (", ".join(creators) if creators else None), title
    meta_author, meta_title = _read_metadata(metadata_reader, temp)
    authors = (meta_author,) if meta_author else ()
    return authors, meta_author or None, meta_title or None


def _destination_author(
    metadata_authors: tuple[str, ...],
    candidate: Candidate,
    author_queries: Sequence[str],
) -> str | None:
    canonical = " & ".join(
        filter(None, map(canonical_author_name, _resolved_authors(metadata_authors, candidate.author)))
    )
    if not canonical:
        return None
    if " " in canonical:
        return canonical
    for value in author_queries:
        if candidate_matches_query(candidate, Query("author", value)):
            return canonical_author_name(value, title_case=True) or canonical
    return canonical


def _keep_existing_destination(
    candidate: Candidate,
    destination: Path,
    temp: Path | None,
    metadata_reader: MetadataReader,
    existing_metadata: tuple[tuple[str, ...], str | None, str | None] | None = None,
) -> tuple[Path, bool, str | None, str, tuple[str, ...]]:
    logger.info("destination {} already exists; keeping existing file", destination)
    if temp is not None:
        temp.unlink(missing_ok=True)
    existing_authors, existing_author, existing_title = (
        existing_metadata if existing_metadata is not None else _placement_metadata(metadata_reader, destination)
    )
    resolved_author = existing_author or candidate.author
    resolved_title = existing_title or candidate.title
    resolved_authors = existing_authors or ((resolved_author,) if resolved_author else ())
    return destination, True, resolved_author, resolved_title, resolved_authors


def _move_into_place(temp: Path, destination: Path) -> None:
    try:
        temp.replace(destination)
        return
    except OSError as exc:
        if exc.errno != errno.EXDEV:
            raise
    staging: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(
            dir=destination.parent,
            prefix=".bookarr-",
            suffix=".part",
            delete=False,
        ) as target:
            staging = Path(target.name)
            with temp.open("rb") as source:
                shutil.copyfileobj(source, target)
        shutil.copymode(temp, staging)
        staging.replace(destination)
    except BaseException:
        if staging is not None:
            staging.unlink(missing_ok=True)
        raise


def _place_download(
    candidate: Candidate,
    offer: DccOffer,
    temp: Path,
    metadata_reader: MetadataReader,
    destination_dir: Path,
    mode: Literal["search", "backlog"],
    author_dir: Path | None,
    output_pattern: str,
    author_queries: Sequence[str] = (),
) -> tuple[Path, bool, str | None, str, tuple[str, ...]]:
    metadata_authors, meta_author, meta_title = _placement_metadata(metadata_reader, temp)
    author = meta_author or candidate.author
    title = meta_title or candidate.title
    authors = metadata_authors or ((author,) if author else ())
    extension = _safe_extension(offer.filename, candidate.filename)
    destination_author = _destination_author(metadata_authors, candidate, author_queries)
    destination = resolve_destination(
        mode=mode,
        author=destination_author,
        title=title,
        extension=extension,
        output_dir=destination_dir,
        output_pattern=output_pattern,
        author_dir=author_dir,
    )
    destination.parent.mkdir(parents=True, exist_ok=True)
    if destination.is_file():
        return _keep_existing_destination(candidate, destination, temp, metadata_reader)
    if destination.is_dir():
        raise IsADirectoryError(errno.EISDIR, "destination is a directory", destination)
    _move_into_place(temp, destination)
    return destination, False, author, title, authors


def _path_within_target(path: Path, target_root: Path) -> bool:
    try:
        return path.resolve().is_relative_to(target_root.resolve())
    except (OSError, ValueError):
        return False


def _completed_path(record: PackRecord) -> Path | None:
    if record.status != "completed":
        return None
    if record.destination_path is None:
        return None
    return Path(record.destination_path)


def _target_root(author_dir: Path | None, destination_dir: Path) -> Path:
    return author_dir or destination_dir


def _coalesce(value: str | None, fallback: str | None) -> str | None:
    return value or fallback


def _resolved_authors(metadata_authors: tuple[str, ...], author: str | None) -> tuple[str, ...]:
    if metadata_authors:
        return metadata_authors
    if author:
        return (author,)
    return ()


def _completed_pack_result(
    record: PackRecord,
    metadata_reader: MetadataReader,
    destination_dir: Path,
    author_dir: Path | None,
    filename: str,
) -> PackResult | None:
    if record.filename.casefold() != filename.casefold():
        return None
    completed_path = _completed_path(record)
    if completed_path is None:
        return None
    target_root = _target_root(author_dir, destination_dir)
    if not _path_within_target(completed_path, target_root):
        return None
    if not completed_path.exists():
        return None
    authors, meta_author, meta_title = _placement_metadata(metadata_reader, completed_path)
    resolved_author = _coalesce(meta_author, record.author)
    resolved_title = _coalesce(meta_title, record.title)
    resolved_authors = _resolved_authors(authors, resolved_author)
    return PackResult(
        True,
        completed_path,
        skipped=True,
        cache_hit=True,
        author=resolved_author,
        title=resolved_title,
        authors=resolved_authors,
    )


def _fetch_download(
    candidate: Candidate,
    offer: DccOffer,
    config: AppConfig,
    destination_dir: Path,
    downloader: Downloader | None,
) -> Path:
    extension = _safe_extension(offer.filename, candidate.filename)
    if downloader is None:
        return download_offer(
            offer,
            destination_dir,
            idle_timeout=config.wait.dcc_idle_seconds,
            allow_private_hosts=config.irc.allow_private_dcc,
            expected_suffix=extension,
        )
    return downloader(offer, destination_dir, config.wait.dcc_idle_seconds)


def _attempt_pack(
    candidate: Candidate,
    record: PackRecord,
    *,
    config: AppConfig,
    irc: IrcGateway,
    repository: PackRepository,
    pacer: RequestPacer,
    destination_dir: Path,
    mode: Literal["search", "backlog"],
    author_dir: Path | None,
    downloader: Downloader | None,
    metadata_reader: MetadataReader,
    clock: Callable[[], float],
    author_queries: Sequence[str] = (),
    preserve_completed: bool = False,
) -> PackResult:
    pacer.acquire(RequestClass.DOWNLOAD)
    repository.mark_downloading(record.id, preserve_completed=preserve_completed)
    _drain_pending_events(irc)
    request = candidate.request or format_pack_request(candidate.pack_number)
    request_target = candidate.request_target or candidate.bot
    irc.send_message(candidate.network, request_target, request)
    logger.info(
        "download request sent: network={} target={} command={!r}",
        candidate.network,
        request_target,
        request,
    )
    offer = _wait_for_offer(irc, candidate, config.wait.dcc_offer_seconds, clock)
    if offer is None:
        raise NoDccOfferError("no DCC offer received")
    offer_extension = _offer_extension(offer.filename, candidate.filename)
    if offer_extension and offer_extension not in config.download.formats:
        raise OfferFormatError(f"DCC offer {offer.filename!r} is not an allowed download format")
    temp = _fetch_download(candidate, offer, config, destination_dir, downloader)
    try:
        destination, kept_existing, resolved_author, resolved_title, resolved_authors = _place_download(
            candidate,
            offer,
            temp,
            metadata_reader,
            destination_dir,
            mode,
            author_dir,
            output_pattern=config.search.output_pattern,
            author_queries=author_queries,
        )
        repository.mark_completed(
            record.id,
            destination,
            filename=candidate.filename,
            author=candidate.author,
            title=candidate.title,
        )
        return PackResult(
            True,
            destination,
            skipped=kept_existing,
            author=resolved_author,
            title=resolved_title,
            authors=resolved_authors,
        )
    finally:
        temp.unlink(missing_ok=True)


def _record_attempt_failure(
    record_id: int,
    exc: Exception,
    repository: PackRepository,
    config: AppConfig,
    attempt: int,
    sleeper: Callable[[float], None],
    preserve_completed: bool = False,
) -> str:
    last_error = str(exc)
    repository.mark_failed(record_id, last_error, preserve_completed=preserve_completed)
    if attempt < config.retry.pack_retries:
        sleeper(config.retry.pack_backoff_seconds * 2**attempt)
    return last_error


def _candidate_destination(
    candidate: Candidate,
    config: AppConfig,
    destination_dir: Path,
    mode: Literal["search", "backlog"],
    author_dir: Path | None,
    author_queries: Sequence[str],
) -> Path:
    return resolve_destination(
        mode=mode,
        author=_destination_author((), candidate, author_queries),
        title=candidate.title,
        extension=_safe_extension(candidate.filename),
        output_dir=destination_dir,
        output_pattern=config.search.output_pattern,
        author_dir=author_dir,
    )


def _existing_file_matches_candidate(
    candidate: Candidate,
    existing_authors: tuple[str, ...],
    existing_author: str | None,
    existing_title: str | None,
) -> bool:
    if existing_title is None or normalize_text(existing_title) != normalize_text(candidate.title):
        return False
    if candidate.author is None:
        return existing_author is None
    authors = existing_authors or ((existing_author,) if existing_author else ())
    return any(author_matches(author, candidate.author) for author in authors)


def _pre_request_existing_destination(
    candidate: Candidate,
    *,
    config: AppConfig,
    destination_dir: Path,
    mode: Literal["search", "backlog"],
    author_dir: Path | None,
    metadata_reader: MetadataReader,
    author_queries: Sequence[str],
) -> PackResult | None:
    if mode == "backlog" and author_dir is None:
        return None
    predicted_destination = _candidate_destination(candidate, config, destination_dir, mode, author_dir, author_queries)
    if not predicted_destination.resolve(strict=False).is_file():
        return None
    existing_metadata = _placement_metadata(metadata_reader, predicted_destination)
    existing_authors, existing_author, existing_title = existing_metadata
    if not _existing_file_matches_candidate(candidate, existing_authors, existing_author, existing_title):
        return None
    destination, kept_existing, resolved_author, resolved_title, resolved_authors = _keep_existing_destination(
        candidate, predicted_destination, None, metadata_reader, existing_metadata=existing_metadata
    )
    return PackResult(
        True,
        destination,
        skipped=kept_existing,
        preflight_skip=True,
        author=resolved_author,
        title=resolved_title,
        authors=resolved_authors,
    )


def download_candidate(
    candidate: Candidate,
    *,
    config: AppConfig,
    irc: IrcGateway,
    repository: PackRepository,
    pacer: RequestPacer,
    destination_dir: Path,
    mode: Literal["search", "backlog"],
    author_dir: Path | None = None,
    downloader: Downloader | None = None,
    metadata_reader: MetadataReader = read_metadata,
    sleeper: Callable[[float], None] = time.sleep,
    clock: Callable[[], float] = time.monotonic,
    author_queries: Sequence[str] = (),
) -> PackResult:
    """Request, download and place one candidate pack, retrying failures with backoff except missing DCC offers
    and disallowed offer formats.

    A candidate whose candidate-derived destination is an existing file whose metadata matches the
    candidate's normalized title/author is skipped before any request is sent, keeping the existing
    file without recording download credit. Pre-request check failures log a warning and fall through.
    Missing DCC offers and DCC offers whose filename carries an extension-shaped suffix that is not an
    allowed download format are not retried; other failures retry with backoff. Completed-record cache
    hits occur only when their recorded destination exists under the current target root and their
    recorded filename matches the candidate, so each library path keeps independent owned books. A
    failed filename-changed replacement preserves the previous completed row. Destination authors are
    canonicalised; a one-word canonical author whose candidate matches a value in ``author_queries``
    takes that query's title-cased spelling.
    """
    try:
        existing_destination = _pre_request_existing_destination(
            candidate,
            config=config,
            destination_dir=destination_dir,
            mode=mode,
            author_dir=author_dir,
            metadata_reader=metadata_reader,
            author_queries=author_queries,
        )
    except Exception as exc:
        logger.warning("pre-request destination check failed, continuing with download: {}", exc)
        existing_destination = None
    if existing_destination is not None:
        return existing_destination
    record = repository.get_or_create(
        PackSpec(
            candidate.network,
            candidate.channel,
            candidate.bot,
            candidate.pack_number,
            candidate.filename,
            candidate.author,
            candidate.title,
        )
    )
    completed = _completed_pack_result(record, metadata_reader, destination_dir, author_dir, candidate.filename)
    if completed is not None:
        return completed
    preserve_completed = record.status == "completed"
    last_error = "download failed"
    no_dcc_offer = False
    attempts_made = 0
    for attempt in range(config.retry.pack_retries + 1):
        attempts_made = attempt + 1
        try:
            return _attempt_pack(
                candidate,
                record,
                config=config,
                irc=irc,
                repository=repository,
                pacer=pacer,
                destination_dir=destination_dir,
                mode=mode,
                author_dir=author_dir,
                downloader=downloader,
                metadata_reader=metadata_reader,
                clock=clock,
                author_queries=author_queries,
                preserve_completed=preserve_completed,
            )
        except NoDccOfferError as exc:
            last_error = str(exc)
            no_dcc_offer = True
            repository.mark_failed(record.id, last_error, preserve_completed=preserve_completed)
            break
        except OfferFormatError as exc:
            last_error = str(exc)
            repository.mark_failed(record.id, last_error, preserve_completed=preserve_completed)
            break
        except Exception as exc:
            last_error = _record_attempt_failure(
                record.id,
                exc,
                repository,
                config,
                attempt,
                sleeper,
                preserve_completed=preserve_completed,
            )
    logger.warning(
        "pack failed after {} attempt(s): network={} channel={} bot={} pack_number={} filename={!r} request={!r}: {}",
        attempts_made,
        candidate.network,
        candidate.channel,
        candidate.bot,
        candidate.pack_number,
        candidate.filename,
        candidate.request or format_pack_request(candidate.pack_number),
        last_error,
    )
    return PackResult(False, None, last_error, no_dcc_offer=no_dcc_offer)


def _channel_config(config: AppConfig, network: str, channel_name: str) -> ChannelConfig | None:
    wanted = channel_name.casefold()
    return next(
        (
            channel
            for channel in config.irc.channels
            if channel.name.casefold() == wanted and channel.network == network
        ),
        None,
    )


def _drain_pending_events(irc: IrcGateway) -> None:
    """Discard queued messages before sending a search or download request."""
    while irc.get_event(timeout=0) is not None:
        pass


def _send_search_request(
    channel_cfg: ChannelConfig,
    query: Query,
    irc: IrcGateway,
    pacer: RequestPacer,
    state: ChannelSearchState,
    summary: RunSummary,
) -> bool:
    pacer.acquire(RequestClass.SEARCH)
    _drain_pending_events(irc)
    target = channel_cfg.search_bot or channel_cfg.name
    command = state.command_for(query.value)
    try:
        irc.send_message(channel_cfg.network, target, command)
    except Exception as exc:
        summary.failed_searches += 1
        logger.warning("IRC search send failed for {} {}: {}", channel_cfg.network, channel_cfg.name, exc)
        return False
    logger.info(
        "search command sent: network={} channel={} target={} command={!r}",
        channel_cfg.network,
        channel_cfg.name,
        target,
        command,
    )
    return True


def _private_archive_decision(
    event: IrcMessage,
    channel_cfg: ChannelConfig,
    state: ChannelSearchState,
) -> tuple[DccOffer | None, str | None]:
    offer = parse_dcc_send(event.text)
    if offer is None or not offer.filename.casefold().endswith((".zip", ".txt")):
        return None, None
    if channel_cfg.result_pattern:
        return offer, "result_pattern configured"
    if not state.trusts_private_sender(event.sender):
        return offer, "untrusted sender"
    if not channel_cfg.search_bot and not offer.filename.casefold().startswith("searchbot_results_for_"):
        return offer, "unexpected archive filename"
    return offer, None


def _decode_archive_text(data: bytes) -> str:
    try:
        return data.decode("utf-8-sig")
    except UnicodeDecodeError:
        return data.decode("cp1252", errors="replace")


def _is_zip_data(data: bytes) -> bool:
    return data[:4] in (b"PK\x03\x04", b"PK\x05\x06", b"PK\x07\x08")


def _read_zip_text_members(archive: zipfile.ZipFile) -> str:
    names = sorted(name for name in archive.namelist() if name.lower().endswith(".txt"))
    if not names:
        raise XdccError("search results archive contains no .txt file")
    if len(names) > _MAX_SEARCH_ARCHIVE_MEMBERS:
        raise XdccError("search results archive has too many entries")
    chunks: list[str] = []
    total = 0
    for name in names:
        remaining = _MAX_SEARCH_RESULTS_BYTES - total
        with archive.open(name) as member:
            chunk = member.read(remaining + 1)
        if len(chunk) > remaining:
            raise XdccError("search results archive text is too large")
        total += len(chunk)
        chunks.append(_decode_archive_text(chunk))
    return "\n".join(chunks)


def _extract_zip_search_text(data: bytes, path: Path) -> str:
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as archive:
            return _read_zip_text_members(archive)
    except (zipfile.BadZipFile, OSError, RuntimeError, NotImplementedError, zlib.error, lzma.LZMAError) as exc:
        raise XdccError(f"invalid search results zip archive {path.name}") from exc


def _extract_search_results_text(path: Path, *, offer_was_zip: bool) -> str:
    try:
        data = path.read_bytes()
    except OSError as exc:
        raise XdccError(f"cannot read search results file {path.name}: {exc}") from exc
    if _is_zip_data(data):
        return _extract_zip_search_text(data, path)
    if len(data) > _MAX_SEARCH_RESULTS_BYTES:
        raise XdccError("search results text is too large")
    text = _decode_archive_text(data)
    if offer_was_zip and not any(line.strip().startswith("!") for line in text.splitlines()):
        raise XdccError(f"invalid search results zip archive {path.name}")
    return text


def _utc_now() -> datetime:
    """Return the current UTC instant for saved search results timestamps."""
    return datetime.now(UTC)


_MAX_RESULTS_COMPONENT_BYTES = 50
_PARSED_RESULTS_SUFFIX = ".parsed.json"


def _archive_suffix(offer_filename: str) -> str:
    """Return the received archive suffix (`.txt` or `.zip`), or "" when absent."""
    if offer_filename.casefold().endswith((".zip", ".txt")):
        return offer_filename[-4:]
    return ""  # defensive: only gated .txt/.zip offers reach the save path


def _saved_archive_name(offer_filename: str, network: str, channel: str, now: datetime) -> str:
    """Return the sanitised basename for a saved search results archive."""
    stamp = now.strftime("%Y%m%dT%H%M%SZ")
    network_part = sanitize_filename(network, max_bytes=_MAX_RESULTS_COMPONENT_BYTES)
    channel_part = sanitize_filename(channel, max_bytes=_MAX_RESULTS_COMPONENT_BYTES)
    prefix = f"{stamp}-{network_part}-{channel_part}-"
    suffix = _archive_suffix(offer_filename)
    stem_source = offer_filename[: len(offer_filename) - len(suffix)] if suffix else offer_filename
    reserve = max(len(suffix.encode("utf-8")), len(_PARSED_RESULTS_SUFFIX))
    budget = max(1, 255 - len(prefix.encode("utf-8")) - reserve)
    return f"{prefix}{sanitize_filename(stem_source, max_bytes=budget)}{suffix}"


def _parsed_results_path(raw_path: Path) -> Path:
    """Return the parsed listing path paired with a saved raw archive."""
    suffix = _archive_suffix(raw_path.name)
    base = raw_path.name[: len(raw_path.name) - len(suffix)] if suffix else raw_path.name
    return raw_path.with_name(f"{base}{_PARSED_RESULTS_SUFFIX}")


def _save_search_archive(
    config: AppConfig,
    channel_cfg: ChannelConfig,
    offer: DccOffer,
    archive_path: Path,
    now: datetime,
) -> Path | None:
    try:
        target = config.search.results_dir / _saved_archive_name(
            offer.filename, channel_cfg.network, channel_cfg.name, now
        )
        data = archive_path.read_bytes()
        config.search.results_dir.mkdir(parents=True, exist_ok=True)
        target.write_bytes(data)
    except (OSError, UnicodeError) as exc:
        logger.warning(
            "cannot save search results archive {!r} to {}: {}", offer.filename, config.search.results_dir, exc
        )
        return None
    parsed_path = _parsed_results_path(target)
    try:
        parsed_path.unlink(missing_ok=True)
    except OSError as exc:
        logger.warning("cannot remove stale parsed search results {}: {}", parsed_path, exc)
    logger.info("saved search results archive: path={}", target)
    return target


def _write_parsed_results(
    raw_path: Path,
    query: Query,
    channel_cfg: ChannelConfig,
    offer: DccOffer,
    candidates: Sequence[Candidate],
    now: datetime,
) -> None:
    parsed_path = _parsed_results_path(raw_path)
    payload = {
        "query": query.value,
        "query_kind": query.kind,
        "network": channel_cfg.network,
        "channel": channel_cfg.name,
        "timestamp": now.strftime("%Y-%m-%dT%H:%M:%SZ"),
        "source_filename": offer.filename,
        "candidates": [
            {
                "network": candidate.network,
                "channel": candidate.channel,
                "bot": candidate.bot,
                "pack_number": candidate.pack_number,
                "filename": candidate.filename,
                "title": candidate.title,
                "author": candidate.author,
            }
            for candidate in candidates
        ],
    }
    try:
        data = (json.dumps(payload, indent=2, ensure_ascii=False) + "\n").encode("utf-8")
        parsed_path.write_bytes(data)
    except (OSError, UnicodeError) as exc:
        logger.warning("cannot write parsed search results to {}: {}", parsed_path, exc)
        return
    logger.info("wrote parsed search results: path={}", parsed_path)


def _load_search_results_archive(
    offer: DccOffer,
    config: AppConfig,
    channel_cfg: ChannelConfig,
    query: Query,
    timeout_seconds: float,
) -> list[Candidate]:
    if offer.size > _MAX_SEARCH_ARCHIVE_BYTES:
        raise XdccError(f"search results archive too large: {offer.size} bytes")
    with tempfile.TemporaryDirectory(prefix="bookarr-search-") as temp_dir:
        archive_path = download_offer(
            offer,
            Path(temp_dir),
            idle_timeout=min(config.wait.search_reply_seconds, timeout_seconds),
            allow_private_hosts=config.irc.allow_private_dcc,
            max_seconds=timeout_seconds,
        )
        now = _utc_now()
        saved_path = _save_search_archive(config, channel_cfg, offer, archive_path, now)
        text = _extract_search_results_text(archive_path, offer_was_zip=offer.filename.casefold().endswith(".zip"))
    candidates = parse_search_results_text(text, network=channel_cfg.network, channel=channel_cfg.name)
    if saved_path is not None:
        _write_parsed_results(saved_path, query, channel_cfg, offer, candidates, now)
    return candidates


def _collect_search_archive(
    channel_cfg: ChannelConfig,
    event: IrcMessage,
    offer: DccOffer,
    config: AppConfig,
    query: Query,
    summary: RunSummary,
    timeout_seconds: float,
) -> list[Candidate] | None:
    logger.info(
        "search results archive offer: network={} channel={} sender={!r} filename={!r}",
        channel_cfg.network,
        channel_cfg.name,
        event.sender,
        offer.filename,
    )
    try:
        candidates = _load_search_results_archive(offer, config, channel_cfg, query, timeout_seconds)
    except Exception as exc:
        summary.failed_searches += 1
        logger.warning(
            "failed to read search results archive from {!r} on {}: {}",
            event.sender,
            channel_cfg.name,
            exc,
        )
        return None
    logger.info(
        "search results archive from {!r} on {} parsed {} candidate(s)",
        event.sender,
        channel_cfg.name,
        len(candidates),
    )
    return candidates


def _search_bot_event_matches(channel_cfg: ChannelConfig, event: IrcMessage) -> bool:
    if event.sender.casefold() != channel_cfg.search_bot.casefold():
        return False
    wrong_channel = event.target.startswith(("#", "&")) and event.target.casefold() != channel_cfg.name.casefold()
    return not wrong_channel


def _event_matches_channel(channel_cfg: ChannelConfig, event: IrcMessage) -> bool:
    if event.network != channel_cfg.network:
        return False
    if channel_cfg.search_bot:
        return _search_bot_event_matches(channel_cfg, event)
    return event.target.casefold() == channel_cfg.name.casefold()


def _log_archive_rejection(
    channel_cfg: ChannelConfig,
    event: IrcMessage,
    archive_offer: DccOffer,
    archive_reason: str,
    state: ChannelSearchState,
) -> None:
    if state.claim_archive_warning(event.sender, archive_offer):
        logger.warning(
            "ignoring search results archive from {!r} on {}: {}",
            event.sender,
            channel_cfg.name,
            archive_reason,
        )
    else:
        logger.debug(
            "ignoring repeated search results archive from {!r} on {}: {}",
            event.sender,
            channel_cfg.name,
            archive_reason,
        )


def _collect_private_archive_candidates(
    channel_cfg: ChannelConfig,
    query: Query,
    config: AppConfig,
    event: IrcMessage,
    state: ChannelSearchState,
    summary: RunSummary,
    timeout_seconds: float,
) -> list[Candidate] | None:
    if parse_dcc_send(event.text) is None:
        state.observe_private_sender(event.sender, event.text, query.value)
    archive_offer, archive_reason = _private_archive_decision(event, channel_cfg, state)
    if archive_offer is None:
        return None
    if archive_reason is not None:
        _log_archive_rejection(channel_cfg, event, archive_offer, archive_reason, state)
        return []
    if not state.claim_archive_offer(event.sender, archive_offer):
        logger.debug(
            "ignoring duplicate search results archive offer from {!r} on {}",
            event.sender,
            channel_cfg.name,
        )
        return []
    archive_candidates = _collect_search_archive(
        channel_cfg, event, archive_offer, config, query, summary, timeout_seconds
    )
    if archive_candidates is None:
        state.release_archive_offer(event.sender, archive_offer)
        return []
    return archive_candidates


def _log_private_fallback(
    channel_cfg: ChannelConfig,
    event: IrcMessage,
    state: ChannelSearchState,
    *,
    matches_channel: bool,
) -> None:
    if state.trusts_private_sender(event.sender):
        logger.info(
            "search bot private message: network={} channel={} sender={!r} text={!r}",
            event.network,
            channel_cfg.name,
            event.sender,
            event.text,
        )
    elif not matches_channel:
        logger.debug(
            "ignoring private message from untrusted sender: network={} channel={} sender={!r}",
            event.network,
            channel_cfg.name,
            event.sender,
        )


def _active_channel_states(
    network: str,
    states: dict[tuple[str, str], ChannelSearchState],
    searched: set[tuple[str, str]],
) -> list[ChannelSearchState]:
    return [other for key, other in states.items() if key[0] == network and key in searched]


def _pinned_channel_matches(active: list[ChannelSearchState], sender: str) -> list[ChannelSearchState]:
    return [other for other in active if (other.pinned_search_bot or "").casefold() == sender]


def _observed_channel_match(
    active: list[ChannelSearchState],
    state: ChannelSearchState,
    event: IrcMessage,
) -> ChannelSearchState | None:
    observed = [other for other in active if other is not state and other.trusts_private_sender(event.sender)]
    return observed[0] if len(observed) == 1 else None


def _private_channel_target(
    config: AppConfig,
    channel_cfg: ChannelConfig,
    state: ChannelSearchState,
    states: dict[tuple[str, str], ChannelSearchState],
    event: IrcMessage,
    searched: set[tuple[str, str]],
) -> tuple[ChannelConfig, ChannelSearchState]:
    if event.target.casefold() != config.irc.nick.casefold():
        return channel_cfg, state
    active = _active_channel_states(channel_cfg.network, states, searched)
    sender = event.sender.casefold()
    pinned = _pinned_channel_matches(active, sender)
    if len(pinned) == 1:
        return pinned[0].channel, pinned[0]
    if not pinned:
        observed = _observed_channel_match(active, state, event)
        if observed is not None:
            return observed.channel, observed
    return channel_cfg, state


def _collect_event_candidates(
    channel_cfg: ChannelConfig,
    query: Query,
    config: AppConfig,
    event: IrcMessage,
    state: ChannelSearchState,
    summary: RunSummary,
    timeout_seconds: float,
    states: dict[tuple[str, str], ChannelSearchState],
    searched: set[tuple[str, str]],
) -> list[Candidate]:
    is_private = event.target.casefold() == config.irc.nick.casefold()
    target_cfg, target_state = (
        _private_channel_target(config, channel_cfg, state, states, event, searched)
        if is_private
        else (channel_cfg, state)
    )
    if is_private:
        private_candidates = _collect_private_archive_candidates(
            target_cfg, query, config, event, target_state, summary, timeout_seconds
        )
        if private_candidates is not None:
            return private_candidates
    matches_channel = _event_matches_channel(target_cfg, event)
    if matches_channel:
        candidate = target_state.parse(event)
        if candidate is not None:
            return [candidate]
    if is_private:
        _log_private_fallback(target_cfg, event, target_state, matches_channel=matches_channel)
    return []


def _collect_channel_candidates(
    channel_cfg: ChannelConfig,
    query: Query,
    config: AppConfig,
    irc: IrcGateway,
    pacer: RequestPacer,
    state: ChannelSearchState,
    reply_seconds: float,
    clock: Callable[[], float],
    summary: RunSummary,
    states: dict[tuple[str, str], ChannelSearchState],
    searched: set[tuple[str, str]],
) -> list[Candidate]:
    if not _send_search_request(channel_cfg, query, irc, pacer, state, summary):
        return []
    deadline = clock() + reply_seconds
    candidates: list[Candidate] = []
    while clock() < deadline:
        event = irc.get_event(timeout=max(0.0, deadline - clock()))
        if event is None:
            break
        if not isinstance(event, IrcMessage):
            continue
        if event.network != channel_cfg.network:
            continue
        remaining = max(0.0, deadline - clock())
        if remaining <= 0:
            break
        candidates.extend(
            _collect_event_candidates(channel_cfg, query, config, event, state, summary, remaining, states, searched)
        )
    logger.info(
        "search collection complete: network={} channel={} query={!r} candidates={}",
        channel_cfg.network,
        channel_cfg.name,
        query.value,
        len(candidates),
    )
    return candidates


def _collect_candidates(
    config: AppConfig,
    query: Query,
    irc: IrcGateway,
    pacer: RequestPacer,
    states: dict[tuple[str, str], ChannelSearchState],
    clock: Callable[[], float],
    summary: RunSummary,
) -> list[Candidate]:
    """Send a query to every available channel and collect parsed candidates."""
    candidates: list[Candidate] = []
    for state in states.values():
        state.begin_query()
    searched: set[tuple[str, str]] = set()
    for network, channel_name in irc.available_channels():
        channel_cfg = _channel_config(config, network, channel_name)
        if channel_cfg is None:
            continue
        state = states.setdefault((network, channel_name), ChannelSearchState(channel_cfg))
        searched.add((network, channel_name))
        candidates.extend(
            _collect_channel_candidates(
                channel_cfg,
                query,
                config,
                irc,
                pacer,
                state,
                config.wait.search_reply_seconds,
                clock,
                summary,
                states,
                searched,
            )
        )
    return candidates


def _eligible_query_candidates(
    candidates: Sequence[Candidate],
    allowed_formats: set[str],
    owned_books: Sequence[OwnedBook],
) -> list[Candidate]:
    return [
        candidate
        for candidate in candidates
        if candidate_format(candidate.filename) in allowed_formats
        and not is_owned(candidate.title, candidate.author, owned_books)
    ]


def _record_collected_candidates(
    candidates: list[Candidate],
    owned_books: Sequence[OwnedBook],
    summary: RunSummary,
) -> None:
    summary.candidates += len(candidates)
    summary.skipped_owned += sum(1 for c in candidates if is_owned(c.title, c.author, owned_books))


def _has_full_author_match(
    candidates: list[Candidate],
    allowed_formats: set[str],
    owned_books: Sequence[OwnedBook],
    query: Query,
) -> bool:
    eligible = _eligible_query_candidates(candidates, allowed_formats, owned_books)
    return any(
        candidate.author is not None and author_matches_full(candidate.author, query.value) for candidate in eligible
    )


def _collect_retry_author_candidates(
    config: AppConfig,
    query: Query,
    irc: IrcGateway,
    pacer: RequestPacer,
    states: dict[tuple[str, str], ChannelSearchState],
    clock: Callable[[], float],
    summary: RunSummary,
    owned_books: Sequence[OwnedBook],
) -> tuple[list[Candidate], Query] | None:
    variant = author_query_variant(query.value)
    if variant is None:
        return None
    retry_query = Query("author", variant)
    logger.info("retrying author search with spaced initials: query={!r} retry={!r}", query.value, variant)
    failures_before_retry = summary.failed_searches
    retry_candidates = _collect_candidates(config, retry_query, irc, pacer, states, clock, summary)
    _record_collected_candidates(retry_candidates, owned_books, summary)
    allowed_formats = {fmt.lower() for fmt in config.download.formats}
    retry_eligible = _eligible_query_candidates(retry_candidates, allowed_formats, owned_books)
    if any(candidate_matches_query(candidate, retry_query) for candidate in retry_eligible):
        return retry_candidates, retry_query
    summary.failed_searches = failures_before_retry
    return None


def _collect_query_candidates(
    config: AppConfig,
    query: Query,
    irc: IrcGateway,
    pacer: RequestPacer,
    states: dict[tuple[str, str], ChannelSearchState],
    clock: Callable[[], float],
    summary: RunSummary,
    owned_books: Sequence[OwnedBook],
) -> tuple[list[Candidate], Query]:
    """Collect candidates for one query, retrying author queries without a full match and falling back when the retry has no matching result.

    Returns the candidate list and the query used to collect it for grouping.
    """
    candidates = _collect_candidates(config, query, irc, pacer, states, clock, summary)
    _record_collected_candidates(candidates, owned_books, summary)
    if query.kind != "author":
        return candidates, query
    allowed_formats = {fmt.lower() for fmt in config.download.formats}
    if _has_full_author_match(candidates, allowed_formats, owned_books, query):
        return candidates, query
    retry = _collect_retry_author_candidates(config, query, irc, pacer, states, clock, summary, owned_books)
    if retry is None:
        return candidates, query
    return retry


def _record_group_success(
    candidate: Candidate,
    result: PackResult,
    summary: RunSummary,
    owned_books: list[OwnedBook],
) -> None:
    if not result.skipped:
        summary.downloaded += 1
    if result.destination_path is None:
        return
    owned_title = result.title or candidate.title
    owned_author = result.author if result.author is not None else candidate.author
    owned_authors = result.authors or ((owned_author,) if owned_author else ())
    owned_books.append(
        OwnedBook(
            result.destination_path,
            owned_title,
            owned_author,
            result.destination_path.suffix.lower(),
            authors=owned_authors,
        )
    )


def _next_responsive_index(
    remaining: Sequence[Candidate],
    unresponsive_bots: set[tuple[str, str]],
) -> int | None:
    for index, item in enumerate(remaining):
        if (item.network, item.bot.casefold()) not in unresponsive_bots:
            return index
    return None


def _log_deferred_unresponsive(
    remaining: Sequence[Candidate],
    unresponsive_bots: set[tuple[str, str]],
    deferred_logged: set[int],
) -> None:
    for skipped in remaining:
        bot_key = (skipped.network, skipped.bot.casefold())
        if id(skipped) in deferred_logged or bot_key not in unresponsive_bots:
            continue
        deferred_logged.add(id(skipped))
        logger.info(
            "deferring unresponsive bot {!r} on {} while responsive candidates remain",
            skipped.bot,
            skipped.network,
        )


def _take_next_candidate(
    remaining: list[Candidate],
    unresponsive_bots: set[tuple[str, str]],
    deferred_logged: set[int],
) -> Candidate:
    index = _next_responsive_index(remaining, unresponsive_bots)
    if index is None:
        return remaining.pop(0)
    candidate = remaining.pop(index)
    _log_deferred_unresponsive(remaining, unresponsive_bots, deferred_logged)
    return candidate


def _execute_groups(
    config: AppConfig,
    groups: Sequence[CandidateGroup],
    irc: IrcGateway,
    repository: PackRepository,
    pacer: RequestPacer,
    clock: Callable[[], float],
    sleeper: Callable[[float], None],
    downloader: Downloader | None,
    metadata_reader: MetadataReader,
    destination_dir: Path,
    mode: Literal["search", "backlog"],
    author_dir: Path | None,
    summary: RunSummary,
    owned_books: list[OwnedBook],
    unresponsive_bots: set[tuple[str, str]],
    author_queries: Sequence[str] = (),
) -> None:
    """Download one candidate per group, falling back serially on failure.

    While an untried responsive candidate remains, bots marked unresponsive are deferred; once
    none remains, deferred candidates are tried in original group order as a last resort. A
    no-DCC-offer failure marks the bot unresponsive for later groups and calls; a later
    successful result that is neither a cache hit nor a preflight skip clears that mark.
    ``author_queries`` is forwarded to ``download_candidate`` for destination author title-casing.
    """
    for group in groups:
        remaining = list(group.candidates)
        deferred_logged: set[int] = set()
        while remaining:
            candidate = _take_next_candidate(remaining, unresponsive_bots, deferred_logged)
            bot_key = (candidate.network, candidate.bot.casefold())
            result = download_candidate(
                candidate,
                config=config,
                irc=irc,
                repository=repository,
                pacer=pacer,
                destination_dir=destination_dir,
                mode=mode,
                author_dir=author_dir,
                downloader=downloader,
                metadata_reader=metadata_reader,
                sleeper=sleeper,
                clock=clock,
                author_queries=author_queries,
            )
            if result.success:
                if not result.cache_hit and not result.preflight_skip:
                    unresponsive_bots.discard(bot_key)
                _record_group_success(candidate, result, summary, owned_books)
                break
            summary.failed_packs += 1
            if result.no_dcc_offer:
                unresponsive_bots.add(bot_key)


def _record_channel_failures(config: AppConfig, irc: IrcGateway, summary: RunSummary) -> None:
    """Record configured channels and networks that are not available."""
    available = {(network, channel.casefold()) for network, channel in irc.available_channels()}
    configured_channels = {(channel.network, channel.name.casefold()) for channel in config.irc.channels}
    summary.failed_channels = len(configured_channels - available)
    configured_networks = {channel.network for channel in config.irc.channels}
    summary.unavailable_networks = len(configured_networks - set(irc.connected_networks()))


def run_search(
    config: AppConfig,
    queries: Sequence[Query],
    *,
    irc: IrcGateway,
    repository: PackRepository,
    downloader: Downloader | None = None,
    metadata_reader: MetadataReader = read_metadata,
    clock: Callable[[], float] = time.monotonic,
    sleeper: Callable[[float], None] = time.sleep,
) -> RunSummary:
    """Run search mode for queries across available channels and return a summary."""
    summary = RunSummary()
    repository.initialize()
    owned_books = list(scan_library(config.search.output_dir, metadata_reader=metadata_reader).books)
    pacer = RequestPacer(config.wait, clock=clock, sleeper=sleeper)
    states: dict[tuple[str, str], ChannelSearchState] = {}
    unresponsive_bots: set[tuple[str, str]] = set()
    author_queries = tuple(query.value for query in queries if query.kind == "author")
    try:
        irc.connect_all()
        for query in queries:
            summary.queries += 1
            candidates, matched_query = _collect_query_candidates(
                config, query, irc, pacer, states, clock, summary, owned_books
            )
            candidates = filter_allowed_formats(candidates, config.download.formats)
            scores = repository.user_scores() if config.search.prioritize_good_users else None
            groups = build_candidate_groups(
                matched_query, candidates, owned_books, user_scores=scores, allowed_formats=config.download.formats
            )
            _execute_groups(
                config,
                groups,
                irc,
                repository,
                pacer,
                clock,
                sleeper,
                downloader,
                metadata_reader,
                config.search.output_dir,
                "search",
                None,
                summary,
                owned_books,
                unresponsive_bots,
                author_queries=author_queries,
            )
        _record_channel_failures(config, irc, summary)
    finally:
        irc.close()
    return summary


def _valid_backlog_author(author: str, summary: RunSummary) -> bool:
    if not any(ord(ch) < 32 or ord(ch) == 127 for ch in author):
        return True
    summary.failed_searches += 1
    logger.warning("skipping library author with control characters: {!r}", author)
    return False


def _process_backlog_author(
    library_path: Path,
    index: LibraryIndex,
    author: str,
    *,
    config: AppConfig,
    irc: IrcGateway,
    repository: PackRepository,
    pacer: RequestPacer,
    clock: Callable[[], float],
    sleeper: Callable[[float], None],
    downloader: Downloader | None,
    metadata_reader: MetadataReader,
    states: dict[tuple[str, str], ChannelSearchState],
    summary: RunSummary,
    owned_books: list[OwnedBook],
    unresponsive_bots: set[tuple[str, str]],
) -> None:
    summary.queries += 1
    query = Query("author", author)
    candidates, matched_query = _collect_query_candidates(
        config, query, irc, pacer, states, clock, summary, owned_books
    )
    candidates = filter_allowed_formats(candidates, config.download.formats)
    scores = repository.user_scores() if config.search.prioritize_good_users else None
    groups = build_candidate_groups(
        matched_query, candidates, owned_books, user_scores=scores, allowed_formats=config.download.formats
    )
    fallback_folder = library_path / sanitize_filename(_display_component(author))
    author_dir = index.author_folders.get(normalize_text(author), fallback_folder)
    _execute_groups(
        config,
        groups,
        irc,
        repository,
        pacer,
        clock,
        sleeper,
        downloader,
        metadata_reader,
        author_dir,
        "backlog",
        author_dir,
        summary,
        owned_books,
        unresponsive_bots,
    )


def run_backlog(
    config: AppConfig,
    library_paths: Sequence[Path],
    *,
    irc: IrcGateway,
    repository: PackRepository,
    downloader: Downloader | None = None,
    metadata_reader: MetadataReader = read_metadata,
    clock: Callable[[], float] = time.monotonic,
    sleeper: Callable[[float], None] = time.sleep,
) -> RunSummary:
    """Run backlog mode across library paths and return a summary."""
    summary = RunSummary()
    repository.initialize()
    indexes = [
        (library_path, scan_library(library_path, metadata_reader=metadata_reader)) for library_path in library_paths
    ]
    pacer = RequestPacer(config.wait, clock=clock, sleeper=sleeper)
    states: dict[tuple[str, str], ChannelSearchState] = {}
    unresponsive_bots: set[tuple[str, str]] = set()
    try:
        irc.connect_all()
        for library_path, index in indexes:
            owned_books = list(index.books)
            for author in index.authors:
                if not _valid_backlog_author(author, summary):
                    continue
                _process_backlog_author(
                    library_path,
                    index,
                    author,
                    config=config,
                    irc=irc,
                    repository=repository,
                    pacer=pacer,
                    clock=clock,
                    sleeper=sleeper,
                    downloader=downloader,
                    metadata_reader=metadata_reader,
                    states=states,
                    summary=summary,
                    owned_books=owned_books,
                    unresponsive_bots=unresponsive_bots,
                )
        _record_channel_failures(config, irc, summary)
    finally:
        irc.close()
    return summary
