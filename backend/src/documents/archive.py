"""Expand an uploaded archive into the files inside it.

A ZIP is a container, not a document. Nothing here parses anything: this turns
one archive into the member files it holds, and DocumentParser reads those the
same way it reads a file that was uploaded directly.

Every limit is a refusal, not a truncation. Silently dropping the two hundredth
entry would produce a review that looks complete and is not, so an archive that
exceeds a limit is rejected whole and the caller reports it.

The guards are the ones an archive from outside the building needs: absolute
and traversing paths that would write outside the target, an entry count, a
per-entry and total expanded size, a compression ratio that catches a bomb the
size checks alone would let through, encrypted entries that cannot be read
anyway, and nested archives, which are refused rather than recursed so the
expansion cannot be made unbounded by nesting.
"""

from __future__ import annotations

import zipfile
from dataclasses import dataclass
from io import BytesIO
from pathlib import PurePosixPath

from config import (
    REVIEW_MAX_ARCHIVE_ENTRIES,
    REVIEW_MAX_ARCHIVE_RATIO,
    REVIEW_MAX_FILE_BYTES,
    REVIEW_MAX_TOTAL_BYTES,
)

ARCHIVE_EXTENSIONS = {".zip"}


class ArchiveError(Exception):
    """The archive cannot be expanded safely. The message is displayable."""


@dataclass(frozen=True)
class ArchiveMember:
    """One file recovered from an archive, with where it came from."""

    name: str
    data: bytes
    archive_name: str
    internal_path: str


def is_archive(filename: str) -> bool:
    return PurePosixPath(filename.lower()).suffix in ARCHIVE_EXTENSIONS


def expand_archive(
    archive_name: str,
    data: bytes,
    *,
    max_entries: int = REVIEW_MAX_ARCHIVE_ENTRIES,
    max_entry_bytes: int = REVIEW_MAX_FILE_BYTES,
    max_total_bytes: int = REVIEW_MAX_TOTAL_BYTES,
    max_ratio: int = REVIEW_MAX_ARCHIVE_RATIO,
) -> list[ArchiveMember]:
    """Return the readable files inside `data`, or raise ArchiveError."""
    try:
        archive = zipfile.ZipFile(BytesIO(data))
    except zipfile.BadZipFile as err:
        raise ArchiveError(f"{archive_name} is not a readable ZIP file.") from err

    with archive:
        entries = [item for item in archive.infolist() if not item.is_dir()]

        if len(entries) > max_entries:
            raise ArchiveError(
                f"{archive_name} holds {len(entries)} files, "
                f"more than the {max_entries} allowed."
            )

        declared_total = sum(item.file_size for item in entries)
        if declared_total > max_total_bytes:
            raise ArchiveError(
                f"{archive_name} expands to {declared_total} bytes, "
                f"more than the {max_total_bytes} allowed."
            )

        compressed_total = sum(item.compress_size for item in entries)
        if (
            compressed_total > 0
            and declared_total // compressed_total > max_ratio
        ):
            raise ArchiveError(
                f"{archive_name} expands {declared_total // compressed_total}x, "
                f"beyond the {max_ratio}x limit."
            )

        members: list[ArchiveMember] = []
        extracted_total = 0

        for entry in entries:
            internal_path = entry.filename
            _reject_unsafe_path(archive_name, internal_path)

            if is_archive(internal_path):
                raise ArchiveError(
                    f"{archive_name} contains a nested archive "
                    f"({internal_path}), which is not supported."
                )

            if entry.flag_bits & 0x1:
                raise ArchiveError(
                    f"{archive_name} contains an encrypted entry "
                    f"({internal_path}), which cannot be read."
                )

            if entry.file_size > max_entry_bytes:
                raise ArchiveError(
                    f"{internal_path} in {archive_name} is "
                    f"{entry.file_size} bytes, more than the "
                    f"{max_entry_bytes} allowed."
                )

            # Read one byte past the ceiling. The header is a claim, and this
            # is the only way to catch an entry that lied about its size.
            with archive.open(entry) as handle:
                payload = handle.read(max_entry_bytes + 1)

            if len(payload) > max_entry_bytes:
                raise ArchiveError(
                    f"{internal_path} in {archive_name} is larger than its "
                    f"header declared and exceeds the "
                    f"{max_entry_bytes} byte limit."
                )

            extracted_total += len(payload)
            if extracted_total > max_total_bytes:
                raise ArchiveError(
                    f"{archive_name} expands past the "
                    f"{max_total_bytes} byte limit."
                )

            members.append(
                ArchiveMember(
                    name=PurePosixPath(internal_path).name,
                    data=payload,
                    archive_name=archive_name,
                    internal_path=internal_path,
                )
            )

        return members


def _reject_unsafe_path(archive_name: str, internal_path: str) -> None:
    """Refuse any member whose path could escape where it is written.

    Nothing here writes to disk today, but the path travels into provenance
    and log lines, and an archive is the classic way to smuggle one.
    """
    normalised = internal_path.replace("\\", "/")
    path = PurePosixPath(normalised)

    if path.is_absolute() or normalised.startswith("/"):
        raise ArchiveError(
            f"{archive_name} contains an absolute path ({internal_path})."
        )

    if ".." in path.parts:
        raise ArchiveError(
            f"{archive_name} contains a traversing path ({internal_path})."
        )

    # A Windows drive letter survives PurePosixPath, which treats "C:/x" as
    # relative.
    if len(normalised) > 1 and normalised[1] == ":":
        raise ArchiveError(
            f"{archive_name} contains an absolute path ({internal_path})."
        )
