"""Shared sourcedata discovery helpers for import workflows."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import List, Optional, Set
import re


@dataclass(frozen=True)
class SourceCandidate:
    """A possible source directory for one participant import."""

    source_path: Path
    source_name: str
    session: Optional[str]
    is_archive: bool


def _strip_archive_suffix(name: str) -> tuple[str, bool]:
    if name.endswith(".tar.gz"):
        return name[:-7], True
    return name, False


def _normalize_participant_id(participant_id: str) -> str:
    return participant_id.replace("sub-", "")


def _parse_legacy_source_name(base_name: str, ds_initials: Optional[str]) -> Optional[tuple[str, Optional[str]]]:
    """Parse names like AB0042 or AB0042SES3."""
    if not ds_initials:
        return None

    if not base_name.startswith(ds_initials):
        return None

    suffix = base_name[len(ds_initials):]
    if not suffix:
        return None

    match = re.match(r"^(?P<pid>[A-Za-z0-9]+?)(?:SES(?P<ses>[A-Za-z0-9]+))?$", suffix, flags=re.IGNORECASE)
    if not match:
        return None

    return match.group("pid"), match.group("ses")


def _parse_sub_source_name(base_name: str) -> Optional[str]:
    """Parse names like sub-0042."""
    match = re.match(r"^sub-(?P<pid>[A-Za-z0-9]+)$", base_name)
    if not match:
        return None
    return match.group("pid")


def _parse_sub_session_archive_name(base_name: str) -> Optional[tuple[str, str]]:
    """Parse archive basenames like sub-0042_ses-01."""
    match = re.match(r"^sub-(?P<pid>[A-Za-z0-9]+)_ses-(?P<ses>[A-Za-z0-9]+)$", base_name)
    if not match:
        return None
    return match.group("pid"), match.group("ses")


def discover_participants_from_source_dir(
    source_dir: Path,
    ds_initials: Optional[str] = None,
    only_uncompressed: bool = False,
) -> List[str]:
    """Discover participant IDs from legacy and BIDS-like sourcedata names."""
    participants: Set[str] = set()

    for item in source_dir.iterdir():
        base_name, is_archive = _strip_archive_suffix(item.name)
        if is_archive and only_uncompressed:
            continue

        legacy = _parse_legacy_source_name(base_name, ds_initials)
        if legacy:
            participants.add(legacy[0])
            continue

        sub_participant = _parse_sub_source_name(base_name)
        if sub_participant:
            participants.add(sub_participant)
            continue

        sub_session_archive = _parse_sub_session_archive_name(base_name)
        if sub_session_archive:
            participants.add(sub_session_archive[0])

    return sorted(participants)


def discover_source_candidates(
    source_dir: Path,
    participant_id: str,
    ds_initials: Optional[str] = None,
    requested_session: Optional[str] = None,
    only_uncompressed: bool = False,
) -> List[SourceCandidate]:
    """Find possible source paths for a participant in supported layouts."""
    normalized_pid = _normalize_participant_id(participant_id)
    candidates: List[SourceCandidate] = []

    for item in source_dir.iterdir():
        base_name, is_archive = _strip_archive_suffix(item.name)
        if is_archive and only_uncompressed:
            continue

        # Legacy format: AB0042 or AB0042SES3
        legacy = _parse_legacy_source_name(base_name, ds_initials)
        if legacy:
            pid, legacy_session = legacy
            if pid != normalized_pid:
                continue
            if requested_session and legacy_session != requested_session:
                continue
            candidates.append(
                SourceCandidate(
                    source_path=source_dir / base_name,
                    source_name=base_name,
                    session=legacy_session,
                    is_archive=is_archive,
                )
            )
            continue

        # BIDS-like format: sub-0042[/ses-01]
        sub_pid = _parse_sub_source_name(base_name)
        if not sub_pid or sub_pid != normalized_pid:
            sub_session_archive = _parse_sub_session_archive_name(base_name)
            if not sub_session_archive:
                continue
            archive_pid, archive_session = sub_session_archive
            if archive_pid != normalized_pid:
                continue
            if requested_session and archive_session != requested_session:
                continue
            candidates.append(
                SourceCandidate(
                    source_path=source_dir / f"sub-{archive_pid}" / f"ses-{archive_session}",
                    source_name=base_name,
                    session=archive_session,
                    is_archive=is_archive,
                )
            )
            continue

        if is_archive:
            # We cannot inspect nested sessions without extraction.
            if requested_session:
                continue
            candidates.append(
                SourceCandidate(
                    source_path=source_dir / base_name,
                    source_name=base_name,
                    session=None,
                    is_archive=True,
                )
            )
            continue

        subject_dir = source_dir / base_name
        session_dirs = sorted(
            d for d in subject_dir.iterdir() if d.is_dir() and d.name.startswith("ses-")
        )

        if session_dirs:
            for ses_dir in session_dirs:
                session_label = ses_dir.name[4:]
                if requested_session and session_label != requested_session:
                    continue
                candidates.append(
                    SourceCandidate(
                        source_path=ses_dir,
                        source_name=base_name,
                        session=session_label,
                        is_archive=False,
                    )
                )
        elif not requested_session:
            candidates.append(
                SourceCandidate(
                    source_path=subject_dir,
                    source_name=base_name,
                    session=None,
                    is_archive=False,
                )
            )

    # Prefer direct folders over archives, then sessioned over non-sessioned, then by path.
    candidates.sort(
        key=lambda c: (
            c.is_archive,
            c.session is None,
            c.session or "",
            str(c.source_path),
        )
    )

    # Prefer one candidate per discovered session to avoid processing the same
    # session twice when both directory and archive are present.
    deduped: List[SourceCandidate] = []
    seen_session_keys: Set[str] = set()
    for candidate in candidates:
        if candidate.session is None:
            deduped.append(candidate)
            continue
        if candidate.session in seen_session_keys:
            continue
        seen_session_keys.add(candidate.session)
        deduped.append(candidate)

    return deduped
