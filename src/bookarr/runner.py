"""Search and backlog run orchestration for Bookarr."""

from __future__ import annotations

import time
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING

from loguru import logger

from bookarr.db import PackSpec
from bookarr.events import IrcMessage
from bookarr.library import OwnedBook, is_owned, read_metadata, read_metadata_creators, scan_library
from bookarr.normalize import SUPPORTED_EXTENSIONS, normalize_text, sanitize_filename
from bookarr.queue import RequestClass, RequestPacer
from bookarr.search import ChannelSearchState, Query, build_candidate_groups
from bookarr.xdcc import DccOffer, XdccError, download_offer, format_pack_request, parse_dcc_send

if TYPE_CHECKING:
    from collections.abc import Sequence
    from typing import Literal

    from bookarr.config import AppConfig, ChannelConfig
    from bookarr.db import PackRepository
    from bookarr.irc_client import IrcGateway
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
    author: str | None = field(default=None, compare=False, repr=False)
    title: str | None = field(default=None, compare=False, repr=False)
    authors: tuple[str, ...] = field(default=(), compare=False, repr=False)


Downloader = Callable[[DccOffer, Path, float], Path]
MetadataReader = Callable[[Path], tuple[str | None, str | None]]


def _safe_extension(*filenames: str) -> str:
    for filename in filenames:
        suffix = Path(filename).suffix.lower()
        if suffix in SUPPORTED_EXTENSIONS:
            return suffix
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
    author_dir: Path | None = None,
) -> Path:
    """Return the destination path for a downloaded book."""
    ext = (extension if extension.startswith(".") else f".{extension}").lower()
    if ext not in SUPPORTED_EXTENSIONS:
        ext = ""
    budget = 255 - len(ext.encode("utf-8"))
    if mode == "search":
        author_text = _display_component(author or "Unknown Author")
        title_text = _display_component(title)
        stem = sanitize_filename(f"{author_text} - {title_text}", max_bytes=budget)
        return output_dir / (stem + ext)
    if author_dir is None:
        raise ValueError("author_dir is required in backlog mode")
    return author_dir / (sanitize_filename(_display_component(title), max_bytes=budget) + ext)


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


def _place_download(
    candidate: Candidate,
    offer: DccOffer,
    temp: Path,
    metadata_reader: MetadataReader,
    destination_dir: Path,
    mode: Literal["search", "backlog"],
    author_dir: Path | None,
) -> tuple[Path, bool, str | None, str, tuple[str, ...]]:
    metadata_authors, meta_author, meta_title = _placement_metadata(metadata_reader, temp)
    author = meta_author or candidate.author
    title = meta_title or candidate.title
    authors = metadata_authors or ((author,) if author else ())
    extension = _safe_extension(offer.filename, candidate.filename)
    destination = resolve_destination(
        mode=mode,
        author=author,
        title=title,
        extension=extension,
        output_dir=destination_dir,
        author_dir=author_dir,
    )
    if destination.exists():
        logger.info("destination {} already exists; keeping existing file", destination)
        temp.unlink(missing_ok=True)
        existing_authors, existing_author, existing_title = _placement_metadata(metadata_reader, destination)
        resolved_author = existing_author or candidate.author
        resolved_title = existing_title or candidate.title
        resolved_authors = existing_authors or ((resolved_author,) if resolved_author else ())
        return destination, True, resolved_author, resolved_title, resolved_authors
    destination.parent.mkdir(parents=True, exist_ok=True)
    temp.replace(destination)
    return destination, False, author, title, authors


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
) -> PackResult:
    """Request, download and place one candidate pack, retrying failures with backoff.

    Completed records are skipped only when their recorded destination exists under the current
    target root so each library path keeps independent owned books.
    """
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
    if record.status == "completed" and record.destination_path is not None:
        completed_path = Path(record.destination_path)
        target_root = author_dir or destination_dir
        try:
            inside_target = completed_path.resolve().is_relative_to(target_root.resolve())
        except (OSError, ValueError):
            inside_target = False
        if inside_target and completed_path.exists():
            authors, meta_author, meta_title = _placement_metadata(metadata_reader, completed_path)
            resolved_author = meta_author or record.author
            resolved_title = meta_title or record.title
            resolved_authors = authors or ((resolved_author,) if resolved_author else ())
            return PackResult(
                True,
                completed_path,
                skipped=True,
                author=resolved_author,
                title=resolved_title,
                authors=resolved_authors,
            )

    last_error = "download failed"
    for attempt in range(config.retry.pack_retries + 1):
        temp: Path | None = None
        try:
            pacer.acquire(RequestClass.DOWNLOAD)
            repository.mark_downloading(record.id)
            _drain_pending_events(irc)
            irc.send_message(candidate.network, candidate.bot, format_pack_request(candidate.pack_number))
            offer = _wait_for_offer(irc, candidate, config.wait.dcc_offer_seconds, clock)
            if offer is None:
                raise XdccError("no DCC offer received")
            extension = _safe_extension(offer.filename, candidate.filename)
            if downloader is None:
                temp = download_offer(
                    offer,
                    destination_dir,
                    idle_timeout=config.wait.dcc_idle_seconds,
                    allow_private_hosts=config.irc.allow_private_dcc,
                    expected_suffix=extension,
                )
            else:
                temp = downloader(offer, destination_dir, config.wait.dcc_idle_seconds)
            destination, kept_existing, resolved_author, resolved_title, resolved_authors = _place_download(
                candidate, offer, temp, metadata_reader, destination_dir, mode, author_dir
            )
            temp = None
            repository.mark_completed(record.id, destination)
            return PackResult(
                True,
                destination,
                skipped=kept_existing,
                author=resolved_author,
                title=resolved_title,
                authors=resolved_authors,
            )
        except Exception as exc:
            if temp is not None:
                temp.unlink(missing_ok=True)
                temp = None
            last_error = str(exc)
            repository.mark_failed(record.id, last_error)
            if attempt < config.retry.pack_retries:
                sleeper(config.retry.pack_backoff_seconds * 2**attempt)
        finally:
            if temp is not None:
                temp.unlink(missing_ok=True)
    logger.warning(
        "pack #{} from {} on {} failed after {} attempt(s): {}",
        candidate.pack_number,
        candidate.bot,
        candidate.network,
        config.retry.pack_retries + 1,
        last_error,
    )
    return PackResult(False, None, last_error)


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
    """Discard messages queued before a search request so stale replies are not parsed."""
    while irc.get_event(timeout=0) is not None:
        pass


