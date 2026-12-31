# Copyright (C) 2026 0xtrsn
# SPDX-License-Identifier: GPL-3.0-or-later
"""One document at a time, from its first load until it is saved.

This decides when a scan is saved. The window and the command line both use it, so
the rules about losing nothing are in one place. Everything here blocks.
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from pathlib import Path

from unstapled.blank import looks_blank
from unstapled.convert import Converter
from unstapled.document import Document, Page, ScannedSide
from unstapled.export import SaveError
from unstapled.library import Library, WorkArea
from unstapled.scanner import LoadResult, Outcome, Scanner
from unstapled.settings import NewDocument, ScanSettings

log = logging.getLogger(__name__)


class BlanksFound(Exception):
    """Some pages look blank. Nothing is saved until the user decides on each."""

    def __init__(self, pages: list[Page]) -> None:
        super().__init__(f"{len(pages)} pages look blank.")
        self.pages = pages


@dataclass
class LoadReport:
    result: LoadResult
    saved: list[Path] = field(default_factory=list)
    blanks: list[Page] = field(default_factory=list)  # ask about these, then call finish()
    error: str = ""  # why an automatic save failed


class Session:
    def __init__(self, library: Library, work: WorkArea, settings: ScanSettings) -> None:
        self.library = library
        self.work = work
        self.folder: str | None = None
        self.name = ""
        self.document: Document | None = None
        # True once a load has gone wrong: from then on, only Finish saves.
        self.held = False
        self._settings = settings
        self._blank: dict[str, bool] = {}

    @property
    def settings(self) -> ScanSettings:
        return self._settings

    def change_settings(self, new: ScanSettings) -> None:
        """Raises ValueError for a setting that is locked because there are pages."""
        if self.document is not None:
            self.document.change_settings(new)
        self._settings = new

    def run_load(
        self,
        scanner: Scanner,
        on_page: Callable[[Page, int], None] = lambda page, index: None,
        should_stop: Callable[[], bool] = lambda: False,
        **options: float,
    ) -> LoadReport:
        """Scan one load, then save if the mode says to and nothing went wrong.

        `on_page` gets each new page and its place in reading order. The page's file may
        be replaced by a PNG of the same number at any moment until this returns.
        """
        if self.document is None:
            self.document = self.work.start(self._settings)
            self._blank = {}
        document = self.document
        if document.pages and not self._takes_more_loads(document):
            # Otherwise two receipts would end up in one document.
            raise ValueError("Decide on the blank pages and save before scanning more.")
        load = document.next_load()

        def add(side: ScannedSide) -> None:
            index = document.add_side(side, load)
            on_page(document.pages[index], index)
            converter.add(side.file)

        try:
            with Converter(document) as converter:
                result = scanner.run_load(
                    document.settings, document.directory, add, should_stop, **options
                )
        except BaseException:
            self.held = True
            raise
        report = LoadReport(result)
        if not document.pages:
            self.discard()
            return report
        if result.outcome is not Outcome.DONE or result.messages:
            self.held = True
        if self._takes_more_loads(document):
            return report
        try:
            report.saved = self.finish()
        except BlanksFound as found:
            report.blanks = found.pages
        except SaveError as error:
            report.error = str(error)
        return report

    def _takes_more_loads(self, document: Document) -> bool:
        return self.held or document.settings.new_document is NewDocument.STACK

    def undecided_blanks(self) -> list[Page]:
        """Pages that look blank and that the user hasn't been asked about."""
        document = self.document
        if document is None:
            return []
        unasked = [page for page in document.pages if page.keep is None]
        new = [page for page in unasked if page.file not in self._blank]

        def check(page: Page) -> bool:
            return looks_blank(document.directory / page.file, document.settings.resolution)

        with ThreadPoolExecutor() as pool:
            self._blank.update(zip((p.file for p in new), pool.map(check, new), strict=True))
        return [page for page in unasked if self._blank[page.file]]

    def decide(self, page: Page, keep: bool) -> None:
        if self.document is not None:
            self.document.set_keep(page.file, keep)

    def finish(
        self, on_progress: Callable[[int, int], None] = lambda done, total: None
    ) -> list[Path]:
        """Save the document and return the files written.

        Raises BlanksFound if the user has to decide first, or SaveError. Either way the
        document stays open.
        """
        document = self.document
        if document is None:
            raise SaveError("There is nothing to save.")
        try:
            blanks = self.undecided_blanks()
            if blanks:
                raise BlanksFound(blanks)
            saved = self.library.save(document, self.folder, self.name, on_progress=on_progress)
        except SaveError:
            self.held = True
            raise
        except OSError as error:
            self.held = True
            raise SaveError(
                f"Couldn't read a page: {error} Your pages are safe in {document.directory}"
            ) from error
        self._close(document)
        return saved

    def discard(self) -> None:
        """Throw the document away. The window must ask first if it has pages."""
        if self.document is not None:
            self._close(self.document)

    def recover(self, document: Document) -> int:
        """Reopen an unsaved scan. Returns how many pages had to be added back.

        It is held, so it is only saved when the user says so.
        """
        if self.document is not None:
            raise ValueError("Finish the open document first.")
        added = document.add_unlisted()
        with Converter(document) as converter:
            for page in document.pages:
                converter.add(page.file)
        self.document = document
        self._settings = document.settings
        self._blank = {}
        self.held = True
        return added

    def _close(self, document: Document) -> None:
        self.document = None
        self.held = False
        try:
            self.work.remove(document.directory)
        except OSError:
            # The document is saved, so this isn't worth reporting as a failure.
            log.exception("Couldn't remove %s", document.directory)