def _collect_channel_candidates(
    channel_cfg: ChannelConfig,
    query: Query,
    irc: IrcGateway,
    pacer: RequestPacer,
    state: ChannelSearchState,
    reply_seconds: float,
    clock: Callable[[], float],
    summary: RunSummary,
) -> list[Candidate]:
    pacer.acquire(RequestClass.SEARCH)
    _drain_pending_events(irc)
    try:
        irc.send_message(
            channel_cfg.network,
            channel_cfg.search_bot or channel_cfg.name,
            state.command_for(query.value),
        )
    except Exception as exc:
        summary.failed_searches += 1
        logger.warning("IRC search send failed for {} {}: {}", channel_cfg.network, channel_cfg.name, exc)
        return []
    deadline = clock() + reply_seconds
    candidates: list[Candidate] = []
    while clock() < deadline:
        event = irc.get_event(timeout=max(0.0, deadline - clock()))
        if event is None:
            break
        if not isinstance(event, IrcMessage) or event.network != channel_cfg.network:
            continue
        if channel_cfg.search_bot:
            if event.sender.casefold() != channel_cfg.search_bot.casefold():
                continue
            if event.target.startswith(("#", "&")) and event.target.casefold() != channel_cfg.name.casefold():
                continue
        elif event.target.casefold() != channel_cfg.name.casefold():
            continue
        candidate = state.parse(event)
        if candidate is not None:
            candidates.append(candidate)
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
    for network, channel_name in irc.available_channels():
        channel_cfg = _channel_config(config, network, channel_name)
        if channel_cfg is None:
            continue
        state = states.setdefault((network, channel_name), ChannelSearchState(channel_cfg))
        candidates.extend(
            _collect_channel_candidates(
                channel_cfg, query, irc, pacer, state, config.wait.search_reply_seconds, clock, summary
            )
        )
    return candidates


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
) -> None:
    """Download one candidate per group, falling back serially on failure."""
    for group in groups:
        for candidate in group.candidates:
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
            )
            if result.success:
                if not result.skipped:
                    summary.downloaded += 1
                if result.destination_path is not None:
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
                break
            summary.failed_packs += 1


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
    try:
        irc.connect_all()
        for query in queries:
            summary.queries += 1
            candidates = _collect_candidates(config, query, irc, pacer, states, clock, summary)
            summary.candidates += len(candidates)
            summary.skipped_owned += sum(1 for c in candidates if is_owned(c.title, c.author, owned_books))
            groups = build_candidate_groups(query, candidates, owned_books)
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
            )
        _record_channel_failures(config, irc, summary)
    finally:
        irc.close()
    return summary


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
    try:
        irc.connect_all()
        for library_path, index in indexes:
            owned_books = list(index.books)
            for author in index.authors:
                if any(ord(ch) < 32 or ord(ch) == 127 for ch in author):
                    summary.failed_searches += 1
                    logger.warning("skipping library author with control characters: {!r}", author)
                    continue
                summary.queries += 1
                query = Query("author", author)
                candidates = _collect_candidates(config, query, irc, pacer, states, clock, summary)
                summary.candidates += len(candidates)
                summary.skipped_owned += sum(1 for c in candidates if is_owned(c.title, c.author, owned_books))
                groups = build_candidate_groups(query, candidates, owned_books)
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
                )
        _record_channel_failures(config, irc, summary)
    finally:
        irc.close()
    return summary
